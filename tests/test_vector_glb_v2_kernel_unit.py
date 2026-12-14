"""Unit tests for SVG/vector GLB preview V2 descriptor dispatch."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import pickle
import struct
import sys
from types import SimpleNamespace

import pytest
import numpy as np
import trimesh
from shapely import contains_xy, get_precision
from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import unary_union

from core.pipeline import vector_glb_preview
from core.svg_coordinate_domain import SvgCoordinateDomain
import core.vector_engine as vector_engine


@pytest.fixture
def vector_glb_caplog(caplog):
    target = logging.getLogger("lumina.core.pipeline.vector_glb_preview")
    target.addHandler(caplog.handler)
    try:
        yield caplog
    finally:
        target.removeHandler(caplog.handler)


def _record_events(caplog) -> list[str | None]:
    return [getattr(record, "event", None) for record in caplog.records]


def _box_mesh(z_min: float = 0.0, z_max: float = 0.4) -> trimesh.Trimesh:
    mesh = trimesh.creation.box(extents=(2.0, 2.0, z_max - z_min))
    mesh.apply_translation((0.0, 0.0, (z_min + z_max) / 2.0))
    return mesh


def _load_glb_json(path: Path) -> dict:
    data = path.read_bytes()
    magic, _version, _length = struct.unpack_from("<III", data, 0)
    assert magic == 0x46546C67
    chunk_length, chunk_type = struct.unpack_from("<II", data, 12)
    assert chunk_type == 0x4E4F534A
    chunk = data[20 : 20 + chunk_length]
    return json.loads(chunk.decode("utf-8").rstrip("\x00 "))


def _load_glb_json_and_bin(path: Path) -> tuple[dict, bytes]:
    data = path.read_bytes()
    magic, _version, _length = struct.unpack_from("<III", data, 0)
    assert magic == 0x46546C67
    json_length, json_type = struct.unpack_from("<II", data, 12)
    assert json_type == 0x4E4F534A
    json_chunk = data[20 : 20 + json_length]
    tree = json.loads(json_chunk.decode("utf-8").rstrip("\x00 "))
    bin_header = 20 + json_length
    bin_length, bin_type = struct.unpack_from("<II", data, bin_header)
    assert bin_type == 0x004E4942
    bin_start = bin_header + 8
    return tree, data[bin_start : bin_start + bin_length]


def _world_node_mesh(
    scene: trimesh.Scene,
    expected_name: str,
) -> trimesh.Trimesh:
    for node_name in scene.graph.nodes_geometry:
        transform, geometry_name = scene.graph[node_name]
        if expected_name in {str(node_name), str(geometry_name)}:
            mesh = scene.geometry[geometry_name].copy()
            mesh.apply_transform(transform)
            return mesh
    raise AssertionError(f"missing GLB node: {expected_name}")


def _analysis_for_v2_test() -> SimpleNamespace:
    return SimpleNamespace(
        matched_shapes=[
            {"geometry": box(0, 0, 8, 8), "recipe": [0, 0, 1, 1]},
            {"geometry": box(8, 0, 16, 8), "recipe": [1, 1, 1, 1]},
        ],
        silhouette=box(0, 0, 16, 8),
        scale_factor=1.0,
        bbox=(0, 0, 16, 8),
        slot_names=["White", "Red"],
        num_channels=2,
        num_layers=4,
        preview_colors={
            0: [255, 255, 255, 255],
            1: [255, 0, 0, 255],
            "White": [255, 255, 255, 255],
            "Red": [255, 0, 0, 255],
            "Board": [240, 240, 240, 255],
            "Outline": [20, 20, 20, 255],
        },
    )


def _write_quick_preview_source(
    tmp_path: Path, *, clipped_count: int = 1, raw_geometry: Polygon | LineString | None = None,
) -> tuple[Path, str]:
    svg_path = tmp_path / "source.svg"
    svg_path.write_text("<svg/>", encoding="utf-8")
    geometry = box(0, 0, 4, 2)
    cache_key = vector_engine._vector_parse_clip_cache_key(
        str(svg_path),
        target_width_mm=40.0,
        sampling_precision=0.02,
        expand_stroke_to_fill=False,
        gradient_color_bands=None,
    )
    artifact_path = tmp_path / "parse_clip.pkl"
    artifact_path.write_bytes(
        vector_engine._serialize_vector_parse_clip_cache(
            cache_key,
            {
                "shape_data": [
                    {
                        "poly": geometry if raw_geometry is None else raw_geometry,
                        "color": (255, 0, 0), "draw_order": 0,
                    }
                ],
                "clipped_shapes": [
                    {
                        "geometry": geometry,
                        "color": (255, 0, 0),
                        "draw_order": 0,
                    }
                ] * clipped_count,
                "silhouette": geometry,
                "image_vectorizer_bounds": box(0, 0, 4, 2),
                "scale_factor": 10.0,
                "bbox": (0, 0, 4, 2),
            },
        )
    )
    return artifact_path, vector_engine._vector_parse_clip_cache_provenance(cache_key)


def test_load_vector_quick_preview_source_requires_expected_provenance(
    tmp_path: Path,
) -> None:
    artifact_path, provenance = _write_quick_preview_source(tmp_path)

    source = vector_glb_preview.load_vector_quick_preview_source(
        str(artifact_path),
        expected_provenance=provenance,
    )

    assert source is not None
    assert source.provenance == provenance
    assert source.scale_factor == pytest.approx(10.0)
    assert source.bbox == pytest.approx((0.0, 0.0, 4.0, 2.0))
    assert len(source.clipped_shapes) == 1
    assert (
        vector_glb_preview.load_vector_quick_preview_source(
            str(artifact_path),
            expected_provenance=json.dumps(["another-session", *json.loads(provenance)[1:]]),
        )
        is None
    )


@pytest.mark.parametrize("provenance", [None, 0, "", " "])
def test_load_vector_quick_preview_source_rejects_invalid_identity(
    tmp_path: Path, provenance,
) -> None:
    artifact_path, _ = _write_quick_preview_source(tmp_path)
    assert vector_glb_preview.load_vector_quick_preview_source(
        str(artifact_path), expected_provenance=provenance,
    ) is None


def test_load_vector_quick_preview_source_rejects_tampered_key(
    tmp_path: Path,
) -> None:
    artifact_path, provenance = _write_quick_preview_source(tmp_path)
    payload = pickle.loads(artifact_path.read_bytes())
    payload["cache_key"] = (*payload["cache_key"][:1], 99.0, *payload["cache_key"][2:])
    artifact_path.write_bytes(pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL))

    assert (
        vector_glb_preview.load_vector_quick_preview_source(
            str(artifact_path),
            expected_provenance=provenance,
        )
        is None
    )


def test_load_vector_quick_preview_source_enforces_resource_caps(
    tmp_path: Path,
) -> None:
    artifact_path, provenance = _write_quick_preview_source(tmp_path)

    assert (
        vector_glb_preview.load_vector_quick_preview_source(
            str(artifact_path),
            expected_provenance=provenance,
            max_bytes=4,
        )
        is None
    )
    assert (
        vector_glb_preview.load_vector_quick_preview_source(
            str(artifact_path),
            expected_provenance=provenance,
            max_coordinates=3,
        )
        is None
    )


def test_quick_preview_budgets_rendered_geometry_once(tmp_path: Path) -> None:
    artifact_path, provenance = _write_quick_preview_source(
        tmp_path, raw_geometry=LineString([(0, 0), (4, 2)]),
    )

    # One painted rectangle, its silhouette and the canvas bounds each have
    # five coordinates. The stroke centerline from parsing is never drawn.
    source = vector_glb_preview.load_vector_quick_preview_source(
        str(artifact_path), expected_provenance=provenance,
        max_shapes=1, max_coordinates=15,
    )
    assert source is not None
    assert len(source.clipped_shapes) == 1
    reasons = []
    assert vector_glb_preview.load_vector_quick_preview_source(
        str(artifact_path), expected_provenance=provenance,
        max_shapes=1, max_coordinates=14, on_fallback=reasons.append,
    ) is None
    assert reasons == ["coordinate_limit"]


def test_quick_preview_restores_only_rendered_geometry_on_the_native_grid(tmp_path: Path) -> None:
    artifact, provenance = _write_quick_preview_source(tmp_path)
    payload = pickle.loads(artifact.read_bytes())
    entry = payload["entry"]
    domain = SvgCoordinateDomain(1.0, 10.0, (0.0, 0.0, 4.0, 2.0))
    entry["svg_coordinate_domain"] = domain
    off_grid = box(0.25, 0.0, 4.0, 2.0)
    entry["shape_data"][0]["poly"] = off_grid
    artifact.write_bytes(pickle.dumps(payload))

    # A full parse-cache consumer still needs the raw geometry on its grid.
    with pytest.raises(ValueError, match="coordinate grid"):
        vector_engine._load_vector_parse_clip_cache_artifact_by_provenance(str(artifact), provenance)
    source = vector_glb_preview.load_vector_quick_preview_source(
        str(artifact), expected_provenance=provenance,
    )
    assert source is not None
    assert get_precision(source.clipped_shapes[0]["geometry"]) == domain.grid_size

    entry["clipped_shapes"][0]["geometry"] = off_grid
    artifact.write_bytes(pickle.dumps(payload))
    reasons = []
    assert vector_glb_preview.load_vector_quick_preview_source(
        str(artifact), expected_provenance=provenance, on_fallback=reasons.append,
    ) is None
    assert reasons == ["invalid_geometry"]


@pytest.mark.parametrize("count", [20_000, 20_001])
def test_quick_preview_shape_limit_counts_only_clipped_records(tmp_path: Path, count: int) -> None:
    artifact_path, provenance = _write_quick_preview_source(tmp_path, clipped_count=count)
    reasons = []
    source = vector_glb_preview.load_vector_quick_preview_source(
        str(artifact_path), expected_provenance=provenance,
        on_fallback=reasons.append,
    )
    if count == 20_000:
        assert source is not None and len(source.clipped_shapes) == count
        assert reasons == []
    else:
        assert source is None and reasons == ["shape_limit"]


def _quick_source_for_classification() -> vector_glb_preview.VectorQuickPreviewSourceV1:
    left = box(0.0, 0.0, 1.0, 1.0)
    middle = box(1.0, 0.0, 2.0, 1.0)
    right = box(2.0, 0.0, 3.0, 1.0)
    return vector_glb_preview.VectorQuickPreviewSourceV1(
        provenance="c" * 64,
        clipped_shapes=(
            {"geometry": MultiPolygon([left, middle]), "color": (0, 0, 0)},
            {"geometry": right, "color": (0, 0, 0)},
        ),
        silhouette=box(0.0, 0.0, 3.0, 1.0),
        image_vectorizer_bounds=box(0.0, 0.0, 3.0, 1.0),
        scale_factor=10.0,
        bbox=(0.0, 0.0, 3.0, 1.0),
    )


def test_analytic_parts_match_segmented_preview_world_y_orientation() -> None:
    """Color, backing, and canvas anchor must share preview world-up Y."""

    top_shape = box(0.2, 0.5, 1.2, 1.5)
    silhouette = box(0.15, 0.35, 1.35, 1.65)
    source = vector_glb_preview.VectorQuickPreviewSourceV1(
        provenance="a" * 64,
        clipped_shapes=({"geometry": top_shape, "color": (0, 0, 0)},),
        silhouette=silhouette,
        image_vectorizer_bounds=box(0.0, 0.25, 2.0, 1.75),
        scale_factor=10.0,
        bbox=(0.0, 0.0, 2.0, 4.0),
    )
    matched_rgb = np.full((40, 20, 3), (20, 30, 40), dtype=np.uint8)
    mask_solid = np.zeros((40, 20), dtype=bool)
    mask_solid[5:15, 2:12] = True

    parts = vector_glb_preview.build_vector_quick_preview_parts(
        source=source,
        matched_rgb=matched_rgb,
        height_identity_rgb=matched_rgb.copy(),
        mask_solid=mask_solid,
        backing_rgba=(255, 255, 255, 255),
        backing_thickness_mm=1.6,
    )

    assert parts is not None
    color = next(part for part in parts if part.role == "color")
    footprint = unary_union(
        [extrusion.footprint for extrusion in color.extrusions]
    )
    assert footprint.bounds == pytest.approx((2.0, 25.0, 12.0, 35.0))
    backing = next(part for part in parts if part.role == "backing")
    assert backing.extrusions[0].footprint.bounds == pytest.approx(
        (0.0, 22.0, 15.0, 38.0)
    )
    canvas_anchor = next(part for part in parts if part.role == "auxiliary")
    assert canvas_anchor.fallback_mesh is not None
    assert canvas_anchor.fallback_mesh.bounds[:, :2].ravel() == pytest.approx(
        (0.0, 22.5, 20.0, 37.5)
    )


def test_analytic_parts_anchor_full_canvas_for_plain_svg() -> None:
    """Plain SVGs still export the canvas anchor used by contour overlays."""

    top_shape = box(0.2, 0.5, 1.2, 1.5)
    source = vector_glb_preview.VectorQuickPreviewSourceV1(
        provenance="a" * 64,
        clipped_shapes=({"geometry": top_shape, "color": (0, 0, 0)},),
        silhouette=top_shape,
        image_vectorizer_bounds=None,
        scale_factor=10.0,
        bbox=(0.0, 0.0, 2.0, 4.0),
    )
    matched_rgb = np.full((40, 20, 3), (20, 30, 40), dtype=np.uint8)
    mask_solid = np.zeros((40, 20), dtype=bool)
    mask_solid[5:15, 2:12] = True

    parts = vector_glb_preview.build_vector_quick_preview_parts(
        source=source,
        matched_rgb=matched_rgb,
        height_identity_rgb=matched_rgb.copy(),
        mask_solid=mask_solid,
        backing_rgba=(255, 255, 255, 255),
        backing_thickness_mm=1.6,
    )

    assert parts is not None
    canvas_anchor = next(
        part
        for part in parts
        if part.export_name == vector_glb_preview.PREVIEW_CANVAS_BOUNDS_NODE_NAME
    )
    assert canvas_anchor.fallback_mesh is not None
    assert canvas_anchor.fallback_mesh.bounds[:, :2].ravel() == pytest.approx(
        (0.0, 0.0, 20.0, 40.0)
    )


def test_analytic_parts_share_segmented_preview_zero_z_origin() -> None:
    """The browser owns layer placement, so asset slabs must start at Z=0."""

    source = _quick_source_for_classification()
    matched_rgb = np.full((10, 30, 3), (20, 30, 40), dtype=np.uint8)

    parts = vector_glb_preview.build_vector_quick_preview_parts(
        source=source,
        matched_rgb=matched_rgb,
        height_identity_rgb=matched_rgb.copy(),
        mask_solid=np.ones((10, 30), dtype=bool),
        backing_rgba=(255, 255, 255, 255),
        backing_thickness_mm=1.6,
    )

    assert parts is not None
    display_parts = [part for part in parts if part.role in {"color", "backing"}]
    assert display_parts
    assert {
        extrusion.z_min
        for part in display_parts
        for extrusion in part.extrusions
    } == {0.0}


def test_analytic_parts_group_by_display_and_height_identity() -> None:
    source = _quick_source_for_classification()
    matched_rgb = np.zeros((10, 30, 3), dtype=np.uint8)
    height_identity_rgb = np.zeros_like(matched_rgb)
    mask_solid = np.ones((10, 30), dtype=bool)
    matched_rgb[:, :20] = (240, 20, 20)
    matched_rgb[:, 20:] = (20, 20, 240)
    height_identity_rgb[:, :10] = (1, 2, 3)
    height_identity_rgb[:, 10:20] = (4, 5, 6)
    height_identity_rgb[:, 20:] = (1, 2, 3)

    inputs = dict(
        source=source,
        matched_rgb=matched_rgb,
        height_identity_rgb=height_identity_rgb,
        mask_solid=mask_solid,
        backing_rgba=(250, 250, 250, 255),
        backing_thickness_mm=1.6,
    )
    reasons = []
    assert vector_glb_preview.build_vector_quick_preview_parts(
        **inputs, max_color_groups=2, on_fallback=reasons.append,
    ) is None
    assert reasons == ["color_group_limit"]
    parts = vector_glb_preview.build_vector_quick_preview_parts(**inputs, max_color_groups=3)

    color_parts = [part for part in parts if part.role == "color"]
    assert {
        (part.rgba[:3], part.height_key)
        for part in color_parts
    } == {
        ((240, 20, 20), "010203"),
        ((240, 20, 20), "040506"),
        ((20, 20, 240), "010203"),
    }
    assert sum(len(part.extrusions) for part in color_parts) == 3
    assert {part.export_name for part in color_parts} == {
        "color_f01414",
        "color_f01414_1",
        "color_1414f0",
    }
    names = {part.export_name for part in parts}
    assert "backing_plate" in names
    assert "preview_canvas_bounds" in names


def test_analytic_parts_split_spatial_recolors_inside_one_svg_shape() -> None:
    shape = box(0.0, 0.0, 2.0, 1.0)
    source = vector_glb_preview.VectorQuickPreviewSourceV1(
        provenance="f" * 64,
        clipped_shapes=({"geometry": shape, "color": (0, 0, 0)},),
        silhouette=shape,
        image_vectorizer_bounds=shape,
        scale_factor=10.0,
        bbox=(0.0, 0.0, 2.0, 1.0),
    )
    matched_rgb = np.empty((10, 20, 3), dtype=np.uint8)
    matched_rgb[:, :10] = (240, 20, 20)
    matched_rgb[:, 10:] = (20, 20, 240)
    height_identity_rgb = np.full_like(matched_rgb, (1, 2, 3))

    parts = vector_glb_preview.build_vector_quick_preview_parts(
        source=source,
        matched_rgb=matched_rgb,
        height_identity_rgb=height_identity_rgb,
        mask_solid=np.ones((10, 20), dtype=bool),
        backing_rgba=(255, 255, 255, 255),
        backing_thickness_mm=1.6,
    )

    assert parts is not None
    color_parts = [part for part in parts if part.role == "color"]
    assert {part.rgba[:3] for part in color_parts} == {
        (240, 20, 20),
        (20, 20, 240),
    }
    by_color = {
        part.rgba[:3]: unary_union(
            [extrusion.footprint for extrusion in part.extrusions]
        )
        for part in color_parts
    }
    assert by_color[(240, 20, 20)].bounds == pytest.approx((0.0, 0.0, 10.0, 10.0))
    assert by_color[(20, 20, 240)].bounds == pytest.approx((10.0, 0.0, 20.0, 10.0))
    assert unary_union(list(by_color.values())).equals(box(0.0, 0.0, 20.0, 10.0))


def test_analytic_parts_keep_smooth_boundary_when_edge_pixels_are_noisy() -> None:
    shape = box(0.0, 0.0, 2.0, 1.0)
    source = vector_glb_preview.VectorQuickPreviewSourceV1(
        provenance="f" * 64,
        clipped_shapes=({"geometry": shape, "color": (0, 0, 0)},),
        silhouette=shape,
        image_vectorizer_bounds=shape,
        scale_factor=10.0,
        bbox=(0.0, 0.0, 2.0, 1.0),
    )
    matched_rgb = np.empty((10, 20, 3), dtype=np.uint8)
    matched_rgb[:, :10] = (240, 20, 20)
    matched_rgb[:, 10:] = (20, 20, 240)
    matched_rgb[0, :] = (20, 240, 20)
    height_identity_rgb = np.full_like(matched_rgb, (1, 2, 3))

    parts = vector_glb_preview.build_vector_quick_preview_parts(
        source=source,
        matched_rgb=matched_rgb,
        height_identity_rgb=height_identity_rgb,
        mask_solid=np.ones((10, 20), dtype=bool),
        backing_rgba=(255, 255, 255, 255),
        backing_thickness_mm=1.6,
    )

    assert parts is not None
    color_parts = [part for part in parts if part.role == "color"]
    assert {part.rgba[:3] for part in color_parts} == {
        (240, 20, 20),
        (20, 20, 240),
    }
    actual = unary_union(
        [
            extrusion.footprint
            for part in color_parts
            for extrusion in part.extrusions
        ]
    )
    assert actual.equals(box(0.0, 0.0, 20.0, 10.0))


def test_analytic_parts_require_stable_height_identity() -> None:
    source = _quick_source_for_classification()
    matched_rgb = np.full((10, 30, 3), (20, 30, 40), dtype=np.uint8)

    assert (
        vector_glb_preview.build_vector_quick_preview_parts(
            source=source,
            matched_rgb=matched_rgb,
            height_identity_rgb=None,
            mask_solid=np.ones((10, 30), dtype=bool),
            backing_rgba=(255, 255, 255, 255),
            backing_thickness_mm=1.6,
        )
        is None
    )


@pytest.mark.parametrize(
    ("piece", "painted_column", "expect_preview"),
    [
        (box(2.0, 0.0, 2.005, 0.005), None, True),
        (box(2.025, 0.05, 2.05, 0.95), None, True),  # 2.25 square pixels, one pixel wide
        (box(2.025, 0.05, 2.05, 0.95), 20, True),
        (box(2.0, 0.1, 2.9, 0.9), None, False),
        (box(4.0, 0.1, 4.9, 0.9), None, False),
        (box(2.99, 0.1, 4.9, 0.9), None, False),  # only one column inside the canvas
    ],
    ids=["subpixel", "cleaned-stroke", "painted-stroke", "missing-interior", "off-canvas", "cropped"],
)
def test_analytic_parts_skip_only_unsampled_slivers(
    piece: Polygon, painted_column: int | None, expect_preview: bool,
) -> None:
    visible = box(0.0, 0.0, 1.0, 1.0)
    source = vector_glb_preview.VectorQuickPreviewSourceV1(
        provenance="d" * 64,
        clipped_shapes=(
            {"geometry": visible, "color": (0, 0, 0)},
            {"geometry": piece, "color": (0, 0, 0)},
        ),
        silhouette=visible,
        image_vectorizer_bounds=box(0.0, 0.0, 3.0, 1.0),
        scale_factor=10.0,
        bbox=(0.0, 0.0, 3.0, 1.0),
    )
    matched_rgb = np.full((10, 30, 3), (20, 30, 40), dtype=np.uint8)
    mask_solid = np.zeros((10, 30), dtype=bool)
    mask_solid[:, :10] = True
    if painted_column is not None:
        mask_solid[:, painted_column] = True

    reasons = []
    parts = vector_glb_preview.build_vector_quick_preview_parts(
        source=source,
        matched_rgb=matched_rgb,
        height_identity_rgb=matched_rgb.copy(),
        mask_solid=mask_solid,
        backing_rgba=(255, 255, 255, 255),
        backing_thickness_mm=1.6,
        on_fallback=reasons.append,
    )

    if expect_preview:
        assert parts is not None
        painted = [
            extrusion.footprint
            for part in parts if part.role == "color"
            for extrusion in part.extrusions
        ]
        assert reasons == []
        expected_area = visible.area + (piece.area if painted_column is not None else 0)
        assert unary_union(painted).area == pytest.approx(expected_area * source.scale_factor**2)
        assert unary_union(painted).covers(box(0.0, 0.0, 10.0, 10.0))
    else:
        assert parts is None and reasons == ["component_mask_mismatch"]


@pytest.mark.parametrize("painted_column", [None, 20, 23], ids=["cleaned", "aligned", "shifted"])
def test_analytic_preview_accounts_for_a_separate_painted_stroke(painted_column: int | None) -> None:
    body = box(0, 0, 8, 20)
    stroke = box(20.1, 2.1, 20.4, 18.1)
    source = vector_glb_preview.VectorQuickPreviewSourceV1(
        provenance="d" * 64, clipped_shapes=({"geometry": body}, {"geometry": stroke}),
        silhouette=body.union(stroke), image_vectorizer_bounds=None,
        scale_factor=1.0, bbox=(0, 0, 30, 20),
    )
    red, blue = (220, 35, 40), (40, 65, 220)
    rgb = np.full((20, 30, 3), red, dtype=np.uint8)
    mask = np.zeros(rgb.shape[:2], dtype=bool)
    mask[:, :9] = True
    if painted_column is not None:
        mask[2:19, painted_column] = True
        rgb[2:19, painted_column] = blue

    reasons = []
    parts = vector_glb_preview.build_vector_quick_preview_parts(
        source=source, matched_rgb=rgb, height_identity_rgb=np.full_like(rgb, 128),
        mask_solid=mask, backing_rgba=(255, 255, 255, 255), backing_thickness_mm=1.2,
        on_fallback=reasons.append,
    )
    if painted_column == 23:
        assert parts is None
        assert reasons == ["component_mask_mismatch"]
        return
    assert reasons == []
    areas = {
        part.rgba[:3]: sum(e.footprint.area for e in part.extrusions)
        for part in parts if part.role == "color"
    }
    expected = {red: 160.0, blue: 4.8} if painted_column == 20 else {red: 160.0}
    assert areas == pytest.approx(expected)


@pytest.mark.parametrize("clear_interior_pixel", [False, True], ids=["solid", "edited-hole"])
def test_analytic_preview_requires_geometry_for_each_emitted_color_region(
    monkeypatch: pytest.MonkeyPatch, clear_interior_pixel: bool,
) -> None:
    shape = box(0, 0, 20, 10)
    source = vector_glb_preview.VectorQuickPreviewSourceV1(
        provenance="d" * 64, clipped_shapes=({"geometry": shape},), silhouette=shape,
        image_vectorizer_bounds=None, scale_factor=1.0, bbox=(0, 0, 20, 10),
    )
    rgb = np.full((20, 40, 3), (255, 0, 0), dtype=np.uint8)
    rgb[:, 20:] = (0, 0, 255)
    mask = np.ones(rgb.shape[:2], dtype=bool)
    if clear_interior_pixel:
        mask[8, 8] = False
    scale = vector_glb_preview._scaled_geometry_mm

    def lose_blue_region(region, factor):
        return None if region.centroid.x > 10 else scale(region, factor)

    monkeypatch.setattr(vector_glb_preview, "_scaled_geometry_mm", lose_blue_region)
    reasons = []
    parts = vector_glb_preview.build_vector_quick_preview_parts(
        source=source, matched_rgb=rgb, height_identity_rgb=np.full_like(rgb, 128),
        mask_solid=mask, backing_rgba=(255, 255, 255, 255), backing_thickness_mm=1.2,
        on_fallback=reasons.append,
    )
    assert parts is None
    assert reasons == ["incomplete_coverage"]


@pytest.mark.parametrize("row", [4, 3, 1], ids=["touching", "grid-line-roundoff", "shifted"])
def test_unextrudable_component_explains_only_pixels_touching_its_source(row: int) -> None:
    # Clipping can leave an almost-collinear polygon. Its edge may paint an
    # entire row in the raster although it has no measurable display area.
    grid_line = np.nextafter(0.4, np.inf)
    sliver = Polygon([(0.1, grid_line), (0.8, grid_line), (0.4, np.nextafter(grid_line, np.inf))])
    visible = box(1.0, 0.0, 2.0, 1.0)
    source = vector_glb_preview.VectorQuickPreviewSourceV1(
        provenance="d" * 64,
        clipped_shapes=({"geometry": MultiPolygon([visible, sliver])},),
        silhouette=visible, image_vectorizer_bounds=None,
        scale_factor=10.0, bbox=(0.0, 0.0, 2.0, 1.0),
    )
    pixels = np.full((10, 20, 3), (20, 30, 40), dtype=np.uint8)
    pixels[:, :10] = (50, 60, 70)
    mask = np.zeros(pixels.shape[:2], dtype=bool)
    mask[:, 10:] = True
    mask[row, 1:8] = True
    reasons = []
    parts = vector_glb_preview.build_vector_quick_preview_parts(
        source=source, matched_rgb=pixels, height_identity_rgb=pixels,
        mask_solid=mask,
        backing_rgba=(255, 255, 255, 255), backing_thickness_mm=1.6,
        on_fallback=reasons.append,
    )
    if row == 1:
        assert parts is None
        assert reasons == ["component_mask_mismatch"]
        return
    assert reasons == []
    assert parts is not None
    colors = [part for part in parts if part.role == "color"]
    assert [(part.rgba[:3], part.height_key) for part in colors] == [((20, 30, 40), "141e28")]
    assert colors[0].extrusions[0].footprint.equals(box(10.0, 0.0, 20.0, 10.0))


def test_classified_stroke_collapsing_to_a_line_preserves_other_painted_parts(monkeypatch) -> None:
    from dataclasses import replace

    visible = box(0, 0, 1, 1)
    stroke = box(2.025, 0.05, 2.05, 0.95)  # One pixel wide, more than one square pixel in area.
    source = replace(_quick_source_for_classification(), clipped_shapes=({"geometry": visible}, {"geometry": stroke}))
    scale = vector_glb_preview._scaled_geometry_mm

    def repaired_geometry(geometry, factor):
        if geometry.equals(stroke):
            return LineString([(20.3, 0.5), (20.3, 9.5)])
        return scale(geometry, factor)

    monkeypatch.setattr(vector_glb_preview, "_scaled_geometry_mm", repaired_geometry)
    rgb = np.full((10, 30, 3), (20, 30, 40), dtype=np.uint8)
    mask = np.zeros(rgb.shape[:2], dtype=bool)
    mask[:, :10] = True
    mask[:, 20] = True
    parts = vector_glb_preview.build_vector_quick_preview_parts(
        source=source, matched_rgb=rgb, height_identity_rgb=rgb,
        mask_solid=mask,
        backing_rgba=(255, 255, 255, 255), backing_thickness_mm=1.6,
    )
    assert parts is not None
    footprints = [e.footprint for part in parts if part.role == "color" for e in part.extrusions]
    assert unary_union(footprints).equals(box(0, 0, 10, 10))


def test_analytic_parts_keep_polygon_components_from_repaired_geometry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _quick_source_for_classification()
    original_scaled_geometry_mm = vector_glb_preview._scaled_geometry_mm
    repaired = GeometryCollection(
        [
            box(0.0, 0.0, 4.0, 10.0),
            box(6.0, 0.0, 10.0, 10.0),
            LineString([(4.0, 5.0), (6.0, 5.0)]),
        ]
    )

    def fake_scaled_geometry_mm(geometry, scale_factor):
        if geometry.equals(box(0.0, 0.0, 1.0, 1.0)):
            return repaired
        return original_scaled_geometry_mm(geometry, scale_factor)

    monkeypatch.setattr(
        vector_glb_preview,
        "_scaled_geometry_mm",
        fake_scaled_geometry_mm,
    )
    matched_rgb = np.full((10, 30, 3), (20, 30, 40), dtype=np.uint8)

    parts = vector_glb_preview.build_vector_quick_preview_parts(
        source=source,
        matched_rgb=matched_rgb,
        height_identity_rgb=matched_rgb.copy(),
        mask_solid=np.ones((10, 30), dtype=bool),
        backing_rgba=(255, 255, 255, 255),
        backing_thickness_mm=1.6,
    )

    assert parts is not None
    color_parts = [part for part in parts if part.role == "color"]
    assert sum(len(part.extrusions) for part in color_parts) == 4


@pytest.mark.parametrize("width_px", [60, 960])
def test_analytic_parts_preserve_curves_and_holes_within_display_tolerance(
    width_px: int,
) -> None:
    center = Point(3.0, 3.0)
    detailed = center.buffer(2.75, quad_segs=128).difference(
        center.buffer(0.75, quad_segs=128)
    )
    source = vector_glb_preview.VectorQuickPreviewSourceV1(
        provenance="e" * 64,
        clipped_shapes=({"geometry": detailed, "color": (0, 0, 0)},),
        silhouette=detailed,
        image_vectorizer_bounds=box(0.0, 0.0, 6.0, 6.0),
        scale_factor=1.0,
        bbox=(0.0, 0.0, 6.0, 6.0),
    )
    matched_rgb = np.full((width_px, width_px, 3), (20, 30, 40), dtype=np.uint8)
    centers = (np.arange(width_px) + 0.5) * 6.0 / width_px

    parts = vector_glb_preview.build_vector_quick_preview_parts(
        source=source,
        matched_rgb=matched_rgb,
        height_identity_rgb=matched_rgb.copy(),
        mask_solid=contains_xy(detailed, centers[None, :], centers[:, None]),
        backing_rgba=(255, 255, 255, 255),
        backing_thickness_mm=1.6,
    )

    color_part = next(part for part in parts if part.role == "color")
    simplified = color_part.extrusions[0].footprint
    tolerance_mm = min(0.008, 0.5 * 6.0 / width_px)
    assert len(simplified.interiors) == 1
    assert simplified.exterior.hausdorff_distance(detailed.exterior) <= tolerance_mm
    assert simplified.interiors[0].hausdorff_distance(detailed.interiors[0]) <= tolerance_mm


def _mesh_planar_footprint(mesh: trimesh.Trimesh):
    vertices = np.asarray(mesh.vertices)
    faces = np.asarray(mesh.faces)
    z_min = float(vertices[:, 2].min())
    bottom_faces = faces[
        np.all(np.isclose(vertices[faces, 2], z_min), axis=1)
    ]
    triangles = [
        Polygon(vertices[face, :2])
        for face in bottom_faces
        if Polygon(vertices[face, :2]).area > 0
    ]
    return unary_union(triangles)


def test_analytic_extrusion_preserves_curve_hole_and_components() -> None:
    curved_with_hole = Polygon(
        [
            (0.137, 0.211),
            (1.073, 0.047),
            (2.183, 0.391),
            (2.417, 1.319),
            (1.829, 2.271),
            (0.731, 2.419),
            (0.083, 1.473),
        ],
        [[(0.831, 0.891), (1.439, 0.817), (1.527, 1.413), (0.913, 1.529)]],
    )
    disconnected = Polygon(
        [(3.137, 0.211), (4.271, 0.083), (4.493, 1.291), (3.251, 1.407)]
    )
    extrusion = vector_glb_preview.VectorPreviewExtrusion(
        footprint=curved_with_hole,
        footprints=(curved_with_hole, disconnected),
        footprints_validated=True,
        z_min=0.2,
        z_max=0.6,
    )

    mesh = vector_glb_preview._mesh_from_analytic_extrusion(extrusion)
    footprint = _mesh_planar_footprint(mesh)
    expected = unary_union([curved_with_hole, disconnected])

    assert footprint.area == pytest.approx(expected.area, abs=0.01)
    assert footprint.bounds == pytest.approx(expected.bounds, abs=1e-4)
    polygons = list(footprint.geoms) if footprint.geom_type == "MultiPolygon" else [footprint]
    assert len(polygons) == 2
    assert sum(len(polygon.interiors) for polygon in polygons) == 1
    assert any(
        np.isclose(mesh.vertices[:, 0], 0.137, atol=1e-6)
    )
    assert mesh.bounds[:, 2] == pytest.approx((0.2, 0.6), abs=1e-6)
    assert mesh.is_watertight
    assert len(mesh.split(only_watertight=False)) == 2


def test_analytic_extrusion_skips_degenerate_repair_artifacts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    degenerate = box(0.0, 0.0, 1e-8, 1e-8)
    visible = box(0.0, 0.0, 1.0, 1.0)
    seen_areas: list[float] = []

    def fake_extrude(polygon, **_kwargs):
        seen_areas.append(float(polygon.area))
        return _box_mesh(z_min=0.0, z_max=1.0)

    monkeypatch.setattr(
        vector_glb_preview.trimesh.creation,
        "extrude_polygon",
        fake_extrude,
    )

    mesh = vector_glb_preview._mesh_from_analytic_extrusion(
        vector_glb_preview.VectorPreviewExtrusion(
            footprint=visible,
            footprints=(degenerate, visible),
            footprints_validated=True,
            z_min=0.2,
            z_max=0.6,
        )
    )

    assert mesh is not None
    assert seen_areas == [pytest.approx(1.0)]


def test_analytic_extrusion_raster_fallback_is_local_to_rejected_polygon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    accepted = box(0.0, 0.0, 1.0, 1.0)
    rejected = box(2.0, 0.0, 3.0, 1.0)
    original_extrude = vector_glb_preview.trimesh.creation.extrude_polygon
    fallback_calls: list[tuple[float, tuple[int, int, int, int], float]] = []

    def selective_extrude(polygon, *args, **kwargs):
        if polygon.bounds[0] >= 2.0:
            raise ValueError("preview triangulation rejected")
        return original_extrude(polygon, *args, **kwargs)

    monkeypatch.setattr(
        vector_glb_preview.trimesh.creation,
        "extrude_polygon",
        selective_extrude,
    )

    def fake_raster_fallback(extrusion, *, rgba, pixels_per_mm):
        fallback_calls.append((extrusion.footprint.area, rgba, pixels_per_mm))
        return _box_mesh(z_min=extrusion.z_min, z_max=extrusion.z_max)

    monkeypatch.setattr(
        vector_glb_preview,
        "_mesh_from_extrusion_v2",
        fake_raster_fallback,
    )

    mesh = vector_glb_preview._mesh_from_analytic_extrusion(
        vector_glb_preview.VectorPreviewExtrusion(
            footprint=accepted,
            footprints=(accepted, rejected),
            footprints_validated=True,
            z_min=0.2,
            z_max=0.6,
        )
    )

    assert mesh is not None
    assert fallback_calls == [(1.0, (255, 255, 255, 255), 10.0)]




def test_analytic_glb_exports_height_key_extras_and_display_only_parts(
    tmp_path: Path,
) -> None:
    source = _quick_source_for_classification()
    matched_rgb = np.full((10, 30, 3), (120, 80, 40), dtype=np.uint8)
    identity = np.full((10, 30, 3), (9, 8, 7), dtype=np.uint8)
    parts = vector_glb_preview.build_vector_quick_preview_parts(
        source=source,
        matched_rgb=matched_rgb,
        height_identity_rgb=identity,
        mask_solid=np.ones((10, 30), dtype=bool),
        backing_rgba=(250, 250, 250, 255),
        backing_thickness_mm=1.6,
    )
    out_path = tmp_path / "analytic.glb"

    vector_glb_preview.export_vector_quick_preview_glb(
        parts,
        output_path=str(out_path),
    )

    gltf = _load_glb_json(out_path)
    by_name = {mesh["name"]: mesh for mesh in gltf["meshes"]}
    assert "color_785028" in by_name
    assert by_name["color_785028"]["extras"]["height_key"] == "090807"
    assert "backing_plate" in by_name
    assert "preview_canvas_bounds" in by_name
    assert not any("material_layer" in name for name in by_name)


def test_vector_glb_kernel_defaults_to_v2(monkeypatch) -> None:
    monkeypatch.delenv("LUMINA_VECTOR_GLB_KERNEL", raising=False)

    assert (
        vector_glb_preview.resolve_vector_glb_kernel_choice()
        == "rasterio_manifold3d"
    )


def test_vector_glb_kernel_accepts_v2_aliases(monkeypatch) -> None:
    for value in ("v2", "V2", "rasterio_manifold3d", "rasterio+manifold3d"):
        monkeypatch.setenv("LUMINA_VECTOR_GLB_KERNEL", value)

        assert (
            vector_glb_preview.resolve_vector_glb_kernel_choice()
            == "rasterio_manifold3d"
        )


def test_vector_glb_kernel_unknown_value_warns_and_falls_back(
    monkeypatch,
    vector_glb_caplog,
) -> None:
    vector_glb_caplog.set_level(
        logging.WARNING,
        logger="lumina.core.pipeline.vector_glb_preview",
    )
    monkeypatch.setenv("LUMINA_VECTOR_GLB_KERNEL", "bad-value")

    assert vector_glb_preview.resolve_vector_glb_kernel_choice() == "trimesh_v1"

    assert "vector_glb_kernel_unknown_value" in _record_events(vector_glb_caplog)


def test_make_export_name_keeps_color_prefix_and_suffixes_duplicates() -> None:
    seen: set[str] = set()

    first = vector_glb_preview.make_vector_glb_export_name(
        source_name="Red",
        role="color",
        rgba=(255, 0, 0, 255),
        seen_names=seen,
    )
    second = vector_glb_preview.make_vector_glb_export_name(
        source_name="AlsoRed",
        role="color",
        rgba=(255, 0, 0, 255),
        seen_names=seen,
    )

    assert first == "color_ff0000"
    assert second == "color_ff0000_1"


def test_make_export_name_keeps_non_color_roles_out_of_color_prefix() -> None:
    seen: set[str] = set()

    assert (
        vector_glb_preview.make_vector_glb_export_name(
            source_name="Board",
            role="backing",
            rgba=(255, 255, 255, 255),
            seen_names=seen,
        )
        == "backing_plate"
    )

    assert (
        vector_glb_preview.make_vector_glb_export_name(
            source_name="Outline",
            role="outline",
            rgba=(255, 255, 255, 255),
            seen_names=seen,
        )
        == "Outline"
    )


def test_v1_exporter_writes_color_and_backing_names(tmp_path: Path) -> None:
    parts = [
        vector_glb_preview.VectorPreviewPart(
            source_name="Red",
            export_name="color_ff0000",
            role="color",
            rgba=(255, 0, 0, 255),
            is_recolorable=True,
            fallback_mesh=_box_mesh(),
        ),
        vector_glb_preview.VectorPreviewPart(
            source_name="Board",
            export_name="backing_plate",
            role="backing",
            rgba=(255, 255, 255, 255),
            is_recolorable=False,
            fallback_mesh=_box_mesh(-0.2, 0.0),
        ),
    ]

    out_path = tmp_path / "preview.glb"
    result = vector_glb_preview.export_vector_glb_preview_v1(
        parts,
        output_path=str(out_path),
    )

    assert result == str(out_path)
    loaded = trimesh.load(out_path, force="scene")
    names = set(loaded.geometry.keys())
    assert "color_ff0000" in names
    assert "backing_plate" in names


def test_build_parts_from_display_scene_classifies_roles_and_colors() -> None:
    scene = trimesh.Scene()
    scene.add_geometry(_box_mesh(), geom_name="Red")
    scene.add_geometry(_box_mesh(), geom_name="Board")
    scene.add_geometry(_box_mesh(), geom_name="Outline")

    parts = vector_glb_preview.build_vector_preview_parts_from_scene(
        scene=scene,
        preview_colors={
            "Red": [255, 0, 0, 255],
            "Board": [255, 255, 255, 255],
            "Outline": [10, 10, 10, 255],
        },
        slot_list=["Red", "Board"],
    )

    by_source = {part.source_name: part for part in parts}
    assert by_source["Red"].role == "color"
    assert by_source["Red"].export_name == "color_ff0000"
    assert by_source["Red"].is_recolorable is True
    assert by_source["Board"].role == "backing"
    assert by_source["Board"].export_name == "backing_plate"
    assert by_source["Outline"].role == "outline"
    assert by_source["Outline"].export_name == "Outline"


def test_build_parts_from_display_scene_preserves_auxiliary_business_geometry() -> None:
    scene = trimesh.Scene()
    keychain_mesh = _box_mesh()
    magnet_mesh = _box_mesh()
    coating_mesh = _box_mesh()
    scene.add_geometry(keychain_mesh, geom_name="KeychainLoop")
    scene.add_geometry(magnet_mesh, geom_name="FridgeCavityBoard")
    scene.add_geometry(coating_mesh, geom_name="CoatingShell")

    parts = vector_glb_preview.build_vector_preview_parts_from_scene(
        scene=scene,
        preview_colors={
            "KeychainLoop": [40, 40, 40, 255],
            "FridgeCavityBoard": [240, 240, 240, 255],
            "CoatingShell": [220, 220, 255, 128],
        },
        slot_list=["White", "Red", "Blue"],
        copy_fallback_mesh=False,
    )

    by_source = {part.source_name: part for part in parts}
    for source_name in ("KeychainLoop", "FridgeCavityBoard", "CoatingShell"):
        part = by_source[source_name]
        assert part.role == "auxiliary"
        assert part.export_name == source_name
        assert not part.export_name.startswith("color_")
        assert part.fallback_mesh is scene.geometry[source_name]


def test_build_parts_from_analysis_creates_color_backing_and_outline_parts() -> None:
    analysis = _analysis_for_v2_test()

    parts = vector_glb_preview.build_vector_preview_parts_from_analysis(
        analysis=analysis,
        preview_colors=dict(analysis.preview_colors),
        slot_list=list(analysis.slot_names),
        structure_mode="Single-sided",
        color_mode="4-Color (RYBW)",
        thickness_mm=1.6,
        separate_backing=True,
        include_backing=True,
        include_outline=True,
        outline_width_mm=2.0,
    )

    names = {part.export_name for part in parts}
    assert "color_ffffff" in names
    assert "color_ff0000" in names
    assert "backing_plate" in names
    assert "Outline" in names
    assert all(not part.export_name.startswith("color_") for part in parts if part.role != "color")
    assert all(
        extrusion.z_max > extrusion.z_min
        for part in parts
        for extrusion in part.extrusions
    )


def test_export_dispatch_defaults_to_v2_scene_reuse(
    monkeypatch,
    tmp_path: Path,
) -> None:
    scene = trimesh.Scene()
    scene.add_geometry(_box_mesh(), geom_name="Red")
    calls: list[str] = []

    def fake_scene_reuse(parts, *, output_path):
        assert parts[0].export_name == "color_ff0000"
        calls.append("scene_reuse")
        Path(output_path).write_bytes(b"glb")
        return output_path

    def fail_v1(*_args, **_kwargs):
        raise AssertionError("v1 should not run by default")

    monkeypatch.delenv("LUMINA_VECTOR_GLB_KERNEL", raising=False)
    monkeypatch.setattr(
        vector_glb_preview,
        "export_vector_glb_preview_v2_scene_reuse",
        fake_scene_reuse,
    )
    monkeypatch.setattr(vector_glb_preview, "export_vector_glb_preview_v1", fail_v1)

    result = vector_glb_preview.export_vector_glb_preview(
        scene=scene,
        output_path=str(tmp_path / "preview.glb"),
        structure_mode="Double-sided",
        color_mode="4-Color (RYBW)",
        preview_colors={"Red": [255, 0, 0, 255]},
        slot_list=["Red"],
        analysis=_analysis_for_v2_test(),
        ctx={"spacer_thick": 1.6},
    )

    assert result.endswith("preview.glb")
    assert calls == ["scene_reuse"]


@pytest.mark.parametrize(
    ("kernel", "exporter_name"),
    [
        ("trimesh_v1", "export_vector_glb_preview_v1"),
        ("v2", "export_vector_glb_preview_v2_scene_reuse"),
    ],
)
def test_export_dispatch_adds_transparent_preview_canvas_anchor(
    monkeypatch,
    tmp_path: Path,
    kernel: str,
    exporter_name: str,
) -> None:
    scene = trimesh.Scene()
    scene.add_geometry(_box_mesh(), geom_name="Red")
    analysis = _analysis_for_v2_test()
    analysis.image_vectorizer_bounds = box(2, 3, 18, 11)
    analysis.scale_factor = 2.0
    captured: list[vector_glb_preview.VectorPreviewPart] = []

    def capture(
        parts: list[vector_glb_preview.VectorPreviewPart],
        *,
        output_path: str,
    ) -> str:
        captured.extend(parts)
        Path(output_path).write_bytes(b"glb")
        return output_path

    monkeypatch.setenv("LUMINA_VECTOR_GLB_KERNEL", kernel)
    monkeypatch.setattr(vector_glb_preview, exporter_name, capture)

    vector_glb_preview.export_vector_glb_preview(
        scene=scene,
        output_path=str(tmp_path / "preview.glb"),
        structure_mode="Single-sided",
        color_mode="4-Color (RYBW)",
        preview_colors={"Red": [255, 0, 0, 255]},
        slot_list=["Red"],
        analysis=analysis,
        ctx={},
    )

    anchor = next(
        part for part in captured if part.export_name == "preview_canvas_bounds"
    )
    assert anchor.role == "auxiliary"
    assert anchor.rgba == (0, 0, 0, 0)
    assert anchor.fallback_mesh is not None
    np.testing.assert_allclose(
        anchor.fallback_mesh.bounds,
        np.asarray([[4.0, 6.0, 0.0], [36.0, 22.0, 0.0]]),
    )


def test_v2_preview_canvas_anchor_preserves_bounds_after_glb_roundtrip(
    monkeypatch,
    tmp_path: Path,
) -> None:
    scene = trimesh.Scene()
    scene.add_geometry(_box_mesh(), geom_name="Red")
    analysis = _analysis_for_v2_test()
    analysis.image_vectorizer_bounds = box(2, 3, 18, 11)
    analysis.scale_factor = 2.0
    output_path = tmp_path / "preview.glb"

    monkeypatch.setenv("LUMINA_VECTOR_GLB_KERNEL", "v2")
    vector_glb_preview.export_vector_glb_preview(
        scene=scene,
        output_path=str(output_path),
        structure_mode="Single-sided",
        color_mode="4-Color (RYBW)",
        preview_colors={"Red": [255, 0, 0, 255]},
        slot_list=["Red"],
        analysis=analysis,
        ctx={},
    )

    loaded = trimesh.load(output_path, force="scene")
    anchor = _world_node_mesh(loaded, "preview_canvas_bounds")
    np.testing.assert_allclose(
        anchor.bounds,
        np.asarray([[4.0, 6.0, 0.0], [36.0, 22.0, 0.0]]),
    )


def test_export_dispatch_v2_uses_scene_reuse_exporter(monkeypatch, tmp_path: Path) -> None:
    scene = trimesh.Scene()
    scene.add_geometry(_box_mesh(), geom_name="Red")
    calls: list[str] = []

    def fake_scene_reuse(parts, *, output_path):
        assert parts[0].export_name == "color_ff0000"
        calls.append("scene_reuse")
        Path(output_path).write_bytes(b"glb")
        return output_path

    def fail_v2(*_args, **_kwargs):
        raise AssertionError("descriptor v2 should not run before scene-reuse export")

    def fail_v1(*_args, **_kwargs):
        raise AssertionError("v1 should not run when v2 succeeds")

    monkeypatch.setenv("LUMINA_VECTOR_GLB_KERNEL", "v2")
    monkeypatch.setattr(
        vector_glb_preview,
        "export_vector_glb_preview_v2_scene_reuse",
        fake_scene_reuse,
    )
    monkeypatch.setattr(vector_glb_preview, "export_vector_glb_preview_v2", fail_v2)
    monkeypatch.setattr(vector_glb_preview, "export_vector_glb_preview_v1", fail_v1)

    result = vector_glb_preview.export_vector_glb_preview(
        scene=scene,
        output_path=str(tmp_path / "preview.glb"),
        structure_mode="Double-sided",
        color_mode="4-Color (RYBW)",
        preview_colors=dict(_analysis_for_v2_test().preview_colors),
        slot_list=["White", "Red"],
        analysis=_analysis_for_v2_test(),
        ctx={"spacer_thick": 1.6},
    )

    assert result.endswith("preview.glb")
    assert calls == ["scene_reuse"]


def test_export_dispatch_v2_prepares_scene_reuse_without_intermediate_mesh_copy(
    monkeypatch,
    tmp_path: Path,
) -> None:
    source_mesh = _box_mesh()
    scene = trimesh.Scene()
    scene.add_geometry(source_mesh, geom_name="Red")
    captured_meshes: list[trimesh.Trimesh] = []

    def fail_copy(_mesh):
        raise AssertionError("v2 dispatch should not copy scene meshes before scene-reuse export")

    def fake_scene_reuse(parts, *, output_path):
        captured_meshes.append(parts[0].fallback_mesh)
        Path(output_path).write_bytes(b"glb")
        return output_path

    monkeypatch.setenv("LUMINA_VECTOR_GLB_KERNEL", "v2")
    monkeypatch.setattr(vector_glb_preview, "_mesh_geometry_only_copy", fail_copy)
    monkeypatch.setattr(
        vector_glb_preview,
        "export_vector_glb_preview_v2_scene_reuse",
        fake_scene_reuse,
    )

    result = vector_glb_preview.export_vector_glb_preview(
        scene=scene,
        output_path=str(tmp_path / "preview.glb"),
        structure_mode="Double-sided",
        color_mode="4-Color (RYBW)",
        preview_colors=dict(_analysis_for_v2_test().preview_colors),
        slot_list=["White", "Red"],
        analysis=_analysis_for_v2_test(),
        ctx={"spacer_thick": 1.6},
    )

    assert result.endswith("preview.glb")
    assert captured_meshes == [source_mesh]


def test_export_dispatch_v2_failure_falls_back_to_v1(
    monkeypatch,
    tmp_path: Path,
    vector_glb_caplog,
) -> None:
    scene = trimesh.Scene()
    scene.add_geometry(_box_mesh(), geom_name="Red")
    calls: list[str] = []
    vector_glb_caplog.set_level(
        logging.WARNING,
        logger="lumina.core.pipeline.vector_glb_preview",
    )

    def raise_scene_reuse(*_args, **_kwargs):
        calls.append("scene_reuse")
        raise RuntimeError("forced v2 failure")

    def fake_v1(parts, *, output_path):
        assert parts[0].export_name == "color_ff0000"
        calls.append("v1")
        Path(output_path).write_bytes(b"glb")
        return output_path

    monkeypatch.setenv("LUMINA_VECTOR_GLB_KERNEL", "v2")
    monkeypatch.setattr(
        vector_glb_preview,
        "export_vector_glb_preview_v2_scene_reuse",
        raise_scene_reuse,
    )
    monkeypatch.setattr(vector_glb_preview, "export_vector_glb_preview_v1", fake_v1)

    result = vector_glb_preview.export_vector_glb_preview(
        scene=scene,
        output_path=str(tmp_path / "preview.glb"),
        structure_mode="Double-sided",
        color_mode="4-Color (RYBW)",
        preview_colors={"Red": [255, 0, 0, 255]},
        slot_list=["Red"],
        analysis=_analysis_for_v2_test(),
        ctx={"spacer_thick": 1.6},
    )

    assert result.endswith("preview.glb")
    assert calls == ["scene_reuse", "v1"]
    assert "vector_glb_v2_runtime_fallback" in _record_events(vector_glb_caplog)


def test_v2_scene_reuse_export_uses_material_color_and_quantization(
    tmp_path: Path,
) -> None:
    part = vector_glb_preview.VectorPreviewPart(
        source_name="Red",
        export_name="color_ff0000",
        role="color",
        rgba=(255, 0, 0, 255),
        is_recolorable=True,
        fallback_mesh=_box_mesh(),
    )
    out_path = tmp_path / "scene-reuse-v2.glb"

    result = vector_glb_preview.export_vector_glb_preview_v2_scene_reuse(
        [part],
        output_path=str(out_path),
    )

    assert result == str(out_path)
    gltf = _load_glb_json(out_path)
    assert "KHR_mesh_quantization" in set(gltf.get("extensionsUsed", []))
    primitive = gltf["meshes"][0]["primitives"][0]
    assert "COLOR_0" not in primitive["attributes"]
    position_accessor = gltf["accessors"][primitive["attributes"]["POSITION"]]
    assert position_accessor["componentType"] == vector_glb_preview._GLTF_UINT16_COMPONENT_TYPE
    material = gltf["materials"][primitive["material"]]
    assert material["pbrMetallicRoughness"]["baseColorFactor"] == [
        1.0,
        0.0,
        0.0,
        1.0,
    ]


def test_v2_scene_reuse_export_sorts_quantized_position_buffer(
    tmp_path: Path,
) -> None:
    vertices = np.asarray(
        [
            [10.0, 0.0, 0.0],
            [0.0, 0.0, 0.0],
            [5.0, 0.0, 0.0],
        ],
        dtype=np.float64,
    )
    faces = np.asarray([[0, 1, 2]], dtype=np.int64)
    part = vector_glb_preview.VectorPreviewPart(
        source_name="Red",
        export_name="color_ff0000",
        role="color",
        rgba=(255, 0, 0, 255),
        is_recolorable=True,
        fallback_mesh=trimesh.Trimesh(vertices=vertices, faces=faces, process=False),
    )

    out_path = tmp_path / "scene-reuse-v2.glb"
    vector_glb_preview.export_vector_glb_preview_v2_scene_reuse(
        [part],
        output_path=str(out_path),
    )

    gltf, bin_chunk = _load_glb_json_and_bin(out_path)
    primitive = gltf["meshes"][0]["primitives"][0]
    position_accessor = gltf["accessors"][primitive["attributes"]["POSITION"]]
    position_view = gltf["bufferViews"][position_accessor["bufferView"]]
    start = position_view.get("byteOffset", 0) + position_accessor.get("byteOffset", 0)
    raw = np.frombuffer(
        bin_chunk[start : start + position_accessor["count"] * 3 * 2],
        dtype="<u2",
    ).reshape((position_accessor["count"], 3))

    np.testing.assert_array_equal(raw[:, 0], np.sort(raw[:, 0]))


def test_v2_scene_reuse_export_splits_large_meshes_for_uint16_indices(
    tmp_path: Path,
) -> None:
    vertex_count = 70_000
    vertices = np.column_stack(
        (
            np.arange(vertex_count, dtype=np.float64),
            np.mod(np.arange(vertex_count, dtype=np.float64), 7.0),
            np.zeros(vertex_count, dtype=np.float64),
        )
    )
    fan_indices = np.arange(1, vertex_count - 1, dtype=np.int64)
    faces = np.column_stack(
        (
            np.zeros(len(fan_indices), dtype=np.int64),
            fan_indices,
            fan_indices + 1,
        )
    )
    part = vector_glb_preview.VectorPreviewPart(
        source_name="Red",
        export_name="color_ff0000",
        role="color",
        rgba=(255, 0, 0, 255),
        is_recolorable=True,
        fallback_mesh=trimesh.Trimesh(vertices=vertices, faces=faces, process=False),
    )

    out_path = tmp_path / "scene-reuse-large.glb"
    vector_glb_preview.export_vector_glb_preview_v2_scene_reuse(
        [part],
        output_path=str(out_path),
    )

    gltf = _load_glb_json(out_path)
    color_meshes = [
        mesh
        for mesh in gltf["meshes"]
        if str(mesh.get("name", "")).startswith("color_ff0000")
    ]
    assert len(color_meshes) >= 2
    for mesh in color_meshes:
        primitive = mesh["primitives"][0]
        index_accessor = gltf["accessors"][primitive["indices"]]
        assert index_accessor["componentType"] == vector_glb_preview._GLTF_UINT16_COMPONENT_TYPE


@pytest.mark.parametrize("ctx_flag", ["enable_fridge_magnet", "enable_coating"])
def test_dispatch_v2_scene_reuse_supports_existing_auxiliary_scene_geometry(
    monkeypatch,
    tmp_path: Path,
    ctx_flag: str,
) -> None:
    scene = trimesh.Scene()
    scene.add_geometry(_box_mesh(), geom_name="Board")
    calls: list[str] = []

    def fake_scene_reuse(parts, *, output_path):
        assert parts[0].export_name == "backing_plate"
        calls.append("scene_reuse")
        Path(output_path).write_bytes(b"glb")
        return output_path

    def fake_v1(parts, *, output_path):
        del parts, output_path
        calls.append("v1")
        raise AssertionError("scene-reuse v2 can preserve already-built auxiliary geometry")

    monkeypatch.setenv("LUMINA_VECTOR_GLB_KERNEL", "v2")
    monkeypatch.setattr(
        vector_glb_preview,
        "export_vector_glb_preview_v2_scene_reuse",
        fake_scene_reuse,
    )
    monkeypatch.setattr(vector_glb_preview, "export_vector_glb_preview_v1", fake_v1)

    result = vector_glb_preview.export_vector_glb_preview(
        scene=scene,
        output_path=str(tmp_path / "preview.glb"),
        structure_mode="Single-sided",
        color_mode="4-Color (RYBW)",
        preview_colors={"Board": [255, 255, 255, 255]},
        slot_list=["Board"],
        analysis=_analysis_for_v2_test(),
        ctx={ctx_flag: True, "spacer_thick": 1.6},
    )

    assert result.endswith("preview.glb")
    assert calls == ["scene_reuse"]


def test_v2_exporter_rejects_part_without_footprint(tmp_path: Path) -> None:
    part = vector_glb_preview.VectorPreviewPart(
        source_name="FridgeCavityBoard",
        export_name="backing_plate",
        role="backing",
        rgba=(255, 255, 255, 255),
        is_recolorable=False,
        extrusions=(),
        fallback_mesh=trimesh.creation.box(extents=(1, 1, 1)),
    )

    with pytest.raises(RuntimeError, match="requires footprints"):
        vector_glb_preview.export_vector_glb_preview_v2(
            [part],
            output_path=str(tmp_path / "bad.glb"),
        )


def test_v2_success_logs_kernel_and_part_count(
    tmp_path: Path,
    vector_glb_caplog,
) -> None:
    vector_glb_caplog.set_level(
        logging.INFO,
        logger="lumina.core.pipeline.vector_glb_preview",
    )
    part = vector_glb_preview.VectorPreviewPart(
        source_name="Red",
        export_name="color_ff0000",
        role="color",
        rgba=(255, 0, 0, 255),
        is_recolorable=True,
        extrusions=(
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(0, 0, 5, 5),
                z_min=0.0,
                z_max=0.16,
            ),
        ),
    )

    vector_glb_preview.export_vector_glb_preview_v2(
        [part],
        output_path=str(tmp_path / "preview.glb"),
        pixels_per_mm=4.0,
    )

    assert "vector_glb_v2_exported" in _record_events(vector_glb_caplog)


def test_v2_exporter_uses_material_color_without_vertex_color_attribute(
    tmp_path: Path,
) -> None:
    part = vector_glb_preview.VectorPreviewPart(
        source_name="Red",
        export_name="color_ff0000",
        role="color",
        rgba=(255, 0, 0, 255),
        is_recolorable=True,
        extrusions=(
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(0, 0, 5, 5),
                z_min=0.0,
                z_max=0.16,
            ),
        ),
    )

    out_path = tmp_path / "preview.glb"
    vector_glb_preview.export_vector_glb_preview_v2(
        [part],
        output_path=str(out_path),
        pixels_per_mm=4.0,
    )

    gltf = _load_glb_json(out_path)
    mesh = next(item for item in gltf["meshes"] if item["name"] == "color_ff0000")
    primitive = mesh["primitives"][0]
    assert "COLOR_0" not in primitive["attributes"]

    material = gltf["materials"][primitive["material"]]
    assert material["pbrMetallicRoughness"]["baseColorFactor"] == [1.0, 0.0, 0.0, 1.0]

    loaded = trimesh.load(out_path, force="scene")
    color_mesh = loaded.geometry["color_ff0000"]
    assert getattr(color_mesh.visual, "vertex_colors", None) is None
    assert getattr(color_mesh.visual, "face_colors", None) is None


def test_v2_exporter_splits_large_color_meshes_for_uint16_indices(
    monkeypatch,
    tmp_path: Path,
) -> None:
    vertex_count = 70_000
    vertices = np.column_stack(
        [
            np.arange(vertex_count, dtype=np.float64),
            np.zeros(vertex_count, dtype=np.float64),
            np.zeros(vertex_count, dtype=np.float64),
        ]
    )
    faces = np.arange(69_999, dtype=np.int64).reshape(-1, 3)
    source_mesh = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)

    def fake_mesh_from_extrusion(_extrusion, *, rgba, pixels_per_mm):
        del rgba, pixels_per_mm
        return source_mesh

    monkeypatch.setattr(
        vector_glb_preview,
        "_mesh_from_extrusion_v2",
        fake_mesh_from_extrusion,
    )
    part = vector_glb_preview.VectorPreviewPart(
        source_name="Red",
        export_name="color_ff0000",
        role="color",
        rgba=(255, 0, 0, 255),
        is_recolorable=True,
        extrusions=(
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(0, 0, 1, 1),
                z_min=0.0,
                z_max=0.16,
            ),
        ),
    )

    out_path = tmp_path / "chunked.glb"
    vector_glb_preview.export_vector_glb_preview_v2(
        [part],
        output_path=str(out_path),
        pixels_per_mm=4.0,
    )

    gltf = _load_glb_json(out_path)
    color_meshes = [
        mesh
        for mesh in gltf["meshes"]
        if str(mesh["name"]).startswith("color_ff0000")
    ]
    assert len(color_meshes) > 1
    assert {mesh["name"][:12] for mesh in color_meshes} == {"color_ff0000"}
    for mesh in color_meshes:
        primitive = mesh["primitives"][0]
        index_accessor = gltf["accessors"][primitive["indices"]]
        assert index_accessor["componentType"] == 5123
        assert "COLOR_0" not in primitive["attributes"]


def test_v2_exporter_quantizes_position_buffers_and_preserves_bounds(
    tmp_path: Path,
) -> None:
    extrusion = vector_glb_preview.VectorPreviewExtrusion(
        footprint=box(0, 0, 5, 3),
        z_min=0.0,
        z_max=0.16,
    )
    part = vector_glb_preview.VectorPreviewPart(
        source_name="Red",
        export_name="color_ff0000",
        role="color",
        rgba=(255, 0, 0, 255),
        is_recolorable=True,
        extrusions=(extrusion,),
    )
    expected_mesh = vector_glb_preview._mesh_from_extrusion_v2(
        extrusion,
        rgba=part.rgba,
        pixels_per_mm=8.0,
    )

    out_path = tmp_path / "quantized.glb"
    vector_glb_preview.export_vector_glb_preview_v2(
        [part],
        output_path=str(out_path),
        pixels_per_mm=8.0,
    )

    gltf, bin_chunk = _load_glb_json_and_bin(out_path)
    assert "KHR_mesh_quantization" in set(gltf.get("extensionsUsed", []))
    mesh_index, mesh = next(
        (index, item)
        for index, item in enumerate(gltf["meshes"])
        if item["name"] == "color_ff0000"
    )
    primitive = mesh["primitives"][0]
    position_accessor = gltf["accessors"][primitive["attributes"]["POSITION"]]
    assert position_accessor["componentType"] == 5123
    assert position_accessor["normalized"] is True
    assert position_accessor["type"] == "VEC3"

    position_view = gltf["bufferViews"][position_accessor["bufferView"]]
    assert position_view["byteLength"] <= position_accessor["count"] * 6 + 3
    node = next(item for item in gltf["nodes"] if item.get("mesh") == mesh_index)
    assert node["translation"] == pytest.approx(expected_mesh.bounds[0].tolist())
    expected_scale = (expected_mesh.bounds[1] - expected_mesh.bounds[0]).tolist()
    assert node["scale"] == pytest.approx(expected_scale)

    start = position_view.get("byteOffset", 0) + position_accessor.get("byteOffset", 0)
    raw = np.frombuffer(
        bin_chunk[start : start + position_accessor["count"] * 3 * 2],
        dtype="<u2",
    ).reshape((position_accessor["count"], 3))
    reconstructed = (
        raw.astype(np.float64)
        / vector_glb_preview._GLTF_UINT16_MAX_INDEX
        * np.asarray(node["scale"], dtype=np.float64)
        + np.asarray(node["translation"], dtype=np.float64)
    )
    np.testing.assert_allclose(
        reconstructed.min(axis=0),
        expected_mesh.bounds[0],
        atol=0.001,
    )
    np.testing.assert_allclose(
        reconstructed.max(axis=0),
        expected_mesh.bounds[1],
        atol=0.001,
    )


def test_v2_postprocessor_sorts_triangle_indices_for_gzip() -> None:
    original = np.asarray(
        [
            [5, 4, 3],
            [0, 2, 1],
            [2, 3, 0],
        ],
        dtype="<u2",
    )
    buffer_items = {0: original.reshape(-1).tobytes()}
    tree = {
        "accessors": {
            0: {
                "componentType": vector_glb_preview._GLTF_UINT16_COMPONENT_TYPE,
                "count": int(original.size),
                "bufferView": 0,
                "type": "SCALAR",
            }
        },
        "meshes": [
            {
                "primitives": [
                    {
                        "indices": 0,
                        "mode": 4,
                    }
                ]
            }
        ],
    }

    vector_glb_preview._sort_v2_triangle_index_buffers_for_gzip(buffer_items, tree)

    sorted_indices = np.frombuffer(buffer_items[0], dtype="<u2").reshape((-1, 3))
    expected = np.asarray(
        [
            [0, 2, 1],
            [2, 3, 0],
            [5, 4, 3],
        ],
        dtype=np.uint16,
    )
    np.testing.assert_array_equal(sorted_indices, expected)
    assert {tuple(row) for row in sorted_indices.tolist()} == {
        tuple(row) for row in original.tolist()
    }


def test_v2_postprocessor_sorts_quantized_positions_and_remaps_indices() -> None:
    positions = np.asarray(
        [
            [10, 0, 0],
            [0, 0, 0],
            [5, 0, 0],
        ],
        dtype="<u2",
    )
    indices = np.asarray([0, 1, 2], dtype="<u2")
    buffer_items = {
        0: indices.tobytes(),
        1: positions.reshape(-1).tobytes(),
    }
    tree = {
        "accessors": {
            0: {
                "componentType": vector_glb_preview._GLTF_UINT16_COMPONENT_TYPE,
                "count": int(indices.size),
                "bufferView": 0,
                "type": "SCALAR",
                "min": [0],
                "max": [2],
            },
            1: {
                "componentType": vector_glb_preview._GLTF_UINT16_COMPONENT_TYPE,
                "normalized": True,
                "count": int(len(positions)),
                "bufferView": 1,
                "type": "VEC3",
                "min": [0, 0, 0],
                "max": [10, 0, 0],
            },
        },
        "meshes": [
            {
                "primitives": [
                    {
                        "indices": 0,
                        "attributes": {"POSITION": 1},
                        "mode": 4,
                    }
                ]
            }
        ],
    }

    vector_glb_preview._sort_quantized_position_buffers_for_gzip(buffer_items, tree)

    sorted_positions = np.frombuffer(buffer_items[1], dtype="<u2").reshape((-1, 3))
    remapped_indices = np.frombuffer(buffer_items[0], dtype="<u2")
    np.testing.assert_array_equal(
        sorted_positions,
        np.asarray(
            [
                [0, 0, 0],
                [5, 0, 0],
                [10, 0, 0],
            ],
            dtype=np.uint16,
        ),
    )
    np.testing.assert_array_equal(remapped_indices, np.asarray([2, 0, 1], dtype=np.uint16))
    assert tree["accessors"][0]["min"] == [0]
    assert tree["accessors"][0]["max"] == [2]


def test_v2_postprocessor_sorts_vertex_attributes_with_quantized_positions() -> None:
    positions = np.asarray(
        [
            [10, 0, 0],
            [0, 0, 0],
            [5, 0, 0],
        ],
        dtype="<u2",
    )
    normals = np.asarray(
        [
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
        ],
        dtype="<f4",
    )
    indices = np.asarray([0, 1, 2], dtype="<u2")
    buffer_items = {
        0: indices.tobytes(),
        1: positions.reshape(-1).tobytes(),
        2: normals.reshape(-1).tobytes(),
    }
    tree = {
        "accessors": {
            0: {
                "componentType": vector_glb_preview._GLTF_UINT16_COMPONENT_TYPE,
                "count": int(indices.size),
                "bufferView": 0,
                "type": "SCALAR",
                "min": [0],
                "max": [2],
            },
            1: {
                "componentType": vector_glb_preview._GLTF_UINT16_COMPONENT_TYPE,
                "normalized": True,
                "count": int(len(positions)),
                "bufferView": 1,
                "type": "VEC3",
                "min": [0, 0, 0],
                "max": [10, 0, 0],
            },
            2: {
                "componentType": vector_glb_preview._GLTF_FLOAT_COMPONENT_TYPE,
                "count": int(len(normals)),
                "bufferView": 2,
                "type": "VEC3",
            },
        },
        "meshes": [
            {
                "primitives": [
                    {
                        "indices": 0,
                        "attributes": {"POSITION": 1, "NORMAL": 2},
                        "mode": 4,
                    }
                ]
            }
        ],
    }

    vector_glb_preview._sort_quantized_position_buffers_for_gzip(buffer_items, tree)

    sorted_normals = np.frombuffer(buffer_items[2], dtype="<f4").reshape((-1, 3))
    np.testing.assert_array_equal(
        sorted_normals,
        np.asarray(
            [
                [0.0, 1.0, 0.0],
                [0.0, 0.0, 1.0],
                [1.0, 0.0, 0.0],
            ],
            dtype=np.float32,
        ),
    )


def test_v2_uint16_mesh_split_keeps_shared_vertex_chunks_compact() -> None:
    vertex_count = 70_000
    vertices = np.column_stack(
        [
            np.arange(vertex_count, dtype=np.float64),
            np.zeros(vertex_count, dtype=np.float64),
            np.zeros(vertex_count, dtype=np.float64),
        ]
    )
    fan_indices = np.arange(1, vertex_count - 1, dtype=np.int64)
    faces = np.column_stack(
        [
            np.zeros(len(fan_indices), dtype=np.int64),
            fan_indices,
            fan_indices + 1,
        ]
    )
    source_mesh = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)

    chunks = vector_glb_preview._split_mesh_for_uint16_indices(source_mesh)

    assert len(chunks) == 2
    assert sum(len(chunk.faces) for chunk in chunks) == len(faces)
    assert all(len(chunk.vertices) <= 65_536 for chunk in chunks)


def test_v2_uint16_pack_avoids_split_copy_for_small_meshes(monkeypatch) -> None:
    monkeypatch.setattr(
        vector_glb_preview,
        "_split_mesh_for_uint16_indices",
        lambda _mesh, *, max_vertices=65_536: pytest.fail(
            "small meshes should pack without split-copy"
        ),
    )

    first = _box_mesh(0.0, 0.08)
    second = _box_mesh(0.08, 0.16)

    chunks = vector_glb_preview._pack_meshes_for_uint16_indices([first, second])

    assert len(chunks) == 1
    assert len(chunks[0].vertices) == len(first.vertices) + len(second.vertices)
    assert len(chunks[0].faces) == len(first.faces) + len(second.faces)
    np.testing.assert_allclose(
        chunks[0].bounds,
        np.vstack(
            [
                np.minimum(first.bounds[0], second.bounds[0]),
                np.maximum(first.bounds[1], second.bounds[1]),
            ]
        ),
    )


def test_v2_material_assignment_reuses_mesh_without_geometry_copy() -> None:
    source_mesh = _box_mesh()

    result = vector_glb_preview._mesh_with_material_rgba(
        source_mesh,
        (255, 0, 0, 255),
        material_name="red_material",
    )

    assert result is source_mesh
    assert result.visual.material.name == "red_material"
    assert result.visual.material.baseColorFactor.tolist() == [255, 0, 0, 255]


def test_v2_vector_mesh_generation_skips_temporary_face_colors(monkeypatch) -> None:
    captured_assign_face_colors: list[bool] = []
    captured_chunk_sizes: list[int | None] = []

    def fake_build_color_extruded_mesh_v2(
        *,
        mask,
        height,
        total_layers,
        rgba,
        assign_face_colors=True,
        component_compose_chunk_size=None,
    ):
        del mask, height, total_layers, rgba
        captured_assign_face_colors.append(assign_face_colors)
        captured_chunk_sizes.append(component_compose_chunk_size)
        return _box_mesh()

    monkeypatch.setattr(
        vector_glb_preview,
        "_build_color_extruded_mesh_v2",
        fake_build_color_extruded_mesh_v2,
    )

    mesh = vector_glb_preview._mesh_from_extrusion_v2(
        vector_glb_preview.VectorPreviewExtrusion(
            footprint=box(0, 0, 1, 1),
            z_min=0.0,
            z_max=0.16,
        ),
        rgba=(255, 0, 0, 255),
        pixels_per_mm=4.0,
    )

    assert mesh is not None
    assert captured_assign_face_colors == [False]
    assert captured_chunk_sizes == [vector_glb_preview._V2_VECTOR_COMPONENT_COMPOSE_CHUNK_SIZE]


def test_v2_exporter_preserves_subpixel_thin_footprint(tmp_path: Path) -> None:
    part = vector_glb_preview.VectorPreviewPart(
        source_name="White",
        export_name="color_ffffff",
        role="color",
        rgba=(255, 255, 255, 255),
        is_recolorable=True,
        extrusions=(
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(0.0, 0.0, 0.4090640439188539, 0.03940056407232227),
                z_min=0.16,
                z_max=0.24,
            ),
        ),
    )

    out_path = tmp_path / "thin.glb"
    result = vector_glb_preview.export_vector_glb_preview_v2(
        [part],
        output_path=str(out_path),
        pixels_per_mm=10.0,
    )

    assert result == str(out_path)
    assert out_path.exists()


def test_v2_exporter_batches_same_z_extrusions_before_meshing(
    monkeypatch,
    tmp_path: Path,
) -> None:
    captured: list[tuple[tuple[float, float, float, float], float, float, int]] = []

    def fake_mesh_from_extrusion(extrusion, *, rgba, pixels_per_mm):
        del rgba, pixels_per_mm
        captured.append(
            (
                vector_glb_preview._bounds_for_footprints(extrusion.footprints),
                float(extrusion.z_min),
                float(extrusion.z_max),
                len(extrusion.footprints),
            )
        )
        return _box_mesh(extrusion.z_min, extrusion.z_max)

    monkeypatch.setattr(
        vector_glb_preview,
        "_mesh_from_extrusion_v2",
        fake_mesh_from_extrusion,
    )
    part = vector_glb_preview.VectorPreviewPart(
        source_name="Red",
        export_name="color_ff0000",
        role="color",
        rgba=(255, 0, 0, 255),
        is_recolorable=True,
        extrusions=(
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(0, 0, 1, 1),
                z_min=0.0,
                z_max=0.08,
            ),
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(2, 0, 3, 1),
                z_min=0.0,
                z_max=0.08,
            ),
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(4, 0, 5, 1),
                z_min=0.08,
                z_max=0.16,
            ),
        ),
    )

    vector_glb_preview.export_vector_glb_preview_v2(
        [part],
        output_path=str(tmp_path / "batched.glb"),
    )

    assert len(captured) == 2
    assert captured[0] == ((0.0, 0.0, 3.0, 1.0), 0.0, 0.08, 2)
    assert captured[1] == ((4.0, 0.0, 5.0, 1.0), 0.08, 0.16, 1)


def test_v2_exporter_packs_batched_color_meshes_without_trimesh_concatenate(
    monkeypatch,
    tmp_path: Path,
) -> None:
    def fake_mesh_from_extrusion(extrusion, *, rgba, pixels_per_mm):
        del rgba, pixels_per_mm
        return _box_mesh(extrusion.z_min, extrusion.z_max)

    monkeypatch.setattr(
        vector_glb_preview,
        "_mesh_from_extrusion_v2",
        fake_mesh_from_extrusion,
    )
    monkeypatch.setattr(
        vector_glb_preview.trimesh.util,
        "concatenate",
        lambda _meshes: pytest.fail("V2 color export should not concatenate batched meshes"),
    )
    part = vector_glb_preview.VectorPreviewPart(
        source_name="Red",
        export_name="color_ff0000",
        role="color",
        rgba=(255, 0, 0, 255),
        is_recolorable=True,
        extrusions=(
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(0, 0, 1, 1),
                z_min=0.0,
                z_max=0.08,
            ),
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(0, 0, 1, 1),
                z_min=0.08,
                z_max=0.16,
            ),
        ),
    )

    out_path = tmp_path / "separate.glb"
    vector_glb_preview.export_vector_glb_preview_v2(
        [part],
        output_path=str(out_path),
    )

    gltf = _load_glb_json(out_path)
    color_mesh_names = [
        str(mesh["name"])
        for mesh in gltf["meshes"]
        if str(mesh["name"]).startswith("color_ff0000")
    ]
    assert color_mesh_names == ["color_ff0000"]
    color_material_indices: set[int] = set()
    for mesh in gltf["meshes"]:
        if not str(mesh["name"]).startswith("color_ff0000"):
            continue
        primitive = mesh["primitives"][0]
        assert "COLOR_0" not in primitive["attributes"]
        color_material_indices.add(primitive["material"])
        material = gltf["materials"][primitive["material"]]
        assert material["pbrMetallicRoughness"]["baseColorFactor"] == [
            1.0,
            0.0,
            0.0,
            1.0,
        ]
    assert len(color_material_indices) == 1
    mesh_index = next(
        index
        for index, mesh in enumerate(gltf["meshes"])
        if mesh["name"] == "color_ff0000"
    )
    node = next(item for item in gltf["nodes"] if item.get("mesh") == mesh_index)
    assert node["translation"] == pytest.approx([-1.0, -1.0, 0.0])
    assert node["scale"] == pytest.approx([2.0, 2.0, 0.16])


def test_v2_batch_keeps_same_z_footprints_without_union(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "core.vector_structure.disjoint_subset_union_all",
        lambda _footprints: pytest.fail("same-Z V2 batching should not call fast union"),
    )
    monkeypatch.setattr(
        vector_glb_preview,
        "unary_union",
        lambda _footprints: pytest.fail("same-Z V2 batching should not call unary_union"),
    )
    part = vector_glb_preview.VectorPreviewPart(
        source_name="Red",
        export_name="color_ff0000",
        role="color",
        rgba=(255, 0, 0, 255),
        is_recolorable=True,
        extrusions=(
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(0, 0, 1, 1),
                z_min=0.0,
                z_max=0.08,
            ),
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(2, 0, 3, 1),
                z_min=0.0,
                z_max=0.08,
            ),
        ),
    )

    batched = vector_glb_preview._batch_part_extrusions_for_v2(part)

    assert len(batched) == 1
    assert len(batched[0].footprints) == 2
    assert vector_glb_preview._bounds_for_footprints(batched[0].footprints) == (
        0.0,
        0.0,
        3.0,
        1.0,
    )


def test_v2_batched_extrusions_skip_revalidating_footprints(monkeypatch) -> None:
    part = vector_glb_preview.VectorPreviewPart(
        source_name="Red",
        export_name="color_ff0000",
        role="color",
        rgba=(255, 0, 0, 255),
        is_recolorable=True,
        extrusions=(
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(0, 0, 1, 1),
                z_min=0.0,
                z_max=0.08,
            ),
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(2, 0, 3, 1),
                z_min=0.0,
                z_max=0.08,
            ),
        ),
    )

    batched = vector_glb_preview._batch_part_extrusions_for_v2(part)

    assert len(batched) == 1
    assert getattr(batched[0], "footprints_validated", False) is True

    monkeypatch.setattr(
        vector_glb_preview,
        "_valid_geometry",
        lambda _geometry: pytest.fail("batched footprints should not be revalidated"),
    )

    mesh = vector_glb_preview._mesh_from_extrusion_v2(
        batched[0],
        rgba=(255, 0, 0, 255),
        pixels_per_mm=4.0,
    )

    assert len(mesh.vertices) > 0
    assert len(mesh.faces) > 0


def test_v2_vector_rasterizer_imports_are_cached(monkeypatch) -> None:
    import builtins as _builtins

    vector_glb_preview._get_vector_v2_rasterizer_modules.cache_clear()
    original_import = _builtins.__import__
    import_counts = {"rasterio.features": 0, "rasterio.transform": 0}

    def counted_import(name, *args, **kwargs):
        if name in import_counts:
            import_counts[name] += 1
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(_builtins, "__import__", counted_import)

    extrusion = vector_glb_preview.VectorPreviewExtrusion(
        footprint=box(0, 0, 1, 1),
        z_min=0.0,
        z_max=0.16,
    )
    first = vector_glb_preview._mesh_from_extrusion_v2(
        extrusion,
        rgba=(255, 0, 0, 255),
        pixels_per_mm=4.0,
    )
    counts_after_first = dict(import_counts)
    second = vector_glb_preview._mesh_from_extrusion_v2(
        extrusion,
        rgba=(255, 0, 0, 255),
        pixels_per_mm=4.0,
    )

    assert first is not None
    assert second is not None
    assert import_counts == counts_after_first


def test_v2_batch_preserves_overlapping_footprints_without_union(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "core.vector_structure.disjoint_subset_union_all",
        lambda _footprints: pytest.fail("same-Z V2 batching should not call fast union"),
    )
    monkeypatch.setattr(
        vector_glb_preview,
        "unary_union",
        lambda _footprints: pytest.fail("same-Z V2 batching should not call unary_union"),
    )
    part = vector_glb_preview.VectorPreviewPart(
        source_name="Red",
        export_name="color_ff0000",
        role="color",
        rgba=(255, 0, 0, 255),
        is_recolorable=True,
        extrusions=(
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(0, 0, 2, 1),
                z_min=0.0,
                z_max=0.08,
            ),
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(1, 0, 3, 1),
                z_min=0.0,
                z_max=0.08,
            ),
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=box(5, 0, 6, 1),
                z_min=0.0,
                z_max=0.08,
            ),
        ),
    )

    batched = vector_glb_preview._batch_part_extrusions_for_v2(part)

    assert len(batched) == 1
    assert len(batched[0].footprints) == 3


def test_v2_multi_footprint_mesh_matches_union_reference(
) -> None:
    footprints = (box(0, 0, 2, 1), box(1, 0, 3, 1), box(5, 0, 6, 1))
    part = vector_glb_preview.VectorPreviewPart(
        source_name="Red",
        export_name="color_ff0000",
        role="color",
        rgba=(255, 0, 0, 255),
        is_recolorable=True,
        extrusions=(
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=footprints[0],
                z_min=0.0,
                z_max=0.08,
            ),
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=footprints[1],
                z_min=0.0,
                z_max=0.08,
            ),
            vector_glb_preview.VectorPreviewExtrusion(
                footprint=footprints[2],
                z_min=0.0,
                z_max=0.08,
            ),
        ),
    )

    batched = vector_glb_preview._batch_part_extrusions_for_v2(part)

    assert len(batched) == 1
    multi_mesh = vector_glb_preview._mesh_from_extrusion_v2(
        batched[0],
        rgba=(255, 0, 0, 255),
        pixels_per_mm=8.0,
    )
    union_mesh = vector_glb_preview._mesh_from_extrusion_v2(
        vector_glb_preview.VectorPreviewExtrusion(
            footprint=unary_union(footprints),
            z_min=0.0,
            z_max=0.08,
        ),
        rgba=(255, 0, 0, 255),
        pixels_per_mm=8.0,
    )

    np.testing.assert_allclose(multi_mesh.bounds, union_mesh.bounds)
    assert len(multi_mesh.faces) == len(union_mesh.faces)
    assert len(multi_mesh.vertices) == len(union_mesh.vertices)
    assert multi_mesh.volume == pytest.approx(union_mesh.volume)


def _decode_glb_mesh_triangles(
    gltf: dict,
    bin_chunk: bytes,
    mesh_name: str,
) -> tuple[np.ndarray, np.ndarray]:
    mesh_index, mesh = next(
        (index, item)
        for index, item in enumerate(gltf["meshes"])
        if item["name"] == mesh_name
    )
    primitive = mesh["primitives"][0]
    node = next(item for item in gltf["nodes"] if item.get("mesh") == mesh_index)

    def _read_acc(acc_index: int) -> np.ndarray:
        acc = gltf["accessors"][acc_index]
        bv = gltf["bufferViews"][acc["bufferView"]]
        offset = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
        dtype = {5121: "<u1", 5123: "<u2", 5125: "<u4", 5126: "<f4"}[acc["componentType"]]
        width = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[acc["type"]]
        arr = np.frombuffer(
            bin_chunk,
            dtype=dtype,
            count=acc["count"] * width,
            offset=offset,
        )
        if width > 1:
            arr = arr.reshape((acc["count"], width))
        if acc.get("normalized") and acc["componentType"] == 5123:
            arr = arr.astype(np.float64) / vector_glb_preview._GLTF_UINT16_MAX_INDEX
        return arr

    positions = _read_acc(primitive["attributes"]["POSITION"]).astype(np.float64)
    if "scale" in node:
        positions = positions * np.asarray(node["scale"], dtype=np.float64)
    if "translation" in node:
        positions = positions + np.asarray(node["translation"], dtype=np.float64)
    indices = _read_acc(primitive["indices"]).astype(np.int64).reshape((-1, 3))
    return positions, indices


def test_v2_scene_reuse_exporter_preserves_geometry_when_meshes_share_deduplicated_index_buffer(
    tmp_path: Path,
) -> None:
    # Two slightly tilted quads whose vertices sort in opposite (x, y) order
    # yet share identical 12-triangle topology, triggering trimesh index buffer
    # deduplication during GLB export.
    quad_a = Polygon([(0.0, 0.0), (15.0, 0.0), (14.99, 15.0), (0.01, 15.0)])
    quad_b = Polygon([(20.01, 0.0), (35.0, 0.0), (34.99, 15.0), (20.0, 15.0)])
    mesh_a = trimesh.creation.extrude_polygon(quad_a, height=0.08)
    mesh_b = trimesh.creation.extrude_polygon(quad_b, height=0.08)
    assert np.array_equal(mesh_a.faces, mesh_b.faces)
    parts = [
        vector_glb_preview.VectorPreviewPart(
            source_name="Red",
            export_name="color_ed2723",
            role="color",
            rgba=(237, 39, 35, 255),
            is_recolorable=True,
            fallback_mesh=mesh_a,
        ),
        vector_glb_preview.VectorPreviewPart(
            source_name="Cyan",
            export_name="color_5bb5c0",
            role="color",
            rgba=(91, 181, 192, 255),
            is_recolorable=True,
            fallback_mesh=mesh_b,
        ),
    ]

    out_path = tmp_path / "shared_indices.glb"
    vector_glb_preview.export_vector_glb_preview_v2_scene_reuse(
        parts,
        output_path=str(out_path),
    )

    gltf, bin_chunk = _load_glb_json_and_bin(out_path)
    idx_views = [
        gltf["accessors"][mesh["primitives"][0]["indices"]]["bufferView"]
        for mesh in gltf["meshes"]
    ]
    assert len(set(idx_views)) == 1
    for name, expected_poly in (("color_ed2723", quad_a), ("color_5bb5c0", quad_b)):
        positions, faces = _decode_glb_mesh_triangles(gltf, bin_chunk, name)
        top_faces = [face for face in faces if positions[face, 2].min() > 0.04]
        assert len(top_faces) == 2
        top_union = unary_union([Polygon(positions[face, :2]) for face in top_faces])
        assert top_union.area == pytest.approx(expected_poly.area, rel=0.01)


def test_sort_quantized_positions_skips_shared_attribute_views_without_corrupting_normals() -> None:
    pos_a = np.asarray(
        [[10, 0, 0], [0, 0, 0], [5, 0, 0]],
        dtype="<u2",
    )
    pos_b = np.asarray(
        [[0, 0, 0], [5, 0, 0], [10, 0, 0]],
        dtype="<u2",
    )
    shared_normals = np.asarray(
        [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
        dtype="<f4",
    )
    idx_a = np.asarray([0, 1, 2], dtype="<u2")
    idx_b = np.asarray([0, 1, 2], dtype="<u2")
    buffer_items = {
        0: pos_a.tobytes(),
        1: pos_b.tobytes(),
        2: shared_normals.tobytes(),
        3: idx_a.tobytes(),
        4: idx_b.tobytes(),
    }
    tree = {
        "accessors": {
            0: {"componentType": 5123, "normalized": True, "type": "VEC3", "count": 3, "bufferView": 0},
            1: {"componentType": 5123, "normalized": True, "type": "VEC3", "count": 3, "bufferView": 1},
            2: {"componentType": 5126, "type": "VEC3", "count": 3, "bufferView": 2},
            3: {"componentType": 5123, "type": "SCALAR", "count": 3, "bufferView": 3},
            4: {"componentType": 5123, "type": "SCALAR", "count": 3, "bufferView": 4},
        },
        "meshes": [
            {"primitives": [{"attributes": {"POSITION": 0, "NORMAL": 2}, "indices": 3, "mode": 4}]},
            {"primitives": [{"attributes": {"POSITION": 1, "NORMAL": 2}, "indices": 4, "mode": 4}]},
        ],
    }

    vector_glb_preview._sort_quantized_position_buffers_for_gzip(buffer_items, tree)

    out_pos_a = np.frombuffer(buffer_items[0], dtype="<u2").reshape((3, 3))
    out_pos_b = np.frombuffer(buffer_items[1], dtype="<u2").reshape((3, 3))
    out_normals = np.frombuffer(buffer_items[2], dtype="<f4").reshape((3, 3))
    out_idx_a = np.frombuffer(buffer_items[3], dtype="<u2")
    out_idx_b = np.frombuffer(buffer_items[4], dtype="<u2")
    np.testing.assert_array_equal(out_pos_a[out_idx_a], pos_a[idx_a])
    np.testing.assert_array_equal(out_normals[out_idx_a], shared_normals[idx_a])
    np.testing.assert_array_equal(out_pos_b[out_idx_b], pos_b[idx_b])
    np.testing.assert_array_equal(out_normals[out_idx_b], shared_normals[idx_b])


def test_quantize_v2_positions_skips_position_buffer_shared_across_distinct_meshes() -> None:
    positions = np.asarray(
        [[1.0, 2.0, 0.0], [11.0, 2.0, 0.0], [1.0, 12.0, 0.0]],
        dtype="<f4",
    )
    buffer_items = {0: positions.tobytes()}
    tree = {
        "accessors": {
            0: {"componentType": 5126, "type": "VEC3", "count": 3, "bufferView": 0},
        },
        "meshes": [
            {"name": "color_a", "primitives": [{"attributes": {"POSITION": 0}, "mode": 4}]},
            {"name": "color_b", "primitives": [{"attributes": {"POSITION": 0}, "mode": 4}]},
        ],
        "nodes": [
            {"mesh": 0},
            {"mesh": 1},
        ],
    }

    vector_glb_preview._quantize_v2_position_buffers_to_uint16(buffer_items, tree)

    assert tree["accessors"][0]["componentType"] == 5126
    assert "translation" not in tree["nodes"][0]
    assert "translation" not in tree["nodes"][1]
    np.testing.assert_array_equal(
        np.frombuffer(buffer_items[0], dtype="<f4").reshape((3, 3)),
        positions,
    )


def test_sort_quantized_positions_skips_shared_index_views_without_corrupting_triangles() -> None:
    pos_a = np.asarray(
        [[0, 0, 0], [10, 65535, 0], [65535, 65535, 0], [65535, 0, 0]],
        dtype="<u2",
    )
    pos_b = np.asarray(
        [[10, 0, 0], [0, 65535, 0], [65535, 65535, 0], [65535, 0, 0]],
        dtype="<u2",
    )
    shared_indices = np.asarray([0, 2, 1, 0, 3, 2], dtype="<u2")
    buffer_items = {
        0: pos_a.tobytes(),
        1: pos_b.tobytes(),
        2: shared_indices.tobytes(),
    }
    tree = {
        "accessors": {
            0: {"componentType": 5123, "normalized": True, "type": "VEC3", "count": 4, "bufferView": 0},
            1: {"componentType": 5123, "normalized": True, "type": "VEC3", "count": 4, "bufferView": 1},
            2: {"componentType": 5123, "type": "SCALAR", "count": 6, "bufferView": 2},
        },
        "meshes": [
            {"primitives": [{"attributes": {"POSITION": 0}, "indices": 2, "mode": 4}]},
            {"primitives": [{"attributes": {"POSITION": 1}, "indices": 2, "mode": 4}]},
        ],
    }

    expected_a = pos_a[shared_indices.reshape((-1, 3))].copy()
    expected_b = pos_b[shared_indices.reshape((-1, 3))].copy()

    vector_glb_preview._sort_quantized_position_buffers_for_gzip(buffer_items, tree)

    out_a = np.frombuffer(buffer_items[0], dtype="<u2").reshape((4, 3))
    out_b = np.frombuffer(buffer_items[1], dtype="<u2").reshape((4, 3))
    out_idx = np.frombuffer(buffer_items[2], dtype="<u2").reshape((-1, 3))
    np.testing.assert_array_equal(out_a[out_idx], expected_a)
    np.testing.assert_array_equal(out_b[out_idx], expected_b)


def test_sort_quantized_positions_handles_uint8_indices_and_preserves_triangles() -> None:
    positions = np.asarray(
        [[65535, 0, 0], [0, 65535, 0], [0, 0, 0], [65535, 65535, 0]],
        dtype="<u2",
    )
    indices = np.asarray([2, 0, 3, 2, 3, 1], dtype="<u1")
    buffer_items = {0: positions.tobytes(), 1: indices.tobytes()}
    tree = {
        "accessors": {
            0: {"componentType": 5123, "normalized": True, "type": "VEC3", "count": 4, "bufferView": 0},
            1: {"componentType": 5121, "type": "SCALAR", "count": 6, "bufferView": 1},
        },
        "meshes": [
            {"primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "mode": 4}]},
        ],
    }
    expected = positions[indices.reshape((-1, 3))].copy()

    vector_glb_preview._sort_quantized_position_buffers_for_gzip(buffer_items, tree)

    out_pos = np.frombuffer(buffer_items[0], dtype="<u2").reshape((4, 3))
    out_idx = np.frombuffer(buffer_items[1], dtype="<u1").reshape((-1, 3))
    np.testing.assert_array_equal(out_pos[out_idx], expected)
