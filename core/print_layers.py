"""Physical layer heights shared by conversion, preview, and 3MF export."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple

import numpy as np

from core.backing_infill import (
    normalize_backing_infill_density_percent,
    resolve_effective_backing_infill_density_percent,
)

from config import PrinterConfig, format_native_nozzle_size
from core.color_modes import is_five_color_extended_mode


FRIDGE_MAGNET_SHELL_THICKNESS_MM = 0.4


_LAYER_HEIGHT_GRID_MM = 0.02
MAX_LAYER_HEIGHT_NOZZLE_RATIO = 0.7
MIN_BACKING_THICKNESS_MM = 0.20
MIN_COATING_HEIGHT_MM = 0.04
MAX_COATING_HEIGHT_MM = 0.20
COATING_HEIGHT_STEP_MM = 0.02


def backing_layers(thickness_mm: float, pitch: float) -> int:
    """Quantize the backing on the active print grid, with ties to even."""
    floor_layers = (
        math.ceil(MIN_BACKING_THICKNESS_MM / pitch - 1e-9)
        if thickness_mm >= MIN_BACKING_THICKNESS_MM - 1e-9
        else 1
    )
    return max(floor_layers, round(thickness_mm / pitch))


def backing_thickness_mm(thickness_mm: float, pitch: float) -> float:
    """Resolve physical backing thickness in mm on the active print grid."""
    if thickness_mm <= 0:
        return 0.0
    return round(backing_layers(thickness_mm, pitch) * pitch, 8)


def relief_layer_counts(heights_mm: float | np.ndarray, pitch: float) -> np.ndarray:
    """Round heights up, allowing one ULP at the heightmap's source precision."""
    ratios = np.asarray(heights_mm) / pitch
    return np.ceil(np.nextafter(ratios, np.zeros_like(ratios))).astype(int)


def compatible_backing_layer_height_mm(
    *,
    base_height_mm: float,
    nozzle_mm: float,
    fine_layer_height_mm: float,
    fixed_first_layer_height_mm: float = 0.0,
    backing_planes_mm: Sequence[float] = (),
    min_layer_height_mm: float | None = None,
    max_layer_height_mm: float | None = None,
) -> float | None:
    """Return a safe coarse height that ends exactly at the backing boundary."""
    base_height = float(base_height_mm)
    nozzle = float(nozzle_mm)
    fine_layer_height = float(fine_layer_height_mm)
    fixed_first_layer_height = float(fixed_first_layer_height_mm)
    if not all(
        math.isfinite(value)
        for value in (base_height, nozzle, fine_layer_height, fixed_first_layer_height)
    ):
        return None
    if (
        base_height <= 0
        or nozzle <= 0
        or fine_layer_height < 0
        or fixed_first_layer_height < 0
        or fixed_first_layer_height >= base_height
    ):
        return None

    base_ticks = round(base_height / _LAYER_HEIGHT_GRID_MM)
    fixed_first_layer_ticks = round(fixed_first_layer_height / _LAYER_HEIGHT_GRID_MM)
    if base_ticks <= 0:
        return None
    if abs(base_height - base_ticks * _LAYER_HEIGHT_GRID_MM) > 1e-9:
        return None
    if abs(
        fixed_first_layer_height
        - fixed_first_layer_ticks * _LAYER_HEIGHT_GRID_MM
    ) > 1e-9:
        return None

    adjustable_ticks = base_ticks - fixed_first_layer_ticks
    minimum_adjustable_layers = 1 if fixed_first_layer_ticks else 2

    lower_bound = fine_layer_height
    if min_layer_height_mm is not None:
        minimum = float(min_layer_height_mm)
        if not math.isfinite(minimum) or minimum <= 0:
            return None
        lower_bound = max(lower_bound, minimum - 1e-9)

    upper_bound = nozzle * MAX_LAYER_HEIGHT_NOZZLE_RATIO
    if max_layer_height_mm is not None:
        maximum = float(max_layer_height_mm)
        if not math.isfinite(maximum) or maximum <= 0:
            return None
        upper_bound = min(upper_bound, maximum)
    if upper_bound <= fine_layer_height:
        return None

    candidate_tick_values: list[int] = []
    for candidate_ticks in range(
        1,
        adjustable_ticks // minimum_adjustable_layers + 1,
    ):
        if adjustable_ticks % candidate_ticks:
            continue
        candidate = candidate_ticks * _LAYER_HEIGHT_GRID_MM
        if candidate <= fine_layer_height + 1e-9:
            continue
        if candidate < lower_bound - 1e-9 or candidate > upper_bound + 1e-9:
            continue
        if any(
            z < fixed_first_layer_height - 1e-8
            or not math.isclose(
                z - fixed_first_layer_height,
                round((z - fixed_first_layer_height) / candidate) * candidate,
                abs_tol=1e-8,
            )
            for z in backing_planes_mm
            if 0 < z < base_height
        ):
            continue
        candidate_tick_values.append(candidate_ticks)

    if not candidate_tick_values:
        return None
    nominal_ticks = nozzle * 0.5 / _LAYER_HEIGHT_GRID_MM
    selected_ticks = min(
        candidate_tick_values,
        key=lambda candidate_ticks: (abs(candidate_ticks - nominal_ticks), candidate_ticks),
    )
    return selected_ticks * _LAYER_HEIGHT_GRID_MM


