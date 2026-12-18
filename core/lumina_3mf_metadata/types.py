"""Immutable domain types and constants for Lumina 3MF material metadata.

Pure Python Layer 1 definitions with zero host, filesystem, or framework dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

LUMINA_MATERIALS_SCHEMA: str = "lumina.3mf.materials"
LUMINA_MATERIALS_SCHEMA_VERSION: int = 2
LUMINA_MATERIALS_PART_PATH: str = "Metadata/lumina_materials.json"
LUMINA_MATERIALS_INTERNAL_PATH: str = "/Metadata/lumina_materials.json"
LUMINA_MATERIALS_MEDIA_TYPE: str = "application/json"
LUMINA_MATERIALS_MAX_BYTES: int = 256 * 1024  # 256 KiB uncompressed UTF-8 limit

STAGE_A_MODEL_ID: str = "stage_a_ek.v1"
LINEAR_SRGB_SPACE: str = "linear_srgb"
MAX_SLOTS: int = 4096
MAX_ID_LENGTH: int = 128
MAX_LABEL_LENGTH: int = 160
MAX_JSON_NESTING_DEPTH: int = 32


def freeze_json_value(value: Any) -> Any:
    """Recursively convert mutable dicts/lists into read-only MappingProxyType/tuple."""
    if isinstance(value, MappingProxyType):
        return value
    if isinstance(value, Mapping):
        return MappingProxyType({k: freeze_json_value(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(freeze_json_value(v) for v in value)
    if isinstance(value, tuple):
        return tuple(freeze_json_value(v) for v in value)
    return value


class ValidationError(ValueError):
    """Raised when a Lumina 3MF materials payload violates protocol rules."""

    def __init__(self, message: str, *, code: str = "validation_error", path: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.path = path


class MaterialIdentityConflictError(ValueError):
    """Raised when one exported slot name maps to conflicting material revisions."""


@dataclass(frozen=True)
class MaterialRef:
    """Immutable revision reference for an identified material."""

    material_id: str
    revision_id: str
    content_hash: str | None = None
    package_sha256: str | None = None


@dataclass(frozen=True)
class StageAOpticalProfile:
    """Stage A Beer-Lambert optical profile in linear sRGB.

    ``E``, ``white_c0`` and ``black_c0`` accept any finite non-negative numbers
    (including values > 1.0 for fluorescent or high-luminance calibrations).
    ``k_per_mm`` accepts any finite strictly positive numbers with no upper cap.
    """

    E: tuple[float, float, float]
    k_per_mm: tuple[float, float, float]
    white_c0: tuple[float, float, float]
    black_c0: tuple[float, float, float]
    model: str = STAGE_A_MODEL_ID
    space: str = LINEAR_SRGB_SPACE


@dataclass(frozen=True)
class NativeSlotFields:
    """Native slicer filament fields copied verbatim from the final slot table."""

    filament_type: str | None = None
    filament_settings_id: str | None = None
    filament_ids: str | None = None
    filament_colour: str | None = None

    def is_empty(self) -> bool:
        """Return True when no native field has a non-empty value."""
        return not any(
            (
                self.filament_type,
                self.filament_settings_id,
                self.filament_ids,
                self.filament_colour,
            )
        )

    def to_dict(self) -> dict[str, str]:
        """Return a whitelisted dictionary containing only populated fields."""
        result: dict[str, str] = {}
        if self.filament_type is not None:
            result["filament_type"] = self.filament_type
        if self.filament_settings_id is not None:
            result["filament_settings_id"] = self.filament_settings_id
        if self.filament_ids is not None:
            result["filament_ids"] = self.filament_ids
        if self.filament_colour is not None:
            result["filament_colour"] = self.filament_colour
        return result


@dataclass(frozen=True)
class SlotMetadata:
    """One 1-based slot declaration inside ``Metadata/lumina_materials.json``."""

    slot_1based: int
    role: str
    native: NativeSlotFields
    ref: MaterialRef | None = None
    profile: StageAOpticalProfile | Mapping[str, Any] | None = None
    label: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.profile, Mapping):
            object.__setattr__(self, "profile", freeze_json_value(self.profile))


@dataclass(frozen=True)
class LuminaMaterialsDocument:
    """Validated v2 ``Metadata/lumina_materials.json`` document."""

    mode: str
    slot_count: int
    slots: tuple[SlotMetadata, ...]
    schema: str = LUMINA_MATERIALS_SCHEMA
    schema_version: int = LUMINA_MATERIALS_SCHEMA_VERSION


@dataclass(frozen=True)
class BuildResult:
    """Outcome of building validated v2 JSON bytes for a 3MF export."""

    payload_bytes: bytes | None
    document: LuminaMaterialsDocument | None = None
    omitted_reason: str | None = None
    degraded_steps: tuple[str, ...] = ()


@dataclass(frozen=True)
class ParsedMaterialsResult:
    """Outcome of decoding ``Metadata/lumina_materials.json`` bytes."""

    format_version: str  # "v2", "v1", or "unknown"
    schema_version: int | None
    document: LuminaMaterialsDocument | None = None
    v1_payload: Mapping[str, Any] | None = None
    raw_payload: Mapping[str, Any] | None = None
    warning: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.v1_payload, Mapping):
            object.__setattr__(self, "v1_payload", freeze_json_value(self.v1_payload))
        if isinstance(self.raw_payload, Mapping):
            object.__setattr__(self, "raw_payload", freeze_json_value(self.raw_payload))


@dataclass(frozen=True)
class MaterialExportIdentity:
    """Material revision and shareable optical snapshot carried from selection to export."""

    material_id: str | None = None
    revision_id: str | None = None
    content_hash: str | None = None
    package_sha256: str | None = None
    profile: StageAOpticalProfile | None = None
    display_label: str | None = None
    allow_profile_export: bool = False
    source_slot_key: str | None = None
    profile_disabled_reason: str | None = None

    def to_material_ref(self) -> MaterialRef | None:
        """Return a valid MaterialRef when revision identity and at least one digest exist."""
        if not self.material_id or not self.revision_id:
            return None
        if not self.content_hash and not self.package_sha256:
            return None
        return MaterialRef(
            material_id=self.material_id,
            revision_id=self.revision_id,
            content_hash=self.content_hash,
            package_sha256=self.package_sha256,
        )

    def identity_fingerprint(self) -> tuple[str | None, str | None, str | None, str | None]:
        """Return the canonical identity tuple used to detect same-name revision conflicts."""
        return (
            self.material_id,
            self.revision_id,
            self.content_hash,
            self.package_sha256,
        )
