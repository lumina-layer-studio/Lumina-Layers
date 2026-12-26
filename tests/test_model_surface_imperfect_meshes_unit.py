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
    MODEL_SURFACE_INVALID_FACE_INDEX,
    MODEL_SURFACE_MESH_NOT_VOLUME,
    MODEL_SURFACE_MESH_NOT_WATERTIGHT,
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
    from core.model_surface.solid_clip import profile_surface_thickness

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
    assert profile_surface_thickness(prepared_inv, top_fp).depth_min_mm == pytest.approx(1.0, abs=1e-4)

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
    assert profile_surface_thickness(prepared, top_fp_b).depth_min_mm == pytest.approx(1.0, abs=1e-4)

    # Case C: Two independent solid boxes (both inverted) both orient positive.
    box_a = trimesh.creation.box(extents=(10.0, 10.0, 10.0))
    box_b = trimesh.creation.box(extents=(8.0, 8.0, 8.0))
    box_b.apply_translation((30.0, 0.0, 0.0))
    two_solids = trimesh.util.concatenate([box_a, box_b])
    two_solids.invert()
    cleaned_two, report_two = clean_model_surface_mesh(two_solids)
    assert report_two.repaired_winding is True
    assert cleaned_two.volume == pytest.approx(1512.0, abs=1e-4)

    # Case D: An inverted crossing solid and a flipped triangle both need repair.
    outer = trimesh.creation.box(extents=(10.0, 10.0, 10.0))
    crossing = trimesh.creation.box(extents=(8.0, 8.0, 8.0))
    crossing.apply_translation((3.0, 0.0, 0.0))
    crossing.invert()
    ambiguous = trimesh.util.concatenate([outer, crossing])
    amb_faces = ambiguous.faces.copy()
    amb_faces[0] = amb_faces[0][[0, 2, 1]]
    amb_mesh = trimesh.Trimesh(vertices=ambiguous.vertices.copy(), faces=amb_faces, process=False)
    cleaned_amb, report_amb = clean_model_surface_mesh(amb_mesh)
    assert report_amb.repaired_winding
    assert prepare_model_surface_mesh_for_boolean(cleaned_amb).volume == pytest.approx(1128)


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


def test_p1_6_multi_island_selection_roundtrip(tmp_path, client: TestClient):
    """P1-6: Both HTTP paths select the same islands and preserve their public seed."""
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
    candidate = upload.json()["surface_candidates"][0]

    res_face = client.post(
        "/api/convert/model-surface/select",
        json={
            "model_file_id": model_file_id,
            "hit": {"face_index": candidate["face_index"]},
            "include_same_plane_disconnected": True,
        },
    )
    assert res_face.status_code == 200

    res_cand = client.post(
        "/api/convert/model-surface/select",
        json={
            "model_file_id": model_file_id,
            "hit": {"candidate_id": candidate["id"]},
            "include_same_plane_disconnected": True,
        },
    )
    assert res_cand.status_code == 200
    assert res_cand.json()["footprint"] == res_face.json()["footprint"]
    from core.model_surface.serialization import surface_footprint_from_payload

    fp = surface_footprint_from_payload(res_face.json()["footprint"])
    assert fp.area_mm2 == pytest.approx(200)
    assert len(fp.to_shapely().geoms) == 2
    assert fp.bounds_width_mm == pytest.approx(30)


def test_split_default_selects_both_islands_and_preserves_bore(client: TestClient):
    plate = trimesh.creation.box((58, 38, 2.4))
    slot = trimesh.creation.box((4, 44, 2)).apply_translation((0, 0, 1.4))
    bore = trimesh.creation.cylinder(4, 6, sections=96).apply_translation((-17, 6, 0))
    split = trimesh.boolean.difference([plate, slot, bore], engine="manifold")
    upload = client.post(
        "/api/convert/model-surface/upload",
        files={"model": ("split.stl", split.export(file_type="stl"), "application/octet-stream")},
    ).json()
    right = next(c for c in upload["surface_candidates"]
                 if c["normal"][2] > 0.99 and c["area_mm2"] == pytest.approx(27 * 38))
    request = {"model_file_id": upload["model_file_id"], "hit": {"candidate_id": right["id"]}}
    result = client.post("/api/convert/model-surface/select", json=request).json()
    selection = result["selection"]
    assert selection["include_same_plane_disconnected"] is True
    assert selection["seed_mode"] == "candidate"
    assert selection["candidate_id"] == right["id"]
    fp = result["footprint"]
    assert fp["bounds_width_mm"] == pytest.approx(58)
    assert fp["bounds_height_mm"] == pytest.approx(38)
    assert len(fp["extra_islands"]) == 1
    assert len(fp["holes"]) + len(fp["extra_islands"][0]["holes"]) == 1
    request["include_same_plane_disconnected"] = False
    single = client.post("/api/convert/model-surface/select", json=request).json()
    assert single["footprint"]["bounds_width_mm"] == pytest.approx(27)


