from __future__ import annotations

import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

from api.app import app
from api.dependencies import get_file_registry
from api.file_registry import FileRegistry
from core.model_surface.footprint import build_surface_footprint
from core.model_surface.loader import load_model_surface_mesh
from core.model_surface.types import ModelSurfaceError
from core.model_surface.validation import (
    MODEL_SURFACE_NO_PLANAR_REGION,
    MODEL_SURFACE_THICKNESS_UNKNOWN,
    prepare_model_surface_mesh_for_boolean,
)


@pytest.fixture()
def client() -> TestClient:
    registry = FileRegistry()
    app.dependency_overrides[get_file_registry] = lambda: registry
    try:
        yield TestClient(app)
    finally:
        registry.clear_all()
        app.dependency_overrides.pop(get_file_registry, None)


def _read_3mf_object_meshes(threemf_path) -> dict[str, trimesh.Trimesh]:
    """Read individual mesh objects back from an exported Bambu/Flash 3MF archive."""
    import xml.etree.ElementTree as ET
    import zipfile

    ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
    meshes: dict[str, trimesh.Trimesh] = {}
    with zipfile.ZipFile(threemf_path, "r") as zf:
        model_xml_names = [
            name
            for name in zf.namelist()
            if name.endswith(".model") and name != "3D/3dmodel.model"
        ]
        if not model_xml_names and "3D/3dmodel.model" in zf.namelist():
            model_xml_names = ["3D/3dmodel.model"]
        for xml_name in model_xml_names:
            root = ET.fromstring(zf.read(xml_name))
            for obj in root.findall(".//m:object", ns):
                mesh_el = obj.find("m:mesh", ns)
                if mesh_el is None:
                    continue
                verts = [
                    (float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"]))
                    for v in mesh_el.findall("./m:vertices/m:vertex", ns)
                ]
                tris = [
                    (int(t.attrib["v1"]), int(t.attrib["v2"]), int(t.attrib["v3"]))
                    for t in mesh_el.findall("./m:triangles/m:triangle", ns)
                ]
                if verts and tris:
                    obj_name = obj.attrib.get("name") or f"obj_{obj.attrib.get('id', len(meshes))}"
                    meshes[obj_name] = trimesh.Trimesh(
                        vertices=np.asarray(verts, dtype=np.float64),
                        faces=np.asarray(tris, dtype=np.int64),
                        process=False,
                    )
    return meshes


def _build_two_box_obj_text(
    *,
    bom: bool = False,
    extra_b_directive: str | None = None,
    inline_face_comment: bool = False,
) -> str:
    box_a = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    box_a.apply_translation((0.0, 0.0, 1.0))
    box_b = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    box_b.apply_translation((20.0, 0.0, 1.0))

    def _top_first_faces(mesh: trimesh.Trimesh) -> np.ndarray:
        top_idx = np.flatnonzero(mesh.face_normals[:, 2] > 0.99)
        other_idx = np.flatnonzero(mesh.face_normals[:, 2] <= 0.99)
        return np.vstack([mesh.faces[top_idx], mesh.faces[other_idx]])

    faces_a = _top_first_faces(box_a)
    faces_b = _top_first_faces(box_b)
    lines: list[str] = []
    for v in box_a.vertices:
        lines.append(f"v {v[0]:.6f} {v[1]:.6f} {v[2]:.6f}")
    for v in box_b.vertices:
        lines.append(f"v {v[0]:.6f} {v[1]:.6f} {v[2]:.6f}")
    lines.append("o A")
    lines.append("usemtl red")
    for idx, f in enumerate(faces_a):
        suffix = " # top" if inline_face_comment and idx == 1 else ""
        lines.append(f"f {int(f[0]) + 1} {int(f[1]) + 1} {int(f[2]) + 1}{suffix}")
    lines.append("o B")
    if extra_b_directive:
        lines.append(extra_b_directive)
    lines.append("usemtl blue")
    offset = len(box_a.vertices)
    for f in faces_b:
        lines.append(f"f {int(f[0]) + 1 + offset} {int(f[1]) + 1 + offset} {int(f[2]) + 1 + offset}")
    text = "\n".join(lines) + "\n"
    return ("\ufeff" + text) if bom else text


@pytest.mark.parametrize(
    "variant_name,kwargs",
    [
        ("line_directive", {"extra_b_directive": "l 1 2"}),
        ("point_directive", {"extra_b_directive": "p 1"}),
        ("utf8_bom", {"bom": True}),
        ("inline_comment", {"inline_face_comment": True}),
    ],
)
def test_r5_p1_1_obj_lines_points_bom_inline_comments_align_and_export_on_b(
    tmp_path,
    client: TestClient,
    variant_name: str,
    kwargs: dict[str, object],
):
    """R5 P1-1: Multi-material OBJ with l/p, UTF-8 BOM, or inline # comments keeps 24 faces and exports slot on B."""
    from core.model_surface.assembly import build_embedded_overlay_scene
    from core.model_surface.serialization import surface_footprint_from_payload
    from utils.bambu_3mf_writer import export_scene_with_bambu_metadata

    obj_text = _build_two_box_obj_text(**kwargs)
    obj_path = tmp_path / f"two_box_{variant_name}.obj"
    obj_path.write_bytes(obj_text.encode("utf-8"))

    with obj_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": (obj_path.name, fh, "text/plain")},
        )
    assert up.status_code == 200
    up_body = up.json()
    assert up_body["summary"]["face_count"] == 24
    model_id = up_body["model_file_id"]

    sel_b = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": model_id, "hit": {"face_index": 12}},
    )
    assert sel_b.status_code == 200
    sel_body = sel_b.json()
    assert sel_body["selection"]["plane_origin"] == pytest.approx([20.0, 0.0, 2.0], abs=1e-4)

    if variant_name == "line_directive":
        loaded = load_model_surface_mesh(obj_path)
        footprint = surface_footprint_from_payload(sel_body["footprint"])
        pattern_box = trimesh.creation.box(extents=(6.0, 6.0, 0.4))
        pattern_box.apply_translation((0.0, 0.0, 0.2))
        pattern_scene = trimesh.Scene({"color_ff0000": pattern_box})
        overlay = build_embedded_overlay_scene(
            base_mesh=loaded.mesh,
            pattern_scene=pattern_scene,
            footprint=footprint,
            pocket_depth_mm=0.4,
            base_slot_name="surface_base",
            base_color=(245, 245, 245),
        )
        out_3mf = tmp_path / "obj_b_export.3mf"
        export_scene_with_bambu_metadata(
            scene=overlay.scene,
            output_path=str(out_3mf),
            slot_names=overlay.slot_names,
            preview_colors=overlay.preview_colors,
        )
        exported = _read_3mf_object_meshes(out_3mf)
        assert "color_ff0000" in exported
        assert "surface_base" in exported
        pat_bounds = exported["color_ff0000"].bounds
        # Pattern must lie on object B (x in [15, 25]), NOT on object A (x in [-5, 5]).
        assert pat_bounds[0, 0] >= 15.0 - 1e-4 and pat_bounds[1, 0] <= 25.0 + 1e-4
        base_shells = exported["surface_base"].split(only_watertight=False)
        assert len(base_shells) == 2
        shell_by_x = sorted(base_shells, key=lambda m: float(m.bounds[:, 0].mean()))
        # Shell A (x≈0) untouched (200 mm³); shell B (x≈20) pocketed (< 199 mm³).
        assert abs(float(shell_by_x[0].volume)) == pytest.approx(200.0, abs=0.05)
        assert abs(float(shell_by_x[1].volume)) < 190.0


