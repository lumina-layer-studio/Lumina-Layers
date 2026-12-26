from __future__ import annotations

import gc
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import weakref
import xml.etree.ElementTree as ET
import zipfile

import numpy as np
import pytest
import shapely.geometry as sg
import trimesh

from core.layered_coordinate_domain import (
    LAYERED_COORDINATE_DOMAIN_CERTIFIED_KEY,
    LayeredCoordinateDomain,
    read_layered_coordinate_domain,
)
from core.vector_layer_geometry import (
    VectorLayerGeometryPolicy,
    build_vector_layered_volume,
    resolve_vector_writer_grid_mm,
)
from core.vector_engine import VectorAnalysis, VectorProcessor
from core.model_surface.assembly import (
    MODEL_SURFACE_DISPLAY_LAYER_HEIGHTS_KEY,
    MODEL_SURFACE_DISPLAY_Z_BOUNDS_KEY,
    MODEL_SURFACE_LOGICAL_XY_BOUNDS_KEY,
    OverlaySceneResult,
    PreparedSurfacePattern,
    _pattern_footprint_in_surface_coordinates,
    _pattern_layer_heights_mm,
    _pattern_xy_bounds_mm,
    _pattern_z_bounds_mm,
    apply_model_transform_to_overlay_scene,
    build_embedded_overlay_scene,
    cut_surface_pocket,
    orient_overlay_scene_for_print,
)
from core.model_surface.solid_clip import profile_surface_thickness
from core.model_surface.footprint import build_surface_footprint
from core.model_surface.serialization import surface_footprint_from_payload
from core.model_surface.pipeline import (
    _build_pattern_scene,
    _build_scene_printable_footprint,
    build_surface_overlay_scene,
)
from core.model_surface.types import ModelSurfaceError, PlaneFrame, SurfaceFootprint
from core.model_surface.validation import MODEL_SURFACE_INSUFFICIENT_THICKNESS
from utils.bambu_3mf_writer import export_scene_with_bambu_metadata


def _upward_horizontal_area_at_z(
    mesh: trimesh.Trimesh,
    z_mm: float,
) -> float:
    triangle_z = np.asarray(mesh.vertices)[np.asarray(mesh.faces), 2]
    on_plane = np.all(np.isclose(triangle_z, z_mm, atol=1e-6), axis=1)
    upward = np.asarray(mesh.face_normals)[:, 2] > 1.0 - 1e-6
    return float(np.asarray(mesh.area_faces)[on_plane & upward].sum())


def _edge_incidence_counts(mesh: trimesh.Trimesh) -> np.ndarray:
    edges = np.asarray(mesh.edges_sorted, dtype=np.int64)
    _unique, counts = np.unique(edges, axis=0, return_counts=True)
    return counts


def _rotation_y(degrees: float) -> np.ndarray:
    return trimesh.transformations.rotation_matrix(
        np.deg2rad(float(degrees)),
        [0.0, 1.0, 0.0],
    )


def _contact_pattern_overlay(
    *,
    surface_tilt_y_deg: float,
) -> OverlaySceneResult:
    full_matrix = np.array([[[0, -1], [-1, 0]]], dtype=np.int16)
    pattern = _build_pattern_scene(
        {
            "full_matrix": full_matrix,
            "slot_names": ["Artwork"],
            "preview_colors": {0: [255, 0, 0, 255]},
            "target_h": 2,
            "pixel_scale": 1.0,
            "color_layers": 1,
            "layer_height_mm": 0.08,
            "bambu_face_orientation": "down",
        }
    )
    surface_rotation = _rotation_y(surface_tilt_y_deg)
    base = trimesh.creation.box(extents=(2.0, 2.0, 3.0))
    base.apply_transform(surface_rotation)

    def rotated(vector: tuple[float, float, float]) -> tuple[float, float, float]:
        homogeneous = np.asarray([*vector, 0.0], dtype=np.float64)
        return tuple((surface_rotation @ homogeneous)[:3])

    surface_origin = tuple(
        (surface_rotation @ np.asarray([0.0, 0.0, 1.5, 1.0]))[:3]
    )
    footprint = SurfaceFootprint(
        frame=PlaneFrame(
            origin=surface_origin,
            normal=rotated((0.0, 0.0, 1.0)),
            u_axis=rotated((1.0, 0.0, 0.0)),
            v_axis=rotated((0.0, 1.0, 0.0)),
        ),
        outer=((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)),
        holes=(),
        bounds_min=(-1.0, -1.0),
        bounds_max=(1.0, 1.0),
        bounds_width_mm=2.0,
        bounds_height_mm=2.0,
        area_mm2=4.0,
        hole_count=0,
    )
    return build_embedded_overlay_scene(
        base_mesh=base,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.08,
        base_slot_name="surface_base",
        base_color=(245, 245, 245),
        allow_uncut_base=True,
        _take_pattern_ownership=True,
    )


def _object_mesh_from_3mf(
    output_path,
    *,
    object_name: str,
) -> tuple[ET.Element, trimesh.Trimesh]:
    namespace = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
    with zipfile.ZipFile(output_path) as package:
        root = ET.fromstring(package.read("3D/Objects/object_1.model"))
    objects = root.findall("./m:resources/m:object", namespace)
    exported = next(item for item in objects if item.attrib.get("name") == object_name)
    vertices = np.asarray(
        [
            [float(vertex.attrib[axis]) for axis in ("x", "y", "z")]
            for vertex in exported.findall("./m:mesh/m:vertices/m:vertex", namespace)
        ],
        dtype=np.float64,
    )
    faces = np.asarray(
        [
            [int(face.attrib[index]) for index in ("v1", "v2", "v3")]
            for face in exported.findall("./m:mesh/m:triangles/m:triangle", namespace)
        ],
        dtype=np.int64,
    )
    return exported, trimesh.Trimesh(vertices=vertices, faces=faces, process=False)


def test_build_embedded_overlay_scene_keeps_bounds_and_adds_base_slot():
    base = trimesh.creation.box(extents=(20.0, 10.0, 3.0))
    color = trimesh.creation.box(extents=(20.0, 10.0, 0.4))
    color.apply_translation((0.0, 0.0, 0.2))
    pattern = trimesh.Scene({"color_ff0000": color})
    footprint = SurfaceFootprint(
        frame=PlaneFrame(
            origin=(0.0, 0.0, 1.5),
            normal=(0.0, 0.0, 1.0),
            u_axis=(1.0, 0.0, 0.0),
            v_axis=(0.0, 1.0, 0.0),
        ),
        outer=((-10.0, -5.0), (10.0, -5.0), (10.0, 5.0), (-10.0, 5.0), (-10.0, -5.0)),
        holes=(),
        bounds_min=(-10.0, -5.0),
        bounds_max=(10.0, 5.0),
        bounds_width_mm=20.0,
        bounds_height_mm=10.0,
        area_mm2=200.0,
        hole_count=0,
    )

    result = build_embedded_overlay_scene(
        base_mesh=base,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.4,
        base_slot_name="surface_base",
        base_color=(245, 245, 245),
        allow_uncut_base=True,
    )

    assert "surface_base" in result.scene.geometry
    assert "color_ff0000" in result.scene.geometry
    assert result.slot_names == ["surface_base", "color_ff0000"]
    np.testing.assert_allclose(
        np.asarray(result.scene.bounds)[:, :2],
        np.asarray(base.bounds)[:, :2],
    )
    assert result.scene.bounds[0][2] == pytest.approx(base.bounds[0][2])
    assert result.scene.bounds[1][2] == pytest.approx(base.bounds[1][2])


def test_build_embedded_overlay_scene_preserves_transparent_canvas_surface():
    full_matrix = np.full((1, 10, 20), -1, dtype=np.int16)
    full_matrix[0, 1:3, 2:6] = 0
    pattern = _build_pattern_scene(
        {
            "full_matrix": full_matrix,
            "slot_names": ["Artwork"],
            "preview_colors": {0: [255, 0, 0, 255]},
            "target_h": 10,
            "pixel_scale": 1.0,
            "color_layers": 1,
            "layer_height_mm": 0.08,
            "bambu_face_orientation": "down",
        }
    )
    base = trimesh.creation.box(extents=(20.0, 10.0, 3.0))
    footprint = SurfaceFootprint(
        frame=PlaneFrame(
            origin=(0.0, 0.0, 1.5),
            normal=(0.0, 0.0, 1.0),
            u_axis=(1.0, 0.0, 0.0),
            v_axis=(0.0, 1.0, 0.0),
        ),
        outer=((-10.0, -5.0), (10.0, -5.0), (10.0, 5.0), (-10.0, 5.0)),
        holes=(),
        bounds_min=(-10.0, -5.0),
        bounds_max=(10.0, 5.0),
        bounds_width_mm=20.0,
        bounds_height_mm=10.0,
        area_mm2=200.0,
        hole_count=0,
    )

    result = build_embedded_overlay_scene(
        base_mesh=base,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.08,
        base_slot_name="surface_base",
        base_color=(245, 245, 245),
    )

    cut_base = result.scene.geometry["surface_base"]
    assert _upward_horizontal_area_at_z(cut_base, 1.5) == pytest.approx(
        192.0,
        abs=1e-5,
    )


