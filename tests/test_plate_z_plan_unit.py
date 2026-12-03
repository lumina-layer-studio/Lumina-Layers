"""The plate contract describes physical intervals, not rounded layer counts."""

from dataclasses import FrozenInstanceError

import numpy as np
import pytest

from core.plate_z_plan import resolve_flat_plate_z_plan, validate_plate_z_boundaries


@pytest.mark.parametrize(
    ("face", "boundaries", "backing_start", "backing_end"),
    [
        ("down", [0, 80, 160, 360, 560, 760], 2, 5),
        ("up", [0, 200, 400, 600, 680, 760], 0, 3),
        ("double", [0, 80, 160, 360, 560, 760, 840, 920], 2, 5),
    ],
)
def test_flat_plan_preserves_color_and_backing_physical_intervals(
    face: str, boundaries: list[int], backing_start: int, backing_end: int,
) -> None:
    plan = resolve_flat_plate_z_plan(
        boundaries, optical_layers=2, optical_layer_height_mm=0.08,
        backing_thickness_mm=0.60, face=face,
    )

    assert plan.boundaries_um == tuple(boundaries)
    assert plan.backing_start == backing_start
    assert plan.backing_end == backing_end
    assert plan.backing_layer_count == 3
    assert plan.color_height_mm == pytest.approx(0.16)
    assert plan.backing_height_mm == pytest.approx(0.60)
    with pytest.raises(FrozenInstanceError):
        plan.backing_layer_count = 8


def test_boundary_validation_accepts_numpy_integers_and_returns_independent_tuple() -> None:
    source = np.array([0, 80, 160, 360], dtype=np.int64)
    actual = validate_plate_z_boundaries(source)
    source[1] = 70
    assert actual == (0, 80, 160, 360)
    assert all(type(value) is int for value in actual)


@pytest.mark.parametrize(
    "boundaries",
    [[], [0], [80, 160], [-80, 0], [0, 0], [0, 80, 40],
     [0, 80.5], [0, float("nan")], [0, float("inf")], [False, 80], [0, "80"]],
)
def test_invalid_boundaries_fail_without_coercion(boundaries) -> None:
    with pytest.raises(ValueError):
        validate_plate_z_boundaries(boundaries)


def test_integer_micrometres_must_remain_distinct_in_the_native_float32_geometry() -> None:
    with pytest.raises(ValueError, match="float32.*collision"):
        validate_plate_z_boundaries([0, 2**24, 2**24 + 1])


@pytest.mark.parametrize(
    "changes",
    [
        {"optical_layers": 1},
        {"optical_layers": 0},
        {"optical_layers": -1},
        {"optical_layers": 2.5},
        {"optical_layer_height_mm": 0.10},
        {"optical_layer_height_mm": 0.0},
        {"optical_layer_height_mm": float("nan")},
        {"backing_thickness_mm": 0.64},
        {"backing_thickness_mm": -0.60},
        {"backing_thickness_mm": float("inf")},
        {"face": "sideways"},
    ],
)
def test_incompatible_recipe_or_physical_request_is_rejected(changes: dict) -> None:
    inputs = {
        "optical_layers": 2, "optical_layer_height_mm": 0.08,
        "backing_thickness_mm": 0.60, "face": "down",
    }
    inputs.update(changes)
    with pytest.raises(ValueError):
        resolve_flat_plate_z_plan([0, 80, 160, 360, 560, 760], **inputs)


@pytest.mark.parametrize(
    "boundaries",
    [
        [0, 40, 160, 360, 560, 760],  # Same count and total, wrong optical slices.
        [0, 80, 160, 360, 560, 800],  # Requested backing must not change to 0.64.
        [0, 80, 240, 440, 640, 760],
    ],
)
def test_equal_counts_or_nearby_total_heights_do_not_make_a_legal_plan(boundaries) -> None:
    with pytest.raises(ValueError):
        resolve_flat_plate_z_plan(
            boundaries, optical_layers=2, optical_layer_height_mm=0.08,
            backing_thickness_mm=0.60, face="down",
        )
