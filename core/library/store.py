"""SQLite WAL + content-addressed object store for the Lumina local work library.

Lumina 本地作品库核心引擎：SQLite WAL 事务索引 + 内容寻址受管原件隔离存储 + 逐项原子待办崩溃恢复。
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
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import MODELS_DIR, OUTPUT_DIR, TEMP_DIR
from core.library.metadata import (
    ExtractedArtifactMetadata,
    extract_artifact_metadata,
    persist_thumbnail_to_cache,
)
from core.library.paths import (
    LIBRARY_PROTOCOL,
    LIBRARY_SCHEMA_VERSION,
    assert_non_overlapping_library_root,
    ensure_no_symlink_in_ancestors,
    is_path_inside_root,
    resolve_library_cache_dir,
    resolve_library_root,
)

SUPPORTED_READER_VERSION = 1
SUPPORTED_WRITER_VERSION = 1
_BUSY_TIMEOUT_MS = 5000
_WRITE_RETRY_ATTEMPTS = 8
_WRITE_RETRY_BASE_SLEEP = 0.03
_MAX_EXTERNAL_HASH_BYTES = 256 * 1024 * 1024  # 256 MiB streaming hash cap
_COPY_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming buffer
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+")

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
    """Raised when the on-disk library requires a newer Studio writer."""


class LibraryBoundaryError(LibraryError):
    """Raised when a path violates library isolation boundaries."""


class LibraryObjectConflictError(LibraryError):
    """Raised when a managed object is locked for deletion or concurrent publish."""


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


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    """Write JSON exclusively to a temp file in the same dir, fsync, and replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            view = memoryview(encoded)
            written = 0
            while written < len(view):
                n = os.write(fd, view[written:])
                if n <= 0:
                    raise OSError("Short write while persisting library JSON")
                written += n
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _stream_copy_and_hash(source: Path, dest_tmp: Path) -> tuple[str, int]:
    """Copy *source* into a brand-new *dest_tmp* while computing SHA-256 and size.

    Never creates hard links; always writes an independent file and calls fsync.
    """
    hasher = hashlib.sha256()
    total = 0
    fd = os.open(dest_tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with source.open("rb") as src_fh, os.fdopen(fd, "wb", closefd=True) as dst_fh:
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
        try:
            dest_tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return hasher.hexdigest(), total


def _hash_file_bounded(path: Path, max_bytes: int = _MAX_EXTERNAL_HASH_BYTES) -> tuple[str | None, int, float, str]:
    """Stat *path* and compute SHA-256 if within *max_bytes*."""
    st = os.stat(path)
    if not os.path.isfile(path):
        raise FileNotFoundError(str(path))
    file_id = f"{st.st_dev}:{st.st_ino}"
    if st.st_size > max_bytes:
        return None, st.st_size, st.st_mtime, file_id
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_COPY_CHUNK_BYTES)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest(), st.st_size, st.st_mtime, file_id