def test_r5_p1_2_overlapping_plates_clip_to_exposed_surface_and_reject_buried(
    tmp_path,
    client: TestClient,
):
    """R5 P1-2: Post-union footprint clips to 40 mm² exposed region and rejects buried entries."""
    from dataclasses import replace as dc_replace
    from core.model_surface.assembly import (
        _available_surface_depth_mm,
        build_embedded_overlay_scene,
    )
    from core.model_surface.serialization import surface_footprint_from_payload
    from utils.bambu_3mf_writer import export_scene_with_bambu_metadata

    lower = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    upper = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    upper.apply_translation((4.0, 0.0, 1.0))
    combined = trimesh.util.concatenate([lower, upper])

    stl_path = tmp_path / "overlapping_plates.stl"
    combined.export(stl_path)

    with stl_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("overlapping_plates.stl", fh, "application/octet-stream")},
        )
    assert up.status_code == 200
    up_body = up.json()
    model_id = up_body["model_file_id"]

    # Lower plate top face is at z=1 with normal +Z; only x in [-5, -1] (40 mm²) is exposed.
    loaded = load_model_surface_mesh(stl_path)
    lower_top_faces = [
        int(i)
        for i in np.flatnonzero(loaded.mesh.face_normals[:, 2] > 0.99)
        if abs(float(loaded.mesh.triangles_center[i, 2]) - 1.0) < 1e-4
    ]
    assert len(lower_top_faces) == 2

    # Candidate listing must reflect the clipped 40 mm² exposed area and recentered origin (-3, 0, 1).
    z1_candidates = [
        c
        for c in up_body["surface_candidates"]
        if c["normal"][2] > 0.99 and abs(c["plane_origin"][2] - 1.0) < 1e-3
    ]
    assert len(z1_candidates) == 1
    assert z1_candidates[0]["area_mm2"] == pytest.approx(40.0, abs=1e-2)
    assert z1_candidates[0]["plane_origin"] == pytest.approx([-3.0, 0.0, 1.0], abs=1e-2)

    # Direct /select on lower top face must also return clipped 40 mm² exposed region.
    sel = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": model_id, "hit": {"face_index": lower_top_faces[0]}},
    )
    assert sel.status_code == 200
    sel_body = sel.json()
    assert sel_body["selection"]["area_mm2"] == pytest.approx(40.0, abs=1e-2)
    assert sel_body["selection"]["plane_origin"] == pytest.approx([-3.0, 0.0, 1.0], abs=1e-2)

    footprint = surface_footprint_from_payload(sel_body["footprint"])
    assert footprint.area_mm2 == pytest.approx(40.0, abs=1e-2)
    assert _available_surface_depth_mm(loaded.mesh, footprint) == pytest.approx(2.0, abs=1e-4)

    # Export real 3MF and verify pattern lies 100% inside exposed x in [-5, -1], 0 buried under upper plate.
    pattern_box = trimesh.creation.box(extents=(3.0, 6.0, 0.4))
    pattern_box.apply_translation((0.0, 0.0, 0.2))
    pattern_scene = trimesh.Scene({"color_ff0000": pattern_box})
    overlay = build_embedded_overlay_scene(
        base_mesh=loaded.mesh,
        pattern_scene=pattern_scene,
        footprint=footprint,
        pocket_depth_mm=0.4,
        base_slot_name="surface_base",
        base_color=(245, 245, 245),
    )
    out_3mf = tmp_path / "overlapping_exposed_export.3mf"
    export_scene_with_bambu_metadata(
        scene=overlay.scene,
        output_path=str(out_3mf),
        slot_names=overlay.slot_names,
        preview_colors=overlay.preview_colors,
    )
    exported = _read_3mf_object_meshes(out_3mf)
    assert "color_ff0000" in exported
    pat_bounds = exported["color_ff0000"].bounds
    assert pat_bounds[0, 0] >= -5.0 - 1e-4
    assert pat_bounds[1, 0] <= -1.0 + 1e-4

    # Forcing an unclipped footprint extending into the buried region (x in [-5, 5]) must be rejected.
    buried_fp = dc_replace(
        footprint,
        frame=dc_replace(footprint.frame, origin=(0.0, 0.0, 1.0)),
        outer=((-5.0, -5.0), (5.0, -5.0), (5.0, 5.0), (-5.0, 5.0), (-5.0, -5.0)),
        bounds_min=(-5.0, -5.0),
        bounds_max=(5.0, 5.0),
        bounds_width_mm=10.0,
        bounds_height_mm=10.0,
        area_mm2=100.0,
    )
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_THICKNESS_UNKNOWN):
        _available_surface_depth_mm(loaded.mesh, buried_fp)

    # Completely buried face (inner box fully covered on top by upper box) must be rejected.
    small_lower = trimesh.creation.box(extents=(4.0, 4.0, 2.0))
    big_upper = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    big_upper.apply_translation((0.0, 0.0, 1.0))
    fully_buried = trimesh.util.concatenate([small_lower, big_upper])
    buried_top = tuple(
        int(i)
        for i in np.flatnonzero(fully_buried.face_normals[:, 2] > 0.99)
        if abs(float(fully_buried.triangles_center[i, 2]) - 1.0) < 1e-4
    )
    assert len(buried_top) == 2
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_NO_PLANAR_REGION):
        build_surface_footprint(fully_buried, buried_top)


def test_r5_p1_3_small_corner_penetration_unioned_zero_3mf_overlap_and_touching_isolated(
    tmp_path,
):
    """R5 P1-3: 0.2 mm corner penetration (0.08 mm³) on 100x100x2 plates is unioned; g=0 touching stays isolated."""
    import manifold3d as m3d
    from core.model_surface.assembly import (
        _available_surface_depth_mm,
        build_embedded_overlay_scene,
    )
    from utils.bambu_3mf_writer import export_scene_with_bambu_metadata

    plate_a = trimesh.creation.box(extents=(100.0, 100.0, 2.0))
    plate_b = trimesh.creation.box(extents=(100.0, 100.0, 2.0))
    plate_b.apply_translation((99.8, 99.8, 0.0))
    cross_a = trimesh.creation.box(extents=(10.0, 1.0, 1.0))
    cross_a.apply_translation((250.0, 0.0, 0.0))
    cross_b = trimesh.creation.box(extents=(1.0, 10.0, 1.5))
    cross_b.apply_translation((250.0, 0.0, 0.0))
    scene_mesh = trimesh.util.concatenate([plate_a, plate_b, cross_a, cross_b])

    stl_path = tmp_path / "corner_penetration_0_2.stl"
    scene_mesh.export(stl_path)
    loaded = load_model_surface_mesh(stl_path)
    prepared = prepare_model_surface_mesh_for_boolean(loaded.mesh)

    # Corner-penetrating plates must be unioned into 1 shell (+ 1 distant cross shell = 2 shells).
    prep_shells = prepared.split(only_watertight=False)
    assert len(prep_shells) == 2
    assert abs(float(prepared.volume)) == pytest.approx(40023.92, abs=0.02)

    # Export real 3MF and assert pairwise Manifold3D intersection volume between all base shells is strictly 0.
    top_faces = tuple(
        int(i)
        for i in np.flatnonzero(loaded.mesh.face_normals[:, 2] > 0.99)
        if abs(float(loaded.mesh.triangles_center[i, 2]) - 1.0) < 1e-4
        and float(loaded.mesh.triangles_center[i, 0]) < 50.0
    )
    fp = build_surface_footprint(loaded.mesh, top_faces)
    pattern_box = trimesh.creation.box(extents=(6.0, 6.0, 0.4))
    pattern_box.apply_translation((0.0, 0.0, 0.2))
    overlay = build_embedded_overlay_scene(
        base_mesh=loaded.mesh,
        pattern_scene=trimesh.Scene({"color_ff0000": pattern_box}),
        footprint=fp,
        pocket_depth_mm=0.4,
        base_slot_name="surface_base",
        base_color=(245, 245, 245),
    )
    out_3mf = tmp_path / "corner_penetration_export.3mf"
    export_scene_with_bambu_metadata(
        scene=overlay.scene,
        output_path=str(out_3mf),
        slot_names=overlay.slot_names,
        preview_colors=overlay.preview_colors,
    )
    exported = _read_3mf_object_meshes(out_3mf)
    base_shells = exported["surface_base"].split(only_watertight=False)
    assert len(base_shells) == 2
    solids = [
        m3d.Manifold(
            m3d.Mesh64(
                np.asarray(sh.vertices, dtype=np.float64),
                np.asarray(sh.faces, dtype=np.uint64),
            )
        )
        for sh in base_shells
    ]
    inter = solids[0] ^ solids[1]
    inter_vol = 0.0 if inter.is_empty() else float(inter.volume())
    assert inter_vol == 0.0

    # Control 1: g = 0 exact coplanar touching must NOT be unioned (stays 3 shells, top thickness 10 mm).
    c_base = trimesh.creation.box(extents=(10.0, 10.0, 10.0))
    c_top = trimesh.creation.box(extents=(8.0, 8.0, 10.0))
    c_top.apply_translation((0.0, 0.0, 10.0))
    dist_a = trimesh.creation.box(extents=(10.0, 1.0, 1.0))
    dist_a.apply_translation((30.0, 0.0, 0.0))
    dist_b = trimesh.creation.box(extents=(1.0, 10.0, 1.5))
    dist_b.apply_translation((30.0, 0.0, 0.0))
    touching = trimesh.util.concatenate([c_base, c_top, dist_a, dist_b])
    prep_touch = prepare_model_surface_mesh_for_boolean(touching)
    assert len(prep_touch.split(only_watertight=False)) == 3
    assert abs(float(prep_touch.volume)) == pytest.approx(1664.0, abs=0.01)
    top_box_faces = tuple(
        int(i)
        for i in np.flatnonzero(touching.face_normals[:, 2] > 0.99)
        if abs(float(touching.triangles_center[i, 2]) - 15.0) < 1e-4
    )
    fp_top = build_surface_footprint(touching, top_box_faces)
    assert _available_surface_depth_mm(touching, fp_top) == pytest.approx(10.0, abs=1e-4)

    # Control 2: g = -0.00005 real positive-volume penetration (0.0032 mm³) IS unioned (2 shells).
    c_top_pen = trimesh.creation.box(extents=(8.0, 8.0, 10.0))
    c_top_pen.apply_translation((0.0, 0.0, 10.0 - 0.00005))
    pen = trimesh.util.concatenate([c_base, c_top_pen, dist_a, dist_b])
    prep_pen = prepare_model_surface_mesh_for_boolean(pen)
    assert len(prep_pen.split(only_watertight=False)) == 2
    assert abs(float(prep_pen.volume)) == pytest.approx(1663.9968, abs=0.001)


