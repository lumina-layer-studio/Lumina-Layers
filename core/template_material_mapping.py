"""Prepare derived template routing maps without changing saved material data."""

from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING, Any, Mapping

from core.errors import TemplateLayoutError, TemplateMaterialMappingError

if TYPE_CHECKING:
    from utils.fatcat_metadata import MetadataTarget


def _hotend_index(value: object, maximum: int) -> int | None:
    if isinstance(value, str) and value.isdecimal():
        digits = value.lstrip("0") or "0"
        return next((i for i in range(maximum + 1) if str(i) == digits), None)
    return value if type(value) is int and 0 <= value <= maximum else None


def _single_carriage_count(values: object, maximum: int) -> int | None:
    if isinstance(values, list) and len(values) == 1:
        return _hotend_index(values[0], maximum)
    return None


def p3c_manual_filament_maps(
    project: Mapping[str, Any], slicer_id: str, source: Mapping[str, Any],
) -> list[int] | None:
    """Validate saved zero-based SwapTek indices and return FatCat's one-based plate map."""
    if (slicer_id != "BambuStudio" or project.get("printer_model") != "Bambu Lab P3C"
            or project.get("filament_map_mode") != "Nozzle Manual"):
        return None
    from config import get_printer_profile

    machine_limit = get_printer_profile("bambu-p3c").nozzle_count
    capacity = _single_carriage_count(project.get("extruder_max_nozzle_count"), machine_limit) or machine_limit
    count = _single_carriage_count(project.get("extruder_nozzle_count"), capacity)
    physical = project.get("extruder_nozzle_slot")
    # Bambu uses consecutive sockets unless the inventory names each installed socket.
    if count is not None and isinstance(physical, list) and len(physical) == count:
        installed = {i for raw in physical if (i := _hotend_index(raw, capacity - 1)) is not None}
    else:
        installed = set(range(capacity if count is None else count))
    details = {
        "field": "filament_nozzle_map", "domain": "material",
        "source_slicer": source.get("source_slicer") or slicer_id,
        "source_version": source.get("source_version") or project.get("version", ""),
    }
    slots = project.get("filament_nozzle_map")
    if not isinstance(slots, list):
        raise TemplateLayoutError({**details, "reason": "Manual nozzle assignments must be a material-slot array."})
    heads: list[int] = []
    for position, slot in enumerate(slots, start=1):
        index = _hotend_index(slot, capacity - 1)
        if index is None or index not in installed:
            raise TemplateLayoutError({
                **details, "material_position": position,
                "reason": f"Material {position} requires an integer nozzle index from the installed slots {sorted(installed)}.",
            })
        heads.append(index + 1)
    return heads


def prepare_template_for_export(
    template: Mapping[str, Any], *, target: MetadataTarget, target_slots: int | None = None,
) -> dict[str, Any]:
    """Invalidate stale automatic Bambu routing caches on an export-only copy."""
    prepared = deepcopy(dict(template))
    source_slicer = prepared.get("_lumina_template_source_slicer") or target.slicer_id
    if source_slicer != "BambuStudio":
        return prepared
    from utils.fatcat_metadata import project_source_hints

    # These two fields are derived, one-value-per-material routing caches in
    # Bambu. Clean them before FatCat validates every native array. Use only the
    # explicit material identity axis; FatCat owns all variant/device layouts.
    identities = prepared.get("filament_settings_id")
    material_count = len(identities) if isinstance(identities, list) else 0
    if not material_count:
        return prepared
    mode = prepared.get("filament_map_mode")
    automatic_modes = {"Auto For Flush", "Auto For Match"}
    known_modes = automatic_modes | {"Manual", "Nozzle Manual"}
    safe_mode = mode if isinstance(mode, str) and mode in known_modes else "unspecified"
    for field in ("filament_nozzle_map", "filament_volume_map"):
        values = prepared.get(field)
        if not isinstance(values, list) or len(values) == material_count:
            continue
        if safe_mode in automatic_modes:
            # Bambu rebuilds these derived maps after automatic grouping. They
            # can lag behind an added material in a saved project. Never fill in
            # manual assignments or replace the material preset/variant arrays.
            prepared.pop(field)
        else:
            raise TemplateMaterialMappingError(field, material_count, len(values), safe_mode, {
                **project_source_hints(template),
                "target_slots": target_slots if target_slots is not None else material_count,
            })
    p3c_manual_filament_maps(prepared, target.slicer_id, project_source_hints(template))
    return prepared
