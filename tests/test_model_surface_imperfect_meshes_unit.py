from __future__ import annotations

import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient
from PIL import Image

from api.app import app
from api.dependencies import get_file_registry
from api.file_registry import FileRegistry
from core.model_surface.artwork import SurfacePlacement, render_surface_artwork
from core.model_surface.cleanup import clean_model_surface_mesh
from core.model_surface.footprint import build_surface_footprint
from core.model_surface.loader import load_model_surface_mesh
from core.model_surface.selection import (
    list_planar_surface_candidates,
    select_planar_component,
)
from core.model_surface.types import (
    MODEL_SURFACE_ARTWORK_NO_OVERLAP,
    ModelSurfaceError,
    SurfaceFootprint,
)
from core.model_surface.validation import (
    MODEL_SURFACE_AREA_TOO_SMALL,
    MODEL_SURFACE_INVALID_FACE_INDEX,
    MODEL_SURFACE_MESH_NOT_VOLUME,
    MODEL_SURFACE_MESH_NOT_WATERTIGHT,
    MODEL_SURFACE_MULTI_ISLAND_UNSUPPORTED,
    MODEL_SURFACE_NO_PLANAR_REGION,
    MODEL_SURFACE_THICKNESS_UNKNOWN,
    prepare_model_surface_mesh_for_boolean,
    validate_model_surface_mesh_for_boolean,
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


def _subdivided_box(extents=(40.0, 30.0, 6.0), subdivisions: int = 2) -> trimesh.Trimesh:
    mesh = trimesh.creation.box(extents=extents)
    for _ in range(subdivisions):
        mesh = mesh.subdivide()
    return mesh


def test_category1_unwelded_stl_vertices_with_micro_jitter_weld_and_select(tmp_path):
    """Category 1: Independent STL triangles with float32-like 5e-5 mm seam jitter."""
    clean_box = _subdivided_box(extents=(40.0, 30.0, 6.0), subdivisions=1)
    rng = np.random.default_rng(28801)
    # Explode every face into unshared vertices and add 4e-5 mm seam jitter
    # (exceeds trimesh's 1e-8 merge tolerance, mimicking real ASCII STL exports).
    exploded_verts = clean_box.vertices[clean_box.faces].reshape(-1, 3)
    exploded_verts = exploded_verts + rng.uniform(-2e-5, 2e-5, size=exploded_verts.shape)
    exploded_faces = np.arange(len(exploded_verts), dtype=np.int64).reshape(-1, 3)
    broken = trimesh.Trimesh(vertices=exploded_verts, faces=exploded_faces, process=False)
    assert broken.is_watertight is False

    stl_path = tmp_path / "unwelded_jitter.stl"
    broken.export(stl_path)

    loaded = load_model_surface_mesh(stl_path)
    assert loaded.summary.is_watertight is True
    assert loaded.summary.cleanup is not None
    assert loaded.summary.cleanup["welded_vertices"] > 0
    assert loaded.summary.extents_mm == pytest.approx((40.0, 30.0, 6.0), abs=1e-3)
    validate_model_surface_mesh_for_boolean(loaded.mesh)

    top_face = int(np.argmax(loaded.mesh.face_normals[:, 2]))
    selection = select_planar_component(loaded.mesh, top_face)
    assert selection.area_mm2 == pytest.approx(1200.0, rel=1e-3)
    assert selection.face_count > 2


def test_category2_normal_jitter_triangulated_plane_selects_full_surface():
    """Category 2: Triangulated flat face with 1.5-3 deg normal jitter from export noise."""
    mesh = _subdivided_box(extents=(40.0, 30.0, 6.0), subdivisions=2)
    vertices = mesh.vertices.copy()
    max_z = float(vertices[:, 2].max())
    rng = np.random.default_rng(28802)
    # Perturb interior top-face vertices in Z by +/- 0.08 mm (creates ~1.5-3 deg normal jitter).
    interior_top = (
        (np.abs(vertices[:, 2] - max_z) < 1e-6)
        & (np.abs(vertices[:, 0]) < 19.5)
        & (np.abs(vertices[:, 1]) < 14.5)
    )
    vertices[interior_top, 2] += rng.uniform(-0.08, 0.08, size=int(np.count_nonzero(interior_top)))
    jittered = trimesh.Trimesh(vertices=vertices, faces=mesh.faces, process=False)

    top_faces = np.flatnonzero(jittered.face_normals[:, 2] > 0.9)
    seed_face = int(top_faces[0])

    # Default tolerant selection (5 deg, 0.25 mm) selects the entire noisy top plate.
    tolerant_selection = select_planar_component(jittered, seed_face)
    assert tolerant_selection.face_count == len(top_faces)
    assert tolerant_selection.area_mm2 == pytest.approx(1200.0, rel=0.02)

    # Strict user-configured tolerance (0.5 deg, 0.02 mm) stays selective.
    strict_selection = select_planar_component(
        jittered,
        seed_face,
        angle_tolerance_deg=0.5,
        plane_tolerance_mm=0.02,
    )
    assert strict_selection.face_count < tolerant_selection.face_count


def test_category3_gently_curved_phone_case_back_with_adjustable_tolerance(
    tmp_path,
    client: TestClient,
):
    """Category 3: Gently arched/cambered surface selectable with user-adjustable tolerance."""
    mesh = _subdivided_box(extents=(50.0, 30.0, 6.0), subdivisions=2)
    vertices = mesh.vertices.copy()
    max_z = float(vertices[:, 2].max())
    top_mask = np.abs(vertices[:, 2] - max_z) < 1e-6
    # Gentle arch along X: 0.9 mm rise at center -> ~4-6 deg slope near edges.
    x_norm = vertices[top_mask, 0] / 25.0
    vertices[top_mask, 2] += 0.9 * (1.0 - x_norm**2)
    arched = trimesh.Trimesh(vertices=vertices, faces=mesh.faces, process=False)
    stl_path = tmp_path / "arched_case.stl"
    arched.export(stl_path)

    with stl_path.open("rb") as fh:
        upload = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("arched_case.stl", fh, "application/octet-stream")},
        )
    assert upload.status_code == 200
    model_file_id = upload.json()["model_file_id"]

    # Recompute candidates with wider user-tuned tolerance (12 deg, 1.0 mm)
    recomputed = client.post(
        "/api/convert/model-surface/candidates",
        json={
            "model_file_id": model_file_id,
            "angle_tolerance_deg": 12.0,
            "plane_tolerance_mm": 1.0,
        },
    )
    assert recomputed.status_code == 200
    candidates = recomputed.json()["surface_candidates"]
    assert len(candidates) >= 1
    largest = candidates[0]
    assert largest["area_mm2"] >= 1450.0

    # Selecting that candidate with the same tolerance succeeds cleanly.
    selected = client.post(
        "/api/convert/model-surface/select",
        json={
            "model_file_id": model_file_id,
            "hit": {"candidate_id": largest["id"]},
            "angle_tolerance_deg": 12.0,
            "plane_tolerance_mm": 1.0,
        },
    )
    assert selected.status_code == 200
    assert selected.json()["footprint"]["area_mm2"] >= 1400.0


