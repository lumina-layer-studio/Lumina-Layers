"""Local sync index, revision history, refresh lock, and status cache."""

from __future__ import annotations

import errno
import math
import weakref
import json
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Collection, Iterator, Mapping, Sequence

from core.filament_display import filament_display
from core.errors import MaterialSyncBusyError
from . import material_files, material_package

_MATERIAL_REGISTRY_AMBIGUOUS_LOCAL_MATCH_FAILURE_DETAIL = (
    "ambiguous_local_match: Local content cannot be matched to one Registry material "
    "unambiguously; automatic installation was skipped."
)

_MATERIAL_SYNC_INDEX_SCHEMA_VERSION = "1.0"

_MATERIAL_SYNC_REFRESH_LOCK_FILENAME = "refresh.lock"

_MATERIAL_SYNC_LOCK_WAIT_SECONDS = 15.0


class _MaterialSyncLockState:
    """One thread owner and one kernel descriptor per canonical library path."""

    def __init__(self) -> None:
        self.rlock = threading.RLock()
        self.depth = 0
        self.fd: int | None = None


_MATERIAL_SYNC_LOCK_GUARD = threading.Lock()
_MATERIAL_SYNC_LOCK_STATES: weakref.WeakValueDictionary[str, _MaterialSyncLockState] = weakref.WeakValueDictionary()

_MATERIAL_SYNC_INDEX_WRITE_GUARD = threading.Lock()
_MATERIAL_SYNC_INDEX_WRITE_LOCKS: dict[str, threading.RLock] = {}


def _material_sync_index_write_lock(target_root: Path) -> threading.RLock:
    try:
        canonical = os.path.normcase(str(target_root.resolve()))
    except OSError:
        canonical = os.path.normcase(str(target_root.absolute()))
    with _MATERIAL_SYNC_INDEX_WRITE_GUARD:
        lock = _MATERIAL_SYNC_INDEX_WRITE_LOCKS.get(canonical)
        if lock is None:
            lock = threading.RLock()
            _MATERIAL_SYNC_INDEX_WRITE_LOCKS[canonical] = lock
        return lock

_MATERIAL_SYNC_STATUS_CACHE_TTL_S = 5 * 60

_MATERIAL_REGISTRY_ETAG_MAX_BYTES = 1024

_MATERIAL_SYNC_STATUS_CACHE_LOCK = threading.RLock()

_MATERIAL_SYNC_STATUS_CACHE: dict[str, dict[str, Any]] = {}


def _clean_contributor_name(value: Any) -> str | None:
    """Return a trimmed contributor name, ignoring empty or no-attribution placeholders.
    返回去除首尾空白的贡献者名称，忽略空值与明确无署名占位标记。
    """
    return material_files.clean_contributor_name(value)


def _resolve_sync_display(
    display: Any,
    calibration_provenance: Any = None,
) -> dict[str, Any]:
    """Normalize sync display metadata and fall back to calibration provenance contributor.
    规范化同步展示元数据；若缺少贡献者署名，则回退读取校准来源中的校准者名称。
    """
    normalized = filament_display(display)
    contributor = (
        _clean_contributor_name(normalized.get("contributor_name"))
        or _clean_contributor_name(normalized.get("author"))
    )
    if contributor is None and isinstance(calibration_provenance, dict):
        contributor = _clean_contributor_name(
            calibration_provenance.get("calibrator_display_name")
        )
    if contributor is not None:
        normalized["contributor_name"] = contributor
    else:
        normalized.pop("contributor_name", None)
    if _clean_contributor_name(normalized.get("author")) is None:
        normalized.pop("author", None)
    return normalized


def _empty_material_sync_index() -> dict[str, Any]:
    return {
        "schema_version": _MATERIAL_SYNC_INDEX_SCHEMA_VERSION,
        "last_sync_at": None,
        "registries": {},
        "installed": {},
        "revisions": {},
        "local_overrides": {},
        "catalog_validators": {},
    }


def _strict_json_object_pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON object key in sync index: {key!r}")
        obj[key] = value
    return obj


def _parse_material_sync_index_bytes(raw_bytes: bytes | None) -> tuple[dict[str, Any], str]:
    if raw_bytes is None:
        return _empty_material_sync_index(), "missing"
    try:
        index = json.loads(
            raw_bytes.decode("utf-8"),
            object_pairs_hook=_strict_json_object_pairs_hook,
        )
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return _empty_material_sync_index(), "invalid"
    if not isinstance(index, dict):
        return _empty_material_sync_index(), "invalid"
    for mapping_key in ("registries", "installed", "revisions", "local_overrides", "catalog_validators"):
        if mapping_key in index and not isinstance(index[mapping_key], dict):
            return _empty_material_sync_index(), "invalid"
    installed_map = index.get("installed")
    if isinstance(installed_map, dict):
        for installed_entry in installed_map.values():
            if not isinstance(installed_entry, dict):
                return _empty_material_sync_index(), "invalid"
    revisions_map = index.get("revisions")
    if isinstance(revisions_map, dict):
        for material_revisions in revisions_map.values():
            if not isinstance(material_revisions, dict):
                return _empty_material_sync_index(), "invalid"
            for revision_entry in material_revisions.values():
                if not isinstance(revision_entry, dict):
                    return _empty_material_sync_index(), "invalid"
    index.setdefault("schema_version", _MATERIAL_SYNC_INDEX_SCHEMA_VERSION)
    for mapping_key in ("registries", "installed", "revisions", "local_overrides", "catalog_validators"):
        if mapping_key not in index:
            index[mapping_key] = {}
    return index, "ready"


def _load_material_sync_index_with_state(
    target_root: Path,
    *,
    strict: bool = False,
) -> tuple[dict[str, Any], str]:
    index_path = target_root / "_sync" / "index.json"
    try:
        raw_bytes = index_path.read_bytes()
    except FileNotFoundError:
        return _empty_material_sync_index(), "missing"
    except OSError:
        if strict:
            raise
        return _empty_material_sync_index(), "invalid"
    index, state = _parse_material_sync_index_bytes(raw_bytes)
    if strict and state != "ready":
        raise ValueError(f"Material sync index is invalid: {index_path}")
    return index, state


def _load_material_sync_index(
    target_root: Path,
    *,
    strict: bool = False,
) -> dict[str, Any]:
    index, _index_state = _load_material_sync_index_with_state(
        target_root,
        strict=strict,
    )
    return index


def _material_sync_signature(entry: dict[str, Any]) -> tuple[str, str] | None:
    local_directory = str(entry.get("local_directory") or "").strip()
    content_hash = str(entry.get("content_hash") or "").strip()
    if not local_directory or not content_hash:
        return None
    try:
        local_directory = material_files._normalize_relative_directory_name(local_directory)
    except ValueError:
        return None
    return local_directory, content_hash


_PUBLIC_CATALOG_CHANNELS: frozenset[str] = frozenset({"official", "community", "public"})
_PUBLIC_CATALOG_VISIBILITIES: frozenset[str] = frozenset({"", "public", "official", "community"})
_VERIFIED_PACKAGE_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def has_explicit_profile_export_denial(entry: Mapping[str, Any]) -> bool:
    """Return True when a sync entry or material archive explicitly forbids 3MF optical profile sharing."""
    channel = str(entry.get("channel") or "").strip().lower()
    if channel == "private":
        return True
    visibility = str(entry.get("visibility") or "").strip().lower()
    if visibility == "private":
        return True
    if (
        entry.get("public") is False
        or entry.get("allow_3mf_profile_export") is False
        or entry.get("profile_export_denied") is True
    ):
        return True
    return False