def test_r6_p1_1_curved_lower_plate_overlapping_flat_plate_zero_3mf_occlusion(
    tmp_path,
):
    """R6 P1-1: Slightly curved lower plate + overlapping flat upper plate exports 0 occluded 3MF area."""
    from dataclasses import replace as dc_replace

    import shapely.affinity as sa
    import shapely.geometry as sg
    import shapely.ops as so
    from fastapi.testclient import TestClient

    from api.app import app
    from core.model_surface.assembly import (
        PreparedSurfacePattern,
        _available_surface_depth_mm,
        build_embedded_overlay_scene,
        orient_overlay_scene_for_print,
    )
    from core.model_surface.serialization import surface_footprint_from_payload
    from core.model_surface.validation import MODEL_SURFACE_THICKNESS_UNKNOWN
    from utils.bambu_3mf_writer import export_scene_with_bambu_metadata

    client = TestClient(app)

    variants = (
        (0.12, 0.11),
        (0.08, 0.0805),
        (0.10, 0.1005),
        (0.12, 0.1205),
        (0.0, 0.11),  # flat subdivided control
    )
    for idx, (amp, upper_z) in enumerate(variants):
        lower = trimesh.creation.box(extents=(10.0, 10.0, 2.0)).subdivide()
        if amp > 0.0:
            verts = lower.vertices.copy()
            top_mask = np.isclose(verts[:, 2], 1.0)
            verts[top_mask, 2] += amp * np.abs(verts[top_mask, 1]) / 5.0
            lower = trimesh.Trimesh(
                vertices=verts,
                faces=lower.faces.copy(),
                process=False,
            )
        upper = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
        upper.apply_translation((4.0, 0.0, upper_z))
        combined = trimesh.util.concatenate([lower, upper])

        stl_path = tmp_path / f"curved_overlap_{idx}.stl"
        combined.export(stl_path)

        with stl_path.open("rb") as fh:
            up = client.post(
                "/api/convert/model-surface/upload",
                files={"model": (stl_path.name, fh, "application/octet-stream")},
            )
        assert up.status_code == 200, up.text
        model_id = up.json()["model_file_id"]

        sel_face = client.post(
            "/api/convert/model-surface/select",
            json={"model_file_id": model_id, "hit": {"face_index": 16}},
        )
        assert sel_face.status_code == 200, sel_face.text
        sel_cand = client.post(
            "/api/convert/model-surface/select",
            json={"model_file_id": model_id, "hit": {"candidate_id": "surface-16"}},
        )
        assert sel_cand.status_code == 200, sel_cand.text

        sel_body = sel_face.json()
        assert sel_body["selection"]["area_mm2"] == pytest.approx(
            sel_cand.json()["selection"]["area_mm2"], abs=1e-4
        )
        fp = surface_footprint_from_payload(sel_body["footprint"])
        if amp == 0.0 or upper_z > amp:
            assert fp.area_mm2 == pytest.approx(40.0, abs=1e-2)
        else:
            # (0.12, 0.11): exposed x in [-5, -1] (40 mm²) plus two thin wings where z > 1.11 (~5 mm²).
            assert fp.area_mm2 < 50.0

        loaded = load_model_surface_mesh(stl_path)
        depth = _available_surface_depth_mm(loaded.mesh, fp)
        assert depth >= 1.9

        # Clip a generous artwork (extending to |y| = 4.6 on the curved edge to verify cutter reachability)
        # to the exposed footprint polygon, export real 3MF face-down, and read back.
        fp_poly = sg.Polygon(fp.outer, holes=list(fp.holes))
        minx, miny, maxx, maxy = fp_poly.bounds
        w, h = maxx - minx, maxy - miny
        art_box = sg.box(minx + 0.2, miny + 0.4, maxx - 0.2, maxy - 0.4)
        clipped_art = fp_poly.intersection(art_box)
        local_art = sa.translate(clipped_art, xoff=-minx, yoff=-miny)
        pat_mesh = trimesh.creation.extrude_polygon(local_art, 0.4)
        pat_scene = trimesh.Scene({"color_ff0000": pat_mesh})
        pat_scene.metadata["model_surface_logical_xy_bounds_mm"] = (0.0, 0.0, w, h)
        prepared_pattern = PreparedSurfacePattern(
            scene=pat_scene,
            printable_footprint=local_art,
        )

        overlay = build_embedded_overlay_scene(
            base_mesh=loaded.mesh,
            pattern_scene=prepared_pattern,
            footprint=fp,
            pocket_depth_mm=0.4,
            base_slot_name="surface_base",
            base_color=(245, 245, 245),
        )
        oriented = orient_overlay_scene_for_print(overlay, "down")
        out_3mf = tmp_path / f"curved_overlap_{idx}.3mf"
        export_scene_with_bambu_metadata(
            scene=oriented.scene,
            output_path=str(out_3mf),
            slot_names=oriented.slot_names,
            preview_colors=oriented.preview_colors,
        )

        exported = _read_3mf_object_meshes(out_3mf)
        base_m = exported["surface_base"]
        pat_m = exported["color_ff0000"]
        pat_front_z = float(pat_m.bounds[0, 2])
        front_tris = base_m.triangles[
            np.all(base_m.triangles[:, :, 2] < pat_front_z - 1e-4, axis=1)
        ]
        pat_xy = so.unary_union(
            [
                sg.Polygon(t[:, :2])
                for t in pat_m.triangles
                if sg.Polygon(t[:, :2]).area > 1e-9
            ]
        )
        assert pat_xy.area > 10.0
        if len(front_tris) > 0:
            front_xy = so.unary_union(
                [
                    sg.Polygon(t[:, :2])
                    for t in front_tris
                    if sg.Polygon(t[:, :2]).area > 1e-9
                ]
            )
            occluded_area = float(pat_xy.intersection(front_xy).area)
        else:
            occluded_area = 0.0
        assert occluded_area == 0.0, (
            f"amp={amp}, upper_z={upper_z}: occluded_area={occluded_area}"
        )

        # Forcing an unclipped 100 mm² footprint onto the buried region must be rejected.
        unclipped_fp = dc_replace(
            fp,
            frame=dc_replace(fp.frame, origin=(0.0, 0.0, fp.frame.origin[2])),
            outer=((-5.0, -5.0), (5.0, -5.0), (5.0, 5.0), (-5.0, 5.0), (-5.0, -5.0)),
            bounds_min=(-5.0, -5.0),
            bounds_max=(5.0, 5.0),
            bounds_width_mm=10.0,
            bounds_height_mm=10.0,
            area_mm2=100.0,
        )
        with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_THICKNESS_UNKNOWN):
            _available_surface_depth_mm(loaded.mesh, unclipped_fp)


def test_r6_p1_2_large_icosphere_candidate_recompute_digest_budget_and_invalidation(
    tmp_path,
    monkeypatch,
):
    """R6 P1-2: 20,480-face icosphere candidate recompute runs <= 2 whole-mesh digests and preserves cache invalidation."""
    import time

    from fastapi.testclient import TestClient

    import api.routers.converter.model_surface as router_mod
    import core.model_surface.cleanup as cleanup_mod
    import core.model_surface.footprint as footprint_mod
    import core.model_surface.validation as validation_mod
    from api.app import app

    client = TestClient(app)

    sphere = trimesh.creation.icosphere(subdivisions=5, radius=150.0)
    assert len(sphere.faces) == 20480
    stl_path = tmp_path / "icosphere_20k.stl"
    sphere.export(stl_path)

    with stl_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("icosphere_20k.stl", fh, "application/octet-stream")},
        )
    assert up.status_code == 200, up.text
    model_id = up.json()["model_file_id"]

    orig_fp = cleanup_mod._mesh_geometry_fingerprint
    digest_calls = 0

    def counting_fp(mesh: trimesh.Trimesh):
        nonlocal digest_calls
        digest_calls += 1
        return orig_fp(mesh)

    monkeypatch.setattr(cleanup_mod, "_mesh_geometry_fingerprint", counting_fp)
    monkeypatch.setattr(footprint_mod, "_mesh_geometry_fingerprint", counting_fp)
    monkeypatch.setattr(validation_mod, "_mesh_geometry_fingerprint", counting_fp)
    monkeypatch.setattr(router_mod, "_mesh_geometry_fingerprint", counting_fp)

    t0 = time.perf_counter()
    resp = client.post(
        "/api/convert/model-surface/candidates",
        json={
            "model_file_id": model_id,
            "angle_tolerance_deg": 0.5,
            "plane_tolerance_mm": 0.25,
        },
    )
    elapsed = time.perf_counter() - t0

    assert resp.status_code == 200, resp.text
    assert len(resp.json()["surface_candidates"]) == 254
    assert digest_calls <= 2, f"Expected <= 2 whole-mesh digest calls, got {digest_calls}"
    assert elapsed < 15.0, f"20,480-face icosphere recompute too slow: {elapsed:.2f}s"

    # Cross-request / geometry mutation cache invalidation must remain intact.
    box_a = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    box_b = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    box_b.apply_translation((20.0, 0.0, 0.0))
    mut_mesh = trimesh.util.concatenate([box_a, box_b])
    first_analysis = cleanup_mod.analyze_closed_shells(mut_mesh)
    assert first_analysis.status == "ok"
    assert not first_analysis.any_needs_union
    # Mutate second box in-place to overlap first box; digest must invalidate cache.
    mut_mesh.vertices[len(box_a.vertices) :, 0] -= 16.0
    second_analysis = cleanup_mod.analyze_closed_shells(mut_mesh)
    assert second_analysis.status == "ok"
    assert second_analysis.any_needs_union


