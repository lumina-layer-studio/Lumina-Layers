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
from .models import compare_semver, semver_sort_key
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
    verified: bool
    source: str  # "remote" | "cache" | "bundled"
    last_verified_at: str


def _replay_revocations_from_indexes(
    verified_indexes: list[RegistryV3Index],
) -> dict[str, dict[str, Any]]:
    """Deterministically replay cumulative revocations across ascending verified snapshots."""

    reconstructed: dict[str, dict[str, Any]] = {}
    for idx in verified_indexes:
        for mod in idx.modules:
            for ver in mod.versions:
                if ver.state == "blocked" and ver.revocation is not None:
                    key = f"{mod.module_id}@{ver.version}"
                    existing = reconstructed.get(key)
                    if existing is None or int(existing.get("revokedAtSequence", 0)) <= idx.sequence:
                        reconstructed[key] = {
                            "moduleId": mod.module_id,
                            "version": ver.version,
                            "reasonCode": ver.revocation.reason_code,
                            "severity": ver.revocation.severity,
                            "revokedAtSequence": idx.sequence,
                        }
        for entry in idx.revocations:
            key = f"{entry.module_id}@{entry.version}"
            if (
                entry.restored_at_sequence is not None
                and entry.restored_at_sequence > entry.revoked_at_sequence
                and entry.restored_at_sequence <= idx.sequence
            ):
                existing = reconstructed.get(key)
                if existing is not None and entry.restored_at_sequence > int(
                    existing.get("revokedAtSequence", 0)
                ):
                    reconstructed.pop(key, None)
            else:
                existing = reconstructed.get(key)
                if existing is None or entry.revoked_at_sequence >= int(
                    existing.get("revokedAtSequence", 0)
                ):
                    reconstructed[key] = {
                        "moduleId": entry.module_id,
                        "version": entry.version,
                        "reasonCode": entry.reason_code,
                        "severity": entry.severity,
                        "revokedAtSequence": entry.revoked_at_sequence,
                    }
    return reconstructed