def _extract_profile_export_policy(entry: Mapping[str, Any] | None) -> dict[str, Any]:
    """Extract normalized 3MF profile export policy and visibility fields from a catalog/package entry."""
    if not isinstance(entry, Mapping):
        return {}
    policy: dict[str, Any] = {}
    channel = str(entry.get("channel") or "").strip().lower()
    if channel:
        policy["channel"] = channel
    visibility = str(entry.get("visibility") or "").strip().lower()
    if visibility:
        policy["visibility"] = visibility
    if isinstance(entry.get("public"), bool):
        policy["public"] = entry["public"]
    if isinstance(entry.get("allow_3mf_profile_export"), bool):
        policy["allow_3mf_profile_export"] = entry["allow_3mf_profile_export"]
    if isinstance(entry.get("profile_export_denied"), bool):
        policy["profile_export_denied"] = entry["profile_export_denied"]
    return policy


def _extract_explicit_denial_policy(entry: Mapping[str, Any] | None) -> dict[str, Any]:
    """Extract only explicit denial or private visibility/channel flags from a mapping."""
    if not isinstance(entry, Mapping):
        return {}
    denial: dict[str, Any] = {}
    if str(entry.get("channel") or "").strip().lower() == "private":
        denial["channel"] = "private"
    if str(entry.get("visibility") or "").strip().lower() == "private":
        denial["visibility"] = "private"
    if entry.get("public") is False:
        denial["public"] = False
    if entry.get("allow_3mf_profile_export") is False:
        denial["allow_3mf_profile_export"] = False
    if entry.get("profile_export_denied") is True:
        denial["profile_export_denied"] = True
    return denial


def _entry_satisfies_explicit_denials(
    entry: Any,
    required_denials: Mapping[str, Any],
) -> bool:
    """Return True when ``entry`` persists every explicit denial flag in ``required_denials``."""
    if not required_denials:
        return True
    if not isinstance(entry, Mapping):
        return False
    for key, expected in required_denials.items():
        actual = entry.get(key)
        if isinstance(expected, bool):
            if actual is not expected:
                return False
        else:
            if str(actual or "").strip().lower() != str(expected).strip().lower():
                return False
    return True


def _merge_profile_export_policy_monotonic(
    base: Mapping[str, Any],
    incoming: Mapping[str, Any] | None,
    *,
    allow_channel_override: bool = True,
) -> dict[str, Any]:
    """Merge incoming policy/visibility fields into ``base`` with strictest-wins monotonicity.

    Any explicit denial or private marker in either ``base`` or ``incoming`` always wins and
    can never be relaxed or whitewashed by missing or permissive fields.
    """
    merged = dict(base)
    if not isinstance(incoming, Mapping):
        return merged

    base_denied = has_explicit_profile_export_denial(base)
    base_channel = str(base.get("channel") or "").strip().lower()
    incoming_channel = str(incoming.get("channel") or "").strip().lower()
    if base_channel == "private" or incoming_channel == "private":
        merged["channel"] = "private"
    elif allow_channel_override and incoming_channel and not base_denied:
        merged["channel"] = incoming_channel

    base_visibility = str(base.get("visibility") or "").strip().lower()
    incoming_visibility = str(incoming.get("visibility") or "").strip().lower()
    if base_visibility == "private" or incoming_visibility == "private":
        merged["visibility"] = "private"
    elif incoming_visibility and not base_denied:
        merged["visibility"] = incoming_visibility

    if base.get("public") is False or incoming.get("public") is False:
        merged["public"] = False
    elif isinstance(incoming.get("public"), bool) and not base_denied:
        merged["public"] = incoming["public"]

    if (
        base.get("allow_3mf_profile_export") is False
        or incoming.get("allow_3mf_profile_export") is False
    ):
        merged["allow_3mf_profile_export"] = False
    elif isinstance(incoming.get("allow_3mf_profile_export"), bool) and not base_denied:
        merged["allow_3mf_profile_export"] = incoming["allow_3mf_profile_export"]

    if (
        base.get("profile_export_denied") is True
        or incoming.get("profile_export_denied") is True
    ):
        merged["profile_export_denied"] = True
    elif isinstance(incoming.get("profile_export_denied"), bool) and not base_denied:
        merged["profile_export_denied"] = incoming["profile_export_denied"]

    return merged


def is_verified_public_catalog_revision(entry: Mapping[str, Any]) -> bool:
    """Return True only for affirmatively verified public catalog revisions without private/deny flags."""
    if has_explicit_profile_export_denial(entry):
        return False
    if entry.get("verified_public_catalog") is not True:
        return False
    source = str(entry.get("source") or "").strip().lower()
    if source not in {"catalog", "registry_adopted"}:
        return False
    channel = str(entry.get("channel") or "").strip().lower()
    if channel not in _PUBLIC_CATALOG_CHANNELS:
        return False
    visibility = str(entry.get("visibility") or "").strip().lower()
    if visibility not in _PUBLIC_CATALOG_VISIBILITIES:
        return False
    return True


def catalog_material_source(entry: dict[str, Any]) -> str | None:
    """Return the catalog relationship recorded for a material's revision."""
    source = entry.get("source")
    if source in ("catalog", "registry_adopted"):
        return source
    channel = entry.get("channel")
    if (
        source in (None, "package")
        and isinstance(channel, str)
        and channel not in ("local", "manual")
        and re.fullmatch(r"[a-z0-9_-]+", channel)
    ):
        return "catalog"
    return None


def _installed_package_identities(target_root: Path) -> dict[tuple[str, str], tuple[str, str, str, str | None]]:
    """Return unambiguous identities and catalog relationships for backup."""
    installed = _load_material_sync_index(target_root).get("installed")
    if not isinstance(installed, dict):
        return {}

    identities: dict[tuple[str, str], set[tuple[str, str, str, str | None]]] = {}
    for material_id, entry in installed.items():
        if not isinstance(entry, dict):
            continue
        signature = _material_sync_signature(entry)
        revision_id = entry.get("revision_id")
        if signature and material_id.strip() and isinstance(revision_id, str) and revision_id.strip():
            source = catalog_material_source(entry)
            channel = str(entry.get("channel") or "manual") if source else "manual"
            identities.setdefault(signature, set()).add((material_id, revision_id, channel, source))
    return {
        signature: next(iter(matches))
        for signature, matches in identities.items()
        if len(matches) == 1
    }


def _local_material_sync_entries(target_root: Path, directories: list[Path] | None = None) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    if not target_root.exists():
        return entries
    root_resolved = target_root.resolve()
    if directories is None:
        directories = material_files._discover_saved_material_dirs(target_root)
    for material_dir in directories:
        try:
            package_manifest, _files_to_write = material_package._build_material_bundle_package_manifest(
                target_root=target_root,
                material_dir=material_dir,
            )
            local_directory = material_files._normalize_relative_directory_name(
                str(package_manifest.get("local_directory") or "")
            )
            resolved_material_dir = (target_root / Path(local_directory)).resolve()
            resolved_material_dir.relative_to(root_resolved)
        except (
            FileNotFoundError,
            OSError,
            TypeError,
            ValueError,
            json.JSONDecodeError,
            UnicodeDecodeError,
        ):
            continue
        display = package_manifest.get("display")
        display_payload = display if isinstance(display, dict) else {}
        revision_id = str(package_manifest.get("revision_id") or "")
        entries.append(
            {
                "material_id": str(package_manifest.get("material_id") or ""),
                "revision_id": revision_id,
                "content_hash": str(package_manifest.get("content_hash") or ""),
                "channel": "local",
                "source": "local",
                "local_directory": local_directory,
                "display_brand": str(display_payload.get("brand") or ""),
                "display_name": str(display_payload.get("material_name") or material_dir.name),
                "installed_at": None,
                "updated_at": None,
                "local_exists": resolved_material_dir.is_dir(),
                "material_file_exists": (resolved_material_dir / "material.json").is_file(),
                "available_revisions": [revision_id] if revision_id else [],
            }
        )
    return entries