def test_r7_p1_1_convex_ridge_edge_crossing_zero_3mf_occlusion(tmp_path):
    """R7 P1-1: 0.12 mm convex ridge crossing pattern edge exports 0.0 mm² occluded 3MF area."""
    import json
    from pathlib import Path

    import shapely.geometry as sg
    import shapely.ops as so
    from fastapi.testclient import TestClient

    from api.app import app
    from api.dependencies import get_file_registry
    from api.routers.converter.model_surface import resolve_surface_preview_config
    from api.workers.converter_workers import worker_generate_model_surface_overlay
    from config import ModelingMode as CoreModelingMode
    from core.model_surface.assembly import (
        _available_surface_depth_mm,
        _cutter_outward_reach_mm,
        _max_selected_surface_protrusion_mm,
    )
    from core.model_surface.serialization import surface_footprint_from_payload

    # Build the exact Astra R6 convex ridge mesh: lower 20x20x2 plate subdivided twice
    # with y=0 top vertices raised by +0.12 mm, overlapped on the right 5 mm by upper plate.
    lo = trimesh.creation.box(extents=(20.0, 20.0, 2.0)).subdivide().subdivide()
    p = lo.vertices.copy()
    p[(p[:, 2] == 1.0) & (p[:, 1] == 0.0), 2] += 0.12
    lo = trimesh.Trimesh(vertices=p, faces=lo.faces.copy(), process=False)
    hi = trimesh.creation.box(extents=(20.0, 20.0, 2.0)).apply_translation(
        (15.0, 0.0, 0.25)
    )
    stl_path = tmp_path / "ridge.stl"
    trimesh.util.concatenate([lo, hi]).export(stl_path)

    client = TestClient(app)
    with stl_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("ridge.stl", fh, "application/octet-stream")},
        )
    assert up.status_code == 200, up.text
    model_id = up.json()["model_file_id"]

    sel_face = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": model_id, "hit": {"face_index": 65}},
    )
    assert sel_face.status_code == 200, sel_face.text
    sel_cand = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": model_id, "hit": {"candidate_id": "surface-65"}},
    )
    assert sel_cand.status_code == 200, sel_cand.text

    sel_body = sel_face.json()
    assert sel_body["selection"]["area_mm2"] == pytest.approx(
        sel_cand.json()["selection"]["area_mm2"], abs=1e-4
    )
    fp = surface_footprint_from_payload(sel_body["footprint"])
    assert len(fp.face_indices) == 32
    assert fp.area_mm2 == pytest.approx(300.0, abs=1e-2)

    loaded = load_model_surface_mesh(stl_path)
    depth = _available_surface_depth_mm(loaded.mesh, fp)
    assert depth == pytest.approx(2.0, abs=1e-3)

    # Analytical protrusion on the offset rectangle whose vertices & 5x5 grid miss the y=0 ridge
    # (ridge vertices are at local u=-2.5 and u=+2.5, outside u in [-2.0, 2.0]) must still
    # capture the exact ridge height via triangle-edge x polygon-edge intersection.
    fp_poly = sg.Polygon(fp.outer, holes=list(fp.holes))
    full_protrusion = _max_selected_surface_protrusion_mm(loaded.mesh, fp, fp_poly)
    assert full_protrusion == pytest.approx(1.12 - fp.frame.origin[2], abs=1e-6)
    offset_rect = sg.box(-2.0, -9.0, 2.0, 5.4)
    offset_protrusion = _max_selected_surface_protrusion_mm(loaded.mesh, fp, offset_rect)
    assert offset_protrusion == pytest.approx(full_protrusion, abs=1e-6)
    assert _cutter_outward_reach_mm(
        loaded.mesh, fp, offset_rect, pocket_depth_mm=0.4
    ) == pytest.approx(full_protrusion + 0.02, abs=1e-6)

    # Hole-boundary intersection: a polygon with an interior hole whose boundary crosses the ridge
    # must also resolve the exact ridge peak on the hole boundary.
    ring_with_hole = sg.Polygon(
        shell=[(-2.0, -4.0), (2.0, -4.0), (2.0, 4.0), (-2.0, 4.0), (-2.0, -4.0)],
        holes=[[(-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0), (-1.0, -1.0)]],
    )
    assert _max_selected_surface_protrusion_mm(
        loaded.mesh, fp, ring_with_hole
    ) == pytest.approx(full_protrusion, abs=1e-6)

    lut_path = (
        Path(__file__).resolve().parents[1]
        / "tests/fixtures/lut_regression/赛纳&8色PLA-红-黄-蓝-品红-青-白-绿-黑.npy"
    )
    registry = get_file_registry()
    placement_json = json.dumps(
        {
            "mode": "edge_to_edge",
            "offset_x_mm": 0.0,
            "offset_y_mm": 0.0,
            "scale": 1.0,
            "rotation_deg": 0.0,
            "inset_mm": 0.0,
        }
    )

    cases = (
        ("offset", "M4 0.5H6V7.7H4Z"),
        ("centered", "M4 1.4H6V8.6H4Z"),
    )
    for label, svg_path_d in cases:
        svg_path = tmp_path / f"ridge_{label}.svg"
        svg_path.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
            f'<path d="{svg_path_d}" fill="#ff0000"/></svg>',
            encoding="utf-8",
        )
        preview_cfg = resolve_surface_preview_config(
            registry=registry,
            model_file_id=model_id,
            selection_json=json.dumps(sel_body["selection"]),
            footprint_json=json.dumps(sel_body["footprint"]),
            placement_json=placement_json,
            source_path=str(svg_path),
        )
        assert preview_cfg is not None

        result = worker_generate_model_surface_overlay(
            preview_cfg["surface_artwork_path"],
            str(lut_path),
            {
                "surface_model_path": preview_cfg["surface_model_path"],
                "surface_footprint": preview_cfg["surface_footprint"],
                "surface_model_transform": preview_cfg["surface_model_transform"],
                "surface_pocket_depth_mm": 0.4,
                "converter_params": {
                    "target_width_mm": preview_cfg["target_width_mm"],
                    "spacer_thick": 1.2,
                    "structure_mode": "Single-sided",
                    "color_mode": "8-Color Max",
                    "modeling_mode": CoreModelingMode.VECTOR,
                    "material_source": "lut",
                    "color_layers": 7,
                    "layer_height_mm": 0.08,
                    "backing_color_id": 0,
                    "separate_backing": False,
                    "add_loop": False,
                    "enable_relief": False,
                    "enable_cloisonne": False,
                    "enable_coating": False,
                    "enable_outline": False,
                    "center_on_bed": False,
                },
                "printer_id": "flashforge-ad5x",
                "slicer": "FlashStudio",
                "nozzle_size": "0.4",
                "face_orientation": "down",
            },
        )
        out_3mf = Path(result["threemf_path"])
        try:
            assert out_3mf.exists()
            exported = _read_3mf_object_meshes(out_3mf)
            base_meshes = [
                m for name, m in exported.items() if "base" in name.lower()
            ]
            color_meshes = [
                m for name, m in exported.items() if "base" not in name.lower()
            ]
            assert len(base_meshes) == 1, f"{label}: unexpected base meshes {list(exported)}"
            assert len(color_meshes) >= 1, f"{label}: missing color meshes {list(exported)}"

            base_m = base_meshes[0]
            pat_front_z = min(float(m.bounds[0, 2]) for m in color_meshes)
            pat_xy = so.unary_union(
                [
                    sg.Polygon(t[:, :2])
                    for m in color_meshes
                    for t in m.triangles
                    if sg.Polygon(t[:, :2]).area > 1e-9
                ]
            )
            # Expected pattern area: (2/10 * 20) * (7.2/10 * 20) = 4.0 * 14.4 = 57.6 mm².
            assert pat_xy.area == pytest.approx(57.6, abs=0.2), (
                f"{label}: pattern area={pat_xy.area}"
            )

            # Clip base triangles at pat_front_z: any triangle with at least one vertex
            # strictly in front of pat_front_z - 1e-4 is clipped to z <= pat_front_z.
            front_polys = []
            for tri in base_m.triangles:
                zs = tri[:, 2]
                if float(np.min(zs)) >= pat_front_z - 1e-4:
                    continue
                if float(np.max(zs)) <= pat_front_z:
                    poly = sg.Polygon(tri[:, :2])
                    if poly.area > 1e-9:
                        front_polys.append(poly)
                    continue
                # Sutherland-Hodgman clip against z <= pat_front_z
                clipped_pts: list[tuple[float, float]] = []
                for i in range(3):
                    a = tri[i]
                    b = tri[(i + 1) % 3]
                    a_in = float(a[2]) <= pat_front_z
                    b_in = float(b[2]) <= pat_front_z
                    if a_in:
                        clipped_pts.append((float(a[0]), float(a[1])))
                    if a_in != b_in:
                        t_param = (pat_front_z - float(a[2])) / (float(b[2]) - float(a[2]))
                        clipped_pts.append(
                            (
                                float(a[0]) + t_param * (float(b[0]) - float(a[0])),
                                float(a[1]) + t_param * (float(b[1]) - float(a[1])),
                            )
                        )
                if len(clipped_pts) >= 3:
                    poly = sg.Polygon(clipped_pts)
                    if poly.is_valid and poly.area > 1e-9:
                        front_polys.append(poly)

            occluded_area = (
                float(pat_xy.intersection(so.unary_union(front_polys)).area)
                if front_polys
                else 0.0
            )
            assert occluded_area == 0.0, (
                f"{label}: expected 0.0 mm² occluded area, got {occluded_area}"
            )
        finally:
            out_3mf.unlink(missing_ok=True)
            artwork_file = Path(preview_cfg["surface_artwork_path"])
            artwork_file.unlink(missing_ok=True)


