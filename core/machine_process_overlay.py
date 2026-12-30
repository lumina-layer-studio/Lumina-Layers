from __future__ import annotations

import math
from typing import Any, Mapping

from config import format_native_nozzle_size


LUMINA_PROJECT_PRESET_NAME = "Lumina"


PROTECTED_LUMINA_PROCESS_SETTINGS: dict[str, Any] = {
    "layer_height": "0.08",
    "initial_layer_height": "0.08",
    "initial_layer_print_height": "0.08",
    "wall_loops": "1",
    "wall_generator": "arachne",
    "skirt_loops": "0",
    "skirt_distance": "2",
    "skirt_height": "1",
    "draft_shield": "disabled",
    "top_shell_layers": "0",
    "bottom_shell_layers": "1",
    "bottom_surface_pattern": "monotonicline",
    "elefant_foot_compensation": "0",
    "sparse_infill_density": "100%",
    "sparse_infill_pattern": "zig-zag",
    "travel_speed": "150",
    "enable_support": "0",
    "brim_width": "5",
    "brim_type": "auto_brim",
}

_PROTECTED_LINE_WIDTH_KEYS = (
    "line_width",
    "inner_wall_line_width",
    "outer_wall_line_width",
    "top_surface_line_width",
    "sparse_infill_line_width",
    "internal_solid_infill_line_width",
    "support_line_width",
)

NATIVE_POST_COMPOSE_PROCESS_FIELDS: frozenset[str] = frozenset({
    "infill_direction",
    "internal_solid_infill_pattern",
    "bottom_shell_thickness",
    "top_shell_thickness",
})

_SOLID_INFILL_DIRECTION_SLICERS: frozenset[str] = frozenset({
    "OrcaSlicer",
    "AnycubicSlicerNext",
    "ElegooSlicer",
    "SnapmakerOrca",
    "FlashStudio",
})