def test_category4_degenerate_slivers_inverted_winding_and_non_manifold_edge():
    """Category 4: Degenerate zero-area triangles, inverted winding, and non-manifold seam."""
    box = trimesh.creation.box(extents=(20.0, 20.0, 4.0))
    verts = box.vertices.copy()
    faces = box.faces.copy()
    # Flip winding of all faces (negative volume) + inject 2 degenerate zero-area slivers.
    faces = faces[:, [0, 2, 1]]
    slivers = np.array([[0, 0, 1], [1, 2, 1]], dtype=np.int64)
    dirty_faces = np.vstack([faces, slivers])
    dirty = trimesh.Trimesh(vertices=verts, faces=dirty_faces, process=False)
    assert dirty.volume < 0

    cleaned, report = clean_model_surface_mesh(dirty)
    assert report.removed_degenerate_faces == 2
    assert report.repaired_winding is True
    assert cleaned.is_watertight is True
    assert cleaned.is_winding_consistent is True
    assert cleaned.volume > 0

    # Non-manifold edge test: two coplanar squares sharing an edge + a third fin on the same edge.
    nm_verts = np.array(
        [
            [0.0, 0.0, 0.0],
            [10.0, 0.0, 0.0],
            [10.0, 10.0, 0.0],
            [0.0, 10.0, 0.0],
            [20.0, 0.0, 0.0],
            [20.0, 10.0, 0.0],
            [10.0, 5.0, 8.0],  # fin apex creating 3-face non-manifold edge (1, 2)
        ],
        dtype=np.float64,
    )
    nm_faces = np.array(
        [
            [0, 1, 2],
            [0, 2, 3],
            [1, 4, 5],
            [1, 5, 2],
            [1, 2, 6],  # vertical fin sharing edge (1, 2)
        ],
        dtype=np.int64,
    )
    nm_mesh = trimesh.Trimesh(vertices=nm_verts, faces=nm_faces, process=False)
    selection = select_planar_component(nm_mesh, 0)
    # Must cross the non-manifold edge (1, 2) and select all 4 horizontal triangles (not the fin).
    assert selection.face_indices == (0, 1, 2, 3)
    assert selection.area_mm2 == pytest.approx(200.0)


def test_category5_perforated_plate_holes_and_disconnected_same_plane():
    """Category 5: Perforated face preserves mounting holes & supports disconnected islands."""
    import manifold3d as m3d

    plate = m3d.Manifold.cube([60.0, 40.0, 6.0], center=True)
    hole_a = m3d.Manifold.cylinder(12.0, 4.0, 4.0, 24).translate([-15.0, 0.0, -6.0])
    hole_b = m3d.Manifold.cylinder(12.0, 4.0, 4.0, 24).translate([15.0, 0.0, -6.0])
    perforated_data = (plate - hole_a - hole_b).to_mesh64()
    perforated = trimesh.Trimesh(
        vertices=np.asarray(perforated_data.vert_properties)[:, :3],
        faces=np.asarray(perforated_data.tri_verts),
        process=True,
    )
    candidates = list_planar_surface_candidates(perforated)
    top_candidate = next(c for c in candidates if c.normal[2] > 0.99)
    assert top_candidate.footprint.hole_count == 2
    assert top_candidate.footprint.bounds_width_mm == pytest.approx(60.0, abs=0.1)
    assert top_candidate.footprint.bounds_height_mm == pytest.approx(40.0, abs=0.1)

    # Disconnected same-plane islands test
    left_plate = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    right_plate = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    right_plate.apply_translation((20.0, 0.0, 0.0))
    two_islands = trimesh.util.concatenate([left_plate, right_plate])
    top_face = int(np.flatnonzero(two_islands.face_normals[:, 2] > 0.99)[0])

    connected_only = select_planar_component(two_islands, top_face, include_same_plane_disconnected=False)
    both_islands = select_planar_component(two_islands, top_face, include_same_plane_disconnected=True)
    assert connected_only.area_mm2 == pytest.approx(100.0)
    assert both_islands.area_mm2 == pytest.approx(200.0)


def test_category6_artwork_boundary_clipping_and_actionable_errors(tmp_path):
    """Category 6: Oversized artwork clips cleanly; non-overlapping or invalid clicks give actionable errors."""
    mesh = trimesh.creation.box(extents=(20.0, 20.0, 4.0))
    top_face = int(np.argmax(mesh.face_normals[:, 2]))
    selection = select_planar_component(mesh, top_face)
    footprint = build_surface_footprint(mesh, selection.face_indices)

    art_path = tmp_path / "art.png"
    Image.new("RGBA", (64, 64), (220, 40, 40, 255)).save(art_path)

    # Artwork scaled 2x and shifted partially off boundary still clips cleanly.
    clipped = render_surface_artwork(
        source_path=art_path,
        footprint=footprint,
        placement=SurfacePlacement(scale=2.0, offset_x_mm=8.0, offset_y_mm=0.0),
        output_dir=tmp_path,
    )
    assert clipped.output_path.exists()

    # Artwork shifted completely outside raises MODEL_SURFACE_ARTWORK_NO_OVERLAP.
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_ARTWORK_NO_OVERLAP):
        render_surface_artwork(
            source_path=art_path,
            footprint=footprint,
            placement=SurfacePlacement(scale=0.5, offset_x_mm=200.0, offset_y_mm=200.0),
            output_dir=tmp_path,
        )

    # Out-of-range face index raises actionable MODEL_SURFACE_INVALID_FACE_INDEX.
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_INVALID_FACE_INDEX):
        select_planar_component(mesh, 99999)


def _hollow_box_mesh(outer_size: float = 10.0, inner_size: float = 8.0) -> trimesh.Trimesh:
    outer = trimesh.creation.box(extents=(outer_size, outer_size, outer_size))
    inner = trimesh.creation.box(extents=(inner_size, inner_size, inner_size))
    inner.invert()
    return trimesh.util.concatenate([outer, inner])


def _extruded_strip_solid(
    lengths: list[float],
    angles_deg: list[float],
    widths: list[float],
    bottom_z: float = -2.0,
) -> trimesh.Trimesh:
    """Build a closed solid whose top is a piecewise-planar XZ profile extruded along Y."""
    assert len(lengths) == len(angles_deg)
    assert len(widths) == len(lengths) + 1
    xs = [0.0]
    zs = [0.0]
    for length, angle in zip(lengths, angles_deg):
        rad = np.deg2rad(angle)
        xs.append(xs[-1] + length * float(np.cos(rad)))
        zs.append(zs[-1] + length * float(np.sin(rad)))

    n_stations = len(xs)
    # 4 vertices per station: (y=0, top), (y=w, top), (y=0, bottom), (y=w, bottom)
    verts = []
    for i in range(n_stations):
        x, z, w = xs[i], zs[i], widths[i]
        verts.append([x, 0.0, z])
        verts.append([x, w, z])
        verts.append([x, 0.0, bottom_z])
        verts.append([x, w, bottom_z])
    verts_arr = np.asarray(verts, dtype=np.float64)

    faces: list[list[int]] = []
    # Top faces first so face 0 is the first triangle of segment 0.
    for i in range(n_stations - 1):
        a0, b0 = 4 * i, 4 * i + 1
        a1, b1 = 4 * (i + 1), 4 * (i + 1) + 1
        faces.append([a0, a1, b1])
        faces.append([a0, b1, b0])
    # Bottom faces
    for i in range(n_stations - 1):
        c0, d0 = 4 * i + 2, 4 * i + 3
        c1, d1 = 4 * (i + 1) + 2, 4 * (i + 1) + 3
        faces.append([c0, d1, c1])
        faces.append([c0, d0, d1])
    # Side y=0
    for i in range(n_stations - 1):
        a0, c0 = 4 * i, 4 * i + 2
        a1, c1 = 4 * (i + 1), 4 * (i + 1) + 2
        faces.append([a0, c0, c1])
        faces.append([a0, c1, a1])
    # Side y=w
    for i in range(n_stations - 1):
        b0, d0 = 4 * i + 1, 4 * i + 3
        b1, d1 = 4 * (i + 1) + 1, 4 * (i + 1) + 3
        faces.append([b0, d1, d0])
        faces.append([b0, b1, d1])
    # Start cap (i = 0)
    faces.append([0, 1, 3])
    faces.append([0, 3, 2])
    # End cap (i = n_stations - 1)
    k = 4 * (n_stations - 1)
    faces.append([k, k + 3, k + 1])
    faces.append([k, k + 2, k + 3])

    mesh = trimesh.Trimesh(vertices=verts_arr, faces=np.asarray(faces, dtype=np.int64), process=False)
    assert mesh.is_watertight
    if mesh.volume < 0:
        mesh.invert()
    assert mesh.is_volume
    return mesh


