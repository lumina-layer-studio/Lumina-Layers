"""Exact plate layer boundaries shared by geometry and native export."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from numbers import Integral
from collections.abc import Sequence

import numpy as np

from core.errors import CoreValidationError


class PlateZPlanError(CoreValidationError, ValueError):
    """Raised when an explicit physical plate Z plan is invalid or conflicts with model parameters."""

    def __init__(self, detail: str) -> None:
        CoreValidationError.__init__(self, detail)
        self.error_type = "plate_z_plan_error"



def validate_plate_z_boundaries(boundaries_um: Sequence[int]) -> tuple[int, ...]:
    """Accept integer micrometres without truncation or implicit quantization."""
    try:
        values = tuple(boundaries_um)
    except TypeError as exc:
        raise PlateZPlanError("Plate Z boundaries must be a sequence of integer micrometres.") from exc
    if len(values) < 2 or any(
        isinstance(value, bool) or not isinstance(value, Integral)
        or value < 0 or value > 2**53 - 1 for value in values
    ):
        raise PlateZPlanError("Plate Z boundaries must contain at least two safe integer micrometre values.")
    edges = tuple(int(value) for value in values)
    if edges[0] != 0 or any(right <= left for left, right in zip(edges, edges[1:])):
        raise PlateZPlanError("Plate Z boundaries must start at zero and strictly increase.")
    # Contact normalization can produce half-layer vertices. Audit these in
    # the final millimetre float32 domain, not only in the integer um domain.
    doubled = np.empty(2 * len(edges) - 1, dtype=np.int64)
    doubled[::2] = np.asarray(edges, dtype=np.int64) * 2
    doubled[1::2] = np.asarray(edges[:-1], dtype=np.int64) + np.asarray(edges[1:], dtype=np.int64)
    physical = (doubled.astype(np.float64) / 2000).astype(np.float32)
    if np.any(physical[1:] <= physical[:-1]):
        raise PlateZPlanError("Plate Z boundaries cause a float32 collision in physical millimetres.")
    return edges


def _positive_um(value: float, name: str) -> int:
    try:
        micrometres = Decimal(str(value)) * 1000
        if not micrometres.is_finite() or micrometres <= 0 or micrometres != micrometres.to_integral_value():
            raise ValueError
        return int(micrometres)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise PlateZPlanError(f"{name} must be positive and exactly representable in micrometres.") from exc


def resolve_plate_optical_height(requested_mm: float | None, calibrated_mm: float | None) -> float:
    """An explicit plan cannot change the calibration's optical thickness."""
    value = requested_mm if requested_mm is not None else (calibrated_mm if calibrated_mm is not None else 0.08)
    requested_um = _positive_um(value, "Optical layer height")
    if calibrated_mm is not None and requested_um != _positive_um(calibrated_mm, "Calibrated layer height"):
        raise PlateZPlanError("Optical layer height conflicts with the LUT calibration.")
    return requested_um / 1000


@dataclass(frozen=True)
class FlatPlateZPlan:
    boundaries_um: tuple[int, ...]
    backing_start: int
    backing_end: int
    optical_layers: int
    optical_layer_height_um: int
    face: str

    @property
    def backing_layer_count(self) -> int:
        return self.backing_end - self.backing_start

    @property
    def backing_height_mm(self) -> float:
        return (self.boundaries_um[self.backing_end] - self.boundaries_um[self.backing_start]) / 1000

    @property
    def color_height_mm(self) -> float:
        return self.optical_layers * self.optical_layer_height_um / 1000


def resolve_flat_plate_z_plan(
    boundaries_um: Sequence[int], *, optical_layers: int,
    optical_layer_height_mm: float, backing_thickness_mm: float, face: str,
) -> FlatPlateZPlan:
    """Bind recipe layers and backing to an already confirmed physical plan.

    Recipes keep their calibrated optical layer height. Only backing intervals
    can have different heights; their exact sum must equal the requested board.
    """
    edges = validate_plate_z_boundaries(boundaries_um)
    if isinstance(optical_layers, bool) or not isinstance(optical_layers, Integral) or optical_layers < 1:
        raise PlateZPlanError("Optical layer count must be a positive integer.")
    if face not in {"up", "down", "double"}:
        raise PlateZPlanError("Plate face must be up, down or double.")
    color_height = _positive_um(optical_layer_height_mm, "Optical layer height")
    backing_height = _positive_um(backing_thickness_mm, "Backing thickness")
    count = len(edges) - 1
    backing_start = 0 if face == "up" else int(optical_layers)
    backing_end = count if face == "down" else count - int(optical_layers)
    if backing_start >= backing_end:
        raise PlateZPlanError("Plate Z plan has insufficient layers for the recipe and backing.")
    if edges[backing_end] - edges[backing_start] != backing_height:
        raise PlateZPlanError("Backing thickness does not match the plate Z boundaries; adjust the plan or thickness.")
    for index in (*range(backing_start), *range(backing_end, count)):
        if edges[index + 1] - edges[index] != color_height:
            raise PlateZPlanError(f"Optical layer {index + 1} conflicts with the calibrated recipe layer height.")
    return FlatPlateZPlan(edges, backing_start, backing_end, int(optical_layers), color_height, face)


def plate_z_process_settings(boundaries_um: Sequence[int]) -> dict[str, str]:
    edges = validate_plate_z_boundaries(boundaries_um)
    heights = [right - left for left, right in zip(edges, edges[1:])]
    return {"layer_height": f"{min(heights) / 1000:g}", "initial_layer_height": f"{heights[0] / 1000:g}"}


def plate_z_layer_ranges(
    boundaries_um: Sequence[int], *, min_layer_height_mm: float | None = None,
    max_layer_height_mm: float | None = None, object_id: int = 1,
) -> dict:
    """Supply public FatCat range inputs; never modify a completed ZIP."""
    edges = validate_plate_z_boundaries(boundaries_um)
    ranges: list[dict] = []
    for left, right in zip(edges, edges[1:]):
        height_mm = (right - left) / 1000
        if min_layer_height_mm is not None and height_mm < min_layer_height_mm - 1e-9:
            raise PlateZPlanError("Plate Z layer height is below the selected device minimum.")
        if max_layer_height_mm is not None and height_mm > max_layer_height_mm + 1e-9:
            raise PlateZPlanError("Plate Z layer height exceeds the selected device maximum.")
        if ranges and ranges[-1]["layer_height_mm"] == height_mm:
            ranges[-1]["max_z"] = right / 1000
        else:
            ranges.append({"min_z": left / 1000, "max_z": right / 1000,
                           "layer_height_mm": height_mm, "use_default_extruder": True})
    return {"model_index": object_id, "ranges": ranges}