def _run_r8_overlay_export(
    *,
    stl_path,
    svg_path,
    face_index: int,
    pocket_depth_mm: float = 0.4,
):
    """Upload STL, select face, and run full overlay 3MF export matching Astra R7 parameters."""
    import json
    from pathlib import Path

    from fastapi.testclient import TestClient

    from api.app import app
    from api.dependencies import get_file_registry
    from api.routers.converter.model_surface import resolve_surface_preview_config
    from api.workers.converter_workers import worker_generate_model_surface_overlay
    from config import ModelingMode as CoreModelingMode

    lut_path = (
        Path(__file__).resolve().parents[1]
        / "tests/fixtures/lut_regression/赛纳&8色PLA-红-黄-蓝-品红-青-白-绿-黑.npy"
    )
    placement_json = json.dumps(
        {
            "mode": "edge_to_edge",
            "offset_x_mm": 0.0,
            "offset_y_mm": 0.0,
            "scale": 1.0,
            "rotation_deg": 0.0,
            "inset_mm": 0.0,
        }
    )

    client = TestClient(app)
    with Path(stl_path).open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": (Path(stl_path).name, fh, "application/octet-stream")},
        )
    assert up.status_code == 200, up.text
    model_id = up.json()["model_file_id"]

    sel = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": model_id, "hit": {"face_index": face_index}},
    )
    assert sel.status_code == 200, sel.text
    sel_body = sel.json()

    registry = get_file_registry()
    preview_cfg = resolve_surface_preview_config(
        registry=registry,
        model_file_id=model_id,
        selection_json=json.dumps(sel_body["selection"]),
        footprint_json=json.dumps(sel_body["footprint"]),
        placement_json=placement_json,
        source_path=str(svg_path),
    )
    assert preview_cfg is not None

    try:
        result = worker_generate_model_surface_overlay(
            preview_cfg["surface_artwork_path"],
            str(lut_path),
            {
                "surface_model_path": preview_cfg["surface_model_path"],
                "surface_footprint": preview_cfg["surface_footprint"],
                "surface_model_transform": preview_cfg["surface_model_transform"],
                "surface_pocket_depth_mm": pocket_depth_mm,
                "converter_params": {
                    "target_width_mm": preview_cfg["target_width_mm"],
                    "spacer_thick": 1.2,
                    "structure_mode": "Single-sided",
                    "color_mode": "8-Color Max",
                    "modeling_mode": CoreModelingMode.VECTOR,
                    "material_source": "lut",
                    "color_layers": 7,
                    "layer_height_mm": 0.08,
                    "backing_color_id": 0,
                    "separate_backing": False,
                    "add_loop": False,
                    "enable_relief": False,
                    "enable_cloisonne": False,
                    "enable_coating": False,
                    "enable_outline": False,
                    "center_on_bed": False,
                },
                "printer_id": "flashforge-ad5x",
                "slicer": "FlashStudio",
                "nozzle_size": "0.4",
                "face_orientation": "down",
            },
        )
        return result, Path(preview_cfg["surface_artwork_path"])
    except Exception:
        Path(preview_cfg["surface_artwork_path"]).unlink(missing_ok=True)
        raise


def _measure_3mf_occlusion_and_perforation(out_3mf_path):
    """Read exported 3MF and measure (pattern_area, front_occluded_area, through_hole_area)."""
    import shapely.geometry as sg
    import shapely.ops as so

    exported = _read_3mf_object_meshes(out_3mf_path)
    base_meshes = [m for name, m in exported.items() if "base" in name.lower()]
    color_meshes = [m for name, m in exported.items() if "base" not in name.lower()]
    assert len(base_meshes) == 1, f"unexpected base meshes {list(exported)}"
    assert len(color_meshes) >= 1, f"missing color meshes {list(exported)}"

    base_m = base_meshes[0]
    pat_front_z = min(float(m.bounds[0, 2]) for m in color_meshes)
    pat_xy = so.unary_union(
        [
            sg.Polygon(t[:, :2])
            for m in color_meshes
            for t in m.triangles
            if sg.Polygon(t[:, :2]).area > 1e-9
        ]
    )

    front_polys = []
    all_base_polys = []
    for tri in base_m.triangles:
        base_poly = sg.Polygon(tri[:, :2])
        if base_poly.is_valid and base_poly.area > 1e-9:
            all_base_polys.append(base_poly)
        zs = tri[:, 2]
        if float(np.min(zs)) >= pat_front_z - 1e-4:
            continue
        if float(np.max(zs)) <= pat_front_z:
            if base_poly.is_valid and base_poly.area > 1e-9:
                front_polys.append(base_poly)
            continue
        clipped_pts: list[tuple[float, float]] = []
        for i in range(3):
            a = tri[i]
            b = tri[(i + 1) % 3]
            a_in = float(a[2]) <= pat_front_z
            b_in = float(b[2]) <= pat_front_z
            if a_in:
                clipped_pts.append((float(a[0]), float(a[1])))
            if a_in != b_in:
                t_param = (pat_front_z - float(a[2])) / (float(b[2]) - float(a[2]))
                clipped_pts.append(
                    (
                        float(a[0]) + t_param * (float(b[0]) - float(a[0])),
                        float(a[1]) + t_param * (float(b[1]) - float(a[1])),
                    )
                )
        if len(clipped_pts) >= 3:
            poly = sg.Polygon(clipped_pts)
            if poly.is_valid and poly.area > 1e-9:
                front_polys.append(poly)

    occluded_area = (
        float(pat_xy.intersection(so.unary_union(front_polys)).area)
        if front_polys
        else 0.0
    )
    base_all_xy = so.unary_union(all_base_polys) if all_base_polys else sg.Polygon()
    through_hole_area = float(pat_xy.difference(base_all_xy).area)
    return float(pat_xy.area), occluded_area, through_hole_area


@pytest.mark.parametrize("beam_y", [3.1, 2.0])
def test_r8_p1_1_cantilever_beam_rejected_paired_between_and_on_sample_rows(
    tmp_path,
    beam_y: float,
):
    """R8 P1-1: Same-solid cantilever beam at y=3.1 (between sample rows) and y=2.0 are both rejected."""
    lo = trimesh.creation.box(extents=(20.0, 20.0, 2.0)).subdivide().subdivide()
    p = lo.vertices.copy()
    p[(p[:, 2] == 1.0) & (p[:, 1] == 0.0), 2] += 0.12
    lo = trimesh.Trimesh(vertices=p, faces=lo.faces.copy(), process=False)
    hi = trimesh.creation.box(extents=(20.0, 20.0, 2.0)).apply_translation(
        (15.0, 0.0, 0.25)
    )
    beam = trimesh.creation.box(extents=(10.0, 0.8, 0.5)).apply_translation(
        (1.0, beam_y, 1.36)
    )
    stl_path = tmp_path / f"beam_y_{beam_y}.stl"
    trimesh.util.concatenate([lo, hi, beam]).export(stl_path)

    svg_path = tmp_path / f"offset_beam_y_{beam_y}.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
        '<path d="M4 0.5H6V7.7H4Z" fill="#ff0000"/></svg>',
        encoding="utf-8",
    )

    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_THICKNESS_UNKNOWN):
        _run_r8_overlay_export(
            stl_path=stl_path,
            svg_path=svg_path,
            face_index=65,
            pocket_depth_mm=0.4,
        )