def test_p0_1_hollow_box_cavity_winding_volume_and_wall_thickness(tmp_path, client: TestClient):
    """P0-1: Winding repair preserves inner cavity orientation, volume (488 mm^3), and 1 mm wall."""
    from core.model_surface.assembly import _available_surface_depth_mm

    # Case A: Entire hollow box inverted.
    inverted_hollow = _hollow_box_mesh(10.0, 8.0)
    inverted_hollow.invert()
    assert inverted_hollow.volume == pytest.approx(-488.0, abs=1e-4)
    cleaned_inv, report_inv = clean_model_surface_mesh(inverted_hollow)
    assert report_inv.repaired_winding is True
    assert cleaned_inv.volume == pytest.approx(488.0, abs=1e-4)
    prepared_inv = prepare_model_surface_mesh_for_boolean(cleaned_inv)
    assert prepared_inv.volume == pytest.approx(488.0, abs=1e-4)
    top_faces = tuple(
        int(i)
        for i in np.flatnonzero(
            (cleaned_inv.face_normals[:, 2] > 0.99)
            & (cleaned_inv.triangles_center[:, 2] > 4.9)
        )
    )
    top_fp = build_surface_footprint(cleaned_inv, top_faces)
    assert _available_surface_depth_mm(prepared_inv, top_fp) == pytest.approx(1.0, abs=1e-4)

    # Case B: Single triangle on outer shell flipped, uploaded via STL.
    flipped_single = _hollow_box_mesh(10.0, 8.0)
    faces_copy = flipped_single.faces.copy()
    faces_copy[0] = faces_copy[0][[0, 2, 1]]
    broken = trimesh.Trimesh(vertices=flipped_single.vertices.copy(), faces=faces_copy, process=False)
    stl_path = tmp_path / "hollow_single_flip.stl"
    broken.export(stl_path)

    with stl_path.open("rb") as fh:
        upload = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("hollow_single_flip.stl", fh, "application/octet-stream")},
        )
    assert upload.status_code == 200
    assert upload.json()["summary"]["cleanup"]["repaired_winding"] is True

    loaded = load_model_surface_mesh(stl_path)
    assert loaded.mesh.volume == pytest.approx(488.0, abs=1e-4)
    prepared = prepare_model_surface_mesh_for_boolean(loaded.mesh)
    assert prepared.volume == pytest.approx(488.0, abs=1e-4)
    top_faces_b = tuple(
        int(i)
        for i in np.flatnonzero(
            (loaded.mesh.face_normals[:, 2] > 0.99)
            & (loaded.mesh.triangles_center[:, 2] > 4.9)
        )
    )
    top_fp_b = build_surface_footprint(loaded.mesh, top_faces_b)
    assert _available_surface_depth_mm(prepared, top_fp_b) == pytest.approx(1.0, abs=1e-4)

    # Case C: Two independent solid boxes (both inverted) both orient positive.
    box_a = trimesh.creation.box(extents=(10.0, 10.0, 10.0))
    box_b = trimesh.creation.box(extents=(8.0, 8.0, 8.0))
    box_b.apply_translation((30.0, 0.0, 0.0))
    two_solids = trimesh.util.concatenate([box_a, box_b])
    two_solids.invert()
    cleaned_two, report_two = clean_model_surface_mesh(two_solids)
    assert report_two.repaired_winding is True
    assert cleaned_two.volume == pytest.approx(1512.0, abs=1e-4)

    # Case D: Ambiguous intersecting nested shells with flipped face are rejected.
    outer = trimesh.creation.box(extents=(10.0, 10.0, 10.0))
    crossing = trimesh.creation.box(extents=(8.0, 8.0, 8.0))
    crossing.apply_translation((3.0, 0.0, 0.0))
    crossing.invert()
    ambiguous = trimesh.util.concatenate([outer, crossing])
    amb_faces = ambiguous.faces.copy()
    amb_faces[0] = amb_faces[0][[0, 2, 1]]
    amb_mesh = trimesh.Trimesh(vertices=ambiguous.vertices.copy(), faces=amb_faces, process=False)
    cleaned_amb, report_amb = clean_model_surface_mesh(amb_mesh)
    assert report_amb.repaired_winding is False
    with pytest.raises(ModelSurfaceError):
        validate_model_surface_mesh_for_boolean(cleaned_amb)


def test_p1_2_closed_thin_plate_and_chained_micro_segments_no_drift():
    """P1-2: Closed thin plates and chained micro-segments must not be welded or drift."""
    thin_plate = trimesh.creation.box(extents=(10.0, 10.0, 0.00008))
    cleaned_thin, report_thin = clean_model_surface_mesh(thin_plate)
    assert report_thin.welded_vertices == 0
    assert report_thin.removed_degenerate_faces == 0
    assert cleaned_thin.extents[2] == pytest.approx(0.00008, abs=1e-9)
    assert cleaned_thin.is_volume is True

    # 100 micro-segments of 0.00009 mm followed by 10 mm segment, Y=10, Z=2.
    chained = _extruded_strip_solid(
        lengths=[0.00009] * 100 + [10.0],
        angles_deg=[0.0] * 101,
        widths=[10.0] * 102,
        bottom_z=-2.0,
    )
    cleaned_chain, report_chain = clean_model_surface_mesh(chained)
    assert report_chain.welded_vertices == 0
    assert cleaned_chain.extents[0] == pytest.approx(10.009, abs=1e-6)
    assert cleaned_chain.volume == pytest.approx(200.18, abs=1e-4)


def test_p1_3_raw_face_index_maps_cleanly_after_degenerate_face_removal(tmp_path, client: TestClient):
    """P1-3: Prepended degenerate face does not shift direct-click face_index mapping."""
    box = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    expected_face1_normal = tuple(float(v) for v in box.face_normals[0])
    dirty_faces = np.vstack([np.array([[0, 0, 1]], dtype=np.int64), box.faces])
    dirty = trimesh.Trimesh(vertices=box.vertices.copy(), faces=dirty_faces, process=False)
    stl_path = tmp_path / "prepended_degenerate.stl"
    dirty.export(stl_path)

    with stl_path.open("rb") as fh:
        upload = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("prepended_degenerate.stl", fh, "application/octet-stream")},
        )
    assert upload.status_code == 200
    model_file_id = upload.json()["model_file_id"]

    # Raw face 0 was degenerate -> explicitly rejected.
    res_deg = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": model_file_id, "hit": {"face_index": 0}},
    )
    assert res_deg.status_code == 422

    # Raw face 1 maps to cleaned face 0 (same normal as original box face 0).
    res_first = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": model_file_id, "hit": {"face_index": 1}},
    )
    assert res_first.status_code == 200
    assert res_first.json()["selection"]["normal"] == pytest.approx(expected_face1_normal, abs=1e-5)

    # Raw face 12 (last real face) succeeds.
    res_last = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": model_file_id, "hit": {"face_index": 12}},
    )
    assert res_last.status_code == 200


