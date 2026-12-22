"""SQLite WAL + content-addressed object store for the Lumina local work library.

Lumina 本地作品库核心引擎：SQLite WAL 事务索引 + 内容寻址受管原件隔离存储 + 跨进程独占认领与崩溃恢复。
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import stat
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
    _stat_is_reparse_or_symlink,
    _supports_dir_fd,
    assert_non_overlapping_library_root,
    ensure_no_reparse_point_in_ancestors,
    ensure_safe_directory,
    is_path_inside_root,
    open_verified_dir_fd,
    open_verified_regular_file,
    resolve_library_cache_dir,
    resolve_library_root,
    safe_link_in_dirs,
    safe_listdir_names,
    safe_lstat_in_dir,
    safe_open_in_dir,
    safe_replace_in_dirs,
    safe_unlink_in_dir,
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
_EXTERNAL_IN_MEMORY_SNAPSHOT_BYTES = 16 * 1024 * 1024  # 16 MiB in-memory immutable snapshot cap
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
        "preview3d",
        "thumbnailSource",
        "thumbnailStatus",
        "dimensionsMm",
        "dimensionsSource",
        "viewBoxUnits",
        "sourceIdentity",
    }
)

_T = TypeVar("_T")


def is_sqlite_transient_error(exc: BaseException) -> bool:
    """Return True if *exc* is a transient SQLite busy/locked OperationalError."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def is_sqlite_corruption_error(exc: BaseException) -> bool:
    """Return True if *exc* is a deterministic SQLite corruption/decode DatabaseError."""
    if not isinstance(exc, sqlite3.DatabaseError):
        return False
    if is_sqlite_transient_error(exc):
        return False
    msg = str(exc).lower()
    return any(
        needle in msg
        for needle in (
            "could not decode to utf-8",
            "file is not a database",
            "not a database",
            "database disk image is malformed",
            "malformed",
            "corrupt",
            "file is encrypted",
            "no such table",
        )
    )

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


class LibraryCorruptedError(LibraryError):
    """Raised when library.json or index metadata is corrupted and preserved untouched."""


class LibraryDisabledError(LibraryError):
    """Raised when the local library is explicitly disabled via config or environment."""


class LibraryVersionIncompatibleError(LibraryError):
    """Raised when the on-disk library requires a newer Studio reader or writer."""


class LibraryBoundaryError(LibraryError):
    """Raised when a path or identifier violates library isolation boundaries."""


class LibraryCacheBoundaryError(LibraryBoundaryError):
    """Raised when the library cache/thumbnails directory fails safety verification."""


class LibraryObjectConflictError(LibraryError):
    """Raised when a managed object or opId conflicts with an existing or deleting state."""


class LibraryTransientConflictError(LibraryObjectConflictError):
    """Raised when an object is transiently owned by another live writer and should be retried."""


class LibrarySourceReplacedError(LibraryObjectConflictError):
    """Raised when a leased source file's content digest or physical identity changed before commit."""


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
    file_id: str | None = None
    location_size: int | None = None
    location_mtime: float | None = None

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


def _atomic_write_json(
    target: Path,
    payload: dict[str, Any],
    *,
    root: Path | None = None,
    parent_identity: tuple[int, int] | None = None,
    temp_name_prefix: str | None = None,
    exclusive: bool = False,
    expected_existing_identity: tuple[int, int] | None = None,
) -> tuple[int, int]:
    """Write JSON exclusively to a temp file in the same dir, fsync, and publish.

    When *exclusive* is True, atomically publish via hard link + unlink of temp so an
    existing *target* is never overwritten (raises ``FileExistsError`` after cleaning temp).
    When *exclusive* is False and *expected_existing_identity* is supplied, refuse to replace
    unless *target* still has that exact ``(st_dev, st_ino)``.

    Returns the ``(st_dev, st_ino)`` file identity of the written file.
    """
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tmp_name = (
        f"{temp_name_prefix}.{uuid.uuid4().hex}.tmp"
        if temp_name_prefix
        else f".{target.name}.{uuid.uuid4().hex}.tmp"
    )
    if root is not None:
        resolved_parent_id = ensure_safe_directory(
            target.parent,
            root=root,
            expected_identity=parent_identity,
            create=parent_identity is None,
        )
        fd = safe_open_in_dir(
            target.parent,
            tmp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
            root=root,
            expected_identity=resolved_parent_id,
        )
        try:
            try:
                _write_all_fd(fd, encoded)
                tmp_st = os.fstat(fd)
                file_identity = (tmp_st.st_dev, tmp_st.st_ino)
            finally:
                os.close(fd)
            if exclusive:
                safe_link_in_dirs(
                    target.parent,
                    tmp_name,
                    target.parent,
                    target.name,
                    root=root,
                    src_identity=resolved_parent_id,
                    dst_identity=resolved_parent_id,
                )
                safe_unlink_in_dir(
                    target.parent,
                    tmp_name,
                    root=root,
                    expected_identity=resolved_parent_id,
                    missing_ok=True,
                )
            else:
                safe_replace_in_dirs(
                    target.parent,
                    tmp_name,
                    target.parent,
                    target.name,
                    root=root,
                    src_identity=resolved_parent_id,
                    dst_identity=resolved_parent_id,
                    expected_dst_identity=expected_existing_identity,
                )
        except Exception:
            try:
                safe_unlink_in_dir(
                    target.parent,
                    tmp_name,
                    root=root,
                    expected_identity=resolved_parent_id,
                    missing_ok=True,
                )
            except (OSError, ValueError):
                pass
            raise
        return file_identity

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / tmp_name
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            _write_all_fd(fd, encoded)
            tmp_st = os.fstat(fd)
            file_identity = (tmp_st.st_dev, tmp_st.st_ino)
        finally:
            os.close(fd)
        if exclusive:
            os.link(tmp_path, target)
            tmp_path.unlink(missing_ok=True)
        else:
            if expected_existing_identity is not None:
                dst_st = os.lstat(target)
                if (dst_st.st_dev, dst_st.st_ino) != expected_existing_identity:
                    raise FileExistsError(
                        errno.EEXIST,
                        "Destination file identity changed before replace",
                        str(target),
                    )
            os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return file_identity


def _create_json_exclusive(
    target: Path,
    payload: dict[str, Any],
    *,
    root: Path | None = None,
    parent_identity: tuple[int, int] | None = None,
) -> bool:
    """Create *target* exclusively (O_CREAT | O_EXCL). Returns False if it already exists."""
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if root is not None:
        resolved_parent_id = ensure_safe_directory(
            target.parent,
            root=root,
            expected_identity=parent_identity,
            create=parent_identity is None,
        )
        try:
            fd = safe_open_in_dir(
                target.parent,
                target.name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
                root=root,
                expected_identity=resolved_parent_id,
            )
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
                safe_unlink_in_dir(
                    target.parent,
                    target.name,
                    root=root,
                    expected_identity=resolved_parent_id,
                    missing_ok=True,
                )
            except (OSError, ValueError):
                pass
            raise
        os.close(fd)
        return True

    target.parent.mkdir(parents=True, exist_ok=True)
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


def _acquire_file_lock(
    lock_path: Path,
    *,
    blocking: bool,
    root: Path | None = None,
    parent_identity: tuple[int, int] | None = None,
) -> int | None:
    """Acquire a cross-process OS advisory lock on *lock_path*. Returns fd or None."""
    if root is not None:
        resolved_parent_id = ensure_safe_directory(
            lock_path.parent,
            root=root,
            expected_identity=parent_identity,
            create=parent_identity is None,
        )
        fd = safe_open_in_dir(
            lock_path.parent,
            lock_path.name,
            os.O_RDWR | os.O_CREAT,
            0o600,
            root=root,
            expected_identity=resolved_parent_id,
        )
    else:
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


def _stream_copy_fd_and_hash(
    src_fd: int,
    dest_dir: Path,
    dest_name: str,
    *,
    root: Path,
    dest_identity: tuple[int, int],
) -> tuple[str, int]:
    """Stream-copy from an already-opened *src_fd* into a verified managed dir entry with fsync."""
    os.lseek(src_fd, 0, os.SEEK_SET)
    hasher = hashlib.sha256()
    total = 0
    dst_fd = safe_open_in_dir(
        dest_dir,
        dest_name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        0o600,
        root=root,
        expected_identity=dest_identity,
    )
    try:
        with os.fdopen(dst_fd, "wb", closefd=True) as dst_fh:
            dst_fd = -1
            while True:
                chunk = os.read(src_fd, _COPY_CHUNK_BYTES)
                if not chunk:
                    break
                hasher.update(chunk)
                dst_fh.write(chunk)
                total += len(chunk)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
    except Exception:
        if dst_fd >= 0:
            os.close(dst_fd)
        try:
            safe_unlink_in_dir(
                dest_dir,
                dest_name,
                root=root,
                expected_identity=dest_identity,
                missing_ok=True,
            )
        except (OSError, ValueError):
            pass
        raise
    return hasher.hexdigest(), total


_HEAD_SAMPLE_BYTES = 64 * 1024


class _FdHashResult(tuple):
    """2-tuple ``(sha256, total_bytes)`` carrying the single-pass head SHA-256."""

    head_sha256: str | None
    head_sample_bytes: int

    def __new__(
        cls,
        sha256: str | None,
        total_bytes: int,
        *,
        head_sha256: str | None = None,
        head_sample_bytes: int = 0,
    ) -> "_FdHashResult":
        obj = super().__new__(cls, (sha256, total_bytes))
        obj.head_sha256 = head_sha256
        obj.head_sample_bytes = head_sample_bytes
        return obj


def _hash_open_fd(src_fd: int, *, max_bytes: int | None = None) -> _FdHashResult:
    """Hash an already-opened file descriptor from offset 0 in a single streaming pass.

    Simultaneously computes ``full_sha256`` and the first 65,536-byte ``head_sha256``
    from the exact same read bytes, then rewinds *src_fd* to offset 0.
    """
    st = os.fstat(src_fd)
    if max_bytes is not None and st.st_size > max_bytes:
        os.lseek(src_fd, 0, os.SEEK_SET)
        return _FdHashResult(None, st.st_size, head_sha256=None, head_sample_bytes=0)
    os.lseek(src_fd, 0, os.SEEK_SET)
    hasher = hashlib.sha256()
    head_hasher = hashlib.sha256()
    head_bytes = 0
    total = 0
    while True:
        chunk = os.read(src_fd, _COPY_CHUNK_BYTES)
        if not chunk:
            break
        hasher.update(chunk)
        if head_bytes < _HEAD_SAMPLE_BYTES:
            take = min(len(chunk), _HEAD_SAMPLE_BYTES - head_bytes)
            head_hasher.update(chunk[:take])
            head_bytes += take
        total += len(chunk)
    os.lseek(src_fd, 0, os.SEEK_SET)
    return _FdHashResult(
        hasher.hexdigest(),
        total,
        head_sha256=head_hasher.hexdigest(),
        head_sample_bytes=head_bytes,
    )


def _hash_verified_file_bound(
    path: Path,
    *,
    root: Path | None = None,
    parent_identity: tuple[int, int] | None = None,
    max_bytes: int | None = _MAX_EXTERNAL_HASH_BYTES,
    enforce_managed_permissions: bool = False,
) -> tuple[str | None, int, os.stat_result]:
    """Open *path* once, stream SHA-256, and verify handle & directory entry identity match."""
    fd, open_st = open_verified_regular_file(path, root=root, parent_identity=parent_identity)
    if max_bytes is not None and open_st.st_size > max_bytes:
        os.close(fd)
        return None, open_st.st_size, open_st
    hasher = hashlib.sha256()
    total = 0
    with os.fdopen(fd, "rb", closefd=True) as fh:
        if enforce_managed_permissions and os.name != "nt":
            geteuid = getattr(os, "geteuid", None)
            if geteuid is not None and open_st.st_uid != geteuid():
                raise LibraryBoundaryError(
                    f"Managed object not owned by current user (uid={open_st.st_uid} != {geteuid()}): {path.name}"
                )
            mode = stat.S_IMODE(open_st.st_mode)
            if (mode & 0o022) != 0:
                raise LibraryBoundaryError(
                    f"Managed object has unsafe writable permissions ({oct(mode)}): {path.name}"
                )
            if mode != 0o600:
                os.fchmod(fh.fileno(), 0o600)
                open_st = os.fstat(fh.fileno())
                if stat.S_IMODE(open_st.st_mode) != 0o600:
                    raise LibraryBoundaryError(
                        f"Failed to tighten managed object permissions to 0600 "
                        f"({oct(stat.S_IMODE(open_st.st_mode))}): {path.name}"
                    )
        while True:
            chunk = fh.read(_COPY_CHUNK_BYTES)
            if not chunk:
                break
            hasher.update(chunk)
            total += len(chunk)
        after_st = os.fstat(fh.fileno())
    if (
        after_st.st_dev != open_st.st_dev
        or after_st.st_ino != open_st.st_ino
        or after_st.st_size != total
        or after_st.st_mtime_ns != open_st.st_mtime_ns
    ):
        raise LibraryObjectConflictError(f"File {path.name} changed while hashing")
    if root is not None:
        dir_st = safe_lstat_in_dir(
            path.parent,
            path.name,
            root=root,
            expected_identity=parent_identity,
        )
    else:
        dir_st = os.lstat(path)
        if _stat_is_reparse_or_symlink(dir_st) or not stat.S_ISREG(dir_st.st_mode):
            raise LibraryObjectConflictError(f"File {path.name} replaced by non-regular entry")
    if (
        dir_st.st_dev != open_st.st_dev
        or dir_st.st_ino != open_st.st_ino
        or dir_st.st_size != total
        or dir_st.st_mtime_ns != open_st.st_mtime_ns
    ):
        raise LibraryObjectConflictError(f"File {path.name} directory entry changed during verification")
    return hasher.hexdigest(), total, open_st


