"""Focused unit tests for authoritative stack extraction."""

from __future__ import annotations

import math
import re

import numpy as np
import pytest

from core.stack_result import (
    ENTRY_ID_PREFIX,
    MAX_STACK_ENTRIES,
    TRANSPARENT_PIXEL_INDEX,
    StackRecipeEntry,
    StackResultCapacityError,
    StackResultError,
    StackResultInputError,
    cie_lab_to_lch,
    entry_fingerprint,
    extract_unique_stack_entries,
    rgb_to_hex,
    srgb_to_cie_lab,
)


def _quadrant_arrays() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return a 2x2 grid of equal-size quadrants with four distinct stacks."""

    rgb = np.zeros((4, 4, 3), dtype=np.uint8)
    mask = np.ones((4, 4), dtype=bool)
    matrix = np.zeros((4, 4, 3), dtype=np.int32)

    rgb[0:2, 0:2] = (10, 20, 30)
    matrix[0:2, 0:2] = (1, 2, 0)
    rgb[0:2, 2:4] = (40, 50, 60)
    matrix[0:2, 2:4] = (2, 1, 0)
    rgb[2:4, 0:2] = (70, 80, 90)
    matrix[2:4, 0:2] = (3, 3, 0)
    rgb[2:4, 2:4] = (100, 110, 120)
    matrix[2:4, 2:4] = (0, 0, 0)
    return rgb, mask, matrix


def test_same_rgb_with_different_recipes_stays_two_entries() -> None:
    """The unique key is (RGB, Top2Bottom stack), not RGB alone."""

    rgb = np.zeros((2, 2, 3), dtype=np.uint8)
    rgb[...] = (12, 34, 56)
    mask = np.ones((2, 2), dtype=bool)
    matrix = np.zeros((2, 2, 2), dtype=np.int32)
    matrix[0, :] = (1, 0)
    matrix[1, :] = (3, 2)

    extraction = extract_unique_stack_entries(rgb, mask, matrix)

    assert len(extraction.entries) == 2
    recipes = {
        entry.layer_stack_top_to_bottom for entry in extraction.entries
    }
    assert recipes == {(1, 0), (3, 2)}
    assert {entry.matched_rgb for entry in extraction.entries} == {(12, 34, 56)}
    assert {entry.pixel_count for entry in extraction.entries} == {2}
    assert sum(entry.pixel_count for entry in extraction.entries) == 4


def test_dynamic_layer_air_slots_and_top_slot_are_preserved() -> None:
    rgb = np.zeros((1, 2, 3), dtype=np.uint8)
    rgb[0, 0] = (10, 10, 10)
    rgb[0, 1] = (10, 10, 10)
    mask = np.ones((1, 2), dtype=bool)
    matrix = np.zeros((1, 2, 4), dtype=np.int32)
    matrix[0, 0] = (-1, 2, 2, 1)
    matrix[0, 1] = (-1, 2, 2, 1)

    extraction = extract_unique_stack_entries(rgb, mask, matrix)
    entry = extraction.entries[0]

    assert entry.layer_stack_top_to_bottom == (-1, 2, 2, 1)
    assert entry.effective_layer_count == 3
    assert entry.top_filament_slot_id == 2
    assert entry.dominant_filament_slot_id == 2


def test_bbox_representative_and_area_ratio() -> None:
    rgb = np.zeros((5, 5, 3), dtype=np.uint8)
    mask = np.zeros((5, 5), dtype=bool)
    matrix = np.zeros((5, 5, 1), dtype=np.int32)
    # A plus-shaped blob of one entry.
    coords = [(1, 2), (2, 1), (2, 2), (2, 3), (3, 2)]
    for y, x in coords:
        mask[y, x] = True
        rgb[y, x] = (200, 10, 20)
        matrix[y, x] = (1,)

    extraction = extract_unique_stack_entries(rgb, mask, matrix)
    entry = extraction.entries[0]

    assert entry.pixel_count == 5
    assert entry.bbox_px == (1, 1, 3, 3)
    assert entry.representative_pixel_px == (2, 1)
    assert math.isclose(entry.area_ratio, 1.0)
    assert extraction.solid_pixel_count == 5


def test_pixel_ownership_map_uses_transparent_sentinel() -> None:
    rgb = np.zeros((3, 3, 3), dtype=np.uint8)
    mask = np.zeros((3, 3), dtype=bool)
    mask[1, 1] = True
    rgb[1, 1] = (1, 2, 3)
    matrix = np.zeros((3, 3, 1), dtype=np.int32)
    matrix[1, 1] = (4,)

    extraction = extract_unique_stack_entries(rgb, mask, matrix)

    assert extraction.pixel_index_map.shape == (3, 3)
    assert extraction.pixel_index_map.dtype == np.uint16
    assert extraction.pixel_index_map[1, 1] == 0
    assert extraction.pixel_index_map[0, 0] == TRANSPARENT_PIXEL_INDEX
    assert extraction.pixel_index_map[2, 2] == TRANSPARENT_PIXEL_INDEX


def test_virtual_material_detection_uses_palette_length() -> None:
    rgb = np.zeros((1, 1, 3), dtype=np.uint8)
    rgb[0, 0] = (5, 5, 5)
    mask = np.ones((1, 1), dtype=bool)
    matrix = np.zeros((1, 1, 3), dtype=np.int32)
    matrix[0, 0] = (4, 1, 0)

    extraction = extract_unique_stack_entries(
        rgb, mask, matrix, native_palette_length=4
    )

    assert extraction.entries[0].has_virtual_material is True


def test_virtual_material_detection_uses_slot_ids_without_palette() -> None:
    rgb = np.zeros((1, 1, 3), dtype=np.uint8)
    rgb[0, 0] = (5, 5, 5)
    mask = np.ones((1, 1), dtype=bool)
    matrix = np.zeros((1, 1, 2), dtype=np.int32)
    matrix[0, 0] = (7, 1)

    extraction = extract_unique_stack_entries(
        rgb, mask, matrix, virtual_slot_ids={7}
    )

    assert extraction.entries[0].has_virtual_material is True


def test_override_masks_mark_matching_entries() -> None:
    rgb = np.zeros((1, 2, 3), dtype=np.uint8)
    rgb[0, 0] = (1, 1, 1)
    rgb[0, 1] = (2, 2, 2)
    mask = np.ones((1, 2), dtype=bool)
    matrix = np.zeros((1, 2, 1), dtype=np.int32)
    matrix[0, 0] = (1,)
    matrix[0, 1] = (2,)
    override = np.array([[True, False]])

    extraction = extract_unique_stack_entries(
        rgb, mask, matrix, override_masks=[override]
    )

    overridden = {
        entry.matched_rgb: entry.has_region_override
        for entry in extraction.entries
    }
    assert overridden == {(1, 1, 1): True, (2, 2, 2): False}


def test_override_mask_shape_mismatch_is_rejected() -> None:
    rgb = np.zeros((1, 2, 3), dtype=np.uint8)
    mask = np.ones((1, 2), dtype=bool)
    matrix = np.zeros((1, 2, 1), dtype=np.int32)

    with pytest.raises(StackResultInputError):
        extract_unique_stack_entries(
            rgb, mask, matrix, override_masks=[np.ones((2, 2), dtype=bool)]
        )


def test_entry_ids_are_deterministic_sha256_prefixes() -> None:
    first = entry_fingerprint((10, 20, 30), (1, 2, 0))
    second = entry_fingerprint((10, 20, 30), (1, 2, 0))
    other = entry_fingerprint((10, 20, 30), (1, 2, 1))

    assert first == second
    assert first != other
    assert re.fullmatch(r"e_[0-9a-f]{16}", first)
    assert first.startswith(ENTRY_ID_PREFIX)


def test_cie_conversion_reference_values() -> None:
    assert srgb_to_cie_lab((255, 255, 255))[0] == pytest.approx(100.0, abs=1e-3)
    assert srgb_to_cie_lab((0, 0, 0))[0] == pytest.approx(0.0, abs=1e-3)
    lab = srgb_to_cie_lab((255, 0, 0))
    assert lab[0] == pytest.approx(53.2408, abs=0.05)
    assert lab[1] == pytest.approx(80.0925, abs=0.05)
    assert lab[2] == pytest.approx(67.2032, abs=0.05)

    lightness, chroma, hue = cie_lab_to_lch(lab)
    assert lightness == pytest.approx(lab[0], abs=1e-6)
    assert chroma == pytest.approx(math.hypot(lab[1], lab[2]), abs=1e-6)
    assert 0.0 <= hue < 360.0


def test_rgb_to_hex_is_uppercase() -> None:
    assert rgb_to_hex((10, 11, 12)) == "#0A0B0C"


def test_extraction_rejects_empty_and_mismatched_arrays() -> None:
    empty = np.zeros((2, 2, 3), dtype=np.uint8)
    mask = np.zeros((2, 2), dtype=bool)
    matrix = np.zeros((2, 2, 1), dtype=np.int32)
    with pytest.raises(StackResultInputError):
        extract_unique_stack_entries(empty, mask, matrix)

    rgb = np.zeros((2, 2, 3), dtype=np.uint8)
    bad_mask = np.ones((3, 2), dtype=bool)
    with pytest.raises(StackResultInputError):
        extract_unique_stack_entries(rgb, bad_mask, matrix)


def test_extraction_rejects_non_integer_material_matrix() -> None:
    rgb = np.zeros((2, 2, 3), dtype=np.uint8)
    mask = np.ones((2, 2), dtype=bool)
    matrix = np.zeros((2, 2, 1), dtype=np.float32)

    with pytest.raises(StackResultInputError):
        extract_unique_stack_entries(rgb, mask, matrix)


def test_capacity_error_reports_contract_code() -> None:
    error = StackResultCapacityError("too many entries")

    assert error.error_type == "stack-result-capacity-exceeded"
    assert isinstance(error, StackResultError)


def test_entry_dataclass_projection_matches_contract_keys() -> None:
    rgb, mask, matrix = _quadrant_arrays()
    entry = extract_unique_stack_entries(rgb, mask, matrix).entries[0]

    payload = entry.as_dict()
    assert set(payload) == {
        "entryIndex",
        "entryId",
        "matchedHex",
        "matchedRgb",
        "cieLab",
        "cieLch",
        "layerStackTopToBottom",
        "effectiveLayerCount",
        "topFilamentSlotId",
        "dominantFilamentSlotId",
        "hasRegionOverride",
        "hasVirtualMaterial",
        "pixelCount",
        "areaRatio",
        "bboxPx",
        "representativePixelPx",
    }
    assert isinstance(entry, StackRecipeEntry)
    assert MAX_STACK_ENTRIES == 65534