def test_p1_4_final_plane_reverification_bounds_all_members():
    """P1-4: Final-plane verification enforces angle and vertex residual bounds on every member."""
    # Repro 1: 9-segment progressive curve.
    curved = _extruded_strip_solid(
        lengths=[0.2 * (1.3**i) for i in range(9)],
        angles_deg=[1.5 * i for i in range(9)],
        widths=[10.0] * 10,
        bottom_z=-2.0,
    )
    sel_curve = select_planar_component(curved, 0, angle_tolerance_deg=5.0, plane_tolerance_mm=0.25)
    final_n = np.asarray(sel_curve.normal, dtype=np.float64)
    final_o = np.asarray(sel_curve.plane_origin, dtype=np.float64)
    for fi in sel_curve.face_indices:
        fn = curved.face_normals[fi]
        fn = fn / np.linalg.norm(fn)
        angle = float(np.rad2deg(np.arccos(np.clip(np.dot(fn, final_n), -1.0, 1.0))))
        assert angle <= 5.0 + 1e-6
        verts = curved.vertices[curved.faces[fi]]
        assert float(np.max(np.abs((verts - final_o) @ final_n))) <= 0.25 + 1e-6

    # Repro 2: 3-segment variable-width wedge.
    wedge = _extruded_strip_solid(
        lengths=[8.0, 1.0, 1.0],
        angles_deg=[0.0, 4.0, 4.0],
        widths=[0.1, 0.1, 0.1, 10.0],
        bottom_z=-2.0,
    )
    sel_wedge = select_planar_component(wedge, 0, angle_tolerance_deg=5.0, plane_tolerance_mm=0.25)
    final_nw = np.asarray(sel_wedge.normal, dtype=np.float64)
    final_ow = np.asarray(sel_wedge.plane_origin, dtype=np.float64)
    for fi in sel_wedge.face_indices:
        fn = wedge.face_normals[fi]
        fn = fn / np.linalg.norm(fn)
        angle = float(np.rad2deg(np.arccos(np.clip(np.dot(fn, final_nw), -1.0, 1.0))))
        assert angle <= 5.0 + 1e-6
        verts = wedge.vertices[wedge.faces[fi]]
        assert float(np.max(np.abs((verts - final_ow) @ final_nw))) <= 0.25 + 1e-6


def test_p1_5_180_segment_cylinder_unique_candidate_ids_and_roundtrip(tmp_path, client: TestClient):
    """P1-5: 180-segment cylinder returns strictly unique candidate IDs that round-trip identically."""
    cyl = trimesh.creation.cylinder(radius=20.0, height=25.0, sections=180)
    stl_path = tmp_path / "cyl180.stl"
    cyl.export(stl_path)

    with stl_path.open("rb") as fh:
        upload = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("cyl180.stl", fh, "application/octet-stream")},
        )
    assert upload.status_code == 200
    payload = upload.json()
    model_file_id = payload["model_file_id"]
    candidates = payload["surface_candidates"]
    ids = [c["id"] for c in candidates]
    assert len(ids) == len(set(ids))
    # Verify slim payload (P1-10): neither top-level nor footprint carries face_indices.
    assert all("face_indices" not in c for c in candidates)
    assert all("face_indices" not in c["footprint"] for c in candidates)

    # Round-trip a representative sample including adjacent side patches.
    for cand in candidates[:12]:
        res = client.post(
            "/api/convert/model-surface/select",
            json={"model_file_id": model_file_id, "hit": {"candidate_id": cand["id"]}},
        )
        assert res.status_code == 200
        sel = res.json()["selection"]
        assert sel["normal"] == pytest.approx(cand["normal"], abs=1e-6)
        assert sel["area_mm2"] == pytest.approx(cand["area_mm2"], rel=1e-6)


def test_p1_6_multi_island_request_rejected_consistently(tmp_path, client: TestClient):
    """P1-6: Single-ring contract explicitly rejects multi-island selection via both HTTP paths."""
    left = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    right = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    right.apply_translation((20.0, 0.0, 0.0))
    two_boxes = trimesh.util.concatenate([left, right])
    stl_path = tmp_path / "two_boxes.stl"
    two_boxes.export(stl_path)

    with stl_path.open("rb") as fh:
        upload = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("two_boxes.stl", fh, "application/octet-stream")},
        )
    assert upload.status_code == 200
    model_file_id = upload.json()["model_file_id"]
    cand_id = upload.json()["surface_candidates"][0]["id"]

    res_face = client.post(
        "/api/convert/model-surface/select",
        json={
            "model_file_id": model_file_id,
            "hit": {"face_index": 0},
            "include_same_plane_disconnected": True,
        },
    )
    assert res_face.status_code == 422
    assert res_face.json()["detail"]["error"] == MODEL_SURFACE_MULTI_ISLAND_UNSUPPORTED

    res_cand = client.post(
        "/api/convert/model-surface/select",
        json={
            "model_file_id": model_file_id,
            "hit": {"candidate_id": cand_id},
            "include_same_plane_disconnected": True,
        },
    )
    assert res_cand.status_code == 422
    assert res_cand.json()["detail"]["error"] == MODEL_SURFACE_MULTI_ISLAND_UNSUPPORTED


def test_p1_7_tiny_through_hole_preserved_and_strict_ray_majority(monkeypatch: pytest.MonkeyPatch):
    """P1-7: 0.05 mm through-hole is preserved from mesh topology; 9/18 ray hits fails closed."""
    import manifold3d as m3d
    from core.model_surface import assembly as assembly_mod

    plate = m3d.Manifold.cube([10.0, 10.0, 2.0], center=True)
    tiny_hole = m3d.Manifold.cylinder(4.0, 0.05, 0.05, 24).translate([0.0, 0.0, -2.0])
    mesh_data = (plate - tiny_hole).to_mesh64()
    perforated = trimesh.Trimesh(
        vertices=np.asarray(mesh_data.vert_properties)[:, :3],
        faces=np.asarray(mesh_data.tri_verts),
        process=False,
    )
    validate_model_surface_mesh_for_boolean(perforated)
    top_faces = tuple(int(i) for i in np.flatnonzero(perforated.face_normals[:, 2] > 0.99))
    fp = build_surface_footprint(perforated, top_faces)
    assert fp.hole_count == 1
    assert fp.area_mm2 == pytest.approx(99.992235, abs=1e-3)
    assert assembly_mod._available_surface_depth_mm(perforated, fp) == pytest.approx(2.0, abs=1e-4)

    # Off-center 0.05 mm through-hole (shifted +0.8 mm along X -> 18 deduplicated rays):
    # inject classification outcomes directly into _trace_surface_ray_depth.
    eccentric_hole = m3d.Manifold.cylinder(4.0, 0.05, 0.05, 24).translate([0.8, 0.0, -2.0])
    ecc_data = (plate - eccentric_hole).to_mesh64()
    ecc_mesh = trimesh.Trimesh(
        vertices=np.asarray(ecc_data.vert_properties)[:, :3],
        faces=np.asarray(ecc_data.tri_verts),
        process=False,
    )
    ecc_top = tuple(int(i) for i in np.flatnonzero(ecc_mesh.face_normals[:, 2] > 0.99))
    ecc_fp = build_surface_footprint(ecc_mesh, ecc_top)

    for hit_count in (9, 10, 17):
        outcomes = iter([(2.0, "hit")] * hit_count + [(None, "no_entry")] * (18 - hit_count))
        monkeypatch.setattr(
            assembly_mod,
            "_trace_surface_ray_depth",
            lambda *_args, _it=outcomes, **_kwargs: next(_it, (None, "no_entry")),
        )
        with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_THICKNESS_UNKNOWN):
            assembly_mod._available_surface_depth_mm(ecc_mesh, ecc_fp)

    all_hits = iter([(2.0, "hit")] * 18)
    monkeypatch.setattr(
        assembly_mod,
        "_trace_surface_ray_depth",
        lambda *_args, _it=all_hits, **_kwargs: next(_it, (None, "no_entry")),
    )
    assert assembly_mod._available_surface_depth_mm(ecc_mesh, ecc_fp) == pytest.approx(2.0, abs=1e-4)


