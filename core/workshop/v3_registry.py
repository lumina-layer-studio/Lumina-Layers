"""Simple Workshop v3 Registry JSON cache and neutral hardwareMatch engine."""

from __future__ import annotations

import os
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from .errors import WorkshopRegistryError
from .models import compare_semver, semver_sort_key
from .registry_client import _parse_json_object
from .v3_models import (
    HOST_NATIVE_API_VERSION,
    RegistryV3Index,
    RegistryV3Version,
    check_v3_capabilities_supported,
)


MAX_V3_INDEX_BYTES = 8 * 1024 * 1024
DEFAULT_HOST_LUMINA_VERSION = "2.0.1"


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=os.fspath(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(os.fspath(tmp_path), os.fspath(path))
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def parse_v3_index(payload: bytes) -> RegistryV3Index:
    """Parse a Workshop v3 index JSON (silently ignoring unknown/legacy fields)."""

    if len(payload) > MAX_V3_INDEX_BYTES:
        raise WorkshopRegistryError("v3 Registry index exceeds size limit")
    raw = _parse_json_object(payload, label="v3 Registry index")
    try:
        return RegistryV3Index.model_validate(raw)
    except ValidationError as exc:
        raise WorkshopRegistryError(f"v3 Registry index failed validation: {exc}") from exc


@dataclass(frozen=True, slots=True)
class InstalledV3Snapshot:
    module_id: str
    version: str
    source: str  # "registry" | "local-dev" | "github" | "local"
    enabled: bool
    hardware_models: tuple[str, ...] = ()
    required_capabilities: tuple[str, ...] = ()
    entry: str | None = None
    last_verified_at: str | None = None


@dataclass(frozen=True, slots=True)
class HardwareMatchCandidate:
    module_id: str
    publisher: str
    name_zh: str
    name_en: str
    summary_zh: str
    summary_en: str
    version: str
    installed: bool
    installed_version: str | None
    enabled: bool
    update_required: bool
    same_context_code_warning: bool
    required_capabilities: tuple[str, ...]
    device_hint_match: bool
    action: str  # "connect" | "enable_and_connect" | "update_and_connect" | "install_and_connect" | "offline_install_later"
    last_verified_at: str | None


@dataclass(frozen=True, slots=True)
class V3RegistryLoadResult:
    index: RegistryV3Index
    source: str  # "cache" | "remote"
    loaded_at: str


class WorkshopV3RegistryStore:
    """Simple cached store for ``registry-v3.json``."""

    def __init__(self, *, cache_dir: Path) -> None:
        self._cache_dir = Path(cache_dir)
        self._lock = threading.RLock()

    @property
    def index_path(self) -> Path:
        return self._cache_dir / "registry-v3.json"

    def save_snapshot(self, index_bytes: bytes) -> V3RegistryLoadResult:
        """Validate and cache a ``registry-v3.json`` payload."""

        index = parse_v3_index(index_bytes)
        loaded_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        with self._lock:
            _atomic_write(self.index_path, index_bytes)
        return V3RegistryLoadResult(index=index, source="remote", loaded_at=loaded_at)

    def load_cached(self) -> V3RegistryLoadResult | None:
        """Load the locally cached ``registry-v3.json``, or ``None`` if absent/corrupt."""

        with self._lock:
            if not self.index_path.is_file():
                return None
            try:
                raw = self.index_path.read_bytes()
                index = parse_v3_index(raw)
                mtime = datetime.fromtimestamp(
                    self.index_path.stat().st_mtime,
                    tz=timezone.utc,
                ).isoformat(timespec="seconds").replace("+00:00", "Z")
                return V3RegistryLoadResult(index=index, source="cache", loaded_at=mtime)
            except (WorkshopRegistryError, OSError):
                return None


def _lumina_version_supports(ver_range: object, host_lumina_version: str) -> bool:
    minimum = getattr(ver_range, "minimum", None)
    if isinstance(minimum, str) and minimum and compare_semver(host_lumina_version, minimum) < 0:
        return False
    max_exc = getattr(ver_range, "max_exclusive", None) or getattr(ver_range, "maximum", None)
    if isinstance(max_exc, str) and max_exc and compare_semver(host_lumina_version, max_exc) >= 0:
        return False
    return True


def _version_supports_model(
    version: RegistryV3Version,
    *,
    device_model: str,
    platform: str,
    host_native_api: str,
    host_lumina_version: str,
) -> bool:
    if version.hardware_match is None:
        return False
    if device_model not in version.hardware_match.device_models:
        return False
    if platform not in version.platforms:
        return False
    if not version.native_api.supports(host_native_api):
        return False
    if not _lumina_version_supports(version.lumina_version, host_lumina_version):
        return False
    if check_v3_capabilities_supported(version.required_capabilities):
        return False
    return version.state == "active"


def match_hardware_candidates(
    *,
    device_model: str,
    plugin_id_hint: str | None = None,
    index: RegistryV3Index | None = None,
    installed: Mapping[str, InstalledV3Snapshot] = {},
    platform: str = "darwin",
    host_native_api: str = HOST_NATIVE_API_VERSION,
    host_lumina_version: str = DEFAULT_HOST_LUMINA_VERSION,
    online: bool = True,
    last_verified_at: str | None = None,
) -> list[HardwareMatchCandidate]:
    """Return neutral, alphabetically sorted hardware match candidates."""

    if index is None:
        return []

    candidates: dict[str, HardwareMatchCandidate] = {}

    for mod in index.modules:
        inst = installed.get(mod.module_id)
        inst_is_registry = inst is not None and inst.source == "registry"

        if inst_is_registry and inst is not None:
            inst_reg_ver = next((v for v in mod.versions if v.version == inst.version), None)
            if (
                inst_reg_ver is not None
                and inst_reg_ver.hardware_match is not None
                and device_model in inst_reg_ver.hardware_match.device_models
                and platform in inst_reg_ver.platforms
                and inst_reg_ver.native_api.supports(host_native_api)
                and _lumina_version_supports(inst_reg_ver.lumina_version, host_lumina_version)
                and not check_v3_capabilities_supported(inst_reg_ver.required_capabilities)
            ):
                action = "connect" if inst.enabled else "enable_and_connect"
                candidates[mod.module_id] = HardwareMatchCandidate(
                    module_id=mod.module_id,
                    publisher=mod.publisher,
                    name_zh=mod.name.zh_cn,
                    name_en=mod.name.en_us,
                    summary_zh=mod.summary.zh_cn,
                    summary_en=mod.summary.en_us,
                    version=inst.version,
                    installed=True,
                    installed_version=inst.version,
                    enabled=inst.enabled,
                    update_required=False,
                    same_context_code_warning=True,
                    required_capabilities=inst_reg_ver.required_capabilities,
                    device_hint_match=(plugin_id_hint == mod.module_id),
                    action=action,
                    last_verified_at=inst.last_verified_at or last_verified_at,
                )
                continue

        eligible_versions = [
            ver
            for ver in mod.versions
            if _version_supports_model(
                ver,
                device_model=device_model,
                platform=platform,
                host_native_api=host_native_api,
                host_lumina_version=host_lumina_version,
            )
        ]
        if not eligible_versions:
            continue

        best = max(eligible_versions, key=lambda v: semver_sort_key(v.version))
        if inst_is_registry and inst is not None:
            cmp_ver = compare_semver(best.version, inst.version)
            if cmp_ver <= 0:
                continue
            update_required = True
        else:
            update_required = False

        if not online:
            action = "offline_install_later"
        elif update_required:
            action = "update_and_connect"
        else:
            action = "install_and_connect"

        candidates[mod.module_id] = HardwareMatchCandidate(
            module_id=mod.module_id,
            publisher=mod.publisher,
            name_zh=mod.name.zh_cn,
            name_en=mod.name.en_us,
            summary_zh=mod.summary.zh_cn,
            summary_en=mod.summary.en_us,
            version=best.version,
            installed=bool(inst_is_registry),
            installed_version=inst.version if inst_is_registry and inst else None,
            enabled=bool(inst.enabled) if inst_is_registry and inst else False,
            update_required=update_required,
            same_context_code_warning=True,
            required_capabilities=best.required_capabilities,
            device_hint_match=(plugin_id_hint == mod.module_id),
            action=action,
            last_verified_at=last_verified_at,
        )

    return sorted(candidates.values(), key=lambda c: c.module_id)
