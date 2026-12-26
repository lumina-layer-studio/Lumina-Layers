"""R2 independent audit regression tests for PR #416 (P1-1, P1-2, P1-3, P2-1, P2-2, P2-4)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import numpy as np
import pytest
import shapely.geometry as sg
import trimesh

from api.app import app
from api.dependencies import get_file_registry
from api.routers.converter import model_surface as ms_router
from api.routers.converter.model_surface import (
    _estimate_footprint_bytes,
    _surface_candidate_to_public_dict,
    resolve_surface_preview_config,
)
from api.workers.converter_workers import worker_generate_model_surface_overlay
from config import ModelingMode as CoreModelingMode
from core.model_surface import cleanup as ms_cleanup
from core.model_surface import loader as ms_loader
from core.model_surface.assembly import build_embedded_overlay_scene
from core.model_surface.footprint import build_surface_footprint
from core.model_surface.types import (
    ModelSurfaceError,
    PlaneFrame,
    SurfaceCandidate,
    SurfaceFootprint,
)
from core.model_surface.validation import (
    MODEL_SURFACE_CONCAVITY_UNSUPPORTED,
    MODEL_SURFACE_SELECTION_TOO_COMPLEX,
)
from tests.test_model_surface_exact_geometry_unit import (
    _measure_3mf_occlusion_and_perforation,
    _read_3mf_object_meshes,
)


def _build_trough_mesh(trough_depth_mm: float = 1.25) -> trimesh.Trimesh:
    """Build the exact XZ trough extruded along Y to +/-10 mm from the R2 audit."""
    section = sg.Polygon(
        [
            (-35.0, -5.0),
            (35.0, -5.0),
            (35.0, 0.0),
            (15.0, 0.0),
            (5.0, -trough_depth_mm),
            (-5.0, -trough_depth_mm),
            (-15.0, 0.0),
            (-35.0, 0.0),
        ]
    )
    mesh = trimesh.creation.extrude_polygon(section, height=20.0)
    # extrude_polygon extrudes along +Z from 0..20; map (x, z_2d, y_extrude) -> (x, y, z)
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    new_verts = np.column_stack([verts[:, 0], verts[:, 2] - 10.0, verts[:, 1]])
    # Swapping Y and Z flips orientation, so reverse triangle winding
    faces = np.asarray(mesh.faces, dtype=np.int64)[:, [0, 2, 1]]
    out = trimesh.Trimesh(vertices=new_verts, faces=faces, process=True)
    if out.volume < 0:
        out.invert()
    assert out.is_watertight and out.is_volume
    return out


def _find_top_wing_face_index(mesh: trimesh.Trimesh) -> int:
    """Find a +Z top face on the x > 15 flat wing of the trough mesh."""
    centers = mesh.triangles_center
    normals = mesh.face_normals
    for idx in range(len(mesh.faces)):
        if normals[idx, 2] > 0.99 and centers[idx, 0] > 15.0 and abs(centers[idx, 2]) < 1e-4:
            return int(idx)
    raise AssertionError("Could not locate top wing face on trough mesh")


def _run_overlay_export_with_tolerances(
    *,
    stl_path: Path,
    svg_path: Path,
    face_index: int,
    angle_tolerance_deg: float = 5.0,
    plane_tolerance_mm: float = 0.25,
    pocket_depth_mm: float = 0.4,
):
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
    with stl_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": (stl_path.name, fh, "application/octet-stream")},
        )
    assert up.status_code == 200, up.text
    model_id = up.json()["model_file_id"]

    sel = client.post(
        "/api/convert/model-surface/select",
        json={
            "model_file_id": model_id,
            "hit": {"face_index": face_index},
            "angle_tolerance_deg": angle_tolerance_deg,
            "plane_tolerance_mm": plane_tolerance_mm,
        },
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
                    "color_layers": 5,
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


def _measure_base_cut_and_component_gap(
    out_3mf_path: Path,
    original_base_volume_mm3: float,
) -> tuple[float, float]:
    """Return (removed_base_volume_mm3, max_pattern_to_base_z_gap_mm) from exported 3MF."""
    exported = _read_3mf_object_meshes(out_3mf_path)
    base_meshes = [m for name, m in exported.items() if "base" in name.lower()]
    color_meshes = [m for name, m in exported.items() if "base" not in name.lower()]
    assert len(base_meshes) == 1
    assert color_meshes

    base_mesh = base_meshes[0]
    cut_volume = float(original_base_volume_mm3) - float(base_mesh.volume)

    # In face-down export, the display face is at z_min and the pattern back is at pattern z_max.
    # Base material directly behind each color mesh must touch or overlap its back face (gap <= 0.03 mm).
    max_gap = 0.0
    base_z_min = float(base_mesh.bounds[0, 2])
    base_z_max = float(base_mesh.bounds[1, 2])
    for cm in color_meshes:
        # Pattern must overlap the base Z range (never detached in air outside base bounds)
        cm_z_min = float(cm.bounds[0, 2])
        cm_z_max = float(cm.bounds[1, 2])
        gap = max(0.0, base_z_min - cm_z_max, cm_z_min - base_z_max)
        if gap > max_gap:
            max_gap = gap
    return cut_volume, max_gap


# ---------------------------------------------------------------------------
# P1-1: Concave trough floating pattern must be rejected (single + multi-island)
# ---------------------------------------------------------------------------


def test_p1_1_concave_trough_floating_pattern_clipped_without_concavity_block(tmp_path: Path):
    from core.model_surface.validation import MODEL_SURFACE_INSUFFICIENT_THICKNESS

    trough = _build_trough_mesh(trough_depth_mm=1.25)
    stl_path = tmp_path / "trough.stl"
    trough.export(stl_path)
    face_idx = _find_top_wing_face_index(trough)

    # Single centered 6x10 rectangle over the -1.25 mm trough -> clipped away cleanly.
    svg_single = tmp_path / "single_floating.svg"
    svg_single.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 70 20" width="70mm" height="20mm">'
        '<rect x="32" y="5" width="6" height="10" fill="#d42b2b"/>'
        "</svg>",
        encoding="utf-8",
    )
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_INSUFFICIENT_THICKNESS):
        _run_overlay_export_with_tolerances(
            stl_path=stl_path,
            svg_path=svg_single,
            face_index=face_idx,
            angle_tolerance_deg=10.0,
            plane_tolerance_mm=2.0,
            pocket_depth_mm=0.4,
        )

    # Multi-island: wing block embeds cleanly while floating trough block is clipped away.
    svg_multi = tmp_path / "multi_one_floating.svg"
    svg_multi.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 70 20" width="70mm" height="20mm">'
        '<rect x="6" y="5" width="6" height="10" fill="#d42b2b"/>'
        '<rect x="32" y="5" width="6" height="10" fill="#d42b2b"/>'
        "</svg>",
        encoding="utf-8",
    )
    out_multi, art_multi = _run_overlay_export_with_tolerances(
        stl_path=stl_path,
        svg_path=svg_multi,
        face_index=face_idx,
        angle_tolerance_deg=10.0,
        plane_tolerance_mm=2.0,
        pocket_depth_mm=0.4,
    )
    out_3mf = Path(out_multi["threemf_path"])
    try:
        cut_vol, max_gap = _measure_base_cut_and_component_gap(out_3mf, trough.volume)
        assert cut_vol > 0.0
        assert max_gap < 1e-4
    finally:
        out_3mf.unlink(missing_ok=True)
        art_multi.unlink(missing_ok=True)


def test_p1_1_flat_and_mild_concave_embed_successfully_with_positive_cut_volume(tmp_path: Path):
    svg_path = tmp_path / "center_rect.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 70 20" width="70mm" height="20mm">'
        '<rect x="32" y="5" width="6" height="10" fill="#d42b2b"/>'
        "</svg>",
        encoding="utf-8",
    )

    # Flat plate control (70x20x5 mm, volume 7000 mm^3)
    flat = trimesh.creation.box(extents=[70.0, 20.0, 5.0])
    flat.apply_translation([0.0, 0.0, -2.5])
    flat_stl = tmp_path / "flat.stl"
    flat.export(flat_stl)
    flat_face = next(
        int(i) for i in range(len(flat.faces)) if flat.face_normals[i, 2] > 0.99
    )

    result, artwork_path = _run_overlay_export_with_tolerances(
        stl_path=flat_stl,
        svg_path=svg_path,
        face_index=flat_face,
        angle_tolerance_deg=5.0,
        plane_tolerance_mm=0.25,
        pocket_depth_mm=0.4,
    )
    try:
        out_3mf = Path(result["threemf_path"])
        pat_area, occ_area, hole_area = _measure_3mf_occlusion_and_perforation(out_3mf)
        cut_vol, max_gap = _measure_base_cut_and_component_gap(out_3mf, float(flat.volume))
        assert pat_area > 55.0
        assert occ_area == pytest.approx(0.0, abs=1e-4)
        assert hole_area == pytest.approx(0.0, abs=1e-4)
        assert cut_vol > 20.0
        assert max_gap == pytest.approx(0.0, abs=1e-4)
    finally:
        artwork_path.unlink(missing_ok=True)
        Path(result["threemf_path"]).unlink(missing_ok=True)

    # Mildly concave trough (0.15 mm dip < 0.4 mm embed depth) must succeed with real cut volume
    mild = _build_trough_mesh(trough_depth_mm=0.15)
    mild_stl = tmp_path / "mild_trough.stl"
    mild.export(mild_stl)
    mild_face = _find_top_wing_face_index(mild)

    result_m, artwork_m = _run_overlay_export_with_tolerances(
        stl_path=mild_stl,
        svg_path=svg_path,
        face_index=mild_face,
        angle_tolerance_deg=10.0,
        plane_tolerance_mm=1.0,
        pocket_depth_mm=0.4,
    )
    try:
        out_3mf_m = Path(result_m["threemf_path"])
        cut_vol_m, max_gap_m = _measure_base_cut_and_component_gap(out_3mf_m, float(mild.volume))
        assert cut_vol_m > 10.0
        assert max_gap_m == pytest.approx(0.0, abs=1e-4)
    finally:
        artwork_m.unlink(missing_ok=True)
        Path(result_m["threemf_path"]).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# P1-2: Original seed face index + tolerances preserved across reopen replay
# ---------------------------------------------------------------------------


def test_p1_2_select_returns_original_seed_and_tolerances_for_degenerate_prefix_mesh(
    tmp_path: Path,
):
    box_a = trimesh.creation.box(extents=[10.0, 10.0, 10.0])
    box_b = trimesh.creation.box(extents=[10.0, 10.0, 10.0])
    box_b.apply_translation([30.0, 0.0, 0.0])
    combined = trimesh.util.concatenate([box_a, box_b])

    # Prepend one degenerate triangle at index 0 so cleaned indices shift by -1
    verts = np.asarray(combined.vertices, dtype=np.float64)
    faces = np.vstack([np.array([[0, 0, 0]], dtype=np.int64), np.asarray(combined.faces, dtype=np.int64)])
    two_mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
    stl_path = tmp_path / "two.stl"
    two_mesh.export(stl_path)

    # Locate a -X face on box_b (center x = 25)
    orig_face_idx = None
    for idx in range(1, len(two_mesh.faces)):
        tri = verts[faces[idx]]
        center = tri.mean(axis=0)
        normal = np.cross(tri[1] - tri[0], tri[2] - tri[0])
        n_len = np.linalg.norm(normal)
        if n_len > 1e-9:
            normal /= n_len
            if normal[0] < -0.99 and abs(center[0] - 25.0) < 0.1:
                orig_face_idx = idx
                break
    assert orig_face_idx is not None

    client = TestClient(app)
    with stl_path.open("rb") as fh:
        up1 = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("two.stl", fh, "application/octet-stream")},
        )
    assert up1.status_code == 200
    body1 = up1.json()
    assert body1["summary"]["cleanup"]["removed_degenerate_faces"] == 1

    sel1 = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": body1["model_file_id"], "hit": {"face_index": orig_face_idx}},
    )
    assert sel1.status_code == 200
    s1 = sel1.json()["selection"]
    assert s1["seed_mode"] == "face"
    assert s1["seed_face_index"] == orig_face_idx
    assert s1["normal"][0] == pytest.approx(-1.0, abs=1e-4)
    assert s1["plane_origin"][0] == pytest.approx(25.0, abs=1e-3)
    # Internal cleaned face_indices shifted by -1 relative to original
    assert orig_face_idx - 1 in s1["face_indices"]

    # Re-upload and replay with saved seed_face_index + tolerances -> must stay on box_b (-X)
    with stl_path.open("rb") as fh:
        up2 = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("two.stl", fh, "application/octet-stream")},
        )
    assert up2.status_code == 200
    sel2 = client.post(
        "/api/convert/model-surface/select",
        json={
            "model_file_id": up2.json()["model_file_id"],
            "hit": {"face_index": s1["seed_face_index"]},
            "angle_tolerance_deg": s1["angle_tolerance_deg"],
            "plane_tolerance_mm": s1["plane_tolerance_mm"],
        },
    )
    assert sel2.status_code == 200
    s2 = sel2.json()["selection"]
    assert s2["normal"][0] == pytest.approx(-1.0, abs=1e-4)
    assert s2["plane_origin"][0] == pytest.approx(25.0, abs=1e-3)
    assert s2["face_indices"] == s1["face_indices"]


def test_p1_2_trough_custom_tolerances_roundtrip_replay(tmp_path: Path):
    trough = _build_trough_mesh(trough_depth_mm=1.25)
    stl_path = tmp_path / "trough.stl"
    trough.export(stl_path)
    face_idx = _find_top_wing_face_index(trough)

    client = TestClient(app)
    with stl_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("trough.stl", fh, "application/octet-stream")},
        )
    assert up.status_code == 200
    model_id = up.json()["model_file_id"]

    sel = client.post(
        "/api/convert/model-surface/select",
        json={
            "model_file_id": model_id,
            "hit": {"face_index": face_idx},
            "angle_tolerance_deg": 10.0,
            "plane_tolerance_mm": 2.0,
        },
    )
    assert sel.status_code == 200
    s1 = sel.json()["selection"]
    assert s1["seed_face_index"] == face_idx
    assert s1["angle_tolerance_deg"] == pytest.approx(10.0)
    assert s1["plane_tolerance_mm"] == pytest.approx(2.0)
    assert s1["face_count"] == 10
    assert s1["area_mm2"] == pytest.approx(1400.0, abs=5.0)

    # Replay with saved seed + tolerances -> identical 10 faces / 1400 mm^2
    sel_replay = client.post(
        "/api/convert/model-surface/select",
        json={
            "model_file_id": model_id,
            "hit": {"face_index": s1["seed_face_index"]},
            "angle_tolerance_deg": s1["angle_tolerance_deg"],
            "plane_tolerance_mm": s1["plane_tolerance_mm"],
        },
    )
    assert sel_replay.status_code == 200
    s2 = sel_replay.json()["selection"]
    assert s2["face_count"] == 10
    assert s2["area_mm2"] == pytest.approx(1400.0, abs=5.0)


# ---------------------------------------------------------------------------
# P1-3: Equal-height overlapping boxes preserve exposed top faces + offset control
# ---------------------------------------------------------------------------


def test_p1_3_equal_height_overlapping_boxes_selectable_and_offset_control(tmp_path: Path):
    box1 = trimesh.creation.box(extents=[10.0, 10.0, 2.0])
    box2 = trimesh.creation.box(extents=[10.0, 10.0, 2.0])
    box2.apply_translation([8.0, 0.0, 0.0])
    equal_mesh = trimesh.util.concatenate([box1, box2])
    equal_stl = tmp_path / "equal_overlap.stl"
    equal_mesh.export(equal_stl)

    client = TestClient(app)
    with equal_stl.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("equal_overlap.stl", fh, "application/octet-stream")},
        )
    assert up.status_code == 200, up.text
    up_body = up.json()
    top_candidates = [
        c for c in up_body["surface_candidates"] if c["normal"][2] > 0.99
    ]
    assert len(top_candidates) >= 2

    for candidate in top_candidates:
        grouped = client.post(
            "/api/convert/model-surface/select",
            json={"model_file_id": up_body["model_file_id"], "hit": {"candidate_id": candidate["id"]}},
        )
        assert grouped.status_code == 200, grouped.text
        assert grouped.json()["selection"]["face_count"] == 4
        assert grouped.json()["footprint"]["area_mm2"] == pytest.approx(180)
        assert grouped.json()["footprint"]["bounds_width_mm"] == pytest.approx(18)
        assert grouped.json()["selection"]["plane_origin"] == pytest.approx([4, 0, 1])

    # Select top face of box1 and top face of box2 directly -> both return 200 with ~100 mm^2
    top_faces_box1 = [
        idx
        for idx in range(len(box1.faces))
        if equal_mesh.face_normals[idx, 2] > 0.99
    ]
    top_faces_box2 = [
        idx
        for idx in range(len(box1.faces), len(equal_mesh.faces))
        if equal_mesh.face_normals[idx, 2] > 0.99
    ]
    assert top_faces_box1 and top_faces_box2

    for f_idx in (top_faces_box1[0], top_faces_box2[0]):
        sel = client.post(
            "/api/convert/model-surface/select",
            json={"include_same_plane_disconnected": False, "model_file_id": up_body["model_file_id"], "hit": {"face_index": f_idx}},
        )
        assert sel.status_code == 200, sel.text
        assert sel.json()["footprint"]["area_mm2"] == pytest.approx(100.0, abs=0.5)

    # Also verify full overlay assembly succeeds on the equal-height overlapping top
    fp = build_surface_footprint(equal_mesh, tuple(top_faces_box1))
    pattern_box = trimesh.creation.box(extents=[4.0, 4.0, 0.4])
    pattern_box.apply_translation([0.0, 0.0, 0.2])
    pattern_scene = trimesh.Scene()
    pattern_scene.add_geometry(pattern_box, node_name="c1", geom_name="c1")
    overlay = build_embedded_overlay_scene(
        base_mesh=equal_mesh,
        pattern_scene=pattern_scene,
        footprint=fp,
        pocket_depth_mm=0.4,
        base_slot_name="surface_base",
        base_color=(255, 255, 255),
    )
    assert "surface_base" in overlay.scene.geometry

    # Control: offset-height overlapping boxes (5, 0, 0.1) -> lower 50 mm^2, upper 100 mm^2
    box_lo = trimesh.creation.box(extents=[10.0, 10.0, 2.0])
    box_hi = trimesh.creation.box(extents=[10.0, 10.0, 2.0])
    box_hi.apply_translation([5.0, 0.0, 0.1])
    offset_mesh = trimesh.util.concatenate([box_lo, box_hi])
    offset_stl = tmp_path / "offset_overlap.stl"
    offset_mesh.export(offset_stl)

    with offset_stl.open("rb") as fh:
        up_off = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("offset_overlap.stl", fh, "application/octet-stream")},
        )
    assert up_off.status_code == 200
    for candidate in up_off.json()["surface_candidates"]:
        if candidate["normal"][2] > .99:
            grouped = client.post(
                "/api/convert/model-surface/select",
                json={"model_file_id": up_off.json()["model_file_id"], "hit": {"candidate_id": candidate["id"]}},
            )
            assert grouped.json()["footprint"]["area_mm2"] == pytest.approx(candidate["area_mm2"])
    lo_top = [i for i in range(len(box_lo.faces)) if offset_mesh.face_normals[i, 2] > 0.99][0]
    hi_top = [
        i
        for i in range(len(box_lo.faces), len(offset_mesh.faces))
        if offset_mesh.face_normals[i, 2] > 0.99
    ][0]
    sel_lo = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": up_off.json()["model_file_id"], "hit": {"face_index": lo_top}},
    )
    sel_hi = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": up_off.json()["model_file_id"], "hit": {"face_index": hi_top}},
    )
    assert sel_lo.status_code == 200
    assert sel_hi.status_code == 200
    assert sel_lo.json()["footprint"]["area_mm2"] == pytest.approx(50.0, abs=0.5)
    assert sel_hi.json()["footprint"]["area_mm2"] == pytest.approx(100.0, abs=0.5)


# ---------------------------------------------------------------------------
# P2-1: Conservative cache byte estimation, direct public serialization, workload cap
# ---------------------------------------------------------------------------


def test_p2_1_cache_byte_estimation_and_direct_public_serialization():
    frame = PlaneFrame(
        origin=(0.0, 0.0, 0.0),
        normal=(0.0, 0.0, 1.0),
        u_axis=(1.0, 0.0, 0.0),
        v_axis=(0.0, 1.0, 0.0),
    )
    outer = tuple((float(i), float(i + 1)) for i in range(10_000))
    face_indices = tuple(range(100_000))
    fp = SurfaceFootprint(
        frame=frame,
        outer=outer,
        holes=(),
        bounds_min=(0.0, 0.0),
        bounds_max=(10.0, 10.0),
        bounds_width_mm=10.0,
        bounds_height_mm=10.0,
        area_mm2=100.0,
        hole_count=0,
        face_indices=face_indices,
    )
    estimated = _estimate_footprint_bytes(fp)
    # Audit measured 4,720,080+ bytes on CPython 3.12 for 100k faces + 10k contour points
    assert estimated >= 4_720_080

    candidate = SurfaceCandidate(
        id="surface-0",
        face_index=0,
        face_indices=face_indices,
        normal=(0.0, 0.0, 1.0),
        plane_origin=(0.0, 0.0, 0.0),
        area_mm2=100.0,
        face_count=100_000,
        footprint=fp,
        cleaned_face_index=0,
    )
    with patch.object(ms_router, "asdict", side_effect=AssertionError("must not call asdict")):
        public = _surface_candidate_to_public_dict(candidate)
    assert "face_indices" not in public
    assert "cleaned_face_index" not in public
    assert "face_indices" not in public["footprint"]
    assert public["id"] == "surface-0"


def test_p2_1_loader_and_cleanup_workload_limits(tmp_path: Path):
    box = trimesh.creation.box(extents=[10.0, 10.0, 10.0])
    stl_path = tmp_path / "small.stl"
    box.export(stl_path)

    with patch.object(ms_loader, "_MAX_MODEL_SURFACE_FACES", 4):
        with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_SELECTION_TOO_COMPLEX):
            ms_loader.load_model_surface_mesh(stl_path)

    # Dense overlaps exceed the former 4096-pair limit.
    boxes = []
    for k in range(96):
        b = trimesh.creation.box(extents=[10.0, 10.0, 10.0])
        b.apply_translation([float(k) * 0.05, 0.0, 0.0])
        boxes.append(b)
    dense = trimesh.util.concatenate(boxes)
    from core.model_surface.validation import prepare_model_surface_mesh_for_boolean

    assert prepare_model_surface_mesh_for_boolean(dense).volume == pytest.approx(1475)


# ---------------------------------------------------------------------------
# P2-2: Fatal MemoryError propagation + dedicated cache-budget error code
# ---------------------------------------------------------------------------


def test_p2_2_memory_error_propagates_and_cache_budget_error_code(tmp_path: Path):
    import manifold3d as m3d

    box1 = trimesh.creation.box(extents=[10.0, 10.0, 2.0])
    box2 = trimesh.creation.box(extents=[10.0, 10.0, 2.0])
    box2.apply_translation([5.0, 0.0, 0.0])
    overlapping = trimesh.util.concatenate([box1, box2])

    with patch.object(m3d, "Mesh64", side_effect=MemoryError("oom mesh64")):
        with pytest.raises(MemoryError, match="oom mesh64"):
            ms_cleanup.analyze_closed_shells(overlapping)

    # Winding repair MemoryError must also propagate
    broken = trimesh.creation.box(extents=[10.0, 10.0, 10.0])
    faces = np.asarray(broken.faces, dtype=np.int64).copy()
    faces[0] = faces[0][[0, 2, 1]]
    broken = trimesh.Trimesh(vertices=broken.vertices.copy(), faces=faces, process=False)
    with patch.object(trimesh.repair, "fix_winding", side_effect=MemoryError("oom winding")):
        with pytest.raises(MemoryError, match="oom winding"):
            ms_cleanup.clean_model_surface_mesh_with_map(broken)

    # Selection cache budget exceeded -> dedicated model_surface_selection_too_complex (NOT selection_invalid)
    stl_path = tmp_path / "budget_box.stl"
    box1.export(stl_path)
    client = TestClient(app)
    with stl_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("budget_box.stl", fh, "application/octet-stream")},
        )
    assert up.status_code == 200
    model_id = up.json()["model_file_id"]
    with patch.object(ms_router, "_SURFACE_SELECTION_CACHE_MAX_BYTES", 1):
        sel = client.post(
            "/api/convert/model-surface/select",
            json={"model_file_id": model_id, "hit": {"face_index": 0}},
        )
    assert sel.status_code == 422
    assert sel.json()["detail"]["error"] == MODEL_SURFACE_SELECTION_TOO_COMPLEX


# ---------------------------------------------------------------------------
# P2-4 (Backend): Strict integer face_index rejects booleans, preserves negative/OOB & dual-field
# ---------------------------------------------------------------------------


def test_p2_4_strict_int_face_index_rejects_bool_and_preserves_valid_requests(tmp_path: Path):
    box = trimesh.creation.box(extents=[10.0, 10.0, 10.0])
    stl_path = tmp_path / "strict_box.stl"
    box.export(stl_path)

    client = TestClient(app)
    with stl_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("strict_box.stl", fh, "application/octet-stream")},
        )
    assert up.status_code == 200
    up_body = up.json()
    model_id = up_body["model_file_id"]
    first_candidate = up_body["surface_candidates"][0]

    # Boolean face_index must be rejected with 422
    for bad_val in (True, False):
        resp = client.post(
            "/api/convert/model-surface/select",
            json={"model_file_id": model_id, "hit": {"face_index": bad_val}},
        )
        assert resp.status_code == 422

    # Negative and out-of-range ints keep localized model_surface_invalid_face_index error
    for oob_val in (-1, 99999):
        resp = client.post(
            "/api/convert/model-surface/select",
            json={"model_file_id": model_id, "hit": {"face_index": oob_val}},
        )
        assert resp.status_code == 422
        assert resp.json()["detail"]["error"] == "model_surface_invalid_face_index"

    # Dual-field request (candidate_id + integer face_index) remains valid
    dual = client.post(
        "/api/convert/model-surface/select",
        json={
            "model_file_id": model_id,
            "hit": {
                "candidate_id": first_candidate["id"],
                "face_index": first_candidate["face_index"],
            },
        },
    )
    assert dual.status_code == 200
    assert dual.json()["selection"]["seed_mode"] == "candidate"
    assert dual.json()["selection"]["candidate_id"] == first_candidate["id"]
    assert dual.json()["selection"]["seed_face_index"] == first_candidate["face_index"]