class PrintStructure(NamedTuple):
    mode: str
    face: str


def resolve_print_structure(
    structure_mode: object, color_mode: object, material_source: object,
    *, face_orientation: str | None = None, relief: bool = False,
    cloisonne: bool = False, fridge_magnet: bool = False,
) -> PrintStructure:
    """Resolve physical structure before choosing meshes and backing protection depth."""
    mode = str(getattr(structure_mode, "value", structure_mode) or "Single-sided")
    if fridge_magnet:
        mode = "Single-sided"
    if cloisonne or is_five_color_extended_mode(color_mode, material_source):
        return PrintStructure("单面", "up")
    if relief:
        return PrintStructure(mode, "up")
    if "双面" in mode or "Double" in mode:
        return PrintStructure(mode, "double")
    return PrintStructure(mode, "up" if face_orientation == "up" else "down")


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
    normalized = format_native_nozzle_size(nozzle_size) or "0.4"
    try:
        nozzle_mm = float(normalized)
    except (TypeError, ValueError):
        nozzle_mm = 0.4
    if not math.isfinite(nozzle_mm) or nozzle_mm <= 0:
        nozzle_mm = 0.4
    return f"{nozzle_mm + 0.02:.2f}"


def planar_calibration_export_settings(
    *,
    layer_height_mm: float = PrinterConfig.LAYER_HEIGHT,
    optical_layers: int = PrinterConfig.COLOR_LAYERS,
    face: str = "down",
) -> dict[str, str]:
    """Return 0-degree monotonic optical shell settings for planar calibration cards."""
    height = f"{float(layer_height_mm):g}"
    layers = str(max(1, int(optical_layers)))
    use_bottom = face in {"down", "double"}
    use_top = face in {"up", "double"}
    settings = {
        "layer_height": height,
        "initial_layer_height": height,
        "wall_loops": "1",
        "top_shell_layers": layers if use_top else "0",
        "bottom_shell_layers": layers if use_bottom else "1",
        "bottom_surface_pattern": "monotonicline",
        "infill_direction": "0",
        "internal_solid_infill_pattern": "monotonic",
        "bottom_shell_thickness": "0",
        "top_shell_thickness": "0",
        "elefant_foot_compensation": "0",
        "sparse_infill_density": "100%",
        "sparse_infill_pattern": "zig-zag",
    }
    if use_top:
        settings["top_surface_pattern"] = "monotonicline"
    return settings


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
        if converter_params.get("enable_coating") and len(schedule) > 1:
            coating_height_mm = resolve_coating_height_mm(
                converter_params.get("coating_height_mm")
            )
            if abs(schedule[-1] - coating_height_mm) <= 1e-9:
                schedule = schedule[:-1]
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
    clamped = min(MAX_COATING_HEIGHT_MM, max(MIN_COATING_HEIGHT_MM, height))
    ticks = math.floor(clamped / COATING_HEIGHT_STEP_MM + 0.5)
    return round(ticks * COATING_HEIGHT_STEP_MM, 10)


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
    initial_layer_height_mm: float
    flat_face_up: bool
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
    backing_planes_mm: tuple[float, ...] = ()

    @property
    def mirror_single_sided(self) -> bool:
        return self.structure.face == "down" and ("Single" in self.structure.mode or "单面" in self.structure.mode)

    @property
    def optical_layers(self) -> int:
        """Return the exported planar optical layers for one viewing face."""
        return max(1, round(self.color_height_mm / self.layer_height_mm))

    def layer_settings(self, *, vector_line_width: str | None = None) -> dict[str, str]:
        settings = {
            "layer_height": f"{self.layer_height_mm:g}",
            "initial_layer_height": f"{self.initial_layer_height_mm:g}",
        }
        if not self.surface and vector_line_width is not None:
            settings.update(line_width=vector_line_width, initial_layer_line_width=vector_line_width)
        if not self.relief and not self.surface and (
            self.structure.face in {"down", "double"} or self.flat_face_up
        ):
            layers = str(self.optical_layers)
            settings.update(
                infill_direction="0",
                internal_solid_infill_pattern="monotonic",
                bottom_shell_thickness="0",
                top_shell_thickness="0",
            )
            if self.structure.face == "down":
                settings["bottom_shell_layers"] = layers
            elif self.flat_face_up:
                settings.update(top_shell_layers=layers, top_surface_pattern="monotonicline")
            else:
                settings.update(bottom_shell_layers=layers, top_shell_layers=layers, top_surface_pattern="monotonicline")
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
        face_orientation=None if surface else params.get("face_orientation"),
        fridge_magnet=bool(params.get("enable_fridge_magnet")),
    )
    face = params.get("bambu_face_orientation")
    if face in {"down", "up", "double"}:
        structure = PrintStructure(structure.mode, face)
    coating = (resolve_coating_height_mm(params.get("coating_height_mm"))
               if params.get("enable_coating") else 0.0)
    thickness = float(params.get("spacer_thick") or 0)
    if params.get("enable_fridge_magnet") and params.get("fridge_magnets"):
        thickness = max(thickness, minimum_magnet_backing_mm(params["fridge_magnets"], layer_height_mm=layer))
    base = params.get("bambu_base_height_mm")
    if base is None:
        base = round(backing_layers(thickness, layer) * layer, 8) if "spacer_thick" in params else 0.0
    color = params.get("bambu_color_height_mm")
    if color is None:
        color = max(0, int(params.get("color_layers") or 0)) * layer + coating
    split_backing = params.get("backing_output") == "separate_project" and not surface
    layer_modifier = not (surface or relief or split_backing) and bool(params.get("enable_base_layer_height_modifier", True))
    flat_face_up = structure.face == "up" and not (surface or five_color or cloisonne or relief)
    initial_layer = (
        coating if surface and coating > 0.0 and structure.face == "down" else layer
    )
    planes: set[float] = set()
    # Cavity floor and roof are measured from the bed-side edge of the backing.
    if params.get("enable_fridge_magnet"):
        for magnet in params.get("fridge_magnets") or ():
            depth = float(magnet.get("thickness_mm") or 0.0)
            if depth > 0:
                shell, cavity = magnet_layer_counts(depth, layer)
                for count in (shell, shell + cavity):
                    z = count * layer if structure.face == "up" else float(base) - count * layer
                    if 0 < z < float(base):
                        planes.add(round(z, 9))
    backing_planes = tuple(sorted(planes))
    if flat_face_up and layer_modifier:
        nozzle = float(format_native_nozzle_size(params.get("nozzle_size")) or "0.4")
        initial_layer = compatible_backing_layer_height_mm(
            base_height_mm=float(base), nozzle_mm=nozzle, fine_layer_height_mm=layer,
            backing_planes_mm=backing_planes,
        ) or layer
    backing = BackingProcess.resolve(
        100 if surface else params.get("backing_infill_density_percent", 100), float(base), structure.face,
        relief=relief, layer_modifier=layer_modifier,
    )
    return ExportPlan(
        initial_layer_height_mm=initial_layer,
        flat_face_up=flat_face_up,
        backing_planes_mm=backing_planes,
        layer_height_mm=layer,
        structure=structure,
        five_color=five_color,
        spacer_thickness_mm=thickness,
        base_height_mm=float(base),
        color_height_mm=float(color),
        coating_height_mm=coating,
        relief=relief,
        surface=surface,
        split_backing=split_backing,
        backing=backing,
    )