def test_p1_9_p1_10_p1_12_precision_cache_purpose_and_error_codes(tmp_path, client: TestClient):
    """P1-9/P1-10/P1-12/P2-15: Cache key precision, purpose isolation, and distinct error codes."""
    from api.routers.converter import model_surface as ms_router

    # P1-9: Two segments differing by 5.00025 deg -> 5.0001 vs 5.0004 must not collide in cache.
    sloped = _extruded_strip_solid(
        lengths=[1.0, 1.0],
        angles_deg=[0.0, 5.00025],
        widths=[10.0, 10.0, 10.0],
        bottom_z=-2.0,
    )
    sloped_path = tmp_path / "sloped_precision.stl"
    sloped.export(sloped_path)

    with sloped_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("sloped_precision.stl", fh, "application/octet-stream")},
        )
    assert up.status_code == 200
    mid = up.json()["model_file_id"]

    r1 = client.post(
        "/api/convert/model-surface/candidates",
        json={"model_file_id": mid, "angle_tolerance_deg": 5.0001, "plane_tolerance_mm": 0.25},
    )
    r2 = client.post(
        "/api/convert/model-surface/candidates",
        json={"model_file_id": mid, "angle_tolerance_deg": 5.0004, "plane_tolerance_mm": 0.25},
    )
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["angle_tolerance_deg"] == pytest.approx(5.0001)
    assert r2.json()["angle_tolerance_deg"] == pytest.approx(5.0004)
    top_areas_1 = sorted(
        c["area_mm2"] for c in r1.json()["surface_candidates"] if c["normal"][2] > 0.9
    )
    top_areas_2 = sorted(
        c["area_mm2"] for c in r2.json()["surface_candidates"] if c["normal"][2] > 0.9
    )
    assert len(top_areas_1) == 2
    assert len(top_areas_2) == 1
    assert top_areas_2[0] == pytest.approx(20.0, abs=0.2)

    # P1-12: Private open STL registered with purpose="other" must be rejected by /candidates & /select.
    open_box = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    open_box.update_faces(open_box.face_normals[:, 2] < 0.5)
    open_path = tmp_path / "open_other.stl"
    open_box.export(open_path)
    registry = app.dependency_overrides[get_file_registry]()
    other_id = registry.register_path(
        session_id="other-session",
        path=str(open_path),
        filename="open_other.stl",
        ttl_seconds=600,
        is_public=False,
        purpose="other",
    )
    assert client.post(
        "/api/convert/model-surface/candidates",
        json={"model_file_id": other_id},
    ).status_code == 409
    assert client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": other_id, "hit": {"face_index": 0}},
    ).status_code == 409

    # P1-10: Selection cache respects capacity bound.
    dummy_box = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    dummy_fp = build_surface_footprint(dummy_box, (0, 1))
    for i in range(ms_router._SURFACE_SELECTION_CACHE_LIMIT + 10):
        ms_router._cache_surface_selection(
            model_file_id="cap-test",
            model_path=str(sloped_path),
            face_indices=(i,),
            footprint=dummy_fp,
        )
    assert len(ms_router._SURFACE_SELECTION_CACHE) <= ms_router._SURFACE_SELECTION_CACHE_LIMIT

    # P2-15: 1 mm cube direct click raises MODEL_SURFACE_AREA_TOO_SMALL; out-of-range raises INVALID_FACE_INDEX.
    tiny_cube_path = tmp_path / "tiny_1mm.stl"
    trimesh.creation.box(extents=(1.0, 1.0, 1.0)).export(tiny_cube_path)
    with tiny_cube_path.open("rb") as fh:
        up_tiny = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("tiny_1mm.stl", fh, "application/octet-stream")},
        )
    assert up_tiny.status_code == 200
    tiny_id = up_tiny.json()["model_file_id"]
    res_small = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": tiny_id, "hit": {"face_index": 0}},
    )
    assert res_small.status_code == 422
    assert res_small.json()["detail"]["error"] == MODEL_SURFACE_AREA_TOO_SMALL

    res_oob = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": tiny_id, "hit": {"face_index": 9999}},
    )
    assert res_oob.status_code == 422
    assert res_oob.json()["detail"]["error"] == MODEL_SURFACE_INVALID_FACE_INDEX


def test_r2_p0_1_multi_shell_winding_intersections_and_parity(tmp_path, client: TestClient):
    """P0-1 R2: Never short-circuit multi-shell parity on positive total volume; reject intersecting broken shells."""
    from core.model_surface.assembly import _available_surface_depth_mm

    # Case 1: Concentric 10/8 mm hollow box with ONLY inner shell inverted (+1000, +512).
    outer = trimesh.creation.box(extents=(10.0, 10.0, 10.0))
    inner_pos = trimesh.creation.box(extents=(8.0, 8.0, 8.0))
    both_pos_hollow = trimesh.util.concatenate([outer, inner_pos])
    assert both_pos_hollow.volume == pytest.approx(1512.0, abs=1e-4)
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_MESH_NOT_VOLUME):
        validate_model_surface_mesh_for_boolean(both_pos_hollow)
    cleaned_hollow, rep_hollow = clean_model_surface_mesh(both_pos_hollow)
    assert rep_hollow.repaired_winding is True
    assert cleaned_hollow.volume == pytest.approx(488.0, abs=1e-4)
    prepared_hollow = prepare_model_surface_mesh_for_boolean(cleaned_hollow)
    assert prepared_hollow.volume == pytest.approx(488.0, abs=1e-4)
    top_faces = tuple(
        int(i)
        for i in np.flatnonzero(
            (cleaned_hollow.face_normals[:, 2] > 0.99)
            & (cleaned_hollow.triangles_center[:, 2] > 4.5)
        )
    )
    fp_hollow = build_surface_footprint(cleaned_hollow, top_faces)
    assert _available_surface_depth_mm(cleaned_hollow, fp_hollow) == pytest.approx(1.0, abs=1e-4)

    # Case 2: Two disjoint 10/8 mm solid boxes 30 mm apart, ONLY smaller inverted (+1000, -512).
    box_a = trimesh.creation.box(extents=(10.0, 10.0, 10.0))
    box_b = trimesh.creation.box(extents=(8.0, 8.0, 8.0))
    box_b.apply_translation((30.0, 0.0, 0.0))
    box_b.invert()
    disjoint_mixed = trimesh.util.concatenate([box_a, box_b])
    assert disjoint_mixed.volume == pytest.approx(488.0, abs=1e-4)
    cleaned_disjoint, rep_disjoint = clean_model_surface_mesh(disjoint_mixed)
    assert rep_disjoint.repaired_winding is True
    assert cleaned_disjoint.volume == pytest.approx(1512.0, abs=1e-4)
    assert prepare_model_surface_mesh_for_boolean(cleaned_disjoint).volume == pytest.approx(1512.0, abs=1e-4)

    # Case 3: Inverted hollow box (-1000, +512) + disjoint positive 12 mm box (+1728).
    inv_hollow = _hollow_box_mesh(10.0, 8.0)
    inv_hollow.invert()
    box_12 = trimesh.creation.box(extents=(12.0, 12.0, 12.0))
    box_12.apply_translation((30.0, 0.0, 0.0))
    mixed_three = trimesh.util.concatenate([inv_hollow, box_12])
    assert mixed_three.volume == pytest.approx(1240.0, abs=1e-4)
    cleaned_three, rep_three = clean_model_surface_mesh(mixed_three)
    assert rep_three.repaired_winding is True
    assert cleaned_three.volume == pytest.approx(2216.0, abs=1e-4)
    assert prepare_model_surface_mesh_for_boolean(cleaned_three).volume == pytest.approx(2216.0, abs=1e-4)

    # Case 4: Orthogonal intersecting 10x1x1 and 1x10x1.5 boxes with face 0 flipped -> rejected (422).
    bar_x = trimesh.creation.box(extents=(10.0, 1.0, 1.0))
    bar_y = trimesh.creation.box(extents=(1.0, 10.0, 1.5))
    cross = trimesh.util.concatenate([bar_x, bar_y])
    cross.faces[0] = cross.faces[0][::-1]
    cross_path = tmp_path / "ortho_cross_flipped.stl"
    cross.export(cross_path)
    with cross_path.open("rb") as fh:
        res_cross = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("ortho_cross_flipped.stl", fh, "application/octet-stream")},
        )
    assert res_cross.status_code == 422
    assert res_cross.json()["detail"]["error"] == MODEL_SURFACE_MESH_NOT_VOLUME


