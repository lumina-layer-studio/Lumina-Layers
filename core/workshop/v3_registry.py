"""Independent signed v3 Registry client, monotonic revocation guard, and neutral hardwareMatch engine.

Key guarantees:
- Separate cache & atomic generation switch from ``registry-v1``.
- Cross-instance & cross-process file locking (thread lock + ``fcntl.flock``/``msvcrt``)
  with re-read inside the lock before every commit.
- Monotonic sequence watermark + index digest check + persistent revocation store:
  an older snapshot, same-sequence altered content, or offline restart can NEVER
  clear a known revocation.
- Fail-closed on corrupted/truncated ledger or metadata: never resets watermark to 0,
  immediately suspends recommendations & execution until explicit higher-generation
  trusted recovery.
- Neutral ``hardwareMatch`` candidate evaluation: deterministic alphabetical sort
  by ``moduleId`` with zero bias for official, paid, first-published, or device
  ``plugin_id`` hints (device hint only annotates an already-matched candidate).
- Complete compatibility & review scope checks: ``luminaVersion``, ``nativeApi``,
  ``reviewScope`` (independent hardware review required), no downgrade-as-update,
  no recommending ``publisher-discontinued / low`` as ``connect``, and no fabricated
  ``Verified Local`` without a verified signed index.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import ValidationError

from .errors import WorkshopRegistryError
from .models import compare_semver
from .policy import evaluate_workshop_version_policy
from .registry_client import (
    _parse_json_object,
    verify_registry_signature,
)
from .v3_models import (
    HOST_NATIVE_API_VERSION,
    REQUIRED_HARDWARE_MATCH_REVIEW_SCOPES,
    RegistryV3Index,
    RegistryV3Version,
    check_v3_capabilities_supported,
)

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]

MAX_V3_INDEX_BYTES = 8 * 1024 * 1024
DEFAULT_HOST_LUMINA_VERSION = "2.0.1"

_PROCESS_LOCKS_GUARD = threading.Lock()
_PROCESS_LOCKS: dict[str, threading.RLock] = {}


def _get_thread_lock(lock_path: Path) -> threading.RLock:
    key = os.fspath(lock_path.resolve())
    with _PROCESS_LOCKS_GUARD:
        return _PROCESS_LOCKS.setdefault(key, threading.RLock())


@contextmanager
def _exclusive_file_lock(lock_path: Path) -> Iterator[None]:
    """Cross-thread and cross-process exclusive lock for v3 registry state."""

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    thread_lock = _get_thread_lock(lock_path)
    with thread_lock:
        fd = os.open(os.fspath(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            elif msvcrt is not None:  # pragma: no cover - Windows
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            yield
        finally:
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                elif msvcrt is not None:  # pragma: no cover - Windows
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            finally:
                os.close(fd)


def _fsync_atomic_write(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` via temp file + fsync + atomic os.replace."""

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
        try:
            dir_fd = os.open(os.fspath(path.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


@dataclass(frozen=True, slots=True)
class InstalledV3Snapshot:
    module_id: str
    version: str
    source: str  # "registry" | "local-dev" | "github" | "local"
    enabled: bool
    intact: bool
    package_sha256: str
    manifest_sha256: str
    hardware_models: tuple[str, ...] = ()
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
    verified: bool
    source: str  # "remote" | "cache" | "bundled"
    last_verified_at: str


class V3RevocationLedger:
    """Monotonic persistent ledger preventing offline/old-snapshot revocation rollback.

    All reads and writes acquire an exclusive cross-instance file lock and re-read
    from disk before mutating. Corrupted or truncated ledger files fail-closed
    (never resetting the watermark to 0).
    """

    def __init__(self, path: Path, *, lock_path: Path | None = None) -> None:
        self._path = Path(path)
        self._lock_path = lock_path or (self._path.parent / ".v3-registry.lock")
        self._highest_sequence: int = 0
        self._highest_index_sha256: str | None = None
        self._revoked: dict[str, dict[str, Any]] = {}
        self._corrupted: bool = False
        self._corruption_reason: str | None = None
        with _exclusive_file_lock(self._lock_path):
            self._load_unlocked()

    def _load_unlocked(self) -> None:
        self._corrupted = False
        self._corruption_reason = None
        if not self._path.exists():
            self._highest_sequence = 0
            self._highest_index_sha256 = None
            self._revoked = {}
            return
        try:
            text = self._path.read_text(encoding="utf-8")
            raw = json.loads(text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._corrupted = True
            self._corruption_reason = f"ledger unreadable or malformed JSON: {exc}"
            return
        if not isinstance(raw, dict):
            self._corrupted = True
            self._corruption_reason = "ledger root must be a JSON object"
            return
        seq = raw.get("highestSequence")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
            self._corrupted = True
            self._corruption_reason = "ledger highestSequence is missing or invalid"
            return
        entries = raw.get("revoked")
        if not isinstance(entries, dict):
            self._corrupted = True
            self._corruption_reason = "ledger revoked map is missing or invalid"
            return
        idx_sha = raw.get("highestSequenceIndexSha256")
        if idx_sha is not None and not isinstance(idx_sha, str):
            self._corrupted = True
            self._corruption_reason = "ledger highestSequenceIndexSha256 is invalid"
            return
        self._highest_sequence = seq
        self._highest_index_sha256 = idx_sha
        self._revoked = dict(entries)

    def _save_unlocked(self) -> None:
        payload = json.dumps(
            {
                "highestSequence": self._highest_sequence,
                "highestSequenceIndexSha256": self._highest_index_sha256,
                "revoked": self._revoked,
            },
            sort_keys=True,
            indent=2,
        ).encode("utf-8")
        _fsync_atomic_write(self._path, payload)

    def _ensure_healthy_unlocked(self) -> None:
        if self._corrupted:
            raise WorkshopRegistryError(
                f"v3 revocation ledger is corrupted (fail-closed): {self._corruption_reason}"
            )

    @property
    def corrupted(self) -> bool:
        with _exclusive_file_lock(self._lock_path):
            self._load_unlocked()
            return self._corrupted

    @property
    def highest_sequence(self) -> int:
        with _exclusive_file_lock(self._lock_path):
            self._load_unlocked()
            self._ensure_healthy_unlocked()
            return self._highest_sequence

    def _key(self, module_id: str, version: str) -> str:
        return f"{module_id}@{version}"

    def is_revoked(self, module_id: str, version: str) -> dict[str, Any] | None:
        with _exclusive_file_lock(self._lock_path):
            self._load_unlocked()
            self._ensure_healthy_unlocked()
            return self._revoked.get(self._key(module_id, version))

    def ingest_signed_index_unlocked(
        self,
        index: RegistryV3Index,
        *,
        index_sha256: str | None = None,
        allow_corrupted_recovery: bool = False,
        recovery_floor_sequence: int = 0,
    ) -> None:
        """Advance watermark monotonically while caller holds the exclusive lock."""

        self._load_unlocked()
        if self._corrupted:
            if not allow_corrupted_recovery:
                raise WorkshopRegistryError(
                    "v3 revocation ledger is corrupted (fail-closed); explicit higher-generation recovery required"
                )
            if recovery_floor_sequence < 1 or index.sequence <= recovery_floor_sequence:
                raise WorkshopRegistryError(
                    f"v3 ledger recovery requires sequence > {max(1, recovery_floor_sequence)}, got {index.sequence}"
                )
            # Explicit trusted higher-generation recovery
            self._corrupted = False
            self._corruption_reason = None
            self._highest_sequence = index.sequence
            self._highest_index_sha256 = index_sha256
            self._revoked = {}
        else:
            if index.sequence < self._highest_sequence:
                raise WorkshopRegistryError(
                    f"v3 index sequence rollback detected ({index.sequence} < {self._highest_sequence})"
                )
            if (
                index.sequence == self._highest_sequence
                and self._highest_sequence > 0
                and index_sha256 is not None
                and self._highest_index_sha256 is not None
                and index_sha256 != self._highest_index_sha256
            ):
                raise WorkshopRegistryError(
                    f"v3 index same-sequence conflict detected at sequence {index.sequence}"
                )
            self._highest_sequence = index.sequence
            if index_sha256 is not None:
                self._highest_index_sha256 = index_sha256

        # Record any blocked versions from modules list
        for mod in index.modules:
            for ver in mod.versions:
                if ver.state == "blocked" and ver.revocation is not None:
                    key = self._key(mod.module_id, ver.version)
                    existing = self._revoked.get(key)
                    if existing is None or existing.get("revokedAtSequence", 0) <= index.sequence:
                        self._revoked[key] = {
                            "moduleId": mod.module_id,
                            "version": ver.version,
                            "reasonCode": ver.revocation.reason_code,
                            "severity": ver.revocation.severity,
                            "revokedAtSequence": index.sequence,
                        }

        # Apply explicit revocation / restoration ledger entries monotonically
        for entry in index.revocations:
            key = self._key(entry.module_id, entry.version)
            if (
                entry.restored_at_sequence is not None
                and entry.restored_at_sequence > entry.revoked_at_sequence
                and entry.restored_at_sequence <= index.sequence
            ):
                existing = self._revoked.get(key)
                if existing is not None and entry.restored_at_sequence > existing.get("revokedAtSequence", 0):
                    self._revoked.pop(key, None)
            else:
                existing = self._revoked.get(key)
                if existing is None or entry.revoked_at_sequence >= existing.get("revokedAtSequence", 0):
                    self._revoked[key] = {
                        "moduleId": entry.module_id,
                        "version": entry.version,
                        "reasonCode": entry.reason_code,
                        "severity": entry.severity,
                        "revokedAtSequence": entry.revoked_at_sequence,
                    }

        self._save_unlocked()

    def ingest_signed_index(
        self,
        index: RegistryV3Index,
        *,
        index_sha256: str | None = None,
        allow_corrupted_recovery: bool = False,
        recovery_floor_sequence: int = 0,
    ) -> None:
        with _exclusive_file_lock(self._lock_path):
            self.ingest_signed_index_unlocked(
                index,
                index_sha256=index_sha256,
                allow_corrupted_recovery=allow_corrupted_recovery,
                recovery_floor_sequence=recovery_floor_sequence,
            )


def parse_v3_index(payload: bytes) -> RegistryV3Index:
    if len(payload) > MAX_V3_INDEX_BYTES:
        raise WorkshopRegistryError("v3 index exceeds size limit")
    raw = _parse_json_object(payload, label="Workshop v3 index")
    try:
        return RegistryV3Index.model_validate(raw)
    except ValidationError as exc:
        raise WorkshopRegistryError(f"Workshop v3 index failed validation: {exc}") from exc


class WorkshopV3RegistryStore:
    """Atomic generation-switched store for verified v3 index & monotonic revocation ledger."""

    def __init__(
        self,
        *,
        keys: Mapping[str, Ed25519PublicKey],
        cache_dir: Path,
    ) -> None:
        self._keys = dict(keys)
        self._cache_dir = Path(cache_dir)
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._lock_path = self._cache_dir / ".v3-registry.lock"
        self._ledger = V3RevocationLedger(
            self._cache_dir / "v3-revocations.json",
            lock_path=self._lock_path,
        )

    @property
    def ledger(self) -> V3RevocationLedger:
        return self._ledger

    def _current_meta_path(self) -> Path:
        return self._cache_dir / "v3-current.json"

    def _read_current_sequence_floor_unlocked(self) -> int:
        meta_path = self._current_meta_path()
        if not meta_path.exists():
            return 0
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            seq = meta.get("sequence", 0)
            if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0:
                return seq
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return 0
        return 0

    def ingest_signed_snapshot(
        self,
        *,
        index_bytes: bytes,
        signature_bytes: bytes,
        source: str = "remote",
        allow_corrupted_recovery: bool = False,
        recovery_min_sequence: int | None = None,
    ) -> V3RegistryLoadResult:
        """Verify Ed25519 signature, check monotonic sequence under cross-instance lock, and atomically switch generation."""

        verify_registry_signature(index_bytes, signature_bytes, self._keys)
        index = parse_v3_index(index_bytes)
        index_sha256 = hashlib.sha256(index_bytes).hexdigest()

        with _exclusive_file_lock(self._lock_path):
            known_floor = self._read_current_sequence_floor_unlocked()
            effective_floor = max(known_floor, recovery_min_sequence or 0)
            self._ledger.ingest_signed_index_unlocked(
                index,
                index_sha256=index_sha256,
                allow_corrupted_recovery=allow_corrupted_recovery,
                recovery_floor_sequence=effective_floor,
            )

            now_iso = datetime.now(timezone.utc).isoformat()
            gen_dir = self._cache_dir / f"gen-{index.sequence}"
            gen_dir.mkdir(parents=True, exist_ok=True)
            index_path = gen_dir / "registry-v3.json"
            sig_path = gen_dir / "registry-v3.sig"
            _fsync_atomic_write(index_path, index_bytes)
            _fsync_atomic_write(sig_path, signature_bytes)

            meta = {
                "sequence": index.sequence,
                "indexSha256": index_sha256,
                "indexFile": str(index_path),
                "sigFile": str(sig_path),
                "verifiedAt": now_iso,
                "source": source,
            }
            _fsync_atomic_write(
                self._current_meta_path(),
                json.dumps(meta, sort_keys=True).encode("utf-8"),
            )

        return V3RegistryLoadResult(
            index=index,
            verified=True,
            source=source,
            last_verified_at=now_iso,
        )

    def load_cached(self) -> V3RegistryLoadResult | None:
        """Load and re-verify the active atomic generation from local cache (offline safe, fail-closed on corruption)."""

        with _exclusive_file_lock(self._lock_path):
            self._ledger._load_unlocked()
            self._ledger._ensure_healthy_unlocked()

            meta_path = self._current_meta_path()
            if not meta_path.exists():
                return None
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if not isinstance(meta, dict):
                    raise ValueError("v3-current.json root must be an object")
                index_bytes = Path(meta["indexFile"]).read_bytes()
                sig_bytes = Path(meta["sigFile"]).read_bytes()
            except (OSError, KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise WorkshopRegistryError(
                    f"cached v3 metadata or snapshot is corrupted (fail-closed): {exc}"
                ) from exc

            verify_registry_signature(index_bytes, sig_bytes, self._keys)
            index = parse_v3_index(index_bytes)
            if index.sequence < self._ledger._highest_sequence:
                raise WorkshopRegistryError("cached v3 snapshot older than monotonic watermark")
            expected_sha = meta.get("indexSha256")
            actual_sha = hashlib.sha256(index_bytes).hexdigest()
            if isinstance(expected_sha, str) and expected_sha != actual_sha:
                raise WorkshopRegistryError("cached v3 snapshot digest mismatch")
            if (
                index.sequence == self._ledger._highest_sequence
                and self._ledger._highest_index_sha256 is not None
                and actual_sha != self._ledger._highest_index_sha256
            ):
                raise WorkshopRegistryError("cached v3 snapshot conflicts with ledger digest")

            return V3RegistryLoadResult(
                index=index,
                verified=True,
                source="cache",
                last_verified_at=str(meta.get("verifiedAt") or ""),
            )


def _version_has_hardware_review(version: RegistryV3Version) -> bool:
    return REQUIRED_HARDWARE_MATCH_REVIEW_SCOPES.issubset(set(version.review_scope))


def _lumina_version_supports(ver_range: Any, host_lumina_version: str) -> bool:
    if compare_semver(host_lumina_version, ver_range.minimum) < 0:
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
    operation: str,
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
    if not _version_has_hardware_review(version):
        return False

    rev_reason = version.revocation.reason_code if version.revocation else None
    rev_severity = version.revocation.severity if version.revocation else None

    decision = evaluate_workshop_version_policy(
        state=version.state,
        revocation_reason_code=rev_reason,
        revocation_severity=rev_severity,
        operation=operation,  # type: ignore[arg-type]
        installed_intact=True,
    )
    return decision.allowed


def match_hardware_candidates(
    *,
    device_model: str,
    plugin_id_hint: str | None = None,
    index: RegistryV3Index | None = None,
    installed: Mapping[str, InstalledV3Snapshot] = {},
    ledger: V3RevocationLedger | None = None,
    platform: str = "darwin",
    host_native_api: str = HOST_NATIVE_API_VERSION,
    host_lumina_version: str = DEFAULT_HOST_LUMINA_VERSION,
    online: bool = True,
    last_verified_at: str | None = None,
) -> list[HardwareMatchCandidate]:
    """Return neutral, deterministically sorted hardware match candidates.

    Neutrality & safety rules:
    - Fail-closed if the revocation ledger is corrupted.
    - Exact match on ``device_model`` only, backed by a verified signed v3 index
      (never fabricates ``Verified Local`` without a verified index).
    - Full compatibility checks: ``luminaVersion``, ``nativeApi``, platform,
      capabilities, and independent hardware review scope (``native-frontend`` + ``hardware-match``).
    - ``publisher-discontinued / low`` is NEVER recommended as ``connect`` in hardware matching.
    - Never recommends a downgrade as ``update_and_connect``.
    - Device-reported ``plugin_id_hint`` ONLY sets ``device_hint_match=True`` on an
      already-matched candidate; it NEVER adds a candidate or changes sort order.
    - Deterministic alphabetical sort by ``module_id`` (no official/paid/first bias).
    """

    if ledger is not None and ledger.corrupted:
        raise WorkshopRegistryError(
            "v3 revocation ledger is corrupted (fail-closed); hardware matching suspended"
        )

    if index is None:
        return []

    candidates: dict[str, HardwareMatchCandidate] = {}

    for mod in index.modules:
        inst = installed.get(mod.module_id)
        inst_is_registry = inst is not None and inst.source == "registry" and inst.intact

        # Check whether installed exact version matches, is reviewed, compatible, and unrevoked for recommendation
        installed_matches = False
        if inst_is_registry and inst is not None:
            inst_reg_ver = next(
                (v for v in mod.versions if v.version == inst.version),
                None,
            )
            if (
                inst_reg_ver is not None
                and inst_reg_ver.sha256 == inst.package_sha256
                and inst_reg_ver.manifest_sha256 == inst.manifest_sha256
            ):
                rev = ledger.is_revoked(mod.module_id, inst.version) if ledger else None
                rev_reason = (
                    rev["reasonCode"]
                    if rev
                    else (inst_reg_ver.revocation.reason_code if inst_reg_ver.revocation else None)
                )
                rev_sev = (
                    rev["severity"]
                    if rev
                    else (inst_reg_ver.revocation.severity if inst_reg_ver.revocation else None)
                )
                eff_state = "blocked" if rev else inst_reg_ver.state
                policy = evaluate_workshop_version_policy(
                    state=eff_state,
                    revocation_reason_code=rev_reason,
                    revocation_severity=rev_sev,
                    operation="auto_recommend",
                    installed_intact=inst.intact,
                )
                if (
                    policy.allowed
                    and inst_reg_ver.hardware_match is not None
                    and device_model in inst_reg_ver.hardware_match.device_models
                    and platform in inst_reg_ver.platforms
                    and inst_reg_ver.native_api.supports(host_native_api)
                    and _lumina_version_supports(inst_reg_ver.lumina_version, host_lumina_version)
                    and not check_v3_capabilities_supported(inst_reg_ver.required_capabilities)
                    and _version_has_hardware_review(inst_reg_ver)
                ):
                    installed_matches = True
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

        if installed_matches:
            continue

        # Find highest compatible unrevoked installable version supporting device_model
        eligible_versions: list[RegistryV3Version] = []
        for ver in mod.versions:
            if ledger is not None and ledger.is_revoked(mod.module_id, ver.version) is not None:
                continue
            if _version_supports_model(
                ver,
                device_model=device_model,
                platform=platform,
                host_native_api=host_native_api,
                host_lumina_version=host_lumina_version,
                operation="auto_recommend",
            ):
                eligible_versions.append(ver)

        if not eligible_versions:
            continue

        best = max(eligible_versions, key=lambda v: _semver_sort_key(v.version))
        if inst_is_registry and inst is not None:
            # Never treat a downgrade or same-version as an update
            if compare_semver(best.version, inst.version) <= 0:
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

    # Strict neutral alphabetical sort by module_id: zero bias!
    return sorted(candidates.values(), key=lambda c: c.module_id)


def _semver_sort_key(version: str) -> tuple[int, int, int, str]:
    core = version.split("-", 1)[0].split("+", 1)[0]
    parts = [int(p) for p in core.split(".")]
    return (parts[0], parts[1], parts[2], version)
