"""Physical layer heights shared by conversion, preview, and 3MF export."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple

from core.backing_infill import (
    normalize_backing_infill_density_percent,
    resolve_effective_backing_infill_density_percent,
)

from config import PrinterConfig, normalize_nozzle_size
from core.color_modes import is_five_color_extended_mode


FRIDGE_MAGNET_SHELL_THICKNESS_MM = 0.4


class PrintStructure(NamedTuple):
    mode: str
    face: str


def resolve_print_structure(
    structure_mode: object, color_mode: object, material_source: object,
    *, relief: bool = False, cloisonne: bool = False, fridge_magnet: bool = False,
) -> PrintStructure:
    """Resolve physical structure before choosing meshes and backing protection depth."""
    mode = str(getattr(structure_mode, "value", structure_mode) or "Single-sided")
    if fridge_magnet:
        mode = "Single-sided"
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


def magnet_layer_counts(thickness_mm: float, layer_height_mm: float) -> tuple[int, int]:
    """Round the protective shell and cavity up to whole physical layers."""
    shell = max(1, math.ceil(FRIDGE_MAGNET_SHELL_THICKNESS_MM / layer_height_mm - 1e-9))
    cavity = max(1, math.ceil(thickness_mm / layer_height_mm - 1e-9))
    return shell, cavity


def minimum_magnet_backing_mm(
    fridge_magnets: Sequence[Mapping[str, Any]] | None,
    *,
    layer_height_mm: float = PrinterConfig.LAYER_HEIGHT,
) -> float:
    """Return the minimum backing thickness required after layer quantization."""
    if not fridge_magnets:
        return 0.0

    required_layers = 0
    for magnet in fridge_magnets:
        thickness_mm = float(magnet.get("thickness_mm") or 0.0)
        if thickness_mm <= 0:
            continue
        shell_layers, cavity_layers = magnet_layer_counts(thickness_mm, layer_height_mm)
        required_layers = max(required_layers, shell_layers + cavity_layers)

    return round(required_layers * layer_height_mm, 10)


@dataclass(frozen=True)
class BackingProcess:
    requested_density: int
    density: int
    layer_modifier: bool

    @classmethod
    def resolve(cls, density: object, base_height_mm: float, face: str, *,
                relief: bool, layer_modifier: bool) -> "BackingProcess":
        requested = normalize_backing_infill_density_percent(density)
        if relief and requested < 100:
            raise ValueError("Sparse backing infill is not supported for variable-height relief exports.")
        effective = resolve_effective_backing_infill_density_percent(
            requested, base_height_mm=base_height_mm, face=face,
        )
        return cls(requested, effective, layer_modifier and not relief)


@dataclass(frozen=True)
class ExportPlan:
    layer_height_mm: float
    structure: PrintStructure
    five_color: bool
    spacer_thickness_mm: float
    base_height_mm: float
    color_height_mm: float
    coating_height_mm: float
    relief: bool
    surface: bool
    split_backing: bool
    backing: BackingProcess

    @property
    def mirror_single_sided(self) -> bool:
        return self.structure.face == "down" and ("Single" in self.structure.mode or "单面" in self.structure.mode)

    def layer_settings(self, *, vector_line_width: str | None = None) -> dict[str, str]:
        height = f"{self.layer_height_mm:g}"
        settings = {"layer_height": height}
        if not self.surface:
            settings["initial_layer_height"] = height
            if vector_line_width is not None:
                settings.update(line_width=vector_line_width, initial_layer_line_width=vector_line_width)
        return settings

    def mesh_metadata(self) -> dict[str, object]:
        return {
            "bambu_base_height_mm": self.base_height_mm, "bambu_color_height_mm": self.color_height_mm,
            "bambu_face_orientation": self.structure.face,
            "enable_base_layer_height_modifier": self.backing.layer_modifier,
        }


def resolve_export_plan(params: Mapping[str, Any]) -> ExportPlan:
    """Project request facts or measured mesh heights onto the same slicer settings."""
    surface = bool(params.get("surface_overlay_enabled") or params.get("surface_model_file_id"))
    layer = resolve_surface_display_layer_height_mm(params) if surface else resolve_layer_height_mm(params)
    source = "material_archive" if params.get("lut_name") == "__material_archive__" else params.get("material_source")
    five_color = is_five_color_extended_mode(params.get("color_mode"), source)
    cloisonne = bool(params.get("enable_cloisonne"))
    relief = bool(params.get("enable_relief") and not (surface or five_color or cloisonne))
    structure = resolve_print_structure(
        params.get("structure_mode"), params.get("color_mode"), source, relief=relief, cloisonne=cloisonne,
        fridge_magnet=bool(params.get("enable_fridge_magnet")),
    )
    face = params.get("bambu_face_orientation")
    if face in {"down", "up", "double"}:
        structure = PrintStructure(structure.mode, face)
    coating = (resolve_coating_height_mm(params.get("coating_height_mm"))
               if params.get("enable_coating") and not surface else 0.0)
    thickness = float(params.get("spacer_thick") or 0)
    if params.get("enable_fridge_magnet") and params.get("fridge_magnets"):
        thickness = max(thickness, minimum_magnet_backing_mm(params["fridge_magnets"], layer_height_mm=layer))
    base = params.get("bambu_base_height_mm")
    if base is None:
        base = max(1, round(thickness / layer)) * layer if "spacer_thick" in params else 0.0
    color = params.get("bambu_color_height_mm")
    if color is None:
        color = max(0, int(params.get("color_layers") or 0)) * layer + coating
    backing = BackingProcess.resolve(
        100 if surface else params.get("backing_infill_density_percent", 100), float(base), structure.face,
        relief=relief, layer_modifier=not surface and bool(params.get("enable_base_layer_height_modifier", True)),
    )
    return ExportPlan(
        layer_height_mm=layer,
        structure=structure,
        five_color=five_color,
        spacer_thickness_mm=thickness,
        base_height_mm=float(base),
        color_height_mm=float(color),
        coating_height_mm=coating,
        relief=relief,
        surface=surface,
        split_backing=params.get("backing_output") == "separate_project" and not surface,
        backing=backing,
    )
