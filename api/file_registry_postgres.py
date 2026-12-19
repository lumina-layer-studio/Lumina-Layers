"""Postgres-backed FileRegistry implementation for Phase A4.
Phase A4 的 Postgres 版 FileRegistry 实现。

The class mirrors :class:`api.file_registry.FileRegistry` and stores file
metadata in the A4 ``files`` table while keeping bytes/path handling on the
local filesystem.
该类与 :class:`api.file_registry.FileRegistry` 保持同一公开接口，将文件元数据
写入 A4 ``files`` 表，文件内容仍保留在本地文件系统。
"""

from __future__ import annotations

import errno
import os
import socket
import stat
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional, Tuple

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, Index, Integer, JSON, MetaData, Table, Text, delete, func, insert, or_, select, update
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Row
from sqlalchemy.exc import SQLAlchemyError

from api.file_paths import compute_fd_sha256, compute_file_sha256
from api.file_registry import BoundReadLease, FileIdentityMismatchError, FileRegistry, SourceFileUnreadableError
from api.postgres_db import create_engine_from_env
from api.structured_logging import get_logger

_log = get_logger(__name__)


_METADATA = MetaData()
_FILES = Table(
    "files",
    _METADATA,
    Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    Column("session_id", postgresql.UUID(as_uuid=True), nullable=True),
    Column("owner_id", Text, nullable=True),
    Column("storage_kind", Text, nullable=False),
    Column("storage_key", Text, nullable=False),
    Column("physical_path", Text),
    Column("physical_key", Text),
    Column("content_sha256", Text, nullable=True),
    Index("idx_files_physical_key", "physical_key"),
    Column("pending_unlinks", JSON),
    Index("idx_files_physical_path", "physical_path"),
    Column("filename", Text, nullable=False),
    Column("lifecycle", Text, nullable=False),
    Column("delete_on_cleanup", Boolean, nullable=False),
    Column("is_public", Boolean, nullable=False),
    Column("purpose", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=True),
    Column("ttl_seconds", Integer, nullable=True),
    CheckConstraint("storage_kind IN ('local', 's3')"),
    CheckConstraint("lifecycle IN ('session_bound', 'ephemeral', 'shared_cache')"),
)
_SESSIONS = Table(
    "sessions",
    _METADATA,
    Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
)
_SESSION_ID_NAMESPACE = uuid.UUID("0e4c9b87-4e0f-43b4-9d65-76e8c0f08d17")


