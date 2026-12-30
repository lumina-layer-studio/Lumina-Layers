"""Keep tolerance aliases separate from historical solver measurements."""

from __future__ import annotations

import math
from typing import Any, Mapping

from fastapi import HTTPException
from fastapi.params import Form as FormParameter

from api.dynamic_material_settings import DEFAULT_DYNAMIC_MATERIAL_CAM16_UCS_TOLERANCE


MATERIAL_CAM16_UCS_TOLERANCE_FIELD = "material_cam16_ucs_tolerance"
LEGACY_MATERIAL_DELTA_E00_TOLERANCE_FIELD = "material_delta_e00_tolerance"

_FEEDBACK_DISTANCE_ALIASES = {
    "delta_e00": "cam16_ucs_distance",
    "selected_delta_e00": "selected_cam16_ucs_distance",
    "best_range_delta_e00": "best_range_cam16_ucs_distance",
    "fixed_max_delta_e00": "fixed_max_cam16_ucs_distance",
    "delta_e00_sacrifice": "cam16_ucs_distance_sacrifice",
    "weighted_mean_delta_e00": "weighted_mean_cam16_ucs_distance",
    "marginal_delta_e00_reduction": "marginal_cam16_ucs_distance_reduction",
}
_LEGACY_MEASUREMENTS = frozenset(_FEEDBACK_DISTANCE_ALIASES) | {
    "max_delta_e00", "best_delta_e00", "fixed_delta_e00", "mean_delta_e00",
    "median_delta_e00", "p95_delta_e00", "min_delta_e00",
}
_TOLERANCE_ALIASES = {
    "delta_e00_tolerance": "cam16_ucs_tolerance",
    "dynamic_delta_e00_tolerance": "dynamic_cam16_ucs_tolerance",
    LEGACY_MATERIAL_DELTA_E00_TOLERANCE_FIELD: MATERIAL_CAM16_UCS_TOLERANCE_FIELD,
}

_DYNAMIC_MATERIAL_CONFLICT_DETAIL = {
    "code": "dynamic_material_parameter_conflict",
    "message": (
        "Legacy Delta-E00 and CAM16-UCS fields disagree. Send only the "
        "CAM16-UCS field, or provide identical values for both fields."
    ),
}


class DynamicMaterialAliasConflict(ValueError):
    """Report conflicting legacy and canonical values at one object path."""

    def __init__(self, path: str, legacy_key: str, canonical_key: str) -> None:
        self.path = path
        self.legacy_key = legacy_key
        self.canonical_key = canonical_key
        super().__init__(
            f"{path}: {legacy_key} and {canonical_key} must not disagree"
        )


def _alias_values_equal(legacy: Any, canonical: Any) -> bool:
    if isinstance(legacy, bool) or isinstance(canonical, bool):
        return legacy is canonical
    if isinstance(legacy, (int, float)) and isinstance(canonical, (int, float)):
        try:
            return math.isclose(
                float(legacy), float(canonical), rel_tol=0.0, abs_tol=1e-12
            )
        except (TypeError, ValueError, OverflowError):
            return False
    try:
        return bool(legacy == canonical)
    except (TypeError, ValueError):
        return False


def contains_legacy_dynamic_field(value: Any, *, measurements_only: bool = False) -> bool:
    """Probe only dynamic metadata, without loading or copying cache arrays."""
    if isinstance(value, list):
        return any(
            contains_legacy_dynamic_field(item, measurements_only=measurements_only)
            for item in value
        )
    if isinstance(value, dict):
        return any(
            key in _LEGACY_MEASUREMENTS
            or (not measurements_only and key in _TOLERANCE_ALIASES)
            or contains_legacy_dynamic_field(item, measurements_only=measurements_only)
            for key, item in value.items()
        )
    return False


