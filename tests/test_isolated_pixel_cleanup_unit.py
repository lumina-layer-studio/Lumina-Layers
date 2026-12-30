"""Recipe-preserving, bounded cleanup and its structured logging contract."""

from __future__ import annotations

import logging

import numpy as np
import pytest
from pathlib import Path
from PIL import Image


def test_high_fidelity_cleanup_preserves_disconnected_black_and_white(tmp_path: Path) -> None:
    from config import ModelingMode
    from core.image_processing import LuminaImageProcessor

    rgba = np.zeros((5, 7, 4), dtype=np.uint8)
    rgba[1, 1] = [0, 0, 0, 255]
    rgba[3, 5] = [255, 255, 255, 255]
    path = tmp_path / "islands.png"
    Image.fromarray(rgba).save(path)
    lut = tmp_path / "gray.npy"
    np.save(lut, np.linspace(0, 255, 32, dtype=np.uint8)[:, None].repeat(3, axis=1))
    processor = LuminaImageProcessor(str(lut), "BW")
    processor.enable_cleanup = True
    result = processor.process_image(str(path), 0.7, ModelingMode.HIGH_FIDELITY, 2, smooth_sigma=0)
    visible = rgba[..., 3] != 0
    np.testing.assert_array_equal(result["matched_rgb"][visible], rgba[visible, :3])
    assert len(np.unique(result["material_matrix"][visible], axis=0)) == 2
    assert np.all(result["material_matrix"][~visible] == -1)


def test_only_visible_neighbors_detect_and_vote_for_target_ownership() -> None:
    from core.isolated_pixel_cleanup import cleanup_isolated_pixels_with_target_map

    # The center shares a stack with transparent pixels. Its only visible
    # neighbors agree on a different one, so it must adopt their whole record.
    stacks = np.zeros((3, 3, 2), dtype=np.int32)
    stacks[0, :2] = [1, 2]
    visible = np.zeros((3, 3), dtype=bool)
    visible[0, :2] = visible[1, 1] = True
    rgb = np.zeros((3, 3, 3), dtype=np.uint8)
    rgb[0, :2] = [21, 30, 49]
    target = rgb + 10
    out, recipes, targets = cleanup_isolated_pixels_with_target_map(
        stacks, rgb, target, mask=visible
    )
    for actual, source in ((out, rgb), (recipes, stacks), (targets, target)):
        np.testing.assert_array_equal(actual[1, 1], source[0, 0])
        np.testing.assert_array_equal(actual[~visible], source[~visible])


def _reference_cleanup(materials, rgb, target):
    """Compare complete recipes and choose the first neighbour in a mode tie."""
    from collections import Counter

    outputs = [array.copy() for array in (materials, rgb, target)]
    height, width = materials.shape[:2]
    for y in range(height):
        for x in range(width):
            neighbours = [
                (ny, nx)
                for ny in range(max(0, y - 1), min(height, y + 2))
                for nx in range(max(0, x - 1), min(width, x + 2))
                if (ny, nx) != (y, x)
            ]
            recipes = [tuple(materials[ny, nx]) for ny, nx in neighbours]
            if not recipes or tuple(materials[y, x]) in recipes:
                continue
            chosen = Counter(recipes).most_common(1)[0][0]
            ny, nx = neighbours[recipes.index(chosen)]
            for source, output in zip((materials, rgb, target), outputs):
                output[y, x] = source[ny, nx]
    return outputs[1], outputs[0], outputs[2]


@pytest.mark.parametrize("shape", [(1, 1), (1, 13), (13, 1), (11, 13)])
@pytest.mark.parametrize("layers", [3, 24])
def test_cleanup_matches_recipe_oracle_across_tile_edges(monkeypatch, shape, layers):
    from core import isolated_pixel_cleanup as cleanup

    monkeypatch.setattr(cleanup, "_CLEANUP_TILE_EDGE", 4)
    rng = np.random.default_rng(251113)
    palette = rng.integers(-1, 4, (5, layers), dtype=np.int32)
    # Reversed views also exercise non-contiguous material and RGB arrays.
    materials = palette[rng.integers(0, 5, shape)][:, ::-1]
    rgb = rng.integers(0, 256, (*shape, 3), dtype=np.uint8)[:, ::-1]
    target = rng.integers(0, 256, (*shape, 3), dtype=np.uint8)
    originals = [array.copy() for array in (materials, rgb, target)]
    expected = _reference_cleanup(materials, rgb, target)

    actual = cleanup.cleanup_isolated_pixels_with_target_map(materials, rgb, target)

    for got, want in zip(actual, expected):
        np.testing.assert_array_equal(got, want)
    for source, original in zip((materials, rgb, target), originals):
        np.testing.assert_array_equal(source, original)