def _normalize_format(file_path: Path, format_hint: str | None = None) -> tuple[str, str]:
    """Return ``(normalized_format, extension_without_dot)``."""
    ext = (format_hint or file_path.suffix.lstrip(".")).lower().strip()
    ext = re.sub(r"[^a-z0-9]", "", ext)
    if ext in {"lum", "lumina"}:
        return "lumina", "lum"
    if not ext:
        return "bin", "bin"
    return ext, ext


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
    return (cleaned[:64] or "lumina_model")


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
        self.objects_dir = self.root / "objects"
        self.pending_dir = self.root / "pending"
        self.staging_dir = self.root / "staging"
        self.trash_dir = self.root / "trash"
        self.backups_dir = self.root / "backups"
        self.db_path = self.root / "index.sqlite3"
        self.meta_path = self.root / "library.json"
        self._ensure_layout()
        self.library_id = self._load_or_create_library_identity()
        self.cache_dir = resolve_library_cache_dir(self.library_id, cache_root)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._init_database()

    def _ensure_layout(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        for subdir in (
            self.objects_dir,
            self.pending_dir,
            self.staging_dir,
            self.trash_dir,
            self.backups_dir,
        ):
            subdir.mkdir(parents=True, exist_ok=True)

    def _load_or_create_library_identity(self) -> str:
        with self._write_lock:
            if self.meta_path.is_file():
                try:
                    data = json.loads(self.meta_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict) and isinstance(data.get("libraryId"), str) and data["libraryId"].strip():
                        schema_v = int(data.get("schemaVersion", 1))
                        if schema_v > SUPPORTED_WRITER_VERSION:
                            raise LibraryVersionIncompatibleError(
                                f"Library schema v{schema_v} exceeds supported v{SUPPORTED_WRITER_VERSION}"
                            )
                        return data["libraryId"].strip()
                except LibraryVersionIncompatibleError:
                    raise
                except Exception:
                    pass
            library_id = str(uuid.uuid4())
            payload = {
                "protocol": LIBRARY_PROTOCOL,
                "schemaVersion": LIBRARY_SCHEMA_VERSION,
                "libraryId": library_id,
                "createdAt": _utc_now_iso(),
            }
            _atomic_write_json(self.meta_path, payload)
            return library_id

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=_BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,  # explicit BEGIN IMMEDIATE control
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = FULL;")
        conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS};")
        return conn

    def _run_write_tx(self, fn):
        """Serialize in-process writes and retry SQLite busy/locked with bounded backoff."""
        with self._write_lock:
            last_exc: Exception | None = None
            for attempt in range(_WRITE_RETRY_ATTEMPTS):
                conn = self._connect()
                try:
                    conn.execute("BEGIN IMMEDIATE;")
                    result = fn(conn)
                    conn.execute("COMMIT;")
                    return result
                except sqlite3.OperationalError as exc:
                    try:
                        conn.execute("ROLLBACK;")
                    except sqlite3.Error:
                        pass
                    msg = str(exc).lower()
                    if ("locked" in msg or "busy" in msg) and attempt + 1 < _WRITE_RETRY_ATTEMPTS:
                        last_exc = exc
                        time.sleep(_WRITE_RETRY_BASE_SLEEP * (2 ** min(attempt, 4)))
                        continue
                    raise
                except Exception:
                    try:
                        conn.execute("ROLLBACK;")
                    except sqlite3.Error:
                        pass
                    raise
                finally:
                    conn.close()
            if last_exc is not None:
                raise last_exc
            raise LibraryError("Transaction retry loop exited unexpectedly")

    def _init_database(self) -> None:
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
            row = conn.execute(
                "SELECT value FROM library_meta WHERE key = 'min_writer_version'"
            ).fetchone()
            if row is not None and int(row["value"]) > SUPPORTED_WRITER_VERSION:
                raise LibraryVersionIncompatibleError(
                    f"Database min_writer_version={row['value']} exceeds supported v{SUPPORTED_WRITER_VERSION}"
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

        self._run_write_tx(_setup)

    def _write_pending_record(self, op_id: str, payload: dict[str, Any]) -> Path:
        pending_path = self.pending_dir / f"{op_id}.json"
        _atomic_write_json(pending_path, payload)
        return pending_path

    def _remove_pending_record(self, op_id: str) -> None:
        pending_path = self.pending_dir / f"{op_id}.json"
        try:
            pending_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _merge_summary(
        self,
        extracted: ExtractedArtifactMetadata,
        extra_summary: dict[str, Any] | None,
    ) -> dict[str, Any]:
        merged = extracted.to_summary_dict()
        if isinstance(extra_summary, dict):
            for key, value in extra_summary.items():
                if value is not None:
                    merged[key] = value
        return merged

    def _save_thumbnail_if_any(
        self,
        sha256: str | None,
        extracted: ExtractedArtifactMetadata,
        fallback_key: str,
    ) -> str | None:
        if not extracted.thumbnail_png_bytes:
            return None
        cache_key = sha256 or fallback_key
        return persist_thumbnail_to_cache(self.cache_dir, cache_key, extracted.thumbnail_png_bytes)

    def record_managed_delivery(
        self,
        source_path: str | os.PathLike[str],
        *,
        via: str,
        op_id: str | None = None,
        title: str | None = None,
        mode: str = "flat",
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
    ) -> DeliveryRecordResult:
        """Atomically persist a canonical managed copy into `objects/` and commit metadata.

        Crash-recoverable: writes `pending/<op_id>.json` before staging/publishing,
        performs all file I/O and hashing outside SQLite transactions, and deduplicates
        identical bytes via SHA-256 without overwriting ready originals.
        """
        src = Path(source_path).resolve()
        if not src.is_file():
            raise FileNotFoundError(f"Source deliverable not found: {source_path}")

        resolved_op_id = op_id or str(uuid.uuid4())
        fmt, ext = _normalize_format(src, format_hint)
        asset_kind = _infer_asset_kind(fmt, kind)
        now = _utc_now_iso()

        # Idempotent retry check
        existing = self.get_delivery(resolved_op_id)
        if existing is not None:
            return existing

        pending_payload = {
            "protocol": 1,
            "opId": resolved_op_id,
            "ownership": "managed",
            "via": via,
            "sourcePath": str(src),
            "format": fmt,
            "ext": ext,
            "kind": asset_kind,
            "title": title or src.stem,
            "mode": mode,
            "workId": work_id,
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

        # 1) Copy to same-volume staging + compute SHA-256 OUTSIDE SQLite tx
        staging_tmp = self.staging_dir / f"{resolved_op_id}.tmp"
        sha256, byte_size = _stream_copy_and_hash(src, staging_tmp)
        relpath = f"objects/{sha256[:2]}/{sha256}.{ext}"
        target_obj_path = self.root / relpath

        # Update pending intent with verified digest
        pending_payload["expectedSha256"] = sha256
        pending_payload["bytes"] = byte_size
        pending_payload["relpath"] = relpath
        self._write_pending_record(resolved_op_id, pending_payload)

        # 2) Extract metadata & thumbnail OUTSIDE SQLite tx
        extracted = extract_artifact_metadata(staging_tmp, format_hint=fmt)
        merged_summary = self._merge_summary(extracted, summary)
        thumb_relpath = self._save_thumbnail_if_any(sha256, extracted, resolved_op_id)
        effective_title = (title or extracted.title or src.stem).strip() or "Untitled"
        effective_mode = mode or extracted.craft_mode or "flat"
        effective_project_id = project_id or extracted.project_id
        effective_revision_id = None if dirty_draft else (revision_id or extracted.revision_id)

        # 3) Short tx: reserve publishing slot or reuse ready object
        need_publish = False
        deduplicated = False

        def _reserve(conn: sqlite3.Connection) -> tuple[bool, bool]:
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
                    existing_path = self.root / row["relpath"]
                    if existing_path.is_file() and existing_path.stat().st_size == row["bytes"]:
                        return False, True
                elif row["state"] == "publishing" and row["owner_op_id"] != resolved_op_id:
                    raise LibraryObjectConflictError(
                        f"Object {sha256} is being published by another operation"
                    )
                conn.execute(
                    "UPDATE object SET state = 'publishing', owner_op_id = ?, updated_at = ? WHERE sha256 = ?",
                    (resolved_op_id, _utc_now_iso(), sha256),
                )
                return True, False

            conn.execute(
                """
                INSERT INTO object(sha256, relpath, bytes, state, owner_op_id, created_at, updated_at)
                VALUES (?, ?, ?, 'publishing', ?, ?, ?)
                """,
                (sha256, relpath, byte_size, resolved_op_id, now, now),
            )
            return True, False

        try:
            need_publish, deduplicated = self._run_write_tx(_reserve)
        except Exception:
            staging_tmp.unlink(missing_ok=True)
            raise

        # 4) Publish staging file to canonical objects/<2>/<sha256>.<ext> OUTSIDE tx
        try:
            if need_publish:
                target_obj_path.parent.mkdir(parents=True, exist_ok=True)
                ensure_no_symlink_in_ancestors(target_obj_path.parent, self.root)
                if target_obj_path.exists():
                    # Verify existing file matches sha256; never overwrite blindly
                    existing_hash, existing_size, _, _ = _hash_file_bounded(
                        target_obj_path, max_bytes=max(byte_size + 1, _MAX_EXTERNAL_HASH_BYTES)
                    )
                    if existing_hash == sha256 and existing_size == byte_size:
                        staging_tmp.unlink(missing_ok=True)
                    else:
                        raise LibraryObjectConflictError(
                            f"Canonical object path already occupied by mismatched bytes: {relpath}"
                        )
                else:
                    os.replace(staging_tmp, target_obj_path)
            else:
                staging_tmp.unlink(missing_ok=True)
        except Exception:
            staging_tmp.unlink(missing_ok=True)
            raise

        # 5) Short tx: finalize object=ready + work/asset/location/generation/edge/delivery
        resolved_work_id = work_id or str(uuid.uuid4())
        asset_id = str(uuid.uuid4())
        location_id = str(uuid.uuid4())
        generation_id = str(uuid.uuid4())
        st = target_obj_path.stat()
        file_id_str = f"{st.st_dev}:{st.st_ino}"

        def _commit(conn: sqlite3.Connection) -> DeliveryRecordResult:
            commit_ts = _utc_now_iso()
            # Retrieve actual canonical relpath in case deduplicated reused an existing ext
            obj_row = conn.execute(
                "SELECT relpath, bytes FROM object WHERE sha256 = ?",
                (sha256,),
            ).fetchone()
            canonical_relpath = obj_row["relpath"] if obj_row is not None else relpath
            conn.execute(
                "UPDATE object SET state = 'ready', owner_op_id = NULL, updated_at = ? WHERE sha256 = ?",
                (commit_ts, sha256),
            )
            conn.execute(
                """
                INSERT INTO work(id, title, created_at, updated_at, pinned)
                VALUES (?, ?, ?, ?, 0)
                ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at
                """,
                (resolved_work_id, effective_title, commit_ts, commit_ts),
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
                    effective_title,
                    json.dumps(merged_summary, ensure_ascii=False),
                    thumb_relpath,
                    source,
                ),
            )
            conn.execute(
                """
                INSERT INTO location(id, asset_id, ownership, root_id, path, file_id, size, mtime, sha256, state, created_at, updated_at)
                VALUES (?, ?, 'managed', NULL, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    location_id,
                    asset_id,
                    canonical_relpath,
                    file_id_str,
                    byte_size,
                    st.st_mtime,
                    sha256,
                    commit_ts,
                    commit_ts,
                ),
            )
            conn.execute(
                """
                INSERT INTO generation(
                    id, work_id, task_id, mode, project_id, revision_id,
                    base_revision_id, dirty_draft, params_digest, summary_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    generation_id,
                    resolved_work_id,
                    task_id,
                    effective_mode,
                    effective_project_id,
                    effective_revision_id,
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
                (generation_id, asset_id, sha256),
            )
            if effective_project_id and (effective_revision_id or base_revision_id):
                conn.execute(
                    """
                    INSERT INTO revision(id, project_id, revision_id, digest, asset_id, origin, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        effective_project_id,
                        effective_revision_id or base_revision_id,
                        sha256,
                        asset_id,
                        "embedded_snapshot" if extracted.has_embedded_project else (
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
                    resolved_op_id,
                    generation_id,
                    asset_id,
                    location_id,
                    via,
                    commit_ts,
                    slicer,
                    dispatch_state,
                ),
            )
            return DeliveryRecordResult(
                op_id=resolved_op_id,
                work_id=resolved_work_id,
                asset_id=asset_id,
                location_id=location_id,
                generation_id=generation_id,
                ownership="managed",
                via=via,
                dispatch_state=dispatch_state,
                format=fmt,
                sha256=sha256,
                bytes=byte_size,
                managed_relpath=canonical_relpath,
                external_path=None,
                thumbnail_relpath=thumb_relpath,
                deduplicated=deduplicated,
                summary=merged_summary,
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
        mode: str = "flat",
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
    ) -> DeliveryRecordResult:
        """Index a user-saved external file WITHOUT copying its bytes into `objects/`."""
        target = Path(external_path).expanduser()
        if not target.is_absolute():
            raise LibraryBoundaryError("External saved path must be absolute")
        resolved = target.resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"External file not found: {external_path}")

        # Refuse to index managed objects or transient cleanup directories as external files
        if is_path_inside_root(resolved, self.root):
            raise LibraryBoundaryError(
                "Refusing to register a path inside the managed library root as an external file"
            )
        for forbidden in self._forbidden_roots:
            if forbidden and is_path_inside_root(resolved, forbidden):
                raise LibraryBoundaryError(
                    f"Refusing to register transient workspace path as an external file: {resolved}"
                )

        resolved_op_id = op_id or str(uuid.uuid4())
        existing = self.get_delivery(resolved_op_id)
        if existing is not None:
            return existing

        fmt, _ext = _normalize_format(resolved, format_hint)
        asset_kind = _infer_asset_kind(fmt, kind)
        now = _utc_now_iso()

        self._write_pending_record(
            resolved_op_id,
            {
                "protocol": 1,
                "opId": resolved_op_id,
                "ownership": "external",
                "via": via,
                "sourcePath": str(resolved),
                "expectedSha256": expected_sha256,
                "format": fmt,
                "kind": asset_kind,
                "title": title or resolved.stem,
                "mode": mode,
                "workId": work_id,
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

        # Compute digest & extract metadata OUTSIDE SQLite tx
        sha256, byte_size, mtime, file_id_str = _hash_file_bounded(resolved)
        if expected_sha256 and sha256 and expected_sha256.lower() != sha256.lower():
            self._remove_pending_record(resolved_op_id)
            raise LibraryError("External file SHA-256 does not match expected digest")

        extracted = extract_artifact_metadata(resolved, format_hint=fmt)
        merged_summary = self._merge_summary(extracted, summary)
        thumb_relpath = self._save_thumbnail_if_any(sha256, extracted, resolved_op_id)
        effective_title = (title or extracted.title or resolved.stem).strip() or "Untitled"
        effective_mode = mode or extracted.craft_mode or "flat"
        effective_project_id = project_id or extracted.project_id
        effective_revision_id = None if dirty_draft else (revision_id or extracted.revision_id)

        resolved_work_id = work_id or str(uuid.uuid4())
        asset_id = str(uuid.uuid4())
        location_id = str(uuid.uuid4())
        generation_id = str(uuid.uuid4())
        norm_path = str(resolved)

        def _commit(conn: sqlite3.Connection) -> DeliveryRecordResult:
            commit_ts = _utc_now_iso()
            # If the same external path was overwritten with different bytes,
            # mark older active location rows as 'superseded' to preserve history.
            conn.execute(
                """
                UPDATE location
                SET state = 'superseded', updated_at = ?
                WHERE ownership = 'external' AND path = ? AND state = 'active'
                  AND (sha256 IS NULL OR sha256 != ? OR size != ?)
                """,
                (commit_ts, norm_path, sha256 or "", byte_size),
            )
            conn.execute(
                """
                INSERT INTO work(id, title, created_at, updated_at, pinned)
                VALUES (?, ?, ?, ?, 0)
                ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at
                """,
                (resolved_work_id, effective_title, commit_ts, commit_ts),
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
                    effective_title,
                    json.dumps(merged_summary, ensure_ascii=False),
                    thumb_relpath,
                    source,
                ),
            )
            conn.execute(
                """
                INSERT INTO location(id, asset_id, ownership, root_id, path, file_id, size, mtime, sha256, state, created_at, updated_at)
                VALUES (?, ?, 'external', NULL, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    location_id,
                    asset_id,
                    norm_path,
                    file_id_str,
                    byte_size,
                    mtime,
                    sha256,
                    commit_ts,
                    commit_ts,
                ),
            )
            conn.execute(
                """
                INSERT INTO generation(
                    id, work_id, task_id, mode, project_id, revision_id,
                    base_revision_id, dirty_draft, params_digest, summary_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    generation_id,
                    resolved_work_id,
                    task_id,
                    effective_mode,
                    effective_project_id,
                    effective_revision_id,
                    base_revision_id,
                    1 if dirty_draft else 0,
                    json.dumps(merged_summary, ensure_ascii=False),
                    commit_ts,
                ),
            )
            conn.execute(
                """
                INSERT INTO edge(generation_id, role, asset_id, sha256, ordinal)
                VALUES (?, 'output', ?, ?, 0)
                """,
                (generation_id, asset_id, sha256),
            )
            if effective_project_id and (effective_revision_id or base_revision_id):
                conn.execute(
                    """
                    INSERT INTO revision(id, project_id, revision_id, digest, asset_id, origin, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        effective_project_id,
                        effective_revision_id or base_revision_id,
                        sha256,
                        asset_id,
                        "base_baseline" if dirty_draft else "file",
                        commit_ts,
                    ),
                )
            conn.execute(
                """
                INSERT INTO delivery(op_id, generation_id, asset_id, location_id, via, at, slicer, dispatch_state)
                VALUES (?, ?, ?, ?, ?, ?, NULL, 'completed')
                """,
                (
                    resolved_op_id,
                    generation_id,
                    asset_id,
                    location_id,
                    via,
                    commit_ts,
                ),
            )
            return DeliveryRecordResult(
                op_id=resolved_op_id,
                work_id=resolved_work_id,
                asset_id=asset_id,
                location_id=location_id,
                generation_id=generation_id,
                ownership="external",
                via=via,
                dispatch_state="completed",
                format=fmt,
                sha256=sha256,
                bytes=byte_size,
                managed_relpath=None,
                external_path=norm_path,
                thumbnail_relpath=thumb_relpath,
                deduplicated=False,
                summary=merged_summary,
            )

        result = self._run_write_tx(_commit)
        self._remove_pending_record(resolved_op_id)
        return result

    def update_delivery_dispatch_state(
        self,
        op_id: str,
        dispatch_state: str,
        *,
        slicer: str | None = None,
    ) -> bool:
        """Update the dispatch_state (and optional slicer id) of a committed delivery."""
        def _update(conn: sqlite3.Connection) -> bool:
            if slicer is not None:
                cur = conn.execute(
                    "UPDATE delivery SET dispatch_state = ?, slicer = ? WHERE op_id = ?",
                    (dispatch_state, slicer, op_id),
                )
            else:
                cur = conn.execute(
                    "UPDATE delivery SET dispatch_state = ? WHERE op_id = ?",
                    (dispatch_state, op_id),
                )
            return cur.rowcount > 0

        return self._run_write_tx(_update)

    def get_delivery(self, op_id: str) -> DeliveryRecordResult | None:
        conn = self._connect()
        try:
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
                (op_id,),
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

    def resolve_managed_asset_path(self, asset_id: str) -> tuple[Path, str]:
        """Resolve the canonical managed file path and title for *asset_id*."""
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT a.title, a.format, l.path, l.ownership
                FROM asset a
                JOIN location l ON l.asset_id = a.id
                WHERE a.id = ? AND a.state = 'ready' AND l.state = 'active' AND l.ownership = 'managed'
                LIMIT 1
                """,
                (asset_id,),
            ).fetchone()
            if row is None:
                raise FileNotFoundError(f"Managed asset not found: {asset_id}")
            relpath = row["path"]
            full_path = self.root / relpath
            ensure_no_symlink_in_ancestors(full_path, self.root)
            if not full_path.is_file():
                raise FileNotFoundError(f"Managed object missing on disk: {relpath}")
            return full_path, (row["title"] or asset_id)
        finally:
            conn.close()

    def create_isolated_slicer_copy(
        self,
        asset_id: str,
        *,
        target_dir: str | os.PathLike[str] | None = None,
        display_name: str | None = None,
    ) -> Path:
        """Create an independent writable working copy for a slicer (NEVER a hard link).

        Guarantees that pressing Ctrl+S inside Bambu Studio / Orca Slicer modifies
        only the working copy and never corrupts the canonical library original.
        """
        canonical_path, asset_title = self.resolve_managed_asset_path(asset_id)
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

    def reconcile_pending(self) -> dict[str, int]:
        """Recover incomplete pending deliveries and clean up truncated staging/temp files.

        Never replays external slicer launches automatically.
        """
        stats = {
            "cleaned_temp_files": 0,
            "reconciled_deliveries": 0,
            "cleared_already_committed": 0,
            "cleared_stale_reservations": 0,
            "unrecoverable_pending": 0,
        }

        # 1) Clean orphaned .tmp files in staging/ and pending/
        for directory in (self.staging_dir, self.pending_dir):
            if not directory.is_dir():
                continue
            for entry in list(directory.iterdir()):
                if entry.is_file() and entry.name.endswith(".tmp"):
                    try:
                        entry.unlink()
                        stats["cleaned_temp_files"] += 1
                    except OSError:
                        pass

        # 2) Reconcile pending/*.json entries
        active_pending_ops: set[str] = set()
        for pending_file in sorted(self.pending_dir.glob("*.json")):
            try:
                raw = json.loads(pending_file.read_text(encoding="utf-8"))
                if not isinstance(raw, dict) or not isinstance(raw.get("opId"), str):
                    pending_file.unlink(missing_ok=True)
                    stats["cleaned_temp_files"] += 1
                    continue
            except Exception:
                # Truncated or corrupted pending JSON from crash mid-write
                pending_file.unlink(missing_ok=True)
                stats["cleaned_temp_files"] += 1
                continue

            op_id = raw["opId"]
            if self.get_delivery(op_id) is not None:
                pending_file.unlink(missing_ok=True)
                stats["cleared_already_committed"] += 1
                continue

            ownership = raw.get("ownership")
            source_path_str = raw.get("sourcePath")
            via = str(raw.get("via") or "recovery")

            if ownership == "external" and isinstance(source_path_str, str) and os.path.isfile(source_path_str):
                try:
                    self.record_external_delivery(
                        source_path_str,
                        via=via,
                        op_id=op_id,
                        title=raw.get("title"),
                        mode=str(raw.get("mode") or "flat"),
                        work_id=raw.get("workId"),
                        task_id=raw.get("taskId"),
                        project_id=raw.get("projectId"),
                        revision_id=raw.get("revisionId"),
                        base_revision_id=raw.get("baseRevisionId"),
                        dirty_draft=bool(raw.get("dirtyDraft", False)),
                        expected_sha256=raw.get("expectedSha256"),
                        format_hint=raw.get("format"),
                        kind=raw.get("kind"),
                        source=str(raw.get("source") or "lumina"),
                        summary=raw.get("summary") if isinstance(raw.get("summary"), dict) else None,
                    )
                    stats["reconciled_deliveries"] += 1
                    continue
                except Exception:
                    active_pending_ops.add(op_id)
                    stats["unrecoverable_pending"] += 1
                    continue

            if ownership == "managed":
                # Check if canonical object was already published or source still exists
                relpath = raw.get("relpath")
                candidate_src: Path | None = None
                if isinstance(relpath, str) and (self.root / relpath).is_file():
                    candidate_src = self.root / relpath
                elif isinstance(source_path_str, str) and os.path.isfile(source_path_str):
                    candidate_src = Path(source_path_str)
                if candidate_src is not None:
                    try:
                        self.record_managed_delivery(
                            candidate_src,
                            via=via,
                            op_id=op_id,
                            title=raw.get("title"),
                            mode=str(raw.get("mode") or "flat"),
                            work_id=raw.get("workId"),
                            task_id=raw.get("taskId"),
                            project_id=raw.get("projectId"),
                            revision_id=raw.get("revisionId"),
                            base_revision_id=raw.get("baseRevisionId"),
                            dirty_draft=bool(raw.get("dirtyDraft", False)),
                            params_digest=raw.get("paramsDigest"),
                            slicer=raw.get("slicer"),
                            format_hint=raw.get("format"),
                            kind=raw.get("kind"),
                            source=str(raw.get("source") or "lumina"),
                            summary=raw.get("summary") if isinstance(raw.get("summary"), dict) else None,
                            dispatch_state="saved",
                        )
                        stats["reconciled_deliveries"] += 1
                        continue
                    except Exception:
                        active_pending_ops.add(op_id)
                        stats["unrecoverable_pending"] += 1
                        continue

            active_pending_ops.add(op_id)
            stats["unrecoverable_pending"] += 1

        # 3) Clean up stale 'publishing' object reservations with no active pending op
        def _clean_stale(conn: sqlite3.Connection) -> int:
            rows = conn.execute(
                "SELECT sha256, relpath, owner_op_id FROM object WHERE state = 'publishing'"
            ).fetchall()
            cleaned = 0
            for row in rows:
                owner = row["owner_op_id"]
                if owner and owner in active_pending_ops:
                    continue
                obj_file = self.root / row["relpath"]
                if obj_file.is_file():
                    conn.execute(
                        "UPDATE object SET state = 'ready', owner_op_id = NULL, updated_at = ? WHERE sha256 = ?",
                        (_utc_now_iso(), row["sha256"]),
                    )
                else:
                    conn.execute("DELETE FROM object WHERE sha256 = ?", (row["sha256"],))
                cleaned += 1
            return cleaned

        stats["cleared_stale_reservations"] = self._run_write_tx(_clean_stale)
        return stats

    def list_works(
        self,
        *,
        limit: int = 24,
        cursor_updated_at: str | None = None,
        cursor_id: str | None = None,
    ) -> dict[str, Any]:
        """Cursor-paginated query of works with latest asset and delivery counts."""
        bounded_limit = max(1, min(int(limit), 100))
        conn = self._connect()
        try:
            params: list[Any] = []
            where_clause = ""
            if cursor_updated_at and cursor_id:
                where_clause = "WHERE (w.updated_at < ? OR (w.updated_at = ? AND w.id < ?))"
                params.extend([cursor_updated_at, cursor_updated_at, cursor_id])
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
            items: list[dict[str, Any]] = []
            for row in page_rows:
                latest = conn.execute(
                    """
                    SELECT
                        a.id AS asset_id, a.kind, a.format, a.summary_json, a.thumbnail_relpath,
                        g.mode, d.via, d.dispatch_state, d.slicer, d.at AS last_delivered_at,
                        l.ownership, l.path, l.size, l.sha256
                    FROM generation g
                    JOIN edge e ON e.generation_id = g.id AND e.role = 'output'
                    JOIN asset a ON a.id = e.asset_id
                    LEFT JOIN delivery d ON d.generation_id = g.id AND d.asset_id = a.id
                    LEFT JOIN location l ON l.id = d.location_id
                    WHERE g.work_id = ?
                    ORDER BY g.created_at DESC, d.at DESC
                    LIMIT 1
                    """,
                    (row["id"],),
                ).fetchone()
                latest_dict = None
                if latest is not None:
                    latest_dict = {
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
                items.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "created_at": row["created_at"],
                        "updated_at": row["updated_at"],
                        "pinned": bool(row["pinned"]),
                        "version_count": int(row["version_count"]),
                        "delivery_count": int(row["delivery_count"]),
                        "latest": latest_dict,
                    }
                )

            next_cursor = None
            if has_more and page_rows:
                last = page_rows[-1]
                next_cursor = {"updated_at": last["updated_at"], "id": last["id"]}
            return {"items": items, "has_more": has_more, "next_cursor": next_cursor}
        finally:
            conn.close()

    def get_status(self) -> dict[str, Any]:
        """Return safe diagnostic status without leaking raw system secrets."""
        conn = self._connect()
        try:
            works = conn.execute("SELECT COUNT(*) FROM work").fetchone()[0]
            assets = conn.execute("SELECT COUNT(*) FROM asset").fetchone()[0]
            objects = conn.execute("SELECT COUNT(*), COALESCE(SUM(bytes), 0) FROM object WHERE state = 'ready'").fetchone()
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

    def create_backup(self, max_backups: int = 5) -> Path:
        """Create a consistent online SQLite backup in `backups/` and rotate older ones."""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target = self.backups_dir / f"index-{stamp}-{uuid.uuid4().hex[:8]}.sqlite3"
        src_conn = self._connect()
        dst_conn = sqlite3.connect(str(target))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()
        backups = sorted(self.backups_dir.glob("index-*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in backups[max_backups:]:
            try:
                stale.unlink()
            except OSError:
                pass
        return target