def _normalize_dynamic_fields(
    value: Any,
    *,
    path: str,
    feedback_validation: bool,
) -> Any:
    """Recursively replace legacy keys before strict schema validation.

    Equal duplicate keys collapse to the canonical key. Conflicting values are
    rejected instead of silently choosing one metric interpretation.
    """

    if isinstance(value, list):
        return [
            _normalize_dynamic_fields(
                item, feedback_validation=feedback_validation, path=f"{path}[{index}]"
            )
            for index, item in enumerate(value)
        ]
    if not isinstance(value, dict):
        return value

    items = {
        key: _normalize_dynamic_fields(
            item, feedback_validation=feedback_validation, path=f"{path}.{key}"
        )
        for key, item in value.items()
        if feedback_validation or key not in _LEGACY_MEASUREMENTS
    }
    if feedback_validation:
        items = normalize_top_level_aliases(items, _FEEDBACK_DISTANCE_ALIASES, path=path)
    return normalize_top_level_aliases(items, _TOLERANCE_ALIASES, path=path)


def normalize_top_level_aliases(
    value: Any,
    aliases: Mapping[str, str],
    *,
    path: str = "payload",
) -> Any:
    """Replace legacy keys only at the top level of a mapping.

    Avoids walking large nested blobs (such as session caches or client logs)
    and never mutates historical snapshots embedded inside request objects.
    """

    if not isinstance(value, dict):
        return value
    if not any(legacy_key in value for legacy_key in aliases):
        return value

    normalized = dict(value)
    for legacy, canonical in aliases.items():
        if legacy not in normalized:
            continue
        item = normalized.pop(legacy)
        if canonical in normalized and not _alias_values_equal(item, normalized[canonical]):
            raise DynamicMaterialAliasConflict(f"{path}.{canonical}", legacy, canonical)
        normalized.setdefault(canonical, item)
    return normalized


def normalize_dynamic_material_request(value: Any, *, feedback_validation: bool = False) -> Any:
    """Discard obsolete measurements on restore. Only feedback validates a
    temporary projection of old keys, archiving the original evidence verbatim.
    """
    try:
        return _normalize_dynamic_fields(
            value, path="material_dynamic", feedback_validation=feedback_validation
        )
    except DynamicMaterialAliasConflict as exc:
        raise HTTPException(
            status_code=409,
            detail={
                **_DYNAMIC_MATERIAL_CONFLICT_DETAIL,
                "fields": [exc.legacy_key, exc.canonical_key],
                "path": exc.path,
            },
        ) from exc


def normalize_material_tolerance_request(value: Any) -> Any:
    """Dual-read the top-level tolerance key and map conflicts to HTTP 409."""

    if not isinstance(value, dict):
        return value
    try:
        return normalize_top_level_aliases(
            value,
            {
                LEGACY_MATERIAL_DELTA_E00_TOLERANCE_FIELD: (
                    MATERIAL_CAM16_UCS_TOLERANCE_FIELD
                )
            },
        )
    except DynamicMaterialAliasConflict as exc:
        raise HTTPException(
            status_code=409,
            detail={
                **_DYNAMIC_MATERIAL_CONFLICT_DETAIL,
                "fields": [exc.legacy_key, exc.canonical_key],
            },
        ) from exc


def _unwrap_form_default(value: Any) -> Any:
    return value.default if isinstance(value, FormParameter) else value


def resolve_material_cam16_ucs_tolerance(
    canonical_value: Any,
    legacy_value: Any,
) -> Any:
    """Resolve optional Form fields while preserving explicit zero vs omission."""

    canonical = _unwrap_form_default(canonical_value)
    legacy = _unwrap_form_default(legacy_value)
    if canonical is None and legacy is None:
        return DEFAULT_DYNAMIC_MATERIAL_CAM16_UCS_TOLERANCE
    if canonical is None:
        return legacy
    if legacy is None:
        return canonical
    try:
        equal = math.isclose(
            float(canonical), float(legacy), rel_tol=0.0, abs_tol=1e-12
        )
    except (TypeError, ValueError, OverflowError):
        equal = False
    if not equal:
        raise HTTPException(
            status_code=409,
            detail={
                **_DYNAMIC_MATERIAL_CONFLICT_DETAIL,
                "fields": [
                    LEGACY_MATERIAL_DELTA_E00_TOLERANCE_FIELD,
                    MATERIAL_CAM16_UCS_TOLERANCE_FIELD,
                ],
            },
        )
    return canonical
