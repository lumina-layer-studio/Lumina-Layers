"""Physical layer heights shared by conversion, preview, and 3MF export."""

import math
from collections.abc import Mapping
from typing import NamedTuple

from config import PrinterConfig, normalize_nozzle_size
from core.color_modes import is_five_color_extended_mode


class PrintStructure(NamedTuple):
    mode: str
    face: str


def resolve_print_structure(
    structure_mode: object, color_mode: object, material_source: object,
    *, relief: bool = False, cloisonne: bool = False,
) -> PrintStructure:
    """Resolve physical structure before choosing meshes and backing protection depth."""
    mode = str(getattr(structure_mode, "value", structure_mode) or "Single-sided")
    if cloisonne or is_five_color_extended_mode(color_mode, material_source):
        return PrintStructure("单面", "up")
    if relief:
        return PrintStructure(mode, "up")
    return PrintStructure(mode, "double" if "双面" in mode or "Double" in mode else "down")


def resolve_layer_height_mm(ctx: Mapping[str, object]) -> float:
    """Prefer the effective recipe layer height, including older archive contexts."""
    values = (ctx.get("layer_height_mm"),)
    if ctx.get("material_source") == "material_archive":
        values += (ctx.get("material_layer_height_mm"),)
    for raw in values:
        try:
            height = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(height) and height > 0:
            return height
    return float(PrinterConfig.LAYER_HEIGHT)


def resolve_vector_line_width_mm(nozzle_size: object) -> str:
    normalized = normalize_nozzle_size(nozzle_size) or "0.4"
    try:
        nozzle_mm = float(normalized)
    except (TypeError, ValueError):
        nozzle_mm = 0.4
    line_width = 0.22 if nozzle_mm <= 0.25 else 0.42
    return f"{line_width:.2f}"


def resolve_surface_display_layer_height_mm(
    converter_params: Mapping[str, object],
    *,
    actual_layer_heights_mm: object = None,
) -> float:
    """Resolve the uniform slicer layer height for a surface display stack.

    解析模型覆面展示层栈当前使用的统一切片层高。
    """

    raw_schedule = actual_layer_heights_mm
    if raw_schedule is None:
        raw_schedule = converter_params.get("display_layer_heights_mm")
    if raw_schedule is not None:
        try:
            schedule = tuple(float(value) for value in raw_schedule)
        except (TypeError, ValueError) as exc:
            raise ValueError("Model-surface display layer heights are invalid.") from exc
        if not schedule or any(
            not math.isfinite(value) or value <= 0.0 for value in schedule
        ):
            raise ValueError(
                "Model-surface display layer heights must be positive and finite."
            )
        if any(abs(value - schedule[0]) > 1e-9 for value in schedule[1:]):
            raise ValueError(
                "Model-surface non-uniform display layer heights require "
                "slicer range metadata support."
            )
        return schedule[0]

    material_source = str(converter_params.get("material_source") or "lut")
    raw_height = converter_params.get("layer_height_mm")
    if material_source == "material_archive":
        archive_height = converter_params.get("material_layer_height_mm")
        if archive_height is not None:
            raw_height = archive_height
    if raw_height is None:
        raw_height = PrinterConfig.LAYER_HEIGHT
    try:
        height_mm = float(raw_height)
    except (TypeError, ValueError) as exc:
        raise ValueError("Model-surface display layer height must be a number.") from exc
    if not math.isfinite(height_mm) or height_mm <= 0.0:
        raise ValueError("Model-surface display layer height must be positive and finite.")
    return height_mm


def resolve_coating_height_mm(value: object) -> float:
    """Snap the physical film to the 0.02 mm grid, independent of the recipe."""
    try:
        height = float(value)
    except (TypeError, ValueError):
        height = float(PrinterConfig.LAYER_HEIGHT)
    if not math.isfinite(height) or height <= 0:
        height = float(PrinterConfig.LAYER_HEIGHT)
    ticks = math.floor(min(0.12, max(0.04, height)) * 50 + 0.5)
    return ticks / 50
