"""Workshop measurement v1. Validate the payload without discarding device extensions."""

from __future__ import annotations

from datetime import datetime
from functools import cached_property
from math import isfinite
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


def _validate_vector(values: Any, label: str, *, positive: bool = False) -> int:
    if not isinstance(values, list) or not values:
        raise ValueError(f"{label} must be a non-empty list of finite numbers")
    for item in values:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not isfinite(item):
            raise ValueError(f"{label} entries must be finite numbers")
        if (positive and item <= 0) or (not positive and item < 0):
            raise ValueError(f"{label} entries must be {'positive' if positive else 'non-negative'}")
    return len(values)


Side = Literal["white", "black"]
Text = Annotated[str, Field(pattern=r"\S")]
Ratio = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Readings = Annotated[list[Ratio], Field(min_length=1)]
Lab = Annotated[list[float], Field(min_length=3, max_length=3)]


class _Fields(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow", allow_inf_nan=False)


class Optics(_Fields):
    unit: Literal["reflectance_ratio", "transmittance_ratio"]
    channel_kind: Text
    geometry: Text
    centres_nm: Readings | None = None
    illuminant: Text | None = None
    observer: Text | None = None
    response_curve_ref: Text | None = None
    response_profile_id: Text | None = None
    normalization: Text | None = None
    measurement_mode: Text | None = None
    illumination_mode: Text | None = None


class Specimen(_Fields):
    thickness_mm: Ratio
    backing_slot: Side | None = None


class Observation(_Fields):
    reflectance_ratio: Readings | None = None
    transmittance_ratio: Readings | None = None
    specimen: Specimen | None = None
    thickness_mm: Ratio | None = None
    backing_side: Side | None = None
    sample_role: Literal["bare_white", "bare_black", "white_over_black", "black_over_white",
                         "material_over_white", "material_over_black", "transmittance"] | None = None

    @model_validator(mode="after")
    def check_readings(self) -> Observation:
        if not (self.reflectance_ratio or self.transmittance_ratio):
            raise ValueError("Expected reflectance or transmittance readings")
        if self.sample_role == "transmittance" and not self.transmittance_ratio:
            raise ValueError("Expected transmittance readings")
        return self

    def placement(self, default: Specimen | None) -> tuple[float | None, str | None]:
        role = self.sample_role or ""
        side = role.split("_")[-1] if role.endswith(("_white", "_black")) else None
        thickness = self.thickness_mm
        if self.specimen:
            if thickness is not None and thickness != self.specimen.thickness_mm:
                raise ValueError("Conflicting specimen thickness")
            thickness = self.specimen.thickness_mm
        sides = {value for value in (side, self.backing_side, self.specimen and self.specimen.backing_slot) if value}
        if len(sides) > 1:
            raise ValueError("Conflicting backing side")
        if thickness is None and default:
            thickness = default.thickness_mm
        return thickness, next(iter(sides), default.backing_slot if default else None)


class BackingVersion(BaseModel):
    id: Text
    revision: Text


class BackingRef(BaseModel):
    white: BackingVersion
    black: BackingVersion


class BackingSnapshot(BackingVersion):
    model_config = ConfigDict(strict=True, extra="allow")
    side: Side
    thickness_mm: Ratio
    optics: Optics
    reflectance_ratio: Readings

    def public_fields(self) -> dict[str, Any]:
        optics = self.optics.model_dump(include=set(Optics.model_fields), exclude_none=True)
        return {
            "id": self.id, "revision": self.revision, "side": self.side,
            "thickness_mm": self.thickness_mm, "reflectance_ratio": self.reflectance_ratio,
            "optics": optics,
        }

    @model_validator(mode="after")
    def check_anchor(self) -> BackingSnapshot:
        if self.thickness_mm != 3 or (
            self.optics.centres_nm and len(self.optics.centres_nm) != len(self.reflectance_ratio)
        ):
            raise ValueError("Expected a bare 3 mm backing with matching optical channels")
        return self


class _Device(_Fields):
    model: Text
    transport: Text


class _Material(_Fields):
    name: Text
    source_id: Text | None = None
    directory_name: Text | None = None
    brand: str | None = None
    material_type: Text | None = None
    series: str | None = None


class _Layer(_Fields):
    material_id: Text
    revision_id: Text
    thickness_mm: Annotated[float, Field(gt=0)]


class _Prediction(_Fields):
    model_version: Text
    predicted_lab: Lab | None = None
    delta_e_method: Text | None = None
    delta_e: Ratio | None = None
    predicted_native: Readings | None = None
    native_residuals: Annotated[list[float], Field(min_length=1)] | None = None

    @model_validator(mode="after")
    def check_prediction(self) -> _Prediction:
        color = (self.predicted_lab, self.delta_e_method, self.delta_e)
        if any(value is not None for value in color):
            if None in color:
                raise ValueError("Expected predicted Lab, delta E method and value together")
        elif not (self.predicted_native or self.native_residuals):
            raise ValueError("Expected a native or Lab prediction")
        return self


class Measurement(_Fields):
    schema_id: Literal["lumina.measurement/v1"] = Field(alias="schema")
    source_scope: Text
    op_id: Text
    captured_at: Text
    device: _Device
    optics: Optics
    calibration_ref: str | None = None
    observations: list[Observation] = Field(default_factory=list)
    fitted: dict[str, Any] | None = None
    job_id: Text | None = None
    kind: Literal["backing_calibration", "backing_pair_create", "backing_remeasure", "material_capture",
                  "recipe_validation", "inbox"] | None = None
    material: _Material | None = None
    specimen: Specimen | None = None
    backing_ref: BackingRef | None = None
    side: Side | None = None
    backing: dict[str, Any] | None = None
    layers: list[_Layer] | None = None
    substrate: Text | dict[str, Any] | None = None
    measured_lab: Lab | None = None
    prediction: _Prediction | None = None
    allow_source_override: bool = False

    @property
    def target(self) -> str:
        return self.kind if self.job_id and self.kind else "inbox"

    @cached_property
    def backing_anchors(self) -> dict[str, Readings]:
        """Select the bare plaques by role, independently of gradient row order."""
        if (self.backing or {}).get("thickness_mm") != 3:
            raise ValueError("Expected a 3 mm backing")
        anchors = {}
        for row in self.observations:
            thickness, side = row.placement(self.specimen)
            role = row.sample_role or ""
            if role.startswith("bare_") or (not role and thickness == 0):
                side = side or self.side
                if not side or side in anchors or thickness not in (None, 0) or not row.reflectance_ratio:
                    raise ValueError("Expected one bare reflectance anchor per side with 0 mm of material")
                anchors[side] = row.reflectance_ratio
            elif thickness is None or thickness <= 0 or role.startswith("material_over_"):
                raise ValueError("Expected positive gradient thickness on a backing")
        if not anchors or (self.side and set(anchors) != {self.side}):
            raise ValueError("Missing or mismatched bare backing side")
        if self.target == "backing_remeasure" and (not self.backing_ref or len(anchors) != 1):
            raise ValueError("Remeasure one side of the original backing_ref")
        return anchors

    @model_validator(mode="after")
    def check_capture(self) -> Measurement:
        datetime.fromisoformat(self.captured_at)
        if not self.observations and not self.fitted:
            raise ValueError("Expected observations or fitted")
        if self.fitted is not None:
            for field in ("parameter_model", "color_space"):
                if field in self.fitted and not (isinstance(self.fitted[field], str) and self.fitted[field].strip()):
                    raise ValueError(f"fitted.{field} must be a non-empty string")
            raw_params = self.fitted.get("parameters")
            has_params = isinstance(raw_params, dict)
            has_ekc = all(key in self.fitted for key in ("E", "k", "C0"))
            if not self.observations and not (has_params or has_ekc):
                raise ValueError("Fitted payload without observations requires parameters or E/k/C0")
            fitted_substrates = self.fitted.get("fitted_substrates")
            if fitted_substrates is not None and not isinstance(fitted_substrates, dict):
                raise ValueError("fitted.fitted_substrates must be an object")
            if has_params:
                channels = raw_params.get("channels")
                substrates = raw_params.get("substrates")
                if not isinstance(channels, list) or not channels:
                    raise ValueError("fitted.parameters.channels must be a non-empty list")
                if substrates is not None and not isinstance(substrates, list):
                    raise ValueError("fitted.parameters.substrates must be a list")
                lengths = set()
                for idx, ch in enumerate(channels):
                    if not isinstance(ch, dict):
                        raise ValueError(f"fitted.parameters.channels[{idx}] must be an object")
                    lengths.add(_validate_vector(ch.get("E"), f"channels[{idx}].E"))
                    lengths.add(_validate_vector(ch.get("k"), f"channels[{idx}].k", positive=True))
                substrate_count = 0
                for idx, sub in enumerate(substrates or []):
                    if not isinstance(sub, dict):
                        raise ValueError(f"fitted.parameters.substrates[{idx}] must be an object")
                    lengths.add(_validate_vector(sub.get("C0"), f"substrates[{idx}].C0"))
                    substrate_count += 1
                if isinstance(fitted_substrates, dict):
                    for key, sub in fitted_substrates.items():
                        if not isinstance(sub, dict):
                            raise ValueError(f"fitted.fitted_substrates[{key!r}] must be an object")
                        lengths.add(_validate_vector(sub.get("C0"), f"fitted_substrates[{key!r}].C0"))
                        substrate_count += 1
                if substrate_count == 0:
                    raise ValueError("fitted parameters must include at least one substrate C0")
                if len(lengths) != 1:
                    raise ValueError("fitted.parameters channel and substrate vector lengths must match")
            if has_ekc:
                lengths = {
                    _validate_vector(self.fitted["E"], "fitted.E"),
                    _validate_vector(self.fitted["k"], "fitted.k", positive=True),
                    _validate_vector(self.fitted["C0"], "fitted.C0"),
                }
                if isinstance(fitted_substrates, dict):
                    for key, sub in fitted_substrates.items():
                        if not isinstance(sub, dict):
                            raise ValueError(f"fitted.fitted_substrates[{key!r}] must be an object")
                        lengths.add(_validate_vector(sub.get("C0"), f"fitted_substrates[{key!r}].C0"))
                if len(lengths) != 1:
                    raise ValueError("fitted E, k, and C0 channel lengths must match")
            elif not has_params and isinstance(fitted_substrates, dict):
                for key, sub in fitted_substrates.items():
                    if not isinstance(sub, dict):
                        raise ValueError(f"fitted.fitted_substrates[{key!r}] must be an object")
                    _validate_vector(sub.get("C0"), f"fitted_substrates[{key!r}].C0")
        counts = {len(values) for row in self.observations
                  for values in (row.reflectance_ratio, row.transmittance_ratio) if values}
        if self.optics.centres_nm:
            counts.add(len(self.optics.centres_nm))
        if self.prediction:
            counts.update(len(values) for values in
                          (self.prediction.predicted_native, self.prediction.native_residuals) if values)
        if len(counts) > 1:
            raise ValueError("Optical channel counts differ")
        if self.target in ("backing_calibration", "backing_pair_create", "backing_remeasure"):
            self.backing_anchors
        elif self.target == "material_capture":
            if not self.material:
                raise ValueError("A material_capture job requires material metadata")
            for row in self.observations:
                thickness, side = row.placement(self.specimen)
                if thickness is None or (self.backing_ref and row.reflectance_ratio and not side):
                    raise ValueError("Expected specimen thickness and a slot for paired backings")
        elif self.target == "recipe_validation":
            if not (self.layers and self.observations and (self.substrate or self.backing_ref)):
                raise ValueError("Expected layers, substrate or backing_ref and readings")
            if self.measured_lab or (self.prediction and self.prediction.predicted_lab):
                if not (self.measured_lab and self.optics.illuminant and self.optics.observer):
                    raise ValueError("Expected measured Lab with illuminant/observer")
        return self
