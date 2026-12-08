"""Guard newly captured reflectance and selected fitting inputs."""

from __future__ import annotations

from typing import Any

from core.box_color_scale import BOX_FIRMWARE_WHITE_PERCENT
from core.errors import CoreValidationError


class BoxReflectanceOutOfRangeError(CoreValidationError):
    def __init__(self, warning: dict[str, Any]) -> None:
        super().__init__(warning["message"])
        self.error_type = warning["code"]
        self.warning = warning


def reflectance_warning(record: dict[str, Any]) -> dict[str, Any] | None:
    xyz = record["reflectance_percent_xyz"]
    bare_white = record.get("sample_role") == "bare_backing" and record["backing"] == "W"
    minimum, maximum = (85, 105) if bare_white else (None, 110)
    channels = [channel for channel, value in zip("XYZ", xyz)
                if value > maximum or (minimum is not None and value < minimum)]
    if not channels:
        return None
    bright_white = bare_white and all(value >= 85 for value in xyz)
    return {
        "code": ("box_bare_white_above_reference" if bright_white else
                 "box_bare_white_out_of_range" if bare_white else "box_reflectance_out_of_range"),
        "message": (
            "This white reflects more light than the stored hardware white reference, or the measurement setup changed. "
            "The optical model supports brighter backing materials. Check the contact face and diffuser before confirming."
        ) if bright_white else (
            "Reflection is outside the expected range for a Box calibrated to 98% white. "
            "Check that calibration and measurement use the same smooth print-bed face and diffuser setup. "
            "Redo hardware white and black calibration, then remeasure the white piece in place to check for about 98%."
        ),
        "reflectance_percent_xyz": list(xyz),
        "out_of_range_channels": channels,
        "reference_percent": BOX_FIRMWARE_WHITE_PERCENT,
        "min_percent": minimum,
        "max_percent": maximum,
    }


def require_confirmed_reflectance(records: list[dict[str, Any]]) -> None:
    for record in records:
        warning = reflectance_warning(record)
        if warning is None:
            continue
        saved = record.get("capture_context", {}).get("reflectance_warning") or {}
        # The first guardrail used the same code for both white conditions.
        codes = {warning["code"]}
        if warning["code"] == "box_bare_white_above_reference":
            codes.add("box_bare_white_out_of_range")
        if saved.get("code") not in codes or saved.get("reflectance_percent_xyz") != warning["reflectance_percent_xyz"]:
            raise BoxReflectanceOutOfRangeError(warning)


def require_confirmed_reference(reference: dict[str, Any]) -> None:
    white = reference["anchors"]["W"]
    source = reference.get("source", {})
    selected_ids = source.get("selected_record_ids", [])
    # A calibrated reference retains the raw capture that supplied its anchor.
    captured = next((row for row in source.get("capture_history", [])
                     if row.get("sample_role") == "bare_backing" and row.get("backing") == "W"
                     and row.get("record_id") in selected_ids and row["reflectance_percent_xyz"] == white), None)
    require_confirmed_reflectance([captured or {
        "sample_role": "bare_backing", "backing": "W", "reflectance_percent_xyz": white,
    }])