@pytest.mark.parametrize("tile_edge", [4, 256])
def test_cross_tile_seam_pixels_are_cleaned_or_kept_like_one_grid(monkeypatch, tile_edge):
    """Seam pixels see their neighbours in the adjacent tile.

    With 4-pixel tiles, rows/columns 3|4 and 7|8 are seams. A lone pixel on
    the last row/column of a tile must still be replaced, while a 2-pixel
    bridge whose halves sit in different tiles must survive untouched.
    """
    from core import isolated_pixel_cleanup as cleanup

    monkeypatch.setattr(cleanup, "_CLEANUP_TILE_EDGE", tile_edge)
    background, lone, bridge = (
        np.array([0, 0, 0], dtype=np.int32),
        np.array([1, 2, 3], dtype=np.int32),
        np.array([3, 3, 1], dtype=np.int32),
    )
    materials = np.broadcast_to(background, (12, 12, 3)).copy()
    rgb = np.full((12, 12, 3), 10, dtype=np.uint8)
    target = np.full((12, 12, 3), 20, dtype=np.uint8)
    lone_pixels = [(3, 3), (3, 9), (7, 0), (11, 7)]  # tile-corner and edge seams
    bridge_pixels = [(10, 3), (10, 4), (7, 10), (8, 10)]  # straddle x=3|4 and y=7|8
    for y, x in lone_pixels:
        materials[y, x], rgb[y, x], target[y, x] = lone, 200, 210
    for y, x in bridge_pixels:
        materials[y, x], rgb[y, x], target[y, x] = bridge, 90, 95

    got_rgb, got_materials, got_target = cleanup.cleanup_isolated_pixels_with_target_map(
        materials, rgb, target
    )

    expected_materials = np.broadcast_to(background, materials.shape).copy()
    expected_rgb = np.full_like(rgb, 10)
    expected_target = np.full_like(target, 20)
    for y, x in bridge_pixels:
        expected_materials[y, x], expected_rgb[y, x], expected_target[y, x] = bridge, 90, 95
    np.testing.assert_array_equal(got_materials, expected_materials)
    np.testing.assert_array_equal(got_rgb, expected_rgb)
    np.testing.assert_array_equal(got_target, expected_target)
    oracle_rgb, oracle_materials, oracle_target = _reference_cleanup(materials, rgb, target)
    np.testing.assert_array_equal(got_materials, oracle_materials)
    np.testing.assert_array_equal(got_rgb, oracle_rgb)
    np.testing.assert_array_equal(got_target, oracle_target)


def test_large_uniform_image_uses_bounded_scratch_without_copying_outputs(monkeypatch):
    from core import isolated_pixel_cleanup as cleanup

    monkeypatch.setattr(cleanup, "_CLEANUP_TILE_EDGE", 8)
    encode = cleanup._encode_stacks
    seen = []

    def bounded_encode(matrix, base):
        seen.append(matrix.shape[:2])
        assert matrix.shape[0] <= 10 and matrix.shape[1] <= 10
        return encode(matrix, base)

    monkeypatch.setattr(cleanup, "_encode_stacks", bounded_encode)
    materials = np.zeros((31, 47, 10), dtype=np.int32)
    rgb = np.zeros((31, 47, 3), dtype=np.uint8)
    target = np.full_like(rgb, 19)
    got_rgb, got_materials, got_target = cleanup.cleanup_isolated_pixels_with_target_map(
        materials, rgb, target
    )

    assert len(seen) > 1
    assert got_rgb is rgb
    assert got_materials is materials
    assert got_target is target


def test_deep_recipes_do_not_collide_when_integer_encoding_overflows():
    from core import isolated_pixel_cleanup as cleanup

    materials = np.zeros((3, 3, 65), dtype=np.int32)
    materials[1, 1, 0] = 1  # Differs by 2**64 in the former base-2 encoding.
    rgb = np.zeros((3, 3, 3), dtype=np.uint8)
    rgb[1, 1] = 255
    got_rgb, got_materials = cleanup.cleanup_isolated_pixels(materials, rgb)
    assert not got_materials.any()
    assert not got_rgb.any()


def _build_minimal_inputs():
    """Build a 3x3 RGB image with a single isolated pixel surrounded by uniform color."""
    rgb_arr = np.full((3, 3, 3), 200, dtype=np.uint8)
    rgb_arr[1, 1] = (50, 50, 50)
    material_matrix = np.zeros((3, 3, 1), dtype=np.int32)
    material_matrix[1, 1, 0] = 1
    lut_rgb = np.array([[200, 200, 200], [50, 50, 50]], dtype=np.uint8)
    ref_stacks = np.array([[0], [1]], dtype=np.int32)
    return rgb_arr, material_matrix, lut_rgb, ref_stacks


def test_isolated_pixels_cleaned_omits_merged_count_when_all_merged(caplog, monkeypatch):
    """When every isolated pixel is merged, merged_count must not be present."""
    from core import isolated_pixel_cleanup

    rgb_arr, material_matrix, lut_rgb, ref_stacks = _build_minimal_inputs()
    target_logger = isolated_pixel_cleanup._log
    monkeypatch.setattr(target_logger, "propagate", False)
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.INFO, logger=target_logger.name)
    try:
        isolated_pixel_cleanup.cleanup_isolated_pixels(material_matrix, rgb_arr, lut_rgb, ref_stacks)
    finally:
        target_logger.removeHandler(caplog.handler)

    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "isolated_pixels_cleaned"
    ]
    assert len(records) == 1
    record = records[0]
    assert getattr(record, "isolated_count") >= 1
    assert getattr(record, "isolated_count") == record.__dict__.get(
        "merged_count", getattr(record, "isolated_count")
    )
    assert "merged_count" not in record.__dict__