def test_r2_p1_2_open_thin_sheet_never_welded_into_zero_volume_sandwich(tmp_path, client: TestClient):
    """P1-2 R2: Open opposite-diagonal thin sheet must not weld into a zero-volume closed component."""
    solid_box = trimesh.creation.box(extents=(10.0, 10.0, 10.0))
    sheet_verts = np.array(
        [
            [20.0, 0.0, 0.0],
            [30.0, 0.0, 0.0],
            [30.0, 10.0, 0.0],
            [20.0, 10.0, 0.0],
            [20.0, 0.0, 0.00008],
            [30.0, 0.0, 0.00008],
            [30.0, 10.0, 0.00008],
            [20.0, 10.0, 0.00008],
        ],
        dtype=np.float64,
    )
    sheet_faces = np.array(
        [[0, 2, 1], [0, 3, 2], [4, 5, 7], [5, 6, 7]],
        dtype=np.int64,
    )
    open_sheet = trimesh.Trimesh(vertices=sheet_verts, faces=sheet_faces, process=False)
    combined = trimesh.util.concatenate([solid_box, open_sheet])

    cleaned, report = clean_model_surface_mesh(combined)
    assert report.welded_vertices == 0
    assert not cleaned.is_watertight

    stl_path = tmp_path / "box_plus_open_thin_sheet.stl"
    combined.export(stl_path)
    with stl_path.open("rb") as fh:
        res = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("box_plus_open_thin_sheet.stl", fh, "application/octet-stream")},
        )
    assert res.status_code == 422
    assert res.json()["detail"]["error"] == MODEL_SURFACE_MESH_NOT_WATERTIGHT


def test_r2_p1_3_candidate_public_face_index_matches_original_file_face_index(tmp_path, client: TestClient):
    """P1-3 R2: Candidate public face_index and id map back to original file face indices."""
    box = trimesh.creation.box(extents=(10.0, 10.0, 10.0))
    raw_faces = np.vstack([np.array([[0, 0, 1]], dtype=np.int64), np.asarray(box.faces, dtype=np.int64)])
    dirty = trimesh.Trimesh(vertices=box.vertices.copy(), faces=raw_faces, process=False)
    stl_path = tmp_path / "prepended_degen.stl"
    dirty.export(stl_path)

    with stl_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("prepended_degen.stl", fh, "application/octet-stream")},
        )
    assert up.status_code == 200
    payload = up.json()
    model_id = payload["model_file_id"]
    candidates = payload["surface_candidates"]
    assert len(candidates) == 6
    assert all(c["face_index"] >= 1 for c in candidates)
    assert all("cleaned_face_index" not in c for c in candidates)

    for cand in candidates:
        res_by_id = client.post(
            "/api/convert/model-surface/select",
            json={"model_file_id": model_id, "hit": {"candidate_id": cand["id"]}},
        )
        res_by_face = client.post(
            "/api/convert/model-surface/select",
            json={"model_file_id": model_id, "hit": {"face_index": cand["face_index"]}},
        )
        assert res_by_id.status_code == 200
        assert res_by_face.status_code == 200
        assert res_by_face.json()["selection"]["normal"] == pytest.approx(
            res_by_id.json()["selection"]["normal"], abs=1e-5
        )
        assert res_by_face.json()["selection"]["plane_origin"] == pytest.approx(
            res_by_id.json()["selection"]["plane_origin"], abs=1e-5
        )


def test_r2_p1_4_final_plane_always_verified_on_5_012_deg_strip_chain(tmp_path, client: TestClient):
    """P1-4 R2: 54-strip 5.012-deg adversarial chain never leaks any out-of-tolerance member."""
    w = 0.005
    alpha = np.deg2rad(5.012)
    z = 0.32 + 0.32 * np.exp(1j * np.deg2rad(4.0))
    angles: list[float] = []
    for _ in range(20):
        a = np.angle(z) - alpha - np.arcsin(w * np.sin(alpha) / abs(z))
        angles.append(float(np.rad2deg(a)))
        z += w * np.exp(1j * a)
    mesh = _extruded_strip_solid(
        [w] * 20 + [0.01] * 32 + [0.32],
        angles[::-1] + [0.0] * 32 + [4.0],
        [50.0] * 54,
    )
    stl_path = tmp_path / "strip_5012.stl"
    mesh.export(stl_path)

    with stl_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("strip_5012.stl", fh, "application/octet-stream")},
        )
    assert up.status_code == 200
    model_id = up.json()["model_file_id"]
    loaded = load_model_surface_mesh(stl_path)
    face_normals = np.asarray(loaded.mesh.face_normals, dtype=np.float64)

    for seed_face in (40, 41):
        res = client.post(
            "/api/convert/model-surface/select",
            json={"model_file_id": model_id, "hit": {"face_index": seed_face}},
        )
        assert res.status_code == 200
        sel = res.json()["selection"]
        final_normal = np.asarray(sel["normal"], dtype=np.float64)
        final_normal /= np.linalg.norm(final_normal)
        member_normals = face_normals[sel["face_indices"]]
        dots = np.clip(member_normals @ final_normal, -1.0, 1.0)
        max_angle_deg = float(np.max(np.rad2deg(np.arccos(dots))))
        assert max_angle_deg <= 5.0 + 1e-4


def test_r2_p1_10_cold_select_singleflight_and_strict_byte_budget(tmp_path, client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """P1-10 R2: Concurrent cold /select calls coalesce via singleflight; oversized entries respect byte budgets."""
    import concurrent.futures
    import threading
    from api.routers.converter import model_surface as ms_router
    from core.model_surface.types import SurfaceCandidate

    box_path = tmp_path / "box_sf.stl"
    trimesh.creation.box(extents=(10.0, 10.0, 10.0)).export(box_path)
    with box_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("box_sf.stl", fh, "application/octet-stream")},
        )
    assert up.status_code == 200
    model_id = up.json()["model_file_id"]
    cand_id = up.json()["surface_candidates"][0]["id"]

    call_count = 0
    call_lock = threading.Lock()
    original_list = ms_router.list_planar_surface_candidates
    entered = threading.Event()
    release = threading.Event()

    def _counting_list(*args, **kwargs):
        nonlocal call_count
        with call_lock:
            call_count += 1
        entered.set()
        release.wait(timeout=2.0)
        return original_list(*args, **kwargs)

    monkeypatch.setattr(ms_router, "list_planar_surface_candidates", _counting_list)

    def _call_select():
        return client.post(
            "/api/convert/model-surface/select",
            json={
                "model_file_id": model_id,
                "hit": {"candidate_id": cand_id},
                "angle_tolerance_deg": 8.0,
            },
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_call_select)
        assert entered.wait(timeout=2.0)
        f2 = pool.submit(_call_select)
        threading.Event().wait(0.05)
        release.set()
        r1 = f1.result(timeout=5.0)
        r2 = f2.result(timeout=5.0)

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert call_count == 1

    # Strict byte budget: single oversized entry must not breach max bytes.
    huge_indices = tuple(range(1_048_576))
    dummy_box = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    base_fp = build_surface_footprint(dummy_box, (0, 1))
    huge_fp = SurfaceFootprint(
        frame=base_fp.frame,
        outer=base_fp.outer,
        holes=base_fp.holes,
        bounds_min=base_fp.bounds_min,
        bounds_max=base_fp.bounds_max,
        bounds_width_mm=base_fp.bounds_width_mm,
        bounds_height_mm=base_fp.bounds_height_mm,
        area_mm2=base_fp.area_mm2,
        hole_count=base_fp.hole_count,
        face_indices=huge_indices,
    )
    huge_cand = SurfaceCandidate(
        id="surface-0",
        face_index=0,
        face_indices=huge_indices,
        normal=(0.0, 0.0, 1.0),
        plane_origin=(0.0, 0.0, 1.0),
        area_mm2=100.0,
        face_count=len(huge_indices),
        footprint=huge_fp,
    )
    stored = ms_router._cache_surface_candidates(
        "oversized-cand-test",
        str(box_path),
        (huge_cand,),
    )
    assert stored is False
    assert ms_router._SURFACE_CANDIDATE_CACHE_BYTES <= ms_router._SURFACE_CANDIDATE_CACHE_MAX_BYTES

    with pytest.raises(ModelSurfaceError, match="memory budget"):
        ms_router._cache_surface_selection(
            model_file_id="oversized-sel-test",
            model_path=str(box_path),
            face_indices=huge_indices,
            footprint=huge_fp,
        )
    assert ms_router._SURFACE_SELECTION_CACHE_BYTES <= ms_router._SURFACE_SELECTION_CACHE_MAX_BYTES