def test_build_embedded_overlay_scene_preserves_source_orientation_and_canvas_margins():
    full_matrix = np.full((1, 10, 20), -1, dtype=np.int16)
    full_matrix[0, 1:3, 2:6] = 0
    pattern = _build_pattern_scene(
        {
            "full_matrix": full_matrix,
            "slot_names": ["Artwork"],
            "preview_colors": {0: [255, 0, 0, 255]},
            "target_h": 10,
            "pixel_scale": 1.0,
            "color_layers": 1,
            "layer_height_mm": 0.08,
            "bambu_face_orientation": "down",
        }
    )
    assert pattern.metadata[MODEL_SURFACE_LOGICAL_XY_BOUNDS_KEY] == pytest.approx(
        (0.0, 0.0, 20.0, 10.0)
    )
    base = trimesh.creation.box(extents=(20.0, 10.0, 3.0))
    footprint = SurfaceFootprint(
        frame=PlaneFrame(
            origin=(0.0, 0.0, 1.5),
            normal=(0.0, 0.0, 1.0),
            u_axis=(1.0, 0.0, 0.0),
            v_axis=(0.0, 1.0, 0.0),
        ),
        outer=((-10.0, -5.0), (10.0, -5.0), (10.0, 5.0), (-10.0, 5.0)),
        holes=(),
        bounds_min=(-10.0, -5.0),
        bounds_max=(10.0, 5.0),
        bounds_width_mm=20.0,
        bounds_height_mm=10.0,
        area_mm2=200.0,
        hole_count=0,
    )

    result = build_embedded_overlay_scene(
        base_mesh=base,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.08,
        base_slot_name="surface_base",
        base_color=(245, 245, 245),
        allow_uncut_base=True,
    )

    artwork_bounds = np.asarray(result.scene.geometry["Artwork"].bounds)
    np.testing.assert_allclose(artwork_bounds[:, 0], [-8.0, -4.0], atol=1e-6)
    np.testing.assert_allclose(artwork_bounds[:, 1], [2.0, 4.0], atol=1e-6)
    np.testing.assert_allclose(
        artwork_bounds[1, :2] - artwork_bounds[0, :2],
        [4.0, 2.0],
        atol=1e-6,
    )


def test_raster_pattern_publishes_one_certified_coordinate_domain() -> None:
    full_matrix = np.zeros((2, 3, 5), dtype=np.int16)
    pattern = _build_pattern_scene(
        {
            "full_matrix": full_matrix,
            "slot_names": ["Artwork"],
            "preview_colors": {0: [255, 0, 0, 255]},
            "target_h": 3,
            "pixel_scale": 0.2,
            "color_layers": 2,
            "layer_height_mm": 0.08,
            "bambu_face_orientation": "down",
        }
    )

    domain = read_layered_coordinate_domain(
        pattern.scene,
        require_certified=True,
    )
    assert domain is not None
    assert domain.xy_grid_mm == 0.2
    assert domain.canvas_max_units == (5, 3)
    assert domain.layer_heights_mm == (0.08, 0.08)
    assert _pattern_xy_bounds_mm(pattern) == domain.writer_canvas_bounds_mm
    assert _pattern_z_bounds_mm(pattern) == domain.writer_z_bounds_mm


def test_pattern_bounds_reject_malformed_certification_marker() -> None:
    pattern = trimesh.Scene({"Artwork": trimesh.creation.box(extents=(1, 1, 1))})
    pattern.metadata[LAYERED_COORDINATE_DOMAIN_CERTIFIED_KEY] = True

    with pytest.raises(ModelSurfaceError, match="coordinate-domain"):
        _pattern_xy_bounds_mm(pattern)