def _material_sync_binding_projection(index: dict[str, Any]) -> dict[str, Any]:
    def project_entry(
        material_id: str,
        raw_entry: Any,
        *,
        revision_key: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(raw_entry, dict):
            return {
                "material_id": material_id,
                "revision_key": revision_key,
                "invalid_entry": raw_entry,
            }
        return {
            "material_id": material_id,
            "revision_key": revision_key,
            "revision_id": str(raw_entry.get("revision_id") or ""),
            "content_hash": str(raw_entry.get("content_hash") or ""),
            "channel": str(raw_entry.get("channel") or ""),
            "source": str(raw_entry.get("source") or ""),
            "catalog_source": catalog_material_source(raw_entry),
            "local_directory": str(raw_entry.get("local_directory") or ""),
            "visibility": str(raw_entry.get("visibility") or ""),
            "public": raw_entry.get("public") if isinstance(raw_entry.get("public"), bool) else None,
            "allow_3mf_profile_export": (
                raw_entry.get("allow_3mf_profile_export")
                if isinstance(raw_entry.get("allow_3mf_profile_export"), bool)
                else None
            ),
            "profile_export_denied": (
                raw_entry.get("profile_export_denied")
                if isinstance(raw_entry.get("profile_export_denied"), bool)
                else None
            ),
        }

    installed = index.get("installed")
    installed_projection = [
        project_entry(str(material_id), raw_entry)
        for material_id, raw_entry in (
            installed.items() if isinstance(installed, dict) else ()
        )
    ]
    installed_projection.sort(
        key=lambda entry: str(entry.get("material_id") or "").casefold()
    )

    revisions = index.get("revisions")
    revision_projection: list[dict[str, Any]] = []
    for material_id, raw_revisions in (
        revisions.items() if isinstance(revisions, dict) else ()
    ):
        if not isinstance(raw_revisions, dict):
            revision_projection.append(
                {
                    "material_id": str(material_id),
                    "invalid_revisions": raw_revisions,
                }
            )
            continue
        for revision_id, raw_entry in raw_revisions.items():
            revision_projection.append(
                project_entry(
                    str(material_id),
                    raw_entry,
                    revision_key=str(revision_id),
                )
            )
    revision_projection.sort(
        key=lambda entry: (
            str(entry.get("material_id") or "").casefold(),
            str(entry.get("revision_key") or "").casefold(),
        )
    )
    local_overrides = index.get("local_overrides")
    return {
        "installed": installed_projection,
        "revisions": revision_projection,
        "local_overrides": (
            local_overrides if isinstance(local_overrides, dict) else {}
        ),
    }


def _material_sync_local_state_descriptor(
    target_root: Path,
    *,
    index: dict[str, Any] | None = None,
    strict: bool = False,
) -> str:
    if index is None:
        index = _load_material_sync_index(target_root, strict=strict)
    local_entries: list[dict[str, Any]] = []
    if target_root.exists():
        for material_dir in material_files._discover_saved_material_dirs(target_root):
            try:
                package_manifest, _files_to_write = (
                    material_package._build_material_bundle_package_manifest(
                        target_root=target_root,
                        material_dir=material_dir,
                    )
                )
            except (
                FileNotFoundError,
                OSError,
                TypeError,
                ValueError,
                json.JSONDecodeError,
                UnicodeDecodeError,
            ):
                continue
            raw_files = package_manifest.get("files")
            file_records = [
                {
                    "path": str(record.get("path") or ""),
                    "role": str(record.get("role") or ""),
                    "sha256": str(record.get("sha256") or ""),
                    "bytes": int(record.get("bytes") or 0),
                }
                for record in (raw_files if isinstance(raw_files, list) else [])
                if isinstance(record, dict)
            ]
            file_records.sort(key=lambda record: str(record["path"]).casefold())
            local_entries.append(
                {
                    "material_id": str(package_manifest.get("material_id") or ""),
                    "revision_id": str(package_manifest.get("revision_id") or ""),
                    "content_hash": str(package_manifest.get("content_hash") or ""),
                    "local_directory": str(
                        package_manifest.get("local_directory") or ""
                    ),
                    "files": file_records,
                }
            )
    local_entries.sort(
        key=lambda entry: (
            str(entry["local_directory"]).casefold(),
            str(entry["material_id"]),
            str(entry["revision_id"]),
            str(entry["content_hash"]),
        )
    )
    state_payload = {
        "materials": local_entries,
        "bindings": _material_sync_binding_projection(index),
    }
    canonical_state = json.dumps(
        state_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return canonical_state


def _local_material_paths_by_sync_signature(
    target_root: Path,
) -> dict[tuple[str, str], list[Path]]:
    paths_by_signature: dict[tuple[str, str], list[Path]] = {}
    for entry in _local_material_sync_entries(target_root):
        signature = _material_sync_signature(entry)
        local_directory = str(entry.get("local_directory") or "")
        if signature is None or not local_directory:
            continue
        material_dir = target_root / Path(local_directory)
        paths_by_signature.setdefault(signature, []).append(material_dir)
    for material_paths in paths_by_signature.values():
        material_paths.sort(key=lambda path: str(path).casefold())
    return paths_by_signature


def _material_sync_status_cache_key(target_root: Path) -> str:
    try:
        return str(target_root.resolve())
    except OSError:
        return str(target_root.absolute())


def _material_sync_index_marker(target_root: Path) -> tuple[int, int]:
    index_path = target_root / "_sync" / "index.json"
    try:
        stat = index_path.stat()
    except OSError:
        return (0, -1)
    return (int(stat.st_mtime_ns), int(stat.st_size))


def _cached_material_sync_status(
    target_root: Path,
    index_marker: tuple[int, int],
) -> dict[str, Any] | None:
    cache_key = _material_sync_status_cache_key(target_root)
    now = time.monotonic()
    with _MATERIAL_SYNC_STATUS_CACHE_LOCK:
        cached = _MATERIAL_SYNC_STATUS_CACHE.get(cache_key)
        if not cached:
            return None
        if cached.get("index_marker") != index_marker:
            return None
        cached_at = float(cached.get("cached_at") or 0.0)
        if now - cached_at > _MATERIAL_SYNC_STATUS_CACHE_TTL_S:
            return None
        payload = cached.get("payload")
        if not isinstance(payload, dict):
            return None
        return material_files._json_clone(payload)


def _store_material_sync_status_cache(
    target_root: Path,
    index_marker: tuple[int, int],
    payload: dict[str, Any],
) -> None:
    cache_key = _material_sync_status_cache_key(target_root)
    with _MATERIAL_SYNC_STATUS_CACHE_LOCK:
        _MATERIAL_SYNC_STATUS_CACHE[cache_key] = {
            "cached_at": time.monotonic(),
            "index_marker": index_marker,
            "payload": material_files._json_clone(payload),
        }


def _invalidate_material_sync_status_cache(target_root: Path) -> None:
    cache_key = _material_sync_status_cache_key(target_root)
    with _MATERIAL_SYNC_STATUS_CACHE_LOCK:
        _MATERIAL_SYNC_STATUS_CACHE.pop(cache_key, None)


def get_material_sync_status(*, materials_dir: str | None = None) -> dict[str, Any]:
    """Return local material sync-index status for API and future cloud sync.
    返回本地耗材同步索引状态，供 API 与后续云同步流程使用。

    Args:
        materials_dir: Optional materials root override. (可选的耗材根目录覆盖)

    Returns:
        dict[str, Any]: Stable status payload with index health and installed
            package presence flags. (包含索引健康状态和已安装包本地存在标记的稳定载荷)
    """
    target_root = Path(materials_dir or material_files.MATERIALS_DIR)
    index_marker = _material_sync_index_marker(target_root)
    cached_status = _cached_material_sync_status(target_root, index_marker)
    if cached_status is not None:
        return cached_status
    index, index_state = _load_material_sync_index_with_state(target_root)
    raw_installed = index.get("installed")
    installed_map = raw_installed if isinstance(raw_installed, dict) else {}
    raw_revisions = index.get("revisions")
    revision_map = raw_revisions if isinstance(raw_revisions, dict) else {}
    installed_entries: list[dict[str, Any]] = []
    seen_signatures: set[tuple[str, str]] = set()
    restricted: set[Path] = set()
    indexed = {
        Path(name) for entry in installed_map.values()
        if isinstance(entry, dict) and isinstance(name := entry.get("local_directory"), str)
    }
    directories = material_files.accessible_material_dirs(target_root, indexed=indexed, restricted=restricted)
    for raw_material_id, raw_entry in installed_map.items():
        if not isinstance(raw_entry, dict):
            continue
        material_id = str(raw_material_id)
        raw_local_directory = str(raw_entry.get("local_directory") or "").strip()
        local_directory = raw_local_directory
        local_exists = False
        material_file_exists = False
        if raw_local_directory:
            try:
                local_directory = material_files._normalize_relative_directory_name(raw_local_directory)
                root_resolved = target_root.resolve()
                material_dir = (target_root / Path(local_directory)).resolve()
                material_dir.relative_to(root_resolved)
                local_exists = material_dir.is_dir()
                material_file_exists = (material_dir / "material.json").is_file() and not any(
                    (target_root / local_directory).is_relative_to(path) for path in restricted
                )
            except (OSError, ValueError):
                local_exists = False
                material_file_exists = False
        entry = {
            "material_id": material_id,
            "revision_id": str(raw_entry.get("revision_id") or ""),
            "content_hash": str(raw_entry.get("content_hash") or ""),
            "channel": str(raw_entry.get("channel") or "manual"),
            "source": str(raw_entry.get("source") or "package"),
            "local_directory": local_directory,
            "display_brand": str(raw_entry.get("display_brand") or ""),
            "display_name": str(raw_entry.get("display_name") or ""),
            "installed_at": raw_entry.get("installed_at"),
            "updated_at": raw_entry.get("updated_at"),
            "local_exists": local_exists,
            "material_file_exists": material_file_exists,
            "revision_history": [
                {
                    "revision_id": str(revision_id),
                    "installed_at": revision_entry.get("installed_at"),
                }
                for revision_id, revision_entry in (
                    revision_map.get(material_id, {})
                    if isinstance(revision_map.get(material_id), dict)
                    else {}
                ).items()
                if isinstance(revision_entry, dict)
            ],
            "available_revisions": sorted(
                str(revision_id)
                for revision_id in (
                    revision_map.get(material_id, {})
                    if isinstance(revision_map.get(material_id), dict)
                    else {}
                ).keys()
            ),
        }
        signature = _material_sync_signature(entry)
        if signature is not None:
            seen_signatures.add(signature)
        installed_entries.append(entry)

    for local_entry in _local_material_sync_entries(target_root, directories):
        signature = _material_sync_signature(local_entry)
        if signature is not None and signature in seen_signatures:
            continue
        if signature is not None:
            seen_signatures.add(signature)
        installed_entries.append(local_entry)

    installed_entries.sort(
        key=lambda entry: (
            str(entry["display_brand"]).casefold(),
            str(entry["display_name"]).casefold(),
            str(entry["material_id"]),
        )
    )
    registries = index.get("registries") if isinstance(index.get("registries"), dict) else {}
    local_overrides = (
        index.get("local_overrides")
        if isinstance(index.get("local_overrides"), dict)
        else {}
    )
    status_payload = {
        "schema_version": str(index.get("schema_version") or _MATERIAL_SYNC_INDEX_SCHEMA_VERSION),
        "index_state": index_state,
        "restricted_directories": sorted(path.relative_to(target_root).as_posix() for path in restricted),
        "last_sync_at": index.get("last_sync_at"),
        "registries": registries,
        "installed_count": sum(
            1
            for entry in installed_entries
            if bool(entry.get("local_exists")) and bool(entry.get("material_file_exists"))
        ),
        "installed": installed_entries,
        "local_overrides_count": len(local_overrides),
    }
    if not restricted:
        _store_material_sync_status_cache(target_root, index_marker, status_payload)
    return material_files._json_clone(status_payload)


def _material_sync_metadata_by_directory(
    target_root: Path,
    *,
    index: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    if index is None:
        index = _load_material_sync_index(target_root)
    installed = index.get("installed")
    if not isinstance(installed, dict):
        return {}
    metadata: dict[str, dict[str, Any]] = {}
    for material_id, raw_entry in installed.items():
        if not isinstance(raw_entry, dict):
            continue
        local_directory_raw = str(raw_entry.get("local_directory") or "").strip()
        if not local_directory_raw:
            continue
        try:
            local_directory = material_files._normalize_relative_directory_name(local_directory_raw)
        except ValueError:
            continue
        channel = str(raw_entry.get("channel") or "")
        metadata[local_directory] = {
            "sync_material_id": str(material_id),
            "sync_revision_id": str(raw_entry.get("revision_id") or ""),
            "sync_channel": channel,
            "sync_official": channel == "official",
        }
        if display := filament_display(raw_entry.get("display")):
            metadata[local_directory].update(display=display, display_hash=raw_entry.get("content_hash"))
    return metadata


def _preserve_on_disk_denial_policies(
    target_root: Path,
    index: dict[str, Any],
    *,
    removed_installed_ids: Collection[str] | None = None,
) -> None:
    """Monotonically preserve explicit denial/private flags and revision history already on disk.

    Reads ``_sync/index.json`` strictly so any non-``FileNotFoundError`` read error or
    corrupted JSON aborts the write rather than overwriting the on-disk index with an
    empty snapshot. Also retains on-disk ``revisions`` history and any unremoved
    ``installed`` records carrying explicit denial/private flags even when the caller's
    snapshot was taken before those records were installed.
    """
    on_disk, state = _load_material_sync_index_with_state(target_root, strict=True)
    if state == "missing":
        return

    on_disk_denials: dict[tuple[str, str], dict[str, Any]] = {}

    def _collect(material_id: str, raw_entry: Any, fallback_rev: str = "") -> None:
        if not isinstance(raw_entry, Mapping):
            return
        rev_id = str(raw_entry.get("revision_id") or fallback_rev or "").strip()
        if not material_id or not rev_id:
            return
        denial = _extract_explicit_denial_policy(raw_entry)
        if not denial:
            return
        key = (material_id, rev_id)
        existing = on_disk_denials.get(key)
        on_disk_denials[key] = (
            _merge_profile_export_policy_monotonic(existing, denial, allow_channel_override=False)
            if existing is not None
            else denial
        )

    disk_installed = on_disk.get("installed")
    if isinstance(disk_installed, dict):
        for mat_id, raw_entry in disk_installed.items():
            _collect(str(mat_id).strip(), raw_entry)

    disk_revisions = on_disk.get("revisions")
    if isinstance(disk_revisions, dict):
        for mat_id, mat_revs in disk_revisions.items():
            if not isinstance(mat_revs, dict):
                continue
            cleaned_mat_id = str(mat_id).strip()
            for rev_key, raw_entry in mat_revs.items():
                _collect(cleaned_mat_id, raw_entry, fallback_rev=str(rev_key))

    def _ensure_section_dict(section_name: str) -> dict[str, Any]:
        section = index.get(section_name)
        if not isinstance(section, dict):
            section = {}
            index[section_name] = section
        return section

    # 1. Retain any on-disk revision history entries missing from a stale snapshot.
    if isinstance(disk_revisions, dict) and disk_revisions:
        target_revisions = _ensure_section_dict("revisions")
        for mat_id, disk_mat_revs in disk_revisions.items():
            if not isinstance(disk_mat_revs, dict) or not disk_mat_revs:
                continue
            target_mat_revs = target_revisions.get(mat_id)
            if not isinstance(target_mat_revs, dict):
                target_mat_revs = {}
                target_revisions[mat_id] = target_mat_revs
            for rev_key, disk_rev_entry in disk_mat_revs.items():
                if not isinstance(disk_rev_entry, dict):
                    continue
                if rev_key not in target_mat_revs or not isinstance(target_mat_revs.get(rev_key), dict):
                    target_mat_revs[rev_key] = material_files._json_clone(disk_rev_entry)

    # 2. Retain on-disk installed entries carrying explicit denial/private policies
    #    unless explicitly removed/uninstalled by the caller; always retain their
    #    revision history record so policy denials are never forgotten.
    explicitly_removed = {
        str(mat_id).strip()
        for mat_id in (removed_installed_ids or ())
        if str(mat_id).strip()
    }
    if isinstance(disk_installed, dict) and disk_installed:
        for mat_id, disk_inst_entry in disk_installed.items():
            if not isinstance(disk_inst_entry, dict):
                continue
            cleaned_mat_id = str(mat_id).strip()
            disk_rev_id = str(disk_inst_entry.get("revision_id") or "").strip()
            has_denial = bool(
                _extract_explicit_denial_policy(disk_inst_entry)
                or (cleaned_mat_id and disk_rev_id and (cleaned_mat_id, disk_rev_id) in on_disk_denials)
            )
            if not has_denial:
                continue
            if disk_rev_id:
                target_revisions = _ensure_section_dict("revisions")
                target_mat_revs = target_revisions.get(mat_id)
                if not isinstance(target_mat_revs, dict):
                    target_mat_revs = {}
                    target_revisions[mat_id] = target_mat_revs
                if disk_rev_id not in target_mat_revs or not isinstance(target_mat_revs.get(disk_rev_id), dict):
                    target_mat_revs[disk_rev_id] = material_files._json_clone(disk_inst_entry)
            if cleaned_mat_id in explicitly_removed:
                continue
            target_installed = _ensure_section_dict("installed")
            if mat_id not in target_installed or not isinstance(target_installed.get(mat_id), dict):
                target_installed[mat_id] = material_files._json_clone(disk_inst_entry)

    if not on_disk_denials:
        return

    def _apply_denial(entry: dict[str, Any], denial: Mapping[str, Any]) -> None:
        merged = _merge_profile_export_policy_monotonic(
            entry,
            denial,
            allow_channel_override=False,
        )
        if merged != entry:
            entry.clear()
            entry.update(merged)

    target_installed = index.get("installed")
    if isinstance(target_installed, dict):
        for mat_id, raw_entry in target_installed.items():
            if not isinstance(raw_entry, dict):
                continue
            rev_id = str(raw_entry.get("revision_id") or "").strip()
            denial = on_disk_denials.get((str(mat_id).strip(), rev_id))
            if denial:
                _apply_denial(raw_entry, denial)

    target_revisions = index.get("revisions")
    if isinstance(target_revisions, dict):
        for mat_id, mat_revs in target_revisions.items():
            if not isinstance(mat_revs, dict):
                continue
            cleaned_mat_id = str(mat_id).strip()
            for rev_key, raw_entry in mat_revs.items():
                if not isinstance(raw_entry, dict):
                    continue
                rev_id = str(raw_entry.get("revision_id") or rev_key or "").strip()
                denial = on_disk_denials.get((cleaned_mat_id, rev_id))
                if denial:
                    _apply_denial(raw_entry, denial)


def _write_material_sync_index(
    target_root: Path,
    index: dict[str, Any],
    *,
    removed_installed_ids: Collection[str] | None = None,
) -> None:
    with _material_sync_index_write_lock(target_root):
        merged_index = material_files._json_clone(index)
        _preserve_on_disk_denial_policies(
            target_root,
            merged_index,
            removed_installed_ids=removed_installed_ids,
        )
        _replace_material_sync_index(
            target_root,
            json.dumps(merged_index, ensure_ascii=False, indent=2).encode("utf-8"),
        )


def _replace_material_sync_index(target_root: Path, contents: bytes | None) -> None:
    with _material_sync_index_write_lock(target_root):
        sync_dir = target_root / "_sync"
        index_path = sync_dir / "index.json"
        if contents is None:
            index_path.unlink(missing_ok=True)
        else:
            sync_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = sync_dir / f"index.json.tmp-{os.getpid()}-{uuid.uuid4().hex}"
            try:
                tmp_path.write_bytes(contents)
                tmp_path.replace(index_path)
            finally:
                tmp_path.unlink(missing_ok=True)
        _invalidate_material_sync_status_cache(target_root)
        material_files._invalidate_material_library_cache(target_root)


@contextmanager
def _restore_material_sync_index_on_error(target_root: Path) -> Iterator[None]:
    """Restore the exact pre-import index while the caller holds the library file lock."""
    try:
        original = (target_root / "_sync" / "index.json").read_bytes()
    except FileNotFoundError:
        original = None
    try:
        yield
    except BaseException:
        _replace_material_sync_index(target_root, original)
        raise


def _record_material_sync_entries(
    *,
    target_root: Path,
    installed_packages: list[tuple[dict[str, Any], Path]],
    source: str = "package",
    verified_public_catalog: bool | None = None,
    verified_package_sha256: str | None = None,
) -> None:
    if not installed_packages:
        return
    is_verified_catalog = (
        bool(verified_public_catalog)
        if verified_public_catalog is not None
        else source in ("catalog", "registry_adopted")
    )
    cleaned_verified_sha = (
        str(verified_package_sha256 or "").strip().lower().removeprefix("sha256:")
        if verified_package_sha256 is not None
        else ""
    )
    if cleaned_verified_sha and not _VERIFIED_PACKAGE_SHA256_RE.fullmatch(cleaned_verified_sha):
        cleaned_verified_sha = ""
    now = material_files._now_iso()
    with _material_sync_index_write_lock(target_root):
        index = _load_material_sync_index(target_root, strict=True)
        installed = index.setdefault("installed", {})
        if not isinstance(installed, dict):
            installed = {}
            index["installed"] = installed
        revisions = index.setdefault("revisions", {})
        if not isinstance(revisions, dict):
            revisions = {}
            index["revisions"] = revisions
        for package, destination_dir in installed_packages:
            material_id = material_package._validate_material_package_id(
                package.get("material_id"),
                field_name="material_id",
            )
            revision_id = material_package._validate_material_package_id(
                package.get("revision_id"),
                field_name="revision_id",
            )
            display = package.get("display") if isinstance(package.get("display"), dict) else {}
            resolved_display = _resolve_sync_display(
                display,
                package.get("calibration_provenance"),
            )
            material_revisions = revisions.setdefault(material_id, {})
            if not isinstance(material_revisions, dict):
                material_revisions = {}
                revisions[material_id] = material_revisions
            previous_entry = installed.get(material_id)
            if isinstance(previous_entry, dict):
                previous_revision_id = str(previous_entry.get("revision_id") or "")
                if previous_revision_id:
                    material_revisions[previous_revision_id] = dict(previous_entry)
            backup_source = package.get("catalog_source")
            entry_source = (
                backup_source
                if source == "package" and backup_source in ("catalog", "registry_adopted")
                else source
            )
            next_entry: dict[str, Any] = {
                "revision_id": revision_id,
                "content_hash": str(package["content_hash"]),
                "channel": str(package.get("channel") or "manual"),
                "source": entry_source,
                "verified_public_catalog": is_verified_catalog,
                "local_directory": material_files._relative_directory_name(target_root, destination_dir),
                "display_brand": str(display.get("brand") or ""),
                "display_name": str(display.get("material_name") or destination_dir.name),
                "display": resolved_display,
                "installed_at": now,
                "updated_at": now,
            }
            raw_visibility = str(package.get("visibility") or "").strip().lower()
            if raw_visibility:
                next_entry["visibility"] = raw_visibility
            if isinstance(package.get("public"), bool):
                next_entry["public"] = package["public"]
            if isinstance(package.get("allow_3mf_profile_export"), bool):
                next_entry["allow_3mf_profile_export"] = package["allow_3mf_profile_export"]
            if isinstance(package.get("profile_export_denied"), bool):
                next_entry["profile_export_denied"] = package["profile_export_denied"]

            # Monotonically preserve any stricter denial/private flags already recorded for
            # this exact (material_id, revision_id) so re-recording never relaxes policy.
            existing_same_rev = material_revisions.get(revision_id)
            if isinstance(existing_same_rev, dict):
                next_entry = _merge_profile_export_policy_monotonic(
                    next_entry,
                    _extract_profile_export_policy(existing_same_rev),
                    allow_channel_override=False,
                )
            if (
                isinstance(previous_entry, dict)
                and str(previous_entry.get("revision_id") or "") == revision_id
            ):
                next_entry = _merge_profile_export_policy_monotonic(
                    next_entry,
                    _extract_profile_export_policy(previous_entry),
                    allow_channel_override=False,
                )
            if has_explicit_profile_export_denial(next_entry):
                next_entry["verified_public_catalog"] = False

            trusted_pkg_sha = cleaned_verified_sha
            if not trusted_pkg_sha and is_verified_catalog and source == "registry_adopted":
                raw_pkg_sha = str(package.get("package_sha256") or "").strip().lower().removeprefix("sha256:")
                if _VERIFIED_PACKAGE_SHA256_RE.fullmatch(raw_pkg_sha):
                    trusted_pkg_sha = raw_pkg_sha
            if trusted_pkg_sha:
                next_entry["package_sha256"] = trusted_pkg_sha
                next_entry["package_sha256_verified"] = True
            else:
                next_entry["package_sha256_verified"] = False

            material_revisions[str(next_entry["revision_id"])] = dict(next_entry)
            installed[material_id] = next_entry
        index["last_sync_at"] = now
        _write_material_sync_index(target_root, index)


def _adopt_existing_local_material_bundle_revision(
    *,
    target_root: Path,
    package: dict[str, Any],
    local_paths_by_signature: dict[tuple[str, str], list[Path]],
) -> Path | None:
    signature = _material_sync_signature(package)
    if signature is None:
        return None
    candidate_paths = local_paths_by_signature.get(signature, [])
    if not candidate_paths:
        return None
    if len(candidate_paths) > 1:
        raise ValueError(_MATERIAL_REGISTRY_AMBIGUOUS_LOCAL_MATCH_FAILURE_DETAIL)

    material_id = str(package.get("material_id") or "")
    index = _load_material_sync_index(target_root, strict=True)
    installed = index.get("installed")
    if isinstance(installed, dict):
        for indexed_material_id, raw_entry in installed.items():
            if str(indexed_material_id) == material_id or not isinstance(raw_entry, dict):
                continue
            if _material_sync_signature(raw_entry) == signature:
                raise ValueError(_MATERIAL_REGISTRY_AMBIGUOUS_LOCAL_MATCH_FAILURE_DETAIL)

    candidate_path = candidate_paths[0]
    try:
        local_package, _files_to_write = material_package._build_material_bundle_package_manifest(
            target_root=target_root,
            material_dir=candidate_path,
        )
    except (
        FileNotFoundError,
        OSError,
        TypeError,
        ValueError,
        json.JSONDecodeError,
        UnicodeDecodeError,
    ):
        return None
    if _material_sync_signature(local_package) != signature:
        return None

    _record_material_sync_entries(
        target_root=target_root,
        installed_packages=[(package, candidate_path)],
        source="registry_adopted",
        verified_public_catalog=True,
    )
    return candidate_path


def _normalize_material_registry_etag(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    etag = value.strip()
    if (
        not etag
        or len(etag.encode("utf-8")) > _MATERIAL_REGISTRY_ETAG_MAX_BYTES
        or re.fullmatch(r'(?:W/)?"[\x21\x23-\x7e]+"', etag) is None
    ):
        return None
    return etag


def _material_sync_catalog_validator_key(channels: Sequence[str]) -> str:
    return ",".join(channels)


def _material_sync_catalog_validator(
    *,
    index: dict[str, Any],
    registry_url: str,
    channels: Sequence[str],
) -> dict[str, Any] | None:
    validators = index.get("catalog_validators")
    if not isinstance(validators, dict):
        return None
    registry_validators = validators.get(registry_url)
    if not isinstance(registry_validators, dict):
        return None
    raw_validator = registry_validators.get(
        _material_sync_catalog_validator_key(channels)
    )
    if not isinstance(raw_validator, dict):
        return None
    etag = _normalize_material_registry_etag(raw_validator.get("etag"))
    local_state_hash = str(raw_validator.get("local_state_hash") or "")
    checked_count = raw_validator.get("checked_count")
    if (
        etag is None
        or not local_state_hash
        or isinstance(checked_count, bool)
        or not isinstance(checked_count, int)
        or checked_count < 0
        or raw_validator.get("channels") != list(channels)
    ):
        return None
    return {
        "etag": etag,
        "local_state_hash": local_state_hash,
        "checked_count": checked_count,
        "channels": list(channels),
    }


def _update_material_sync_catalog_validator(
    *,
    index: dict[str, Any],
    registry_url: str,
    channels: Sequence[str],
    validator: dict[str, Any] | None,
    now: str,
) -> None:
    validators = index.setdefault("catalog_validators", {})
    if not isinstance(validators, dict):
        validators = {}
        index["catalog_validators"] = validators
    channel_key = _material_sync_catalog_validator_key(channels)
    if validator is None:
        registry_validators = validators.get(registry_url)
        if isinstance(registry_validators, dict):
            registry_validators.pop(channel_key, None)
            if not registry_validators:
                validators.pop(registry_url, None)
        return

    registry_validators = validators.setdefault(registry_url, {})
    if not isinstance(registry_validators, dict):
        registry_validators = {}
        validators[registry_url] = registry_validators
    registry_validators[channel_key] = {
        "etag": str(validator["etag"]),
        "local_state_hash": str(validator["local_state_hash"]),
        "checked_count": int(validator["checked_count"]),
        "channels": list(channels),
        "updated_at": now,
    }


def _record_material_registry_refresh(
    *,
    target_root: Path,
    registry_url: str,
    channels: list[str],
    cursor: Any,
    checked_count: int,
    installed_count: int,
    skipped_count: int,
    failed_count: int,
    catalog_validator: dict[str, Any] | None,
    validate_catalog_validator: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
) -> None:
    now = material_files._now_iso()
    with _material_sync_index_write_lock(target_root):
        index = _load_material_sync_index(target_root, strict=True)
        registries = index.setdefault("registries", {})
        if not isinstance(registries, dict):
            registries = {}
            index["registries"] = registries
        registries[registry_url] = {
            "url": registry_url,
            "channels": list(channels),
            "last_refresh_at": now,
            "last_cursor": str(cursor) if cursor is not None else None,
            "checked_count": checked_count,
            "installed_count": installed_count,
            "skipped_count": skipped_count,
            "failed_count": failed_count,
        }
        resolved_validator = (
            validate_catalog_validator(index)
            if validate_catalog_validator is not None
            else catalog_validator
        )
        _update_material_sync_catalog_validator(
            index=index,
            registry_url=registry_url,
            channels=channels,
            validator=resolved_validator,
            now=now,
        )
        index["last_sync_at"] = now
        _write_material_sync_index(target_root, index)


def _installed_material_bundle_revision_path(
    *,
    target_root: Path,
    package: dict[str, Any],
    include_revision_history: bool = False,
    index: dict[str, Any] | None = None,
) -> Path | None:
    material_id = str(package.get("material_id") or "")
    if not material_id:
        return None
    if index is None:
        index = _load_material_sync_index(target_root)
    installed = index.get("installed")
    if not isinstance(installed, dict):
        return None
    entry = installed.get(material_id)
    if isinstance(entry, dict):
        material_dir = _material_sync_revision_entry_path(
            target_root=target_root,
            entry=entry,
            package=package,
        )
        if material_dir is not None:
            return material_dir
    if include_revision_history:
        revisions = index.get("revisions")
        material_revisions = (
            revisions.get(material_id)
            if isinstance(revisions, dict)
            else None
        )
        revision_entry = (
            material_revisions.get(str(package.get("revision_id") or ""))
            if isinstance(material_revisions, dict)
            else None
        )
        if isinstance(revision_entry, dict):
            material_dir = _material_sync_revision_entry_path(
                target_root=target_root,
                entry=revision_entry,
                package=package,
            )
            if material_dir is not None:
                return material_dir
    return None


def _material_sync_revision_entry_path(
    *,
    target_root: Path,
    entry: dict[str, Any],
    package: dict[str, Any],
) -> Path | None:
    if str(entry.get("revision_id") or "") != str(package.get("revision_id") or ""):
        return None
    if str(entry.get("content_hash") or "") != str(package.get("content_hash") or ""):
        return None
    local_directory = entry.get("local_directory")
    if not isinstance(local_directory, str) or not local_directory.strip():
        return None
    try:
        material_dir = material_files.resolve_saved_material_dir(target_root, local_directory)
        archive_path = material_dir / "material.json"
        archive_payload = json.loads(archive_path.read_text(encoding="utf-8"))
        if not isinstance(archive_payload, dict):
            return None
        actual_content_hash = material_package._local_material_content_hash(
            material_dir,
            archive_payload,
        )
    except (
        OSError,
        TypeError,
        ValueError,
        json.JSONDecodeError,
        UnicodeDecodeError,
    ):
        return None
    if actual_content_hash == str(package.get("content_hash") or ""):
        return material_dir
    return None


def _sync_installed_revision_policy(
    *,
    target_root: Path,
    package: Mapping[str, Any],
    material_dir: Path | None = None,
) -> bool:
    """Monotonically sync remote catalog policy/visibility flags onto an already-installed revision.

    Called before skipping download on an already-installed ``(material_id, revision_id, content_hash)``
    or when merging concurrent single-flight/refresh policy updates so policy tightening
    (``allow_3mf_profile_export=False``, ``visibility="private"``, ``channel="private"``,
    ``public=False``, ``profile_export_denied=True``) is immediately persisted to both
    ``installed`` and ``revisions`` in ``_sync/index.json``.
    """
    incoming_policy = _extract_profile_export_policy(package)
    if not incoming_policy:
        return False
    material_id = str(package.get("material_id") or "").strip()
    revision_id = str(package.get("revision_id") or "").strip()
    content_hash = str(package.get("content_hash") or "").strip()
    entry_signature = _material_sync_signature(dict(package))
    if not (material_id and revision_id) and entry_signature is None:
        return False

    denial_only_policy = _extract_explicit_denial_policy(incoming_policy)

    with _material_sync_index_write_lock(target_root):
        index = _load_material_sync_index(target_root, strict=True)
        installed = index.get("installed")
        revisions = index.get("revisions")
        pkg_match = (
            {
                "material_id": material_id,
                "revision_id": revision_id,
                "content_hash": content_hash,
            }
            if material_id and revision_id and content_hash
            else None
        )
        resolved_material_dir = material_dir
        if resolved_material_dir is None and pkg_match is not None:
            resolved_material_dir = _installed_material_bundle_revision_path(
                target_root=target_root,
                package=pkg_match,
                include_revision_history=True,
                index=index,
            )
        now = material_files._now_iso()
        changed = False

        def _apply_to_entry(
            entry: dict[str, Any],
            policy_to_apply: Mapping[str, Any],
            *,
            allow_channel_override: bool,
        ) -> bool:
            if not policy_to_apply:
                return False
            merged = _merge_profile_export_policy_monotonic(
                entry,
                policy_to_apply,
                allow_channel_override=allow_channel_override,
            )
            if merged == entry:
                return False
            entry.clear()
            entry.update(merged)
            entry["updated_at"] = now
            return True

        def _matches_exact_revision(entry: dict[str, Any]) -> bool:
            if str(entry.get("revision_id") or "").strip() != revision_id:
                return False
            if content_hash and str(entry.get("content_hash") or "").strip() != content_hash:
                return False
            if resolved_material_dir is not None and pkg_match is not None:
                return (
                    _material_sync_revision_entry_path(
                        target_root=target_root,
                        entry=entry,
                        package=pkg_match,
                    )
                    == resolved_material_dir
                )
            return True

        if isinstance(installed, dict):
            if material_id and revision_id:
                inst_entry = installed.get(material_id)
                if isinstance(inst_entry, dict) and _matches_exact_revision(inst_entry):
                    if _apply_to_entry(
                        inst_entry,
                        incoming_policy,
                        allow_channel_override=catalog_material_source(inst_entry) is not None,
                    ):
                        changed = True
            if entry_signature is not None and denial_only_policy:
                for other_mat_id, other_entry in installed.items():
                    if not isinstance(other_entry, dict):
                        continue
                    if (
                        str(other_mat_id).strip() == material_id
                        and str(other_entry.get("revision_id") or "").strip() == revision_id
                    ):
                        continue
                    if _material_sync_signature(other_entry) == entry_signature:
                        if _apply_to_entry(
                            other_entry,
                            denial_only_policy,
                            allow_channel_override=False,
                        ):
                            changed = True

        if isinstance(revisions, dict):
            if material_id and revision_id:
                mat_revs = revisions.get(material_id)
                if isinstance(mat_revs, dict):
                    seen_ids: set[int] = set()
                    direct_rev = mat_revs.get(revision_id)
                    candidates: list[dict[str, Any]] = []
                    if isinstance(direct_rev, dict):
                        seen_ids.add(id(direct_rev))
                        candidates.append(direct_rev)
                    for raw_entry in mat_revs.values():
                        if (
                            isinstance(raw_entry, dict)
                            and id(raw_entry) not in seen_ids
                            and str(raw_entry.get("revision_id") or "").strip() == revision_id
                            and (
                                not content_hash
                                or str(raw_entry.get("content_hash") or "").strip() == content_hash
                            )
                        ):
                            seen_ids.add(id(raw_entry))
                            candidates.append(raw_entry)
                    for rev_entry in candidates:
                        if _matches_exact_revision(rev_entry):
                            if _apply_to_entry(
                                rev_entry,
                                incoming_policy,
                                allow_channel_override=catalog_material_source(rev_entry) is not None,
                            ):
                                changed = True
            if entry_signature is not None and denial_only_policy:
                for other_mat_id, other_revs in revisions.items():
                    if not isinstance(other_revs, dict):
                        continue
                    for other_rev_entry in other_revs.values():
                        if not isinstance(other_rev_entry, dict):
                            continue
                        if (
                            str(other_mat_id).strip() == material_id
                            and str(other_rev_entry.get("revision_id") or "").strip() == revision_id
                        ):
                            continue
                        if _material_sync_signature(other_rev_entry) == entry_signature:
                            if _apply_to_entry(
                                other_rev_entry,
                                denial_only_policy,
                                allow_channel_override=False,
                            ):
                                changed = True

        if changed:
            index["last_sync_at"] = now
            _write_material_sync_index(target_root, index)
        return changed


def _link_existing_catalog_revisions(
    *, target_root: Path, matches: list[tuple[dict[str, Any], Path]],
) -> None:
    """Link active legacy entries after confirming their on-disk revisions."""
    if not matches:
        return
    with _material_sync_index_write_lock(target_root):
        index = _load_material_sync_index(target_root, strict=True)
        installed = index.get("installed")
        if not isinstance(installed, dict):
            return
        revisions = index.get("revisions")
        changed = False
        for package, material_dir in matches:
            material_id = str(package["material_id"])
            entry = installed.get(material_id)
            if (
                not isinstance(entry, dict)
                or catalog_material_source(entry) is not None
                or _material_sync_revision_entry_path(target_root=target_root, entry=entry, package=package) != material_dir
            ):
                continue
            incoming_policy = _extract_profile_export_policy(package)
            merged_entry = _merge_profile_export_policy_monotonic(
                entry,
                incoming_policy,
                allow_channel_override=True,
            )
            merged_entry["source"] = "registry_adopted"
            if not str(merged_entry.get("channel") or "").strip():
                merged_entry["channel"] = "manual"
            entry.clear()
            entry.update(merged_entry)
            if isinstance(revisions, dict) and isinstance(history := revisions.get(material_id), dict):
                previous = history.get(str(package["revision_id"]))
                if isinstance(previous, dict) and _material_sync_signature(previous) == _material_sync_signature(entry):
                    merged_prev = _merge_profile_export_policy_monotonic(
                        previous,
                        incoming_policy,
                        allow_channel_override=True,
                    )
                    merged_prev["source"] = "registry_adopted"
                    if not str(merged_prev.get("channel") or "").strip():
                        merged_prev["channel"] = "manual"
                    previous.clear()
                    previous.update(merged_prev)
            changed = True
        if changed:
            _write_material_sync_index(target_root, index)


class _MaterialSyncRefreshFileLock:
    """Bounded, thread-reentrant transaction lock with kernel-owned lifetime.

    The inode is permanent: unlinking a locked file would let another process
    lock a different inode and enter the same transaction concurrently. Nested
    contexts share the outer descriptor until the last matching exit.
    """

    def __init__(self, target_root: Path, *, timeout_s: float | None = None) -> None:
        self._lock_path = target_root.resolve() / "_sync" / _MATERIAL_SYNC_REFRESH_LOCK_FILENAME
        self._entries = 0
        self._owner_thread_id: int | None = None
        if timeout_s is None:
            try:
                timeout_s = float(os.environ.get("LUMINA_MATERIAL_SYNC_LOCK_TIMEOUT_S", "15"))
            except ValueError:
                timeout_s = _MATERIAL_SYNC_LOCK_WAIT_SECONDS
        self._timeout_s = max(0.0, timeout_s) if math.isfinite(timeout_s) else _MATERIAL_SYNC_LOCK_WAIT_SECONDS
        with _MATERIAL_SYNC_LOCK_GUARD:
            key = os.path.normcase(str(self._lock_path))
            state = _MATERIAL_SYNC_LOCK_STATES.get(key)
            if state is None:
                state = _MaterialSyncLockState()
                _MATERIAL_SYNC_LOCK_STATES[key] = state
            self._state = state

    def __enter__(self) -> "_MaterialSyncRefreshFileLock":
        deadline = time.monotonic() + self._timeout_s
        state = self._state
        if not state.rlock.acquire(timeout=self._timeout_s):
            raise MaterialSyncBusyError()
        try:
            if state.depth == 0:
                state.fd = self._acquire_file_lock(deadline)
            state.depth += 1
            self._entries += 1
            self._owner_thread_id = threading.get_ident()
            return self
        except BaseException:
            state.rlock.release()
            raise

    def _acquire_file_lock(self, deadline: float) -> int:
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self._lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        held = False
        try:
            # Windows byte locks may extend past EOF. Acquire first, then write:
            # pre-filling an empty file races another process's first lock.
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held = True
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise MaterialSyncBusyError() from exc
                    time.sleep(min(.025, remaining))
            payload = json.dumps({"pid": os.getpid(), "created_at": material_files._now_iso()}).encode("utf-8")
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, payload)
            os.ftruncate(fd, len(payload))
            return fd
        except BaseException:
            self._close_file_lock(fd, held=held)
            raise

    @staticmethod
    def _close_file_lock(fd: int, *, held: bool) -> None:
        try:
            if held and os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            # Closing releases flock on POSIX and also releases a Windows lock
            # if the explicit unlock failed. Never unlink the permanent inode.
            os.close(fd)

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        if self._entries == 0:
            return
        if self._owner_thread_id != threading.get_ident():
            raise RuntimeError("A material transaction must be released by its owning thread")
        state = self._state
        self._entries -= 1
        state.depth -= 1
        try:
            if state.depth == 0:
                fd, state.fd = state.fd, None
                if fd is not None:
                    self._close_file_lock(fd, held=True)
        finally:
            if self._entries == 0:
                self._owner_thread_id = None
            state.rlock.release()


def rollback_material_sync_revision(
    *,
    material_id: str,
    revision_id: str,
    materials_dir: str | None = None,
) -> dict[str, Any]:
    """Make a previously installed material revision current again.
    将历史耗材 revision 重新设为当前版本。

    Args:
        material_id: Stable synced material identity. (稳定耗材身份)
        revision_id: Revision to restore. (要恢复的 revision)
        materials_dir: Optional materials root override. (可选耗材根目录覆盖)

    Returns:
        dict[str, Any]: Current installed sync entry after rollback.
            回滚后的当前同步条目。
    """
    cleaned_material_id = str(material_id or "").strip()
    cleaned_revision_id = str(revision_id or "").strip()
    if not cleaned_material_id or not cleaned_revision_id:
        raise ValueError("material_id and revision_id are required")
    target_root = Path(materials_dir or material_files.MATERIALS_DIR)
    with _MaterialSyncRefreshFileLock(target_root):
        with _material_sync_index_write_lock(target_root):
            index = _load_material_sync_index(target_root, strict=True)
            installed = index.setdefault("installed", {})
            revisions = index.setdefault("revisions", {})
            if not isinstance(installed, dict) or not isinstance(revisions, dict):
                raise ValueError("Material sync index is invalid")
            material_revisions = revisions.get(cleaned_material_id)
            if not isinstance(material_revisions, dict):
                raise FileNotFoundError(
                    f"Material sync revision not found: {cleaned_material_id}/{cleaned_revision_id}"
                )
            target_entry = material_revisions.get(cleaned_revision_id)
            if not isinstance(target_entry, dict):
                raise FileNotFoundError(
                    f"Material sync revision not found: {cleaned_material_id}/{cleaned_revision_id}"
                )
            local_directory = material_files._normalize_relative_directory_name(
                str(target_entry.get("local_directory") or "")
            )
            material_dir = target_root / local_directory
            if not (material_dir / "material.json").is_file():
                raise FileNotFoundError(
                    f"Material sync rollback target is missing material.json: {local_directory}"
                )

            current_entry = installed.get(cleaned_material_id)
            if isinstance(current_entry, dict):
                current_revision_id = str(current_entry.get("revision_id") or "")
                if current_revision_id:
                    material_revisions[current_revision_id] = dict(current_entry)

            next_entry = dict(target_entry)
            next_entry["revision_id"] = cleaned_revision_id
            next_entry["updated_at"] = material_files._now_iso()
            material_revisions[cleaned_revision_id] = dict(next_entry)
            installed[cleaned_material_id] = next_entry
            index["last_sync_at"] = next_entry["updated_at"]
            _write_material_sync_index(target_root, index)
            return {
                "material_id": cleaned_material_id,
                "revision_id": cleaned_revision_id,
                "content_hash": str(next_entry.get("content_hash") or ""),
                "channel": str(next_entry.get("channel") or ""),
                "local_directory": local_directory,
            }