def test_r2_p1_perf_icosphere_5120_faces_subsecond():
    """R2 New P1: Pre-normalizing face normals once eliminates O(F^2) slowdown on scattered meshes."""
    import time

    sphere = trimesh.creation.icosphere(subdivisions=4, radius=1.0)
    assert len(sphere.faces) == 5120
    t0 = time.perf_counter()
    cands = list_planar_surface_candidates(sphere, angle_tolerance_deg=0.5)
    elapsed = time.perf_counter() - t0
    assert cands == ()
    assert elapsed < 1.5, f"Expected sub-1.5s enumeration on 5120-face icosphere, got {elapsed:.3f}s"


def _distant_crossing_bars(offset=(30.0, 0.0, 0.0)) -> list[trimesh.Trimesh]:
    bar_x = trimesh.creation.box(extents=(10.0, 1.0, 1.0))
    bar_y = trimesh.creation.box(extents=(1.0, 10.0, 1.5))
    bar_x.apply_translation(offset)
    bar_y.apply_translation(offset)
    return [bar_x, bar_y]


def test_r3_p0_1_distant_crossing_isolates_hollow_box_and_stacked_plates(
    tmp_path,
    client: TestClient,
):
    """R3 P0-1 + New P1: Distant crossing solids never corrupt independent hollow boxes or stacked plates."""
    from core.model_surface.assembly import _available_surface_depth_mm

    # 1a. Origin 10/8 concentric BOTH-positive hollow box + distant crossing bars at (30,0,0).
    outer = trimesh.creation.box(extents=(10.0, 10.0, 10.0))
    inner_pos = trimesh.creation.box(extents=(8.0, 8.0, 8.0))
    combo_pos = trimesh.util.concatenate([outer, inner_pos, *_distant_crossing_bars()])
    combo_pos_path = tmp_path / "hollow_pos_plus_cross.stl"
    combo_pos.export(combo_pos_path)

    with combo_pos_path.open("rb") as fh:
        up_pos = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("hollow_pos_plus_cross.stl", fh, "application/octet-stream")},
        )
    assert up_pos.status_code == 200
    assert up_pos.json()["summary"]["cleanup"]["repaired_winding"] is True

    loaded_pos = load_model_surface_mesh(combo_pos_path)
    assert loaded_pos.mesh.volume == pytest.approx(513.0, abs=1e-4)
    prepared_pos = prepare_model_surface_mesh_for_boolean(loaded_pos.mesh)
    assert prepared_pos.volume == pytest.approx(512.0, abs=1e-3)

    top_faces_pos = tuple(
        int(i)
        for i in np.flatnonzero(
            (loaded_pos.mesh.face_normals[:, 2] > 0.99)
            & (loaded_pos.mesh.triangles_center[:, 2] > 4.5)
            & (loaded_pos.mesh.triangles_center[:, 0] < 10.0)
        )
    )
    fp_pos = build_surface_footprint(loaded_pos.mesh, top_faces_pos)
    assert _available_surface_depth_mm(loaded_pos.mesh, fp_pos) == pytest.approx(1.0, abs=1e-4)

    # 1b. Origin 10/8 concentric CORRECT-negative hollow box + same distant crossing bars.
    hollow_valid = _hollow_box_mesh(10.0, 8.0)
    combo_valid = trimesh.util.concatenate([hollow_valid, *_distant_crossing_bars()])
    combo_valid_path = tmp_path / "hollow_valid_plus_cross.stl"
    combo_valid.export(combo_valid_path)

    with combo_valid_path.open("rb") as fh:
        up_valid = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("hollow_valid_plus_cross.stl", fh, "application/octet-stream")},
        )
    assert up_valid.status_code == 200
    loaded_valid = load_model_surface_mesh(combo_valid_path)
    prepared_valid = prepare_model_surface_mesh_for_boolean(loaded_valid.mesh)
    assert prepared_valid.volume == pytest.approx(512.0, abs=1e-3)
    top_faces_valid = tuple(
        int(i)
        for i in np.flatnonzero(
            (loaded_valid.mesh.face_normals[:, 2] > 0.99)
            & (loaded_valid.mesh.triangles_center[:, 2] > 4.5)
            & (loaded_valid.mesh.triangles_center[:, 0] < 10.0)
        )
    )
    fp_valid = build_surface_footprint(loaded_valid.mesh, top_faces_valid)
    assert _available_surface_depth_mm(loaded_valid.mesh, fp_valid) == pytest.approx(1.0, abs=1e-4)

    # 1c. Same-group ambiguity: hollow box + bar intersecting the same outer box -> rejected 422.
    piercing_bar = trimesh.creation.box(extents=(14.0, 1.0, 1.0))
    ambiguous = trimesh.util.concatenate([_hollow_box_mesh(10.0, 8.0), piercing_bar])
    ambig_path = tmp_path / "hollow_pierced_ambiguous.stl"
    ambiguous.export(ambig_path)
    with ambig_path.open("rb") as fh:
        up_ambig = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("hollow_pierced_ambiguous.stl", fh, "application/octet-stream")},
        )
    assert up_ambig.status_code == 422
    assert up_ambig.json()["detail"]["error"] == MODEL_SURFACE_MESH_NOT_VOLUME

    # 2. Stacked 10x10x2 plates at (0,0,0) and (0,0,6) + distant crossing bars at (30,0,0).
    lower_plate = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    upper_plate = trimesh.creation.box(extents=(10.0, 10.0, 2.0))
    upper_plate.apply_translation((0.0, 0.0, 6.0))
    stacked_combo = trimesh.util.concatenate([lower_plate, upper_plate, *_distant_crossing_bars()])
    stacked_path = tmp_path / "stacked_plates_plus_cross.stl"
    stacked_combo.export(stacked_path)

    with stacked_path.open("rb") as fh:
        up_stacked = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("stacked_plates_plus_cross.stl", fh, "application/octet-stream")},
        )
    assert up_stacked.status_code == 200
    loaded_stacked = load_model_surface_mesh(stacked_path)
    prepared_stacked = prepare_model_surface_mesh_for_boolean(loaded_stacked.mesh)
    assert prepared_stacked.volume == pytest.approx(424.0, abs=1e-3)

    upper_top = tuple(
        int(i)
        for i in np.flatnonzero(
            (loaded_stacked.mesh.face_normals[:, 2] > 0.99)
            & (np.abs(loaded_stacked.mesh.triangles_center[:, 2] - 7.0) < 1e-3)
            & (loaded_stacked.mesh.triangles_center[:, 0] < 10.0)
        )
    )
    lower_top = tuple(
        int(i)
        for i in np.flatnonzero(
            (loaded_stacked.mesh.face_normals[:, 2] > 0.99)
            & (np.abs(loaded_stacked.mesh.triangles_center[:, 2] - 1.0) < 1e-3)
            & (loaded_stacked.mesh.triangles_center[:, 0] < 10.0)
        )
    )
    fp_upper = build_surface_footprint(loaded_stacked.mesh, upper_top)
    fp_lower = build_surface_footprint(loaded_stacked.mesh, lower_top)
    assert _available_surface_depth_mm(loaded_stacked.mesh, fp_upper) == pytest.approx(2.0, abs=1e-4)
    assert _available_surface_depth_mm(loaded_stacked.mesh, fp_lower) == pytest.approx(2.0, abs=1e-4)

    # Also verify no-mask fallback ignores the overhead upper plate behind the ray origin.
    fp_lower_legacy = SurfaceFootprint(
        frame=fp_lower.frame,
        outer=fp_lower.outer,
        holes=fp_lower.holes,
        bounds_min=fp_lower.bounds_min,
        bounds_max=fp_lower.bounds_max,
        bounds_width_mm=fp_lower.bounds_width_mm,
        bounds_height_mm=fp_lower.bounds_height_mm,
        area_mm2=fp_lower.area_mm2,
        hole_count=fp_lower.hole_count,
        face_indices=(),
    )
    assert _available_surface_depth_mm(loaded_stacked.mesh, fp_lower_legacy) == pytest.approx(
        2.0, abs=1e-4
    )