def test_native_vector_pattern_is_normalized_before_surface_assembly():
    artwork = trimesh.creation.box(extents=(2.0, 6.0, 0.08))
    artwork.apply_translation((3.0, 5.0, 0.04))
    export_mirror = np.asarray(
        [
            [-1.0, 0.0, 0.0, 0.0],
            [0.0, -1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ]
    )
    artwork.apply_transform(export_mirror)
    source_scene = trimesh.Scene({"Black": artwork})

    pattern = _build_pattern_scene(
        {
            "is_svg_vector": True,
            "scene": source_scene,
            "vector_analysis": SimpleNamespace(
                slot_names=("Black",),
                num_channels=1,
                bbox=(0.0, 0.0, 20.0, 10.0),
                scale_factor=1.0,
                num_layers=1,
                matched_shapes=(
                    {
                        "geometry": sg.box(2.0, 2.0, 4.0, 8.0),
                        "recipe": (0,),
                    },
                ),
            ),
            "layer_height_mm": 0.08,
        }
    )

    np.testing.assert_allclose(
        source_scene.geometry["Black"].bounds[:, 0],
        [-4.0, -2.0],
        atol=1e-6,
    )
    np.testing.assert_allclose(
        pattern.geometry["Black"].bounds[:, 0],
        [2.0, 4.0],
        atol=1e-6,
    )


@pytest.mark.parametrize(
    ("canvas_width", "canvas_height", "target_width_mm"),
    [
        pytest.param(1156.0, 819.0, 60.0, id="reported-svg"),
        pytest.param(40000.0, 1.0, 10.0, id="positive-half-grid"),
    ],
)
def test_native_vector_pattern_uses_canonical_grid_canvas_bounds(
    canvas_width,
    canvas_height,
    target_width_mm,
):
    scale_factor = target_width_mm / canvas_width
    artwork = build_vector_layered_volume(
        [
            {
                "geometry": sg.box(0.0, 0.0, canvas_width, canvas_height),
                "height": 0.08,
                "z_offset": 0.0,
            }
        ],
        scale_mm_per_svg_unit=scale_factor,
    )
    assert artwork is not None
    artwork.apply_transform(
        np.asarray(
            [
                [-1.0, 0.0, 0.0, 0.0],
                [0.0, -1.0, 0.0, 0.0],
                [0.0, 0.0, 1.0, 0.0],
                [0.0, 0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )
    )
    source_scene = trimesh.Scene({"Black": artwork})

    pattern = _build_pattern_scene(
        {
            "is_svg_vector": True,
            "scene": source_scene,
            "vector_analysis": SimpleNamespace(
                slot_names=("Black",),
                num_channels=1,
                bbox=(0.0, 0.0, canvas_width, canvas_height),
                scale_factor=scale_factor,
                num_layers=1,
                matched_shapes=(),
            ),
            "layer_height_mm": 0.08,
            "bambu_face_orientation": "down",
        }
    )

    grid_mm = VectorLayerGeometryPolicy().grid_mm
    expected_width_mm = (
        np.floor(canvas_width * scale_factor / grid_mm + 0.5) * grid_mm
    )
    expected_height_mm = (
        np.floor(canvas_height * scale_factor / grid_mm + 0.5) * grid_mm
    )
    domain = read_layered_coordinate_domain(
        pattern.scene,
        require_certified=True,
    )
    assert domain is not None
    expected_bounds = domain.writer_canvas_bounds_mm
    assert pattern.metadata[MODEL_SURFACE_LOGICAL_XY_BOUNDS_KEY] == expected_bounds
    assert _pattern_xy_bounds_mm(pattern.scene) == expected_bounds
    actual_bounds = np.asarray(pattern.bounds, dtype=np.float32).astype(np.float64)
    assert actual_bounds[0, 0] >= expected_bounds[0]
    assert actual_bounds[0, 1] >= expected_bounds[1]
    assert actual_bounds[1, 0] <= expected_bounds[2]
    assert actual_bounds[1, 1] <= expected_bounds[3]


def test_native_vector_pattern_ownership_transfer_reuses_mesh_and_releases_scene():
    artwork = trimesh.creation.box(extents=(2.0, 2.0, 0.08))
    artwork.apply_translation((2.0, -2.0, 0.04))
    ctx = {
        "is_svg_vector": True,
        "scene": trimesh.Scene({"Black": artwork}),
        "vector_analysis": SimpleNamespace(
            slot_names=("Black",),
            num_channels=1,
            bbox=(0.0, 0.0, 10.0, 10.0),
            scale_factor=1.0,
            num_layers=1,
        ),
        "layer_height_mm": 0.08,
        "bambu_face_orientation": "up",
    }
    source_scene_ref = weakref.ref(ctx["scene"])

    pattern = _build_pattern_scene(ctx, _take_vector_scene_ownership=True)
    gc.collect()

    assert source_scene_ref() is None
    assert "scene" not in ctx
    assert "vector_analysis" not in ctx
    assert pattern.geometry["Black"] is artwork
    np.testing.assert_allclose(
        pattern.geometry["Black"].bounds[:, 1],
        [7.0, 9.0],
        atol=1e-6,
    )


def test_owned_model_surface_pipeline_does_not_copy_complete_scenes():
    base = trimesh.creation.box(extents=(20.0, 10.0, 3.0))
    color = trimesh.creation.box(extents=(2.0, 2.0, 0.08))
    color.apply_translation((0.0, 0.0, 0.04))
    pattern = trimesh.Scene({"Artwork": color})
    footprint = SurfaceFootprint(
        frame=PlaneFrame(
            origin=(0.0, 0.0, 1.5),
            normal=(0.0, 0.0, 1.0),
            u_axis=(1.0, 0.0, 0.0),
            v_axis=(0.0, 1.0, 0.0),
        ),
        outer=((-10.0, -5.0), (10.0, -5.0), (10.0, 5.0), (-10.0, 5.0)),
        holes=(),
        bounds_min=(-10.0, -5.0),
        bounds_max=(10.0, 5.0),
        bounds_width_mm=20.0,
        bounds_height_mm=10.0,
        area_mm2=200.0,
        hole_count=0,
    )

    assembled = build_embedded_overlay_scene(
        base_mesh=base,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.08,
        base_slot_name="surface_base",
        base_color=(245, 245, 245),
        allow_uncut_base=True,
        _take_pattern_ownership=True,
    )
    assert assembled.scene.geometry["Artwork"] is color

    transformed = apply_model_transform_to_overlay_scene(
        assembled,
        {"rotation_deg": {"x": 0, "y": 0, "z": 90}},
        _copy_scene=False,
    )
    assert transformed.scene is assembled.scene

    oriented = orient_overlay_scene_for_print(
        transformed,
        "down",
        _copy_scene=False,
    )
    assert oriented.scene is assembled.scene


@pytest.mark.parametrize(
    ("surface_tilt_y_deg", "user_rotation_y_deg"),
    [
        pytest.param(0.0, 0.0, id="axis-aligned-control"),
        pytest.param(0.0, 90.0, id="quarter-turn-control"),
        pytest.param(0.0, 15.0, id="user-rotation"),
        pytest.param(15.0, 0.0, id="tilted-surface-frame"),
    ],
)
def test_contacting_surface_pattern_exports_after_rigid_rotation(
    tmp_path,
    surface_tilt_y_deg: float,
    user_rotation_y_deg: float,
) -> None:
    """Contact shells remain printable through the complete surface workflow."""

    assembled = _contact_pattern_overlay(
        surface_tilt_y_deg=surface_tilt_y_deg,
    )
    transformed = apply_model_transform_to_overlay_scene(
        assembled,
        {
            "rotation_deg": {
                "x": 0.0,
                "y": user_rotation_y_deg,
                "z": 0.0,
            }
        },
        _copy_scene=False,
    )
    oriented = orient_overlay_scene_for_print(
        transformed,
        "down",
        _copy_scene=False,
    )
    output_path = tmp_path / (
        f"surface-contact-{surface_tilt_y_deg:g}-{user_rotation_y_deg:g}.3mf"
    )

    export_scene_with_bambu_metadata(
        scene=oriented.scene,
        output_path=str(output_path),
        slot_names=oriented.slot_names,
        preview_colors=oriented.preview_colors,
        settings={},
        color_mode="BW",
        printer_id="bambu-p2s",
        slicer="BambuStudio",
        enable_wipe_tower_auto_placement=False,
    )

    surface_object, _surface_mesh = _object_mesh_from_3mf(
        output_path,
        object_name="surface_base",
    )
    artwork_object, artwork_mesh = _object_mesh_from_3mf(
        output_path,
        object_name="Artwork",
    )
    assert surface_object.attrib["pid"] == artwork_object.attrib["pid"]
    assert surface_object.attrib["pindex"] != artwork_object.attrib["pindex"]
    assert len(artwork_mesh.vertices) == 16
    assert len(artwork_mesh.faces) == 24
    assert abs(float(artwork_mesh.volume)) == pytest.approx(0.16, abs=0.0001)
    for vertex_start, face_start in ((0, 0), (8, 12)):
        leaf = trimesh.Trimesh(
            vertices=np.asarray(artwork_mesh.vertices)[
                vertex_start : vertex_start + 8
            ],
            faces=np.asarray(artwork_mesh.faces)[face_start : face_start + 12]
            - vertex_start,
            process=False,
        )
        assert leaf.is_watertight
        assert leaf.is_winding_consistent
        assert np.all(_edge_incidence_counts(leaf) == 2)










def test_surface_pattern_preserves_both_lobes_and_small_hole_when_mapped():
    base = trimesh.creation.box(extents=(20.0, 20.0, 2.0))
    top = tuple(np.flatnonzero(base.face_normals[:, 2] > 0.99))
    footprint = build_surface_footprint(base, top)
    # Fit a 10 mm pattern onto a 20 mm surface. The hole lies in the upper lobe.
    scene = trimesh.Scene(trimesh.creation.box(extents=(10.0, 10.0, 0.08)))
    bow_tie = sg.Polygon(
        [(-5, -5), (5, 5), (-5, 5), (5, -5)],
        holes=[sg.box(0, 3, 0.01, 3.02).exterior.coords],
    )
    area = _pattern_footprint_in_surface_coordinates(
        PreparedSurfacePattern(scene, bow_tie), footprint,
    )
    assert area.is_valid
    assert area.area == pytest.approx(200.0 - 0.02 * 0.04, abs=1e-9)
    assert sum(len(part.interiors) for part in area.geoms) == 1


def test_native_vector_pattern_footprint_excludes_transparent_and_air_shapes():
    artwork = trimesh.creation.box(extents=(2.25, 2.0, 0.08))
    artwork.apply_translation((-3.125, -2.0, 0.04))
    source_scene = trimesh.Scene({"Black": artwork})

    pattern = _build_pattern_scene(
        {
            "is_svg_vector": True,
            "scene": source_scene,
            "vector_analysis": SimpleNamespace(
                slot_names=("Black",),
                num_channels=1,
                num_layers=1,
                bbox=(0.0, 0.0, 20.0, 10.0),
                scale_factor=1.0,
                matched_shapes=(
                    {"geometry": sg.box(2.0, 1.0, 4.0, 3.0), "recipe": (0,)},
                    {"geometry": sg.box(10.0, 1.0, 12.0, 3.0), "recipe": (-1,)},
                ),
            ),
            "layer_height_mm": 0.08,
            "bambu_face_orientation": "down",
        }
    )

    assert pattern.printable_footprint.area == pytest.approx(4.5)
    assert pattern.printable_footprint.bounds == pytest.approx(
        (2.0, 7.0, 4.25, 9.0)
    )


def test_build_surface_overlay_scene_orients_selected_face_toward_build_plate(
    monkeypatch,
):
    base = trimesh.creation.box(extents=(20.0, 10.0, 2.0))
    base.apply_translation((0.0, 0.0, 1.0))
    artwork = trimesh.creation.box(extents=(2.0, 2.0, 0.4))
    artwork.apply_translation((-8.0, 0.0, 1.8))
    assembled = OverlaySceneResult(
        scene=trimesh.Scene({"surface_base": base, "Artwork": artwork}),
        slot_names=["surface_base", "Artwork"],
        preview_colors={
            "surface_base": (245, 245, 245),
            "Artwork": (255, 0, 0),
        },
    )
    footprint = SurfaceFootprint(
        frame=PlaneFrame(
            origin=(0.0, 0.0, 2.0),
            normal=(0.0, 0.0, 1.0),
            u_axis=(1.0, 0.0, 0.0),
            v_axis=(0.0, 1.0, 0.0),
        ),
        outer=((-10.0, -5.0), (10.0, -5.0), (10.0, 5.0), (-10.0, 5.0)),
        holes=(),
        bounds_min=(-10.0, -5.0),
        bounds_max=(10.0, 5.0),
        bounds_width_mm=20.0,
        bounds_height_mm=10.0,
        area_mm2=200.0,
        hole_count=0,
    )
    monkeypatch.setattr(
        "core.model_surface.pipeline.load_model_surface_mesh",
        lambda _path: SimpleNamespace(mesh=base),
    )
    monkeypatch.setattr(
        "core.model_surface.pipeline.build_image_model_context",
        lambda **_kwargs: {
            "full_matrix": np.zeros((1, 1, 1), dtype=np.int16),
            "slot_names": ["Artwork"],
            "preview_colors": {0: [255, 0, 0, 255]},
            "target_h": 1,
            "pixel_scale": 1.0,
            "color_layers": 1,
            "layer_height_mm": 0.4,
            "bambu_face_orientation": "down",
        },
    )
    monkeypatch.setattr(
        "core.model_surface.pipeline.build_embedded_overlay_scene",
        lambda **_kwargs: assembled,
    )

    result = build_surface_overlay_scene(
        model_path="plate.stl",
        artwork_image_path="art.png",
        lut_path="colors.npy",
        converter_params={},
        footprint=footprint,
        pocket_depth_mm=0.4,
    )

    artwork_bounds = np.asarray(result.scene.geometry["Artwork"].bounds)
    np.testing.assert_allclose(artwork_bounds[:, 0], [7.0, 9.0], atol=1e-6)
    np.testing.assert_allclose(artwork_bounds[:, 2], [0.0, 0.4], atol=1e-6)
    np.testing.assert_allclose(result.scene.bounds[:, 2], [0.0, 2.0], atol=1e-6)


@pytest.mark.parametrize("backing_index, expected_index", [(0, 0), (3, 3), (None, 2)])
def test_surface_base_reuses_selected_material_and_preserves_unused_palette(
    monkeypatch, tmp_path, backing_index, expected_index,
):
    base = trimesh.creation.box(extents=(20, 10, 3))
    names = ["PETG Red", "PETG Yellow", "PETG White", "PETG Blue"]
    colors = {0: (230, 10, 20), 1: (230, 220, 10), 2: (240, 240, 235), 3: (10, 20, 230)}
    ctx = {
        "material_source": "material_archive", "material_backing_material_index": backing_index,
        "material_base_channel_idx": 2, "slot_names": names, "preview_colors": colors,
        "bambu_face_orientation": "down",
    }
    pattern_mesh = trimesh.creation.box(extents=(2, 2, .08))
    pattern_mesh.apply_translation((1, 1, .04))
    pattern = PreparedSurfacePattern(trimesh.Scene({names[0]: pattern_mesh}), sg.box(0, 0, 2, 2))
    footprint = SurfaceFootprint(
        frame=PlaneFrame((0, 0, 1.5), (0, 0, 1), (1, 0, 0), (0, 1, 0)),
        outer=((-10, -5), (10, -5), (10, 5), (-10, 5)), holes=(),
        bounds_min=(-10, -5), bounds_max=(10, 5),
        bounds_width_mm=20, bounds_height_mm=10, area_mm2=200, hole_count=0,
    )
    monkeypatch.setattr("core.model_surface.pipeline.load_model_surface_mesh", lambda _: SimpleNamespace(mesh=base))
    monkeypatch.setattr("core.model_surface.pipeline.build_image_model_context", lambda **_: ctx)
    monkeypatch.setattr("core.model_surface.pipeline._build_pattern_scene", lambda *_, **__: pattern)

    overlay = build_surface_overlay_scene(model_path="model.stl", artwork_image_path="art.png",
        lut_path="unused.npy", converter_params={}, footprint=footprint, pocket_depth_mm=.08)

    assert overlay.scene.geometry["surface_base"].metadata["bambu_material_name"] == names[expected_index]
    assert overlay.preview_colors["surface_base"] == colors[expected_index]
    assert overlay.project_slot_names == names
    output = tmp_path / "surface-material.3mf"
    export_scene_with_bambu_metadata(scene=overlay.scene, output_path=str(output),
        slot_names=overlay.slot_names, preview_colors=overlay.preview_colors,
        project_slot_names=overlay.project_slot_names, settings={}, printer_id="bambu-p2s",
        enable_wipe_tower_auto_placement=False)
    with zipfile.ZipFile(output) as archive:
        project = json.loads(archive.read("Metadata/project_settings.config"))
        model_settings = ET.fromstring(archive.read("Metadata/model_settings.config"))
    assert project["filament_type"] == ["PETG"] * 4
    assert len(project["filament_colour"]) == 4
    parts = model_settings.findall("./object/part")
    base_part = next(p for p in parts if p.find("./metadata[@key='name']").get("value") == "surface_base")
    assert base_part.find("./metadata[@key='extruder']").get("value") == str(expected_index + 1)


def test_pattern_logical_xy_bounds_reject_geometry_outside_canvas():
    color = trimesh.creation.box(extents=(4.0, 2.0, 0.08))
    color.apply_translation((3.0, 2.0, 0.04))
    pattern = trimesh.Scene({"Artwork": color})
    pattern.metadata[MODEL_SURFACE_LOGICAL_XY_BOUNDS_KEY] = (0.0, 0.0, 4.0, 4.0)

    with pytest.raises(ModelSurfaceError, match="exceeds its logical XY bounds"):
        _pattern_xy_bounds_mm(pattern)


@pytest.mark.parametrize("legacy_domain", [False, True])
def test_pattern_logical_xy_bounds_accept_float32_writer_rounding(
    legacy_domain: bool,
) -> None:
    canvas_width = 814.0
    canvas_height = 947.0
    target_width_mm = 115.59999084472656
    scale_factor = target_width_mm / canvas_width
    domain = LayeredCoordinateDomain.from_canvas_and_layers(
        width_mm=target_width_mm,
        height_mm=canvas_height * scale_factor,
        xy_grid_mm=(
            0.0001 if legacy_domain else resolve_vector_writer_grid_mm(
                canvas_height * scale_factor,
            )
        ),
        layer_heights_mm=(0.08,),
    )
    logical_width_mm = domain.canvas_max_units[0] * domain.xy_grid_mm
    logical_height_mm = domain.canvas_max_units[1] * domain.xy_grid_mm
    writer_width_mm = max(
        logical_width_mm,
        float(np.float32(logical_width_mm)),
    )
    writer_height_mm = float(np.float32(logical_height_mm))
    color = trimesh.creation.box(
        extents=(writer_width_mm, writer_height_mm, 0.08)
    )
    color.apply_translation(
        (-writer_width_mm / 2.0, -writer_height_mm / 2.0, 0.04)
    )
    pattern = _build_pattern_scene(
        {
            "is_svg_vector": True,
            "scene": trimesh.Scene({"Artwork": color}),
            "vector_analysis": SimpleNamespace(
                slot_names=("Artwork",),
                bbox=(0.0, 0.0, canvas_width, canvas_height),
                scale_factor=scale_factor,
                num_layers=1,
                coordinate_domain=domain if legacy_domain else None,
            ),
            "layer_height_mm": 0.08,
            "bambu_face_orientation": "down",
        }
    )
    domain = read_layered_coordinate_domain(
        pattern.scene,
        require_certified=True,
    )
    assert domain is not None
    logical_bounds = domain.writer_canvas_bounds_mm

    assert pattern.metadata[MODEL_SURFACE_LOGICAL_XY_BOUNDS_KEY] == logical_bounds
    assert _pattern_xy_bounds_mm(pattern) == logical_bounds


def test_pattern_display_bounds_accept_float32_writer_rounding():
    logical_height_mm = 0.4
    writer_height_mm = float(np.float32(logical_height_mm))
    color = trimesh.creation.box(extents=(4.0, 4.0, writer_height_mm))
    color.apply_translation((-2.0, -2.0, writer_height_mm / 2.0))
    layer_heights_mm = (0.08,) * 5
    pattern = _build_pattern_scene(
        {
            "is_svg_vector": True,
            "scene": trimesh.Scene({"Artwork": color}),
            "vector_analysis": SimpleNamespace(
                slot_names=("Artwork",),
                bbox=(0.0, 0.0, 4.0, 4.0),
                scale_factor=1.0,
                num_layers=5,
            ),
            "layer_height_mm": 0.08,
            "bambu_face_orientation": "down",
        }
    )

    assert pattern.metadata[MODEL_SURFACE_DISPLAY_Z_BOUNDS_KEY] == (
        0.0,
        writer_height_mm,
    )
    assert _pattern_z_bounds_mm(pattern) == (0.0, writer_height_mm)
    assert _pattern_layer_heights_mm(pattern) == layer_heights_mm


def _build_real_gray_vector_pattern(
    layer_count: int,
) -> tuple[PreparedSurfacePattern, VectorAnalysis, list[str]]:
    canvas_width = 814.0
    canvas_height = 947.0
    target_width_mm = 115.59999084472656
    scale_factor = target_width_mm / canvas_width
    geometries = [
        sg.Polygon(
            [(50, 50), (220, 50), (220, 300), (50, 300)],
            holes=[[(90, 90), (160, 90), (160, 180), (90, 180)]],
        ),
        sg.MultiPolygon(
            [
                sg.box(260, 60, 340, 150),
                sg.box(350, 180, 450, 280),
            ]
        ),
        sg.box(450, 280, 540, 370),
        sg.Polygon([(700, 900), (760, 850), (814, 900), (780, 947)]),
    ]
    slot_names = ["White", "Red", "Yellow", "Blue"]
    processor = VectorProcessor.__new__(VectorProcessor)
    processor.color_mode = "4-Color (RYBW)"
    processor.enable_fridge_magnet = False
    processor.enable_coating = False
    processor.enable_outline = False
    processor.layer_height_mm = 0.08
    processor._merge_backing_into_material = False
    analysis = VectorAnalysis(
        shape_data=[None] * 167,
        clipped_shapes=[None] * 294,
        matched_shapes=[
            {
                "geometry": geometry,
                "recipe": [material_index] * layer_count,
            }
            for material_index, geometry in enumerate(geometries)
        ],
        silhouette=sg.GeometryCollection(geometries).buffer(0),
        scale_factor=scale_factor,
        bbox=(17.0, 23.0, canvas_width, canvas_height),
        color_conf={},
        slot_names=slot_names,
        num_channels=4,
        num_layers=layer_count,
        preview_colors={
            index: [index * 60, index * 40, index * 20, 255]
            for index in range(4)
        },
    )
    source_scene = processor.build_mesh(
        analysis=analysis,
        thickness_mm=0.0,
        structure_mode="Single-sided",
    )

    pattern = _build_pattern_scene(
        {
            "is_svg_vector": True,
            "scene": source_scene,
            "vector_analysis": analysis,
            "layer_height_mm": 0.08,
            "bambu_face_orientation": "down",
        }
    )
    return pattern, analysis, slot_names


@pytest.mark.parametrize("layer_count", [5, 10])
def test_real_gray_parameters_share_one_domain_across_four_materials(
    layer_count: int,
) -> None:
    """The reported canvas survives margins, holes, islands, and contacts."""

    pattern, analysis, slot_names = _build_real_gray_vector_pattern(layer_count)

    domain = read_layered_coordinate_domain(
        pattern.scene,
        require_certified=True,
    )
    assert domain == analysis.coordinate_domain
    assert tuple(pattern.geometry) == tuple(slot_names)
    assert domain.layer_heights_mm == (0.08,) * layer_count
    assert _pattern_xy_bounds_mm(pattern) == domain.writer_canvas_bounds_mm
    assert _pattern_z_bounds_mm(pattern) == domain.writer_z_bounds_mm


def test_real_gray_backface_survives_y180_model_transform() -> None:
    """The reported back face remains printable after its model rotation."""

    layer_count = 5
    pattern, _analysis, slot_names = _build_real_gray_vector_pattern(layer_count)
    footprint_width_mm = 115.59999084472656
    footprint_height_mm = 81.89998626708984
    half_width = footprint_width_mm / 2.0
    half_height = footprint_height_mm / 2.0
    footprint = SurfaceFootprint(
        frame=PlaneFrame(
            origin=(0.0, 0.0, -1.9),
            normal=(0.0, 0.0, -1.0),
            u_axis=(1.0, 0.0, 0.0),
            v_axis=(0.0, -1.0, 0.0),
        ),
        outer=(
            (-half_width, -half_height),
            (half_width, -half_height),
            (half_width, half_height),
            (-half_width, half_height),
            (-half_width, -half_height),
        ),
        holes=(),
        bounds_min=(-half_width, -half_height),
        bounds_max=(half_width, half_height),
        bounds_width_mm=footprint_width_mm,
        bounds_height_mm=footprint_height_mm,
        area_mm2=footprint_width_mm * footprint_height_mm,
        hole_count=0,
    )
    base = trimesh.creation.box(
        extents=(footprint_width_mm, footprint_height_mm, 3.8)
    )
    assembled = build_embedded_overlay_scene(
        base_mesh=base,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.08 * layer_count,
        base_slot_name="surface_base",
        base_color=(245, 245, 245),
        allow_uncut_base=True,
    )
    transformed = apply_model_transform_to_overlay_scene(
        assembled,
        {"rotation_deg": {"x": 0.0, "y": 180.0, "z": 0.0}},
    )
    oriented = orient_overlay_scene_for_print(transformed, "down")

    assert oriented.slot_names == ["surface_base", *slot_names]
    assert np.all(np.isfinite(np.asarray(oriented.scene.bounds)))
    for slot_name in slot_names:
        mesh = oriented.scene.geometry[slot_name]
        assert isinstance(mesh, trimesh.Trimesh)
        assert mesh.is_watertight


def test_build_embedded_overlay_scene_embeds_full_pattern_depth():
    base = trimesh.creation.box(extents=(20.0, 10.0, 3.0))
    color = trimesh.creation.box(extents=(20.0, 10.0, 1.2))
    color.apply_translation((0.0, 0.0, 0.6))
    pattern = trimesh.Scene({"color_ff0000": color})
    footprint = SurfaceFootprint(
        frame=PlaneFrame(
            origin=(0.0, 0.0, 1.5),
            normal=(0.0, 0.0, 1.0),
            u_axis=(1.0, 0.0, 0.0),
            v_axis=(0.0, 1.0, 0.0),
        ),
        outer=((-10.0, -5.0), (10.0, -5.0), (10.0, 5.0), (-10.0, 5.0), (-10.0, -5.0)),
        holes=(),
        bounds_min=(-10.0, -5.0),
        bounds_max=(10.0, 5.0),
        bounds_width_mm=20.0,
        bounds_height_mm=10.0,
        area_mm2=200.0,
        hole_count=0,
    )

    result = build_embedded_overlay_scene(
        base_mesh=base,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.4,
        base_slot_name="surface_base",
        base_color=(245, 245, 245),
        allow_uncut_base=True,
    )

    assert result.scene.bounds[0][2] == pytest.approx(base.bounds[0][2])
    assert result.scene.bounds[1][2] == pytest.approx(base.bounds[1][2])


@pytest.mark.parametrize("hollow", [False, True])
def test_surface_depth_profile_measures_real_wall_thickness(hollow: bool):
    base = trimesh.creation.box(extents=(20.0, 10.0, 4.0))
    if hollow:
        cavity = trimesh.creation.box(extents=(18.0, 8.0, 3.6))
        cavity.invert()
        base = trimesh.util.concatenate([base, cavity])
    top = np.flatnonzero(base.face_normals[:, 2] > 0.99)
    top = top[np.asarray(base.triangles_center)[top, 2] > 1.99]
    footprint = build_surface_footprint(base, tuple(top))

    profile = profile_surface_thickness(base, footprint, requested_depth_mm=0.4)

    wall_mm = 0.2 if hollow else 4.0
    assert profile.valid_sample_count > 0
    assert profile.depth_min_mm == pytest.approx(wall_mm, abs=1e-4)
    assert profile.bulk_thickness_mm == pytest.approx(wall_mm, abs=1e-4)


def test_surface_depth_profile_handles_tilted_fitted_plane():
    base = trimesh.creation.box(extents=(20.0, 10.0, 4.0))
    top = tuple(np.flatnonzero(base.face_normals[:, 2] > 0.99))
    footprint = build_surface_footprint(base, top)
    angle = np.deg2rad(0.03)
    footprint = replace(footprint, frame=replace(
        footprint.frame,
        normal=(0.0, float(np.sin(angle)), float(np.cos(angle))),
        v_axis=(0.0, float(np.cos(angle)), -float(np.sin(angle))),
    ))

    profile = profile_surface_thickness(base, footprint)
    assert 3.99 < profile.bulk_thickness_mm <= 4.0001


def test_surface_depth_cannot_borrow_cavity_floor_below_selected_thin_roof():
    from core.model_surface.selection import select_planar_component

    section = sg.Polygon([(-10, -2), (10, -2), (10, 1.951), (7, 2), (-7, 2), (-10, 1.951)])
    outer = trimesh.creation.extrude_polygon(section, 10.0)
    outer.apply_transform(np.array([
        [1., 0., 0., 0.], [0., 0., 1., -5.],
        [0., 1., 0., 0.], [0., 0., 0., 1.],
    ]))
    cavity = trimesh.creation.box(extents=(13.0, 8.0, 0.016))
    cavity.apply_translation((0.0, 0.0, 1.988))
    cavity.invert()
    base = trimesh.util.concatenate([outer, cavity])
    selection = select_planar_component(base, int(np.argmax(base.face_normals[:, 2])))
    footprint = build_surface_footprint(base, selection.face_indices)
    footprint = surface_footprint_from_payload(json.loads(json.dumps(asdict(footprint))))
    pattern = trimesh.Scene({"color_ff0000": trimesh.creation.box(extents=(20.0, 10.0, 0.3))})

    with pytest.raises(ModelSurfaceError, match="model_surface_insufficient_thickness"):
        build_embedded_overlay_scene(
            base_mesh=base, pattern_scene=pattern, footprint=footprint,
            pocket_depth_mm=0.3, base_slot_name="surface_base", base_color=(245, 245, 245),
        )


def test_surface_depth_profile_round_trips_numpy_selected_indices():
    base = trimesh.creation.box(extents=(20.0, 10.0, 4.0))
    top = tuple(np.flatnonzero(base.face_normals[:, 2] > 0.99))
    footprint = build_surface_footprint(base, top)
    restored = surface_footprint_from_payload(json.loads(json.dumps(asdict(footprint))))

    assert restored.face_indices == top
    profile = profile_surface_thickness(base, restored)
    assert profile.bulk_thickness_mm == pytest.approx(4.0, abs=1e-4)


def test_surface_depth_profile_samples_only_inside_footprint_with_a_central_hole():
    base = trimesh.creation.annulus(r_min=2.0, r_max=5.0, height=4.0)
    top = tuple(np.flatnonzero(base.face_normals[:, 2] > 0.99))
    footprint = build_surface_footprint(base, top)

    profile = profile_surface_thickness(base, footprint)
    assert profile.valid_sample_count > 0
    assert profile.bulk_thickness_mm == pytest.approx(4.0, abs=1e-4)


def test_surface_depth_profile_reports_zero_on_open_unclosed_sheet():
    base = trimesh.creation.box(extents=(20.0, 10.0, 4.0))
    top = np.flatnonzero(base.face_normals[:, 2] > 0.99)
    footprint = build_surface_footprint(base, tuple(top))
    open_surface = base.submesh([top], append=True)

    profile = profile_surface_thickness(open_surface, footprint)
    assert profile.valid_sample_count == 0


def test_build_embedded_overlay_scene_clips_deeper_pattern_preserving_back_skin():
    base = trimesh.creation.box(extents=(20.0, 10.0, 0.3))
    color = trimesh.creation.box(extents=(20.0, 10.0, 0.4))
    color.apply_translation((0.0, 0.0, 0.2))
    pattern = trimesh.Scene({"color_ff0000": color})
    footprint = SurfaceFootprint(
        frame=PlaneFrame(
            origin=(0.0, 0.0, 0.15),
            normal=(0.0, 0.0, 1.0),
            u_axis=(1.0, 0.0, 0.0),
            v_axis=(0.0, 1.0, 0.0),
        ),
        outer=((-10.0, -5.0), (10.0, -5.0), (10.0, 5.0), (-10.0, 5.0)),
        holes=(),
        bounds_min=(-10.0, -5.0),
        bounds_max=(10.0, 5.0),
        bounds_width_mm=20.0,
        bounds_height_mm=10.0,
        area_mm2=200.0,
        hole_count=0,
    )

    overlay = build_embedded_overlay_scene(
        base_mesh=base,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.4,
        base_slot_name="surface_base",
        base_color=(245, 245, 245),
    )

    base_out = overlay.scene.geometry["surface_base"]
    color_out = overlay.scene.geometry["color_ff0000"]
    assert color_out.volume == pytest.approx(200.0 * 0.14, abs=1e-3)
    assert base_out.volume == pytest.approx(200.0 * 0.16, abs=1e-3)
    assert base_out.volume + color_out.volume == pytest.approx(base.volume, abs=1e-3)


def test_build_embedded_overlay_scene_clips_hollow_model_without_piercing_cavity():
    outer = trimesh.creation.box(extents=(20.0, 10.0, 4.0))
    cavity = trimesh.creation.box(extents=(18.0, 8.0, 3.6))
    cavity.invert()
    base = trimesh.util.concatenate([outer, cavity])
    color = trimesh.creation.box(extents=(20.0, 10.0, 0.3))
    color.apply_translation((0.0, 0.0, 0.15))
    pattern = trimesh.Scene({"color_ff0000": color})
    footprint = SurfaceFootprint(
        frame=PlaneFrame(
            origin=(0.0, 0.0, 2.0),
            normal=(0.0, 0.0, 1.0),
            u_axis=(1.0, 0.0, 0.0),
            v_axis=(0.0, 1.0, 0.0),
        ),
        outer=((-9.0, -4.0), (9.0, -4.0), (9.0, 4.0), (-9.0, 4.0)),
        holes=(),
        bounds_min=(-9.0, -4.0),
        bounds_max=(9.0, 4.0),
        bounds_width_mm=18.0,
        bounds_height_mm=8.0,
        area_mm2=144.0,
        hole_count=0,
    )

    overlay = build_embedded_overlay_scene(
        base_mesh=base,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.3,
        base_slot_name="surface_base",
        base_color=(245, 245, 245),
    )

    base_out = overlay.scene.geometry["surface_base"]
    color_out = overlay.scene.geometry["color_ff0000"]
    # Roof is 0.20 mm; stepdown back-skin 0.08 mm leaves 0.12 mm flush color without piercing cavity.
    assert color_out.bounds[0][2] >= 1.88 - 1e-4
    assert base_out.volume + color_out.volume == pytest.approx(base.volume, abs=1e-3)


def test_build_embedded_overlay_scene_uses_logical_display_depth_for_air_layers():
    base = trimesh.creation.box(extents=(20.0, 10.0, 3.0))
    color = trimesh.creation.box(extents=(20.0, 10.0, 0.04))
    color.apply_translation((0.0, 0.0, 0.20))
    pattern = trimesh.Scene({"color_ff0000": color})
    pattern.metadata["model_surface_display_z_bounds_mm"] = (0.0, 0.22)
    pattern.metadata["model_surface_display_layer_heights_mm"] = (0.10, 0.08, 0.04)
    footprint = SurfaceFootprint(
        frame=PlaneFrame(
            origin=(0.0, 0.0, 1.5),
            normal=(0.0, 0.0, 1.0),
            u_axis=(1.0, 0.0, 0.0),
            v_axis=(0.0, 1.0, 0.0),
        ),
        outer=((-10.0, -5.0), (10.0, -5.0), (10.0, 5.0), (-10.0, 5.0)),
        holes=(),
        bounds_min=(-10.0, -5.0),
        bounds_max=(10.0, 5.0),
        bounds_width_mm=20.0,
        bounds_height_mm=10.0,
        area_mm2=200.0,
        hole_count=0,
    )

    result = build_embedded_overlay_scene(
        base_mesh=base,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.04,
        base_slot_name="surface_base",
        base_color=(245, 245, 245),
    )

    assert result.scene.metadata["model_surface_display_layer_heights_mm"] == (
        0.10,
        0.08,
        0.04,
    )
    assert result.scene.geometry["color_ff0000"].volume == pytest.approx(200.0 * 0.04, abs=1e-3)
    assert (
        result.scene.geometry["surface_base"].volume
        + result.scene.geometry["color_ff0000"].volume
        == pytest.approx(base.volume, abs=1e-3)
    )


def test_apply_model_transform_rotates_entire_overlay_scene_without_losing_slots():
    base = trimesh.creation.box(extents=(20.0, 10.0, 2.0))
    color = trimesh.creation.box(extents=(20.0, 10.0, 0.4))
    color.apply_translation((0.0, 0.0, 1.2))
    scene = trimesh.Scene({"surface_base": base, "color_ff0000": color})
    scene.metadata["model_surface_display_layer_heights_mm"] = (0.04,) * 10
    result = OverlaySceneResult(
        scene=scene,
        slot_names=["surface_base", "color_ff0000"],
        preview_colors={"surface_base": (245, 245, 245), "color_ff0000": (255, 0, 0)},
    )

    transformed = apply_model_transform_to_overlay_scene(
        result,
        {"rotation_deg": {"x": 0, "y": 0, "z": 90}},
    )

    np.testing.assert_allclose(
        np.asarray(transformed.scene.extents)[:2],
        np.array([10.0, 20.0]),
        atol=1e-6,
    )
    assert transformed.slot_names == result.slot_names
    assert transformed.preview_colors == result.preview_colors
    assert transformed.scene.metadata["model_surface_display_layer_heights_mm"] == (
        0.04,
    ) * 10
    np.testing.assert_allclose(
        np.asarray(result.scene.extents)[:2],
        np.array([20.0, 10.0]),
        atol=1e-6,
    )


def _make_multilayer_pattern_scene(
    *,
    width_mm: float = 20.0,
    height_mm: float = 20.0,
    color_layers: int = 5,
    layer_height_mm: float = 0.08,
    enable_coating: bool = True,
    coating_height_mm: float = 0.08,
) -> trimesh.Scene:
    """Create a multi-layer watertight pattern scene with explicit display metadata."""
    scene = trimesh.Scene()
    layer_heights: list[float] = []
    z_bounds: list[tuple[float, float]] = []
    slots_z: dict[str, list[tuple[float, float]]] = {}
    slot_colors = {
        "White": (245, 245, 245),
        "Red": (220, 40, 40),
        "Blue": (40, 90, 220),
    }
    cycle = ("White", "Red", "Blue")
    z_cursor = 0.0
    for idx in range(color_layers):
        z0 = z_cursor
        z1 = round(z_cursor + layer_height_mm, 6)
        z_cursor = z1
        layer_heights.append(layer_height_mm)
        z_bounds.append((z0, z1))
        slots_z.setdefault(cycle[idx % len(cycle)], []).append((z0, z1))
    if enable_coating:
        z0 = z_cursor
        z1 = round(z_cursor + coating_height_mm, 6)
        z_cursor = z1
        layer_heights.append(coating_height_mm)
        z_bounds.append((z0, z1))
        slots_z["Coating"] = [(z0, z1)]
        slot_colors["Coating"] = (255, 255, 255)

    for slot_name, intervals in slots_z.items():
        boxes = []
        for z0, z1 in intervals:
            box = trimesh.creation.box(extents=(width_mm, height_mm, z1 - z0))
            box.apply_translation((0.0, 0.0, 0.5 * (z0 + z1)))
            boxes.append(box)
        merged = trimesh.util.concatenate(boxes) if len(boxes) > 1 else boxes[0]
        rgb = slot_colors[slot_name]
        merged.visual.face_colors = np.tile(
            np.array([rgb[0], rgb[1], rgb[2], 255], dtype=np.uint8),
            (len(merged.faces), 1),
        )
        merged.metadata["name"] = slot_name
        scene.add_geometry(merged, node_name=slot_name, geom_name=slot_name)

    scene.metadata[MODEL_SURFACE_DISPLAY_LAYER_HEIGHTS_KEY] = tuple(layer_heights)
    scene.metadata[MODEL_SURFACE_DISPLAY_Z_BOUNDS_KEY] = (0.0, float(z_cursor))
    scene.metadata[MODEL_SURFACE_LOGICAL_XY_BOUNDS_KEY] = (
        -0.5 * width_mm,
        -0.5 * height_mm,
        0.5 * width_mm,
        0.5 * height_mm,
    )
    return scene


def _top_plane_footprint(
    *,
    width_mm: float = 20.0,
    height_mm: float = 20.0,
    z_mm: float = 1.5,
    holes: tuple[tuple[tuple[float, float], ...], ...] = (),
) -> SurfaceFootprint:
    hw, hh = 0.5 * width_mm, 0.5 * height_mm
    return SurfaceFootprint(
        frame=PlaneFrame(
            origin=(0.0, 0.0, z_mm),
            normal=(0.0, 0.0, 1.0),
            u_axis=(1.0, 0.0, 0.0),
            v_axis=(0.0, 1.0, 0.0),
        ),
        outer=((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)),
        holes=holes,
        bounds_min=(-hw, -hh),
        bounds_max=(hw, hh),
        bounds_width_mm=width_mm,
        bounds_height_mm=height_mm,
        area_mm2=width_mm * height_mm,
        hole_count=len(holes),
    )


def _mesh_to_m3d(mesh: trimesh.Trimesh):
    import manifold3d as m3d

    return m3d.Manifold(
        m3d.Mesh(
            vert_properties=np.asarray(mesh.vertices, dtype=np.float32),
            tri_verts=np.asarray(mesh.faces, dtype=np.uint32),
        )
    )


@pytest.mark.parametrize("color_layers", [5, 10])
def test_pr1_chamfered_side_b_succeeds_5_and_10_layers_with_back_skin(color_layers: int):
    import manifold3d as m3d

    # 20x20x1.50 plate with a 45 deg back-side chamfer leaving a 0.50 mm edge lip
    plate = m3d.Manifold.cube((20.0, 20.0, 1.5), center=False).translate((-10.0, -10.0, 0.0))
    # Remove diagonal wedge along +x edge on back side (z=0..1.0 at x=10, sloping to z=0 at x=9)
    cutter = m3d.Manifold.cube((4.0, 24.0, 4.0), center=True).rotate((0.0, 45.0, 0.0))
    cutter = cutter.translate((11.0, 0.0, -0.4))
    chamfered = plate - cutter
    mesh_out = chamfered.to_mesh()
    base = trimesh.Trimesh(vertices=mesh_out.vert_properties[:, :3], faces=mesh_out.tri_verts, process=True)

    pattern = _make_multilayer_pattern_scene(
        width_mm=20.0, height_mm=20.0, color_layers=color_layers, enable_coating=True,
    )
    footprint = _top_plane_footprint(width_mm=20.0, height_mm=20.0, z_mm=1.5)
    pocket_depth = round(color_layers * 0.08 + 0.08, 4)

    result = build_embedded_overlay_scene(
        base_mesh=base,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=pocket_depth,
        _take_pattern_ownership=True,
    )

    assert "surface_base" in result.scene.geometry
    assert abs(float(result.scene.bounds[1, 2] - result.scene.bounds[0, 2]) - 1.5) < 1e-4
    # Chamfer region near x=9.5..10 has <0.5mm total Z, so R_base preserves a solid 0.16mm back skin
    base_mesh_out = result.scene.geometry["surface_base"]
    chamfer_pts = np.asarray(base_mesh_out.vertices)[np.asarray(base_mesh_out.vertices)[:, 0] > 9.4]
    assert len(chamfer_pts) > 0
    # Viewing face spans full pocket depth on thick interior
    non_base_z_mins = [float(result.scene.geometry[s].bounds[0, 2]) for s in result.slot_names if s != "surface_base"]
    assert min(non_base_z_mins) == pytest.approx(1.5 - pocket_depth, abs=1e-3)


def test_pr1_thin_bookmark_040mm_adapts_before_converter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from core.model_surface.pipeline import build_surface_overlay_scene

    stl_path = tmp_path / "bookmark_040.stl"
    bookmark = trimesh.creation.box(extents=(30.0, 12.0, 0.40))
    bookmark.apply_translation((0.0, 0.0, 0.20))
    bookmark.export(stl_path)

    img_path = tmp_path / "art.png"
    from PIL import Image
    Image.new("RGBA", (32, 16), (220, 40, 40, 255)).save(img_path)

    observed_calls: list[dict] = []

    def _fake_build_ctx(**kwargs):
        observed_calls.append(dict(kwargs))
        n_layers = int(kwargs.get("color_layers") or 1)
        scene = _make_multilayer_pattern_scene(
            width_mm=30.0,
            height_mm=12.0,
            color_layers=n_layers,
            layer_height_mm=0.08,
            enable_coating=False,
        )
        return {
            "bambu_face_orientation": "down",
            "material_source": "lut",
            "slot_names": ["White", "Red"],
            "material_types": {"White": "PLA", "Red": "PLA"},
            "_pre_built_pattern": scene,
        }

    def _fake_pattern_builder(ctx, **_kwargs):
        from core.model_surface.pipeline import _certify_surface_pattern_scene

        sc = ctx["_pre_built_pattern"]
        for g in sc.geometry.values():
            g.apply_translation((15.0, 6.0, 0.0))
        layer_hs = tuple(sc.metadata[MODEL_SURFACE_DISPLAY_LAYER_HEIGHTS_KEY])
        dom = LayeredCoordinateDomain.from_canvas_and_layers(
            width_mm=30.0,
            height_mm=12.0,
            xy_grid_mm=0.1,
            layer_heights_mm=layer_hs,
        )
        _certify_surface_pattern_scene(sc, dom)
        return PreparedSurfacePattern(
            scene=sc,
            printable_footprint=sg.box(0.0, 0.0, 30.0, 12.0),
        )

    monkeypatch.setattr("core.model_surface.pipeline.build_image_model_context", _fake_build_ctx)
    monkeypatch.setattr("core.model_surface.pipeline._build_pattern_scene", _fake_pattern_builder)

    caller_params = {
        "target_width_mm": 30.0,
        "structure_mode": "Single-sided",
        "color_mode": "4-Color",
        "modeling_mode": "high-fidelity",
        "color_layers": 10,
        "layer_height_mm": 0.08,
        "enable_coating": True,
        "coating_height_mm": 0.08,
    }
    footprint = _top_plane_footprint(width_mm=30.0, height_mm=12.0, z_mm=0.40)
    result = build_surface_overlay_scene(
        model_path=str(stl_path),
        artwork_image_path=str(img_path),
        lut_path="",
        converter_params=caller_params,
        footprint=footprint,
        pocket_depth_mm=0.88,
    )

    assert len(observed_calls) == 1
    assert observed_calls[0]["color_layers"] == 2
    assert observed_calls[0]["enable_coating"] is True
    assert caller_params["color_layers"] == 10
    assert result.embedding_report is not None
    assert result.embedding_report.requested_layers == 11
    assert result.embedding_report.effective_layers_max <= 3
    assert abs(float(result.scene.bounds[1, 2] - result.scene.bounds[0, 2]) - 0.40) < 1e-4


def test_pr1_ultra_thin_wafer_stepdown_and_sublayer_block():
    # 0.16 mm wafer steps back-skin down 0.16 -> 0.08 mm to preserve 1 color layer + 0.08 mm backing
    wafer_16 = trimesh.creation.box(extents=(20.0, 10.0, 0.16))
    wafer_16.apply_translation((0.0, 0.0, 0.08))
    pattern_16 = _make_multilayer_pattern_scene(
        width_mm=20.0, height_mm=10.0, color_layers=2, enable_coating=False,
    )
    footprint_16 = _top_plane_footprint(width_mm=20.0, height_mm=10.0, z_mm=0.16)
    res_16 = build_embedded_overlay_scene(
        base_mesh=wafer_16,
        pattern_scene=pattern_16,
        footprint=footprint_16,
        pocket_depth_mm=0.16,
        _take_pattern_ownership=True,
    )
    assert res_16.embedding_report is not None
    assert res_16.embedding_report.back_skin_mm == pytest.approx(0.08, abs=1e-6)
    assert sum(float(m.volume) for m in res_16.scene.geometry.values()) == pytest.approx(float(wafer_16.volume), abs=1e-2)

    # 0.08 mm single-layer wafer steps all the way down to 0.00 mm (full through-color, surface_base omitted)
    wafer_08 = trimesh.creation.box(extents=(20.0, 10.0, 0.08))
    wafer_08.apply_translation((0.0, 0.0, 0.04))
    pattern_08 = _make_multilayer_pattern_scene(
        width_mm=20.0, height_mm=10.0, color_layers=1, enable_coating=False,
    )
    footprint_08 = _top_plane_footprint(width_mm=20.0, height_mm=10.0, z_mm=0.08)
    result = build_embedded_overlay_scene(
        base_mesh=wafer_08,
        pattern_scene=pattern_08,
        footprint=footprint_08,
        pocket_depth_mm=0.08,
        _take_pattern_ownership=True,
    )
    assert "surface_base" not in result.slot_names
    assert result.embedding_report is not None
    assert result.embedding_report.back_skin_mm == pytest.approx(0.0, abs=1e-6)
    total_vol = sum(float(m.volume) for m in result.scene.geometry.values())
    assert total_vol == pytest.approx(float(wafer_08.volume), abs=1e-2)

    sublayer = trimesh.creation.box(extents=(20.0, 10.0, 0.03))
    sublayer.apply_translation((0.0, 0.0, 0.015))
    tiny_pattern = _make_multilayer_pattern_scene(
        width_mm=20.0, height_mm=10.0, color_layers=1, enable_coating=False,
    )
    tiny_fp = _top_plane_footprint(width_mm=20.0, height_mm=10.0, z_mm=0.03)
    with pytest.raises(ModelSurfaceError, match=MODEL_SURFACE_INSUFFICIENT_THICKNESS):
        build_embedded_overlay_scene(
            base_mesh=sublayer,
            pattern_scene=tiny_pattern,
            footprint=tiny_fp,
            pocket_depth_mm=0.08,
            _take_pattern_ownership=True,
        )


def test_pr1_raised_bezel_concave_guard_and_smart_auto_flip():
    import manifold3d as m3d

    # Base plate 24x24x2.0 with a 1.0mm tall raised peripheral rim (z=2.0..3.0 around 20x20 pocket)
    outer_blk = m3d.Manifold.cube((24.0, 24.0, 3.0), center=False).translate((-12.0, -12.0, 0.0))
    inner_cut = m3d.Manifold.cube((20.0, 20.0, 1.5), center=False).translate((-10.0, -10.0, 2.0))
    bezel_m3d = outer_blk - inner_cut
    bezel_mesh = trimesh.Trimesh(
        vertices=bezel_m3d.to_mesh().vert_properties[:, :3],
        faces=bezel_m3d.to_mesh().tri_verts,
        process=True,
    )
    # Deliberately oversized artwork in pattern (22x22) to confirm concave rim is NEVER bitten
    pattern = _make_multilayer_pattern_scene(
        width_mm=22.0, height_mm=22.0, color_layers=4, enable_coating=False,
    )
    footprint = _top_plane_footprint(width_mm=20.0, height_mm=20.0, z_mm=2.0)
    overlay = build_embedded_overlay_scene(
        base_mesh=bezel_mesh,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.32,
        _take_pattern_ownership=True,
    )
    # All color meshes must remain strictly inside [-10, 10] in XY (bezel untouched)
    for slot in overlay.slot_names:
        if slot == "surface_base":
            continue
        b = overlay.scene.geometry[slot].bounds
        assert b[0, 0] >= -10.0 - 1e-4 and b[1, 0] <= 10.0 + 1e-4
        assert b[0, 1] >= -10.0 - 1e-4 and b[1, 1] <= 10.0 + 1e-4

    # Face orientation 'down' sees the 1.0mm raised lip lifting decorated face -> auto flips to 'up'
    oriented = orient_overlay_scene_for_print(overlay, "down", footprint=footprint)
    assert oriented.embedding_report is not None
    assert oriented.embedding_report.auto_flipped_up is True
    assert float(oriented.scene.bounds[0, 2]) == pytest.approx(0.0, abs=1e-4)
    # Bottom (flat back) should sit cleanly on z=0, bezel rim top at z=3.0
    assert float(oriented.scene.bounds[1, 2]) == pytest.approx(3.0, abs=1e-4)


def test_pr1_holed_curved_plate_edge_to_edge_zero_overhang():
    import math
    import shapely.geometry as sg

    outer_r = 12.0
    hole_r = 4.0
    pts_outer = [(outer_r * math.cos(2 * math.pi * i / 64), outer_r * math.sin(2 * math.pi * i / 64)) for i in range(64)]
    pts_hole = [(hole_r * math.cos(-2 * math.pi * i / 48), hole_r * math.sin(-2 * math.pi * i / 48)) for i in range(48)]
    poly_2d = sg.Polygon(pts_outer, holes=[pts_hole])
    disc = trimesh.creation.extrude_polygon(poly_2d, height=1.5)

    pattern = _make_multilayer_pattern_scene(
        width_mm=24.0, height_mm=24.0, color_layers=4, enable_coating=False,
    )
    footprint = SurfaceFootprint(
        frame=PlaneFrame(
            origin=(0.0, 0.0, 1.5),
            normal=(0.0, 0.0, 1.0),
            u_axis=(1.0, 0.0, 0.0),
            v_axis=(0.0, 1.0, 0.0),
        ),
        outer=tuple(pts_outer),
        holes=(tuple(pts_hole),),
        bounds_min=(-outer_r, -outer_r),
        bounds_max=(outer_r, outer_r),
        bounds_width_mm=2.0 * outer_r,
        bounds_height_mm=2.0 * outer_r,
        area_mm2=float(poly_2d.area),
        hole_count=1,
    )
    result = build_embedded_overlay_scene(
        base_mesh=disc,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.32,
        _take_pattern_ownership=True,
    )
    for slot in result.slot_names:
        if slot == "surface_base":
            continue
        verts = np.asarray(result.scene.geometry[slot].vertices)
        radii = np.hypot(verts[:, 0], verts[:, 1])
        assert float(np.min(radii)) >= hole_r - 0.03
        assert float(np.max(radii)) <= outer_r + 0.03
    total_vol = sum(float(m.volume) for m in result.scene.geometry.values())
    assert total_vol == pytest.approx(float(disc.volume), abs=1e-2)


def test_pr1_tilted_17_3_deg_bed_rotation_det_plus_one():
    tilt = trimesh.transformations.rotation_matrix(
        np.deg2rad(17.3), np.asarray([1.0, 0.5, 0.0]) / np.linalg.norm([1.0, 0.5, 0.0]),
    )
    base = trimesh.creation.box(extents=(20.0, 14.0, 2.0))
    base.apply_transform(tilt)

    def _rot(v: tuple[float, float, float]) -> tuple[float, float, float]:
        return tuple((tilt @ np.asarray([*v, 0.0]))[:3])

    origin = tuple((tilt @ np.asarray([0.0, 0.0, 1.0, 1.0]))[:3])
    footprint = SurfaceFootprint(
        frame=PlaneFrame(
            origin=origin,
            normal=_rot((0.0, 0.0, 1.0)),
            u_axis=_rot((1.0, 0.0, 0.0)),
            v_axis=_rot((0.0, 1.0, 0.0)),
        ),
        outer=((-10.0, -7.0), (10.0, -7.0), (10.0, 7.0), (-10.0, 7.0)),
        holes=(),
        bounds_min=(-10.0, -7.0),
        bounds_max=(10.0, 7.0),
        bounds_width_mm=20.0,
        bounds_height_mm=14.0,
        area_mm2=280.0,
        hole_count=0,
    )
    pattern = _make_multilayer_pattern_scene(
        width_mm=20.0, height_mm=14.0, color_layers=4, enable_coating=False,
    )
    overlay = build_embedded_overlay_scene(
        base_mesh=base,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.32,
        _take_pattern_ownership=True,
    )
    oriented = orient_overlay_scene_for_print(overlay, "down", footprint=footprint)
    assert float(oriented.scene.bounds[0, 2]) == pytest.approx(0.0, abs=1e-4)
    assert float(oriented.scene.bounds[1, 2]) == pytest.approx(2.0, abs=1e-3)
    # Non-base artwork faces should now touch bed at z=0
    art_min_z = min(
        float(oriented.scene.geometry[s].bounds[0, 2])
        for s in oriented.slot_names
        if s != "surface_base"
    )
    assert art_min_z == pytest.approx(0.0, abs=1e-4)
    total_vol = sum(float(m.volume) for m in oriented.scene.geometry.values())
    assert total_vol == pytest.approx(float(base.volume), abs=1e-2)


def test_pr1_exact_algebraic_invariants_and_zero_internal_void():
    import manifold3d as m3d

    base = trimesh.creation.box(extents=(20.0, 20.0, 1.5))
    base.apply_translation((0.0, 0.0, 0.75))
    pattern = _make_multilayer_pattern_scene(
        width_mm=16.0, height_mm=16.0, color_layers=5, enable_coating=True,
    )
    footprint = _top_plane_footprint(width_mm=20.0, height_mm=20.0, z_mm=1.5)
    result = build_embedded_overlay_scene(
        base_mesh=base,
        pattern_scene=pattern,
        footprint=footprint,
        pocket_depth_mm=0.48,
        _take_pattern_ownership=True,
    )

    m_orig = _mesh_to_m3d(base)
    m_base = _mesh_to_m3d(result.scene.geometry["surface_base"])
    art_solids = [
        _mesh_to_m3d(result.scene.geometry[s])
        for s in result.slot_names
        if s != "surface_base"
    ]

    # 1. Exact volume conservation
    sum_vol = float(m_base.volume()) + sum(float(s.volume()) for s in art_solids)
    assert abs(sum_vol - float(m_orig.volume())) < 1e-3
    # 2. Pairwise disjoint A_i ^ A_j == 0
    for i in range(len(art_solids)):
        for j in range(i + 1, len(art_solids)):
            assert float((art_solids[i] ^ art_solids[j]).volume()) < 1e-5
    # 3. Base disjoint with every A_s
    for s in art_solids:
        assert float((m_base ^ s).volume()) < 1e-5
        # 4. Containment A_s \ M == 0
        assert float((s - m_orig).volume()) < 1e-5
    # 5. Zero internal Z void between pattern bottom and pocket floor
    z_floor_art = min(float(result.scene.geometry[s].bounds[0, 2]) for s in result.slot_names if s != "surface_base")
    assert z_floor_art == pytest.approx(1.5 - 0.48, abs=1e-5)


def test_pr1_multi_decal_sequential_partition_contract():
    from core.model_surface.solid_clip import partition_embedded_overlay_solids
    from core.model_surface.types import SurfaceDecalSpec

    base = trimesh.creation.box(extents=(20.0, 20.0, 2.0))
    base.apply_translation((0.0, 0.0, 1.0))
    fp_top = _top_plane_footprint(width_mm=20.0, height_mm=20.0, z_mm=2.0)
    fp_bot = SurfaceFootprint(
        frame=PlaneFrame(
            origin=(0.0, 0.0, 0.0),
            normal=(0.0, 0.0, -1.0),
            u_axis=(1.0, 0.0, 0.0),
            v_axis=(0.0, -1.0, 0.0),
        ),
        outer=((-10.0, -10.0), (10.0, -10.0), (10.0, 10.0), (-10.0, 10.0)),
        holes=(),
        bounds_min=(-10.0, -10.0),
        bounds_max=(10.0, 10.0),
        bounds_width_mm=20.0,
        bounds_height_mm=20.0,
        area_mm2=400.0,
        hole_count=0,
    )
    pat_top = _make_multilayer_pattern_scene(width_mm=14.0, height_mm=14.0, color_layers=4, enable_coating=False)
    pat_bot = _make_multilayer_pattern_scene(width_mm=14.0, height_mm=14.0, color_layers=4, enable_coating=False)

    partitioned = partition_embedded_overlay_solids(
        base,
        decals=[
            SurfaceDecalSpec(footprint=fp_top, pattern_scene=pat_top, pocket_depth_mm=0.32),
            SurfaceDecalSpec(footprint=fp_bot, pattern_scene=pat_bot, pocket_depth_mm=0.32),
        ],
    )
    assert "surface_base" in partitioned.slot_names
    total_vol = sum(float(m.volume) for m in partitioned.scene.geometry.values())
    assert abs(total_vol - float(base.volume)) < 1e-3
    # Non-base geometries span both top (z=1.68..2.0) and bottom (z=0.0..0.32)
    art_z_mins = [float(partitioned.scene.geometry[s].bounds[0, 2]) for s in partitioned.slot_names if s != "surface_base"]
    art_z_maxs = [float(partitioned.scene.geometry[s].bounds[1, 2]) for s in partitioned.slot_names if s != "surface_base"]
    assert min(art_z_mins) == pytest.approx(0.0, abs=1e-4)
    assert max(art_z_maxs) == pytest.approx(2.0, abs=1e-4)


def test_prune_micro_dust_and_component_filter_preserve_hollow_cavity_and_remove_dust():
    import manifold3d as m3d

    from core.model_surface.solid_clip import (
        _filter_surface_connected_components,
        _prune_micro_dust,
    )

    outer = m3d.Manifold.cube((20.0, 10.0, 4.0), center=True)
    cavity = m3d.Manifold.cube((18.0, 8.0, 2.0), center=True)
    hollow = outer - cavity
    assert float(hollow.volume()) == pytest.approx(512.0, abs=1e-3)

    # Add stray positive micro-dust (8e-6 mm^3 < 1e-4 mm^3) away from the hollow shell.
    dust = m3d.Manifold.cube((0.02, 0.02, 0.02), center=True).translate((30.0, 0.0, 0.0))
    hollow_with_dust = hollow + dust
    pruned = _prune_micro_dust(m3d, hollow_with_dust)
    assert pruned is not None
    assert float(pruned.volume()) == pytest.approx(512.0, abs=1e-3)
    # Confirm positive dust far at x=30 was actually removed.
    verts = np.asarray(pruned.to_mesh64().vert_properties)[:, :3]
    assert float(np.max(verts[:, 0])) == pytest.approx(10.0, abs=1e-4)

    # Add a disconnected solid island far below the selected top plane (z = +2.0).
    disconnected = m3d.Manifold.cube((2.0, 2.0, 1.0), center=True).translate((0.0, 0.0, -10.0))
    filtered = _filter_surface_connected_components(
        m3d,
        hollow + disconnected + dust,
        origin=np.array([0.0, 0.0, 2.0]),
        normal=np.array([0.0, 0.0, 1.0]),
        w_min_sel=0.0,
    )
    assert filtered is not None
    assert float(filtered.volume()) == pytest.approx(512.0, abs=1e-3)
    f_verts = np.asarray(filtered.to_mesh64().vert_properties)[:, :3]
    assert float(np.min(f_verts[:, 2])) == pytest.approx(-2.0, abs=1e-4)
    assert float(np.max(f_verts[:, 0])) == pytest.approx(10.0, abs=1e-4)
