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
from core.model_surface.types import MODEL_SURFACE_ARTWORK_NO_OVERLAP, ModelSurfaceError
from core.model_surface.validation import (
    MODEL_SURFACE_NO_PLANAR_REGION,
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

    # Out-of-range face index raises actionable MODEL_SURFACE_NO_PLANAR_REGION.
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_NO_PLANAR_REGION):
        select_planar_component(mesh, 99999)