def _hash_verified_file(
    path: Path,
    *,
    root: Path | None = None,
    parent_identity: tuple[int, int] | None = None,
    max_bytes: int | None = _MAX_EXTERNAL_HASH_BYTES,
) -> tuple[str | None, int, float, str]:
    """Open *path* once (single handle), stat it, and stream SHA-256 if within *max_bytes*."""
    digest, total, st = _hash_verified_file_bound(
        path,
        root=root,
        parent_identity=parent_identity,
        max_bytes=max_bytes,
    )
    return digest, total, st.st_mtime, f"{st.st_dev}:{st.st_ino}"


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
        self._dir_identities: dict[Path, tuple[int, int]] = {}
        self._db_identity: tuple[int, int] | None = None
        self._written_pending_identities: dict[str, tuple[int, int]] = {}
        self._pending_write_options: dict[str, tuple[bool, tuple[int, int] | None]] = {}
        self._ensure_layout()
        self._initialize_identity_and_database()
        self.cache_dir = resolve_library_cache_dir(self.library_id, cache_root)
        self.thumbnails_dir = self.cache_dir / "thumbnails"
        self._ensure_cache_layout()

    def _ensure_cache_layout(self) -> None:
        try:
            cache_id = ensure_safe_directory(
                self.cache_dir,
                root=self.cache_dir,
                create=True,
            )
            self._dir_identities[self.cache_dir] = cache_id
            thumbs_id = ensure_safe_directory(
                self.thumbnails_dir,
                root=self.cache_dir,
                create=True,
            )
            self._dir_identities[self.thumbnails_dir] = thumbs_id
        except (ValueError, OSError) as exc:
            raise LibraryCacheBoundaryError(f"Unsafe library cache directory: {exc}") from exc

    def _verify_cache_dirs(self) -> tuple[int, int]:
        """Verify (and safely rebuild/refresh identity for) cache_dir and thumbnails_dir.

        Because cache directories may be legitimately deleted when empty and recreated by
        another normal process of the same user, re-verify the full path component-by-component
        (rejecting any symlink/reparse point, wrong UID, or world-writable 0777 mode, and
        enforcing 0700) and refresh the cached ``(dev, ino)`` identities only when all checks pass.
        """
        try:
            cache_id = ensure_safe_directory(
                self.cache_dir,
                root=self.cache_dir,
                expected_identity=None,
                create=True,
            )
            if self._dir_identities.get(self.cache_dir) != cache_id:
                self._dir_identities[self.cache_dir] = cache_id
                self._dir_identities.pop(self.thumbnails_dir, None)

            thumbs_id = ensure_safe_directory(
                self.thumbnails_dir,
                root=self.cache_dir,
                expected_identity=None,
                create=True,
            )
            self._dir_identities[self.thumbnails_dir] = thumbs_id
            return thumbs_id
        except (ValueError, OSError) as exc:
            raise LibraryCacheBoundaryError(f"Unsafe library cache directory: {exc}") from exc

    def _ensure_layout(self) -> None:
        try:
            root_id = ensure_safe_directory(self.root, root=self.root, create=True)
            self._dir_identities[self.root] = root_id
            for subdir in (
                self.objects_dir,
                self.pending_dir,
                self.staging_dir,
                self.quarantine_dir,
                self.locks_dir,
                self.trash_dir,
            ):
                self._dir_identities[subdir] = ensure_safe_directory(
                    subdir,
                    root=self.root,
                    create=True,
                )
        except ValueError as exc:
            raise LibraryBoundaryError(str(exc)) from exc

    def _verify_dir(self, dir_path: Path, *, create: bool = False) -> tuple[int, int]:
        """Verify bound identity of *self.root* and *dir_path* (rejecting post-init replacement)."""
        try:
            root_bound = self._dir_identities.get(self.root)
            ensure_safe_directory(self.root, root=self.root, expected_identity=root_bound, create=False)
            if dir_path == self.root:
                return root_bound or ensure_safe_directory(self.root, root=self.root, create=False)
            for top_dir in (
                self.objects_dir,
                self.pending_dir,
                self.staging_dir,
                self.quarantine_dir,
                self.locks_dir,
                self.trash_dir,
            ):
                if dir_path == top_dir:
                    return ensure_safe_directory(
                        top_dir,
                        root=self.root,
                        expected_identity=self._dir_identities.get(top_dir),
                        create=False,
                    )
                if dir_path.is_relative_to(top_dir):
                    ensure_safe_directory(
                        top_dir,
                        root=self.root,
                        expected_identity=self._dir_identities.get(top_dir),
                        create=False,
                    )
                    return ensure_safe_directory(dir_path, root=self.root, create=create)
            return ensure_safe_directory(dir_path, root=self.root, create=create)
        except (ValueError, FileNotFoundError) as exc:
            raise LibraryBoundaryError(str(exc)) from exc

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
        locks_id = self._verify_dir(self.locks_dir)
        lock_path = self.locks_dir / f"{valid_op_id}.lock"

        with self._active_ops_lock:
            if valid_op_id in self._inprocess_ops:
                if not blocking:
                    yield False
                    return
                raise LibraryObjectConflictError(f"Operation {valid_op_id} is already in progress")
            self._inprocess_ops.add(valid_op_id)

        fd: int | None = None
        try:
            fd = _acquire_file_lock(
                lock_path,
                blocking=blocking,
                root=self.root,
                parent_identity=locks_id,
            )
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
        locks_id = self._verify_dir(self.locks_dir)
        init_lock_path = self.locks_dir / ".init.lock"
        lock_fd = _acquire_file_lock(
            init_lock_path,
            blocking=True,
            root=self.root,
            parent_identity=locks_id,
        )
        try:
            with self._write_lock:
                self.library_id = self._load_or_create_library_identity_locked()
                self._init_database_locked()
        finally:
            _release_file_lock(lock_fd)

    def _read_existing_db_library_id(self) -> str | None:
        root_id = self._verify_dir(self.root)
        try:
            safe_lstat_in_dir(self.root, self.db_path.name, root=self.root, expected_identity=root_id)
        except (FileNotFoundError, ValueError, OSError):
            return None
        ensure_no_reparse_point_in_ancestors(self.db_path, self.root)
        conn = self._connect(_BUSY_TIMEOUT_MS, allow_create=False)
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

    @staticmethod
    def _parse_library_meta_dict(
        data: Any,
        *,
        expected_library_id: str | None = None,
        require_writable: bool = True,
    ) -> tuple[str, int, int, int]:
        """Single strict parser for library.json used by init, live checks, and write guards."""
        if not isinstance(data, dict):
            raise LibraryCorruptedError("Invalid library.json structure; refusing to overwrite")
        if data.get("enabled") is False:
            raise LibraryDisabledError("Local work library is disabled in library.json")
        if "enabled" in data and not isinstance(data.get("enabled"), bool):
            raise LibraryCorruptedError(
                f"Invalid enabled flag in library.json ({data.get('enabled')!r}); refusing to overwrite"
            )
        raw_protocol = data.get("protocol")
        if not isinstance(raw_protocol, str) or raw_protocol != LIBRARY_PROTOCOL:
            raise LibraryCorruptedError(
                f"Invalid protocol in library.json ({raw_protocol!r}); refusing to overwrite"
            )
        raw_id = data.get("libraryId")
        try:
            library_id = validate_single_segment_uuid(str(raw_id or ""), field_name="libraryId")
        except ValueError as exc:
            raise LibraryCorruptedError("Invalid libraryId in library.json; refusing to overwrite") from exc
        if expected_library_id is not None and library_id.lower() != expected_library_id.lower():
            raise LibraryCorruptedError(
                f"Library identity changed in library.json ({library_id} != {expected_library_id})"
            )

        def _parse_version_int(key: str, default: int) -> int:
            raw_val = data.get(key, default)
            if isinstance(raw_val, bool) or not isinstance(raw_val, int) or raw_val < 1:
                raise LibraryCorruptedError(
                    f"Invalid {key} in library.json ({raw_val!r}); refusing to overwrite"
                )
            return raw_val

        schema_v = _parse_version_int("schemaVersion", 1)
        min_writer = _parse_version_int("minWriterVersion", schema_v)
        min_reader = _parse_version_int("minReaderVersion", 1)
        if min_reader > SUPPORTED_READER_VERSION:
            raise LibraryVersionIncompatibleError(
                f"Library minReader v{min_reader} exceeds supported v{SUPPORTED_READER_VERSION}"
            )
        if require_writable and (schema_v > SUPPORTED_WRITER_VERSION or min_writer > SUPPORTED_WRITER_VERSION):
            raise LibraryVersionIncompatibleError(
                f"Library schema v{schema_v} / minWriter v{min_writer} exceeds supported v{SUPPORTED_WRITER_VERSION}"
            )
        return library_id, schema_v, min_writer, min_reader

    def _validate_library_json_only(self, *, require_writable: bool = False) -> tuple[str, int, int, int]:
        """Validate library.json on disk without touching index.sqlite3."""
        root_id = self._verify_dir(self.root)
        try:
            fd, _ = open_verified_regular_file(self.meta_path, root=self.root, parent_identity=root_id)
            with os.fdopen(fd, "rb", closefd=True) as fh:
                data = json.loads(fh.read().decode("utf-8"))
        except FileNotFoundError as exc:
            raise LibraryCorruptedError(f"Missing library.json at {self.meta_path}") from exc
        except (LibraryCorruptedError, LibraryDisabledError, LibraryVersionIncompatibleError, LibraryBoundaryError):
            raise
        except (ValueError, OSError) as exc:
            raise LibraryCorruptedError(f"Corrupted library.json at {self.meta_path}: {exc}") from exc

        return self._parse_library_meta_dict(
            data,
            expected_library_id=getattr(self, "library_id", None),
            require_writable=require_writable,
        )

    def validate_live_metadata(self, *, require_writable: bool = False) -> None:
        """Live-check library.json (and SQLite reader/writer version) so cached stores never serve stale state."""
        library_id, _, _, _ = self._validate_library_json_only(require_writable=require_writable)
        # P1-4/P1-7: Live-validate SQLite library_meta alongside library.json so
        # tampered SQLite library_id / schema_version / min_reader_version / min_writer_version
        # are detected immediately even on cached stores (returning structured 503/409, never 200/500).
        if getattr(self, "_db_identity", None) is not None or self.db_path.exists():
            conn = self._connect(_BUSY_TIMEOUT_MS, read_only=True)
            try:
                self._validate_sqlite_meta_conn(
                    conn,
                    require_writable=require_writable,
                    expected_library_id=library_id,
                )
            finally:
                conn.close()

    def _load_or_create_library_identity_locked(self) -> str:
        root_id = self._verify_dir(self.root)
        ensure_no_reparse_point_in_ancestors(self.meta_path, self.root)
        if self.meta_path.exists():
            try:
                fd, _ = open_verified_regular_file(self.meta_path, root=self.root, parent_identity=root_id)
                with os.fdopen(fd, "rb", closefd=True) as fh:
                    data = json.loads(fh.read().decode("utf-8"))
            except (LibraryCorruptedError, LibraryDisabledError, LibraryVersionIncompatibleError, LibraryBoundaryError):
                raise
            except Exception as exc:
                raise LibraryCorruptedError(
                    f"Corrupted library.json at {self.meta_path}; refusing to overwrite"
                ) from exc
            library_id, _, _, _ = self._parse_library_meta_dict(data, require_writable=False)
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
        created = _create_json_exclusive(
            self.meta_path,
            payload,
            root=self.root,
            parent_identity=root_id,
        )
        if not created:
            return self._load_or_create_library_identity_locked()
        return library_id

    def _assert_write_permitted(self) -> None:
        """Verify write version compatibility in both library.json and SQLite BEFORE any file writes."""
        self.validate_live_metadata(require_writable=True)
        conn = self._connect(_BUSY_TIMEOUT_MS, read_only=True)
        try:
            self._assert_writer_version_conn(conn)
            self._assert_reader_version_conn(conn)
        finally:
            conn.close()

    def _connect(
        self,
        busy_timeout_ms: int = _BUSY_TIMEOUT_MS,
        *,
        allow_create: bool = False,
        read_only: bool = False,
    ) -> sqlite3.Connection:
        root_bound = self._dir_identities.get(self.root)
        try:
            root_fd, _ = open_verified_dir_fd(
                self.root,
                root=self.root,
                expected_identity=root_bound,
                create=False,
            )
        except (ValueError, FileNotFoundError) as exc:
            raise LibraryBoundaryError(str(exc)) from exc

        db_identity: tuple[int, int] | None = None
        try:
            if root_fd is not None and _supports_dir_fd():
                db_name = self.db_path.name
                nofollow = getattr(os, "O_NOFOLLOW", 0)
                if allow_create:
                    try:
                        created_fd = os.open(
                            db_name,
                            os.O_CREAT | os.O_EXCL | os.O_RDWR | nofollow,
                            0o600,
                            dir_fd=root_fd,
                        )
                        try:
                            os.fchmod(created_fd, 0o600)
                        finally:
                            os.close(created_fd)
                    except FileExistsError:
                        pass
                try:
                    db_fd = os.open(db_name, os.O_RDWR | nofollow, dir_fd=root_fd)
                except OSError as exc:
                    raise LibraryBoundaryError(f"Database file unavailable inside managed root: {exc}") from exc
                try:
                    db_st = os.fstat(db_fd)
                    if _stat_is_reparse_or_symlink(db_st) or not stat.S_ISREG(db_st.st_mode):
                        raise LibraryBoundaryError("Database entry is not a regular file inside managed root")
                    if os.name != "nt":
                        geteuid = getattr(os, "geteuid", None)
                        if geteuid is not None and db_st.st_uid != geteuid():
                            raise LibraryBoundaryError("Database file not owned by current user")
                        db_mode = stat.S_IMODE(db_st.st_mode)
                        if (db_mode & 0o002) != 0:
                            raise LibraryBoundaryError(
                                f"Database file has unsafe world-writable permissions ({oct(db_mode)})"
                            )
                        if db_mode != 0o600:
                            os.fchmod(db_fd, 0o600)
                    db_identity = (db_st.st_dev, db_st.st_ino)
                    if self._db_identity is not None and db_identity != self._db_identity:
                        raise LibraryBoundaryError(
                            f"Database identity changed: expected {self._db_identity}, got {db_identity}"
                        )
                finally:
                    os.close(db_fd)
            else:
                ensure_no_reparse_point_in_ancestors(self.db_path, self.root)
                if allow_create and not self.db_path.exists():
                    fd = os.open(
                        str(self.db_path),
                        os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
                        0o600,
                    )
                    os.close(fd)
                db_st = os.lstat(self.db_path)
                if _stat_is_reparse_or_symlink(db_st) or not stat.S_ISREG(db_st.st_mode):
                    raise LibraryBoundaryError("Database entry is not a regular file")
                db_identity = (db_st.st_dev, db_st.st_ino)
                if self._db_identity is not None and db_identity != self._db_identity:
                    raise LibraryBoundaryError(
                        f"Database identity changed: expected {self._db_identity}, got {db_identity}"
                    )

            ensure_no_reparse_point_in_ancestors(self.db_path, self.root)
            # P0-1: Always use mode=ro or mode=rw (never auto-create DB via sqlite3.connect!)
            mode_param = "ro" if read_only else "rw"
            db_uri = f"{self.db_path.absolute().as_uri()}?mode={mode_param}"
            try:
                conn = sqlite3.connect(
                    db_uri,
                    uri=True,
                    timeout=max(0.1, busy_timeout_ms / 1000.0),
                    isolation_level=None,  # explicit BEGIN IMMEDIATE / BEGIN DEFERRED control
                )
            except sqlite3.DatabaseError as exc:
                if is_sqlite_corruption_error(exc):
                    raise LibraryCorruptedError(f"Corrupted SQLite index at {self.db_path}: {exc}") from exc
                raise
            try:
                # Re-verify root & DB inode BEFORE any PRAGMA or query (prevents symlink swap race)
                self._verify_dir(self.root)
                ensure_no_reparse_point_in_ancestors(self.db_path, self.root)
                post_st = os.lstat(self.db_path)
                if (
                    _stat_is_reparse_or_symlink(post_st)
                    or not stat.S_ISREG(post_st.st_mode)
                    or (post_st.st_dev, post_st.st_ino) != db_identity
                ):
                    raise LibraryBoundaryError("Database path replaced during sqlite3.connect")
                conn.row_factory = sqlite3.Row
                conn.execute(f"PRAGMA busy_timeout = {max(100, int(busy_timeout_ms))};")
                conn.execute("PRAGMA foreign_keys = ON;")
                if not read_only:
                    writer_compatible = True
                    if not allow_create:
                        try:
                            self._validate_sqlite_meta_conn(
                                conn,
                                require_writable=True,
                                expected_library_id=getattr(self, "library_id", None),
                                allow_uninitialized=True,
                            )
                        except (
                            LibraryVersionIncompatibleError,
                            LibraryCorruptedError,
                            sqlite3.OperationalError,
                        ):
                            writer_compatible = False
                    if writer_compatible:
                        conn.execute("PRAGMA journal_mode = WAL;")
                        conn.execute("PRAGMA synchronous = FULL;")
            except sqlite3.DatabaseError as exc:
                conn.close()
                if is_sqlite_corruption_error(exc):
                    raise LibraryCorruptedError(f"Corrupted SQLite index at {self.db_path}: {exc}") from exc
                raise
            except Exception:
                conn.close()
                raise
            if self._db_identity is None and db_identity is not None:
                self._db_identity = db_identity
            return conn
        finally:
            if root_fd is not None:
                os.close(root_fd)

    _STRICT_VERSION_INT_RE = re.compile(r"^[0-9]{1,9}$")
    _REQUIRED_SQLITE_META_KEYS = (
        "library_id",
        "schema_version",
        "min_reader_version",
        "min_writer_version",
    )

    @classmethod
    def _parse_sqlite_version_int(cls, raw_val: Any, *, key: str) -> int:
        if isinstance(raw_val, bool):
            raise LibraryCorruptedError(f"Invalid SQLite library_meta {key} ({raw_val!r})")
        if isinstance(raw_val, int):
            parsed = raw_val
        elif isinstance(raw_val, str):
            # R8 P1-3: Strict ASCII regex ^[0-9]{1,9}$ without .strip() so padded strings
            # like ' 1 ' are rejected as library_corrupted (100% consistent with Section 2).
            if not cls._STRICT_VERSION_INT_RE.fullmatch(raw_val):
                raise LibraryCorruptedError(f"Invalid SQLite library_meta {key} ({raw_val!r})")
            try:
                parsed = int(raw_val)
            except ValueError as exc:
                raise LibraryCorruptedError(f"Invalid SQLite library_meta {key} ({raw_val!r})") from exc
        else:
            raise LibraryCorruptedError(f"Invalid SQLite library_meta {key} ({raw_val!r})")
        if parsed < 1 or parsed > 999_999_999:
            raise LibraryCorruptedError(f"Invalid SQLite library_meta {key} ({raw_val!r})")
        return parsed

    def _validate_sqlite_meta_conn(
        self,
        conn: sqlite3.Connection,
        *,
        require_writable: bool = False,
        expected_library_id: str | None = None,
        allow_uninitialized: bool = False,
    ) -> None:
        try:
            uv_row = conn.execute("PRAGMA user_version;").fetchone()
        except sqlite3.DatabaseError as exc:
            if is_sqlite_transient_error(exc):
                raise
            raise LibraryCorruptedError(f"Failed to read SQLite user_version: {exc}") from exc
        if uv_row is None:
            raise LibraryCorruptedError("Missing SQLite user_version")
        uv_val = uv_row[0]
        if isinstance(uv_val, bool) or not isinstance(uv_val, int):
            raise LibraryCorruptedError(f"Invalid SQLite user_version ({uv_val!r})")
        if uv_val < 0 or (not allow_uninitialized and uv_val < 1):
            raise LibraryCorruptedError(f"Invalid SQLite user_version ({uv_val!r})")
        if require_writable and uv_val > SUPPORTED_WRITER_VERSION:
            raise LibraryVersionIncompatibleError(
                f"Database user_version={uv_val} exceeds supported v{SUPPORTED_WRITER_VERSION}"
            )
        try:
            rows = conn.execute(
                """
                SELECT key, value FROM library_meta
                WHERE key IN ('library_id', 'schema_version', 'min_reader_version', 'min_writer_version')
                """
            ).fetchall()
        except sqlite3.DatabaseError as exc:
            if is_sqlite_transient_error(exc):
                raise
            if is_sqlite_corruption_error(exc):
                raise LibraryCorruptedError(f"Corrupted SQLite library_meta: {exc}") from exc
            raise
        meta = {str(r["key"]): r["value"] for r in rows}

        if not allow_uninitialized:
            missing_keys = [k for k in self._REQUIRED_SQLITE_META_KEYS if k not in meta]
            if missing_keys:
                raise LibraryCorruptedError(
                    f"Missing required SQLite library_meta key(s): {', '.join(missing_keys)}"
                )

        if "library_id" in meta:
            try:
                db_lib_id = validate_single_segment_uuid(str(meta["library_id"] or ""), field_name="library_id")
            except ValueError as exc:
                raise LibraryCorruptedError(f"Invalid SQLite library_meta library_id ({meta['library_id']!r})") from exc
            target_lib_id = expected_library_id or getattr(self, "library_id", None)
            if target_lib_id is not None and db_lib_id.lower() != target_lib_id.lower():
                raise LibraryCorruptedError(
                    f"SQLite library_id mismatch ({db_lib_id} != {target_lib_id})"
                )

        if "schema_version" in meta:
            schema_v = self._parse_sqlite_version_int(meta["schema_version"], key="schema_version")
            if require_writable and schema_v > SUPPORTED_WRITER_VERSION:
                raise LibraryVersionIncompatibleError(
                    f"Database schema_version={schema_v} exceeds supported v{SUPPORTED_WRITER_VERSION}"
                )

        if "min_reader_version" in meta:
            min_reader = self._parse_sqlite_version_int(meta["min_reader_version"], key="min_reader_version")
            if min_reader > SUPPORTED_READER_VERSION:
                raise LibraryVersionIncompatibleError(
                    f"Database min_reader_version={min_reader} exceeds supported v{SUPPORTED_READER_VERSION}"
                )

        if "min_writer_version" in meta:
            min_writer = self._parse_sqlite_version_int(meta["min_writer_version"], key="min_writer_version")
            if require_writable and min_writer > SUPPORTED_WRITER_VERSION:
                raise LibraryVersionIncompatibleError(
                    f"Database min_writer_version={min_writer} exceeds supported v{SUPPORTED_WRITER_VERSION}"
                )

    def _assert_writer_version_conn(self, conn: sqlite3.Connection) -> None:
        self._validate_sqlite_meta_conn(conn, require_writable=True)

    def _assert_reader_version_conn(self, conn: sqlite3.Connection) -> None:
        self._validate_sqlite_meta_conn(conn, require_writable=False)

    def _run_write_tx(
        self,
        fn: Callable[[sqlite3.Connection], _T],
        *,
        check_version: bool = True,
        timeout_s: float = _WRITE_TOTAL_TIMEOUT_S,
        allow_create: bool = False,
    ) -> _T:
        """Serialize in-process writes and retry SQLite busy/locked within a single total deadline."""
        budget = max(0.2, timeout_s)
        deadline = time.monotonic() + budget
        if not self._write_lock.acquire(timeout=budget):
            raise sqlite3.OperationalError("database is locked (in-process write lock timeout)")
        try:
            last_exc: Exception | None = None
            attempt = 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 and attempt > 0:
                    break
                busy_ms = max(100, min(_BUSY_TIMEOUT_MS, int(max(remaining, 0.1) * 1000)))
                conn: sqlite3.Connection | None = None
                try:
                    conn = self._connect(busy_timeout_ms=busy_ms, allow_create=allow_create)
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
        finally:
            self._write_lock.release()

    def _init_database_locked(self) -> None:
        is_existing_db = False
        try:
            st = self.db_path.lstat()
            if stat.S_ISREG(st.st_mode) and st.st_size > 0:
                is_existing_db = True
        except FileNotFoundError:
            is_existing_db = False

        if is_existing_db:
            conn = self._connect(_BUSY_TIMEOUT_MS, allow_create=False, read_only=True)
            try:
                self._validate_sqlite_meta_conn(
                    conn,
                    require_writable=False,
                    expected_library_id=self.library_id,
                    allow_uninitialized=False,
                )
                try:
                    self._validate_library_json_only(require_writable=True)
                    self._validate_sqlite_meta_conn(
                        conn,
                        require_writable=True,
                        expected_library_id=self.library_id,
                        allow_uninitialized=False,
                    )
                except LibraryVersionIncompatibleError:
                    # Reader-compatible, writer-incompatible existing library: stay in read-only mode
                    # on cold start (matching cached-store behavior) and let write endpoints return 409.
                    return
            finally:
                conn.close()
        else:
            # R8 P1-4: Check library.json write version BEFORE creating/initializing a missing
            # or 0-byte index.sqlite3. If minWriterVersion > SUPPORTED_WRITER_VERSION, never
            # execute any DB creation/write transaction; preserve disk untouched and raise 409.
            self._validate_library_json_only(require_writable=True)

        def _setup(conn: sqlite3.Connection) -> None:
            current_uv = conn.execute("PRAGMA user_version;").fetchone()[0]
            if isinstance(current_uv, bool) or not isinstance(current_uv, int):
                raise LibraryCorruptedError(f"Invalid SQLite user_version ({current_uv!r})")
            if current_uv < 0 or (is_existing_db and current_uv < 1):
                raise LibraryCorruptedError(f"Invalid SQLite user_version ({current_uv!r})")
            if current_uv > SUPPORTED_WRITER_VERSION:
                raise LibraryVersionIncompatibleError(
                    f"Database user_version={current_uv} exceeds supported v{SUPPORTED_WRITER_VERSION}"
                )
            for stmt in _SCHEMA_SQL.split(";"):
                cleaned = stmt.strip()
                if cleaned:
                    conn.execute(cleaned)
            self._validate_sqlite_meta_conn(
                conn,
                require_writable=True,
                expected_library_id=self.library_id,
                allow_uninitialized=not is_existing_db,
            )
            self._validate_sqlite_meta_conn(
                conn,
                require_writable=False,
                expected_library_id=self.library_id,
                allow_uninitialized=not is_existing_db,
            )
            existing_id_row = conn.execute(
                "SELECT value FROM library_meta WHERE key = 'library_id'"
            ).fetchone()
            if existing_id_row is not None and str(existing_id_row["value"]).lower() != self.library_id.lower():
                raise LibraryCorruptedError(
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

        self._run_write_tx(_setup, check_version=False, allow_create=True)

    def _pending_path(self, op_id: str) -> Path:
        valid_op_id = self._validate_op_id(op_id)
        self._verify_dir(self.pending_dir)
        path = self.pending_dir / f"{valid_op_id}.json"
        ensure_no_reparse_point_in_ancestors(path, self.root)
        return path

    def _staging_path(self, op_id: str) -> Path:
        valid_op_id = self._validate_op_id(op_id)
        self._verify_dir(self.staging_dir)
        path = self.staging_dir / f"{valid_op_id}.tmp"
        ensure_no_reparse_point_in_ancestors(path, self.root)
        return path

    def _write_pending_record(self, op_id: str, payload: dict[str, Any]) -> Path:
        valid_op_id = self._validate_op_id(op_id)
        pending_dir_id = self._verify_dir(self.pending_dir)
        pending_path = self.pending_dir / f"{valid_op_id}.json"
        exclusive, expected_existing_identity = self._pending_write_options.get(valid_op_id, (False, None))
        file_identity = _atomic_write_json(
            pending_path,
            payload,
            root=self.root,
            parent_identity=pending_dir_id,
            temp_name_prefix=f".py-{valid_op_id}.json",
            exclusive=exclusive,
            expected_existing_identity=expected_existing_identity,
        )
        self._written_pending_identities[valid_op_id] = file_identity
        return pending_path

    def _publish_pending_record(
        self,
        op_id: str,
        payload: dict[str, Any],
        *,
        exclusive: bool = False,
        expected_existing_identity: tuple[int, int] | None = None,
    ) -> Path:
        valid_op_id = self._validate_op_id(op_id)
        prev_opt = self._pending_write_options.get(valid_op_id)
        self._pending_write_options[valid_op_id] = (exclusive, expected_existing_identity)
        try:
            return self._write_pending_record(valid_op_id, payload)
        finally:
            if prev_opt is None:
                self._pending_write_options.pop(valid_op_id, None)
            else:
                self._pending_write_options[valid_op_id] = prev_opt

    def _remove_pending_record(
        self,
        op_id: str,
        *,
        expected_file_identity: tuple[int, int] | None = None,
    ) -> bool:
        try:
            valid_op_id = self._validate_op_id(op_id)
            pending_dir_id = self._verify_dir(self.pending_dir)
            return safe_unlink_in_dir(
                self.pending_dir,
                f"{valid_op_id}.json",
                root=self.root,
                expected_identity=pending_dir_id,
                expected_file_identity=expected_file_identity,
                missing_ok=True,
            )
        except (OSError, ValueError, LibraryBoundaryError):
            return False

    def _remove_staging_file(self, op_id: str) -> bool:
        try:
            valid_op_id = self._validate_op_id(op_id)
            staging_dir_id = self._verify_dir(self.staging_dir)
            return safe_unlink_in_dir(
                self.staging_dir,
                f"{valid_op_id}.tmp",
                root=self.root,
                expected_identity=staging_dir_id,
                missing_ok=True,
            )
        except (OSError, ValueError, LibraryBoundaryError):
            return False

    def _quarantine_file(self, src: Path, label: str) -> Path | None:
        """Move a verified regular file inside a trusted library directory into quarantine/."""
        src_dir_id = self._verify_dir(src.parent)
        quarantine_id = self._verify_dir(self.quarantine_dir)
        try:
            safe_lstat_in_dir(src.parent, src.name, root=self.root, expected_identity=src_dir_id)
        except FileNotFoundError:
            return None
        except ValueError as exc:
            raise LibraryBoundaryError(str(exc)) from exc
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_label = _sanitize_stem(label)
        dest_name = f"{safe_label}.{stamp}.{uuid.uuid4().hex[:8]}{src.suffix or '.bin'}"
        try:
            safe_replace_in_dirs(
                src.parent,
                src.name,
                self.quarantine_dir,
                dest_name,
                root=self.root,
                src_identity=src_dir_id,
                dst_identity=quarantine_id,
            )
            return self.quarantine_dir / dest_name
        except ValueError as exc:
            raise LibraryBoundaryError(str(exc)) from exc
        except OSError:
            return None

    def _quarantine_op_artifacts(self, op_id: str, label: str) -> None:
        """Quarantine staging/<op_id>.tmp BEFORE pending/<op_id>.json so an interruption never orphans the sole staging copy."""
        valid_op_id = self._validate_op_id(op_id)
        pending_file = self.pending_dir / f"{valid_op_id}.json"
        staging_file = self.staging_dir / f"{valid_op_id}.tmp"
        # Move staging payload first so a crash between the two moves leaves staging safe in quarantine/
        # while pending/<op_id>.json still anchors recovery/quarantine on the next reconcile.
        self._quarantine_file(staging_file, f"{label}_staging_{valid_op_id}")
        self._quarantine_file(pending_file, f"{label}_{valid_op_id}")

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

    def install_preview(self, delivery: DeliveryRecordResult, fd: int, digest: str) -> None:
        """Publish after delivery commit. The object digest, never a request path, names the GLB."""
        from core.library.preview_glb import MAX_BYTES

        output = validate_sha256(delivery.sha256)
        size = os.fstat(fd).st_size
        if delivery.format not in {"3mf", "stl"} or not 28 <= size <= MAX_BYTES:
            raise ValueError("Invalid library preview source")
        os.lseek(fd, 0, os.SEEK_SET)
        if os.read(fd, 12) != b"glTF\x02\0\0\0" + size.to_bytes(4, "little"):
            raise ValueError("Invalid library preview source")
        directory = self.root / "previews" / "v1"
        name = f"{output}.glb"
        info = {"v": 1, "sha256": digest, "bytes": size}

        def publish(conn: sqlite3.Connection) -> dict:
            identity = self._verify_dir(directory, create=True)

            def verify(filename: str) -> tuple[str | None, int]:
                return _hash_verified_file(directory / filename, root=self.root,
                                           parent_identity=identity, max_bytes=MAX_BYTES)[:2]

            # A repeat export may have a newer renderer. Keep a verified historical association.
            prior = conn.execute(
                """SELECT json_extract(a.summary_json, '$.preview3d')
                   FROM location l JOIN asset a ON a.id=l.asset_id
                   WHERE l.sha256=? AND json_extract(a.summary_json, '$.preview3d.v')=1 LIMIT 1""",
                (output,),
            ).fetchone()
            expected = json.loads(prior[0]) if prior else info
            try:
                existing = verify(name)
            except FileNotFoundError:
                existing = None
            if existing != (expected["sha256"], expected["bytes"]):
                if expected != info:
                    raise ValueError("Cannot replace a historical preview with different bytes")
                tmp = f".{uuid.uuid4().hex}.tmp"
                try:
                    _stream_copy_fd_and_hash(fd, directory, tmp, root=self.root, dest_identity=identity)
                    if verify(tmp) != (digest, size):
                        raise ValueError("Library preview copy did not verify")
                    safe_replace_in_dirs(directory, tmp, directory, name, root=self.root,
                                         src_identity=identity, dst_identity=identity)
                finally:
                    safe_unlink_in_dir(directory, tmp, root=self.root, expected_identity=identity, missing_ok=True)
            conn.execute(
                """UPDATE asset SET summary_json=json_set(summary_json, '$.preview3d', json(?))
                   WHERE id=?""", (json.dumps(expected), delivery.asset_id),
            )
            return expected

        delivery.summary["preview3d"] = self._run_write_tx(publish, timeout_s=0.25)

    def _clean_orphan_previews(self) -> None:
        """Launcher owns permanent deletion. Trashed outputs still have references."""
        directory = self.root / "previews" / "v1"
        if not directory.exists():
            return
        identity = self._verify_dir(directory)
        names = safe_listdir_names(directory, root=self.root, expected_identity=identity)

        def clean(conn: sqlite3.Connection) -> None:
            referenced = {row[0] for row in conn.execute(
                "SELECT sha256 FROM edge WHERE role='output' UNION SELECT sha256 FROM location"
            )}
            for name in names:
                if re.fullmatch(r"[0-9a-f]{64}\.glb", name) and name[:-4] not in referenced:
                    safe_unlink_in_dir(directory, name, root=self.root, expected_identity=identity, missing_ok=True)

        self._run_write_tx(clean)

    def _save_thumbnail_if_any(
        self,
        sha256: str | None,
        extracted: ExtractedArtifactMetadata,
        merged_summary: dict[str, Any],
    ) -> str | None:
        thumbs_id = self._verify_cache_dirs()
        if not extracted.thumbnail_png_bytes or not sha256:
            return None
        try:
            return persist_thumbnail_to_cache(
                self.cache_dir,
                sha256,
                extracted.thumbnail_png_bytes,
                expected_thumbs_identity=thumbs_id,
            )
        except ValueError as exc:
            raise LibraryCacheBoundaryError(f"Unsafe thumbnail cache directory or file: {exc}") from exc
        except OSError:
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
        explicit_work_id: str | None = None,
    ) -> DeliveryRecordResult:
        if existing.ownership != ownership or existing.via != via or existing.format != fmt:
            raise LibraryObjectConflictError(
                f"op_id {existing.op_id} is already bound to a different delivery "
                f"({existing.ownership}/{existing.via}/{existing.format})"
            )
        if explicit_work_id and existing.work_id and existing.work_id.lower() != explicit_work_id.lower():
            raise LibraryObjectConflictError(
                f"op_id {existing.op_id} is already bound to a different work_id ({existing.work_id})"
            )
        if existing.sha256:
            if not sha256 or existing.sha256.lower() != sha256.lower():
                raise LibraryObjectConflictError(
                    f"op_id {existing.op_id} is already bound to different content bytes"
                )
        else:
            committed_identity = self._extract_committed_source_identity(existing)
            if committed_identity is None:
                raise LibraryObjectConflictError(
                    f"op_id {existing.op_id} committed digestless delivery lacks valid consistent sourceIdentity evidence"
                )
        return existing

    @staticmethod
    def _assert_path_lstat_matches_stat(
        path: Path,
        expected_st: os.stat_result,
        op_id: str,
        context: str,
    ) -> None:
        """Verify that *path*'s current directory entry (lstat) is a regular non-symlink file
        with the exact same (st_dev, st_ino, st_size, st_mtime_ns) as *expected_st*."""
        try:
            path_st = os.lstat(path)
        except OSError as exc:
            raise LibraryObjectConflictError(
                f"op_id {op_id} {context}: path unavailable ({exc})"
            ) from exc
        if (
            _stat_is_reparse_or_symlink(path_st)
            or not stat.S_ISREG(path_st.st_mode)
            or (path_st.st_dev, path_st.st_ino) != (expected_st.st_dev, expected_st.st_ino)
            or path_st.st_size != expected_st.st_size
            or path_st.st_mtime_ns != expected_st.st_mtime_ns
        ):
            raise LibraryObjectConflictError(
                f"op_id {op_id} {context}: path identity changed or replaced"
            )

    @staticmethod
    def _extract_valid_source_identity(raw: Any) -> dict[str, Any] | None:
        """Validate and normalize a complete 6-field persisted or pending sourceIdentity dict."""
        if not isinstance(raw, dict):
            return None
        dev = raw.get("dev")
        ino = raw.get("ino")
        mtime_ns = raw.get("mtimeNs")
        size = raw.get("size")
        head_sample_bytes = raw.get("headSampleBytes")
        head_sha256_raw = raw.get("headSha256")
        if (
            dev is None
            or isinstance(dev, bool)
            or not str(dev).strip()
            or ino is None
            or isinstance(ino, bool)
            or not str(ino).strip()
            or mtime_ns is None
            or isinstance(mtime_ns, bool)
            or not str(mtime_ns).strip()
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
            or not isinstance(head_sample_bytes, int)
            or isinstance(head_sample_bytes, bool)
            or head_sample_bytes != min(size, 64 * 1024)
            or not isinstance(head_sha256_raw, str)
            or head_sha256_raw != head_sha256_raw.lower()
        ):
            return None
        mtime_ns_str = str(mtime_ns).strip()
        try:
            int(mtime_ns_str)
            head_sha256 = validate_sha256(head_sha256_raw)
        except ValueError:
            return None
        return {
            "dev": str(dev).strip(),
            "ino": str(ino).strip(),
            "size": int(size),
            "mtimeNs": mtime_ns_str,
            "headSampleBytes": int(head_sample_bytes),
            "headSha256": head_sha256,
        }

    @classmethod
    def _is_complete_source_identity(cls, raw: Any) -> bool:
        """Return True iff *raw* is a complete, valid 6-field sourceIdentity dict."""
        return cls._extract_valid_source_identity(raw) is not None

    @classmethod
    def _extract_committed_source_identity(cls, existing: DeliveryRecordResult) -> dict[str, Any] | None:
        """Validate persisted sourceIdentity and cross-check against committed location columns."""
        ident = cls._extract_valid_source_identity(
            existing.summary.get("sourceIdentity") if isinstance(existing.summary, dict) else None
        )
        if ident is None:
            return None
        if not existing.file_id or f"{ident['dev']}:{ident['ino']}" != str(existing.file_id):
            return None
        if existing.location_size is None or int(ident["size"]) != int(existing.location_size):
            return None
        if existing.location_mtime is not None:
            try:
                loc_mtime = float(existing.location_mtime)
                ident_mtime_s = int(ident["mtimeNs"]) / 1_000_000_000.0
            except (TypeError, ValueError):
                return None
            if not math.isfinite(loc_mtime) or abs(ident_mtime_s - loc_mtime) > 1e-3:
                return None
        return ident

    def _capture_verified_source_identity_fd(
        self,
        ext_fh: Any,
        ext_st: os.stat_result,
        resolved: Path,
        op_id: str,
        context: str,
    ) -> dict[str, Any]:
        """Capture a complete 6-field sourceIdentity from *ext_fh* and bind post-read fstat/lstat."""
        raw_identity = self._capture_external_source_identity_fd(ext_fh.fileno(), ext_st)
        post_cap_st = os.fstat(ext_fh.fileno())
        if (
            (post_cap_st.st_dev, post_cap_st.st_ino) != (ext_st.st_dev, ext_st.st_ino)
            or post_cap_st.st_size != ext_st.st_size
            or post_cap_st.st_mtime_ns != ext_st.st_mtime_ns
        ):
            raise LibraryObjectConflictError(
                f"op_id {op_id} external source handle changed during identity capture ({context})"
            )
        self._assert_path_lstat_matches_stat(
            resolved,
            post_cap_st,
            op_id,
            context,
        )
        valid_identity = self._extract_valid_source_identity(raw_identity)
        if valid_identity is None:
            raise LibraryObjectConflictError(
                f"op_id {op_id} captured incomplete sourceIdentity during {context}"
            )
        return valid_identity

    @staticmethod
    def _merge_external_pending_metadata(
        cand_pending: dict[str, Any] | None,
        *,
        title: str | None,
        mode: str | None,
        task_id: str | None,
        project_id: str | None,
        revision_id: str | None,
        base_revision_id: str | None,
        dirty_draft: bool,
        summary: dict[str, Any] | None,
        now: str,
    ) -> dict[str, Any]:
        """Non-destructively merge caller metadata with an existing pending record."""
        pending = cand_pending if isinstance(cand_pending, dict) else {}
        caller_title = title.strip() if isinstance(title, str) and title.strip() else None
        prior_title_raw = pending.get("title")
        prior_title = (
            prior_title_raw.strip()
            if isinstance(prior_title_raw, str) and prior_title_raw.strip()
            else None
        )
        merged_title = caller_title or prior_title

        caller_mode = mode.strip() if isinstance(mode, str) and mode.strip() else None
        prior_mode_raw = pending.get("mode")
        prior_mode = (
            prior_mode_raw.strip()
            if isinstance(prior_mode_raw, str) and prior_mode_raw.strip()
            else None
        )
        merged_mode = caller_mode or prior_mode

        merged_summary: dict[str, Any] = {}
        prior_summary = pending.get("summary")
        if isinstance(prior_summary, dict):
            for key, value in prior_summary.items():
                if key != "sourceIdentity" and value is not None:
                    merged_summary[key] = value
        if isinstance(summary, dict):
            for key, value in summary.items():
                if key == "sourceIdentity" or value is None:
                    continue
                if isinstance(value, str) and not value.strip() and key in merged_summary:
                    continue
                merged_summary[key] = value

        prior_created_at = pending.get("createdAt")
        merged_created_at = (
            prior_created_at
            if isinstance(prior_created_at, str) and prior_created_at.strip()
            else now
        )
        return {
            "title": merged_title,
            "mode": merged_mode,
            "task_id": task_id if task_id is not None else pending.get("taskId"),
            "project_id": project_id if project_id is not None else pending.get("projectId"),
            "revision_id": revision_id if revision_id is not None else pending.get("revisionId"),
            "base_revision_id": (
                base_revision_id if base_revision_id is not None else pending.get("baseRevisionId")
            ),
            "dirty_draft": bool(dirty_draft) or bool(pending.get("dirtyDraft", False)),
            "summary": merged_summary,
            "created_at": merged_created_at,
        }

    @staticmethod
    def _source_identities_match(left: dict[str, Any], right: dict[str, Any]) -> bool:
        """Return True iff two normalized sourceIdentity evidence dicts match on every field."""
        return (
            str(left["dev"]) == str(right["dev"])
            and str(left["ino"]) == str(right["ino"])
            and int(left["size"]) == int(right["size"])
            and str(left["mtimeNs"]) == str(right["mtimeNs"])
            and int(left["headSampleBytes"]) == int(right["headSampleBytes"])
            and str(left["headSha256"]).lower() == str(right["headSha256"]).lower()
        )

    def _assert_pending_consistent_with_committed(
        self,
        existing: DeliveryRecordResult,
        pending: dict[str, Any],
        *,
        ext_fh: Any | None = None,
        ext_st: os.stat_result | None = None,
        observed_head_sha256: str | None = None,
        observed_head_sample_bytes: int | None = None,
        verify_current_disk_digest: bool = False,
    ) -> None:
        """Verify that a pending record matches an already-committed delivery for the same opId."""
        if pending.get("protocol") != 1 or pending.get("opId") != existing.op_id:
            raise LibraryObjectConflictError(
                f"op_id {existing.op_id} pending record metadata conflicts with committed delivery"
            )
        prior_ownership = pending.get("ownership")
        if prior_ownership is not None and str(prior_ownership) != existing.ownership:
            raise LibraryObjectConflictError(
                f"op_id {existing.op_id} pending ownership ({prior_ownership}) conflicts with committed delivery ({existing.ownership})"
            )
        prior_via = pending.get("via")
        if prior_via is not None and str(prior_via) != existing.via:
            raise LibraryObjectConflictError(
                f"op_id {existing.op_id} pending via ({prior_via}) conflicts with committed delivery ({existing.via})"
            )
        prior_fmt = pending.get("format")
        if prior_fmt is not None and str(prior_fmt).strip().lower() != existing.format.lower():
            raise LibraryObjectConflictError(
                f"op_id {existing.op_id} pending format ({prior_fmt}) conflicts with committed delivery ({existing.format})"
            )
        prior_work_id = pending.get("workId")
        if (
            isinstance(prior_work_id, str)
            and prior_work_id.strip()
            and existing.work_id
            and prior_work_id.strip().lower() != existing.work_id.lower()
        ):
            raise LibraryObjectConflictError(
                f"op_id {existing.op_id} pending workId ({prior_work_id}) conflicts with committed delivery ({existing.work_id})"
            )

        prior_sha_raw = pending.get("expectedSha256")
        if prior_sha_raw is not None:
            try:
                prior_sha = validate_sha256(str(prior_sha_raw))
            except ValueError as exc:
                raise LibraryObjectConflictError(
                    f"op_id {existing.op_id} pending expectedSha256 is invalid"
                ) from exc
            if not existing.sha256 or prior_sha != existing.sha256.lower():
                raise LibraryObjectConflictError(
                    f"op_id {existing.op_id} pending expectedSha256 conflicts with committed delivery digest"
                )

        prior_bytes = pending.get("bytes")
        if isinstance(prior_bytes, int) and not isinstance(prior_bytes, bool) and prior_bytes >= 0:
            if existing.bytes != prior_bytes:
                raise LibraryObjectConflictError(
                    f"op_id {existing.op_id} pending bytes ({prior_bytes}) conflicts with committed delivery ({existing.bytes})"
                )

        if existing.ownership == "external":
            prior_source_path = pending.get("sourcePath")
            if isinstance(prior_source_path, str) and prior_source_path.strip() and existing.external_path:
                try:
                    p_pending = Path(prior_source_path).expanduser().resolve()
                except OSError:
                    p_pending = Path(os.path.normpath(os.path.abspath(prior_source_path)))
                try:
                    p_existing = Path(existing.external_path).expanduser().resolve()
                except OSError:
                    p_existing = Path(os.path.normpath(os.path.abspath(existing.external_path)))
                if p_pending != p_existing:
                    raise LibraryObjectConflictError(
                        f"op_id {existing.op_id} pending sourcePath conflicts with committed external path"
                    )

            verify_path_raw = (
                prior_source_path
                if isinstance(prior_source_path, str) and prior_source_path.strip()
                else existing.external_path
            )
            prior_source_identity = pending.get("sourceIdentity")
            has_source_identity = isinstance(prior_source_identity, dict)

            # R16 P1-2: When committed delivery A has no full sha256 (e.g. >256 MiB digestless
            # first registration), NEVER accept pending B merely because B matches itself on disk.
            # Require persisted verifiable A evidence in committed summary, fail closed if absent,
            # and verify three-way equality: committed A vs pending declaration vs current disk fd
            # + post-read lstat(source_path).
            if not existing.sha256:
                committed_identity = self._extract_committed_source_identity(existing)
                if committed_identity is None:
                    raise LibraryObjectConflictError(
                        f"op_id {existing.op_id} committed digestless delivery lacks valid consistent sourceIdentity evidence"
                    )
                if has_source_identity:
                    pending_identity = self._extract_valid_source_identity(prior_source_identity)
                    if pending_identity is None or not self._source_identities_match(
                        pending_identity, committed_identity
                    ):
                        raise LibraryObjectConflictError(
                            f"op_id {existing.op_id} pending sourceIdentity conflicts with committed delivery evidence"
                        )
                if not verify_path_raw:
                    raise LibraryObjectConflictError(
                        f"op_id {existing.op_id} external pending cannot be verified without sourcePath"
                    )
                verify_path = Path(verify_path_raw).expanduser()
                try:
                    cur_fd, cur_st = open_verified_regular_file(verify_path)
                except (OSError, ValueError) as exc:
                    raise LibraryObjectConflictError(
                        f"op_id {existing.op_id} external source file is unavailable or unverifiable for pending verification"
                    ) from exc
                try:
                    if ext_st is not None:
                        if (
                            (cur_st.st_dev, cur_st.st_ino) != (ext_st.st_dev, ext_st.st_ino)
                            or cur_st.st_size != ext_st.st_size
                            or cur_st.st_mtime_ns != ext_st.st_mtime_ns
                        ):
                            raise LibraryObjectConflictError(
                                f"op_id {existing.op_id} external source file on disk changed before pending cleanup"
                            )
                    disk_identity_raw = self._capture_external_source_identity_fd(cur_fd, cur_st)
                    post_cur_st = os.fstat(cur_fd)
                    if (
                        (post_cur_st.st_dev, post_cur_st.st_ino) != (cur_st.st_dev, cur_st.st_ino)
                        or post_cur_st.st_size != cur_st.st_size
                        or post_cur_st.st_mtime_ns != cur_st.st_mtime_ns
                    ):
                        raise LibraryObjectConflictError(
                            f"op_id {existing.op_id} external source handle changed during digestless pending verification"
                        )
                    self._assert_path_lstat_matches_stat(
                        verify_path,
                        post_cur_st,
                        existing.op_id,
                        "external source post-read digestless pending verification",
                    )
                    disk_identity = self._extract_valid_source_identity(disk_identity_raw)
                    if disk_identity is None or not self._source_identities_match(
                        disk_identity, committed_identity
                    ):
                        raise LibraryObjectConflictError(
                            f"op_id {existing.op_id} external source on disk conflicts with committed digestless delivery evidence"
                        )
                finally:
                    os.close(cur_fd)
                return

            if has_source_identity:
                id_size = prior_source_identity.get("size")
                if isinstance(id_size, int) and not isinstance(id_size, bool) and id_size != existing.bytes:
                    raise LibraryObjectConflictError(
                        f"op_id {existing.op_id} pending sourceIdentity size conflicts with committed delivery"
                    )
                id_dev = prior_source_identity.get("dev")
                id_ino = prior_source_identity.get("ino")
                if id_dev is not None and id_ino is not None and existing.file_id:
                    if f"{id_dev}:{id_ino}" != existing.file_id:
                        raise LibraryObjectConflictError(
                            f"op_id {existing.op_id} pending sourceIdentity file_id conflicts with committed delivery"
                        )
                if ext_fh is not None and ext_st is not None:
                    # R13 P1-1: Bind sourceIdentity.headSha256 to the SAME single-pass read that
                    # produced the verified digest (never mix pass-A digest with a second pread of B).
                    exp_head_sha = prior_source_identity.get("headSha256")
                    if isinstance(exp_head_sha, str) and exp_head_sha and observed_head_sha256 is not None:
                        sample_bytes = prior_source_identity.get("headSampleBytes")
                        expected_sample_len = (
                            int(sample_bytes)
                            if isinstance(sample_bytes, int) and not isinstance(sample_bytes, bool) and sample_bytes >= 0
                            else min(ext_st.st_size, _HEAD_SAMPLE_BYTES)
                        )
                        if (
                            observed_head_sample_bytes is None
                            or observed_head_sample_bytes != expected_sample_len
                            or observed_head_sha256.lower() != exp_head_sha.lower()
                        ):
                            raise LibraryObjectConflictError(
                                f"op_id {existing.op_id} external source head digest from verified read conflicts with pending intent"
                            )
                    cur_fd_st = os.fstat(ext_fh.fileno())
                    if (
                        (cur_fd_st.st_dev, cur_fd_st.st_ino) != (ext_st.st_dev, ext_st.st_ino)
                        or cur_fd_st.st_size != ext_st.st_size
                        or cur_fd_st.st_mtime_ns != ext_st.st_mtime_ns
                    ):
                        raise LibraryObjectConflictError(
                            f"op_id {existing.op_id} external source handle changed before pending verification"
                        )
                    if not self._verify_external_source_identity_fd(
                        ext_fh.fileno(),
                        cur_fd_st,
                        prior_source_identity,
                    ):
                        raise LibraryObjectConflictError(
                            f"op_id {existing.op_id} external source identity does not match pending intent"
                        )
                    post_ext_fd_st = os.fstat(ext_fh.fileno())
                    if (
                        (post_ext_fd_st.st_dev, post_ext_fd_st.st_ino) != (ext_st.st_dev, ext_st.st_ino)
                        or post_ext_fd_st.st_size != ext_st.st_size
                        or post_ext_fd_st.st_mtime_ns != ext_st.st_mtime_ns
                    ):
                        raise LibraryObjectConflictError(
                            f"op_id {existing.op_id} external source handle changed during pending verification"
                        )
                    if verify_path_raw:
                        self._assert_path_lstat_matches_stat(
                            Path(verify_path_raw).expanduser(),
                            post_ext_fd_st,
                            existing.op_id,
                            "external source post-read handle verification",
                        )

            # R14 P1-2 & R16 P1-1: Digestless pending verification (expectedSha256 is None) MUST run
            # unconditionally — even when Electron could not capture sourceIdentity — for both
            # active retries and independent reconcile_pending before any pending cleanup, and MUST
            # bind post-read fstat(cur_fd) to post-read lstat(source_path) to catch atomic rename swaps.
            needs_disk_source_identity = has_source_identity and (ext_fh is None or ext_st is None)
            needs_disk_digest = bool((verify_current_disk_digest or prior_sha_raw is None) and existing.sha256)
            if needs_disk_source_identity or needs_disk_digest or (prior_sha_raw is None and not has_source_identity):
                if not verify_path_raw:
                    raise LibraryObjectConflictError(
                        f"op_id {existing.op_id} external pending cannot be verified without sourcePath"
                    )
                verify_path = Path(verify_path_raw).expanduser()
                try:
                    cur_fd, cur_st = open_verified_regular_file(verify_path)
                except (OSError, ValueError) as exc:
                    raise LibraryObjectConflictError(
                        f"op_id {existing.op_id} external source file is unavailable or unverifiable for pending verification"
                    ) from exc
                try:
                    if ext_st is not None:
                        if (
                            (cur_st.st_dev, cur_st.st_ino) != (ext_st.st_dev, ext_st.st_ino)
                            or cur_st.st_size != ext_st.st_size
                            or cur_st.st_mtime_ns != ext_st.st_mtime_ns
                        ):
                            raise LibraryObjectConflictError(
                                f"op_id {existing.op_id} external source file on disk changed before pending cleanup"
                            )
                    if needs_disk_source_identity:
                        if not self._verify_external_source_identity_fd(
                            cur_fd,
                            cur_st,
                            prior_source_identity,
                        ):
                            raise LibraryObjectConflictError(
                                f"op_id {existing.op_id} external source identity does not match pending intent"
                            )
                    if needs_disk_digest:
                        cur_res = _hash_open_fd(cur_fd, max_bytes=None)
                        cur_sha, cur_size = cur_res
                        cur_head = getattr(cur_res, "head_sha256", None)
                        cur_head_len = getattr(cur_res, "head_sample_bytes", None)
                        post_cur_st = os.fstat(cur_fd)
                        if (
                            cur_sha is None
                            or cur_sha.lower() != existing.sha256.lower()
                            or cur_size != existing.bytes
                            or (post_cur_st.st_dev, post_cur_st.st_ino) != (cur_st.st_dev, cur_st.st_ino)
                            or post_cur_st.st_size != cur_st.st_size
                            or post_cur_st.st_mtime_ns != cur_st.st_mtime_ns
                        ):
                            raise LibraryObjectConflictError(
                                f"op_id {existing.op_id} external source content on disk conflicts with committed delivery digest"
                            )
                        if has_source_identity:
                            exp_head_sha = prior_source_identity.get("headSha256")
                            if isinstance(exp_head_sha, str) and exp_head_sha:
                                sample_bytes = prior_source_identity.get("headSampleBytes")
                                expected_sample_len = (
                                    int(sample_bytes)
                                    if isinstance(sample_bytes, int)
                                    and not isinstance(sample_bytes, bool)
                                    and sample_bytes >= 0
                                    else min(cur_st.st_size, _HEAD_SAMPLE_BYTES)
                                )
                                if (
                                    cur_head is None
                                    or cur_head_len != expected_sample_len
                                    or cur_head.lower() != exp_head_sha.lower()
                                ):
                                    raise LibraryObjectConflictError(
                                        f"op_id {existing.op_id} external source head on disk conflicts with pending intent"
                                    )
                    post_verify_st = os.fstat(cur_fd)
                    if (
                        (post_verify_st.st_dev, post_verify_st.st_ino) != (cur_st.st_dev, cur_st.st_ino)
                        or post_verify_st.st_size != cur_st.st_size
                        or post_verify_st.st_mtime_ns != cur_st.st_mtime_ns
                    ):
                        raise LibraryObjectConflictError(
                            f"op_id {existing.op_id} external source handle changed after disk verification"
                        )
                    self._assert_path_lstat_matches_stat(
                        verify_path,
                        post_verify_st,
                        existing.op_id,
                        "external source post-read disk verification",
                    )
                finally:
                    os.close(cur_fd)

    def _verify_existing_object_on_disk(self, relpath: str, expected_sha256: str, expected_bytes: int) -> tuple[bool, os.stat_result | None]:
        """Verify canonical object bytes + bound handle identity + permissions + reparse boundary OUTSIDE SQLite transactions."""
        obj_path = self.root / relpath
        try:
            parent_id = self._verify_dir(obj_path.parent, create=False)
        except LibraryBoundaryError as exc:
            if isinstance(exc.__cause__, FileNotFoundError):
                return False, None
            raise
        try:
            ensure_no_reparse_point_in_ancestors(obj_path, self.root)
            actual_sha, actual_size, verified_st = _hash_verified_file_bound(
                obj_path,
                root=self.root,
                parent_identity=parent_id,
                max_bytes=None,
                enforce_managed_permissions=True,
            )
            if actual_sha == expected_sha256 and actual_size == expected_bytes:
                return True, verified_st
        except FileNotFoundError:
            return False, None
        except ValueError as exc:
            raise LibraryBoundaryError(str(exc)) from exc
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise LibraryBoundaryError(f"Managed object is a symlink: {obj_path.name}") from exc
            return False, None
        except LibraryObjectConflictError:
            return False, None
        return False, None

    def _publish_staging_to_canonical(
        self,
        staging_tmp: Path,
        target_obj_path: Path,
        sha256: str,
        byte_size: int,
        *,
        heal_corrupted: bool = False,
    ) -> None:
        """Atomically publish *staging_tmp* to *target_obj_path* without losing corrupted evidence."""
        staging_dir_id = self._verify_dir(self.staging_dir)
        target_dir_id = self._verify_dir(target_obj_path.parent, create=True)
        ensure_no_reparse_point_in_ancestors(target_obj_path, self.root)
        relpath_str = str(target_obj_path.relative_to(self.root)).replace("\\", "/")

        # P0-2: Re-verify staging bytes & identity immediately before publishing to objects/
        try:
            stg_sha, stg_size, _, _ = _hash_verified_file(
                staging_tmp,
                root=self.root,
                parent_identity=staging_dir_id,
                max_bytes=None,
            )
        except (OSError, ValueError) as exc:
            raise LibraryObjectConflictError(
                f"Staging file {staging_tmp.name} unreadable or invalid before publish"
            ) from exc
        if stg_sha != sha256 or stg_size != byte_size:
            raise LibraryObjectConflictError(
                f"Staging file {staging_tmp.name} changed before publish "
                f"(expected {sha256[:12]}/{byte_size}B, got {stg_sha[:12]}/{stg_size}B)"
            )

        def _handle_existing_target() -> None:
            ok, _ = self._verify_existing_object_on_disk(relpath_str, sha256, byte_size)
            if ok:
                return
            if heal_corrupted:
                # Preserve corrupted original in quarantine/ before replacing with verified bytes
                self._quarantine_file(target_obj_path, f"corrupt_object_{sha256[:12]}")
                try:
                    safe_link_in_dirs(
                        self.staging_dir,
                        staging_tmp.name,
                        target_obj_path.parent,
                        target_obj_path.name,
                        root=self.root,
                        src_identity=staging_dir_id,
                        dst_identity=target_dir_id,
                    )
                    return
                except OSError:
                    safe_replace_in_dirs(
                        self.staging_dir,
                        staging_tmp.name,
                        target_obj_path.parent,
                        target_obj_path.name,
                        root=self.root,
                        src_identity=staging_dir_id,
                        dst_identity=target_dir_id,
                    )
                    return
            raise LibraryObjectConflictError(
                f"Canonical object path already occupied by mismatched bytes: {target_obj_path.name}"
            )

        try:
            safe_link_in_dirs(
                self.staging_dir,
                staging_tmp.name,
                target_obj_path.parent,
                target_obj_path.name,
                root=self.root,
                src_identity=staging_dir_id,
                dst_identity=target_dir_id,
            )
            return
        except FileExistsError:
            _handle_existing_target()
            return
        except OSError:
            # Fallback for filesystems that forbid hardlinks (still protected by publishing owner_op_id)
            try:
                safe_lstat_in_dir(
                    target_obj_path.parent,
                    target_obj_path.name,
                    root=self.root,
                    expected_identity=target_dir_id,
                )
                exists = True
            except FileNotFoundError:
                exists = False
            if exists:
                _handle_existing_target()
                return
            safe_replace_in_dirs(
                self.staging_dir,
                staging_tmp.name,
                target_obj_path.parent,
                target_obj_path.name,
                root=self.root,
                src_identity=staging_dir_id,
                dst_identity=target_dir_id,
            )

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
                """
                SELECT id FROM generation
                WHERE work_id = ?
                  AND task_id = ?
                  AND mode = ?
                  AND COALESCE(revision_id, '') = COALESCE(?, '')
                  AND COALESCE(base_revision_id, '') = COALESCE(?, '')
                  AND dirty_draft = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (
                    work_id,
                    task_id,
                    mode,
                    revision_id,
                    base_revision_id,
                    1 if dirty_draft else 0,
                ),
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
            file_id=file_id_str,
            location_size=byte_size,
            location_mtime=mtime,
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
        source_fd: int | None = None,
        expected_source_sha256: str | None = None,
        _already_claimed: bool = False,
        _precomputed_staging: tuple[Path, str, int] | None = None,
    ) -> DeliveryRecordResult:
        """Atomically persist a canonical managed copy into `objects/` and commit metadata."""
        resolved_op_id = self._validate_op_id(op_id)
        explicit_work_id = self._validate_optional_uuid(work_id, "work_id")
        resolved_work_id = explicit_work_id or str(uuid.uuid4())

        if _already_claimed:
            self._assert_write_permitted()
            return self._record_managed_delivery_claimed(
                source_path,
                resolved_op_id=resolved_op_id,
                resolved_work_id=resolved_work_id,
                explicit_work_id=explicit_work_id,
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
                source_fd=source_fd,
                expected_source_sha256=expected_source_sha256,
                precomputed_staging=_precomputed_staging,
                wait_for_publishing_s=0.0,
            )

        with self._claim_op(resolved_op_id, blocking=True):
            # P1-4: Verify write permission INSIDE the operation lock before writing any pending/staging files!
            self._assert_write_permitted()
            return self._record_managed_delivery_claimed(
                source_path,
                resolved_op_id=resolved_op_id,
                resolved_work_id=resolved_work_id,
                explicit_work_id=explicit_work_id,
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
                source_fd=source_fd,
                expected_source_sha256=expected_source_sha256,
                precomputed_staging=_precomputed_staging,
                wait_for_publishing_s=2.0,
            )

    def _read_pending_record_with_identity(
        self,
        op_id: str,
    ) -> tuple[bool, dict[str, Any] | None, tuple[int, int] | None]:
        """Return ``(exists, parsed_dict_or_none, (st_dev, st_ino)_or_none)`` for pending/<op_id>.json."""
        valid_op_id = self._validate_op_id(op_id)
        pending_dir_id = self._verify_dir(self.pending_dir)
        pending_path = self.pending_dir / f"{valid_op_id}.json"
        try:
            fd, st = open_verified_regular_file(
                pending_path,
                root=self.root,
                parent_identity=pending_dir_id,
            )
        except FileNotFoundError:
            return False, None, None
        except ValueError as exc:
            raise LibraryBoundaryError(str(exc)) from exc
        file_identity = (st.st_dev, st.st_ino)
        try:
            with os.fdopen(fd, "rb", closefd=True) as fh:
                parsed = json.loads(fh.read().decode("utf-8"))
            if isinstance(parsed, dict):
                return True, parsed, file_identity
            return True, None, file_identity
        except Exception:
            return True, None, file_identity

    def _read_pending_record_if_exists(self, op_id: str) -> tuple[bool, dict[str, Any] | None]:
        """Return ``(exists, parsed_dict_or_none)`` for pending/<op_id>.json via verified dirfd."""
        exists, parsed, _ = self._read_pending_record_with_identity(op_id)
        return exists, parsed

    def _find_reserved_object_for_op(self, op_id: str) -> str | None:
        conn = self._connect()
        try:
            self._assert_reader_version_conn(conn)
            row = conn.execute(
                "SELECT sha256 FROM object WHERE state = 'publishing' AND owner_op_id = ? LIMIT 1",
                (op_id,),
            ).fetchone()
            return str(row["sha256"]) if row is not None else None
        finally:
            conn.close()

    def _record_managed_delivery_claimed(
        self,
        source_path: str | os.PathLike[str],
        *,
        resolved_op_id: str,
        resolved_work_id: str,
        explicit_work_id: str | None,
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
        source_fd: int | None = None,
        expected_source_sha256: str | None = None,
        wait_for_publishing_s: float = 2.0,
    ) -> DeliveryRecordResult:
        src = Path(source_path).resolve()
        if precomputed_staging is None and source_fd is None and not src.is_file():
            raise FileNotFoundError(f"Source deliverable not found: {source_path}")

        fmt, ext = _normalize_format(src, format_hint)
        asset_kind = _infer_asset_kind(fmt, kind)
        now = _utc_now_iso()
        effective_source_name = (source_name or src.stem).strip() or "Untitled"
        normalized_expected_source_sha256 = (
            validate_sha256(expected_source_sha256)
            if expected_source_sha256 is not None
            else None
        )

        # 1) Copy to staging (or reuse verified precomputed staging during recovery) OUTSIDE tx
        staging_dir_id = self._verify_dir(self.staging_dir)
        staging_tmp = self._staging_path(resolved_op_id)
        owned_pending_id: tuple[int, int] | None = None
        if precomputed_staging is not None:
            staging_tmp, sha256, byte_size = precomputed_staging
            _, _, owned_pending_id = self._read_pending_record_with_identity(resolved_op_id)
        else:
            if source_fd is not None:
                src_fd = os.dup(source_fd)
                try:
                    os.lseek(src_fd, 0, os.SEEK_SET)
                    src_st = os.fstat(src_fd)
                    if not stat.S_ISREG(src_st.st_mode):
                        raise LibraryBoundaryError(f"Bound source handle is not a regular file: {source_path}")
                except BaseException:
                    os.close(src_fd)
                    raise
            else:
                src_fd, src_st = open_verified_regular_file(src)
            try:
                source_file_id = f"{src_st.st_dev}:{src_st.st_ino}"
                source_size = src_st.st_size
                source_mtime_ns = src_st.st_mtime_ns

                existing = self.get_delivery(resolved_op_id)
                if existing is not None:
                    pending_exists, prior_pending = self._read_pending_record_if_exists(resolved_op_id)
                    if pending_exists:
                        if not isinstance(prior_pending, dict):
                            self._quarantine_op_artifacts(resolved_op_id, "corrupt_retry")
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} has a corrupted pending intent; preserved in quarantine"
                            )
                        self._assert_pending_consistent_with_committed(existing, prior_pending)
                    src_sha, _ = _hash_open_fd(src_fd)
                    if normalized_expected_source_sha256 is not None and src_sha != normalized_expected_source_sha256:
                        raise LibrarySourceReplacedError(
                            f"op_id {resolved_op_id} source file digest changed before retry verification"
                        )
                    post_src_st = os.fstat(src_fd)
                    if (
                        (post_src_st.st_dev, post_src_st.st_ino) != (src_st.st_dev, src_st.st_ino)
                        or post_src_st.st_size != src_st.st_size
                        or post_src_st.st_mtime_ns != src_st.st_mtime_ns
                    ):
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} managed source handle changed during retry verification"
                        )
                    self._assert_path_lstat_matches_stat(
                        src,
                        post_src_st,
                        resolved_op_id,
                        "managed source post-read retry verification",
                    )
                    return self._verify_idempotent_delivery(
                        existing,
                        ownership="managed",
                        via=via,
                        fmt=fmt,
                        sha256=src_sha,
                        explicit_work_id=explicit_work_id,
                    )

                # P0-2 Race 4: Check existing pending intent & DB publishing reservation BEFORE overwriting!
                pending_exists, prior_pending, prior_pending_id = self._read_pending_record_with_identity(
                    resolved_op_id
                )
                prior_reserved_sha = self._find_reserved_object_for_op(resolved_op_id)

                reuse_existing_staging = False
                frozen_expected_sha: str | None = None
                frozen_expected_bytes: int | None = None
                sha256 = ""
                byte_size = 0

                def _validate_managed_race_pending(
                    cand_pending: Any,
                    *,
                    cand_sha: str | None = None,
                    cand_size: int | None = None,
                ) -> None:
                    nonlocal resolved_work_id
                    if not isinstance(cand_pending, dict):
                        self._quarantine_op_artifacts(resolved_op_id, "corrupt_retry")
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} has a corrupted pending intent; preserved in quarantine"
                        )
                    c_ownership = cand_pending.get("ownership")
                    if c_ownership is not None and str(c_ownership) != "managed":
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} already has an incomplete operation with different ownership ({c_ownership})"
                        )
                    c_via = cand_pending.get("via")
                    if c_via is not None and str(c_via) != via:
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} already has an incomplete operation with different via ({c_via})"
                        )
                    c_fmt = cand_pending.get("format")
                    if c_fmt is not None and str(c_fmt).lower() != fmt.lower():
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} already has an incomplete operation with different format ({c_fmt})"
                        )
                    c_work_id = cand_pending.get("workId")
                    if isinstance(c_work_id, str) and c_work_id.strip():
                        if explicit_work_id and explicit_work_id.lower() != c_work_id.strip().lower():
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} already has an incomplete operation bound to workId {c_work_id}"
                            )
                        if not explicit_work_id:
                            resolved_work_id = c_work_id.strip().lower()
                    c_sha_raw = cand_pending.get("expectedSha256")
                    c_bytes = cand_pending.get("bytes")
                    if cand_sha is None or cand_size is None:
                        cand_sha, cand_size = _hash_open_fd(src_fd)
                    if isinstance(c_sha_raw, str) and c_sha_raw.strip():
                        try:
                            c_sha = validate_sha256(c_sha_raw)
                        except ValueError:
                            self._quarantine_op_artifacts(resolved_op_id, "bad_sha_retry")
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} has an invalid pending digest; preserved in quarantine"
                            ) from None
                        if cand_sha != c_sha or (
                            isinstance(c_bytes, int) and not isinstance(c_bytes, bool) and cand_size != c_bytes
                        ):
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} already has an incomplete operation for different content bytes"
                            )
                    else:
                        c_fid = cand_pending.get("sourceFileId")
                        c_sz = cand_pending.get("sourceSize")
                        c_mtime_ns = cand_pending.get("sourceMtimeNs")
                        if (
                            not isinstance(c_fid, str)
                            or not c_fid
                            or c_fid != source_file_id
                            or not isinstance(c_sz, int)
                            or c_sz != source_size
                            or not isinstance(c_mtime_ns, int)
                            or c_mtime_ns != source_mtime_ns
                        ):
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} already has a concurrently published pending record with different source identity"
                            )

                if pending_exists or prior_reserved_sha is not None:
                    incoming_sha, incoming_size = _hash_open_fd(src_fd)
                    assert incoming_sha is not None
                    if normalized_expected_source_sha256 is not None and incoming_sha != normalized_expected_source_sha256:
                        raise LibrarySourceReplacedError(
                            f"op_id {resolved_op_id} source file digest changed before retry verification"
                        )
                    if pending_exists and prior_pending is None:
                        # Corrupt existing pending JSON -> preserve staging in quarantine, refuse overwrite!
                        self._quarantine_op_artifacts(resolved_op_id, "corrupt_retry")
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} has a corrupted pending intent; preserved in quarantine"
                        )
                    # P0-2: Immutable intent verification shared between retry and reconciliation
                    if isinstance(prior_pending, dict):
                        prior_ownership = prior_pending.get("ownership")
                        if prior_ownership is not None and str(prior_ownership) != "managed":
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} already has an incomplete operation with different ownership ({prior_ownership})"
                            )
                        prior_via = prior_pending.get("via")
                        if prior_via is not None and str(prior_via) != via:
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} already has an incomplete operation with different via ({prior_via})"
                            )
                        prior_fmt = prior_pending.get("format")
                        if prior_fmt is not None and str(prior_fmt).lower() != fmt.lower():
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} already has an incomplete operation with different format ({prior_fmt})"
                            )
                        prior_work_id = prior_pending.get("workId")
                        if isinstance(prior_work_id, str) and prior_work_id.strip():
                            if explicit_work_id and explicit_work_id.lower() != prior_work_id.strip().lower():
                                raise LibraryObjectConflictError(
                                    f"op_id {resolved_op_id} already has an incomplete operation bound to workId {prior_work_id}"
                                )
                            if not explicit_work_id:
                                resolved_work_id = prior_work_id.strip().lower()
                        raw_prior_bytes = prior_pending.get("bytes")
                        if isinstance(raw_prior_bytes, int) and not isinstance(raw_prior_bytes, bool) and raw_prior_bytes >= 0:
                            frozen_expected_bytes = raw_prior_bytes

                    prior_sha_raw = (prior_pending or {}).get("expectedSha256") or prior_reserved_sha
                    prior_sha: str | None = None
                    if isinstance(prior_sha_raw, str) and prior_sha_raw.strip():
                        try:
                            prior_sha = validate_sha256(prior_sha_raw)
                        except ValueError:
                            self._quarantine_op_artifacts(resolved_op_id, "bad_sha_retry")
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} has an invalid pending digest; preserved in quarantine"
                            ) from None

                    if prior_sha is not None:
                        frozen_expected_sha = prior_sha
                        if incoming_sha != prior_sha or (
                            frozen_expected_bytes is not None and incoming_size != frozen_expected_bytes
                        ):
                            # NEVER overwrite prior pending or delete staging A when retrying with B!
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} already has an incomplete operation for different content bytes"
                            )
                        # Same bytes! Reuse verified staging if intact, otherwise re-stage
                        if staging_tmp.is_file():
                            try:
                                stg_sha, stg_size, _, _ = _hash_verified_file(
                                    staging_tmp,
                                    root=self.root,
                                    parent_identity=staging_dir_id,
                                    max_bytes=None,
                                )
                                if stg_sha == prior_sha and stg_size == incoming_size:
                                    reuse_existing_staging = True
                                    sha256 = prior_sha
                                    byte_size = stg_size
                            except (OSError, ValueError):
                                pass
                    else:
                        # No expectedSha256 in prior pending -> strictly verify immutable sourceFileId + size + mtimeNs
                        # AND verify any existing staging file does not hold different bytes!
                        prior_fid = (prior_pending or {}).get("sourceFileId")
                        prior_sz = (prior_pending or {}).get("sourceSize")
                        prior_mtime_ns = (prior_pending or {}).get("sourceMtimeNs")
                        identity_mismatch = (
                            not isinstance(prior_fid, str)
                            or not prior_fid
                            or prior_fid != source_file_id
                            or not isinstance(prior_sz, int)
                            or prior_sz != source_size
                            or not isinstance(prior_mtime_ns, int)
                            or prior_mtime_ns != source_mtime_ns
                        )
                        if not identity_mismatch and staging_tmp.is_file():
                            try:
                                stg_sha, stg_size, _, _ = _hash_verified_file(
                                    staging_tmp,
                                    root=self.root,
                                    parent_identity=staging_dir_id,
                                    max_bytes=None,
                                )
                                if stg_sha != incoming_sha or stg_size != incoming_size:
                                    identity_mismatch = True
                                else:
                                    # P0-2: Reuse the already-verified intact staging file A directly
                                    # instead of deleting it and re-reading source! Persist the frozen
                                    # digest into pending JSON so recovery/retry never loses sole copy A.
                                    reuse_existing_staging = True
                                    sha256 = stg_sha
                                    byte_size = stg_size
                                    if isinstance(prior_pending, dict):
                                        updated_pending = dict(prior_pending)
                                        updated_pending["expectedSha256"] = sha256
                                        updated_pending["bytes"] = byte_size
                                        try:
                                            self._publish_pending_record(
                                                resolved_op_id,
                                                updated_pending,
                                                exclusive=False,
                                                expected_existing_identity=prior_pending_id,
                                            )
                                            owned_pending_id = self._written_pending_identities.pop(
                                                resolved_op_id, None
                                            )
                                        except (FileExistsError, FileNotFoundError) as exc:
                                            raise LibraryObjectConflictError(
                                                f"op_id {resolved_op_id} pending record changed concurrently during managed retry"
                                            ) from exc
                            except (OSError, ValueError):
                                identity_mismatch = True
                        if identity_mismatch:
                            self._quarantine_op_artifacts(resolved_op_id, "unverified_retry")
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} has an incomplete operation whose source identity does not match"
                            )

                if not reuse_existing_staging:
                    pending_payload: dict[str, Any] = {
                        "protocol": 1,
                        "opId": resolved_op_id,
                        "ownership": "managed",
                        "via": via,
                        "sourcePath": str(src),
                        "sourceName": effective_source_name,
                        "sourceFileId": source_file_id,
                        "sourceSize": source_size,
                        "sourceMtimeNs": source_mtime_ns,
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
                    if normalized_expected_source_sha256 is not None:
                        pending_payload["expectedSha256"] = normalized_expected_source_sha256
                    if frozen_expected_sha is None:
                        if prior_pending_id is None:
                            # R13 P1-2: First publish MUST be atomically exclusive (link + unlink),
                            # never silently replacing a concurrently published pending/<op_id>.json.
                            try:
                                self._publish_pending_record(resolved_op_id, pending_payload, exclusive=True)
                                owned_pending_id = self._written_pending_identities.pop(resolved_op_id, None)
                            except FileExistsError:
                                race_exists, race_pending, race_pending_id = self._read_pending_record_with_identity(
                                    resolved_op_id
                                )
                                if not race_exists:
                                    existing_race = self.get_delivery(resolved_op_id)
                                    if existing_race is not None:
                                        src_sha_race, _ = _hash_open_fd(src_fd)
                                        post_src_race_st = os.fstat(src_fd)
                                        if (
                                            (post_src_race_st.st_dev, post_src_race_st.st_ino) != (src_st.st_dev, src_st.st_ino)
                                            or post_src_race_st.st_size != src_st.st_size
                                            or post_src_race_st.st_mtime_ns != src_st.st_mtime_ns
                                        ):
                                            raise LibraryObjectConflictError(
                                                f"op_id {resolved_op_id} managed source handle changed during race retry verification"
                                            )
                                        self._assert_path_lstat_matches_stat(
                                            src,
                                            post_src_race_st,
                                            resolved_op_id,
                                            "managed source post-read race retry verification",
                                        )
                                        return self._verify_idempotent_delivery(
                                            existing_race,
                                            ownership="managed",
                                            via=via,
                                            fmt=fmt,
                                            sha256=src_sha_race,
                                            explicit_work_id=explicit_work_id,
                                        )
                                    raise LibraryObjectConflictError(
                                        f"op_id {resolved_op_id} pending record changed concurrently during publish"
                                    ) from None
                                _validate_managed_race_pending(race_pending)
                                pending_payload["workId"] = resolved_work_id
                                try:
                                    self._publish_pending_record(
                                        resolved_op_id,
                                        pending_payload,
                                        exclusive=False,
                                        expected_existing_identity=race_pending_id,
                                    )
                                    owned_pending_id = self._written_pending_identities.pop(resolved_op_id, None)
                                except (FileExistsError, FileNotFoundError) as exc:
                                    raise LibraryObjectConflictError(
                                        f"op_id {resolved_op_id} pending record changed concurrently during rewrite"
                                    ) from exc
                        else:
                            try:
                                self._publish_pending_record(
                                    resolved_op_id,
                                    pending_payload,
                                    exclusive=False,
                                    expected_existing_identity=prior_pending_id,
                                )
                                owned_pending_id = self._written_pending_identities.pop(resolved_op_id, None)
                            except (FileExistsError, FileNotFoundError) as exc:
                                raise LibraryObjectConflictError(
                                    f"op_id {resolved_op_id} pending record changed concurrently during managed retry"
                                ) from exc

                    candidate_name = f".stage-{resolved_op_id}.{uuid.uuid4().hex[:8]}.tmp"
                    try:
                        sha256, byte_size = _stream_copy_fd_and_hash(
                            src_fd,
                            self.staging_dir,
                            candidate_name,
                            root=self.root,
                            dest_identity=staging_dir_id,
                        )
                        if normalized_expected_source_sha256 is not None:
                            post_copy_st = os.fstat(src_fd)
                            if (
                                sha256 != normalized_expected_source_sha256
                                or (post_copy_st.st_dev, post_copy_st.st_ino) != (src_st.st_dev, src_st.st_ino)
                            ):
                                if prior_pending_id is None and owned_pending_id is not None:
                                    try:
                                        self._remove_pending_record(
                                            resolved_op_id,
                                            expected_file_identity=owned_pending_id,
                                        )
                                    except Exception:
                                        pass
                                raise LibrarySourceReplacedError(
                                    f"op_id {resolved_op_id} source file content changed during staging "
                                    f"(expected {normalized_expected_source_sha256[:12]}, got {sha256[:12]})"
                                )
                        # P0-2: If this op_id already had a frozen digest A (re-staging after missing staging),
                        # verify the copied candidate matches A byte-for-byte BEFORE publishing or touching pending!
                        if frozen_expected_sha is not None:
                            if sha256 != frozen_expected_sha or (
                                frozen_expected_bytes is not None and byte_size != frozen_expected_bytes
                            ):
                                raise LibraryObjectConflictError(
                                    f"op_id {resolved_op_id} source content changed during re-staging "
                                    f"(expected {frozen_expected_sha[:12]}, got {sha256[:12]})"
                                )
                        safe_replace_in_dirs(
                            self.staging_dir,
                            candidate_name,
                            self.staging_dir,
                            staging_tmp.name,
                            root=self.root,
                            src_identity=staging_dir_id,
                            dst_identity=staging_dir_id,
                        )
                    except Exception:
                        safe_unlink_in_dir(
                            self.staging_dir,
                            candidate_name,
                            root=self.root,
                            expected_identity=staging_dir_id,
                            missing_ok=True,
                        )
                        raise
                    pending_payload["expectedSha256"] = sha256
                    pending_payload["bytes"] = byte_size
                    target_existing_id = owned_pending_id if owned_pending_id is not None else prior_pending_id
                    if target_existing_id is None:
                        try:
                            self._publish_pending_record(resolved_op_id, pending_payload, exclusive=True)
                            owned_pending_id = self._written_pending_identities.pop(resolved_op_id, None)
                        except FileExistsError:
                            race_exists, race_pending, race_pending_id = self._read_pending_record_with_identity(
                                resolved_op_id
                            )
                            if not race_exists:
                                raise LibraryObjectConflictError(
                                    f"op_id {resolved_op_id} pending record changed concurrently during publish"
                                ) from None
                            _validate_managed_race_pending(race_pending, cand_sha=sha256, cand_size=byte_size)
                            pending_payload["workId"] = resolved_work_id
                            try:
                                self._publish_pending_record(
                                    resolved_op_id,
                                    pending_payload,
                                    exclusive=False,
                                    expected_existing_identity=race_pending_id,
                                )
                                owned_pending_id = self._written_pending_identities.pop(resolved_op_id, None)
                            except (FileExistsError, FileNotFoundError) as exc:
                                raise LibraryObjectConflictError(
                                    f"op_id {resolved_op_id} pending record changed concurrently during rewrite"
                                ) from exc
                    else:
                        try:
                            self._publish_pending_record(
                                resolved_op_id,
                                pending_payload,
                                exclusive=False,
                                expected_existing_identity=target_existing_id,
                            )
                            owned_pending_id = self._written_pending_identities.pop(resolved_op_id, None)
                        except (FileExistsError, FileNotFoundError) as exc:
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} pending record changed concurrently before staging commit"
                            ) from exc
            finally:
                os.close(src_fd)

        # Idempotent check after hashing (covers recovery path too)
        existing_after = self.get_delivery(resolved_op_id)
        if existing_after is not None:
            pending_exists, prior_pending, verified_pending_id = self._read_pending_record_with_identity(resolved_op_id)
            if pending_exists:
                if not isinstance(prior_pending, dict):
                    self._quarantine_op_artifacts(resolved_op_id, "corrupt_retry")
                    raise LibraryObjectConflictError(
                        f"op_id {resolved_op_id} has a corrupted pending intent; preserved in quarantine"
                    )
                self._assert_pending_consistent_with_committed(existing_after, prior_pending)
            verified = self._verify_idempotent_delivery(
                existing_after,
                ownership="managed",
                via=via,
                fmt=fmt,
                sha256=sha256,
                explicit_work_id=explicit_work_id,
            )
            self._remove_staging_file(resolved_op_id)
            if verified_pending_id is not None:
                self._remove_pending_record(
                    resolved_op_id,
                    expected_file_identity=verified_pending_id,
                )
            return verified

        relpath = _canonical_object_relpath(sha256, ext)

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

        # 3) & 4) Probe existing object & reserve publishing slot (with P1-1 wait/recheck for concurrent publishing)
        reserve_deadline = time.monotonic() + max(0.0, wait_for_publishing_s)
        existing_obj_verified = False
        existing_obj_relpath: str | None = None
        existing_obj_stat: os.stat_result | None = None
        need_publish = False
        deduplicated = False
        canonical_relpath = relpath
        heal_corrupted = False
        old_corrupted_relpath: str | None = None

        while True:
            existing_obj_verified = False
            existing_obj_relpath = None
            existing_obj_stat = None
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

            def _reserve(conn: sqlite3.Connection) -> tuple[str, str, bool, str | None]:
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
                            return "dedup", str(row["relpath"]), False, None
                        prev_relpath = str(row["relpath"])
                        # Ready row existed but disk file was missing or corrupted -> reclaim & heal
                        conn.execute(
                            """
                            UPDATE object
                            SET state = 'publishing', owner_op_id = ?, relpath = ?, bytes = ?, updated_at = ?
                            WHERE sha256 = ? AND state = 'ready'
                            """,
                            (resolved_op_id, relpath, byte_size, _utc_now_iso(), sha256),
                        )
                        return "publish", relpath, True, prev_relpath
                    if row["state"] == "publishing":
                        if row["owner_op_id"] == resolved_op_id:
                            return "publish", str(row["relpath"]), True, None
                        if row["owner_op_id"] is None:
                            prev_relpath = str(row["relpath"])
                            # Unowned healing slot -> claim it
                            conn.execute(
                                """
                                UPDATE object
                                SET owner_op_id = ?, relpath = ?, bytes = ?, updated_at = ?
                                WHERE sha256 = ? AND state = 'publishing' AND owner_op_id IS NULL
                                """,
                                (resolved_op_id, relpath, byte_size, _utc_now_iso(), sha256),
                            )
                            return "publish", relpath, True, prev_relpath
                        return "busy", str(row["relpath"]), False, None

                conn.execute(
                    """
                    INSERT INTO object(sha256, relpath, bytes, state, owner_op_id, created_at, updated_at)
                    VALUES (?, ?, ?, 'publishing', ?, ?, ?)
                    """,
                    (sha256, relpath, byte_size, resolved_op_id, now, now),
                )
                return "publish", relpath, False, None

            action, canonical_relpath, heal_corrupted, old_corrupted_relpath = self._run_write_tx(_reserve)
            if action == "dedup":
                need_publish = False
                deduplicated = True
                break
            if action == "publish":
                need_publish = True
                deduplicated = False
                break
            # action == "busy": another writer is currently publishing the same sha256
            remaining_wait = reserve_deadline - time.monotonic()
            if remaining_wait > 0:
                time.sleep(min(0.05, remaining_wait))
                continue
            raise LibraryTransientConflictError(
                f"Object {sha256} is being published by another operation"
            )

        canonical_obj_path = self.root / canonical_relpath

        # 5) Publish staging file to canonical objects/<2>/<sha256>.<ext> OUTSIDE tx
        if need_publish:
            if (
                heal_corrupted
                and old_corrupted_relpath
                and old_corrupted_relpath != canonical_relpath
            ):
                old_corrupted_path = self.root / old_corrupted_relpath
                if old_corrupted_path.is_file():
                    self._quarantine_file(old_corrupted_path, f"corrupt_object_{sha256[:12]}")
            if staging_tmp.is_file():
                self._publish_staging_to_canonical(
                    staging_tmp,
                    canonical_obj_path,
                    sha256,
                    byte_size,
                    heal_corrupted=heal_corrupted,
                )
            else:
                ok, _ = self._verify_existing_object_on_disk(canonical_relpath, sha256, byte_size)
                if not ok:
                    raise LibraryError(f"Staging file missing during publish for {resolved_op_id}")
        else:
            self._remove_staging_file(resolved_op_id)

        # 6) Verify actual published bytes & stat on disk OUTSIDE tx before marking object ready!
        if deduplicated and existing_obj_stat is not None:
            st = existing_obj_stat
        else:
            ok_published, verified_st = self._verify_existing_object_on_disk(
                canonical_relpath,
                sha256,
                byte_size,
            )
            if not ok_published or verified_st is None:
                if canonical_obj_path.is_file():
                    self._quarantine_file(canonical_obj_path, f"tampered_publish_{sha256[:12]}")
                raise LibraryObjectConflictError(
                    f"Published canonical object failed final byte verification for {resolved_op_id}"
                )
            st = verified_st
        file_id_str = f"{st.st_dev}:{st.st_ino}"

        asset_id = str(uuid.uuid4())
        location_id = str(uuid.uuid4())

        # 7) Short tx: conditional state check/transition + relational graph commit
        canonical_parent_id = self._verify_dir(canonical_obj_path.parent, create=False)

        def _commit(conn: sqlite3.Connection) -> DeliveryRecordResult:
            commit_ts = _utc_now_iso()
            # P0-2: Re-verify final directory entry identity inside write lock right before ready transition!
            try:
                final_dir_st = safe_lstat_in_dir(
                    canonical_obj_path.parent,
                    canonical_obj_path.name,
                    root=self.root,
                    expected_identity=canonical_parent_id,
                )
            except (OSError, ValueError) as exc:
                raise LibraryObjectConflictError(
                    f"Canonical object missing or boundary violated before commit for {resolved_op_id}"
                ) from exc
            if (
                final_dir_st.st_dev != st.st_dev
                or final_dir_st.st_ino != st.st_ino
                or final_dir_st.st_size != st.st_size
                or final_dir_st.st_mtime_ns != st.st_mtime_ns
            ):
                raise LibraryObjectConflictError(
                    f"Published canonical object identity changed before commit for {resolved_op_id}"
                )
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
                if heal_corrupted:
                    # P1-1: Update ALL prior managed locations for this sha256 (even if extension changed!)
                    conn.execute(
                        """
                        UPDATE location
                        SET path = ?, file_id = ?, size = ?, mtime = ?, updated_at = ?
                        WHERE ownership = 'managed' AND state = 'active' AND sha256 = ?
                        """,
                        (final_relpath, file_id_str, byte_size, st.st_mtime, commit_ts, sha256),
                    )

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
        if owned_pending_id is not None:
            self._remove_pending_record(
                resolved_op_id,
                expected_file_identity=owned_pending_id,
            )
        self._remove_staging_file(resolved_op_id)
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
        explicit_work_id = self._validate_optional_uuid(work_id, "work_id")
        resolved_work_id = explicit_work_id or str(uuid.uuid4())
        validated_expected = (
            validate_sha256(expected_sha256, field_name="expected_sha256")
            if expected_sha256
            else None
        )
        if _already_claimed:
            self._assert_write_permitted()
            return self._record_external_delivery_claimed(
                external_path,
                resolved_op_id=resolved_op_id,
                resolved_work_id=resolved_work_id,
                explicit_work_id=explicit_work_id,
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
            # P1-4: Verify write permission INSIDE the operation lock before writing any pending files!
            self._assert_write_permitted()
            return self._record_external_delivery_claimed(
                external_path,
                resolved_op_id=resolved_op_id,
                resolved_work_id=resolved_work_id,
                explicit_work_id=explicit_work_id,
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

    def _capture_immutable_external_snapshot(
        self,
        src_fd: int,
        src_st: os.stat_result,
        op_id: str,
        *,
        max_bytes: int | None = _MAX_EXTERNAL_HASH_BYTES,
    ) -> tuple[Any, str, int, str | None, tuple[int, int] | None]:
        """Stream-read an open external fd ONCE into an immutable snapshot while hashing.

        Files <= 16 MiB are buffered in memory (BytesIO); larger files (16..256 MiB, or > 256 MiB
        when *max_bytes* is None for frozen-digest verification) are streamed in constant 1 MiB
        chunks into a private 0600 temporary file inside the verified 0700 staging directory.
        Metadata extraction and thumbnail decoding read strictly from this immutable snapshot,
        making A->B->A tampering impossible.
        """
        os.lseek(src_fd, 0, os.SEEK_SET)
        hasher = hashlib.sha256()
        total = 0
        if src_st.st_size <= _EXTERNAL_IN_MEMORY_SNAPSHOT_BYTES:
            buf = bytearray()
            while True:
                chunk = os.read(src_fd, _COPY_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    raise LibraryObjectConflictError(
                        f"op_id {op_id} external file grew past snapshot limit during read"
                    )
                hasher.update(chunk)
                buf.extend(chunk)
            os.lseek(src_fd, 0, os.SEEK_SET)
            after_st = os.fstat(src_fd)
            if (
                (after_st.st_dev, after_st.st_ino) != (src_st.st_dev, src_st.st_ino)
                or after_st.st_size != src_st.st_size
                or after_st.st_size != total
                or after_st.st_mtime_ns != src_st.st_mtime_ns
            ):
                raise LibraryObjectConflictError(
                    f"op_id {op_id} external file changed on open handle during snapshot read"
                )
            return io.BytesIO(bytes(buf)), hasher.hexdigest(), total, None, None

        staging_dir_id = self._verify_dir(self.staging_dir)
        snap_name = f".extsnap-{op_id}.{uuid.uuid4().hex}.tmp"
        snap_fd = safe_open_in_dir(
            self.staging_dir,
            snap_name,
            os.O_RDWR | os.O_CREAT | os.O_EXCL,
            0o600,
            root=self.root,
            expected_identity=staging_dir_id,
        )
        snap_fh: Any = None
        try:
            snap_fh = os.fdopen(snap_fd, "w+b", closefd=True)
            snap_fd = -1
            while True:
                chunk = os.read(src_fd, _COPY_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    raise LibraryObjectConflictError(
                        f"op_id {op_id} external file grew past snapshot limit during read"
                    )
                hasher.update(chunk)
                snap_fh.write(chunk)
            snap_fh.flush()
            snap_fh.seek(0)
            os.lseek(src_fd, 0, os.SEEK_SET)
            after_st = os.fstat(src_fd)
            if (
                (after_st.st_dev, after_st.st_ino) != (src_st.st_dev, src_st.st_ino)
                or after_st.st_size != src_st.st_size
                or after_st.st_size != total
                or after_st.st_mtime_ns != src_st.st_mtime_ns
            ):
                raise LibraryObjectConflictError(
                    f"op_id {op_id} external file changed on open handle during snapshot read"
                )
            return snap_fh, hasher.hexdigest(), total, snap_name, staging_dir_id
        except Exception:
            if snap_fh is not None:
                try:
                    snap_fh.close()
                except OSError:
                    pass
            elif snap_fd >= 0:
                os.close(snap_fd)
            try:
                safe_unlink_in_dir(
                    self.staging_dir,
                    snap_name,
                    root=self.root,
                    expected_identity=staging_dir_id,
                    missing_ok=True,
                )
            except (OSError, ValueError):
                pass
            raise

    def _record_external_delivery_claimed(
        self,
        external_path: str | os.PathLike[str],
        *,
        resolved_op_id: str,
        resolved_work_id: str,
        explicit_work_id: str | None,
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

        # R16 P2: If this opId already has a committed delivery or an existing pending record,
        # an unreadable (000 / PermissionError) or missing (FileNotFoundError) source file is an
        # unverifiable conflict (HTTP 409 library_object_conflict) that MUST preserve pending/<opId>.json.
        existing_pre = self.get_delivery(resolved_op_id)
        pending_pre_exists, _, _ = self._read_pending_record_with_identity(resolved_op_id)
        has_existing_or_pending = (existing_pre is not None) or pending_pre_exists

        try:
            resolved = target.resolve()
        except OSError as exc:
            if has_existing_or_pending:
                raise LibraryObjectConflictError(
                    f"op_id {resolved_op_id} external source path is inaccessible for verification: {exc}"
                ) from exc
            raise

        if is_path_inside_root(resolved, self.root):
            raise LibraryBoundaryError(
                "Refusing to register a path inside the managed library root as an external file"
            )
        for forbidden in self._forbidden_roots:
            if forbidden and is_path_inside_root(resolved, forbidden):
                raise LibraryBoundaryError(
                    f"Refusing to register transient workspace path as an external file: {resolved}"
                )

        if not resolved.is_file():
            if has_existing_or_pending:
                raise LibraryObjectConflictError(
                    f"op_id {resolved_op_id} external source file is missing or not a regular file for verification"
                )
            raise FileNotFoundError(f"External file not found: {external_path}")

        fmt, _ext = _normalize_format(resolved, format_hint)
        asset_kind = _infer_asset_kind(fmt, kind)
        now = _utc_now_iso()

        # P1-8 / R10 P1-1 & P1-2: Single-handle open + immutable snapshot for <= 256 MiB +
        # post-read & pre-commit handle/path re-verification.
        # When expected_sha256 is provided on >256 MiB files, stream-verify in constant 1 MiB chunks.
        hash_limit = None if validated_expected else _MAX_EXTERNAL_HASH_BYTES
        try:
            ext_fd, ext_st = open_verified_regular_file(resolved)
        except (FileNotFoundError, PermissionError, IsADirectoryError, OSError, ValueError) as exc:
            if has_existing_or_pending:
                raise LibraryObjectConflictError(
                    f"op_id {resolved_op_id} external source file is unreadable or unverifiable: {exc}"
                ) from exc
            raise
        file_id_str = f"{ext_st.st_dev}:{ext_st.st_ino}"
        mtime = ext_st.st_mtime
        with os.fdopen(ext_fd, "rb", closefd=True) as ext_fh:
            existing = self.get_delivery(resolved_op_id)
            if existing is not None:
                # R8 P1-1 & R11 P1-3 & R12 P1-1: If the committed record already has a frozen sha256,
                # NEVER skip comparison on retry, ALWAYS reject an explicit expected_sha256 that
                # conflicts with either the committed digest or the current file bytes (HTTP 409),
                # and ALWAYS verify any coexisting pending record matches the committed delivery
                # BEFORE cleaning pending (preserving conflicting pending on 409).
                if validated_expected and existing.sha256 and existing.sha256.lower() != validated_expected:
                    raise LibraryObjectConflictError(
                        f"op_id {resolved_op_id} is already bound to a different content digest"
                    )
                pending_exists, prior_pending, verified_pending_id = self._read_pending_record_with_identity(
                    resolved_op_id
                )
                if pending_exists:
                    if not isinstance(prior_pending, dict):
                        self._quarantine_op_artifacts(resolved_op_id, "corrupt_retry")
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} already has a corrupted pending record; preserved in quarantine"
                        )
                    self._assert_pending_consistent_with_committed(
                        existing,
                        prior_pending,
                        ext_fh=ext_fh,
                        ext_st=ext_st,
                    )
                existing_hash_limit = None if (validated_expected or existing.sha256) else _MAX_EXTERNAL_HASH_BYTES
                hash_res = _hash_open_fd(ext_fh.fileno(), max_bytes=existing_hash_limit)
                sha256, byte_size = hash_res
                pass_head_sha256 = getattr(hash_res, "head_sha256", None)
                pass_head_sample_bytes = getattr(hash_res, "head_sample_bytes", None)
                # R16 P1-1: Bind post-read fstat(ext_fh) to post-read lstat(resolved) on every retry.
                post_ext_st = os.fstat(ext_fh.fileno())
                if (
                    (post_ext_st.st_dev, post_ext_st.st_ino) != (ext_st.st_dev, ext_st.st_ino)
                    or post_ext_st.st_size != ext_st.st_size
                    or post_ext_st.st_mtime_ns != ext_st.st_mtime_ns
                ):
                    raise LibraryObjectConflictError(
                        f"op_id {resolved_op_id} external source handle changed during retry verification"
                    )
                self._assert_path_lstat_matches_stat(
                    resolved,
                    post_ext_st,
                    resolved_op_id,
                    "external source post-read retry verification",
                )
                if not existing.sha256:
                    committed_identity = self._extract_committed_source_identity(existing)
                    if committed_identity is None:
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} committed digestless delivery lacks valid consistent sourceIdentity evidence"
                        )
                    disk_identity = self._extract_valid_source_identity(
                        self._capture_external_source_identity_fd(ext_fh.fileno(), post_ext_st)
                    )
                    post_id_st = os.fstat(ext_fh.fileno())
                    if (
                        (post_id_st.st_dev, post_id_st.st_ino) != (ext_st.st_dev, ext_st.st_ino)
                        or post_id_st.st_size != ext_st.st_size
                        or post_id_st.st_mtime_ns != ext_st.st_mtime_ns
                    ):
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} external source handle changed during digestless retry verification"
                        )
                    self._assert_path_lstat_matches_stat(
                        resolved,
                        post_id_st,
                        resolved_op_id,
                        "external source post-read digestless retry verification",
                    )
                    if disk_identity is None or not self._source_identities_match(
                        disk_identity, committed_identity
                    ):
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} external source conflicts with committed digestless delivery evidence"
                        )
                if validated_expected and (sha256 is None or sha256.lower() != validated_expected):
                    raise LibraryObjectConflictError(
                        "External file SHA-256 does not match expected digest"
                    )
                verified = self._verify_idempotent_delivery(
                    existing,
                    ownership="external",
                    via=via,
                    fmt=fmt,
                    sha256=sha256,
                    explicit_work_id=explicit_work_id,
                )
                # R12 P1-2 & R13 P1-1: Never blindly unlink pending/<op_id>.json by filename!
                # Re-check after hashing so any concurrently published or digestless pending record
                # is verified against the SAME single-pass head_sha256 AND current on-disk digest A
                # (returning 409 & preserving it on conflict), and only unlink the exact verified
                # (dev, ino) file identity.
                post_exists, post_pending, post_pending_id = self._read_pending_record_with_identity(
                    resolved_op_id
                )
                if post_exists:
                    if not isinstance(post_pending, dict):
                        self._quarantine_op_artifacts(resolved_op_id, "corrupt_retry")
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} already has a corrupted pending record; preserved in quarantine"
                        )
                    if post_pending_id != verified_pending_id or post_pending.get("expectedSha256") is None:
                        self._assert_pending_consistent_with_committed(
                            existing,
                            post_pending,
                            ext_fh=ext_fh,
                            ext_st=ext_st,
                            observed_head_sha256=pass_head_sha256,
                            observed_head_sample_bytes=pass_head_sample_bytes,
                            verify_current_disk_digest=True,
                        )
                        verified_pending_id = post_pending_id
                    if verified_pending_id is not None:
                        self._remove_pending_record(
                            resolved_op_id,
                            expected_file_identity=verified_pending_id,
                        )
                return verified

            snapshot_fh: Any = None
            snapshot_name: str | None = None
            snapshot_dir_id: tuple[int, int] | None = None
            try:
                if ext_st.st_size <= _MAX_EXTERNAL_HASH_BYTES or validated_expected is not None:
                    # R11 P1-2: Any <=256 MiB file OR any >256 MiB file with a frozen expected_sha256
                    # is streamed ONCE into an immutable snapshot while hashing so metadata extraction
                    # strictly reads the exact verified byte sequence (preventing A->B->A mismatch).
                    (
                        snapshot_fh,
                        sha256,
                        byte_size,
                        snapshot_name,
                        snapshot_dir_id,
                    ) = self._capture_immutable_external_snapshot(
                        ext_fh.fileno(),
                        ext_st,
                        resolved_op_id,
                        max_bytes=None if validated_expected is not None else _MAX_EXTERNAL_HASH_BYTES,
                    )
                else:
                    sha256, byte_size = _hash_open_fd(ext_fh.fileno(), max_bytes=hash_limit)

                if validated_expected:
                    if sha256 is None or validated_expected != sha256.lower():
                        raise LibraryObjectConflictError(
                            "External file SHA-256 does not match expected digest"
                        )

                # P0-2: Unified full-field intent & reservation conflict check (NEVER let external hijack managed opId!)
                prior_reserved_sha = self._find_reserved_object_for_op(resolved_op_id)
                if prior_reserved_sha is not None:
                    raise LibraryObjectConflictError(
                        f"op_id {resolved_op_id} already has an active managed publishing reservation"
                    )
                preserved_source_identity: dict[str, Any] | None = None
                pending_exists, prior_pending, prior_pending_id = self._read_pending_record_with_identity(
                    resolved_op_id
                )

                def _validate_prior_external_pending(cand_pending: Any) -> dict[str, Any] | None:
                    nonlocal resolved_work_id, snapshot_fh, sha256, byte_size, snapshot_name, snapshot_dir_id
                    if not isinstance(cand_pending, dict):
                        self._quarantine_op_artifacts(resolved_op_id, "corrupt_retry")
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} already has a corrupted pending record; preserved in quarantine"
                        )
                    prior_ownership = cand_pending.get("ownership")
                    if prior_ownership is not None and str(prior_ownership) != "external":
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} already has an incomplete operation with different ownership ({prior_ownership})"
                        )
                    prior_via = cand_pending.get("via")
                    if prior_via is not None and str(prior_via) != via:
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} already has an incomplete operation with different via ({prior_via})"
                        )
                    prior_fmt = cand_pending.get("format")
                    if prior_fmt is not None and str(prior_fmt).lower() != fmt.lower():
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} already has an incomplete operation with different format ({prior_fmt})"
                        )
                    prior_work_id = cand_pending.get("workId")
                    if isinstance(prior_work_id, str) and prior_work_id.strip():
                        if explicit_work_id and explicit_work_id.lower() != prior_work_id.strip().lower():
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} already has an incomplete operation bound to workId {prior_work_id}"
                            )
                        if not explicit_work_id:
                            resolved_work_id = prior_work_id.strip().lower()
                    prior_source_path = cand_pending.get("sourcePath")
                    if isinstance(prior_source_path, str) and prior_source_path.strip():
                        try:
                            p_pending = Path(prior_source_path).expanduser().resolve()
                        except OSError:
                            p_pending = Path(os.path.normpath(os.path.abspath(prior_source_path)))
                        if p_pending != resolved:
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} already has a pending external record for a different sourcePath"
                            )
                    prior_bytes = cand_pending.get("bytes")
                    if (
                        isinstance(prior_bytes, int)
                        and not isinstance(prior_bytes, bool)
                        and prior_bytes >= 0
                        and prior_bytes != byte_size
                    ):
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} already has a pending external record with different bytes"
                        )
                    prior_sha_raw = cand_pending.get("expectedSha256")
                    if isinstance(prior_sha_raw, str) and prior_sha_raw.strip():
                        try:
                            prior_sha = validate_sha256(prior_sha_raw)
                        except ValueError as exc:
                            self._quarantine_op_artifacts(resolved_op_id, "bad_sha_retry")
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} has an invalid pending digest; preserved in quarantine"
                            ) from exc
                        if validated_expected and validated_expected != prior_sha:
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} already has a pending external record for different content bytes"
                            )
                        if snapshot_fh is None:
                            # R11 P1-2: Pending record froze expectedSha256 on a >256 MiB file where
                            # this retry omitted expected_sha256 — stream into an immutable snapshot
                            # once so verification and metadata extraction share identical bytes.
                            (
                                snapshot_fh,
                                sha256,
                                byte_size,
                                snapshot_name,
                                snapshot_dir_id,
                            ) = self._capture_immutable_external_snapshot(
                                ext_fh.fileno(),
                                ext_st,
                                resolved_op_id,
                                max_bytes=None,
                            )
                        if sha256 is None or sha256.lower() != prior_sha:
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} already has a pending external record for different content bytes"
                            )
                    # R10 P1-2 & R17 P1-2: Independently verify & preserve sourceIdentity whenever
                    # present in prior_pending, regardless of whether expectedSha256 has already
                    # been persisted. If prior_pending contains a partial sourceIdentity (e.g.
                    # missing headSha256/headSampleBytes), verify all provided fields against the
                    # open handle, then return None so the caller re-captures a complete 6-field
                    # identity from the verified handle before persisting.
                    prior_source_identity = cand_pending.get("sourceIdentity")
                    if prior_source_identity is not None and not isinstance(prior_source_identity, dict):
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} pending sourceIdentity has invalid format"
                        )
                    if isinstance(prior_source_identity, dict):
                        if not self._verify_external_source_identity_fd(
                            ext_fh.fileno(),
                            ext_st,
                            prior_source_identity,
                        ):
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} external source identity does not match pending intent"
                            )
                        post_prior_st = os.fstat(ext_fh.fileno())
                        if (
                            (post_prior_st.st_dev, post_prior_st.st_ino) != (ext_st.st_dev, ext_st.st_ino)
                            or post_prior_st.st_size != ext_st.st_size
                            or post_prior_st.st_mtime_ns != ext_st.st_mtime_ns
                        ):
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} external source handle changed during prior pending identity verification"
                            )
                        self._assert_path_lstat_matches_stat(
                            resolved,
                            post_prior_st,
                            resolved_op_id,
                            "external source post-read prior pending verification",
                        )
                        if snapshot_fh is not None:
                            exp_head_sha = prior_source_identity.get("headSha256")
                            if isinstance(exp_head_sha, str) and exp_head_sha:
                                sample_bytes = prior_source_identity.get("headSampleBytes")
                                sample_len = (
                                    int(sample_bytes)
                                    if isinstance(sample_bytes, int)
                                    and not isinstance(sample_bytes, bool)
                                    and sample_bytes >= 0
                                    else min(byte_size, 64 * 1024)
                                )
                                snapshot_fh.seek(0)
                                snap_head = snapshot_fh.read(sample_len)
                                snapshot_fh.seek(0)
                                if (
                                    len(snap_head) != sample_len
                                    or hashlib.sha256(snap_head).hexdigest().lower() != exp_head_sha.lower()
                                ):
                                    raise LibraryObjectConflictError(
                                        f"op_id {resolved_op_id} external snapshot head does not match pending intent"
                                    )
                        valid_prior_identity = self._extract_valid_source_identity(prior_source_identity)
                        if valid_prior_identity is not None:
                            return dict(prior_source_identity)
                        return None
                    return None

                had_prior_source_identity = False
                if pending_exists:
                    preserved_source_identity = _validate_prior_external_pending(prior_pending)
                    had_prior_source_identity = isinstance(prior_pending, dict) and isinstance(
                        prior_pending.get("sourceIdentity"), dict
                    )

                merged_pending_meta = self._merge_external_pending_metadata(
                    prior_pending if pending_exists and isinstance(prior_pending, dict) else None,
                    title=title,
                    mode=mode,
                    task_id=task_id,
                    project_id=project_id,
                    revision_id=revision_id,
                    base_revision_id=base_revision_id,
                    dirty_draft=dirty_draft,
                    summary=summary,
                    now=now,
                )

                effective_expected_sha = validated_expected or sha256
                effective_source_identity: dict[str, Any] | None = None
                if preserved_source_identity is not None:
                    effective_source_identity = preserved_source_identity
                elif effective_expected_sha is None or had_prior_source_identity:
                    effective_source_identity = self._capture_verified_source_identity_fd(
                        ext_fh,
                        ext_st,
                        resolved,
                        resolved_op_id,
                        "external source post-read identity capture",
                    )

                pending_record_payload: dict[str, Any] = {
                    "protocol": 1,
                    "opId": resolved_op_id,
                    "ownership": "external",
                    "via": via,
                    "sourcePath": str(resolved),
                    "expectedSha256": effective_expected_sha,
                    "bytes": byte_size,
                    "sourceFileId": file_id_str,
                    "format": fmt,
                    "kind": asset_kind,
                    "title": merged_pending_meta["title"] or resolved.stem,
                    "mode": merged_pending_meta["mode"] or "",
                    "workId": resolved_work_id,
                    "taskId": merged_pending_meta["task_id"],
                    "projectId": merged_pending_meta["project_id"],
                    "revisionId": merged_pending_meta["revision_id"],
                    "baseRevisionId": merged_pending_meta["base_revision_id"],
                    "dirtyDraft": bool(merged_pending_meta["dirty_draft"]),
                    "source": source,
                    "summary": dict(merged_pending_meta["summary"]),
                    "createdAt": merged_pending_meta["created_at"],
                }
                if effective_source_identity is not None:
                    pending_record_payload["sourceIdentity"] = effective_source_identity

                def _verify_external_handle_and_path_intact(*, rehash: bool) -> None:
                    def _assert_fd_and_path_bound(stage: str) -> os.stat_result:
                        post_fd_st = os.fstat(ext_fh.fileno())
                        if (
                            (post_fd_st.st_dev, post_fd_st.st_ino) != (ext_st.st_dev, ext_st.st_ino)
                            or post_fd_st.st_size != ext_st.st_size
                            or post_fd_st.st_mtime_ns != ext_st.st_mtime_ns
                        ):
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} external file changed on open handle before commit ({stage})"
                            )
                        try:
                            post_path_st = os.lstat(resolved)
                        except OSError as exc:
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} external path disappeared before commit ({stage}): {exc}"
                            ) from exc
                        if (
                            _stat_is_reparse_or_symlink(post_path_st)
                            or not stat.S_ISREG(post_path_st.st_mode)
                            or (post_path_st.st_dev, post_path_st.st_ino) != (ext_st.st_dev, ext_st.st_ino)
                            or post_path_st.st_size != ext_st.st_size
                            or post_path_st.st_mtime_ns != ext_st.st_mtime_ns
                        ):
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} external path was replaced before commit ({stage})"
                            )
                        return post_fd_st

                    def _check_stat_and_identity() -> None:
                        post_fd_st = _assert_fd_and_path_bound("pre-identity")
                        if effective_source_identity is not None:
                            if not self._verify_external_source_identity_fd(
                                ext_fh.fileno(),
                                post_fd_st,
                                effective_source_identity,
                            ):
                                raise LibraryObjectConflictError(
                                    f"op_id {resolved_op_id} external source identity changed before commit"
                                )
                            # R17 P1-1: Re-bind post-read fstat(fd) and lstat(resolved) AFTER os.pread
                            # completes so an atomic rename replacement right before os.pread is caught.
                            _assert_fd_and_path_bound("post-identity")

                    _check_stat_and_identity()
                    if rehash and sha256 is not None:
                        post_sha, post_size = _hash_open_fd(ext_fh.fileno(), max_bytes=None)
                        if (
                            post_sha is None
                            or post_sha.lower() != sha256.lower()
                            or post_size != byte_size
                        ):
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} external file content digest changed before commit"
                            )
                        # R10 P1-1 & R17 P1-1: Re-check open fd & target path identity AFTER full rehash
                        # (including post-read fstat/lstat after any sourceIdentity os.pread) so an
                        # atomic replacement during rehash or head sampling is never committed.
                        _check_stat_and_identity()

                if not pending_exists:
                    # R13 P1-2: First publish MUST be atomically exclusive (link + unlink),
                    # never silently replacing a concurrently published pending/<op_id>.json.
                    try:
                        self._publish_pending_record(
                            resolved_op_id,
                            pending_record_payload,
                            exclusive=True,
                        )
                        owned_pending_id = self._written_pending_identities.pop(resolved_op_id, None)
                    except FileExistsError:
                        race_exists, race_pending, race_pending_id = self._read_pending_record_with_identity(
                            resolved_op_id
                        )
                        if not race_exists:
                            existing_race = self.get_delivery(resolved_op_id)
                            if existing_race is not None:
                                _verify_external_handle_and_path_intact(rehash=False)
                                race_sha = sha256
                                if existing_race.sha256 and race_sha is None:
                                    race_sha, _ = _hash_open_fd(ext_fh.fileno(), max_bytes=None)
                                    _verify_external_handle_and_path_intact(rehash=False)
                                if not existing_race.sha256:
                                    race_committed_id = self._extract_committed_source_identity(existing_race)
                                    if race_committed_id is None:
                                        raise LibraryObjectConflictError(
                                            f"op_id {resolved_op_id} concurrently committed digestless delivery lacks valid consistent sourceIdentity evidence"
                                        )
                                    race_disk_id = self._extract_valid_source_identity(
                                        self._capture_external_source_identity_fd(ext_fh.fileno(), ext_st)
                                    )
                                    _verify_external_handle_and_path_intact(rehash=False)
                                    if race_disk_id is None or not self._source_identities_match(
                                        race_disk_id, race_committed_id
                                    ):
                                        raise LibraryObjectConflictError(
                                            f"op_id {resolved_op_id} external source conflicts with concurrently committed digestless delivery"
                                        )
                                return self._verify_idempotent_delivery(
                                    existing_race,
                                    ownership="external",
                                    via=via,
                                    fmt=fmt,
                                    sha256=race_sha,
                                    explicit_work_id=explicit_work_id,
                                )
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} pending record changed concurrently during publish"
                            ) from None
                        race_preserved_id = _validate_prior_external_pending(race_pending)
                        race_had_source_id = isinstance(race_pending, dict) and isinstance(
                            race_pending.get("sourceIdentity"), dict
                        )
                        if race_preserved_id is not None:
                            effective_source_identity = race_preserved_id
                        elif effective_source_identity is None and (
                            (validated_expected or sha256) is None or race_had_source_id
                        ):
                            effective_source_identity = self._capture_verified_source_identity_fd(
                                ext_fh,
                                ext_st,
                                resolved,
                                resolved_op_id,
                                "external source post-read race identity capture",
                            )
                        merged_pending_meta = self._merge_external_pending_metadata(
                            race_pending if isinstance(race_pending, dict) else None,
                            title=title,
                            mode=mode,
                            task_id=task_id,
                            project_id=project_id,
                            revision_id=revision_id,
                            base_revision_id=base_revision_id,
                            dirty_draft=dirty_draft,
                            summary=summary,
                            now=now,
                        )
                        pending_record_payload["workId"] = resolved_work_id
                        pending_record_payload["expectedSha256"] = validated_expected or sha256
                        pending_record_payload["bytes"] = byte_size
                        pending_record_payload["title"] = merged_pending_meta["title"] or resolved.stem
                        pending_record_payload["mode"] = merged_pending_meta["mode"] or ""
                        pending_record_payload["taskId"] = merged_pending_meta["task_id"]
                        pending_record_payload["projectId"] = merged_pending_meta["project_id"]
                        pending_record_payload["revisionId"] = merged_pending_meta["revision_id"]
                        pending_record_payload["baseRevisionId"] = merged_pending_meta["base_revision_id"]
                        pending_record_payload["dirtyDraft"] = bool(merged_pending_meta["dirty_draft"])
                        pending_record_payload["summary"] = dict(merged_pending_meta["summary"])
                        pending_record_payload["createdAt"] = merged_pending_meta["created_at"]
                        if effective_source_identity is not None:
                            pending_record_payload["sourceIdentity"] = effective_source_identity
                        # R14 P1-1 & R17 P2: Before rewriting/replacing a concurrently published pending
                        # record, re-verify the full on-disk file digest and preserve all existing
                        # title/summary/sourceIdentity fields non-destructively.
                        _verify_external_handle_and_path_intact(rehash=True)
                        try:
                            self._publish_pending_record(
                                resolved_op_id,
                                pending_record_payload,
                                exclusive=False,
                                expected_existing_identity=race_pending_id,
                            )
                            owned_pending_id = self._written_pending_identities.pop(resolved_op_id, None)
                        except (FileExistsError, FileNotFoundError) as exc:
                            raise LibraryObjectConflictError(
                                f"op_id {resolved_op_id} pending record changed concurrently during rewrite"
                            ) from exc
                else:
                    if isinstance(prior_pending, dict) and prior_pending.get("expectedSha256") is None:
                        _verify_external_handle_and_path_intact(rehash=True)
                    try:
                        self._publish_pending_record(
                            resolved_op_id,
                            pending_record_payload,
                            exclusive=False,
                            expected_existing_identity=prior_pending_id,
                        )
                        owned_pending_id = self._written_pending_identities.pop(resolved_op_id, None)
                    except (FileExistsError, FileNotFoundError) as exc:
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} pending record changed concurrently during retry rewrite"
                        ) from exc

                # Extract metadata strictly from the immutable snapshot when <= 256 MiB,
                # or from the open handle for > 256 MiB files.
                if snapshot_fh is not None:
                    snapshot_fh.seek(0)
                    extracted = extract_artifact_metadata(
                        resolved,
                        format_hint=fmt,
                        source_name=resolved.stem,
                        fileobj=snapshot_fh,
                    )
                else:
                    ext_fh.seek(0)
                    extracted = extract_artifact_metadata(
                        resolved,
                        format_hint=fmt,
                        source_name=resolved.stem,
                        fileobj=ext_fh,
                    )

                _verify_external_handle_and_path_intact(rehash=True)

                merged_summary = self._merge_summary(extracted, merged_pending_meta["summary"])
                merged_summary.pop("sourceIdentity", None)
                if effective_source_identity is not None:
                    validated_effective_identity = self._extract_valid_source_identity(effective_source_identity)
                    if validated_effective_identity is None:
                        raise LibraryObjectConflictError(
                            f"op_id {resolved_op_id} cannot persist incomplete sourceIdentity evidence"
                        )
                    merged_summary["sourceIdentity"] = validated_effective_identity
                elif sha256 is None:
                    raise LibraryObjectConflictError(
                        f"op_id {resolved_op_id} digestless external delivery requires complete sourceIdentity evidence"
                    )
                thumb_relpath = self._save_thumbnail_if_any(sha256, extracted, merged_summary)
                effective_title = (
                    merged_pending_meta["title"] or extracted.title or resolved.stem
                ).strip() or "Untitled"
                effective_mode = (merged_pending_meta["mode"] or extracted.craft_mode or "").strip()
                effective_task_id = merged_pending_meta["task_id"]
                effective_project_id = merged_pending_meta["project_id"] or extracted.project_id
                effective_dirty_draft = bool(merged_pending_meta["dirty_draft"])
                effective_revision_id = (
                    None
                    if effective_dirty_draft
                    else (merged_pending_meta["revision_id"] or extracted.revision_id)
                )
                effective_base_revision_id = merged_pending_meta["base_revision_id"]

                asset_id = str(uuid.uuid4())
                location_id = str(uuid.uuid4())
                norm_path = str(resolved)

                def _commit(conn: sqlite3.Connection) -> DeliveryRecordResult:
                    # R10 P1-1 & R11 P1-1: Final gate inside the SQLite write transaction right
                    # before commit — re-verify fstat, lstat, sourceIdentity, and full fd digest
                    # while holding the write lock so in-place tail rewrites with restored mtimeNs
                    # during lock wait are always rejected.
                    _verify_external_handle_and_path_intact(rehash=True)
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
                        task_id=effective_task_id,
                        project_id=effective_project_id,
                        revision_id=effective_revision_id,
                        base_revision_id=effective_base_revision_id,
                        dirty_draft=effective_dirty_draft,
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
            finally:
                if snapshot_fh is not None:
                    try:
                        snapshot_fh.close()
                    except OSError:
                        pass
                if snapshot_name is not None:
                    try:
                        safe_unlink_in_dir(
                            self.staging_dir,
                            snapshot_name,
                            root=self.root,
                            expected_identity=snapshot_dir_id,
                            missing_ok=True,
                        )
                    except (OSError, ValueError):
                        pass

        if owned_pending_id is not None:
            self._remove_pending_record(
                resolved_op_id,
                expected_file_identity=owned_pending_id,
            )
        self._remove_staging_file(resolved_op_id)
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

    def try_claim_delivery_dispatch(
        self,
        op_id: str,
        *,
        slicer: str,
    ) -> tuple[str, DeliveryRecordResult | None]:
        """Atomically claim external slicer launch rights for *op_id*.

        Returns ``(outcome, delivery)`` where outcome is one of:
        - ``"claimed"``: transitioned ``saved``/``launch_failed`` -> ``dispatching``; caller owns launch.
        - ``"already_dispatched"``: already ``dispatched``; must NOT launch again.
        - ``"in_progress"``: another caller already holds ``dispatching``; must NOT double-launch.
        - ``"dispatch_unknown"``: previous launch outcome was unknown; must NOT auto-relaunch.
        - ``"missing"``: no delivery exists for *op_id*.
        """
        valid_op_id = self._validate_op_id(op_id)

        def _claim(conn: sqlite3.Connection) -> str:
            row = conn.execute(
                "SELECT dispatch_state FROM delivery WHERE op_id = ?",
                (valid_op_id,),
            ).fetchone()
            if row is None:
                return "missing"
            state = str(row["dispatch_state"])
            if state == "dispatched":
                return "already_dispatched"
            if state == "dispatching":
                return "in_progress"
            if state == "dispatch_unknown":
                return "dispatch_unknown"
            cur = conn.execute(
                """
                UPDATE delivery
                SET dispatch_state = 'dispatching', slicer = ?
                WHERE op_id = ? AND dispatch_state IN ('saved', 'launch_failed', 'pending')
                """,
                (slicer, valid_op_id),
            )
            return "claimed" if cur.rowcount == 1 else "in_progress"

        outcome = self._run_write_tx(_claim)
        delivery = self.get_delivery(valid_op_id) if outcome != "missing" else None
        return outcome, delivery

    def claim_reopen_delivery(
        self,
        asset_id: str,
        *,
        op_id: str,
        slicer: str,
    ) -> tuple[str, DeliveryRecordResult]:
        """Atomically create or claim a `slicer_reopen` delivery row for *op_id*."""
        valid_asset_id = self._validate_optional_uuid(asset_id, "asset_id")
        assert valid_asset_id is not None
        valid_op_id = self._validate_op_id(op_id)
        self._assert_write_permitted()

        def _claim_or_insert(conn: sqlite3.Connection) -> str:
            existing = conn.execute(
                "SELECT asset_id, via, dispatch_state FROM delivery WHERE op_id = ?",
                (valid_op_id,),
            ).fetchone()
            if existing is not None:
                if str(existing["via"]) != "slicer_reopen":
                    raise LibraryObjectConflictError(
                        f"op_id {valid_op_id} is already bound to a different delivery via ({existing['via']})"
                    )
                if str(existing["asset_id"]) != valid_asset_id:
                    raise LibraryObjectConflictError(
                        f"op_id {valid_op_id} is already bound to a different asset ({existing['asset_id']})"
                    )
                state = str(existing["dispatch_state"])
                if state == "dispatched":
                    return "already_dispatched"
                if state == "dispatching":
                    return "in_progress"
                if state == "dispatch_unknown":
                    return "dispatch_unknown"
                cur = conn.execute(
                    """
                    UPDATE delivery
                    SET dispatch_state = 'dispatching', slicer = ?
                    WHERE op_id = ? AND dispatch_state IN ('saved', 'launch_failed', 'pending')
                    """,
                    (slicer, valid_op_id),
                )
                return "claimed" if cur.rowcount == 1 else "in_progress"

            loc_row = conn.execute(
                """
                SELECT l.id AS location_id
                FROM asset a
                JOIN location l ON l.asset_id = a.id
                JOIN object o ON o.sha256 = l.sha256
                WHERE a.id = ? AND a.state = 'ready' AND l.state = 'active'
                  AND l.ownership = 'managed' AND o.state = 'ready'
                LIMIT 1
                """,
                (valid_asset_id,),
            ).fetchone()
            if loc_row is None:
                raise FileNotFoundError(f"Ready managed asset not found: {valid_asset_id}")
            gen_row = conn.execute(
                "SELECT generation_id FROM edge WHERE asset_id = ? ORDER BY id DESC LIMIT 1",
                (valid_asset_id,),
            ).fetchone()
            conn.execute(
                """
                INSERT INTO delivery(op_id, generation_id, asset_id, location_id, via, at, slicer, dispatch_state)
                VALUES (?, ?, ?, ?, 'slicer_reopen', ?, ?, 'dispatching')
                """,
                (
                    valid_op_id,
                    str(gen_row["generation_id"]) if gen_row is not None else None,
                    valid_asset_id,
                    str(loc_row["location_id"]),
                    _utc_now_iso(),
                    slicer,
                ),
            )
            return "claimed"

        outcome = self._run_write_tx(_claim_or_insert)
        delivery = self.get_delivery(valid_op_id)
        assert delivery is not None
        return outcome, delivery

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
                    l.ownership, l.path, l.sha256, l.size, l.file_id, l.mtime,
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
                file_id=row["file_id"],
                location_size=int(row["size"]) if row["size"] is not None else None,
                location_mtime=float(row["mtime"]) if row["mtime"] is not None else None,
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
        """Create an independent, byte-verified writable working copy from a canonical original.

        Uses a single verified file descriptor from the canonical object to eliminate TOCTOU,
        verifies copied SHA-256 & byte size before returning, and forces the file suffix from
        the verified asset format (never from untrusted display_name).
        """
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
            asset_title = row["title"] or valid_asset_id
        finally:
            conn.close()

        canonical_path = self.root / relpath
        parent_id = self._verify_dir(canonical_path.parent)
        dest_dir = Path(target_dir) if target_dir is not None else Path(TEMP_DIR)
        dest_dir.mkdir(parents=True, exist_ok=True)
        if is_path_inside_root(dest_dir, self.root):
            raise LibraryBoundaryError("Slicer working copy must not be created inside library root")

        # Force suffix strictly from verified format (e.g. .3mf), never from display_name!
        forced_ext = f".{validate_safe_extension('lum' if fmt == 'lumina' else fmt)}"
        stem = _sanitize_stem(display_name or asset_title or canonical_path.stem)
        fd, copy_path_str = tempfile.mkstemp(
            prefix=f"{stem}_slicer_",
            suffix=forced_ext,
            dir=str(dest_dir),
        )
        copy_path = Path(copy_path_str)
        src_fd = -1
        try:
            src_fd, _ = open_verified_regular_file(
                canonical_path,
                root=self.root,
                parent_identity=parent_id,
            )
            hasher = hashlib.sha256()
            copied_bytes = 0
            with os.fdopen(src_fd, "rb", closefd=True) as src_fh, os.fdopen(fd, "wb", closefd=True) as dst_fh:
                src_fd = -1
                fd = -1
                while True:
                    chunk = src_fh.read(_COPY_CHUNK_BYTES)
                    if not chunk:
                        break
                    hasher.update(chunk)
                    dst_fh.write(chunk)
                    copied_bytes += len(chunk)
                dst_fh.flush()
                os.fsync(dst_fh.fileno())

            if hasher.hexdigest() != expected_sha or copied_bytes != expected_bytes:
                raise FileNotFoundError(f"Managed object missing or corrupted on disk: {relpath}")
            if verify_3mf_zip and fmt == "3mf" and not verify_3mf_archive(copy_path):
                raise LibraryBoundaryError("Managed 3MF asset failed archive integrity verification")
            os.chmod(copy_path, 0o644)
        except Exception:
            if src_fd >= 0:
                os.close(src_fd)
            if fd >= 0:
                os.close(fd)
            copy_path.unlink(missing_ok=True)
            raise
        return copy_path

    def verify_slicer_working_copy(self, asset_id: str, copy_path: str | os.PathLike[str]) -> None:
        """Re-verify a slicer working copy's exact bytes & SHA-256 right before external slicer launch."""
        valid_asset_id = self._validate_optional_uuid(asset_id, "asset_id")
        assert valid_asset_id is not None
        conn = self._connect()
        try:
            self._assert_reader_version_conn(conn)
            row = conn.execute(
                """
                SELECT l.sha256, o.bytes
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
            expected_sha = validate_sha256(str(row["sha256"]))
            expected_bytes = int(row["bytes"])
        finally:
            conn.close()

        actual_sha, actual_size, _verified_st = _hash_verified_file_bound(Path(copy_path), max_bytes=None)
        if actual_sha != expected_sha or actual_size != expected_bytes:
            raise LibraryObjectConflictError(
                f"Slicer working copy {Path(copy_path).name} changed before launch"
            )

    def reconcile_pending(
        self,
        *,
        max_items: int | None = None,
        cursor: str | None = None,
        include_housekeeping: bool = True,
    ) -> dict[str, Any]:
        """Safely recover incomplete pending deliveries without disturbing live writers.

        - Checks write version compatibility BEFORE touching any files.
        - Verifies bound directory identities (rejecting post-init symlink/junction replacement).
        - Claims each opId exclusively across processes before touching staging/pending/DB.
        - Quarantines corrupt/unrecoverable pending + staging as a pair (never deletes sole staging copy).
        - Cleans Python pending temp files ONLY under exclusive opId lock (never by age).
        - Supports cursor pagination so busy/corrupt entries never starve subsequent pending items.
        """
        # P1-4: Freeze older writers immediately before mutating or quarantining any file
        self._assert_write_permitted()

        # P0-1: Verify all managed directory identities up front; refuse immediately on replacement
        pending_dir_id = self._verify_dir(self.pending_dir)
        staging_dir_id = self._verify_dir(self.staging_dir)
        self._verify_dir(self.quarantine_dir)
        self._verify_dir(self.locks_dir)

        stats: dict[str, Any] = {
            "cleaned_temp_files": 0,
            "reconciled_deliveries": 0,
            "cleared_already_committed": 0,
            "cleared_stale_reservations": 0,
            "unrecoverable_pending": 0,
            "skipped_active": 0,
            "deferred_transient": 0,
            "has_more": False,
            "next_cursor": None,
        }

        active_ops: set[str] = set()
        all_pending_names = sorted(
            name
            for name in safe_listdir_names(
                self.pending_dir,
                root=self.root,
                expected_identity=pending_dir_id,
            )
            if name.endswith(".json") and not name.startswith(".")
        )
        if cursor is not None:
            all_pending_names = [name for name in all_pending_names if name > cursor]

        if max_items is not None:
            bounded = max(1, int(max_items))
            has_more = len(all_pending_names) > bounded
            batch_names = all_pending_names[:bounded]
            stats["has_more"] = has_more
            stats["next_cursor"] = batch_names[-1] if has_more and batch_names else None
        else:
            batch_names = all_pending_names

        # 1) Reconcile pending/<op_id>.json under per-op cross-process claim
        for pending_name in batch_names:
            pending_file = self.pending_dir / pending_name
            stem = pending_name[:-5]
            try:
                safe_lstat_in_dir(
                    self.pending_dir,
                    pending_name,
                    root=self.root,
                    expected_identity=pending_dir_id,
                )
                stem_op_id = validate_single_segment_uuid(stem, field_name="pending filename")
            except FileNotFoundError:
                continue
            except (ValueError, OSError):
                self._quarantine_file(pending_file, f"invalid_pending_{stem}")
                stats["unrecoverable_pending"] += 1
                continue

            with self._claim_op(stem_op_id, blocking=False) as claimed:
                if not claimed:
                    active_ops.add(stem_op_id)
                    stats["skipped_active"] += 1
                    continue

                try:
                    fd, pending_st = open_verified_regular_file(
                        pending_file,
                        root=self.root,
                        parent_identity=pending_dir_id,
                    )
                except FileNotFoundError:
                    continue
                except (ValueError, LibraryBoundaryError):
                    raise
                except OSError:
                    stats["deferred_transient"] += 1
                    continue

                pending_file_id = (pending_st.st_dev, pending_st.st_ino)

                try:
                    with os.fdopen(fd, "rb", closefd=True) as fh:
                        raw = json.loads(fh.read().decode("utf-8"))
                except Exception:
                    # P0-2 Race 3: Quarantine corrupt JSON + corresponding staging as a pair!
                    self._quarantine_op_artifacts(stem_op_id, "corrupt")
                    stats["unrecoverable_pending"] += 1
                    continue

                if (
                    not isinstance(raw, dict)
                    or raw.get("protocol") != 1
                    or raw.get("opId") != stem_op_id
                    or raw.get("ownership") not in {"managed", "external"}
                ):
                    self._quarantine_op_artifacts(stem_op_id, "invalid_schema")
                    stats["unrecoverable_pending"] += 1
                    continue

                op_id = stem_op_id
                staging_tmp = self._staging_path(op_id)

                try:
                    existing_committed = self.get_delivery(op_id)
                except (LibraryVersionIncompatibleError, sqlite3.OperationalError):
                    stats["deferred_transient"] += 1
                    continue

                if existing_committed is not None:
                    try:
                        self._assert_pending_consistent_with_committed(existing_committed, raw)
                    except LibraryObjectConflictError:
                        self._quarantine_op_artifacts(op_id, "committed_conflict")
                        stats["unrecoverable_pending"] += 1
                        continue
                    self._remove_pending_record(op_id, expected_file_identity=pending_file_id)
                    if self._remove_staging_file(op_id):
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
                        self._quarantine_op_artifacts(op_id, "bad_sha")
                        stats["unrecoverable_pending"] += 1
                        continue
                expected_bytes = raw.get("bytes")
                expected_bytes_int = int(expected_bytes) if isinstance(expected_bytes, int) and expected_bytes >= 0 else None

                if ownership == "managed":
                    outcome = self._reconcile_managed_pending(
                        op_id=op_id,
                        raw=raw,
                        staging_tmp=staging_tmp,
                        staging_dir_id=staging_dir_id,
                        source_path_str=source_path_str,
                        expected_sha=expected_sha,
                        expected_bytes=expected_bytes_int,
                        via=via,
                    )
                    if outcome == "recovered":
                        stats["reconciled_deliveries"] += 1
                    elif outcome == "transient":
                        stats["deferred_transient"] += 1
                    else:
                        self._quarantine_op_artifacts(op_id, "unrecoverable")
                        stats["unrecoverable_pending"] += 1
                    continue

                # External pending recovery (P1-5: sourceIdentity is verified inside record_external_delivery
                # on the exact same open file descriptor used for hashing & registration — zero TOCTOU!)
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
                    except (
                        LibraryTransientConflictError,
                        LibraryVersionIncompatibleError,
                        LibraryCacheBoundaryError,
                        sqlite3.OperationalError,
                    ):
                        stats["deferred_transient"] += 1
                        continue
                    except Exception:
                        pass

                self._quarantine_file(pending_file, f"unrecoverable_ext_{op_id}")
                stats["unrecoverable_pending"] += 1

        if not include_housekeeping:
            return stats

        try:
            self._clean_orphan_previews()
        except Exception:
            logging.getLogger(__name__).warning("Library preview cleanup failed", exc_info=True)

        # 2) Clean ONLY provably unowned orphaned .tmp files in staging/ and pending/
        # Re-verify directory identities before housekeeping
        staging_dir_id = self._verify_dir(self.staging_dir)
        pending_dir_id = self._verify_dir(self.pending_dir)

        for entry_name in safe_listdir_names(
            self.staging_dir,
            root=self.root,
            expected_identity=staging_dir_id,
        ):
            if not entry_name.endswith(".tmp"):
                continue
            stem = entry_name[:-4]
            # P1-1: Recognize active `.stage-<opId>.<hex>.tmp` and `.recover-<opId>.<hex>.tmp`
            # candidates and ALWAYS acquire the owning op lock before deleting!
            tmp_op_id: str | None = None
            is_prefixed_candidate = False
            if stem.startswith(".stage-") or stem.startswith(".recover-") or stem.startswith(".extsnap-"):
                is_prefixed_candidate = True
                if stem.startswith(".stage-"):
                    prefix_len = len(".stage-")
                elif stem.startswith(".recover-"):
                    prefix_len = len(".recover-")
                else:
                    prefix_len = len(".extsnap-")
                op_part = stem[prefix_len:].split(".", 1)[0]
                try:
                    tmp_op_id = validate_single_segment_uuid(op_part)
                except ValueError:
                    tmp_op_id = None
            else:
                try:
                    tmp_op_id = validate_single_segment_uuid(stem)
                except ValueError:
                    tmp_op_id = None

            if tmp_op_id is None:
                try:
                    if safe_unlink_in_dir(
                        self.staging_dir,
                        entry_name,
                        root=self.root,
                        expected_identity=staging_dir_id,
                        missing_ok=True,
                    ):
                        stats["cleaned_temp_files"] += 1
                except (OSError, ValueError):
                    pass
                continue
            if tmp_op_id in active_ops:
                continue
            if not is_prefixed_candidate:
                try:
                    safe_lstat_in_dir(
                        self.pending_dir,
                        f"{tmp_op_id}.json",
                        root=self.root,
                        expected_identity=pending_dir_id,
                    )
                    continue  # Pending JSON exists -> owned by pending record
                except FileNotFoundError:
                    pass
            with self._claim_op(tmp_op_id, blocking=False) as claimed:
                if not claimed:
                    active_ops.add(tmp_op_id)
                    continue
                try:
                    safe_lstat_in_dir(
                        self.pending_dir,
                        f"{tmp_op_id}.json",
                        root=self.root,
                        expected_identity=pending_dir_id,
                    )
                    continue
                except FileNotFoundError:
                    pass
                # P0-2: Before deleting an orphan staging file, check quarantine records AND
                # publishing reservations so an interrupted quarantine never deletes the sole copy!
                has_publishing_reservation = self._find_reserved_object_for_op(tmp_op_id) is not None
                quarantine_dir_id = self._verify_dir(self.quarantine_dir)
                has_quarantined_pending = any(
                    tmp_op_id in q_name and q_name.endswith(".json")
                    for q_name in safe_listdir_names(
                        self.quarantine_dir,
                        root=self.root,
                        expected_identity=quarantine_dir_id,
                    )
                )
                if (has_publishing_reservation or has_quarantined_pending) and self.get_delivery(tmp_op_id) is None:
                    self._quarantine_file(
                        self.staging_dir / entry_name,
                        f"orphan_reserved_staging_{tmp_op_id}",
                    )
                    continue
                if safe_unlink_in_dir(
                    self.staging_dir,
                    entry_name,
                    root=self.root,
                    expected_identity=staging_dir_id,
                    missing_ok=True,
                ):
                    stats["cleaned_temp_files"] += 1

        # Pending temp files: ONLY clean Python-owned `.py-<uuid>.json.<hex>.tmp` under exclusive opId lock!
        # Never delete arbitrary or Electron-owned temp files by age.
        for entry_name in safe_listdir_names(
            self.pending_dir,
            root=self.root,
            expected_identity=pending_dir_id,
        ):
            if not entry_name.endswith(".tmp"):
                continue
            if entry_name.startswith(".py-") and ".json." in entry_name:
                raw_op = entry_name[4:].split(".json.", 1)[0]
                try:
                    tmp_op_id = validate_single_segment_uuid(raw_op)
                except ValueError:
                    continue
                if tmp_op_id in active_ops:
                    continue
                with self._claim_op(tmp_op_id, blocking=False) as claimed:
                    if not claimed:
                        active_ops.add(tmp_op_id)
                        continue
                    if safe_unlink_in_dir(
                        self.pending_dir,
                        entry_name,
                        root=self.root,
                        expected_identity=pending_dir_id,
                        missing_ok=True,
                    ):
                        stats["cleaned_temp_files"] += 1
            elif entry_name.startswith(".ext-") and ".json." in entry_name:
                raw_op = entry_name[5:].split(".json.", 1)[0]
                try:
                    tmp_op_id = validate_single_segment_uuid(raw_op)
                except ValueError:
                    continue
                # Clean Electron temp file ONLY if delivery is already committed in DB
                if self.get_delivery(tmp_op_id) is not None:
                    if safe_unlink_in_dir(
                        self.pending_dir,
                        entry_name,
                        root=self.root,
                        expected_identity=pending_dir_id,
                        missing_ok=True,
                    ):
                        stats["cleaned_temp_files"] += 1

        # Also clean committed Electron temp files left inside private `pending/.staging`
        pending_staging_dir = self.pending_dir / ".staging"
        try:
            ps_st = safe_lstat_in_dir(
                self.pending_dir,
                ".staging",
                root=self.root,
                expected_identity=pending_dir_id,
            )
            if not _stat_is_reparse_or_symlink(ps_st) and stat.S_ISDIR(ps_st.st_mode):
                ps_dir_id = self._verify_dir(pending_staging_dir)
                for entry_name in safe_listdir_names(
                    pending_staging_dir,
                    root=self.root,
                    expected_identity=ps_dir_id,
                ):
                    if not entry_name.endswith(".tmp"):
                        continue
                    if entry_name.startswith(".ext-") and ".json." in entry_name:
                        raw_op = entry_name[5:].split(".json.", 1)[0]
                        try:
                            tmp_op_id = validate_single_segment_uuid(raw_op)
                        except ValueError:
                            continue
                        if self.get_delivery(tmp_op_id) is not None:
                            if safe_unlink_in_dir(
                                pending_staging_dir,
                                entry_name,
                                root=self.root,
                                expected_identity=ps_dir_id,
                                missing_ok=True,
                            ):
                                stats["cleaned_temp_files"] += 1
        except (FileNotFoundError, OSError, ValueError, LibraryBoundaryError):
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
                    try:
                        safe_lstat_in_dir(
                            self.pending_dir,
                            f"{owner_uuid}.json",
                            root=self.root,
                            expected_identity=pending_dir_id,
                        )
                        continue
                    except FileNotFoundError:
                        pass
                    ok, verified_st = self._verify_existing_object_on_disk(obj_relpath, obj_sha, obj_bytes)
                    stats["cleared_stale_reservations"] += self._finalize_stale_reservation(
                        obj_sha,
                        owner,
                        obj_relpath=obj_relpath,
                        verified_on_disk=ok,
                        verified_st=verified_st,
                    )
            else:
                ok, verified_st = self._verify_existing_object_on_disk(obj_relpath, obj_sha, obj_bytes)
                stats["cleared_stale_reservations"] += self._finalize_stale_reservation(
                    obj_sha,
                    owner,
                    obj_relpath=obj_relpath,
                    verified_on_disk=ok,
                    verified_st=verified_st,
                )

        return stats

    @staticmethod
    def _capture_external_source_identity_fd(fd: int, st: os.stat_result) -> dict[str, Any]:
        """Capture stat + head sample identity from an already-open external file fd."""
        sample_len = min(st.st_size, 64 * 1024)
        if sample_len > 0:
            if hasattr(os, "pread"):
                buf = os.pread(fd, sample_len, 0)
            else:
                prev_pos = os.lseek(fd, 0, os.SEEK_CUR)
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    buf = os.read(fd, sample_len)
                finally:
                    os.lseek(fd, prev_pos, os.SEEK_SET)
        else:
            buf = b""
        return {
            "size": int(st.st_size),
            "mtimeMs": float(st.st_mtime * 1000.0),
            "mtimeNs": str(st.st_mtime_ns),
            "ino": str(st.st_ino),
            "dev": str(st.st_dev),
            "headSampleBytes": len(buf),
            "headSha256": hashlib.sha256(buf).hexdigest().lower(),
        }

    @staticmethod
    def _verify_external_source_identity_fd(
        fd: int,
        st: os.stat_result,
        source_identity: dict[str, Any],
    ) -> bool:
        """Verify an already-open external file fd against its captured stat + head sample identity."""
        try:
            exp_size = source_identity.get("size")
            if exp_size is not None:
                if not isinstance(exp_size, int) or isinstance(exp_size, bool) or st.st_size != exp_size:
                    return False
            exp_ino = source_identity.get("ino")
            if exp_ino is not None and str(st.st_ino) != str(exp_ino):
                return False
            exp_dev = source_identity.get("dev")
            if exp_dev is not None and str(st.st_dev) != str(exp_dev):
                return False
            exp_mtime_ns = source_identity.get("mtimeNs")
            if exp_mtime_ns is not None and str(st.st_mtime_ns) != str(exp_mtime_ns):
                return False
            sample_bytes = source_identity.get("headSampleBytes")
            if sample_bytes is not None:
                if (
                    not isinstance(sample_bytes, int)
                    or isinstance(sample_bytes, bool)
                    or sample_bytes != min(st.st_size, 64 * 1024)
                ):
                    return False
            exp_head_sha = source_identity.get("headSha256")
            if exp_head_sha is not None:
                if not isinstance(exp_head_sha, str) or exp_head_sha != exp_head_sha.lower():
                    return False
                try:
                    valid_head_sha = validate_sha256(exp_head_sha)
                except ValueError:
                    return False
                sample_len = min(st.st_size, 64 * 1024)
                if hasattr(os, "pread"):
                    buf = os.pread(fd, sample_len, 0)
                else:
                    prev_pos = os.lseek(fd, 0, os.SEEK_CUR)
                    try:
                        os.lseek(fd, 0, os.SEEK_SET)
                        buf = os.read(fd, sample_len)
                    finally:
                        os.lseek(fd, prev_pos, os.SEEK_SET)
                if len(buf) != sample_len:
                    return False
                if hashlib.sha256(buf).hexdigest().lower() != valid_head_sha:
                    return False
            return True
        except (OSError, ValueError):
            return False

    @classmethod
    def _verify_external_source_identity(cls, source_path: Path, source_identity: dict[str, Any]) -> bool:
        """Verify an external pending file against its captured stat + head sample identity."""
        try:
            fd, st = open_verified_regular_file(source_path)
        except (OSError, ValueError):
            return False
        try:
            if not cls._verify_external_source_identity_fd(fd, st, source_identity):
                return False
            post_st = os.fstat(fd)
            if (
                (post_st.st_dev, post_st.st_ino) != (st.st_dev, st.st_ino)
                or post_st.st_size != st.st_size
                or post_st.st_mtime_ns != st.st_mtime_ns
            ):
                return False
            path_st = os.lstat(source_path)
            if (
                _stat_is_reparse_or_symlink(path_st)
                or not stat.S_ISREG(path_st.st_mode)
                or (path_st.st_dev, path_st.st_ino) != (post_st.st_dev, post_st.st_ino)
                or path_st.st_size != post_st.st_size
                or path_st.st_mtime_ns != post_st.st_mtime_ns
            ):
                return False
            return True
        except OSError:
            return False
        finally:
            os.close(fd)

    def _finalize_stale_reservation(
        self,
        obj_sha: str,
        owner: str | None,
        *,
        obj_relpath: str,
        verified_on_disk: bool,
        verified_st: os.stat_result | None = None,
    ) -> int:
        canonical_obj_path = (self.root / obj_relpath) if verified_on_disk and verified_st is not None else None
        canonical_parent_id: tuple[int, int] | None = None
        if canonical_obj_path is not None:
            try:
                canonical_parent_id = self._verify_dir(canonical_obj_path.parent, create=False)
            except (OSError, ValueError, LibraryBoundaryError):
                verified_on_disk = False
                canonical_obj_path = None

        def _update(conn: sqlite3.Connection) -> int:
            if verified_on_disk and verified_st is not None and canonical_obj_path is not None:
                # P0-2: Re-verify canonical object directory entry identity inside write lock
                # using the exact same dev/ino/size/mtime_ns check as normal commit. If the
                # file was replaced between verification and commit, refuse to mark ready!
                try:
                    final_dir_st = safe_lstat_in_dir(
                        canonical_obj_path.parent,
                        canonical_obj_path.name,
                        root=self.root,
                        expected_identity=canonical_parent_id,
                    )
                except (OSError, ValueError):
                    return 0
                if (
                    final_dir_st.st_dev != verified_st.st_dev
                    or final_dir_st.st_ino != verified_st.st_ino
                    or final_dir_st.st_size != verified_st.st_size
                    or final_dir_st.st_mtime_ns != verified_st.st_mtime_ns
                ):
                    return 0
                cur = conn.execute(
                    """
                    UPDATE object SET state = 'ready', owner_op_id = NULL, updated_at = ?
                    WHERE sha256 = ? AND state = 'publishing' AND owner_op_id IS ?
                    """,
                    (_utc_now_iso(), obj_sha, owner),
                )
                return 1 if cur.rowcount == 1 else 0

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
            if cur.rowcount == 1:
                return 1
            # Active location references still exist (e.g. corrupted canonical original awaiting heal):
            # clear dead owner_op_id so a subsequent delivery with verified bytes can reclaim & heal it!
            if owner is not None:
                cur2 = conn.execute(
                    """
                    UPDATE object SET owner_op_id = NULL, updated_at = ?
                    WHERE sha256 = ? AND state = 'publishing' AND owner_op_id = ?
                    """,
                    (_utc_now_iso(), obj_sha, owner),
                )
                return 1 if cur2.rowcount == 1 else 0
            return 0

        return self._run_write_tx(_update)

    def _reconcile_managed_pending(
        self,
        *,
        op_id: str,
        raw: dict[str, Any],
        staging_tmp: Path,
        staging_dir_id: tuple[int, int],
        source_path_str: Any,
        expected_sha: str | None,
        expected_bytes: int | None,
        via: str,
    ) -> str:
        """Attempt to recover a managed pending record.

        Returns ``"recovered"``, ``"transient"`` (keep retryable), or ``"unrecoverable"``.
        """
        fmt_raw = str(raw.get("format") or "").strip().lower()
        ext_raw = str(raw.get("ext") or fmt_raw or "bin").strip().lower()
        try:
            valid_ext = validate_safe_extension("lum" if ext_raw == "lumina" else ext_raw)
        except ValueError:
            return "unrecoverable"

        source_name = str(raw.get("sourceName") or raw.get("title") or "Untitled").strip() or "Untitled"

        def _commit_with_staging(source_for_call: Path, sha: str, size: int) -> str:
            try:
                self.record_managed_delivery(
                    source_for_call,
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
                    _precomputed_staging=(staging_tmp, sha, size),
                )
                return "recovered"
            except (
                LibraryTransientConflictError,
                LibraryVersionIncompatibleError,
                LibraryCacheBoundaryError,
                sqlite3.OperationalError,
            ):
                return "transient"
            except Exception:
                return "unrecoverable"

        # Case A: expectedSha256 is recorded -> ONLY accept exact matching bytes
        if expected_sha is not None:
            # 1. Check trusted canonical object path derived strictly from expectedSha256 + valid_ext
            canonical_relpath = _canonical_object_relpath(expected_sha, valid_ext)
            canonical_path = self.root / canonical_relpath
            if canonical_path.is_file():
                try:
                    canonical_parent_id = self._verify_dir(canonical_path.parent)
                    actual_sha, actual_size, _, _ = _hash_verified_file(
                        canonical_path,
                        root=self.root,
                        parent_identity=canonical_parent_id,
                        max_bytes=None,
                    )
                except (OSError, ValueError, LibraryBoundaryError):
                    actual_sha, actual_size = None, -1
                if actual_sha == expected_sha and (expected_bytes is None or actual_size == expected_bytes):
                    return _commit_with_staging(canonical_path, expected_sha, actual_size)

            # 2. Check complete staging/<op_id>.tmp
            if staging_tmp.is_file():
                try:
                    actual_sha, actual_size, _, _ = _hash_verified_file(
                        staging_tmp,
                        root=self.root,
                        parent_identity=staging_dir_id,
                        max_bytes=None,
                    )
                except (OSError, ValueError, LibraryBoundaryError):
                    actual_sha, actual_size = None, -1
                if actual_sha == expected_sha and (expected_bytes is None or actual_size == expected_bytes):
                    return _commit_with_staging(staging_tmp, expected_sha, actual_size)

            # 3. Single-stream copy from sourcePath to an independent recovery candidate
            #    (NEVER delete an existing staging file before verifying the source bytes!)
            if isinstance(source_path_str, str) and os.path.isfile(source_path_str):
                src_candidate = Path(source_path_str)
                try:
                    src_fd, _ = open_verified_regular_file(src_candidate)
                except (OSError, ValueError):
                    return "unrecoverable"
                candidate_name = f".recover-{op_id}.{uuid.uuid4().hex[:8]}.tmp"
                try:
                    copied_sha, copied_size = _stream_copy_fd_and_hash(
                        src_fd,
                        self.staging_dir,
                        candidate_name,
                        root=self.root,
                        dest_identity=staging_dir_id,
                    )
                except (OSError, ValueError):
                    return "unrecoverable"
                finally:
                    os.close(src_fd)
                if copied_sha == expected_sha and (expected_bytes is None or copied_size == expected_bytes):
                    try:
                        safe_replace_in_dirs(
                            self.staging_dir,
                            candidate_name,
                            self.staging_dir,
                            staging_tmp.name,
                            root=self.root,
                            src_identity=staging_dir_id,
                            dst_identity=staging_dir_id,
                        )
                    except (OSError, ValueError):
                        safe_unlink_in_dir(
                            self.staging_dir,
                            candidate_name,
                            root=self.root,
                            expected_identity=staging_dir_id,
                            missing_ok=True,
                        )
                        return "unrecoverable"
                    return _commit_with_staging(staging_tmp, expected_sha, copied_size)
                # Source was replaced with different bytes -> discard candidate temp copy and keep any existing staging for quarantine
                safe_unlink_in_dir(
                    self.staging_dir,
                    candidate_name,
                    root=self.root,
                    expected_identity=staging_dir_id,
                    missing_ok=True,
                )
                return "unrecoverable"

            # None matched expectedSha256 -> unrecoverable (never register replacement bytes!)
            return "unrecoverable"

        # Case B: crashed before second pending JSON (no expectedSha256).
        # NEVER delete existing staging before comparing real bytes/digest against a fresh recovery candidate!
        # Even if source has the same inode/size/mtime (in-place rewrite), any byte mismatch quarantines BOTH
        # so the sole intact staging copy A is NEVER lost!
        expected_file_id = raw.get("sourceFileId")
        if not isinstance(expected_file_id, str) or not expected_file_id.strip():
            return "unrecoverable"
        if not isinstance(source_path_str, str) or not os.path.isfile(source_path_str):
            return "unrecoverable"
        src_candidate = Path(source_path_str).resolve()
        in_allowed_source = any(
            root_dir and is_path_inside_root(src_candidate, root_dir)
            for root_dir in self._forbidden_roots
        )
        if not in_allowed_source:
            return "unrecoverable"
        try:
            src_fd, st = open_verified_regular_file(src_candidate)
        except (OSError, ValueError):
            return "unrecoverable"
        candidate_name = f".recover-{op_id}.{uuid.uuid4().hex[:8]}.tmp"
        candidate_path = self.staging_dir / candidate_name
        try:
            if f"{st.st_dev}:{st.st_ino}" != expected_file_id:
                return "unrecoverable"
            expected_source_size = raw.get("sourceSize")
            if isinstance(expected_source_size, int) and st.st_size != expected_source_size:
                return "unrecoverable"
            expected_mtime_ns = raw.get("sourceMtimeNs")
            if isinstance(expected_mtime_ns, int) and st.st_mtime_ns != expected_mtime_ns:
                return "unrecoverable"
            copied_sha, copied_size = _stream_copy_fd_and_hash(
                src_fd,
                self.staging_dir,
                candidate_name,
                root=self.root,
                dest_identity=staging_dir_id,
            )
        except (OSError, ValueError):
            return "unrecoverable"
        finally:
            os.close(src_fd)

        # If a staging file already exists, compare real bytes/digest BEFORE touching it!
        has_existing_staging = False
        try:
            safe_lstat_in_dir(
                self.staging_dir,
                staging_tmp.name,
                root=self.root,
                expected_identity=staging_dir_id,
            )
            has_existing_staging = True
        except FileNotFoundError:
            has_existing_staging = False
        except (OSError, ValueError):
            self._quarantine_file(candidate_path, f"conflict_source_{op_id}")
            return "unrecoverable"

        if has_existing_staging:
            try:
                stg_sha, stg_size, _ = _hash_verified_file_bound(
                    staging_tmp,
                    root=self.root,
                    parent_identity=staging_dir_id,
                    max_bytes=None,
                )
            except (OSError, ValueError, LibraryObjectConflictError):
                self._quarantine_file(candidate_path, f"conflict_source_{op_id}")
                return "unrecoverable"
            if stg_sha != copied_sha or stg_size != copied_size:
                # Byte-level conflict! Quarantine the candidate AND leave staging_tmp intact for caller quarantine!
                self._quarantine_file(candidate_path, f"conflict_source_{op_id}")
                return "unrecoverable"
            # Identical bytes -> remove redundant candidate and commit existing staging_tmp
            safe_unlink_in_dir(
                self.staging_dir,
                candidate_name,
                root=self.root,
                expected_identity=staging_dir_id,
                missing_ok=True,
            )
            return _commit_with_staging(staging_tmp, copied_sha, copied_size)

        try:
            safe_replace_in_dirs(
                self.staging_dir,
                candidate_name,
                self.staging_dir,
                staging_tmp.name,
                root=self.root,
                src_identity=staging_dir_id,
                dst_identity=staging_dir_id,
            )
        except (OSError, ValueError):
            safe_unlink_in_dir(
                self.staging_dir,
                candidate_name,
                root=self.root,
                expected_identity=staging_dir_id,
                missing_ok=True,
            )
            return "unrecoverable"
        return _commit_with_staging(staging_tmp, copied_sha, copied_size)

    def list_works(
        self,
        *,
        limit: int = 24,
        cursor_pinned: int | None = None,
        cursor_updated_at: str | None = None,
        cursor_id: str | None = None,
    ) -> dict[str, Any]:
        """Cursor-paginated query of works with full sort-key cursor and consistent read snapshot."""
        self.validate_live_metadata(require_writable=False)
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
        self.validate_live_metadata(require_writable=False)
        conn = self._connect()
        try:
            self._assert_reader_version_conn(conn)
            works = conn.execute("SELECT COUNT(*) FROM work").fetchone()[0]
            assets = conn.execute("SELECT COUNT(*) FROM asset").fetchone()[0]
            objects = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(bytes), 0) FROM object WHERE state = 'ready'"
            ).fetchone()
            deliveries = conn.execute("SELECT COUNT(*) FROM delivery").fetchone()[0]
            pending_dir_id = self._verify_dir(self.pending_dir)
            pending_count = sum(
                1
                for name in safe_listdir_names(
                    self.pending_dir,
                    root=self.root,
                    expected_identity=pending_dir_id,
                )
                if name.endswith(".json") and not name.startswith(".")
            )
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