def test_r3_p1_3_multi_material_obj_preserves_file_triangle_order(
    tmp_path,
    client: TestClient,
):
    """R3 P1-3: Multi-object OBJ with distinct usemtl materials keeps exact file triangle order."""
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
    for f in faces_a:
        lines.append(f"f {int(f[0]) + 1} {int(f[1]) + 1} {int(f[2]) + 1}")
    lines.append("o B")
    lines.append("usemtl blue")
    offset = len(box_a.vertices)
    for f in faces_b:
        lines.append(f"f {int(f[0]) + 1 + offset} {int(f[1]) + 1 + offset} {int(f[2]) + 1 + offset}")

    obj_path = tmp_path / "two_objects_multi_mtl.obj"
    obj_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with obj_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("two_objects_multi_mtl.obj", fh, "text/plain")},
        )
    assert up.status_code == 200
    model_id = up.json()["model_file_id"]

    sel_a = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": model_id, "hit": {"face_index": 0}},
    )
    sel_b = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": model_id, "hit": {"face_index": 12}},
    )
    assert sel_a.status_code == 200
    assert sel_b.status_code == 200
    assert sel_a.json()["selection"]["plane_origin"] == pytest.approx([0.0, 0.0, 2.0], abs=1e-4)
    assert sel_b.json()["selection"]["plane_origin"] == pytest.approx([20.0, 0.0, 2.0], abs=1e-4)


def test_r3_p1_perf_1200_disjoint_cubes_subsecond_and_reused(monkeypatch: pytest.MonkeyPatch):
    """R3 New P1: Sweep-and-prune + analysis reuse keeps 1200 disjoint shells well under 0.3s."""
    import time
    from core.model_surface import cleanup as cleanup_mod

    unit = trimesh.creation.box(extents=(1.0, 1.0, 1.0))
    base_v = np.asarray(unit.vertices, dtype=np.float64)
    base_f = np.asarray(unit.faces, dtype=np.int64)
    all_v = []
    all_f = []
    for i in range(1200):
        shift = np.array([3.0 * (i % 40), 0.0, 3.0 * (i // 40)], dtype=np.float64)
        all_v.append(base_v + shift)
        all_f.append(base_f + i * len(base_v))
    grid_mesh = trimesh.Trimesh(
        vertices=np.vstack(all_v),
        faces=np.vstack(all_f),
        process=False,
    )

    t0 = time.perf_counter()
    cleaned, _report = clean_model_surface_mesh(grid_mesh)
    t_clean = time.perf_counter() - t0

    # Validation on the unchanged cleaned mesh must reuse cached analysis (0 extra component splits).
    split_calls = 0
    orig_split = cleanup_mod._edge_connected_face_components

    def _counting_split(*args, **kwargs):
        nonlocal split_calls
        split_calls += 1
        return orig_split(*args, **kwargs)

    monkeypatch.setattr(cleanup_mod, "_edge_connected_face_components", _counting_split)
    t1 = time.perf_counter()
    validate_model_surface_mesh_for_boolean(cleaned)
    t_val = time.perf_counter() - t1

    assert split_calls == 0
    assert (t_clean + t_val) < 0.3, (
        f"Expected 1200 disjoint shells cleanup+validation < 0.3s, "
        f"got clean={t_clean:.4f}s, val={t_val:.4f}s"
    )


def test_r3_p1_10_direct_face_index_singleflight_coalesces_concurrent_requests(
    tmp_path,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    """R3 P1-10: Concurrent cold /select(face_index) calls coalesce load + region-grow once."""
    import concurrent.futures
    import threading
    from api.routers.converter import model_surface as ms_router

    box_path = tmp_path / "box_direct_sf.stl"
    trimesh.creation.box(extents=(10.0, 10.0, 10.0)).export(box_path)
    with box_path.open("rb") as fh:
        up = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("box_direct_sf.stl", fh, "application/octet-stream")},
        )
    assert up.status_code == 200
    model_id = up.json()["model_file_id"]

    load_calls = 0
    select_calls = 0
    count_lock = threading.Lock()
    entered = threading.Event()
    release = threading.Event()
    orig_load = ms_router.load_model_surface_mesh
    orig_select = ms_router.select_planar_component

    def _counting_load(*args, **kwargs):
        nonlocal load_calls
        with count_lock:
            load_calls += 1
        entered.set()
        release.wait(timeout=2.0)
        return orig_load(*args, **kwargs)

    def _counting_select(*args, **kwargs):
        nonlocal select_calls
        with count_lock:
            select_calls += 1
        return orig_select(*args, **kwargs)

    monkeypatch.setattr(ms_router, "load_model_surface_mesh", _counting_load)
    monkeypatch.setattr(ms_router, "select_planar_component", _counting_select)

    def _call_direct():
        return client.post(
            "/api/convert/model-surface/select",
            json={
                "model_file_id": model_id,
                "hit": {"face_index": 0},
                "angle_tolerance_deg": 8.0,
            },
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_call_direct)
        assert entered.wait(timeout=2.0)
        f2 = pool.submit(_call_direct)
        threading.Event().wait(0.05)
        release.set()
        r1 = f1.result(timeout=5.0)
        r2 = f2.result(timeout=5.0)

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert load_calls == 1
    assert select_calls == 1
    assert r1.json()["selection"]["face_indices"] == r2.json()["selection"]["face_indices"]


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
        assert through_hole_area == 0.0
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
        scene_000 = trimesh.load(out_000, force="scene")
        base_000 = max(scene_000.geometry.values(), key=lambda g: abs(g.volume))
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
        scene_ret = trimesh.load(out_ret, force="scene")
        base_ret = max(scene_ret.geometry.values(), key=lambda g: abs(g.volume))
        assert base_ret.euler_number == 0
    finally:
        out_ret.unlink(missing_ok=True)
        art_ret.unlink(missing_ok=True)