def test_r8_p1_1_independent_floating_shell_rejected_without_cutting(tmp_path):
    """R8 P1-1: Separate floating shell (0.8x0.8x0.5 at (-3.6, 3.1, 1.36)) inside cutter reach is rejected."""
    lo = trimesh.creation.box(extents=(20.0, 20.0, 2.0)).subdivide().subdivide()
    p = lo.vertices.copy()
    p[(p[:, 2] == 1.0) & (p[:, 1] == 0.0), 2] += 0.12
    lo = trimesh.Trimesh(vertices=p, faces=lo.faces.copy(), process=False)
    hi = trimesh.creation.box(extents=(20.0, 20.0, 2.0)).apply_translation(
        (15.0, 0.0, 0.25)
    )
    floating = trimesh.creation.box(extents=(0.8, 0.8, 0.5)).apply_translation(
        (-3.6, 3.1, 1.36)
    )
    stl_path = tmp_path / "floating_shell.stl"
    trimesh.util.concatenate([lo, hi, floating]).export(stl_path)

    svg_path = tmp_path / "offset_floating.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
        '<path d="M4 0.5H6V7.7H4Z" fill="#ff0000"/></svg>',
        encoding="utf-8",
    )

    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_THICKNESS_UNKNOWN):
        _run_r8_overlay_export(
            stl_path=stl_path,
            svg_path=svg_path,
            face_index=65,
            pocket_depth_mm=0.4,
        )


@pytest.mark.parametrize(
    "hole_center",
    [(0.7, 3.1, -0.3), (0.0, 0.0, -0.3)],
)
def test_r8_p1_2_local_blind_hole_rejected_between_and_on_sample_rays(
    tmp_path,
    hole_center: tuple[float, float, float],
):
    """R8 P1-2: Local 1.4x1.4x2 blind hole (0.30 mm roof) is rejected whether off-grid or centered."""
    from core.model_surface.validation import MODEL_SURFACE_INSUFFICIENT_THICKNESS

    outer = trimesh.creation.box(extents=(20.0, 20.0, 2.0))
    recess = trimesh.creation.box(extents=(1.4, 1.4, 2.0)).apply_translation(hole_center)
    mesh = trimesh.boolean.difference([outer, recess], engine="manifold")
    stl_path = tmp_path / f"blind_hole_{hole_center[0]}_{hole_center[1]}.stl"
    mesh.export(stl_path)

    loaded = load_model_surface_mesh(stl_path)
    top_faces = np.flatnonzero(
        (loaded.mesh.face_normals[:, 2] > 0.99)
        & (loaded.mesh.triangles_center[:, 2] > 0.99)
    )
    assert len(top_faces) > 0
    seed_face = int(top_faces[0])

    svg_path = tmp_path / f"offset_hole_{hole_center[0]}_{hole_center[1]}.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
        '<path d="M4 0.5H6V7.7H4Z" fill="#ff0000"/></svg>',
        encoding="utf-8",
    )

    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_INSUFFICIENT_THICKNESS):
        _run_r8_overlay_export(
            stl_path=stl_path,
            svg_path=svg_path,
            face_index=seed_face,
            pocket_depth_mm=0.4,
        )


def test_r8_p1_2_uniform_thin_plate_respects_cutter_bottom_epsilon(tmp_path):
    """R8 P1-2: 0.41 mm plate is rejected for 0.40 mm pocket (+0.02 mm epsilon); 0.43 mm passes with 0.0 mm² perforation."""
    from pathlib import Path
    from core.model_surface.validation import MODEL_SURFACE_INSUFFICIENT_THICKNESS

    svg_path = tmp_path / "offset_thin.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
        '<path d="M4 0.5H6V7.7H4Z" fill="#ff0000"/></svg>',
        encoding="utf-8",
    )

    # 0.41 mm plate: 0.40 + 0.02 epsilon = 0.42 mm > 0.41 mm -> must reject.
    plate_041 = trimesh.creation.box(extents=(20.0, 20.0, 0.41)).apply_translation(
        (0.0, 0.0, 0.795)
    ).subdivide().subdivide()
    stl_041 = tmp_path / "plate_041.stl"
    plate_041.export(stl_041)

    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_INSUFFICIENT_THICKNESS):
        _run_r8_overlay_export(
            stl_path=stl_041,
            svg_path=svg_path,
            face_index=65,
            pocket_depth_mm=0.4,
        )

    # 0.43 mm plate: 0.42 mm < 0.43 mm -> succeeds with 0.0 mm² through-hole and 0.0 mm² occlusion.
    plate_043 = trimesh.creation.box(extents=(20.0, 20.0, 0.43)).apply_translation(
        (0.0, 0.0, 0.785)
    ).subdivide().subdivide()
    stl_043 = tmp_path / "plate_043.stl"
    plate_043.export(stl_043)

    result, artwork_path = _run_r8_overlay_export(
        stl_path=stl_043,
        svg_path=svg_path,
        face_index=65,
        pocket_depth_mm=0.4,
    )
    out_3mf = Path(result["threemf_path"])
    try:
        assert out_3mf.exists()
        pat_area, occluded_area, through_hole_area = _measure_3mf_occlusion_and_perforation(
            out_3mf
        )
        assert pat_area == pytest.approx(57.6, abs=0.2)
        assert occluded_area == 0.0
        assert through_hole_area == 0.0
    finally:
        out_3mf.unlink(missing_ok=True)
        artwork_path.unlink(missing_ok=True)


def test_r8_holed_even_odd_pattern_real_3mf_export_readback(tmp_path):
    """R8: Real 3MF export and readback for even-odd holed path on 0.12 mm convex ridge."""
    from pathlib import Path

    lo = trimesh.creation.box(extents=(20.0, 20.0, 2.0)).subdivide().subdivide()
    p = lo.vertices.copy()
    p[(p[:, 2] == 1.0) & (p[:, 1] == 0.0), 2] += 0.12
    lo = trimesh.Trimesh(vertices=p, faces=lo.faces.copy(), process=False)
    hi = trimesh.creation.box(extents=(20.0, 20.0, 2.0)).apply_translation(
        (15.0, 0.0, 0.25)
    )
    stl_path = tmp_path / "ridge_holed.stl"
    trimesh.util.concatenate([lo, hi]).export(stl_path)

    svg_path = tmp_path / "holed_evenodd.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
        '<path d="M4 0.5H6V7.7H4Z M4.5 4V6H5.5V4Z" fill="#ff0000" fill-rule="evenodd"/>'
        "</svg>",
        encoding="utf-8",
    )

    result, artwork_path = _run_r8_overlay_export(
        stl_path=stl_path,
        svg_path=svg_path,
        face_index=65,
        pocket_depth_mm=0.4,
    )
    out_3mf = Path(result["threemf_path"])
    try:
        assert out_3mf.exists()
        pat_area, occluded_area, through_hole_area = _measure_3mf_occlusion_and_perforation(
            out_3mf
        )
        # Outer 57.6 mm² minus 1x2 viewBox hole (2.0 x 4.0 = 8.0 mm²) = 49.6 mm².
        assert pat_area == pytest.approx(49.6, abs=0.2)
        assert occluded_area == 0.0
        assert through_hole_area == pytest.approx(0.0, abs=1e-9)
    finally:
        out_3mf.unlink(missing_ok=True)
        artwork_path.unlink(missing_ok=True)


def test_r9_p1_1_foreign_shell_near_clearance_and_thin_sheet_rejected(tmp_path):
    """R9 P1-1: Independent shells at 0.001/0.003 mm clearance and 0.001 mm thin sheet are rejected."""

    svg_path = tmp_path / "offset_p1_1.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
        '<path d="M4 0.5H6V7.7H4Z" fill="#ff0000"/></svg>',
        encoding="utf-8",
    )
    plate = trimesh.creation.box(extents=(20.0, 20.0, 2.0))
    top_faces = np.flatnonzero(
        (plate.face_normals[:, 2] > 0.99)
        & (np.abs(plate.triangles_center[:, 2] - 1.0) < 1e-4)
    )
    top_face_index = int(top_faces[0])

    # 1) 0.001 mm clearance independent shell at (0.7, 4.6, 1.251)
    shell_001 = trimesh.creation.box(extents=(0.8, 0.8, 0.5)).apply_translation(
        (0.7, 4.6, 1.251)
    )
    stl_001 = tmp_path / "foreign_gap_001.stl"
    trimesh.util.concatenate([plate, shell_001]).export(stl_001)
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_THICKNESS_UNKNOWN):
        _run_r8_overlay_export(
            stl_path=stl_001,
            svg_path=svg_path,
            face_index=top_face_index,
            pocket_depth_mm=0.4,
        )

    # 2) 0.003 mm clearance independent shell at (0.7, 4.6, 1.253)
    shell_003 = trimesh.creation.box(extents=(0.8, 0.8, 0.5)).apply_translation(
        (0.7, 4.6, 1.253)
    )
    stl_003 = tmp_path / "foreign_gap_003.stl"
    trimesh.util.concatenate([plate, shell_003]).export(stl_003)
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_THICKNESS_UNKNOWN):
        _run_r8_overlay_export(
            stl_path=stl_003,
            svg_path=svg_path,
            face_index=top_face_index,
            pocket_depth_mm=0.4,
        )

    # 3) 2x5x0.001 thin sheet at (0, 2, 1.001)
    thin_sheet = trimesh.creation.box(extents=(2.0, 5.0, 0.001)).apply_translation(
        (0.0, 2.0, 1.001)
    )
    stl_thin = tmp_path / "foreign_thin_sheet.stl"
    trimesh.util.concatenate([plate, thin_sheet]).export(stl_thin)
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_THICKNESS_UNKNOWN):
        _run_r8_overlay_export(
            stl_path=stl_thin,
            svg_path=svg_path,
            face_index=top_face_index,
            pocket_depth_mm=0.4,
        )


