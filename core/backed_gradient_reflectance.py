"""Guard newly captured reflectance and selected fitting inputs."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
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


def _anchor_record(reference: dict, role: str) -> dict:
    xyz = reference["anchors"][role]
    source = reference.get("source", {})
    selected_ids = source.get("selected_record_ids", [])
    return next((row for row in source.get("capture_history", [])
                 if row.get("sample_role") == "bare_backing" and row.get("backing") == role
                 and row.get("record_id") in selected_ids and row["reflectance_percent_xyz"] == xyz),
                {"sample_role": "bare_backing", "backing": role, "reflectance_percent_xyz": xyz})


@dataclass
class WhiteConfirmations:
    """Request-local exceptions for exact bright-white sources in one frozen fit."""

    scope: tuple[str, int, str]
    tokens: tuple[str, ...] = ()
    archive_fit_id: str | None = None
    archive_tokens: tuple[str, ...] = ()
    accepted_archive_tokens: set[str] = field(default_factory=set, init=False)

    @classmethod
    def for_input(cls, snapshot: dict, tokens: list[str] | None = None) -> WhiteConfirmations:
        return cls((snapshot["dataset_id"], snapshot["dataset_revision"], snapshot["input_hash"]), tuple(tokens or ()))

    @classmethod
    def for_run(cls, run: dict, snapshot: dict, *, archive_tokens: list[str] | None = None) -> WhiteConfirmations:
        guard = cls.for_input(snapshot, run.get("white_confirmations"))
        if guard.scope != (run["dataset_id"], run["dataset_revision"], run["input_hash"]):
            raise CoreValidationError("The readings do not match this frozen fit.")
        if guard.tokens or archive_tokens is not None:
            from core.backed_gradient_store import _digest

            # Joint inputs are added later and have their own group_input_hash.
            content = {key: value for key, value in snapshot.items()
                       if key not in ("input_hash", "group", "group_material_snapshots")}
            if _digest(content) != run["input_hash"]:
                raise CoreValidationError("The frozen readings have changed since fitting.")
        if archive_tokens is not None:
            guard.archive_fit_id = run["fit_id"]
            guard.archive_tokens = (*run.get("archive_white_confirmations", []), *archive_tokens)
        return guard

    def _token(self, record: dict, reference_id: str | None, fit_id: str | None = None) -> str:
        from core.backed_gradient_store import _digest

        identity = ("record", record["record_id"]) if record.get("record_id") else ("reference", reference_id)
        return _digest(("box_bare_white_above_reference", self.scope, fit_id, identity,
                        [float(value) for value in record["reflectance_percent_xyz"]]))

    def check(self, record: dict, reference_id: str | None, warning: dict) -> None:
        token = self._token(record, reference_id)
        if token in self.tokens:
            return
        if self.archive_fit_id:
            token = self._token(record, reference_id, self.archive_fit_id)
            if token in self.archive_tokens:
                self.accepted_archive_tokens.add(token)
                return
        raise BoxReflectanceOutOfRangeError({**warning, "confirmation_token": token})

    def for_joint_result(self, original: dict, fitted: dict) -> WhiteConfirmations:
        """Carry a history-free anchor only across this joint fit's verified reference change."""
        previous = _anchor_record(original, "W")
        current = _anchor_record(fitted, "W")
        if (previous.get("record_id") or current.get("record_id") or original["anchors"] != fitted["anchors"]
                or self._token(previous, original["reference_id"]) not in self.tokens):
            return self
        token = self._token(current, fitted["reference_id"])
        return replace(self, tokens=(*self.tokens, token)) if token not in self.tokens else self

    def for_member(self, member: dict, reference: dict) -> list[str]:
        """Bind only the confirmed common source to a generated sibling task."""
        white = _anchor_record(reference, "W")
        if self._token(white, reference["reference_id"]) not in self.tokens:
            return []
        return [self.for_input(member)._token(white, reference["reference_id"])]


def require_confirmed_reflectance(records: list[dict[str, Any]], confirmations: WhiteConfirmations | None = None,
                                  *, reference_id: str | None = None) -> None:
    for record in records:
        warning = reflectance_warning(record)
        if warning is None:
            continue
        saved = record.get("capture_context", {}).get("reflectance_warning") or {}
        # The first guardrail used the same code for both white conditions.
        bright_white = warning["code"] == "box_bare_white_above_reference"
        codes = {warning["code"]}
        if bright_white:
            codes.add("box_bare_white_out_of_range")
        if saved.get("code") in codes and saved.get("reflectance_percent_xyz") == warning["reflectance_percent_xyz"]:
            continue
        if bright_white and confirmations and (record.get("record_id") or reference_id):
            confirmations.check(record, reference_id, warning)
            continue
        raise BoxReflectanceOutOfRangeError(warning)


def require_confirmed_reference(reference: dict[str, Any], confirmations: WhiteConfirmations | None = None) -> None:
    require_confirmed_reflectance([_anchor_record(reference, role) for role in ("W", "K")], confirmations,
                                  reference_id=reference.get("reference_id"))
