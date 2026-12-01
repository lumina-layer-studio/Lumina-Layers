"""Prepare derived template routing maps without changing saved material data."""

from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING, Any, Mapping

from core.errors import TemplateMaterialMappingError

if TYPE_CHECKING:
    from utils.fatcat_metadata import MetadataTarget


def prepare_template_for_export(
    template: Mapping[str, Any], *, target: MetadataTarget, target_slots: int | None = None,
) -> dict[str, Any]:
    """Invalidate stale automatic Bambu routing caches on an export-only copy."""
    prepared = deepcopy(dict(template))
    source_slicer = prepared.get("_lumina_template_source_slicer") or target.slicer_id
    if source_slicer != "BambuStudio":
        return prepared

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
            from utils.fatcat_metadata import project_source_hints

            raise TemplateMaterialMappingError(field, material_count, len(values), safe_mode, {
                **project_source_hints(template),
                "target_slots": target_slots if target_slots is not None else material_count,
            })
    return prepared