class V3RevocationLedger:
    """Monotonic persistent ledger preventing offline/old-snapshot revocation rollback.

    All reads and writes acquire an exclusive cross-instance file lock and re-read
    from disk before mutating. Corrupted or truncated ledger files fail-closed
    (never resetting the watermark to 0).
    """

    def __init__(
        self,
        path: Path,
        *,
        lock_path: Path | None = None,
        keys: Mapping[str, Ed25519PublicKey] | None = None,
    ) -> None:
        self._path = Path(path)
        self._lock_path = lock_path or (self._path.parent / ".v3-registry.lock")
        self._keys: dict[str, Ed25519PublicKey] | None = dict(keys) if keys is not None else None
        self._highest_sequence: int = 0
        self._highest_index_sha256: str | None = None
        self._history_floor_sequence: int | None = None
        self._ingested_sequences: list[int] = []
        self._revoked: dict[str, dict[str, Any]] = {}
        self._corrupted: bool = False
        self._corruption_reason: str | None = None
        with _exclusive_file_lock(self._lock_path):
            self._load_unlocked()

    def _history_anchor_path(self) -> Path:
        return self._path.parent / "v3-history-anchor.json"

    def _has_prior_registry_state_unlocked(self) -> bool:
        parent = self._path.parent
        if not parent.exists():
            return False
        if (parent / "v3-current.json").exists() or self._history_anchor_path().exists():
            return True
        try:
            for entry in parent.iterdir():
                if entry.name.startswith("gen-"):
                    return True
        except OSError:
            return True
        return False

    def _inspect_disk_state_unlocked(
        self,
    ) -> tuple[int, int | None, dict[str, Any] | None, dict[str, Any] | None, str | None]:
        """Inspect sibling v3-current.json, v3-history-anchor.json, and gen-* directories."""

        parent = self._path.parent
        if not parent.exists():
            return 0, None, None, None, None

        known_floor = 0
        min_gen_seq: int | None = None
        current_meta: dict[str, Any] | None = None
        anchor_meta: dict[str, Any] | None = None
        meta_path = parent / "v3-current.json"
        if meta_path.exists():
            try:
                parsed_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if not isinstance(parsed_meta, dict):
                    return 0, None, None, None, "v3-current.json root must be a JSON object"
                cur_seq = parsed_meta.get("sequence")
                if isinstance(cur_seq, bool) or not isinstance(cur_seq, int) or cur_seq < 0:
                    return 0, None, None, None, "v3-current.json sequence is missing or invalid"
                current_meta = parsed_meta
                known_floor = max(known_floor, cur_seq)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                return 0, None, None, None, f"v3-current.json unreadable or malformed: {exc}"

        anchor_path = self._history_anchor_path()
        if anchor_path.exists():
            try:
                parsed_anchor = json.loads(anchor_path.read_text(encoding="utf-8"))
                if not isinstance(parsed_anchor, dict):
                    return 0, None, current_meta, None, "v3-history-anchor.json root must be a JSON object"
                anchor_high = parsed_anchor.get("highestSequence")
                anchor_floor = parsed_anchor.get("historyFloorSequence")
                if (
                    isinstance(anchor_high, bool)
                    or not isinstance(anchor_high, int)
                    or anchor_high < 0
                    or isinstance(anchor_floor, bool)
                    or not isinstance(anchor_floor, int)
                    or anchor_floor < 1
                ):
                    return 0, None, current_meta, None, "v3-history-anchor.json contains invalid sequence fields"
                anchor_meta = parsed_anchor
                known_floor = max(known_floor, anchor_high)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                return 0, None, current_meta, None, f"v3-history-anchor.json unreadable or malformed: {exc}"

        try:
            for entry in parent.iterdir():
                if not entry.name.startswith("gen-"):
                    continue
                suffix = entry.name[4:]
                if suffix.isdigit():
                    dir_seq = int(suffix)
                    known_floor = max(known_floor, dir_seq)
                    min_gen_seq = dir_seq if min_gen_seq is None else min(min_gen_seq, dir_seq)
                idx_file = entry / "registry-v3.json"
                if idx_file.is_file():
                    try:
                        raw = json.loads(idx_file.read_text(encoding="utf-8"))
                        seq = raw.get("sequence", 0) if isinstance(raw, dict) else 0
                        if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0:
                            known_floor = max(known_floor, seq)
                    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                        pass
        except OSError as exc:
            return known_floor, min_gen_seq, current_meta, anchor_meta, f"failed to inspect v3 cache directory: {exc}"

        return known_floor, min_gen_seq, current_meta, anchor_meta, None

    def _verify_local_history_against_ledger_unlocked(
        self,
        *,
        seq: int,
        entries: Mapping[str, Any],
        required_sequences: set[int],
    ) -> tuple[str | None, list[int]]:
        """Cross-check ledger revocations against all verified signed local gen-* files."""

        if self._keys is None or seq <= 0:
            return None, []
        parent = self._path.parent
        if not parent.exists():
            return "v3 cache directory missing during history verification", []

        verified_by_seq: dict[int, RegistryV3Index] = {}
        try:
            dir_entries = sorted(parent.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            return f"failed to read v3 cache directory: {exc}", []

        for entry in dir_entries:
            if not entry.name.startswith("gen-"):
                continue
            if not entry.is_dir():
                return f"historical v3 generation entry {entry.name} is not a directory", []
            suffix = entry.name[4:]
            if not suffix.isdigit():
                return f"historical v3 generation directory {entry.name} has invalid sequence suffix", []
            dir_seq = int(suffix)
            idx_path = entry / "registry-v3.json"
            sig_path = entry / "registry-v3.sig"
            if not idx_path.is_file() or not sig_path.is_file():
                return f"historical v3 generation {entry.name} is missing index or signature file", []
            try:
                idx_bytes = idx_path.read_bytes()
                sig_bytes = sig_path.read_bytes()
                verify_registry_signature(idx_bytes, sig_bytes, self._keys)
                parsed = parse_v3_index(idx_bytes)
            except (OSError, WorkshopRegistryError) as exc:
                return f"historical v3 generation {entry.name} failed verification: {exc}", []
            if parsed.sequence != dir_seq:
                return f"historical v3 generation {entry.name} sequence mismatch ({parsed.sequence} != {dir_seq})", []
            verified_by_seq[dir_seq] = parsed

        for req_seq in sorted(required_sequences):
            if req_seq not in verified_by_seq:
                return f"missing verified signed historical generation gen-{req_seq}", []

        if not verified_by_seq:
            return None, []

        replayed = _replay_revocations_from_indexes(
            [verified_by_seq[s] for s in sorted(verified_by_seq)]
        )
        min_verified_seq = min(verified_by_seq)
        for key, actual in entries.items():
            if not isinstance(actual, dict):
                return f"v3 revocation ledger entry {key} must be a JSON object", []
            actual_mod = actual.get("moduleId")
            actual_ver = actual.get("version")
            actual_reason = actual.get("reasonCode")
            actual_severity = actual.get("severity")
            actual_seq = actual.get("revokedAtSequence")
            if (
                not isinstance(actual_mod, str)
                or not actual_mod
                or not isinstance(actual_ver, str)
                or not actual_ver
                or not isinstance(actual_reason, str)
                or not actual_reason
                or not isinstance(actual_severity, str)
                or not actual_severity
                or isinstance(actual_seq, bool)
                or not isinstance(actual_seq, int)
                or actual_seq < 1
                or actual_seq > seq
            ):
                return f"v3 revocation ledger entry {key} has invalid fields", []
            if key not in replayed and actual_seq >= min_verified_seq:
                return (
                    f"v3 revocation ledger contains unverified revocation {key} "
                    f"at sequence {actual_seq} not present in signed history",
                    [],
                )

        for key, expected in replayed.items():
            actual = entries.get(key)
            if not isinstance(actual, dict):
                return (
                    f"v3 revocation ledger is missing historical revocation {key} "
                    f"(revoked at sequence {expected.get('revokedAtSequence')})",
                    [],
                )
            actual_seq = actual.get("revokedAtSequence")
            expected_seq = int(expected.get("revokedAtSequence", 0))
            if (
                isinstance(actual_seq, bool)
                or not isinstance(actual_seq, int)
                or actual_seq != expected_seq
            ):
                return (
                    f"v3 revocation ledger revocation sequence mismatch for {key} "
                    f"({actual_seq} != {expected_seq})",
                    [],
                )
            for field in ("moduleId", "version", "reasonCode", "severity"):
                if actual.get(field) != expected.get(field):
                    return (
                        f"v3 revocation ledger {field} mismatch for {key} "
                        f"({actual.get(field)!r} != {expected.get(field)!r})",
                        [],
                    )
        return None, sorted(verified_by_seq)

    def _load_unlocked(self) -> None:
        self._corrupted = False
        self._corruption_reason = None
        known_floor, min_gen_seq, current_meta, anchor_meta, disk_error = (
            self._inspect_disk_state_unlocked()
        )
        if not self._path.exists():
            if self._has_prior_registry_state_unlocked() or disk_error is not None:
                self._corrupted = True
                self._corruption_reason = (
                    disk_error
                    or "v3 revocation ledger is missing while prior registry state exists"
                )
                return
            self._highest_sequence = 0
            self._highest_index_sha256 = None
            self._history_floor_sequence = None
            self._ingested_sequences = []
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
        ledger_floor = raw.get("historyFloorSequence")
        if ledger_floor is not None and (
            isinstance(ledger_floor, bool) or not isinstance(ledger_floor, int) or ledger_floor < 1
        ):
            self._corrupted = True
            self._corruption_reason = "ledger historyFloorSequence is invalid"
            return
        raw_ingested = raw.get("ingestedSequences")
        ingested_sequences: list[int] = []
        if raw_ingested is not None:
            if not isinstance(raw_ingested, list) or any(
                isinstance(item, bool) or not isinstance(item, int) or item < 1
                for item in raw_ingested
            ):
                self._corrupted = True
                self._corruption_reason = "ledger ingestedSequences is invalid"
                return
            ingested_sequences = sorted(set(raw_ingested))
        if disk_error is not None:
            self._corrupted = True
            self._corruption_reason = disk_error
            return
        if known_floor > seq:
            self._corrupted = True
            self._corruption_reason = (
                f"v3 revocation ledger sequence ({seq}) lags behind cached state ({known_floor})"
            )
            return

        required_sequences: set[int] = set(ingested_sequences)
        if seq > 0:
            required_sequences.add(seq)
        if ledger_floor is not None:
            required_sequences.add(ledger_floor)

        if current_meta is not None:
            cur_seq = current_meta.get("sequence")
            if cur_seq != seq:
                self._corrupted = True
                self._corruption_reason = (
                    f"v3 revocation ledger sequence ({seq}) does not match current snapshot ({cur_seq})"
                )
                return
            cur_sha = current_meta.get("indexSha256")
            if isinstance(cur_sha, str) and cur_sha:
                if idx_sha != cur_sha:
                    self._corrupted = True
                    self._corruption_reason = (
                        "v3 revocation ledger digest does not match current snapshot digest"
                    )
                    return
            cur_floor = current_meta.get("historyFloorSequence")
            if isinstance(cur_floor, int) and not isinstance(cur_floor, bool) and cur_floor >= 1:
                required_sequences.add(cur_floor)
                if ledger_floor is not None and ledger_floor != cur_floor:
                    self._corrupted = True
                    self._corruption_reason = (
                        f"v3 revocation ledger historyFloorSequence ({ledger_floor}) "
                        f"does not match current snapshot floor ({cur_floor})"
                    )
                    return
            cur_ingested = current_meta.get("ingestedSequences")
            if isinstance(cur_ingested, list):
                for item in cur_ingested:
                    if isinstance(item, int) and not isinstance(item, bool) and item >= 1:
                        required_sequences.add(item)

        if anchor_meta is not None:
            anchor_floor = anchor_meta.get("historyFloorSequence")
            if isinstance(anchor_floor, int) and not isinstance(anchor_floor, bool) and anchor_floor >= 1:
                required_sequences.add(anchor_floor)
                if ledger_floor is not None and ledger_floor != anchor_floor:
                    self._corrupted = True
                    self._corruption_reason = (
                        f"v3 revocation ledger historyFloorSequence ({ledger_floor}) "
                        f"does not match history anchor floor ({anchor_floor})"
                    )
                    return
            anchor_ingested = anchor_meta.get("ingestedSequences")
            if isinstance(anchor_ingested, list):
                for item in anchor_ingested:
                    if isinstance(item, int) and not isinstance(item, bool) and item >= 1:
                        required_sequences.add(item)

        if min_gen_seq is not None and ledger_floor is not None and min_gen_seq < ledger_floor:
            self._corrupted = True
            self._corruption_reason = (
                f"v3 revocation ledger historyFloorSequence ({ledger_floor}) "
                f"excludes earlier local generation gen-{min_gen_seq}"
            )
            return

        history_err, verified_local_sequences = self._verify_local_history_against_ledger_unlocked(
            seq=seq,
            entries=entries,
            required_sequences=required_sequences,
        )
        if history_err is not None:
            self._corrupted = True
            self._corruption_reason = history_err
            return

        all_sequences = sorted(required_sequences | set(verified_local_sequences))
        self._highest_sequence = seq
        self._highest_index_sha256 = idx_sha
        if ledger_floor is not None:
            self._history_floor_sequence = ledger_floor
        elif all_sequences:
            self._history_floor_sequence = min(all_sequences)
        else:
            self._history_floor_sequence = None
        self._ingested_sequences = all_sequences
        self._revoked = dict(entries)

    def _save_unlocked(self) -> None:
        if self._highest_sequence > 0:
            if self._highest_sequence not in self._ingested_sequences:
                self._ingested_sequences = sorted(
                    set(self._ingested_sequences) | {self._highest_sequence}
                )
            if self._history_floor_sequence is None:
                self._history_floor_sequence = min(self._ingested_sequences)
            elif self._ingested_sequences and self._history_floor_sequence > min(
                self._ingested_sequences
            ):
                raise WorkshopRegistryError(
                    f"v3 revocation ledger historyFloorSequence ({self._history_floor_sequence}) "
                    f"exceeds earliest ingested sequence ({min(self._ingested_sequences)})"
                )
            parent = self._path.parent
            if parent.exists():
                disk_min_gen: int | None = None
                for entry in parent.iterdir():
                    if entry.name.startswith("gen-") and entry.is_dir():
                        suffix = entry.name[4:]
                        if suffix.isdigit():
                            gen_seq = int(suffix)
                            disk_min_gen = (
                                gen_seq if disk_min_gen is None else min(disk_min_gen, gen_seq)
                            )
                if disk_min_gen is not None and self._history_floor_sequence > disk_min_gen:
                    raise WorkshopRegistryError(
                        f"v3 revocation ledger historyFloorSequence ({self._history_floor_sequence}) "
                        f"excludes earlier local generation gen-{disk_min_gen}"
                    )
        payload = json.dumps(
            {
                "highestSequence": self._highest_sequence,
                "highestSequenceIndexSha256": self._highest_index_sha256,
                "historyFloorSequence": self._history_floor_sequence,
                "ingestedSequences": self._ingested_sequences,
                "revoked": self._revoked,
            },
            sort_keys=True,
            indent=2,
        ).encode("utf-8")
        _fsync_atomic_write(self._path, payload)
        if self._highest_sequence > 0 and self._history_floor_sequence is not None:
            anchor_payload = json.dumps(
                {
                    "highestSequence": self._highest_sequence,
                    "historyFloorSequence": self._history_floor_sequence,
                    "ingestedSequences": self._ingested_sequences,
                },
                sort_keys=True,
                indent=2,
            ).encode("utf-8")
            _fsync_atomic_write(self._history_anchor_path(), anchor_payload)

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

    def list_revocations(self) -> dict[str, dict[str, Any]]:
        with _exclusive_file_lock(self._lock_path):
            self._load_unlocked()
            self._ensure_healthy_unlocked()
            return {k: dict(v) for k, v in self._revoked.items()}

    def ingest_signed_index_unlocked(
        self,
        index: RegistryV3Index,
        *,
        index_sha256: str | None = None,
        allow_corrupted_recovery: bool = False,
        recovery_floor_sequence: int = 0,
        known_floor_sequence: int = 0,
        historical_revocations: Mapping[str, dict[str, Any]] | None = None,
        recovered_history_floor: int | None = None,
        recovered_ingested_sequences: list[int] | None = None,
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
            # Explicit trusted higher-generation recovery MUST preserve historical revocations
            # unless the recovery snapshot carries an explicit signed restoration entry.
            self._corrupted = False
            self._corruption_reason = None
            self._highest_sequence = index.sequence
            self._highest_index_sha256 = index_sha256
            if recovered_history_floor is not None:
                self._history_floor_sequence = (
                    recovered_history_floor
                    if self._history_floor_sequence is None
                    else min(self._history_floor_sequence, recovered_history_floor)
                )
            if recovered_ingested_sequences:
                self._ingested_sequences = sorted(
                    set(self._ingested_sequences) | set(recovered_ingested_sequences) | {index.sequence}
                )
            else:
                self._ingested_sequences = sorted(set(self._ingested_sequences) | {index.sequence})
            merged_prior: dict[str, dict[str, Any]] = dict(self._revoked)
            if historical_revocations:
                for key, item in historical_revocations.items():
                    existing = merged_prior.get(key)
                    if existing is None or int(item.get("revokedAtSequence", 0)) >= int(
                        existing.get("revokedAtSequence", 0)
                    ):
                        merged_prior[key] = dict(item)
            self._revoked = merged_prior
        else:
            effective_watermark = max(self._highest_sequence, known_floor_sequence)
            if index.sequence < effective_watermark:
                raise WorkshopRegistryError(
                    f"v3 index sequence rollback detected ({index.sequence} < {effective_watermark})"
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
            if self._history_floor_sequence is None:
                self._history_floor_sequence = index.sequence
            self._ingested_sequences = sorted(set(self._ingested_sequences) | {index.sequence})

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
            keys=self._keys,
        )

    @property
    def ledger(self) -> V3RevocationLedger:
        return self._ledger

    def _current_meta_path(self) -> Path:
        return self._cache_dir / "v3-current.json"

    def _read_current_sequence_floor_unlocked(self) -> int:
        floor = 0
        meta_path = self._current_meta_path()
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                seq = meta.get("sequence", 0)
                if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0:
                    floor = max(floor, seq)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                pass
        if self._cache_dir.exists():
            try:
                for entry in self._cache_dir.iterdir():
                    if not entry.name.startswith("gen-"):
                        continue
                    suffix = entry.name[4:]
                    if suffix.isdigit():
                        floor = max(floor, int(suffix))
                    idx_file = entry / "registry-v3.json"
                    if idx_file.is_file():
                        try:
                            raw = json.loads(idx_file.read_text(encoding="utf-8"))
                            seq = raw.get("sequence", 0)
                            if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0:
                                floor = max(floor, seq)
                        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                            pass
            except OSError:
                pass
        return floor

    def _read_history_requirements_unlocked(self) -> tuple[int | None, set[int]]:
        """Read trusted history floor and previously ingested sequences from surviving metadata."""

        floors: list[int] = []
        required: set[int] = set()
        for meta_path in (
            self._current_meta_path(),
            self._cache_dir / "v3-history-anchor.json",
            self._cache_dir / "v3-revocations.json",
        ):
            if not meta_path.exists():
                continue
            try:
                raw = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(raw, dict):
                continue
            floor_val = raw.get("historyFloorSequence")
            if isinstance(floor_val, int) and not isinstance(floor_val, bool) and floor_val >= 1:
                floors.append(floor_val)
                required.add(floor_val)
            seq_val = raw.get("sequence")
            if isinstance(seq_val, int) and not isinstance(seq_val, bool) and seq_val >= 1:
                required.add(seq_val)
            high_val = raw.get("highestSequence")
            if isinstance(high_val, int) and not isinstance(high_val, bool) and high_val >= 1:
                required.add(high_val)
            ingested = raw.get("ingestedSequences")
            if isinstance(ingested, list):
                for item in ingested:
                    if isinstance(item, int) and not isinstance(item, bool) and item >= 1:
                        required.add(item)
        return (min(floors) if floors else None), required

    def _reconstruct_historical_revocations_unlocked(
        self,
        *,
        known_floor: int = 0,
    ) -> tuple[dict[str, dict[str, Any]], int | None, list[int]]:
        """Replay all verified signed gen-* snapshots in ascending sequence order.

        Fail-closed: never skip any generation directory with missing or unverifiable
        index/signature files, nor any gap from the trusted history floor to the current floor.
        """

        if not self._cache_dir.exists():
            if known_floor > 0:
                raise WorkshopRegistryError(
                    "historical v3 cache directory missing during recovery; cannot verify prior revocations"
                )
            return {}, None, []

        trusted_history_floor, required_sequences = self._read_history_requirements_unlocked()
        if known_floor > 0 and trusted_history_floor is None:
            raise WorkshopRegistryError(
                "trusted v3 history floor metadata is missing during recovery; cannot verify prior revocations"
            )

        verified_by_seq: dict[int, RegistryV3Index] = {}
        for entry in sorted(self._cache_dir.iterdir(), key=lambda p: p.name):
            if not entry.name.startswith("gen-"):
                continue
            if not entry.is_dir():
                raise WorkshopRegistryError(
                    f"historical v3 generation entry {entry.name} is not a directory"
                )
            suffix = entry.name[4:]
            if not suffix.isdigit():
                raise WorkshopRegistryError(
                    f"historical v3 generation directory {entry.name} has invalid sequence suffix"
                )
            dir_seq = int(suffix)
            idx_path = entry / "registry-v3.json"
            sig_path = entry / "registry-v3.sig"
            if not idx_path.is_file() or not sig_path.is_file():
                raise WorkshopRegistryError(
                    f"historical v3 generation {entry.name} is missing index or signature file during recovery"
                )
            try:
                idx_bytes = idx_path.read_bytes()
                sig_bytes = sig_path.read_bytes()
                verify_registry_signature(idx_bytes, sig_bytes, self._keys)
                parsed = parse_v3_index(idx_bytes)
            except (OSError, WorkshopRegistryError) as exc:
                raise WorkshopRegistryError(
                    f"historical v3 generation {entry.name} failed verification during recovery: {exc}"
                ) from exc
            if parsed.sequence != dir_seq:
                raise WorkshopRegistryError(
                    f"historical v3 generation {entry.name} sequence mismatch ({parsed.sequence} != {dir_seq})"
                )
            verified_by_seq[dir_seq] = parsed

        meta_path = self._current_meta_path()
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if not isinstance(meta, dict):
                    raise ValueError("v3-current.json root must be an object")
                idx_bytes = Path(meta["indexFile"]).read_bytes()
                sig_bytes = Path(meta["sigFile"]).read_bytes()
                verify_registry_signature(idx_bytes, sig_bytes, self._keys)
                cur_parsed = parse_v3_index(idx_bytes)
                if cur_parsed.sequence != meta.get("sequence"):
                    raise ValueError("v3-current.json sequence mismatch")
                verified_by_seq.setdefault(cur_parsed.sequence, cur_parsed)
            except (OSError, KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError, WorkshopRegistryError) as exc:
                raise WorkshopRegistryError(
                    f"current v3 snapshot failed verification during recovery: {exc}"
                ) from exc

        if known_floor > 0 and not verified_by_seq:
            raise WorkshopRegistryError(
                f"no verified historical v3 generations found up to floor {known_floor}"
            )
        if known_floor > 0 and known_floor not in verified_by_seq:
            raise WorkshopRegistryError(
                f"missing verified signed generation for floor gen-{known_floor} during recovery"
            )
        if trusted_history_floor is not None and trusted_history_floor not in verified_by_seq:
            raise WorkshopRegistryError(
                f"missing verified signed history start gen-{trusted_history_floor} during recovery"
            )
        for req_seq in sorted(required_sequences):
            if req_seq not in verified_by_seq:
                raise WorkshopRegistryError(
                    f"incomplete historical v3 generation chain during recovery: missing verified gen-{req_seq}"
                )

        verified_indexes = [verified_by_seq[seq] for seq in sorted(verified_by_seq)]
        reconstructed = _replay_revocations_from_indexes(verified_indexes)
        effective_history_floor = (
            min(trusted_history_floor, min(verified_by_seq))
            if trusted_history_floor is not None and verified_by_seq
            else (min(verified_by_seq) if verified_by_seq else trusted_history_floor)
        )
        return reconstructed, effective_history_floor, sorted(verified_by_seq)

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
            historical_revocations: dict[str, dict[str, Any]] | None = None
            recovered_history_floor: int | None = None
            recovered_ingested_sequences: list[int] | None = None
            if allow_corrupted_recovery:
                (
                    historical_revocations,
                    recovered_history_floor,
                    recovered_ingested_sequences,
                ) = self._reconstruct_historical_revocations_unlocked(known_floor=known_floor)
            self._ledger.ingest_signed_index_unlocked(
                index,
                index_sha256=index_sha256,
                allow_corrupted_recovery=allow_corrupted_recovery,
                recovery_floor_sequence=effective_floor,
                known_floor_sequence=known_floor,
                historical_revocations=historical_revocations,
                recovered_history_floor=recovered_history_floor,
                recovered_ingested_sequences=recovered_ingested_sequences,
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
                "historyFloorSequence": self._ledger._history_floor_sequence,
                "ingestedSequences": list(self._ledger._ingested_sequences),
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
            known_floor = self._read_current_sequence_floor_unlocked()
            if index.sequence != self._ledger._highest_sequence:
                raise WorkshopRegistryError(
                    f"cached v3 snapshot sequence ({index.sequence}) does not match ledger watermark ({self._ledger._highest_sequence})"
                )
            if index.sequence < known_floor:
                raise WorkshopRegistryError(
                    f"cached v3 snapshot sequence ({index.sequence}) lags behind known floor ({known_floor})"
                )
            expected_sha = meta.get("indexSha256")
            actual_sha = hashlib.sha256(index_bytes).hexdigest()
            if not isinstance(expected_sha, str) or not expected_sha or expected_sha != actual_sha:
                raise WorkshopRegistryError("cached v3 snapshot digest mismatch")
            if (
                self._ledger._highest_index_sha256 is None
                or actual_sha != self._ledger._highest_index_sha256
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
        inst_is_registry = inst is not None and inst.source == "registry"

        # Check whether installed exact version matches, is intact, reviewed, compatible, and unrevoked for recommendation
        installed_matches = False
        if inst_is_registry and inst is not None and inst.intact:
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

        best = max(eligible_versions, key=lambda v: semver_sort_key(v.version))
        if inst_is_registry and inst is not None:
            cmp_ver = compare_semver(best.version, inst.version)
            # Never recommend a downgrade (even when the installed copy is damaged/not intact).
            if cmp_ver < 0:
                continue
            if cmp_ver == 0 and inst.intact:
                continue
            update_required = cmp_ver > 0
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


def merge_index_with_revocations(
    index: RegistryV3Index,
    ledger: V3RevocationLedger,
) -> dict[str, Any]:
    """Return a JSON-serializable v3 index dict with active ledger revocations merged in."""

    active_revocations = ledger.list_revocations()
    payload = index.model_dump(by_alias=True, mode="json")
    if not active_revocations:
        return payload

    for mod in payload.get("modules", []):
        mod_id = mod.get("moduleId")
        for ver in mod.get("versions", []):
            ver_str = ver.get("version")
            key = f"{mod_id}@{ver_str}"
            rev = active_revocations.get(key)
            if rev is not None:
                ver["state"] = "blocked"
                existing_rev = ver.get("revocation")
                msg = (
                    existing_rev.get("message")
                    if isinstance(existing_rev, dict) and isinstance(existing_rev.get("message"), dict)
                    else {
                        "zh-CN": f"该版本已被撤销（{rev.get('reasonCode', 'revoked')}）",
                        "en-US": f"This version has been revoked ({rev.get('reasonCode', 'revoked')})",
                    }
                )
                ver["revocation"] = {
                    "reasonCode": rev.get("reasonCode", "revoked"),
                    "severity": rev.get("severity", "critical"),
                    "message": msg,
                }

    existing_keys = {
        f"{r.get('moduleId')}@{r.get('version')}"
        for r in payload.get("revocations", [])
        if isinstance(r, dict) and r.get("restoredAtSequence") is None
    }
    rev_list = list(payload.get("revocations", []))
    for key, rev in sorted(active_revocations.items()):
        if key not in existing_keys:
            rev_list.append(
                {
                    "moduleId": rev["moduleId"],
                    "version": rev["version"],
                    "reasonCode": rev["reasonCode"],
                    "severity": rev["severity"],
                    "revokedAtSequence": rev["revokedAtSequence"],
                }
            )
    payload["revocations"] = rev_list
    return payload
