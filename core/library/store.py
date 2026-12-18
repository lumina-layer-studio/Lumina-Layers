"""SQLite WAL + content-addressed object store for the Lumina local work library.

Lumina 本地作品库核心引擎：SQLite WAL 事务索引 + 内容寻址受管原件隔离存储 + 跨进程独占认领与崩溃恢复。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, TypeVar

from config import MODELS_DIR, OUTPUT_DIR, TEMP_DIR
from core.library.metadata import (
    ExtractedArtifactMetadata,
    extract_artifact_metadata,
    persist_thumbnail_to_cache,
    verify_3mf_archive,
)
from core.library.paths import (
    LIBRARY_PROTOCOL,
    LIBRARY_SCHEMA_VERSION,
    assert_non_overlapping_library_root,
    ensure_no_reparse_point_in_ancestors,
    is_path_inside_root,
    open_verified_regular_file,
    resolve_library_cache_dir,
    resolve_library_root,
    validate_safe_extension,
    validate_sha256,
    validate_single_segment_uuid,
)

if os.name == "nt":
    import msvcrt
else:
    import fcntl

SUPPORTED_READER_VERSION = 1
SUPPORTED_WRITER_VERSION = 1
_BUSY_TIMEOUT_MS = 1000
_WRITE_TOTAL_TIMEOUT_S = 6.0
_WRITE_RETRY_BASE_SLEEP = 0.03
_MAX_EXTERNAL_HASH_BYTES = 256 * 1024 * 1024  # 256 MiB cap when expected_sha256 is omitted
_MAX_VERIFIED_EXTERNAL_HASH_BYTES = 512 * 1024 * 1024  # 512 MiB cap when expected_sha256 is provided
_COPY_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming buffer
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+")
_PROTECTED_SUMMARY_KEYS = frozenset(
    {
        "format",
        "infoSource",
        "projectId",
        "revisionId",
        "hasEmbeddedProject",
        "thumbnailSource",
        "thumbnailStatus",
        "dimensionsMm",
        "dimensionsSource",
        "viewBoxUnits",
    }
)

_T = TypeVar("_T")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS library_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS work (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS asset (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    format TEXT NOT NULL,
    created_at TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'ready',
    row_version INTEGER NOT NULL DEFAULT 1,
    title TEXT,
    summary_json TEXT,
    thumbnail_relpath TEXT,
    source TEXT NOT NULL DEFAULT 'lumina'
);

CREATE TABLE IF NOT EXISTS object (
    sha256 TEXT PRIMARY KEY,
    relpath TEXT UNIQUE NOT NULL,
    bytes INTEGER NOT NULL,
    state TEXT NOT NULL,
    owner_op_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS location (
    id TEXT PRIMARY KEY,
    asset_id TEXT NOT NULL REFERENCES asset(id) ON DELETE CASCADE,
    ownership TEXT NOT NULL,
    root_id TEXT,
    path TEXT NOT NULL,
    file_id TEXT,
    size INTEGER,
    mtime REAL,
    sha256 TEXT,
    state TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS revision (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    digest TEXT,
    asset_id TEXT REFERENCES asset(id) ON DELETE SET NULL,
    origin TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS generation (
    id TEXT PRIMARY KEY,
    work_id TEXT NOT NULL REFERENCES work(id) ON DELETE CASCADE,
    task_id TEXT,
    mode TEXT NOT NULL,
    project_id TEXT,
    revision_id TEXT,
    base_revision_id TEXT,
    dirty_draft INTEGER NOT NULL DEFAULT 0,
    params_digest TEXT,
    summary_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS edge (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generation_id TEXT NOT NULL REFERENCES generation(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    asset_id TEXT NOT NULL REFERENCES asset(id) ON DELETE CASCADE,
    sha256 TEXT,
    ordinal INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS delivery (
    op_id TEXT PRIMARY KEY,
    generation_id TEXT REFERENCES generation(id) ON DELETE SET NULL,
    asset_id TEXT NOT NULL REFERENCES asset(id) ON DELETE CASCADE,
    location_id TEXT REFERENCES location(id) ON DELETE SET NULL,
    via TEXT NOT NULL,
    at TEXT NOT NULL,
    slicer TEXT,
    dispatch_state TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS folder (
    id TEXT PRIMARY KEY,
    authorized_root TEXT UNIQUE NOT NULL,
    volume_id TEXT,
    scan_state TEXT NOT NULL DEFAULT 'idle',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_generation_work_time ON generation(work_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_generation_project_rev ON generation(project_id, revision_id);
CREATE INDEX IF NOT EXISTS idx_location_asset ON location(asset_id);
CREATE INDEX IF NOT EXISTS idx_location_sha256 ON location(sha256);
CREATE INDEX IF NOT EXISTS idx_location_path ON location(path);
CREATE INDEX IF NOT EXISTS idx_delivery_asset ON delivery(asset_id);
CREATE INDEX IF NOT EXISTS idx_delivery_at ON delivery(at DESC);
CREATE INDEX IF NOT EXISTS idx_edge_generation ON edge(generation_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_revision_project_rev ON revision(project_id, revision_id);
"""


class LibraryError(RuntimeError):
    """Base error for local work library operations."""


class LibraryVersionIncompatibleError(LibraryError):
    """Raised when the on-disk library requires a newer Studio reader or writer."""


class LibraryBoundaryError(LibraryError):
    """Raised when a path or identifier violates library isolation boundaries."""


class LibraryObjectConflictError(LibraryError):
    """Raised when a managed object or opId conflicts with an existing or deleting state."""


@dataclass(frozen=True)
class DeliveryRecordResult:
    """Result returned after committing a managed or external delivery."""

    op_id: str
    work_id: str
    asset_id: str
    location_id: str
    generation_id: str
    ownership: str
    via: str
    dispatch_state: str
    format: str
    sha256: str | None
    bytes: int
    managed_relpath: str | None
    external_path: str | None
    thumbnail_relpath: str | None
    deduplicated: bool
    summary: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "op_id": self.op_id,
            "work_id": self.work_id,
            "asset_id": self.asset_id,
            "location_id": self.location_id,
            "generation_id": self.generation_id,
            "ownership": self.ownership,
            "via": self.via,
            "dispatch_state": self.dispatch_state,
            "format": self.format,
            "sha256": self.sha256,
            "bytes": self.bytes,
            "managed_relpath": self.managed_relpath,
            "external_path": self.external_path,
            "thumbnail_relpath": self.thumbnail_relpath,
            "deduplicated": self.deduplicated,
            "summary": self.summary,
        }


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _write_all_fd(fd: int, encoded: bytes) -> None:
    view = memoryview(encoded)
    written = 0
    while written < len(view):
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError("Short write while persisting library data")
        written += n
    os.fsync(fd)


def _atomic_write_json(target: Path, payload: dict[str, Any], *, root: Path | None = None) -> None:
    """Write JSON exclusively to a temp file in the same dir, fsync, and replace."""
    if root is not None:
        ensure_no_reparse_point_in_ancestors(target.parent, root)
        ensure_no_reparse_point_in_ancestors(target, root)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            _write_all_fd(fd, encoded)
        finally:
            os.close(fd)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _create_json_exclusive(target: Path, payload: dict[str, Any], *, root: Path | None = None) -> bool:
    """Create *target* exclusively (O_CREAT | O_EXCL). Returns False if it already exists."""
    if root is not None:
        ensure_no_reparse_point_in_ancestors(target.parent, root)
        ensure_no_reparse_point_in_ancestors(target, root)
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    try:
        _write_all_fd(fd, encoded)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    os.close(fd)
    return True