class PostgresFileRegistryBackend(FileRegistry):
    """Postgres-backed drop-in replacement for ``FileRegistry``.
    ``FileRegistry`` 的 Postgres 后端替身。

    Args:
        engine: Optional pre-built SQLAlchemy engine, mainly for tests.
            可选的 SQLAlchemy engine，主要用于测试。
    """

    def __init__(self, engine: Any | None = None) -> None:
        self._lock = threading.Lock()
        self._path_locks = [threading.Lock() for _ in range(64)]
        self._local_leases: dict[str, int] = {}
        self._local_pending_unlinks: dict[str, set[str]] = {}
        self._lease_ttl_seconds: int = 600
        self._lease_heartbeat_seconds: float = 60.0
        if engine is not None:
            self._engine = engine
            return
        try:
            self._engine = create_engine_from_env()
        except Exception as exc:  # noqa: BLE001 — escalation boundary for Postgres init
            _log.error(
                "Postgres file registry backend init failed",
                extra={
                    "event": "postgres_file_registry_init_failed",
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                    "dependency": "postgres",
                },
            )
            raise

    @staticmethod
    def _raise_if_missing_digest_column(exc: SQLAlchemyError) -> None:
        """Raise an explicit schema-migration error instead of silently dropping content_sha256."""
        msg = str(exc).lower()
        if "content_sha256" in msg and (
            "does not exist" in msg
            or "no such column" in msg
            or "no column named" in msg
            or "undefinedcolumn" in msg
        ):
            raise RuntimeError(
                "Database table 'files' is missing required column 'content_sha256'. "
                "Run Alembic migration 006 ('alembic upgrade head') before starting the service."
            ) from exc

    def register_path(
        self,
        session_id: str,
        path: str,
        filename: Optional[str] = None,
        ttl_seconds: Optional[int] = None,
        is_public: bool = True,
        purpose: Optional[str] = None,
    ) -> str:
        """注册磁盘文件，返回 file_id。"""
        file_id = uuid.uuid4()
        if filename is None:
            filename = os.path.basename(path)
        now = self._now()
        expires_at = self._expiry_from(now, ttl_seconds) if ttl_seconds is not None else None
        session_uuid = self._session_uuid(session_id)
        delete_on_cleanup = self._should_delete_path(path)
        lifecycle = "ephemeral" if ttl_seconds is not None else "session_bound"
        with self._engine.begin() as conn:
            key = self._path_key(path)
            self._lock_path(conn, key)
            self._require_current_file(path, key)
            try:
                content_sha256: str | None = compute_file_sha256(path, expected_key=key)
            except FileNotFoundError:
                content_sha256 = None
            if not self._session_exists(conn, session_uuid):
                session_uuid_for_fk = None
            else:
                session_uuid_for_fk = session_uuid
            values: dict[str, Any] = {
                "id": file_id,
                "session_id": session_uuid_for_fk,
                "owner_id": session_id,
                "storage_kind": "local",
                "storage_key": path,
                "physical_path": os.path.normcase(os.path.realpath(path)),
                "physical_key": key,
                "content_sha256": content_sha256,
                "filename": filename,
                "lifecycle": lifecycle,
                "delete_on_cleanup": delete_on_cleanup,
                "is_public": bool(is_public),
                "purpose": purpose,
                "created_at": now,
                "expires_at": expires_at,
                "ttl_seconds": ttl_seconds,
            }
            try:
                conn.execute(insert(_FILES).values(**values))
            except SQLAlchemyError as exc:
                self._raise_if_missing_digest_column(exc)
                raise
        return str(file_id)

    def resolve(self, file_id: str) -> Optional[Tuple[str, str]]:
        """解析 file_id，返回 (path, filename) 或 None。"""
        file_uuid = self._file_uuid_or_none(file_id)
        if file_uuid is None:
            return None
        now = self._now()
        with self._engine.begin() as conn:
            row = self._select_file(conn, file_uuid)
        if row is None:
            return None
        entry = self._entry_from_row(row)
        path = entry["path"]
        filename = entry["filename"]
        expires_at = entry.get("expires_at")
        ttl_seconds = entry.get("ttl_seconds")

        if expires_at is not None and self._timestamp(now) >= float(expires_at):
            self._cleanup_entries([file_id], expired_only=True)
            return None

        if not os.path.exists(path) or (row.physical_key or self._path_key(path)) != self._path_key(path):
            self._cleanup_entries([file_id])
            return None

        if ttl_seconds is not None:
            with self._engine.begin() as conn:
                conn.execute(
                    update(_FILES)
                    .where(_FILES.c.id == file_uuid)
                    .where(_FILES.c.storage_key == path)
                    .values(expires_at=self._expiry_from(now, int(ttl_seconds)))
                )
        return path, filename

    def get_entry(self, file_id: str) -> dict | None:
        """Return a shallow copy of a registry entry.
        返回指定条目的只读浅拷贝。
        """
        file_uuid = self._file_uuid_or_none(file_id)
        if file_uuid is None:
            return None
        with self._engine.begin() as conn:
            row = self._select_file(conn, file_uuid)
            if row is None:
                return None
            return self._entry_from_row(row)

    def set_purpose(self, file_id: str, purpose: Optional[str]) -> bool:
        """Update the purpose metadata for one registered file.
        更新单个注册文件的 purpose 元数据。
        """
        file_uuid = self._file_uuid_or_none(file_id)
        if file_uuid is None:
            return False
        with self._engine.begin() as conn:
            result = conn.execute(
                update(_FILES).where(_FILES.c.id == file_uuid).values(purpose=purpose)
            )
            return int(result.rowcount or 0) > 0

    def detach_files(self, file_ids: set[str], ttl_seconds: int) -> int:
        """Detach files from their owning session and assign an expiry.
        将文件从所属 session 解绑，并设置过期时间。
        """
        file_uuids = [
            value for value in (self._file_uuid_or_none(fid) for fid in file_ids) if value is not None
        ]
        if not file_uuids:
            return 0
        now = self._now()
        with self._engine.begin() as conn:
            result = conn.execute(
                update(_FILES)
                .where(_FILES.c.id.in_(file_uuids))
                .values(
                    session_id=None,
                    owner_id=None,
                    lifecycle="ephemeral",
                    ttl_seconds=ttl_seconds,
                    expires_at=self._expiry_from(now, ttl_seconds),
                )
            )
            return int(result.rowcount or 0)

    def get_session_entries(self, session_id: str) -> dict[str, dict]:
        """Return shallow copies of all entries owned by a session.
        返回指定 session 拥有的所有条目的浅拷贝。
        """
        with self._engine.begin() as conn:
            try:
                rows = conn.execute(select(*_FILES.c).where(self._owner_clause(session_id))).all()
            except SQLAlchemyError as exc:
                self._raise_if_missing_digest_column(exc)
                raise
            return {str(row._mapping["id"]): self._entry_from_row(row) for row in rows}

    def cleanup_expired(self) -> int:
        """删除所有已过期条目及磁盘文件，返回清理数量（保留状态未知的 slicer_working_copy）。"""
        now = self._now()
        with self._engine.begin() as conn:
            rows = conn.execute(
                select(_FILES.c.id)
                .where(_FILES.c.expires_at.is_not(None))
                .where(_FILES.c.expires_at <= now)
                .where(or_(_FILES.c.purpose.is_(None), _FILES.c.purpose != "slicer_working_copy"))
            ).all()
            file_ids = [str(row._mapping["id"]) for row in rows]
        return self._cleanup_entries(file_ids, expired_only=True)

    def cleanup_session(self, session_id: str) -> int:
        """Clean up all registered files for a session and delete from disk.
        清理指定 session 的所有注册文件并删除磁盘文件，返回清理数量。
        """
        with self._engine.begin() as conn:
            rows = conn.execute(select(_FILES.c.id).where(self._owner_clause(session_id))).all()
            file_ids = [str(row._mapping["id"]) for row in rows]
        return self._cleanup_entries(file_ids, expire_failed_session_bound=True)

    def cleanup_session_except(self, session_id: str, keep_file_ids: set[str] | None = None) -> int:
        """Delete all registered files for a session except those in *keep_file_ids*.
        删除指定 session 的注册文件（保留 keep_file_ids 中的），返回清理数量。
        """
        keep_file_ids = keep_file_ids or set()
        keep_uuids = {value for value in (self._file_uuid_or_none(fid) for fid in keep_file_ids) if value is not None}
        with self._engine.begin() as conn:
            query = select(_FILES.c.id).where(self._owner_clause(session_id))
            if keep_uuids:
                query = query.where(_FILES.c.id.not_in(keep_uuids))
            rows = conn.execute(query).all()
            file_ids = [str(row._mapping["id"]) for row in rows]
        return self._cleanup_entries(file_ids, expire_failed_session_bound=True)

    def cleanup_file(self, file_id: str) -> int:
        """Clean up one registered file and delete it from disk.
        清理单个注册文件并删除磁盘文件。
        """
        return self._cleanup_entries([file_id], expire_failed_session_bound=True)

    def clear_all(self, *, include_slicer_working_copies: bool = False) -> int:
        """清除所有注册文件并删除磁盘文件，返回清理数量（默认保留状态未知的切片副本与活跃读租约）。"""
        now = self._now()
        with self._engine.begin() as conn:
            query = select(_FILES.c.id).where(
                or_(
                    _FILES.c.purpose.is_(None),
                    _FILES.c.purpose != "read_lease",
                    _FILES.c.expires_at.is_(None),
                    _FILES.c.expires_at <= now,
                )
            )
            if not include_slicer_working_copies:
                query = query.where(
                    or_(_FILES.c.purpose.is_(None), _FILES.c.purpose != "slicer_working_copy")
                )
            rows = conn.execute(query).all()
            file_ids = [str(row._mapping["id"]) for row in rows]
        return self._cleanup_entries(file_ids)

    def cleanup_slicer_working_copies(self) -> int:
        """显式整理无活租约的切片器工作副本（仅由用户或归档维护显式触发）。"""
        with self._engine.begin() as conn:
            rows = conn.execute(
                select(_FILES.c.id).where(_FILES.c.purpose == "slicer_working_copy")
            ).all()
            file_ids = [str(row._mapping["id"]) for row in rows]
        return self._cleanup_entries(file_ids)

    def dispose(self) -> None:
        """Dispose the underlying SQLAlchemy engine.
        释放底层 SQLAlchemy engine。

        Best-effort: dispose failures are logged at WARNING but never
        re-raised, so callers in shutdown paths can keep tearing down
        other resources.
        尽力清理: 释放失败仅 WARNING 记录, 不再抛, 以免阻塞后续 shutdown.
        """
        try:
            self._engine.dispose()
        except Exception as exc:  # noqa: BLE001 — best-effort cleanup boundary
            _log.warning(
                "Postgres file registry backend dispose failed",
                extra={
                    "event": "postgres_file_registry_dispose_failed",
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                    "dependency": "postgres",
                },
            )

    @staticmethod
    def _lock_path(conn: Any, path: str) -> None:
        if conn.dialect.name == "postgresql":
            conn.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(path, 0))))

    def _reference_rows(self, conn: Any, keys: set[str], exclude: uuid.UUID | None = None):
        if not keys:
            return
        query = select(_FILES.c.id, _FILES.c.storage_key, _FILES.c.physical_key, _FILES.c.pending_unlinks).where(
            _FILES.c.storage_kind == "local",
            or_(_FILES.c.physical_key.in_(keys), _FILES.c.physical_key.is_(None)),
        )
        if exclude is not None:
            query = query.where(_FILES.c.id != exclude)
        for row in conn.execute(query):
            key = row.physical_key or self._path_key(row.storage_key)
            if key in keys:
                yield key, row

    @staticmethod
    def _lease_owner_id() -> str:
        return f"host:{socket.gethostname()}:pid:{os.getpid()}"

    @staticmethod
    def _is_local_owner_alive(owner_id: str | None) -> bool:
        if not owner_id or not isinstance(owner_id, str):
            return False
        prefix = f"host:{socket.gethostname()}:pid:"
        if not owner_id.startswith(prefix):
            return False
        try:
            pid = int(owner_id[len(prefix):])
        except ValueError:
            return False
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False

    @contextmanager
    def read_lease(
        self,
        path: str,
        *,
        file_id: str | None = None,
        expected_key: str | None = None,
        expected_sha256: str | None = None,
    ) -> Iterator[BoundReadLease]:
        """Hold a cross-instance DB-backed read lease on *path* bound to its physical key and digest.

        Holds the PostgreSQL advisory lock across entry verification AND final unlinking,
        and renews ``expires_at`` via a background heartbeat so long reads never expire prematurely.
        """
        file_uuid: uuid.UUID | None = None
        effective_sha256 = expected_sha256
        if file_id is not None:
            file_uuid = self._file_uuid_or_none(file_id)
            if file_uuid is None:
                raise FileNotFoundError(f"Registered file {file_id} is invalid")
            with self._engine.begin() as conn:
                row = self._select_file(conn, file_uuid)
            if row is None:
                raise FileNotFoundError(f"Registered file {file_id} is no longer available")
            registered_key = row.physical_key or self._path_key(str(row._mapping["storage_key"]))
            registered_sha256 = row._mapping.get("content_sha256")
            if expected_key is not None and registered_key != expected_key:
                raise FileIdentityMismatchError(
                    f"Registered file {file_id} physical identity mismatch"
                )
            if (
                expected_sha256 is not None
                and registered_sha256 is not None
                and registered_sha256 != expected_sha256
            ):
                raise FileIdentityMismatchError(
                    f"Registered file {file_id} content digest mismatch"
                )
            key = registered_key
            effective_sha256 = registered_sha256 or expected_sha256
            if not isinstance(effective_sha256, str) or not effective_sha256.strip():
                raise FileIdentityMismatchError(
                    f"Registered file {file_id} is missing a verified content digest; regenerate and retry"
                )
        elif expected_key is not None:
            key = expected_key
        else:
            key = self._path_key(path)

        lease_uuid = uuid.uuid4()
        now = self._now()
        lease_ttl_seconds = max(1, int(self._lease_ttl_seconds))
        owner_id = self._lease_owner_id()
        bound_fd: int | None = None

        with self._path_lock(key):
            with self._lock:
                self._local_leases[key] = self._local_leases.get(key, 0) + 1
            try:
                with self._engine.begin() as conn:
                    self._lock_path(conn, key)
                    if file_uuid is not None:
                        current_row = self._select_file(conn, file_uuid)
                        if current_row is None:
                            raise FileNotFoundError(
                                f"Registered file {file_id} was removed before read lease"
                            )
                        current_key = current_row.physical_key or self._path_key(
                            str(current_row._mapping["storage_key"])
                        )
                        if current_key != key:
                            raise FileIdentityMismatchError(
                                f"Registered file {file_id} changed identity before read lease"
                            )
                        current_sha256 = current_row._mapping.get("content_sha256")
                        if (
                            effective_sha256 is not None
                            and current_sha256 is not None
                            and current_sha256 != effective_sha256
                        ):
                            raise FileIdentityMismatchError(
                                f"Registered file {file_id} changed digest before read lease"
                            )
                        if effective_sha256 is None:
                            effective_sha256 = current_sha256
                        if not isinstance(effective_sha256, str) or not effective_sha256.strip():
                            raise FileIdentityMismatchError(
                                f"Registered file {file_id} is missing a verified content digest; regenerate and retry"
                            )
                    open_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
                    try:
                        bound_fd = os.open(path, open_flags)
                    except FileNotFoundError:
                        raise
                    except OSError as exc:
                        if isinstance(exc, PermissionError) or exc.errno in (errno.EACCES, errno.EPERM):
                            if key.startswith("inode:") and self._path_key(path) != key:
                                raise FileIdentityMismatchError(
                                    f"Source file at {path} was replaced by an unreadable file"
                                ) from exc
                            raise SourceFileUnreadableError(
                                f"Source file at {path} is not readable"
                            ) from exc
                        raise
                    st = os.fstat(bound_fd)
                    if not stat.S_ISREG(st.st_mode):
                        raise FileIdentityMismatchError(f"Source path {path} is not a regular file")
                    if key.startswith("inode:") and f"inode:{st.st_dev}:{st.st_ino}" != key:
                        raise FileIdentityMismatchError(
                            f"Source file at {path} was replaced before read lease"
                        )
                    self._require_current_file(path, key)
                    if effective_sha256 is not None:
                        try:
                            actual_sha256 = compute_fd_sha256(bound_fd)
                        except ValueError as exc:
                            raise FileIdentityMismatchError(
                                f"Source file at {path} changed while verifying digest"
                            ) from exc
                        if actual_sha256 != effective_sha256:
                            raise FileIdentityMismatchError(
                                f"Source file at {path} was modified in place before read lease"
                            )
                        post_st = os.fstat(bound_fd)
                        if key.startswith("inode:") and f"inode:{post_st.st_dev}:{post_st.st_ino}" != key:
                            raise FileIdentityMismatchError(
                                f"Source file at {path} physical identity changed after digest check"
                            )
                    lease_values: dict[str, Any] = {
                        "id": lease_uuid,
                        "session_id": None,
                        "owner_id": owner_id,
                        "storage_kind": "local",
                        "storage_key": path,
                        "physical_path": os.path.normcase(os.path.realpath(path)),
                        "physical_key": key,
                        "content_sha256": effective_sha256,
                        "pending_unlinks": [],
                        "filename": os.path.basename(path) or "lease",
                        "lifecycle": "ephemeral",
                        "delete_on_cleanup": False,
                        "is_public": False,
                        "purpose": "read_lease",
                        "created_at": now,
                        "expires_at": self._expiry_from(now, lease_ttl_seconds),
                        "ttl_seconds": lease_ttl_seconds,
                    }
                    try:
                        conn.execute(insert(_FILES).values(**lease_values))
                    except SQLAlchemyError as exc:
                        self._raise_if_missing_digest_column(exc)
                        raise
            except BaseException:
                if bound_fd is not None:
                    try:
                        os.close(bound_fd)
                    except OSError:
                        pass
                    bound_fd = None
                with self._lock:
                    count = self._local_leases.get(key, 0)
                    if count <= 1:
                        self._local_leases.pop(key, None)
                    else:
                        self._local_leases[key] = count - 1
                raise

        stop_heartbeat = threading.Event()
        heartbeat_interval = max(0.05, min(float(self._lease_heartbeat_seconds), lease_ttl_seconds / 3.0))

        def _heartbeat_loop() -> None:
            while not stop_heartbeat.wait(heartbeat_interval):
                try:
                    renew_now = self._now()
                    with self._engine.begin() as conn:
                        conn.execute(
                            update(_FILES)
                            .where(_FILES.c.id == lease_uuid)
                            .values(expires_at=self._expiry_from(renew_now, lease_ttl_seconds))
                        )
                except Exception:
                    # Best-effort renewal; local PID liveness also protects same-host leases
                    pass

        heartbeat_thread = threading.Thread(
            target=_heartbeat_loop,
            name=f"pg-lease-heartbeat-{lease_uuid.hex[:8]}",
            daemon=True,
        )
        heartbeat_thread.start()

        try:
            yield BoundReadLease(
                path=path,
                physical_key=key,
                fd=bound_fd,
                content_sha256=effective_sha256,
            )
        finally:
            if bound_fd is not None:
                try:
                    os.close(bound_fd)
                except OSError:
                    pass
            stop_heartbeat.set()
            pending_to_unlink: set[str] = set()
            with self._path_lock(key):
                with self._lock:
                    count = self._local_leases.get(key, 0)
                    if count <= 1:
                        self._local_leases.pop(key, None)
                        local_deferred = self._local_pending_unlinks.pop(key, None)
                        if local_deferred:
                            pending_to_unlink.update(local_deferred)
                        still_locally_leased = False
                    else:
                        self._local_leases[key] = count - 1
                        still_locally_leased = True

                with self._engine.begin() as conn:
                    self._lock_path(conn, key)
                    lease_row = self._select_file(conn, lease_uuid)
                    if lease_row is not None:
                        db_pending = set(lease_row._mapping["pending_unlinks"] or ())
                        pending_to_unlink.update(db_pending)
                    sibling = next(self._reference_rows(conn, {key}, exclude=lease_uuid), None)
                    if sibling and pending_to_unlink:
                        other = sibling[1]
                        conn.execute(
                            update(_FILES)
                            .where(_FILES.c.id == other.id)
                            .values(
                                pending_unlinks=sorted(
                                    pending_to_unlink.union(other.pending_unlinks or ())
                                ),
                            )
                        )
                    elif still_locally_leased and pending_to_unlink:
                        with self._lock:
                            self._local_pending_unlinks.setdefault(key, set()).update(pending_to_unlink)
                    elif pending_to_unlink:
                        # Strictly unlink WHILE STILL HOLDING pg_advisory_xact_lock so no concurrent
                        # read_lease / register_path can attach to a file that is about to be unlinked!
                        self._unlink_registered_names(pending_to_unlink, key)
                    conn.execute(delete(_FILES).where(_FILES.c.id == lease_uuid))

    def try_delete_unreferenced(self, path: str) -> bool:
        """Delete *path* only when unprotected and unreferenced by both local leases and DB."""
        if not self._should_delete_path(path):
            return False
        key = self._path_key(path)
        with self._path_lock(key):
            with self._lock:
                if key in self._local_leases:
                    self._local_pending_unlinks.setdefault(key, set()).add(path)
                    return False
            with self._engine.begin() as conn:
                self._lock_path(conn, key)
                sibling = next(self._reference_rows(conn, {key}), None)
                if sibling:
                    owner = sibling[1]
                    pending = set(owner.pending_unlinks or ())
                    if path not in pending:
                        conn.execute(update(_FILES).where(_FILES.c.id == owner.id).values(
                            pending_unlinks=sorted(pending | {path}),
                        ))
                    return False
                if os.path.exists(path) and self._path_key(path) != key:
                    return False
                return self._delete_path_with_key(path, key)

    def unlink_if_unreferenced(self, path: str, *, expected_key: str | None = None) -> bool:
        key = expected_key or self._path_key(path)
        with self._path_lock(key):
            with self._lock:
                if key in self._local_leases:
                    self._local_pending_unlinks.setdefault(key, set()).add(path)
                    return True
            with self._engine.begin() as conn:
                self._lock_path(conn, key)
                sibling = next(self._reference_rows(conn, {key}), None)
                if sibling:
                    owner = sibling[1]
                    pending = set(owner.pending_unlinks or ())
                    if path not in pending:
                        conn.execute(update(_FILES).where(_FILES.c.id == owner.id).values(
                            pending_unlinks=sorted(pending | {path}),
                        ))
                    return True
                return self._unlink_registered_names({path}, key)

    def referenced_paths(self, candidates: set[str]) -> set[str]:
        by_path = {path: self._path_key(path) for path in candidates}
        with self._lock:
            local_refs = set(self._local_leases.keys())
        with self._engine.begin() as conn:
            referenced = local_refs | {key for key, _ in self._reference_rows(conn, set(by_path.values()))}
        return {path for path, key in by_path.items() if key in referenced}

    def _cleanup_entries(
        self, file_ids: list[str], expire_failed_session_bound: bool = False, expired_only: bool = False,
    ) -> int:
        removed = 0
        for file_id in file_ids:
            file_uuid = self._file_uuid_or_none(file_id)
            if file_uuid is None:
                continue
            with self._engine.begin() as conn:
                row = self._select_file(conn, file_uuid)
                if row is None:
                    continue
                path = str(row._mapping["storage_key"])
                key = row.physical_key or self._path_key(path)
                self._lock_path(conn, key)
                row = self._select_file(conn, file_uuid)
                if row is None:
                    continue
                entry = self._entry_from_row(row)
                if expired_only and (entry["expires_at"] is None or entry["expires_at"] > self._timestamp(self._now())):
                    continue
                if entry.get("purpose") == "read_lease" and self._is_local_owner_alive(row._mapping["owner_id"]):
                    # Active read lease held by a live local process: refresh expiry and NEVER evict!
                    conn.execute(
                        update(_FILES)
                        .where(_FILES.c.id == file_uuid)
                        .values(expires_at=self._expiry_from(self._now(), max(1, int(self._lease_ttl_seconds))))
                    )
                    continue
                owned = set(row._mapping["pending_unlinks"] or ())
                if entry["delete_on_cleanup"]:
                    owned.add(path)
                with self._lock:
                    locally_leased = key in self._local_leases
                    if locally_leased and owned:
                        self._local_pending_unlinks.setdefault(key, set()).update(owned)
                sibling = next(self._reference_rows(conn, {key}, exclude=file_uuid), None)
                if sibling and owned:
                    other = sibling[1]
                    conn.execute(update(_FILES).where(_FILES.c.id == other.id).values(
                        pending_unlinks=sorted(owned.union(other.pending_unlinks or ())),
                    ))
                if locally_leased or sibling or self._unlink_registered_names(owned, key):
                    conn.execute(delete(_FILES).where(_FILES.c.id == file_uuid))
                    removed += 1
                elif expire_failed_session_bound and entry["lifecycle"] == "session_bound":
                    conn.execute(update(_FILES).where(_FILES.c.id == file_uuid).values(expires_at=self._now()))
        return removed

    def _select_file(self, conn: Any, file_uuid: uuid.UUID) -> Row[Any] | None:
        try:
            return conn.execute(select(*_FILES.c).where(_FILES.c.id == file_uuid)).first()
        except SQLAlchemyError as exc:
            self._raise_if_missing_digest_column(exc)
            raise

    def _entry_from_row(self, row: Any) -> dict:
        mapping = row._mapping
        created_at = mapping["created_at"]
        expires_at = mapping["expires_at"]
        session_id = mapping["owner_id"] or mapping["session_id"]
        return {
            "path": str(mapping["storage_key"]),
            "filename": str(mapping["filename"]),
            "session_id": str(session_id) if session_id is not None else None,
            "created_at": self._timestamp(created_at),
            "expires_at": self._timestamp(expires_at) if expires_at is not None else None,
            "ttl_seconds": mapping["ttl_seconds"],
            "lifecycle": str(mapping["lifecycle"]),
            "delete_on_cleanup": bool(mapping["delete_on_cleanup"]),
            "is_public": bool(mapping["is_public"]),
            "purpose": mapping["purpose"],
            "physical_key": mapping["physical_key"],
            "content_sha256": mapping.get("content_sha256"),
        }

    def _session_exists(self, conn: Any, session_uuid: uuid.UUID) -> bool:
        return conn.execute(select(_SESSIONS.c.id).where(_SESSIONS.c.id == session_uuid)).first() is not None

    def _owner_clause(self, session_id: str):
        session_uuid = self._session_uuid(session_id)
        return or_(_FILES.c.owner_id == session_id, _FILES.c.session_id == session_uuid)

    def _session_uuid(self, session_id: str) -> uuid.UUID:
        try:
            return uuid.UUID(str(session_id))
        except (TypeError, ValueError):
            return uuid.uuid5(_SESSION_ID_NAMESPACE, str(session_id))

    def _file_uuid_or_none(self, file_id: str) -> uuid.UUID | None:
        try:
            return uuid.UUID(str(file_id))
        except (TypeError, ValueError):
            return None

    def _now(self) -> datetime:
        return datetime.fromtimestamp(time.time(), tz=timezone.utc)

    def _expiry_from(self, now: datetime, ttl_seconds: int | None) -> datetime | None:
        if ttl_seconds is None:
            return None
        return now + timedelta(seconds=ttl_seconds)

    def _timestamp(self, value: datetime) -> float:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
