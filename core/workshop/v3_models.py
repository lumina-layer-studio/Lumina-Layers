"""Independent Workshop v3 manifest and signed v3 registry index models.

Kept strictly separate from ``core/workshop/models.py`` (v1/v2 ``registry-v1``)
so existing v1/v2 hosts, packages (e.g. ``kolvum.probe 1.0.1`` and
``community.lumina-imtvec 3.0.2``), and indexes remain 100% compatible.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .models import (
    MODULE_ID_PATTERN,
    LocalizedText,
    LuminaVersionRange,
    RegistryRevocation,
    compare_semver,
    validate_semver,
)
from .serial_hello import DEVICE_MODEL_PATTERN

WORKSHOP_V3_MANIFEST_VERSION = 3
WORKSHOP_V3_SCHEMA_VERSION = 3
HOST_NATIVE_API_VERSION = "1.0.0"
REQUIRED_V3_REVIEW_SCOPE = "native-frontend"
REQUIRED_HARDWARE_MATCH_REVIEW_SCOPES: frozenset[str] = frozenset(
    {"native-frontend", "hardware-match"}
)

MAX_HARDWARE_MATCH_MODELS = 16
SUPPORTED_V3_CAPABILITIES: frozenset[str] = frozenset(
    {
        "serial",
        "materials",
        "optical",
        "ui",
        "storage",
        "workflow/1",
    }
)
SUPPORTED_V3_SLOTS: frozenset[str] = frozenset(
    {
        "workspace.tab",
        "materials.tab",
        "converter.form",
        "converter.controls",
    }
)

_SAFE_RELATIVE_ENTRY_RE = re.compile(r"^(?!\.)(?!.*//)[A-Za-z0-9._/-]{1,200}$")
_FORBIDDEN_MODEL_CHARS_RE = re.compile(r"[*?^$()[\]{}|\\/:;\s<>\"']")


class ExtensibleV3Model(BaseModel):
    """v3 models ignore harmless unknown extension fields while strictly validating security fields."""

    model_config = ConfigDict(
        extra="ignore",
        frozen=True,
        populate_by_name=True,
    )


class NativeApiRange(ExtensibleV3Model):
    minimum: str = Field(alias="min")
    max_exclusive: str = Field(alias="maxExclusive")

    @field_validator("minimum", "max_exclusive")
    @classmethod
    def semver_only(cls, value: str) -> str:
        return validate_semver(value)

    @model_validator(mode="after")
    def range_ordered(self) -> "NativeApiRange":
        if compare_semver(self.max_exclusive, self.minimum) <= 0:
            raise ValueError("nativeApi.maxExclusive must exceed nativeApi.min")
        return self

    def supports(self, host_version: str = HOST_NATIVE_API_VERSION) -> bool:
        return (
            compare_semver(host_version, self.minimum) >= 0
            and compare_semver(host_version, self.max_exclusive) < 0
        )


class HardwareMatchDeclaration(ExtensibleV3Model):
    """Exact lowercase ASCII namespaced device_model list; no wildcards/regex/URLs/scripts."""

    device_models: tuple[str, ...] = Field(min_length=1, max_length=MAX_HARDWARE_MATCH_MODELS)

    @field_validator("device_models")
    @classmethod
    def validate_device_models(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        seen: set[str] = set()
        deduped: list[str] = []
        for raw in values:
            if not isinstance(raw, str) or not raw:
                raise ValueError("device_model must be a non-empty string")
            if len(raw) > 64:
                raise ValueError("device_model exceeds 64 characters")
            if _FORBIDDEN_MODEL_CHARS_RE.search(raw) is not None:
                raise ValueError("device_model contains forbidden characters")
            if "http" in raw and "://" in raw:
                raise ValueError("device_model must not be a URL")
            if DEVICE_MODEL_PATTERN.fullmatch(raw) is None:
                raise ValueError(f"invalid device_model namespace: {raw}")
            if raw in seen:
                raise ValueError(f"duplicate device_model: {raw}")
            seen.add(raw)
            deduped.append(raw)
        return tuple(deduped)


class V3ContributionDeclaration(ExtensibleV3Model):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    slot: Literal["workspace.tab", "materials.tab", "converter.form", "converter.controls"]
    title: LocalizedText | str
    required_capabilities: tuple[str, ...] = Field(default=(), alias="requiredCapabilities", max_length=16)


class WorkshopManifestV3(ExtensibleV3Model):
    manifest_version: Literal[3] = Field(alias="manifestVersion")
    id: str = Field(min_length=3, max_length=128)
    version: str
    name: LocalizedText | str
    entry: str = Field(default="index.js")
    native_api: NativeApiRange = Field(alias="nativeApi")
    required_capabilities: tuple[str, ...] = Field(
        default=(),
        alias="requiredCapabilities",
        max_length=16,
    )
    optional_capabilities: tuple[str, ...] = Field(
        default=(),
        alias="optionalCapabilities",
        max_length=16,
    )
    hardware_match: HardwareMatchDeclaration | None = Field(
        default=None,
        alias="hardwareMatch",
    )
    contributions: tuple[V3ContributionDeclaration, ...] = Field(
        default=(),
        max_length=32,
    )

    @field_validator("id")
    @classmethod
    def valid_module_id(cls, value: str) -> str:
        if MODULE_ID_PATTERN.fullmatch(value) is None:
            raise ValueError("invalid v3 module id")
        return value

    @field_validator("version")
    @classmethod
    def valid_version(cls, value: str) -> str:
        return validate_semver(value)

    @field_validator("entry")
    @classmethod
    def valid_entry_path(cls, value: str) -> str:
        if ".." in value.split("/") or _SAFE_RELATIVE_ENTRY_RE.fullmatch(value) is None:
            raise ValueError("entry must be a safe relative module path")
        if not value.endswith((".js", ".mjs")):
            raise ValueError("v3 entry must be an ES module (.js or .mjs)")
        return value


class RegistryV3Version(ExtensibleV3Model):
    version: str
    release_tag: str = Field(alias="releaseTag", min_length=2, max_length=160)
    asset_name: str = Field(alias="assetName", min_length=1, max_length=240)
    download_url: str = Field(alias="downloadUrl", min_length=1, max_length=2048)
    asset_bytes: int = Field(alias="assetBytes", gt=0, le=100 * 1024 * 1024)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_sha256: str = Field(alias="manifestSha256", pattern=r"^[0-9a-f]{64}$")
    native_api: NativeApiRange = Field(alias="nativeApi")
    lumina_version: LuminaVersionRange = Field(alias="luminaVersion")
    required_capabilities: tuple[str, ...] = Field(
        default=(),
        alias="requiredCapabilities",
        max_length=16,
    )
    platforms: tuple[str, ...] = Field(default=("darwin", "win32", "linux", "web"), max_length=8)
    hardware_match: HardwareMatchDeclaration | None = Field(default=None, alias="hardwareMatch")
    review_scope: tuple[str, ...] = Field(default=(), alias="reviewScope", max_length=8)
    state: Literal["active", "deprecated", "blocked"]
    revocation: RegistryRevocation | None = None

    @field_validator("version")
    @classmethod
    def valid_version(cls, value: str) -> str:
        return validate_semver(value)

    @field_validator("download_url")
    @classmethod
    def valid_https_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("downloadUrl must be a clean HTTPS URL")
        return value

    @model_validator(mode="after")
    def consistent_state(self) -> "RegistryV3Version":
        if self.release_tag != f"v{self.version}":
            raise ValueError("releaseTag must equal v<version>")
        if self.state == "blocked" and self.revocation is None:
            raise ValueError("blocked version requires revocation")
        if self.state != "blocked" and self.revocation is not None:
            raise ValueError("only blocked versions may carry revocation")
        return self


class RegistryV3Module(ExtensibleV3Model):
    module_id: str = Field(alias="moduleId", min_length=3, max_length=128)
    repository: str = Field(min_length=1, max_length=500)
    official: bool = False
    publisher: str = Field(min_length=1, max_length=200)
    name: LocalizedText
    summary: LocalizedText
    versions: tuple[RegistryV3Version, ...] = Field(min_length=1, max_length=200)

    @field_validator("module_id")
    @classmethod
    def valid_module_id(cls, value: str) -> str:
        if MODULE_ID_PATTERN.fullmatch(value) is None:
            raise ValueError("invalid moduleId")
        return value


class RegistryV3RevocationEntry(ExtensibleV3Model):
    module_id: str = Field(alias="moduleId", min_length=3, max_length=128)
    version: str
    reason_code: str = Field(alias="reasonCode", min_length=2, max_length=80)
    severity: Literal["low", "medium", "high", "critical"]
    revoked_at_sequence: int = Field(alias="revokedAtSequence", ge=1)
    restored_at_sequence: int | None = Field(default=None, alias="restoredAtSequence", ge=1)

    @field_validator("version")
    @classmethod
    def valid_version(cls, value: str) -> str:
        return validate_semver(value)


class RegistryV3Index(ExtensibleV3Model):
    schema_version: Literal[3] = Field(alias="schemaVersion")
    sequence: int = Field(ge=1)
    generated_at: datetime = Field(alias="generatedAt")
    modules: tuple[RegistryV3Module, ...] = Field(default=(), max_length=5000)
    revocations: tuple[RegistryV3RevocationEntry, ...] = Field(default=(), max_length=20000)


def check_v3_capabilities_supported(required_capabilities: tuple[str, ...]) -> list[str]:
    """Return any unknown required capabilities that must block activation."""

    return [cap for cap in required_capabilities if cap not in SUPPORTED_V3_CAPABILITIES]