def strip_native_post_compose_settings(
    settings: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Separate process fields that FatCat preserves outside its override API."""
    compose_settings: dict[str, Any] = {}
    native_settings: dict[str, str] = {}
    for key, value in (settings or {}).items():
        if key in NATIVE_POST_COMPOSE_PROCESS_FIELDS and value is not None:
            native_settings[key] = str(value)
        else:
            compose_settings[key] = value
    return compose_settings, native_settings


def apply_native_post_compose_settings(
    project: dict[str, Any],
    settings: Mapping[str, str],
    slicer_id: str,
) -> None:
    """Apply native planar infill and shell-floor overrides after FatCat composition."""
    if not settings:
        return
    if slicer_id == "PrusaSlicer":
        containers = project.get("config_containers")
        if isinstance(containers, list) and containers and isinstance(containers[0], dict):
            print_settings = containers[0].get("configuration", {}).get("print_settings")
            if isinstance(print_settings, dict):
                if "infill_direction" in settings:
                    print_settings["fill_angle"] = int(float(settings["infill_direction"]))
                if "bottom_shell_thickness" in settings:
                    print_settings["bottom_solid_min_thickness"] = float(settings["bottom_shell_thickness"])
                if "top_shell_thickness" in settings:
                    print_settings["top_solid_min_thickness"] = float(settings["top_shell_thickness"])
        return
    from utils.fatcat_metadata import set_process_setting

    for key, value in settings.items():
        set_process_setting(project, key, value, slicer_id)
    if "infill_direction" in settings and slicer_id in _SOLID_INFILL_DIRECTION_SLICERS:
        set_process_setting(project, "solid_infill_direction", settings["infill_direction"], slicer_id)


def _format_mm(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _nozzle_line_widths(nozzle_mm: float) -> tuple[str, str]:
    line_width = _format_mm(nozzle_mm + 0.02)
    return line_width, _format_mm(max(0.25, nozzle_mm + 0.02))


def align_native_initial_layer_infill_width(project: dict[str, Any], nozzle_size: object, slicer_id: str) -> None:
    """Adjust the first-layer infill width declared by the native preset."""
    field = "initial_layer_infill_line_width"
    if field not in project:
        return
    normalized = format_native_nozzle_size(nozzle_size)
    try:
        nozzle_mm = float(normalized if normalized is not None else nozzle_size)
    except (TypeError, ValueError):
        return
    if not math.isfinite(nozzle_mm) or nozzle_mm <= 0:
        return
    _, initial_line_width = _nozzle_line_widths(nozzle_mm)
    from utils.fatcat_metadata import set_process_setting

    set_process_setting(project, field, initial_line_width, slicer_id)


_BAMBU_MIXED_SUBLAYER_DEFAULT_MODELS = frozenset({"Bambu Lab P3C", "Bambu Lab H3C"})


def _is_bambu_mixed_sublayer_default_project(project: Mapping[str, Any]) -> bool:
    if project.get("printer_model") not in _BAMBU_MIXED_SUBLAYER_DEFAULT_MODELS:
        return False
    nozzles = project.get("nozzle_diameter")
    first_nozzle = nozzles[0] if isinstance(nozzles, list) and nozzles else nozzles
    return format_native_nozzle_size(first_nozzle or project.get("printer_variant")) == "0.4"


def disable_bambu_mixed_color_sublayer(project: dict[str, Any], slicer_id: str) -> None:
    """Disable Bambu 3-series mixed-color sublayer on fine-layer Lumina exports."""
    if slicer_id != "BambuStudio":
        return
    field = "enable_mixed_color_sublayer"
    value = project.get(field)
    if value in (None, "0", 0, False) and not _is_bambu_mixed_sublayer_default_project(project):
        return
    from utils.fatcat_metadata import set_process_setting

    if value == "0":
        # Register "0" in different_settings_to_system so Bambu does not revert to "1".
        project.pop(field, None)
    set_process_setting(project, field, "0", slicer_id)


def merge_lumina_process_settings(
    defaults: dict[str, Any],
    requested: dict[str, Any] | None,
    *,
    aliases: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Replace defaults sharing a native field with an explicit override.

    根据工艺别名合并明确设置，移除同一原生字段的默认值。
    明确提供的相互矛盾值会保留，交由 Fat Cat 拒绝。

    Args:
        defaults: Product process defaults. 产品工艺默认值。
        requested: Caller-supplied settings. 调用方明确提供的设置。
        aliases: FatCat's public input-to-native field mapping.
            FatCat 公共合同中的输入名称映射。

    Returns:
        Combined values retaining explicit conflicts for validation.
        合并后的设置；明确输入中的冲突值仍保留以供校验。
    """

    supplied = dict(requested or {})
    field_aliases = (
        aliases if aliases is not None
        else {"initial_layer_height": "initial_layer_print_height"}
    )
    overridden = {
        field_aliases.get(key, key)
        for key, value in supplied.items()
        if value is not None
    }
    result = {
        key: value for key, value in defaults.items()
        if field_aliases.get(key, key) not in overridden
    }
    result.update(supplied)
    return result


def build_lumina_process_settings(
    settings: dict[str, Any] | None = None,
    *,
    nozzle_size: object = None,
    slicer_id: str = "",
    aliases: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return the explicit Lumina process values for one export.

    返回本次导出明确使用的 Lumina 工艺参数；不会读取机器模板。

    Args:
        settings: Explicit process overrides. 明确的工艺覆盖值。
        nozzle_size: Selected nozzle diameter. 已选喷嘴直径。
        slicer_id: Selected slicer identity. 已选切片软件身份。
        aliases: Public FatCat process aliases. FatCat 公共工艺别名。

    Returns:
        Product defaults combined with explicit overrides.
        合并产品默认值与明确覆盖值的工艺设置。
    """

    requested = dict(settings or {})
    nozzle = format_native_nozzle_size(nozzle_size) or "0.4"
    try:
        nozzle_mm = float(nozzle)
    except (TypeError, ValueError):
        nozzle_mm = 0.4
    if not math.isfinite(nozzle_mm) or nozzle_mm <= 0:
        nozzle_mm = 0.4
    line_width, initial_line_width = _nozzle_line_widths(nozzle_mm)
    result = {key: str(value) for key, value in PROTECTED_LUMINA_PROCESS_SETTINGS.items()}
    if slicer_id == "PrusaSlicer":
        # Product default: Prusa has no automatic-brim enum.
        result["brim_type"] = "outer_only"
    result.update({key: line_width for key in _PROTECTED_LINE_WIDTH_KEYS})
    result["initial_layer_line_width"] = initial_line_width
    explicit = {
        key: str(value)
        for key, value in requested.items()
        if value is not None and not isinstance(value, (dict, list, tuple))
    }
    return merge_lumina_process_settings(result, explicit, aliases=aliases)