def _acquire_file_lock(lock_path: Path, *, blocking: bool) -> int | None:
    """Acquire a cross-process OS advisory lock on *lock_path*. Returns fd or None."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == "nt":
            mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, mode, 1)
        else:
            flags = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, flags)
        return fd
    except OSError:
        os.close(fd)
        if not blocking:
            return None
        raise


def _release_file_lock(fd: int) -> None:
    try:
        if os.name == "nt":
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        else:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _stream_copy_and_hash(source: Path, dest_tmp: Path) -> tuple[str, int, str]:
    """Copy *source* into a brand-new *dest_tmp* while computing SHA-256, size, and source file_id.

    Never creates hard links; always writes an independent file and calls fsync.
    """
    src_fd, src_st = open_verified_regular_file(source)
    source_file_id = f"{src_st.st_dev}:{src_st.st_ino}"
    hasher = hashlib.sha256()
    total = 0
    dst_fd = -1
    try:
        dst_fd = os.open(dest_tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(src_fd, "rb", closefd=True) as src_fh, os.fdopen(dst_fd, "wb", closefd=True) as dst_fh:
            src_fd = -1
            dst_fd = -1
            while True:
                chunk = src_fh.read(_COPY_CHUNK_BYTES)
                if not chunk:
                    break
                hasher.update(chunk)
                dst_fh.write(chunk)
                total += len(chunk)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
    except Exception:
        if src_fd >= 0:
            os.close(src_fd)
        if dst_fd >= 0:
            os.close(dst_fd)
        try:
            dest_tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return hasher.hexdigest(), total, source_file_id


def _hash_verified_file(
    path: Path,
    *,
    root: Path | None = None,
    max_bytes: int | None = _MAX_EXTERNAL_HASH_BYTES,
) -> tuple[str | None, int, float, str]:
    """Open *path* once (single handle), stat it, and stream SHA-256 if within *max_bytes*."""
    fd, st = open_verified_regular_file(path, root=root)
    file_id = f"{st.st_dev}:{st.st_ino}"
    if max_bytes is not None and st.st_size > max_bytes:
        os.close(fd)
        return None, st.st_size, st.st_mtime, file_id
    hasher = hashlib.sha256()
    total = 0
    with os.fdopen(fd, "rb", closefd=True) as fh:
        while True:
            chunk = fh.read(_COPY_CHUNK_BYTES)
            if not chunk:
                break
            hasher.update(chunk)
            total += len(chunk)
    return hasher.hexdigest(), total, st.st_mtime, file_id


def _normalize_format(file_path: Path, format_hint: str | None = None) -> tuple[str, str]:
    """Return ``(normalized_format, extension_without_dot)``."""
    ext = (format_hint or file_path.suffix.lstrip(".")).lower().strip()
    ext = re.sub(r"[^a-z0-9]", "", ext)
    if ext in {"lum", "lumina"}:
        return "lumina", "lum"
    if not ext:
        return "bin", "bin"
    return ext, validate_safe_extension(ext)


def _infer_asset_kind(fmt: str, explicit_kind: str | None = None) -> str:
    if explicit_kind in {"model", "project", "image", "attachment"}:
        return explicit_kind
    if fmt in {"3mf", "stl", "obj", "glb", "zip"}:
        return "model"
    if fmt == "lumina":
        return "project"
    if fmt in {"png", "jpg", "jpeg", "webp", "svg"}:
        return "image"
    return "attachment"


def _sanitize_stem(name: str) -> str:
    cleaned = _SAFE_FILENAME_RE.sub("_", name).strip("._-")
    return cleaned[:64] or "lumina_model"


def _canonical_object_relpath(sha256: str, ext: str) -> str:
    valid_sha = validate_sha256(sha256)
    valid_ext = validate_safe_extension(ext)
    return f"objects/{valid_sha[:2]}/{valid_sha}.{valid_ext}"


class LibraryStore:
    """Thread-safe, multi-process-safe local work library store."""

    def __init__(
        self,
        root: str | os.PathLike[str] | None = None,
        *,
        cache_root: str | os.PathLike[str] | None = None,
        forbidden_roots: tuple[str | Path, ...] | None = None,
    ) -> None:
        self.root = resolve_library_root(root)
        self._forbidden_roots = (
            forbidden_roots
            if forbidden_roots is not None
            else (OUTPUT_DIR, TEMP_DIR, MODELS_DIR)
        )
        assert_non_overlapping_library_root(self.root, self._forbidden_roots)
        self._write_lock = threading.RLock()
        self._active_ops_lock = threading.Lock()
        self._inprocess_ops: set[str] = set()
        self.objects_dir = self.root / "objects"
        self.pending_dir = self.root / "pending"
        self.staging_dir = self.root / "staging"
        self.quarantine_dir = self.root / "quarantine"
        self.locks_dir = self.root / "locks"
        self.trash_dir = self.root / "trash"
        self.db_path = self.root / "index.sqlite3"
        self.meta_path = self.root / "library.json"
        self._ensure_layout()
        self._initialize_identity_and_database()
        self.cache_dir = resolve_library_cache_dir(self.library_id, cache_root)
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    def _ensure_layout(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        ensure_no_reparse_point_in_ancestors(self.root, self.root)
        for subdir in (
            self.objects_dir,
            self.pending_dir,
            self.staging_dir,
            self.quarantine_dir,
            self.locks_dir,
            self.trash_dir,
        ):
            subdir.mkdir(parents=True, exist_ok=True)
            ensure_no_reparse_point_in_ancestors(subdir, self.root)

    def _validate_op_id(self, op_id: str | None) -> str:
        if op_id is None:
            return str(uuid.uuid4())
        try:
            return validate_single_segment_uuid(op_id, field_name="op_id")
        except ValueError as exc:
            raise LibraryBoundaryError(str(exc)) from exc

    def _validate_optional_uuid(self, value: str | None, field_name: str) -> str | None:
        if value is None:
            return None
        try:
            return validate_single_segment_uuid(value, field_name=field_name)
        except ValueError as exc:
            raise LibraryBoundaryError(str(exc)) from exc

    @contextmanager
    def _claim_op(self, op_id: str, *, blocking: bool) -> Iterator[bool]:
        """Acquire an exclusive in-process + cross-process lock for *op_id*."""
        valid_op_id = self._validate_op_id(op_id)
        lock_path = self.locks_dir / f"{valid_op_id}.lock"
        ensure_no_reparse_point_in_ancestors(lock_path, self.root)

        with self._active_ops_lock:
            if valid_op_id in self._inprocess_ops:
                if not blocking:
                    yield False
                    return
                raise LibraryObjectConflictError(f"Operation {valid_op_id} is already in progress")
            self._inprocess_ops.add(valid_op_id)

        fd: int | None = None
        try:
            fd = _acquire_file_lock(lock_path, blocking=blocking)
            if fd is None:
                yield False
                return
            yield True
        finally:
            if fd is not None:
                _release_file_lock(fd)
            with self._active_ops_lock:
                self._inprocess_ops.discard(valid_op_id)

    def _initialize_identity_and_database(self) -> None:
        """Cross-process serialized initialization of `library.json` and `index.sqlite3`."""
        init_lock_path = self.locks_dir / ".init.lock"
        ensure_no_reparse_point_in_ancestors(init_lock_path, self.root)
        lock_fd = _acquire_file_lock(init_lock_path, blocking=True)
        try:
            with self._write_lock:
                self.library_id = self._load_or_create_library_identity_locked()
                self._init_database_locked()
        finally:
            _release_file_lock(lock_fd)

    def _read_existing_db_library_id(self) -> str | None:
        if not self.db_path.is_file():
            return None
        ensure_no_reparse_point_in_ancestors(self.db_path, self.root)
        conn = self._connect(_BUSY_TIMEOUT_MS)
        try:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'library_meta'"
            ).fetchone()
            if row is None:
                return None
            meta_row = conn.execute(
                "SELECT value FROM library_meta WHERE key = 'library_id'"
            ).fetchone()
            if meta_row is None:
                return None
            return validate_single_segment_uuid(str(meta_row["value"]), field_name="library_id")
        except (sqlite3.Error, ValueError):
            return None
        finally:
            conn.close()

    def _load_or_create_library_identity_locked(self) -> str:
        ensure_no_reparse_point_in_ancestors(self.meta_path, self.root)
        if self.meta_path.exists():
            try:
                raw_text = self.meta_path.read_text(encoding="utf-8")
                data = json.loads(raw_text)
            except Exception as exc:
                raise LibraryError(
                    f"Corrupted library.json at {self.meta_path}; refusing to overwrite"
                ) from exc
            if not isinstance(data, dict):
                raise LibraryError("Invalid library.json structure; refusing to overwrite")
            raw_id = data.get("libraryId")
            try:
                library_id = validate_single_segment_uuid(str(raw_id or ""), field_name="libraryId")
            except ValueError as exc:
                raise LibraryError("Invalid libraryId in library.json; refusing to overwrite") from exc
            schema_v = int(data.get("schemaVersion", 1))
            min_writer = int(data.get("minWriterVersion", schema_v))
            min_reader = int(data.get("minReaderVersion", 1))
            if schema_v > SUPPORTED_WRITER_VERSION or min_writer > SUPPORTED_WRITER_VERSION:
                raise LibraryVersionIncompatibleError(
                    f"Library schema v{schema_v} / minWriter v{min_writer} exceeds supported v{SUPPORTED_WRITER_VERSION}"
                )
            if min_reader > SUPPORTED_READER_VERSION:
                raise LibraryVersionIncompatibleError(
                    f"Library minReader v{min_reader} exceeds supported v{SUPPORTED_READER_VERSION}"
                )
            return library_id

        db_library_id = self._read_existing_db_library_id()
        library_id = db_library_id or str(uuid.uuid4())
        payload = {
            "protocol": LIBRARY_PROTOCOL,
            "schemaVersion": LIBRARY_SCHEMA_VERSION,
            "minReaderVersion": SUPPORTED_READER_VERSION,
            "minWriterVersion": SUPPORTED_WRITER_VERSION,
            "libraryId": library_id,
            "createdAt": _utc_now_iso(),
        }
        created = _create_json_exclusive(self.meta_path, payload, root=self.root)
        if not created:
            return self._load_or_create_library_identity_locked()
        return library_id

    def _connect(self, busy_timeout_ms: int = _BUSY_TIMEOUT_MS) -> sqlite3.Connection:
        ensure_no_reparse_point_in_ancestors(self.db_path, self.root)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=max(0.1, busy_timeout_ms / 1000.0),
            isolation_level=None,  # explicit BEGIN IMMEDIATE / BEGIN DEFERRED control
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {max(100, int(busy_timeout_ms))};")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = FULL;")
        return conn

    def _assert_writer_version_conn(self, conn: sqlite3.Connection) -> None:
        uv_row = conn.execute("PRAGMA user_version;").fetchone()
        if uv_row is not None and int(uv_row[0]) > SUPPORTED_WRITER_VERSION:
            raise LibraryVersionIncompatibleError(
                f"Database user_version={uv_row[0]} exceeds supported v{SUPPORTED_WRITER_VERSION}"
            )
        row = conn.execute(
            "SELECT value FROM library_meta WHERE key = 'min_writer_version'"
        ).fetchone()
        if row is not None and int(row["value"]) > SUPPORTED_WRITER_VERSION:
            raise LibraryVersionIncompatibleError(
                f"Database min_writer_version={row['value']} exceeds supported v{SUPPORTED_WRITER_VERSION}"
            )

    def _assert_reader_version_conn(self, conn: sqlite3.Connection) -> None:
        row = conn.execute(
            "SELECT value FROM library_meta WHERE key = 'min_reader_version'"
        ).fetchone()
        if row is not None and int(row["value"]) > SUPPORTED_READER_VERSION:
            raise LibraryVersionIncompatibleError(
                f"Database min_reader_version={row['value']} exceeds supported v{SUPPORTED_READER_VERSION}"
            )

    def _run_write_tx(
        self,
        fn: Callable[[sqlite3.Connection], _T],
        *,
        check_version: bool = True,
        timeout_s: float = _WRITE_TOTAL_TIMEOUT_S,
    ) -> _T:
        """Serialize in-process writes and retry SQLite busy/locked within a single total deadline."""
        deadline = time.monotonic() + max(0.2, timeout_s)
        with self._write_lock:
            last_exc: Exception | None = None
            attempt = 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 and attempt > 0:
                    break
                busy_ms = max(100, min(_BUSY_TIMEOUT_MS, int(max(remaining, 0.1) * 1000)))
                conn: sqlite3.Connection | None = None
                try:
                    conn = self._connect(busy_timeout_ms=busy_ms)
                    conn.execute("BEGIN IMMEDIATE;")
                    if check_version:
                        self._assert_writer_version_conn(conn)
                    result = fn(conn)
                    conn.execute("COMMIT;")
                    return result
                except sqlite3.OperationalError as exc:
                    if conn is not None:
                        try:
                            conn.execute("ROLLBACK;")
                        except sqlite3.Error:
                            pass
                    msg = str(exc).lower()
                    remaining_after = deadline - time.monotonic()
                    if ("locked" in msg or "busy" in msg) and remaining_after > 0:
                        last_exc = exc
                        sleep_s = min(_WRITE_RETRY_BASE_SLEEP * (2 ** min(attempt, 4)), remaining_after)
                        attempt += 1
                        time.sleep(max(0.01, sleep_s))
                        continue
                    raise
                except Exception:
                    if conn is not None:
                        try:
                            conn.execute("ROLLBACK;")
                        except sqlite3.Error:
                            pass
                    raise
                finally:
                    if conn is not None:
                        conn.close()
            if last_exc is not None:
                raise last_exc
            raise sqlite3.OperationalError("database is locked (write deadline exceeded)")

    def _init_database_locked(self) -> None:
        def _setup(conn: sqlite3.Connection) -> None:
            current_uv = conn.execute("PRAGMA user_version;").fetchone()[0]
            if current_uv > SUPPORTED_WRITER_VERSION:
                raise LibraryVersionIncompatibleError(
                    f"Database user_version={current_uv} exceeds supported v{SUPPORTED_WRITER_VERSION}"
                )
            for stmt in _SCHEMA_SQL.split(";"):
                cleaned = stmt.strip()
                if cleaned:
                    conn.execute(cleaned)
            self._assert_writer_version_conn(conn)
            self._assert_reader_version_conn(conn)
            existing_id_row = conn.execute(
                "SELECT value FROM library_meta WHERE key = 'library_id'"
            ).fetchone()
            if existing_id_row is not None and str(existing_id_row["value"]).lower() != self.library_id.lower():
                raise LibraryError(
                    f"Library identity mismatch: library.json={self.library_id}, sqlite={existing_id_row['value']}"
                )
            conn.execute(
                "INSERT OR IGNORE INTO library_meta(key, value) VALUES ('library_id', ?)",
                (self.library_id,),
            )
            conn.execute(
                "INSERT OR IGNORE INTO library_meta(key, value) VALUES ('schema_version', ?)",
                (str(LIBRARY_SCHEMA_VERSION),),
            )
            conn.execute(
                "INSERT OR IGNORE INTO library_meta(key, value) VALUES ('min_reader_version', ?)",
                (str(SUPPORTED_READER_VERSION),),
            )
            conn.execute(
                "INSERT OR IGNORE INTO library_meta(key, value) VALUES ('min_writer_version', ?)",
                (str(SUPPORTED_WRITER_VERSION),),
            )
            if current_uv == 0:
                conn.execute(f"PRAGMA user_version = {LIBRARY_SCHEMA_VERSION};")

        self._run_write_tx(_setup, check_version=False)

    def _pending_path(self, op_id: str) -> Path:
        valid_op_id = self._validate_op_id(op_id)
        path = self.pending_dir / f"{valid_op_id}.json"
        ensure_no_reparse_point_in_ancestors(path, self.root)
        return path

    def _staging_path(self, op_id: str) -> Path:
        valid_op_id = self._validate_op_id(op_id)
        path = self.staging_dir / f"{valid_op_id}.tmp"
        ensure_no_reparse_point_in_ancestors(path, self.root)
        return path

    def _write_pending_record(self, op_id: str, payload: dict[str, Any]) -> Path:
        pending_path = self._pending_path(op_id)
        _atomic_write_json(pending_path, payload, root=self.root)
        return pending_path

    def _remove_pending_record(self, op_id: str) -> None:
        try:
            self._pending_path(op_id).unlink(missing_ok=True)
        except (OSError, LibraryBoundaryError):
            pass

    def _quarantine_file(self, src: Path, label: str) -> Path | None:
        if not src.exists():
            return None
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_label = _sanitize_stem(label)
        dest = self.quarantine_dir / f"{safe_label}.{stamp}.{uuid.uuid4().hex[:8]}{src.suffix or '.bin'}"
        ensure_no_reparse_point_in_ancestors(dest, self.root)
        try:
            os.replace(src, dest)
            return dest
        except OSError:
            return None

    def _merge_summary(
        self,
        extracted: ExtractedArtifactMetadata,
        extra_summary: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Merge caller extra_summary while protecting verified extracted fields."""
        merged: dict[str, Any] = {}
        if isinstance(extra_summary, dict):
            for key, value in extra_summary.items():
                if value is not None and key not in _PROTECTED_SUMMARY_KEYS:
                    merged[key] = value
        merged.update(extracted.to_summary_dict())
        return merged

    def _save_thumbnail_if_any(
        self,
        sha256: str | None,
        extracted: ExtractedArtifactMetadata,
        merged_summary: dict[str, Any],
    ) -> str | None:
        if not extracted.thumbnail_png_bytes or not sha256:
            return None
        try:
            return persist_thumbnail_to_cache(self.cache_dir, sha256, extracted.thumbnail_png_bytes)
        except (OSError, ValueError):
            merged_summary["thumbnailStatus"] = "rebuild_required"
            return None

    def _verify_idempotent_delivery(
        self,
        existing: DeliveryRecordResult,
        *,
        ownership: str,
        via: str,
        fmt: str,
        sha256: str | None = None,
    ) -> DeliveryRecordResult:
        if existing.ownership != ownership or existing.via != via or existing.format != fmt:
            raise LibraryObjectConflictError(
                f"op_id {existing.op_id} is already bound to a different delivery "
                f"({existing.ownership}/{existing.via}/{existing.format})"
            )
        if sha256 and existing.sha256 and existing.sha256.lower() != sha256.lower():
            raise LibraryObjectConflictError(
                f"op_id {existing.op_id} is already bound to different content bytes"
            )
        return existing

    def _verify_existing_object_on_disk(self, relpath: str, expected_sha256: str, expected_bytes: int) -> tuple[bool, os.stat_result | None]:
        """Verify canonical object bytes + size + reparse boundary OUTSIDE SQLite transactions."""
        try:
            obj_path = self.root / relpath
            ensure_no_reparse_point_in_ancestors(obj_path, self.root)
            actual_sha, actual_size, _, _ = _hash_verified_file(
                obj_path,
                root=self.root,
                max_bytes=None,
            )
            if actual_sha == expected_sha256 and actual_size == expected_bytes:
                return True, os.lstat(obj_path)
        except (OSError, ValueError):
            return False, None
        return False, None

    def _publish_staging_to_canonical(
        self,
        staging_tmp: Path,
        target_obj_path: Path,
        sha256: str,
        byte_size: int,
    ) -> None:
        """Atomically publish *staging_tmp* to *target_obj_path* without overwriting mismatched bytes."""
        target_obj_path.parent.mkdir(parents=True, exist_ok=True)
        ensure_no_reparse_point_in_ancestors(target_obj_path.parent, self.root)
        ensure_no_reparse_point_in_ancestors(target_obj_path, self.root)
        try:
            os.link(staging_tmp, target_obj_path)
            staging_tmp.unlink(missing_ok=True)
            return
        except FileExistsError:
            ok, _ = self._verify_existing_object_on_disk(
                str(target_obj_path.relative_to(self.root)).replace("\\", "/"),
                sha256,
                byte_size,
            )
            if ok:
                staging_tmp.unlink(missing_ok=True)
                return
            raise LibraryObjectConflictError(
                f"Canonical object path already occupied by mismatched bytes: {target_obj_path.name}"
            )
        except OSError:
            # Fallback for filesystems that forbid hardlinks (still protected by publishing owner_op_id)
            if target_obj_path.exists():
                ok, _ = self._verify_existing_object_on_disk(
                    str(target_obj_path.relative_to(self.root)).replace("\\", "/"),
                    sha256,
                    byte_size,
                )
                if ok:
                    staging_tmp.unlink(missing_ok=True)
                    return
                raise LibraryObjectConflictError(
                    f"Canonical object path already occupied by mismatched bytes: {target_obj_path.name}"
                )
            os.replace(staging_tmp, target_obj_path)

    def _insert_delivery_graph(
        self,
        conn: sqlite3.Connection,
        *,
        op_id: str,
        work_id: str,
        asset_id: str,
        location_id: str,
        generation_id: str | None,
        ownership: str,
        location_path: str,
        file_id_str: str,
        byte_size: int,
        mtime: float,
        sha256: str | None,
        fmt: str,
        asset_kind: str,
        title: str,
        mode: str,
        task_id: str | None,
        project_id: str | None,
        revision_id: str | None,
        base_revision_id: str | None,
        dirty_draft: bool,
        params_digest: str | None,
        merged_summary: dict[str, Any],
        thumb_relpath: str | None,
        source: str,
        via: str,
        slicer: str | None,
        dispatch_state: str,
        has_embedded_project: bool,
        deduplicated: bool,
    ) -> DeliveryRecordResult:
        """Shared relational graph commit for both managed and external deliveries."""
        commit_ts = _utc_now_iso()
        conn.execute(
            """
            INSERT INTO work(id, title, created_at, updated_at, pinned)
            VALUES (?, ?, ?, ?, 0)
            ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at
            """,
            (work_id, title, commit_ts, commit_ts),
        )
        conn.execute(
            """
            INSERT INTO asset(id, kind, format, created_at, state, row_version, title, summary_json, thumbnail_relpath, source)
            VALUES (?, ?, ?, ?, 'ready', 1, ?, ?, ?, ?)
            """,
            (
                asset_id,
                asset_kind,
                fmt,
                commit_ts,
                title,
                json.dumps(merged_summary, ensure_ascii=False),
                thumb_relpath,
                source,
            ),
        )
        conn.execute(
            """
            INSERT INTO location(id, asset_id, ownership, root_id, path, file_id, size, mtime, sha256, state, created_at, updated_at)
            VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, 'active', ?, ?)
            """,
            (
                location_id,
                asset_id,
                ownership,
                location_path,
                file_id_str,
                byte_size,
                mtime,
                sha256,
                commit_ts,
                commit_ts,
            ),
        )

        resolved_generation_id = generation_id
        if resolved_generation_id is None and task_id:
            existing_gen = conn.execute(
                "SELECT id FROM generation WHERE work_id = ? AND task_id = ? ORDER BY created_at DESC LIMIT 1",
                (work_id, task_id),
            ).fetchone()
            if existing_gen is not None:
                resolved_generation_id = str(existing_gen["id"])
        if resolved_generation_id is None:
            resolved_generation_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO generation(
                    id, work_id, task_id, mode, project_id, revision_id,
                    base_revision_id, dirty_draft, params_digest, summary_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    resolved_generation_id,
                    work_id,
                    task_id,
                    mode,
                    project_id,
                    revision_id,
                    base_revision_id,
                    1 if dirty_draft else 0,
                    params_digest,
                    json.dumps(merged_summary, ensure_ascii=False),
                    commit_ts,
                ),
            )
        conn.execute(
            """
            INSERT INTO edge(generation_id, role, asset_id, sha256, ordinal)
            VALUES (?, 'output', ?, ?, 0)
            """,
            (resolved_generation_id, asset_id, sha256),
        )
        if project_id and (revision_id or base_revision_id):
            revision_digest = sha256 if asset_kind == "project" else None
            conn.execute(
                """
                INSERT INTO revision(id, project_id, revision_id, digest, asset_id, origin, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    project_id,
                    revision_id or base_revision_id,
                    revision_digest,
                    asset_id,
                    "embedded_snapshot" if has_embedded_project else (
                        "base_baseline" if dirty_draft else "file"
                    ),
                    commit_ts,
                ),
            )
        conn.execute(
            """
            INSERT INTO delivery(op_id, generation_id, asset_id, location_id, via, at, slicer, dispatch_state)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                op_id,
                resolved_generation_id,
                asset_id,
                location_id,
                via,
                commit_ts,
                slicer,
                dispatch_state,
            ),
        )
        return DeliveryRecordResult(
            op_id=op_id,
            work_id=work_id,
            asset_id=asset_id,
            location_id=location_id,
            generation_id=resolved_generation_id,
            ownership=ownership,
            via=via,
            dispatch_state=dispatch_state,
            format=fmt,
            sha256=sha256,
            bytes=byte_size,
            managed_relpath=location_path if ownership == "managed" else None,
            external_path=location_path if ownership == "external" else None,
            thumbnail_relpath=thumb_relpath,
            deduplicated=deduplicated,
            summary=merged_summary,
        )

    def record_managed_delivery(
        self,
        source_path: str | os.PathLike[str],
        *,
        via: str,
        op_id: str | None = None,
        title: str | None = None,
        mode: str | None = None,
        work_id: str | None = None,
        task_id: str | None = None,
        project_id: str | None = None,
        revision_id: str | None = None,
        base_revision_id: str | None = None,
        dirty_draft: bool = False,
        params_digest: str | None = None,
        slicer: str | None = None,
        format_hint: str | None = None,
        kind: str | None = None,
        source: str = "lumina",
        summary: dict[str, Any] | None = None,
        dispatch_state: str = "saved",
        source_name: str | None = None,
        _already_claimed: bool = False,
        _precomputed_staging: tuple[Path, str, int] | None = None,
    ) -> DeliveryRecordResult:
        """Atomically persist a canonical managed copy into `objects/` and commit metadata."""
        resolved_op_id = self._validate_op_id(op_id)
        resolved_work_id = self._validate_optional_uuid(work_id, "work_id") or str(uuid.uuid4())

        if _already_claimed:
            return self._record_managed_delivery_claimed(
                source_path,
                resolved_op_id=resolved_op_id,
                resolved_work_id=resolved_work_id,
                via=via,
                title=title,
                mode=mode,
                task_id=task_id,
                project_id=project_id,
                revision_id=revision_id,
                base_revision_id=base_revision_id,
                dirty_draft=dirty_draft,
                params_digest=params_digest,
                slicer=slicer,
                format_hint=format_hint,
                kind=kind,
                source=source,
                summary=summary,
                dispatch_state=dispatch_state,
                source_name=source_name,
                precomputed_staging=_precomputed_staging,
            )

        with self._claim_op(resolved_op_id, blocking=True):
            return self._record_managed_delivery_claimed(
                source_path,
                resolved_op_id=resolved_op_id,
                resolved_work_id=resolved_work_id,
                via=via,
                title=title,
                mode=mode,
                task_id=task_id,
                project_id=project_id,
                revision_id=revision_id,
                base_revision_id=base_revision_id,
                dirty_draft=dirty_draft,
                params_digest=params_digest,
                slicer=slicer,
                format_hint=format_hint,
                kind=kind,
                source=source,
                summary=summary,
                dispatch_state=dispatch_state,
                source_name=source_name,
                precomputed_staging=_precomputed_staging,
            )

    def _record_managed_delivery_claimed(
        self,
        source_path: str | os.PathLike[str],
        *,
        resolved_op_id: str,
        resolved_work_id: str,
        via: str,
        title: str | None,
        mode: str | None,
        task_id: str | None,
        project_id: str | None,
        revision_id: str | None,
        base_revision_id: str | None,
        dirty_draft: bool,
        params_digest: str | None,
        slicer: str | None,
        format_hint: str | None,
        kind: str | None,
        source: str,
        summary: dict[str, Any] | None,
        dispatch_state: str,
        source_name: str | None,
        precomputed_staging: tuple[Path, str, int] | None,
    ) -> DeliveryRecordResult:
        src = Path(source_path).resolve()
        if precomputed_staging is None and not src.is_file():
            raise FileNotFoundError(f"Source deliverable not found: {source_path}")

        fmt, ext = _normalize_format(src, format_hint)
        asset_kind = _infer_asset_kind(fmt, kind)
        now = _utc_now_iso()
        effective_source_name = (source_name or src.stem).strip() or "Untitled"

        # 1) Copy to staging (or reuse verified precomputed staging during recovery) OUTSIDE tx
        staging_tmp = self._staging_path(resolved_op_id)
        if precomputed_staging is not None:
            staging_tmp, sha256, byte_size = precomputed_staging
            source_file_id: str | None = None
        else:
            existing = self.get_delivery(resolved_op_id)
            if existing is not None:
                # Verify source matches existing delivery before returning idempotently
                src_sha, _, _, _ = _hash_verified_file(src, max_bytes=None)
                return self._verify_idempotent_delivery(
                    existing,
                    ownership="managed",
                    via=via,
                    fmt=fmt,
                    sha256=src_sha,
                )

            pending_payload: dict[str, Any] = {
                "protocol": 1,
                "opId": resolved_op_id,
                "ownership": "managed",
                "via": via,
                "sourcePath": str(src),
                "sourceName": effective_source_name,
                "format": fmt,
                "ext": ext,
                "kind": asset_kind,
                "title": title or effective_source_name,
                "mode": mode or "",
                "workId": resolved_work_id,
                "taskId": task_id,
                "projectId": project_id,
                "revisionId": revision_id,
                "baseRevisionId": base_revision_id,
                "dirtyDraft": bool(dirty_draft),
                "paramsDigest": params_digest,
                "slicer": slicer,
                "source": source,
                "summary": summary or {},
                "createdAt": now,
            }
            self._write_pending_record(resolved_op_id, pending_payload)

            if staging_tmp.exists():
                staging_tmp.unlink(missing_ok=True)
            sha256, byte_size, source_file_id = _stream_copy_and_hash(src, staging_tmp)
            pending_payload["expectedSha256"] = sha256
            pending_payload["bytes"] = byte_size
            pending_payload["sourceFileId"] = source_file_id
            self._write_pending_record(resolved_op_id, pending_payload)

        # Idempotent check after hashing (covers recovery path too)
        existing_after = self.get_delivery(resolved_op_id)
        if existing_after is not None:
            staging_tmp.unlink(missing_ok=True)
            self._remove_pending_record(resolved_op_id)
            return self._verify_idempotent_delivery(
                existing_after,
                ownership="managed",
                via=via,
                fmt=fmt,
                sha256=sha256,
            )

        relpath = _canonical_object_relpath(sha256, ext)
        target_obj_path = self.root / relpath

        # 2) Extract metadata & thumbnail OUTSIDE SQLite tx (pass real source_name, NEVER staging UUID!)
        extracted = extract_artifact_metadata(
            staging_tmp if staging_tmp.is_file() else src,
            format_hint=fmt,
            source_name=effective_source_name,
        )
        merged_summary = self._merge_summary(extracted, summary)
        thumb_relpath = self._save_thumbnail_if_any(sha256, extracted, merged_summary)
        effective_title = (title or extracted.title or effective_source_name).strip() or "Untitled"
        effective_mode = (mode or extracted.craft_mode or "").strip()
        effective_project_id = project_id or extracted.project_id
        effective_revision_id = None if dirty_draft else (revision_id or extracted.revision_id)

        # 3) Probe existing object state & verify bytes OUTSIDE write tx
        existing_obj_verified = False
        existing_obj_relpath: str | None = None
        existing_obj_stat: os.stat_result | None = None
        read_conn = self._connect()
        try:
            self._assert_reader_version_conn(read_conn)
            probe_row = read_conn.execute(
                "SELECT relpath, bytes, state FROM object WHERE sha256 = ?",
                (sha256,),
            ).fetchone()
            if probe_row is not None and probe_row["state"] == "ready":
                ok, st_res = self._verify_existing_object_on_disk(
                    str(probe_row["relpath"]),
                    sha256,
                    int(probe_row["bytes"]),
                )
                if ok and st_res is not None:
                    existing_obj_verified = True
                    existing_obj_relpath = str(probe_row["relpath"])
                    existing_obj_stat = st_res
        finally:
            read_conn.close()

        # 4) Short tx: reserve publishing slot or confirm reuse of verified ready object (ZERO disk stat inside tx!)
        def _reserve(conn: sqlite3.Connection) -> tuple[bool, bool, str]:
            row = conn.execute(
                "SELECT relpath, bytes, state, owner_op_id FROM object WHERE sha256 = ?",
                (sha256,),
            ).fetchone()
            if row is not None:
                if row["state"] == "deleting":
                    raise LibraryObjectConflictError(
                        f"Object {sha256} is currently marked deleting and cannot be resurrected"
                    )
                if row["state"] == "ready":
                    if existing_obj_verified and existing_obj_relpath == row["relpath"]:
                        return False, True, str(row["relpath"])
                    # Ready row existed but disk file was missing or tampered -> reclaim publishing slot
                    conn.execute(
                        """
                        UPDATE object
                        SET state = 'publishing', owner_op_id = ?, relpath = ?, bytes = ?, updated_at = ?
                        WHERE sha256 = ? AND state = 'ready'
                        """,
                        (resolved_op_id, relpath, byte_size, _utc_now_iso(), sha256),
                    )
                    return True, False, relpath
                if row["state"] == "publishing":
                    if row["owner_op_id"] != resolved_op_id:
                        raise LibraryObjectConflictError(
                            f"Object {sha256} is being published by another operation"
                        )
                    return True, False, str(row["relpath"])

            conn.execute(
                """
                INSERT INTO object(sha256, relpath, bytes, state, owner_op_id, created_at, updated_at)
                VALUES (?, ?, ?, 'publishing', ?, ?, ?)
                """,
                (sha256, relpath, byte_size, resolved_op_id, now, now),
            )
            return True, False, relpath

        try:
            need_publish, deduplicated, canonical_relpath = self._run_write_tx(_reserve)
        except Exception:
            if precomputed_staging is None:
                staging_tmp.unlink(missing_ok=True)
            raise

        canonical_obj_path = self.root / canonical_relpath

        # 5) Publish staging file to canonical objects/<2>/<sha256>.<ext> OUTSIDE tx
        try:
            if need_publish:
                if staging_tmp.is_file():
                    self._publish_staging_to_canonical(staging_tmp, canonical_obj_path, sha256, byte_size)
                else:
                    ok, _ = self._verify_existing_object_on_disk(canonical_relpath, sha256, byte_size)
                    if not ok:
                        raise LibraryError(f"Staging file missing during publish for {resolved_op_id}")
            else:
                staging_tmp.unlink(missing_ok=True)
        except Exception:
            raise

        # 6) Stat the ACTUAL canonical path OUTSIDE tx (fixes different-extension dedup bug!)
        if deduplicated and existing_obj_stat is not None:
            st = existing_obj_stat
        else:
            ensure_no_reparse_point_in_ancestors(canonical_obj_path, self.root)
            st = os.lstat(canonical_obj_path)
        file_id_str = f"{st.st_dev}:{st.st_ino}"

        asset_id = str(uuid.uuid4())
        location_id = str(uuid.uuid4())

        # 7) Short tx: conditional state check/transition + relational graph commit
        def _commit(conn: sqlite3.Connection) -> DeliveryRecordResult:
            commit_ts = _utc_now_iso()
            if deduplicated:
                obj_row = conn.execute(
                    "SELECT relpath, bytes, state FROM object WHERE sha256 = ?",
                    (sha256,),
                ).fetchone()
                if obj_row is None or obj_row["state"] != "ready":
                    raise LibraryObjectConflictError(
                        f"Deduplicated object {sha256} is no longer ready"
                    )
                final_relpath = str(obj_row["relpath"])
            else:
                cur = conn.execute(
                    """
                    UPDATE object
                    SET state = 'ready', owner_op_id = NULL, updated_at = ?
                    WHERE sha256 = ? AND state = 'publishing' AND owner_op_id = ?
                    """,
                    (commit_ts, sha256, resolved_op_id),
                )
                if cur.rowcount != 1:
                    raise LibraryObjectConflictError(
                        f"Lost publishing ownership for object {sha256}"
                    )
                final_relpath = canonical_relpath

            return self._insert_delivery_graph(
                conn,
                op_id=resolved_op_id,
                work_id=resolved_work_id,
                asset_id=asset_id,
                location_id=location_id,
                generation_id=None,
                ownership="managed",
                location_path=final_relpath,
                file_id_str=file_id_str,
                byte_size=byte_size,
                mtime=st.st_mtime,
                sha256=sha256,
                fmt=fmt,
                asset_kind=asset_kind,
                title=effective_title,
                mode=effective_mode,
                task_id=task_id,
                project_id=effective_project_id,
                revision_id=effective_revision_id,
                base_revision_id=base_revision_id,
                dirty_draft=dirty_draft,
                params_digest=params_digest,
                merged_summary=merged_summary,
                thumb_relpath=thumb_relpath,
                source=source,
                via=via,
                slicer=slicer,
                dispatch_state=dispatch_state,
                has_embedded_project=extracted.has_embedded_project,
                deduplicated=deduplicated,
            )

        result = self._run_write_tx(_commit)
        self._remove_pending_record(resolved_op_id)
        return result

    def record_external_delivery(
        self,
        external_path: str | os.PathLike[str],
        *,
        via: str,
        op_id: str | None = None,
        title: str | None = None,
        mode: str | None = None,
        work_id: str | None = None,
        task_id: str | None = None,
        project_id: str | None = None,
        revision_id: str | None = None,
        base_revision_id: str | None = None,
        dirty_draft: bool = False,
        expected_sha256: str | None = None,
        format_hint: str | None = None,
        kind: str | None = None,
        source: str = "lumina",
        summary: dict[str, Any] | None = None,
        _already_claimed: bool = False,
    ) -> DeliveryRecordResult:
        """Index a user-saved external file WITHOUT copying its bytes into `objects/`."""
        resolved_op_id = self._validate_op_id(op_id)
        resolved_work_id = self._validate_optional_uuid(work_id, "work_id") or str(uuid.uuid4())
        validated_expected = (
            validate_sha256(expected_sha256, field_name="expected_sha256")
            if expected_sha256
            else None
        )

        if _already_claimed:
            return self._record_external_delivery_claimed(
                external_path,
                resolved_op_id=resolved_op_id,
                resolved_work_id=resolved_work_id,
                via=via,
                title=title,
                mode=mode,
                task_id=task_id,
                project_id=project_id,
                revision_id=revision_id,
                base_revision_id=base_revision_id,
                dirty_draft=dirty_draft,
                validated_expected=validated_expected,
                format_hint=format_hint,
                kind=kind,
                source=source,
                summary=summary,
            )

        with self._claim_op(resolved_op_id, blocking=True):
            return self._record_external_delivery_claimed(
                external_path,
                resolved_op_id=resolved_op_id,
                resolved_work_id=resolved_work_id,
                via=via,
                title=title,
                mode=mode,
                task_id=task_id,
                project_id=project_id,
                revision_id=revision_id,
                base_revision_id=base_revision_id,
                dirty_draft=dirty_draft,
                validated_expected=validated_expected,
                format_hint=format_hint,
                kind=kind,
                source=source,
                summary=summary,
            )

    def _record_external_delivery_claimed(
        self,
        external_path: str | os.PathLike[str],
        *,
        resolved_op_id: str,
        resolved_work_id: str,
        via: str,
        title: str | None,
        mode: str | None,
        task_id: str | None,
        project_id: str | None,
        revision_id: str | None,
        base_revision_id: str | None,
        dirty_draft: bool,
        validated_expected: str | None,
        format_hint: str | None,
        kind: str | None,
        source: str,
        summary: dict[str, Any] | None,
    ) -> DeliveryRecordResult:
        target = Path(external_path).expanduser()
        if not target.is_absolute():
            raise LibraryBoundaryError("External saved path must be absolute")
        resolved = target.resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"External file not found: {external_path}")

        if is_path_inside_root(resolved, self.root):
            raise LibraryBoundaryError(
                "Refusing to register a path inside the managed library root as an external file"
            )
        for forbidden in self._forbidden_roots:
            if forbidden and is_path_inside_root(resolved, forbidden):
                raise LibraryBoundaryError(
                    f"Refusing to register transient workspace path as an external file: {resolved}"
                )

        fmt, _ext = _normalize_format(resolved, format_hint)
        asset_kind = _infer_asset_kind(fmt, kind)
        now = _utc_now_iso()

        # Single-handle stat + hash; always verify full SHA-256 up to 512 MiB when expected_sha256 is provided
        hash_limit = _MAX_VERIFIED_EXTERNAL_HASH_BYTES if validated_expected else _MAX_EXTERNAL_HASH_BYTES
        sha256, byte_size, mtime, file_id_str = _hash_verified_file(resolved, max_bytes=hash_limit)

        existing = self.get_delivery(resolved_op_id)
        if existing is not None:
            self._remove_pending_record(resolved_op_id)
            return self._verify_idempotent_delivery(
                existing,
                ownership="external",
                via=via,
                fmt=fmt,
                sha256=sha256,
            )

        if validated_expected:
            if sha256 is None or validated_expected != sha256.lower():
                raise LibraryError("External file SHA-256 does not match expected digest")

        self._write_pending_record(
            resolved_op_id,
            {
                "protocol": 1,
                "opId": resolved_op_id,
                "ownership": "external",
                "via": via,
                "sourcePath": str(resolved),
                "expectedSha256": validated_expected or sha256,
                "bytes": byte_size,
                "sourceFileId": file_id_str,
                "format": fmt,
                "kind": asset_kind,
                "title": title or resolved.stem,
                "mode": mode or "",
                "workId": resolved_work_id,
                "taskId": task_id,
                "projectId": project_id,
                "revisionId": revision_id,
                "baseRevisionId": base_revision_id,
                "dirtyDraft": bool(dirty_draft),
                "source": source,
                "summary": summary or {},
                "createdAt": now,
            },
        )

        extracted = extract_artifact_metadata(resolved, format_hint=fmt, source_name=resolved.stem)
        merged_summary = self._merge_summary(extracted, summary)
        thumb_relpath = self._save_thumbnail_if_any(sha256, extracted, merged_summary)
        effective_title = (title or extracted.title or resolved.stem).strip() or "Untitled"
        effective_mode = (mode or extracted.craft_mode or "").strip()
        effective_project_id = project_id or extracted.project_id
        effective_revision_id = None if dirty_draft else (revision_id or extracted.revision_id)

        asset_id = str(uuid.uuid4())
        location_id = str(uuid.uuid4())
        norm_path = str(resolved)

        def _commit(conn: sqlite3.Connection) -> DeliveryRecordResult:
            commit_ts = _utc_now_iso()
            conn.execute(
                """
                UPDATE location
                SET state = 'superseded', updated_at = ?
                WHERE ownership = 'external' AND path = ? AND state = 'active'
                  AND (sha256 IS NULL OR sha256 != ? OR size != ?)
                """,
                (commit_ts, norm_path, sha256 or "", byte_size),
            )
            return self._insert_delivery_graph(
                conn,
                op_id=resolved_op_id,
                work_id=resolved_work_id,
                asset_id=asset_id,
                location_id=location_id,
                generation_id=None,
                ownership="external",
                location_path=norm_path,
                file_id_str=file_id_str,
                byte_size=byte_size,
                mtime=mtime,
                sha256=sha256,
                fmt=fmt,
                asset_kind=asset_kind,
                title=effective_title,
                mode=effective_mode,
                task_id=task_id,
                project_id=effective_project_id,
                revision_id=effective_revision_id,
                base_revision_id=base_revision_id,
                dirty_draft=dirty_draft,
                params_digest=None,
                merged_summary=merged_summary,
                thumb_relpath=thumb_relpath,
                source=source,
                via=via,
                slicer=None,
                dispatch_state="completed",
                has_embedded_project=False,
                deduplicated=False,
            )

        result = self._run_write_tx(_commit)
        self._remove_pending_record(resolved_op_id)
        return result

    def try_mark_object_deleting(self, sha256: str) -> bool:
        """Atomically transition an unreferenced ready object to 'deleting'."""
        valid_sha = validate_sha256(sha256)

        def _mark(conn: sqlite3.Connection) -> bool:
            cur = conn.execute(
                """
                UPDATE object
                SET state = 'deleting', updated_at = ?
                WHERE sha256 = ? AND state = 'ready'
                  AND NOT EXISTS (
                      SELECT 1 FROM location
                      WHERE ownership = 'managed' AND state = 'active' AND sha256 = ?
                  )
                """,
                (_utc_now_iso(), valid_sha, valid_sha),
            )
            return cur.rowcount == 1

        return self._run_write_tx(_mark)

    def update_delivery_dispatch_state(
        self,
        op_id: str,
        dispatch_state: str,
        *,
        slicer: str | None = None,
    ) -> bool:
        """Update the dispatch_state (and optional slicer id) of a committed delivery."""
        valid_op_id = self._validate_op_id(op_id)

        def _update(conn: sqlite3.Connection) -> bool:
            if slicer is not None:
                cur = conn.execute(
                    "UPDATE delivery SET dispatch_state = ?, slicer = ? WHERE op_id = ?",
                    (dispatch_state, slicer, valid_op_id),
                )
            else:
                cur = conn.execute(
                    "UPDATE delivery SET dispatch_state = ? WHERE op_id = ?",
                    (dispatch_state, valid_op_id),
                )
            return cur.rowcount > 0

        return self._run_write_tx(_update)

    def get_delivery(self, op_id: str) -> DeliveryRecordResult | None:
        valid_op_id = self._validate_op_id(op_id)
        conn = self._connect()
        try:
            self._assert_reader_version_conn(conn)
            row = conn.execute(
                """
                SELECT
                    d.op_id, d.generation_id, d.asset_id, d.location_id, d.via, d.dispatch_state,
                    a.format, a.summary_json, a.thumbnail_relpath,
                    l.ownership, l.path, l.sha256, l.size,
                    g.work_id
                FROM delivery d
                JOIN asset a ON a.id = d.asset_id
                LEFT JOIN location l ON l.id = d.location_id
                LEFT JOIN generation g ON g.id = d.generation_id
                WHERE d.op_id = ?
                """,
                (valid_op_id,),
            ).fetchone()
            if row is None:
                return None
            summary = json.loads(row["summary_json"]) if row["summary_json"] else {}
            ownership = row["ownership"] or "managed"
            return DeliveryRecordResult(
                op_id=row["op_id"],
                work_id=row["work_id"] or "",
                asset_id=row["asset_id"],
                location_id=row["location_id"] or "",
                generation_id=row["generation_id"] or "",
                ownership=ownership,
                via=row["via"],
                dispatch_state=row["dispatch_state"],
                format=row["format"],
                sha256=row["sha256"],
                bytes=int(row["size"] or 0),
                managed_relpath=row["path"] if ownership == "managed" else None,
                external_path=row["path"] if ownership == "external" else None,
                thumbnail_relpath=row["thumbnail_relpath"],
                deduplicated=False,
                summary=summary,
            )
        finally:
            conn.close()

    def resolve_managed_asset_path(
        self,
        asset_id: str,
        *,
        allowed_formats: tuple[str, ...] | None = None,
        allowed_kinds: tuple[str, ...] | None = None,
        verify_3mf_zip: bool = False,
    ) -> tuple[Path, str]:
        """Resolve and verify the canonical ready managed file path and title for *asset_id*."""
        valid_asset_id = self._validate_optional_uuid(asset_id, "asset_id")
        assert valid_asset_id is not None
        conn = self._connect()
        try:
            self._assert_reader_version_conn(conn)
            row = conn.execute(
                """
                SELECT a.title, a.kind, a.format, l.path, l.sha256, o.bytes, o.state AS object_state
                FROM asset a
                JOIN location l ON l.asset_id = a.id
                JOIN object o ON o.sha256 = l.sha256
                WHERE a.id = ?
                  AND a.state = 'ready'
                  AND l.state = 'active'
                  AND l.ownership = 'managed'
                  AND o.state = 'ready'
                LIMIT 1
                """,
                (valid_asset_id,),
            ).fetchone()
            if row is None:
                raise FileNotFoundError(f"Ready managed asset not found: {valid_asset_id}")
            fmt = str(row["format"]).lower()
            kind = str(row["kind"]).lower()
            if allowed_formats is not None and fmt not in allowed_formats:
                raise LibraryBoundaryError(f"Asset format {fmt!r} is not allowed for this operation")
            if allowed_kinds is not None and kind not in allowed_kinds:
                raise LibraryBoundaryError(f"Asset kind {kind!r} is not allowed for this operation")

            relpath = str(row["path"])
            expected_sha = validate_sha256(str(row["sha256"]))
            expected_bytes = int(row["bytes"])
            full_path = self.root / relpath
            ok, _ = self._verify_existing_object_on_disk(relpath, expected_sha, expected_bytes)
            if not ok:
                raise FileNotFoundError(f"Managed object missing or corrupted on disk: {relpath}")
            if verify_3mf_zip and fmt == "3mf" and not verify_3mf_archive(full_path):
                raise LibraryBoundaryError("Managed 3MF asset failed archive integrity verification")
            return full_path, (row["title"] or valid_asset_id)
        finally:
            conn.close()

    def create_isolated_slicer_copy(
        self,
        asset_id: str,
        *,
        target_dir: str | os.PathLike[str] | None = None,
        display_name: str | None = None,
        allowed_formats: tuple[str, ...] = ("3mf",),
        allowed_kinds: tuple[str, ...] = ("model",),
        verify_3mf_zip: bool = True,
    ) -> Path:
        """Create an independent writable working copy from a verified ready canonical original."""
        canonical_path, asset_title = self.resolve_managed_asset_path(
            asset_id,
            allowed_formats=allowed_formats,
            allowed_kinds=allowed_kinds,
            verify_3mf_zip=verify_3mf_zip,
        )
        dest_dir = Path(target_dir) if target_dir is not None else Path(TEMP_DIR)
        dest_dir.mkdir(parents=True, exist_ok=True)
        if is_path_inside_root(dest_dir, self.root):
            raise LibraryBoundaryError("Slicer working copy must not be created inside library root")

        stem = _sanitize_stem(display_name or asset_title or canonical_path.stem)
        ext = canonical_path.suffix or ".3mf"
        fd, copy_path_str = tempfile.mkstemp(
            prefix=f"{stem}_slicer_",
            suffix=ext,
            dir=str(dest_dir),
        )
        os.close(fd)
        copy_path = Path(copy_path_str)
        try:
            shutil.copyfile(canonical_path, copy_path)
            os.chmod(copy_path, 0o644)
        except Exception:
            copy_path.unlink(missing_ok=True)
            raise
        return copy_path

    def reconcile_pending(self, *, max_items: int | None = None) -> dict[str, int]:
        """Safely recover incomplete pending deliveries without disturbing live writers.

        - Claims each opId exclusively across processes before touching staging/pending/DB.
        - Never deletes staging files of active writers or sole complete staging copies.
        - Never registers replacement bytes under an old opId; quarantines unrecoverable evidence.
        - Never replays external slicer launches automatically.
        """
        stats = {
            "cleaned_temp_files": 0,
            "reconciled_deliveries": 0,
            "cleared_already_committed": 0,
            "cleared_stale_reservations": 0,
            "unrecoverable_pending": 0,
        }

        active_ops: set[str] = set()
        pending_files = sorted(self.pending_dir.glob("*.json"))
        if max_items is not None:
            pending_files = pending_files[: max(1, int(max_items))]

        # 1) Reconcile pending/<op_id>.json under per-op cross-process claim
        for pending_file in pending_files:
            try:
                ensure_no_reparse_point_in_ancestors(pending_file, self.root)
                stem_op_id = validate_single_segment_uuid(pending_file.stem, field_name="pending filename")
            except (ValueError, OSError):
                self._quarantine_file(pending_file, f"invalid_pending_{pending_file.stem}")
                stats["unrecoverable_pending"] += 1
                continue

            with self._claim_op(stem_op_id, blocking=False) as claimed:
                if not claimed:
                    active_ops.add(stem_op_id)
                    continue

                if not pending_file.exists():
                    continue

                try:
                    raw = json.loads(pending_file.read_text(encoding="utf-8"))
                except Exception:
                    self._quarantine_file(pending_file, f"corrupt_{stem_op_id}")
                    stats["unrecoverable_pending"] += 1
                    continue

                if (
                    not isinstance(raw, dict)
                    or raw.get("protocol") != 1
                    or raw.get("opId") != stem_op_id
                    or raw.get("ownership") not in {"managed", "external"}
                ):
                    self._quarantine_file(pending_file, f"invalid_schema_{stem_op_id}")
                    stats["unrecoverable_pending"] += 1
                    continue

                op_id = stem_op_id
                staging_tmp = self._staging_path(op_id)

                if self.get_delivery(op_id) is not None:
                    pending_file.unlink(missing_ok=True)
                    if staging_tmp.is_file():
                        staging_tmp.unlink(missing_ok=True)
                        stats["cleaned_temp_files"] += 1
                    stats["cleared_already_committed"] += 1
                    continue

                ownership = str(raw["ownership"])
                via = str(raw.get("via") or "recovery")
                source_path_str = raw.get("sourcePath")
                expected_sha_raw = raw.get("expectedSha256")
                expected_sha: str | None = None
                if expected_sha_raw is not None:
                    try:
                        expected_sha = validate_sha256(str(expected_sha_raw))
                    except ValueError:
                        self._quarantine_file(pending_file, f"bad_sha_{op_id}")
                        stats["unrecoverable_pending"] += 1
                        continue
                expected_bytes = raw.get("bytes")
                expected_bytes_int = int(expected_bytes) if isinstance(expected_bytes, int) and expected_bytes >= 0 else None

                if ownership == "managed":
                    recovered = self._reconcile_managed_pending(
                        op_id=op_id,
                        raw=raw,
                        staging_tmp=staging_tmp,
                        source_path_str=source_path_str,
                        expected_sha=expected_sha,
                        expected_bytes=expected_bytes_int,
                        via=via,
                    )
                    if recovered:
                        stats["reconciled_deliveries"] += 1
                    else:
                        self._quarantine_file(pending_file, f"unrecoverable_{op_id}")
                        if staging_tmp.exists():
                            self._quarantine_file(staging_tmp, f"unrecoverable_staging_{op_id}")
                        stats["unrecoverable_pending"] += 1
                    continue

                # External pending recovery
                if isinstance(source_path_str, str) and os.path.isfile(source_path_str):
                    try:
                        self.record_external_delivery(
                            source_path_str,
                            via=via,
                            op_id=op_id,
                            title=raw.get("title"),
                            mode=raw.get("mode"),
                            work_id=raw.get("workId"),
                            task_id=raw.get("taskId"),
                            project_id=raw.get("projectId"),
                            revision_id=raw.get("revisionId"),
                            base_revision_id=raw.get("baseRevisionId"),
                            dirty_draft=bool(raw.get("dirtyDraft", False)),
                            expected_sha256=expected_sha,
                            format_hint=raw.get("format"),
                            kind=raw.get("kind"),
                            source=str(raw.get("source") or "lumina"),
                            summary=raw.get("summary") if isinstance(raw.get("summary"), dict) else None,
                            _already_claimed=True,
                        )
                        stats["reconciled_deliveries"] += 1
                        continue
                    except Exception:
                        pass

                self._quarantine_file(pending_file, f"unrecoverable_ext_{op_id}")
                stats["unrecoverable_pending"] += 1

        # 2) Clean ONLY unowned orphaned .tmp files in staging/ and pending/
        for directory in (self.staging_dir, self.pending_dir):
            if not directory.is_dir():
                continue
            for entry in list(directory.iterdir()):
                if not entry.is_file() or not entry.name.endswith(".tmp"):
                    continue
                if directory == self.staging_dir:
                    stem = entry.name[:-4]
                    try:
                        tmp_op_id = validate_single_segment_uuid(stem)
                    except ValueError:
                        entry.unlink(missing_ok=True)
                        stats["cleaned_temp_files"] += 1
                        continue
                    if tmp_op_id in active_ops or self._pending_path(tmp_op_id).exists():
                        continue
                    with self._claim_op(tmp_op_id, blocking=False) as claimed:
                        if not claimed:
                            active_ops.add(tmp_op_id)
                            continue
                        if not self._pending_path(tmp_op_id).exists():
                            entry.unlink(missing_ok=True)
                            stats["cleaned_temp_files"] += 1
                else:
                    # Atomic JSON write temp files (.<name>.<uuid>.tmp) left by crashed writer
                    try:
                        if time.time() - entry.stat().st_mtime > 1.0:
                            entry.unlink(missing_ok=True)
                            stats["cleaned_temp_files"] += 1
                    except OSError:
                        pass

        # 3) Clean stale 'publishing' object reservations (verify disk OUTSIDE write tx!)
        stale_candidates: list[tuple[str, str, int, str | None]] = []
        read_conn = self._connect()
        try:
            self._assert_reader_version_conn(read_conn)
            rows = read_conn.execute(
                "SELECT sha256, relpath, bytes, owner_op_id FROM object WHERE state = 'publishing'"
            ).fetchall()
            for row in rows:
                stale_candidates.append(
                    (str(row["sha256"]), str(row["relpath"]), int(row["bytes"]), row["owner_op_id"])
                )
        finally:
            read_conn.close()

        for obj_sha, obj_relpath, obj_bytes, owner in stale_candidates:
            if owner and owner in active_ops:
                continue
            if owner:
                try:
                    owner_uuid = validate_single_segment_uuid(owner)
                except ValueError:
                    owner_uuid = None
            else:
                owner_uuid = None

            if owner_uuid is not None:
                with self._claim_op(owner_uuid, blocking=False) as claimed:
                    if not claimed:
                        continue
                    if self._pending_path(owner_uuid).exists():
                        continue
                    ok, _ = self._verify_existing_object_on_disk(obj_relpath, obj_sha, obj_bytes)
                    stats["cleared_stale_reservations"] += self._finalize_stale_reservation(
                        obj_sha, owner, verified_on_disk=ok
                    )
            else:
                ok, _ = self._verify_existing_object_on_disk(obj_relpath, obj_sha, obj_bytes)
                stats["cleared_stale_reservations"] += self._finalize_stale_reservation(
                    obj_sha, owner, verified_on_disk=ok
                )

        return stats

    def _finalize_stale_reservation(self, obj_sha: str, owner: str | None, *, verified_on_disk: bool) -> int:
        def _update(conn: sqlite3.Connection) -> int:
            if verified_on_disk:
                cur = conn.execute(
                    """
                    UPDATE object SET state = 'ready', owner_op_id = NULL, updated_at = ?
                    WHERE sha256 = ? AND state = 'publishing' AND owner_op_id IS ?
                    """,
                    (_utc_now_iso(), obj_sha, owner),
                )
            else:
                cur = conn.execute(
                    """
                    DELETE FROM object
                    WHERE sha256 = ? AND state = 'publishing' AND owner_op_id IS ?
                      AND NOT EXISTS (
                          SELECT 1 FROM location
                          WHERE ownership = 'managed' AND state = 'active' AND sha256 = ?
                      )
                    """,
                    (obj_sha, owner, obj_sha),
                )
            return 1 if cur.rowcount == 1 else 0

        return self._run_write_tx(_update)

    def _reconcile_managed_pending(
        self,
        *,
        op_id: str,
        raw: dict[str, Any],
        staging_tmp: Path,
        source_path_str: Any,
        expected_sha: str | None,
        expected_bytes: int | None,
        via: str,
    ) -> bool:
        fmt_raw = str(raw.get("format") or "").strip().lower()
        ext_raw = str(raw.get("ext") or fmt_raw or "bin").strip().lower()
        try:
            valid_ext = validate_safe_extension("lum" if ext_raw == "lumina" else ext_raw)
        except ValueError:
            return False

        source_name = str(raw.get("sourceName") or raw.get("title") or "Untitled").strip() or "Untitled"

        # Case A: expectedSha256 is recorded -> ONLY accept exact matching bytes
        if expected_sha is not None:
            # 1. Check trusted canonical object path derived strictly from expectedSha256 + valid_ext
            canonical_relpath = _canonical_object_relpath(expected_sha, valid_ext)
            canonical_path = self.root / canonical_relpath
            if canonical_path.is_file():
                actual_sha, actual_size, _, _ = _hash_verified_file(canonical_path, root=self.root, max_bytes=None)
                if actual_sha == expected_sha and (expected_bytes is None or actual_size == expected_bytes):
                    try:
                        self.record_managed_delivery(
                            canonical_path,
                            via=via,
                            op_id=op_id,
                            title=raw.get("title"),
                            mode=raw.get("mode"),
                            work_id=raw.get("workId"),
                            task_id=raw.get("taskId"),
                            project_id=raw.get("projectId"),
                            revision_id=raw.get("revisionId"),
                            base_revision_id=raw.get("baseRevisionId"),
                            dirty_draft=bool(raw.get("dirtyDraft", False)),
                            params_digest=raw.get("paramsDigest"),
                            slicer=raw.get("slicer"),
                            format_hint=fmt_raw or valid_ext,
                            kind=raw.get("kind"),
                            source=str(raw.get("source") or "lumina"),
                            summary=raw.get("summary") if isinstance(raw.get("summary"), dict) else None,
                            dispatch_state="saved",
                            source_name=source_name,
                            _already_claimed=True,
                            _precomputed_staging=(staging_tmp, expected_sha, actual_size),
                        )
                        return True
                    except Exception:
                        return False

            # 2. Check complete staging/<op_id>.tmp
            if staging_tmp.is_file():
                try:
                    actual_sha, actual_size, _, _ = _hash_verified_file(staging_tmp, root=self.root, max_bytes=None)
                except (OSError, ValueError):
                    actual_sha, actual_size = None, -1
                if actual_sha == expected_sha and (expected_bytes is None or actual_size == expected_bytes):
                    try:
                        self.record_managed_delivery(
                            staging_tmp,
                            via=via,
                            op_id=op_id,
                            title=raw.get("title"),
                            mode=raw.get("mode"),
                            work_id=raw.get("workId"),
                            task_id=raw.get("taskId"),
                            project_id=raw.get("projectId"),
                            revision_id=raw.get("revisionId"),
                            base_revision_id=raw.get("baseRevisionId"),
                            dirty_draft=bool(raw.get("dirtyDraft", False)),
                            params_digest=raw.get("paramsDigest"),
                            slicer=raw.get("slicer"),
                            format_hint=fmt_raw or valid_ext,
                            kind=raw.get("kind"),
                            source=str(raw.get("source") or "lumina"),
                            summary=raw.get("summary") if isinstance(raw.get("summary"), dict) else None,
                            dispatch_state="saved",
                            source_name=source_name,
                            _already_claimed=True,
                            _precomputed_staging=(staging_tmp, expected_sha, actual_size),
                        )
                        return True
                    except Exception:
                        return False

            # 3. Check original sourcePath ONLY if its bytes still match expectedSha256 & expected_bytes
            if isinstance(source_path_str, str) and os.path.isfile(source_path_str):
                src_candidate = Path(source_path_str)
                try:
                    actual_sha, actual_size, _, _ = _hash_verified_file(src_candidate, max_bytes=None)
                except (OSError, ValueError):
                    return False
                if actual_sha == expected_sha and (expected_bytes is None or actual_size == expected_bytes):
                    try:
                        self.record_managed_delivery(
                            src_candidate,
                            via=via,
                            op_id=op_id,
                            title=raw.get("title"),
                            mode=raw.get("mode"),
                            work_id=raw.get("workId"),
                            task_id=raw.get("taskId"),
                            project_id=raw.get("projectId"),
                            revision_id=raw.get("revisionId"),
                            base_revision_id=raw.get("baseRevisionId"),
                            dirty_draft=bool(raw.get("dirtyDraft", False)),
                            params_digest=raw.get("paramsDigest"),
                            slicer=raw.get("slicer"),
                            format_hint=fmt_raw or valid_ext,
                            kind=raw.get("kind"),
                            source=str(raw.get("source") or "lumina"),
                            summary=raw.get("summary") if isinstance(raw.get("summary"), dict) else None,
                            dispatch_state="saved",
                            source_name=source_name,
                            _already_claimed=True,
                        )
                        return True
                    except Exception:
                        return False

            # None matched expectedSha256 -> unrecoverable (never register replacement bytes!)
            return False

        # Case B: crashed before staging completed (no expectedSha256).
        # Only recover if sourcePath is inside managed transient roots AND matches recorded sourceFileId (if any).
        if not isinstance(source_path_str, str) or not os.path.isfile(source_path_str):
            return False
        src_candidate = Path(source_path_str).resolve()
        in_allowed_source = any(
            root_dir and is_path_inside_root(src_candidate, root_dir)
            for root_dir in self._forbidden_roots
        )
        if not in_allowed_source:
            return False
        expected_file_id = raw.get("sourceFileId")
        if isinstance(expected_file_id, str) and expected_file_id:
            try:
                st = os.lstat(src_candidate)
                if f"{st.st_dev}:{st.st_ino}" != expected_file_id:
                    return False
            except OSError:
                return False
        try:
            self.record_managed_delivery(
                src_candidate,
                via=via,
                op_id=op_id,
                title=raw.get("title"),
                mode=raw.get("mode"),
                work_id=raw.get("workId"),
                task_id=raw.get("taskId"),
                project_id=raw.get("projectId"),
                revision_id=raw.get("revisionId"),
                base_revision_id=raw.get("baseRevisionId"),
                dirty_draft=bool(raw.get("dirtyDraft", False)),
                params_digest=raw.get("paramsDigest"),
                slicer=raw.get("slicer"),
                format_hint=fmt_raw or valid_ext,
                kind=raw.get("kind"),
                source=str(raw.get("source") or "lumina"),
                summary=raw.get("summary") if isinstance(raw.get("summary"), dict) else None,
                dispatch_state="saved",
                source_name=source_name,
                _already_claimed=True,
            )
            return True
        except Exception:
            return False

    def list_works(
        self,
        *,
        limit: int = 24,
        cursor_pinned: int | None = None,
        cursor_updated_at: str | None = None,
        cursor_id: str | None = None,
    ) -> dict[str, Any]:
        """Cursor-paginated query of works with full sort-key cursor and consistent read snapshot."""
        bounded_limit = max(1, min(int(limit), 100))
        conn = self._connect()
        try:
            conn.execute("BEGIN DEFERRED;")
            try:
                self._assert_reader_version_conn(conn)
                params: list[Any] = []
                where_clause = ""
                if cursor_updated_at and cursor_id:
                    pinned_val = 0 if cursor_pinned is None else (1 if int(cursor_pinned) else 0)
                    where_clause = (
                        "WHERE (w.pinned < ? OR "
                        "(w.pinned = ? AND (w.updated_at < ? OR (w.updated_at = ? AND w.id < ?))))"
                    )
                    params.extend([pinned_val, pinned_val, cursor_updated_at, cursor_updated_at, cursor_id])
                params.append(bounded_limit + 1)

                rows = conn.execute(
                    f"""
                    SELECT
                        w.id, w.title, w.created_at, w.updated_at, w.pinned,
                        (SELECT COUNT(*) FROM generation g WHERE g.work_id = w.id) AS version_count,
                        (SELECT COUNT(*) FROM delivery d
                         JOIN generation g2 ON g2.id = d.generation_id
                         WHERE g2.work_id = w.id) AS delivery_count
                    FROM work w
                    {where_clause}
                    ORDER BY w.pinned DESC, w.updated_at DESC, w.id DESC
                    LIMIT ?
                    """,
                    params,
                ).fetchall()

                has_more = len(rows) > bounded_limit
                page_rows = rows[:bounded_limit]
                work_ids = [str(row["id"]) for row in page_rows]

                latest_by_work: dict[str, dict[str, Any]] = {}
                if work_ids:
                    placeholders = ",".join("?" for _ in work_ids)
                    latest_rows = conn.execute(
                        f"""
                        SELECT
                            g.work_id,
                            a.id AS asset_id, a.kind, a.format, a.summary_json, a.thumbnail_relpath,
                            g.mode, d.via, d.dispatch_state, d.slicer, d.at AS last_delivered_at,
                            l.ownership, l.path, l.size, l.sha256
                        FROM generation g
                        JOIN edge e ON e.generation_id = g.id AND e.role = 'output'
                        JOIN asset a ON a.id = e.asset_id
                        LEFT JOIN delivery d ON d.generation_id = g.id AND d.asset_id = a.id
                        LEFT JOIN location l ON l.id = d.location_id
                        WHERE g.work_id IN ({placeholders})
                        ORDER BY g.created_at DESC, d.at DESC
                        """,
                        work_ids,
                    ).fetchall()
                    for latest in latest_rows:
                        wid = str(latest["work_id"])
                        if wid in latest_by_work:
                            continue
                        latest_by_work[wid] = {
                            "asset_id": latest["asset_id"],
                            "kind": latest["kind"],
                            "format": latest["format"],
                            "mode": latest["mode"],
                            "via": latest["via"],
                            "dispatch_state": latest["dispatch_state"],
                            "slicer": latest["slicer"],
                            "last_delivered_at": latest["last_delivered_at"],
                            "ownership": latest["ownership"],
                            "size": latest["size"],
                            "sha256": latest["sha256"],
                            "thumbnail_relpath": latest["thumbnail_relpath"],
                            "summary": json.loads(latest["summary_json"]) if latest["summary_json"] else {},
                        }

                items: list[dict[str, Any]] = []
                for row in page_rows:
                    wid = str(row["id"])
                    items.append(
                        {
                            "id": wid,
                            "title": row["title"],
                            "created_at": row["created_at"],
                            "updated_at": row["updated_at"],
                            "pinned": bool(row["pinned"]),
                            "version_count": int(row["version_count"]),
                            "delivery_count": int(row["delivery_count"]),
                            "latest": latest_by_work.get(wid),
                        }
                    )

                next_cursor = None
                if has_more and page_rows:
                    last = page_rows[-1]
                    next_cursor = {
                        "pinned": int(last["pinned"]),
                        "updated_at": str(last["updated_at"]),
                        "id": str(last["id"]),
                    }
                conn.execute("COMMIT;")
                return {"items": items, "has_more": has_more, "next_cursor": next_cursor}
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def get_status(self) -> dict[str, Any]:
        """Return safe diagnostic status without leaking raw system secrets."""
        conn = self._connect()
        try:
            self._assert_reader_version_conn(conn)
            works = conn.execute("SELECT COUNT(*) FROM work").fetchone()[0]
            assets = conn.execute("SELECT COUNT(*) FROM asset").fetchone()[0]
            objects = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(bytes), 0) FROM object WHERE state = 'ready'"
            ).fetchone()
            deliveries = conn.execute("SELECT COUNT(*) FROM delivery").fetchone()[0]
            pending_count = len(list(self.pending_dir.glob("*.json"))) if self.pending_dir.is_dir() else 0
            return {
                "protocol": LIBRARY_PROTOCOL,
                "schema_version": LIBRARY_SCHEMA_VERSION,
                "library_id": self.library_id,
                "works_count": int(works),
                "assets_count": int(assets),
                "managed_objects_count": int(objects[0]),
                "managed_objects_bytes": int(objects[1]),
                "deliveries_count": int(deliveries),
                "pending_count": int(pending_count),
            }
        finally:
            conn.close()