def test_r9_p1_2_steep_v_groove_blind_slot_threshold_pairs_and_3mf_readback(tmp_path):
    """R9 P1-2: Steep V-groove blind slots below -0.01 normal threshold are caught without perforating 3MF."""
    from pathlib import Path
    from core.model_surface.validation import MODEL_SURFACE_INSUFFICIENT_THICKNESS

    svg_path = tmp_path / "offset_v_slot.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
        '<path d="M4 0.5H6V7.7H4Z" fill="#ff0000"/></svg>',
        encoding="utf-8",
    )

    # Pair 1: 20x20x2 plate with V-slot w=0.016 (nw ≈ -0.008889) and w=0.024 (nw ≈ -0.013332),
    # both leaving 0.30 mm top wall (< 0.42 mm required) -> both must reject.
    for half_w in (0.016, 0.024):
        pts = [
            [0.7 + dx, y, z]
            for y in (-4.0, 8.0)
            for dx, z in ((-half_w, -1.1), (half_w, -1.1), (0.0, 0.7))
        ]
        slot_mesh = trimesh.boolean.difference(
            [
                trimesh.creation.box(extents=(20.0, 20.0, 2.0)),
                trimesh.convex.convex_hull(np.array(pts)),
            ],
            engine="manifold",
        )
        top_faces = np.flatnonzero(
            (slot_mesh.face_normals[:, 2] > 0.99)
            & (np.abs(slot_mesh.triangles_center[:, 2] - 1.0) < 1e-4)
        )
        stl_slot = tmp_path / f"v_slot_w_{half_w}.stl"
        slot_mesh.export(stl_slot)
        with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_INSUFFICIENT_THICKNESS):
            _run_r8_overlay_export(
                stl_path=stl_slot,
                svg_path=svg_path,
                face_index=int(top_faces[0]),
                pocket_depth_mm=0.4,
            )

    # Pair 2: Scaled 20x20x60 box centered at (0, 0, -29), w=0.5, bottom z=-60:
    # 0.30 mm remaining top wall must reject; 0.43 mm remaining top wall must pass with 0.0 perforation.
    box60 = trimesh.creation.box(extents=(20.0, 20.0, 60.0)).apply_translation(
        (0.0, 0.0, -29.0)
    )
    pts_030 = [
        [0.7 + dx, y, z]
        for y in (-4.0, 8.0)
        for dx, z in ((-0.5, -60.0), (0.5, -60.0), (0.0, 0.70))
    ]
    mesh_030 = trimesh.boolean.difference(
        [box60, trimesh.convex.convex_hull(np.array(pts_030))],
        engine="manifold",
    )
    top_030 = np.flatnonzero(
        (mesh_030.face_normals[:, 2] > 0.99)
        & (np.abs(mesh_030.triangles_center[:, 2] - 1.0) < 1e-4)
    )
    stl_60_030 = tmp_path / "v_slot_60_rem030.stl"
    mesh_030.export(stl_60_030)
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_INSUFFICIENT_THICKNESS):
        _run_r8_overlay_export(
            stl_path=stl_60_030,
            svg_path=svg_path,
            face_index=int(top_030[0]),
            pocket_depth_mm=0.4,
        )

    pts_043 = [
        [0.7 + dx, y, z]
        for y in (-4.0, 8.0)
        for dx, z in ((-0.5, -60.0), (0.5, -60.0), (0.0, 0.57))
    ]
    mesh_043 = trimesh.boolean.difference(
        [box60, trimesh.convex.convex_hull(np.array(pts_043))],
        engine="manifold",
    )
    top_043 = np.flatnonzero(
        (mesh_043.face_normals[:, 2] > 0.99)
        & (np.abs(mesh_043.triangles_center[:, 2] - 1.0) < 1e-4)
    )
    stl_60_043 = tmp_path / "v_slot_60_rem043.stl"
    mesh_043.export(stl_60_043)
    result, artwork_path = _run_r8_overlay_export(
        stl_path=stl_60_043,
        svg_path=svg_path,
        face_index=int(top_043[0]),
        pocket_depth_mm=0.4,
    )
    out_3mf = Path(result["threemf_path"])
    try:
        assert out_3mf.exists()
        pat_area, occluded_area, through_hole_area = _measure_3mf_occlusion_and_perforation(
            out_3mf
        )
        assert pat_area == pytest.approx(57.6, abs=0.2)
        assert occluded_area == 0.0
        assert through_hole_area == 0.0
    finally:
        out_3mf.unlink(missing_ok=True)
        artwork_path.unlink(missing_ok=True)


def test_r9_p1_3_dispersed_1600_blocks_49152_faces_thickness_performance():
    """R9 P1-3: 1,600 dispersed pattern blocks on a 49,152-face plate stay fast and safe."""
    import time
    import shapely.geometry as sg
    from core.model_surface.assembly import _available_surface_depth_mm

    sub_plate = trimesh.creation.box(extents=(20.0, 20.0, 2.0))
    for _ in range(6):
        sub_plate = sub_plate.subdivide()
    assert len(sub_plate.faces) == 49152

    top_faces = tuple(
        int(i)
        for i in np.flatnonzero(
            (sub_plate.face_normals[:, 2] > 0.99)
            & (np.abs(sub_plate.triangles_center[:, 2] - 1.0) < 1e-4)
        )
    )
    footprint = build_surface_footprint(sub_plate, top_faces)

    step = 20.0 / 40.0
    half = step * 0.3
    squares = [
        sg.box(
            -10.0 + (ix + 0.5) * step - half,
            -10.0 + (iy + 0.5) * step - half,
            -10.0 + (ix + 0.5) * step + half,
            -10.0 + (iy + 0.5) * step + half,
        )
        for ix in range(40)
        for iy in range(40)
    ]
    dispersed = sg.MultiPolygon(squares)

    t0 = time.perf_counter()
    depth = _available_surface_depth_mm(
        sub_plate,
        footprint,
        pocket_depth_mm=0.4,
        polygon=dispersed,
    )
    elapsed = time.perf_counter() - t0
    assert depth == pytest.approx(2.0, abs=1e-4)
    assert elapsed < 1.0

    # Verify per-component safety check is preserved: a tiny foreign shell over one block is rejected.
    target_cx = -10.0 + (37 + 0.5) * step
    target_cy = -10.0 + (29 + 0.5) * step
    intruder = trimesh.creation.box(extents=(0.2, 0.2, 0.5)).apply_translation(
        (target_cx, target_cy, 1.251)
    )
    combined = trimesh.util.concatenate([sub_plate, intruder])
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_THICKNESS_UNKNOWN):
        _available_surface_depth_mm(
            combined,
            footprint,
            pocket_depth_mm=0.4,
            polygon=dispersed,
        )