def test_nested_coplanar_islands_png_mask_keeps_center_and_frame(tmp_path, client: TestClient):
    from PIL import Image
    from core.model_surface.artwork import SurfacePlacement, render_surface_artwork
    from core.model_surface.serialization import surface_footprint_from_payload

    plate = trimesh.creation.box((40, 40, 3))
    groove = trimesh.creation.box((36, 36, 2)).apply_translation((0, 0, 1.5))
    center = trimesh.creation.box((30, 30, 3))
    nested = trimesh.boolean.union(
        [trimesh.boolean.difference([plate, groove], engine="manifold"), center],
        engine="manifold",
    )
    upload = client.post(
        "/api/convert/model-surface/upload",
        files={"model": ("nested.stl", nested.export(file_type="stl"), "application/octet-stream")},
    ).json()
    inner = next(c for c in upload["surface_candidates"] if c["area_mm2"] == pytest.approx(900))
    selected = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": upload["model_file_id"], "hit": {"candidate_id": inner["id"]}},
    ).json()
    fp = surface_footprint_from_payload(selected["footprint"])
    assert fp.area_mm2 == pytest.approx(1204)

    source = tmp_path / "red.png"
    Image.new("RGBA", (240, 240), (220, 30, 30, 255)).save(source)
    full = render_surface_artwork(
        source_path=source, footprint=fp, placement=SurfacePlacement(), output_dir=tmp_path,
    )
    with Image.open(full.output_path) as img:
        # Outer rim (1 mm from edge), 1 mm groove (3 mm from edge), and center island.
        assert img.getpixel((img.width // 2, img.height // 2))[3] == 255
        assert img.getpixel((3, 3))[3] == 255
        assert img.getpixel((round(3.5 * 6), img.height // 2))[3] == 0

    centered = render_surface_artwork(
        source_path=source, footprint=fp, placement=SurfacePlacement(scale=0.5), output_dir=tmp_path,
    )
    with Image.open(centered.output_path) as img:
        assert img.getpixel((img.width // 2, img.height // 2))[3] == 255


def test_p1_7_tiny_through_hole_preserved():
    """P1-7: 0.05 mm through-hole is preserved from mesh topology and thickness profile succeeds."""
    import manifold3d as m3d
    from core.model_surface.solid_clip import profile_surface_thickness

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
    profile = profile_surface_thickness(perforated, fp)
    assert profile.bulk_thickness_mm == pytest.approx(2.0, abs=1e-4)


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

    # P2-15: 1 mm cube direct click succeeds; out-of-range raises INVALID_FACE_INDEX.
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
    assert res_small.status_code == 200
    assert res_small.json()["footprint"]["area_mm2"] == pytest.approx(1)

    res_oob = client.post(
        "/api/convert/model-surface/select",
        json={"model_file_id": tiny_id, "hit": {"face_index": 9999}},
    )
    assert res_oob.status_code == 422
    assert res_oob.json()["detail"]["error"] == MODEL_SURFACE_INVALID_FACE_INDEX


def test_r2_p0_1_multi_shell_winding_intersections_and_parity(tmp_path, client: TestClient):
    """P0-1 R2: Never short-circuit multi-shell parity on positive total volume; repair intersecting broken shells."""
    from core.model_surface.solid_clip import profile_surface_thickness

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
    assert profile_surface_thickness(cleaned_hollow, fp_hollow).depth_min_mm == pytest.approx(1.0, abs=1e-4)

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

    # Case 4: Orthogonal intersecting 10x1x1 and 1x10x1.5 boxes with face 0 flipped.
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
    assert res_cross.status_code == 200
    assert prepare_model_surface_mesh_for_boolean(load_model_surface_mesh(cross_path).mesh).volume == pytest.approx(24)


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

    with pytest.raises(ModelSurfaceError, match="model_surface_selection_too_complex"):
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
    from core.model_surface.solid_clip import profile_surface_thickness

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
    assert profile_surface_thickness(loaded_pos.mesh, fp_pos).depth_min_mm == pytest.approx(1.0, abs=1e-4)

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
    assert profile_surface_thickness(loaded_valid.mesh, fp_valid).depth_min_mm == pytest.approx(1.0, abs=1e-4)

    # 1c. A crossing bar extends both walls without filling the cavity.
    piercing_bar = trimesh.creation.box(extents=(14.0, 1.0, 1.0))
    ambiguous = trimesh.util.concatenate([_hollow_box_mesh(10.0, 8.0), piercing_bar])
    ambig_path = tmp_path / "hollow_pierced_ambiguous.stl"
    ambiguous.export(ambig_path)
    with ambig_path.open("rb") as fh:
        up_ambig = client.post(
            "/api/convert/model-surface/upload",
            files={"model": ("hollow_pierced_ambiguous.stl", fh, "application/octet-stream")},
        )
    assert up_ambig.status_code == 200
    prepared = prepare_model_surface_mesh_for_boolean(load_model_surface_mesh(ambig_path).mesh)
    assert sorted(part.volume for part in prepared.split()) == pytest.approx([-512, 1004])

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
    assert profile_surface_thickness(loaded_stacked.mesh, fp_upper).bulk_thickness_mm == pytest.approx(2.0, abs=1e-4)
    assert profile_surface_thickness(loaded_stacked.mesh, fp_lower).bulk_thickness_mm == pytest.approx(2.0, abs=1e-4)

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
    assert profile_surface_thickness(loaded_stacked.mesh, fp_lower_legacy).bulk_thickness_mm == pytest.approx(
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
        json={"include_same_plane_disconnected": False, "model_file_id": model_id, "hit": {"face_index": 0}},
    )
    sel_b = client.post(
        "/api/convert/model-surface/select",
        json={"include_same_plane_disconnected": False, "model_file_id": model_id, "hit": {"face_index": 12}},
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


def test_weld_sliver_and_prune_debris_keep_file_face_ids(tmp_path):
    box = trimesh.creation.box(extents=(20, 10, 2))
    faces = box.faces.copy()
    a, b, _ = faces[0]
    faces[0, 0] = 8
    vertices = np.vstack((
        box.vertices, box.vertices[a] + [0.0002, 0, 0],
        [[15, 0, 0], [15.04, 0, 0], [15.04, .04, 0], [15, .04, 0]],
    ))
    faces = np.vstack(([9, 10, 11], faces, [a, 8, b], [9, 11, 12]))
    path = tmp_path / "cracked.stl"
    trimesh.Trimesh(vertices, faces, process=False).export(path)
    loaded = load_model_surface_mesh(path)
    assert loaded.mesh.is_volume
    assert loaded.summary.cleanup["welded_vertices"] == 1
    assert loaded.summary.cleanup["removed_debris_faces"] == 2
    assert loaded.summary.cleanup["removed_degenerate_faces"] == 1
    assert loaded.original_to_cleaned_face_map.tolist() == [-1, *range(12), -1, -1]


def test_only_pinhole_is_capped_without_creating_a_public_seed(tmp_path):
    mesh = trimesh.creation.icosphere(subdivisions=3, radius=2)
    mesh.update_faces(np.arange(len(mesh.faces) - 1))
    path = tmp_path / "pinhole.stl"
    mesh.export(path)
    loaded = load_model_surface_mesh(path)
    assert loaded.mesh.is_volume
    assert loaded.summary.cleanup["filled_faces"] == 1
    assert len(loaded.cleaned_to_original_face_map) == len(mesh.faces)
    assert all(c.face_index < len(mesh.faces) for c in list_planar_surface_candidates(
        loaded.mesh, cleaned_to_original_face_map=loaded.cleaned_to_original_face_map,
        min_area_mm2=0.05, angle_tolerance_deg=12,
    ))


def test_rib_splits_one_visible_candidate_into_two_printable_islands():
    plate = trimesh.creation.box(extents=(30, 20, 2))
    rib = trimesh.creation.box(extents=(4, 22, 2)).apply_translation((0, 0, 1))
    mesh = trimesh.util.concatenate([plate, rib])
    candidate = next(c for c in list_planar_surface_candidates(mesh)
                     if c.normal[2] > .99 and abs(c.plane_origin[2] - 1) < 1e-6)
    assert len(candidate.footprint.islands) == 2
    assert candidate.area_mm2 == pytest.approx(520)
