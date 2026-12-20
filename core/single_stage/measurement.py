"""Workshop measurement v1. Validate the payload without discarding device extensions."""

from __future__ import annotations

from datetime import datetime
from math import isfinite
from pathlib import PureWindowsPath
import re
from typing import Annotated, Any, Literal

_HTTP_URL_RE = re.compile(r"https?://[^\s'\"()\[\]]+", re.IGNORECASE)
_LOCAL_PATH_RE = re.compile(
    r"(^|[\s'\"(\[=:])((?:/[^\s'\")\]])|~/|file:|[A-Za-z]:[\\/]|\\\\[^\s'\"()\[\]\\]+\\|\.\./|\.\.\\)"
)


def contains_local_path(text: str) -> bool:
    scrubbed = _HTTP_URL_RE.sub(" ", text)
    return bool(
        scrubbed.startswith(("/", "~/", "file:", "../", "..\\"))
        or PureWindowsPath(scrubbed).drive
        or _LOCAL_PATH_RE.search(scrubbed)
    )


def _validate_vector(values: Any, label: str, *, positive: bool = False) -> int:
    if not isinstance(values, list) or not values:
        raise ValueError(f"{label} must be a non-empty list of finite numbers")
    for item in values:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not isfinite(item):
            raise ValueError(f"{label} entries must be finite numbers")
        if (positive and item <= 0) or (not positive and item < 0):
            raise ValueError(f"{label} entries must be {'positive' if positive else 'non-negative'}")
    return len(values)

from pydantic import BaseModel, ConfigDict, Field, model_validator

Side = Literal["white", "black"]
Text = Annotated[str, Field(pattern=r"\S")]
Ratio = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Readings = Annotated[list[Ratio], Field(min_length=1)]
Lab = Annotated[list[float], Field(min_length=3, max_length=3)]


class _Fields(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow", allow_inf_nan=False)


class Optics(_Fields):
    unit: Literal["reflectance_ratio"]
    channel_kind: Text
    geometry: Text
    centres_nm: Readings | None = None
    illuminant: Text | None = None
    observer: Text | None = None
    response_curve_ref: Text | None = None


class Specimen(_Fields):
    thickness_mm: Ratio
    backing_slot: Side | None = None


class Observation(_Fields):
    reflectance_ratio: Readings
    specimen: Specimen | None = None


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
        ref = optics.get("response_curve_ref")
        if isinstance(ref, str) and contains_local_path(ref):
            optics.pop("response_curve_ref", None)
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
    predicted_lab: Lab
    delta_e_method: Text
    delta_e: Ratio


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
    kind: Literal["backing_pair_create", "backing_remeasure", "material_capture",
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

    @model_validator(mode="after")
    def check_capture(self) -> Measurement:
        datetime.fromisoformat(self.captured_at)
        if not self.observations and not self.fitted:
            raise ValueError("Expected observations or fitted")
        if self.fitted is not None:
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
        counts = {len(row.reflectance_ratio) for row in self.observations}
        if self.optics.centres_nm:
            counts.add(len(self.optics.centres_nm))
        if len(counts) > 1:
            raise ValueError("Optical channel counts differ")
        if self.target in ("backing_pair_create", "backing_remeasure"):
            if not self.side or len(self.observations) != 1 or (self.backing or {}).get("thickness_mm") != 3:
                raise ValueError("Measure one side of a bare 3 mm backing")
            specimens = [item for item in (self.specimen, self.observations[0].specimen) if item]
            if not specimens or any(s.thickness_mm != 0 or s.backing_slot not in (None, self.side) for s in specimens):
                raise ValueError("A bare backing has 0 mm of material on the measured side")
            if self.target == "backing_remeasure" and not self.backing_ref:
                raise ValueError("Missing original backing_ref")
        elif self.target == "material_capture":
            if not self.material:
                raise ValueError("A material_capture job requires material metadata")
            for row in self.observations:
                specimen = row.specimen or self.specimen
                if not specimen or (self.backing_ref and not specimen.backing_slot):
                    raise ValueError("Expected specimen thickness and a slot for paired backings")
        elif self.target == "recipe_validation":
            if not (self.layers and self.observations and (self.substrate or self.backing_ref)
                    and self.measured_lab and self.optics.illuminant and self.optics.observer):
                raise ValueError("Expected layers, substrate or backing_ref, readings and Lab with illuminant/observer")
        return self