def test_r10_p1_1_same_shell_near_clearance_thin_cantilever_and_controls(tmp_path):
    """R10 P1-1: Same-shell 0.0005 mm clearance thin cantilever is rejected (concat & pre-unioned),
    foreign-shell control is rejected, and outside-pattern control passes without truncating the beam.
    """
    from pathlib import Path
    import zipfile

    svg_path = tmp_path / "offset_r10_beam.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
        '<path d="M4 0.5H6V7.7H4Z" fill="#ff0000"/></svg>',
        encoding="utf-8",
    )

    lo = trimesh.creation.box(extents=(20.0, 20.0, 2.0))
    hi = trimesh.creation.box(extents=(20.0, 20.0, 2.0)).apply_translation((15.0, 0.0, 0.25))
    beam = trimesh.creation.box(extents=(10.0, 0.8, 0.001)).apply_translation((1.0, 4.6, 1.001))

    lo_top_faces = np.flatnonzero(
        (lo.face_normals[:, 2] > 0.99)
        & (np.abs(lo.triangles_center[:, 2] - 1.0) < 1e-4)
    )
    lo_face_index = int(lo_top_faces[0])

    # 1a) Same-shell concatenated (Manifold union happens during validation/assembly) -> reject
    concat_stl = tmp_path / "r10_beam_same_shell_concat.stl"
    trimesh.util.concatenate([lo, hi, beam]).export(concat_stl)
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_THICKNESS_UNKNOWN):
        _run_r8_overlay_export(
            stl_path=concat_stl,
            svg_path=svg_path,
            face_index=lo_face_index,
            pocket_depth_mm=0.4,
        )

    # 1b) Same-shell pre-unioned via Manifold into a single watertight solid -> reject
    unioned = trimesh.boolean.union([lo, hi, beam], engine="manifold")
    unioned_top_faces = np.flatnonzero(
        (unioned.face_normals[:, 2] > 0.99)
        & (np.abs(unioned.triangles_center[:, 2] - 1.0) < 1e-4)
        & (unioned.triangles_center[:, 0] < 4.9)
    )
    assert len(unioned_top_faces) > 0
    unioned_stl = tmp_path / "r10_beam_same_shell_unioned.stl"
    unioned.export(unioned_stl)
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_THICKNESS_UNKNOWN):
        _run_r8_overlay_export(
            stl_path=unioned_stl,
            svg_path=svg_path,
            face_index=int(unioned_top_faces[0]),
            pocket_depth_mm=0.4,
        )

    # 2) Foreign-shell control (right end retracted to x=4 so beam is independent of hi) -> reject
    foreign_beam = trimesh.creation.box(extents=(8.0, 0.8, 0.001)).apply_translation(
        (0.0, 4.6, 1.001)
    )
    foreign_stl = tmp_path / "r10_beam_foreign.stl"
    trimesh.util.concatenate([lo, hi, foreign_beam]).export(foreign_stl)
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_THICKNESS_UNKNOWN):
        _run_r8_overlay_export(
            stl_path=foreign_stl,
            svg_path=svg_path,
            face_index=lo_face_index,
            pocket_depth_mm=0.4,
        )

    # 3) Outside-pattern control (beam moved to y=-7.0) -> pass, beam not truncated
    outside_beam = trimesh.creation.box(extents=(10.0, 0.8, 0.001)).apply_translation(
        (1.0, -7.0, 1.001)
    )
    outside_stl = tmp_path / "r10_beam_outside.stl"
    trimesh.util.concatenate([lo, hi, outside_beam]).export(outside_stl)
    result, artwork_path = _run_r8_overlay_export(
        stl_path=outside_stl,
        svg_path=svg_path,
        face_index=lo_face_index,
        pocket_depth_mm=0.4,
    )
    out_3mf = Path(result["threemf_path"])
    try:
        assert out_3mf.exists()
        assert zipfile.is_zipfile(out_3mf)
        pat_area, occluded_area, through_hole_area = _measure_3mf_occlusion_and_perforation(
            out_3mf
        )
        assert pat_area > 0.0
        assert occluded_area == 0.0
        assert through_hole_area == 0.0

        loaded_scene = trimesh.load(out_3mf, force="scene")
        base_meshes = [
            geom
            for name, geom in loaded_scene.geometry.items()
            if "surface_base" in name.lower() or "base" in name.lower()
        ]
        if not base_meshes:
            base_meshes = [max(loaded_scene.geometry.values(), key=lambda g: abs(g.volume))]
        base_out = trimesh.util.concatenate(base_meshes)
        # In print-down coordinates, the beam sits in the thin slab just below z = -0.7505
        # and its exposed overhang must span the full 9.0 mm (from x=10 to x=19), not truncated to 15.5.
        beam_verts = base_out.vertices[
            (base_out.vertices[:, 2] >= -0.752) & (base_out.vertices[:, 2] <= -0.7503)
        ]
        assert len(beam_verts) > 0
        beam_x_span = float(beam_verts[:, 0].max() - beam_verts[:, 0].min())
        assert beam_x_span >= 8.99
    finally:
        out_3mf.unlink(missing_ok=True)
        artwork_path.unlink(missing_ok=True)


@pytest.mark.parametrize(
    ("rim_offset", "groove_depth", "expected"),
    [
        (0.00055, 0.0, 1.5),
        (0.0004, 0.5, 1.0),
        (0.0004, 0.8, 0.7),
        (0.0008, 0.0, 0.0),  # A real taper, despite a normal component below 0.001.
        (0.012, 0.0, 0.0),
    ],
)
def test_stl_curved_rim_preserves_local_back_wall_depth(
    tmp_path, rim_offset, groove_depth, expected,
):
    from core.model_surface.assembly import _available_surface_depth_mm

    # A float32 STL with a slightly misaligned circular rim and a narrow back groove.
    profile = [(0, 0)]
    if groove_depth:
        profile.extend([(6, 0), (6, groove_depth), (6.2, groove_depth), (6.2, 0)])
    profile.extend([(10 - rim_offset, 0), (10, 1.5), (0, 1.5)])
    path = tmp_path / "rim.stl"
    trimesh.creation.revolve(profile, sections=64).export(path)
    mesh = load_model_surface_mesh(path).mesh
    top = tuple(np.flatnonzero(mesh.face_normals[:, 2] > 0.99).tolist())
    footprint = build_surface_footprint(mesh, top)
    assert _available_surface_depth_mm(mesh, footprint) == pytest.approx(expected, abs=1e-5)


def test_r10_p1_2_sloped_hole_wall_shared_vertices_and_controls(tmp_path):
    """R10 P1-2: Downward-flaring rectangular through-hole walls sharing vertices with the
    selected surface are checked analytically without any -0.01 slope cutoff.
    """
    from pathlib import Path
    import zipfile
    from core.model_surface.validation import MODEL_SURFACE_INSUFFICIENT_THICKNESS

    def _make_sloped_hole(slope: float) -> tuple[trimesh.Trimesh, int]:
        plug = trimesh.creation.box(extents=(1.0, 6.0, 4.0)).apply_translation((0.7, 2.0, 0.0))
        verts = plug.vertices.copy()
        verts[:, 0] += slope * (1.0 - verts[:, 2]) * np.sign(verts[:, 0] - 0.7)
        plug = trimesh.Trimesh(vertices=verts, faces=plug.faces.copy(), process=False)
        mesh = trimesh.boolean.difference(
            [trimesh.creation.box(extents=(20.0, 20.0, 2.0)), plug],
            engine="manifold",
        )
        top_faces = np.flatnonzero(
            (mesh.face_normals[:, 2] > 0.99)
            & (np.abs(mesh.triangles_center[:, 2] - 1.0) < 1e-4)
        )
        return mesh, int(top_faces[0])

    svg_close = tmp_path / "sloped_hole_close.svg"
    svg_close.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
        '<path d="M4 0.5H5.0995V7.7H4Z" fill="#ff0000"/></svg>',
        encoding="utf-8",
    )
    svg_retracted = tmp_path / "sloped_hole_retracted.svg"
    svg_retracted.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
        '<path d="M4 0.5H5.095V7.7H4Z" fill="#ff0000"/></svg>',
        encoding="utf-8",
    )

    # 1) s=0.008 (nw ≈ -0.008) with close path -> must reject (available ≈ 0.1282 < 0.42)
    mesh_008, top_008 = _make_sloped_hole(0.008)
    stl_008 = tmp_path / "sloped_hole_008.stl"
    mesh_008.export(stl_008)
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_INSUFFICIENT_THICKNESS):
        _run_r8_overlay_export(
            stl_path=stl_008,
            svg_path=svg_close,
            face_index=top_008,
            pocket_depth_mm=0.4,
        )

    # 2) s=0.012 (nw ≈ -0.012) with close path -> must reject (available ≈ 0.0854 < 0.42)
    mesh_012, top_012 = _make_sloped_hole(0.012)
    stl_012 = tmp_path / "sloped_hole_012.stl"
    mesh_012.export(stl_012)
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_INSUFFICIENT_THICKNESS):
        _run_r8_overlay_export(
            stl_path=stl_012,
            svg_path=svg_close,
            face_index=top_012,
            pocket_depth_mm=0.4,
        )

    # 3a) s=0.0 (vertical hole wall) with close path -> must pass, 0 perforation, euler_number == 0
    mesh_000, top_000 = _make_sloped_hole(0.0)
    stl_000 = tmp_path / "sloped_hole_000.stl"
    mesh_000.export(stl_000)
    res_000, art_000 = _run_r8_overlay_export(
        stl_path=stl_000,
        svg_path=svg_close,
        face_index=top_000,
        pocket_depth_mm=0.4,
    )
    out_000 = Path(res_000["threemf_path"])
    try:
        assert out_000.exists() and zipfile.is_zipfile(out_000)
        pat_area, occluded_area, through_hole_area = _measure_3mf_occlusion_and_perforation(
            out_000
        )
        assert pat_area > 0.0
        assert occluded_area == 0.0
        assert through_hole_area == 0.0
        objs_000 = _read_3mf_object_meshes(out_000)
        base_000 = objs_000["surface_base"]
        assert base_000.is_watertight
        assert base_000.euler_number == 0
    finally:
        out_000.unlink(missing_ok=True)
        art_000.unlink(missing_ok=True)

    # 3b) s=0.008 with retracted path H5.095 -> must pass, 0 perforation, euler_number == 0
    res_ret, art_ret = _run_r8_overlay_export(
        stl_path=stl_008,
        svg_path=svg_retracted,
        face_index=top_008,
        pocket_depth_mm=0.4,
    )
    out_ret = Path(res_ret["threemf_path"])
    try:
        assert out_ret.exists() and zipfile.is_zipfile(out_ret)
        pat_area, occluded_area, through_hole_area = _measure_3mf_occlusion_and_perforation(
            out_ret
        )
        assert pat_area > 0.0
        assert occluded_area == 0.0
        assert through_hole_area == 0.0
        objs_ret = _read_3mf_object_meshes(out_ret)
        base_ret = objs_ret["surface_base"]
        assert base_ret.is_watertight
        assert base_ret.euler_number == 0
    finally:
        out_ret.unlink(missing_ok=True)
        art_ret.unlink(missing_ok=True)
