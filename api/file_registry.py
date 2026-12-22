import errno
import logging
import os
import stat
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional, Tuple

from api.file_paths import compute_fd_sha256, compute_file_sha256, physical_file_key
from config import MATERIALS_DIR, TEMP_DIR
from core.library.paths import is_protected_library_path

_log = logging.getLogger(__name__)
_TRASH_DIR_LOCK = threading.Lock()


class FileIdentityMismatchError(FileNotFoundError):
    """Raised when a registered file path was replaced or modified in place."""


class SourceFileUnreadableError(PermissionError):
    """Raised when a registered source file cannot be opened due to permissions."""


@dataclass(frozen=True)
class BoundReadLease:
    """Verified read-lease handle bound to the opened file descriptor, physical key, and content digest."""

    path: str
    physical_key: str
    fd: int | None = None
    content_sha256: str | None = None


def _write_all(fd: int, data: bytes) -> None:
    """Write all bytes to a raw file descriptor, retrying short writes."""
    view = memoryview(data)
    offset = 0
    while offset < len(view):
        written = os.write(fd, view[offset:])
        if written <= 0:
            raise OSError("Failed to write file registry bytes")
        offset += written


class FileRegistry:
    """文件注册表，管理生成文件的 UUID 映射。

    支持两种注册方式：
    1. register_path(session_id, path, filename) — 注册磁盘文件路径
    2. register_bytes(session_id, data, filename) — 注册内存字节流（保存为临时文件）
    """

    def __init__(self) -> None:
        self._registry: dict[str, dict] = {}
        # {file_id: {path, filename, session_id, created_at, expires_at, lifecycle}}
        self._path_references: dict[str, int] = {}
        self._pending_unlinks: dict[str, set[str]] = {}
        self._lock = threading.Lock()
        self._path_locks = [threading.Lock() for _ in range(64)]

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
        file_id = str(uuid.uuid4())
        if filename is None:
            filename = os.path.basename(path)
        now = time.time()
        expires_at = (now + ttl_seconds) if ttl_seconds is not None else None
        delete_on_cleanup = self._should_delete_path(path)
        key = self._path_key(path)
        with self._path_lock(key), self._lock:
            self._require_current_file(path, key)
            try:
                content_sha256: str | None = compute_file_sha256(path, expected_key=key)
            except FileNotFoundError:
                content_sha256 = None
            self._path_references[key] = self._path_references.get(key, 0) + 1
            self._registry[file_id] = {
                "path": path,
                "_path_key": key,
                "content_sha256": content_sha256,
                "filename": filename,
                "session_id": session_id,
                "created_at": now,
                "expires_at": expires_at,
                "ttl_seconds": ttl_seconds,
                "lifecycle": "ephemeral" if ttl_seconds is not None else "session_bound",
                "delete_on_cleanup": delete_on_cleanup,
                "is_public": bool(is_public),
                "purpose": purpose,
            }
        return file_id

    def bind_library_preview(self, file_id: str, path: str) -> None:
        """Own a worker-created GLB for exactly the lifetime of its download, without a URL."""
        key = self._path_key(path)
        with self._path_lock(key):
            digest = compute_file_sha256(path, expected_key=key)
            with self._lock:
                entry = self._registry[file_id]
                if not entry["content_sha256"] or "library_preview" in entry:
                    raise ValueError("Missing or already bound download")
                entry["library_preview"] = (path, key, digest)
                self._path_references[key] = self._path_references.get(key, 0) + 1

    def register_bytes(
        self,
        session_id: str,
        data: bytes,
        filename: str,
        ttl_seconds: Optional[int] = None,
        is_public: bool = True,
        purpose: Optional[str] = None,
    ) -> str:
        """Register bytes as a temporary file and return its file id.

        将字节流写入临时文件并注册，返回对应的 file_id。

        Args:
            session_id: Owner session or stateless export id.
                所属 session 或无状态导出的归属 id。
            data: File bytes to persist temporarily.
                需要临时保存的文件字节。
            filename: Download filename exposed through ``/api/files``.
                通过 ``/api/files`` 暴露的下载文件名。
            ttl_seconds: Optional TTL for ephemeral files.
                可选的临时文件存活时间。
            is_public: Whether the registered file is publicly downloadable.
                注册文件是否可公开下载。
            purpose: Optional semantic purpose label for the file.
                可选的文件用途标签。

        Returns:
            str: Registered file id. (注册后的 file_id。)
        """
        import tempfile

        suffix = os.path.splitext(filename)[1] or ".bin"
        fd, path = tempfile.mkstemp(suffix=suffix, dir=TEMP_DIR)
        try:
            try:
                _write_all(fd, data)
            finally:
                os.close(fd)
            return self.register_path(
                session_id=session_id,
                path=path,
                filename=filename,
                ttl_seconds=ttl_seconds,
                is_public=is_public,
                purpose=purpose,
            )
        except Exception:
            try:
                os.unlink(path)
            except OSError:
                pass
            raise

    def resolve(self, file_id: str) -> Optional[Tuple[str, str]]:
        """解析 file_id，返回 (path, filename) 或 None。"""
        now = time.time()
        with self._lock:
            entry = self._registry.get(file_id)
            if entry is None:
                return None
            path = entry["path"]
            key = entry["_path_key"]
            expires_at = entry.get("expires_at")

        if expires_at is not None and now >= expires_at:
            self._cleanup_entries([file_id], expired_only=True)
            return None

        if not os.path.exists(path) or key != self._path_key(path):
            self._cleanup_entries([file_id])
            return None

        with self._lock:
            current = self._registry.get(file_id)
            if current is None or current.get("path") != path:
                return None
            current_ttl_seconds = current.get("ttl_seconds")
            if current_ttl_seconds is not None:
                current["expires_at"] = now + current_ttl_seconds
            return current["path"], current["filename"]

    def get_entry(self, file_id: str) -> dict | None:
        """Return a shallow copy of a registry entry.
        返回指定条目的只读浅拷贝。
        """
        with self._lock:
            entry = self._registry.get(file_id)
            if entry is None:
                return None
            return dict(entry)

    def set_purpose(self, file_id: str, purpose: Optional[str]) -> bool:
        """Update the purpose metadata for one registered file.
        更新单个注册文件的 purpose 元数据。
        """
        with self._lock:
            entry = self._registry.get(file_id)
            if entry is None:
                return False
            entry["purpose"] = purpose
            return True

    def detach_files(self, file_ids: set[str], ttl_seconds: int) -> int:
        """Detach files from their owning session and assign an expiry.
        将文件从所属 session 解绑，并设置过期时间。
        """
        if not file_ids:
            return 0
        now = time.time()
        expires_at = now + ttl_seconds
        detached = 0
        with self._lock:
            for file_id in file_ids:
                entry = self._registry.get(file_id)
                if entry is None:
                    continue
                entry["session_id"] = None
                entry["lifecycle"] = "ephemeral"
                entry["ttl_seconds"] = ttl_seconds
                entry["expires_at"] = expires_at
                detached += 1
        return detached

    def get_session_entries(self, session_id: str) -> dict[str, dict]:
        """Return shallow copies of all entries owned by a session.
        返回指定 session 拥有的所有条目的浅拷贝。
        """
        with self._lock:
            return {
                file_id: dict(entry)
                for file_id, entry in self._registry.items()
                if entry.get("session_id") == session_id
            }

    def cleanup_expired(self) -> int:
        """删除所有已过期条目及磁盘文件，返回清理数量（保留状态未知的 slicer_working_copy）。"""
        now = time.time()
        with self._lock:
            expired_ids = [
                fid
                for fid, entry in self._registry.items()
                if entry.get("purpose") != "slicer_working_copy"
                and entry.get("expires_at") is not None
                and now >= entry["expires_at"]
            ]
        return self._cleanup_entries(expired_ids, expired_only=True)

    def cleanup_session(self, session_id: str) -> int:
        """Clean up all registered files for a session and delete from disk.
        清理指定 session 的所有注册文件并删除磁盘文件，返回清理数量。
        """
        with self._lock:
            file_ids = [
                fid for fid, entry in self._registry.items() if entry["session_id"] == session_id
            ]
        return self._cleanup_entries(file_ids, expire_failed_session_bound=True)

    def cleanup_session_except(self, session_id: str, keep_file_ids: set[str] | None = None) -> int:
        """Delete all registered files for a session except those in *keep_file_ids*.
        删除指定 session 的注册文件（保留 keep_file_ids 中的），返回清理数量。
        """
        if keep_file_ids is None:
            keep_file_ids = set()
        with self._lock:
            file_ids = [
                fid
                for fid, entry in self._registry.items()
                if entry["session_id"] == session_id and fid not in keep_file_ids
            ]
        return self._cleanup_entries(file_ids, expire_failed_session_bound=True)

    def cleanup_file(self, file_id: str) -> int:
        """Clean up one registered file and delete it from disk.
        清理单个注册文件并删除磁盘文件。
        """
        return self._cleanup_entries([file_id], expire_failed_session_bound=True)

    def clear_all(self, *, include_slicer_working_copies: bool = False) -> int:
        """清除所有注册文件并删除磁盘文件，返回清理数量。

        默认保留状态未知的 ``slicer_working_copy`` 待显式整理（不按 TTL 静默清除）。
        """
        with self._lock:
            file_ids = [
                fid
                for fid, entry in self._registry.items()
                if include_slicer_working_copies or entry.get("purpose") != "slicer_working_copy"
            ]
        return self._cleanup_entries(file_ids)

    def cleanup_slicer_working_copies(self) -> int:
        """显式整理无活租约的切片器工作副本（仅由用户或归档维护显式触发）。"""
        with self._lock:
            file_ids = [
                fid
                for fid, entry in self._registry.items()
                if entry.get("purpose") == "slicer_working_copy"
            ]
        return self._cleanup_entries(file_ids)

    _path_key = staticmethod(physical_file_key)

    @staticmethod
    def _require_current_file(path: str, key: str) -> None:
        if not os.path.exists(path) or physical_file_key(path) != key:
            raise FileNotFoundError(path)

    def unlink_if_unreferenced(self, path: str) -> bool:
        """Release a session-owned name now, or defer it to the last live registration."""
        key = self._path_key(path)
        with self._path_lock(key):
            with self._lock:
                if key in self._path_references:
                    self._pending_unlinks.setdefault(key, set()).add(path)
                    return True
            return self._unlink_registered_names({path}, key)

    def _unlink_registered_names(self, paths: set[str], key: str) -> bool:
        # Delete only explicitly owned names. Never follow a link to unlink its target.
        for path in sorted(paths, key=lambda name: not os.path.islink(name)):
            if not self._should_delete_path(path):
                continue
            if not self._delete_path_with_key(path, key):
                return False
        return True

    def _delete_path_with_key(self, path: str, expected_key: str) -> bool:
        """Atomically stage-rename inside the parent dir_fd, verify inode identity, and unlink.

        P0-3: Never call ``os.remove(name)`` directly after ``stat(name)`` because a
        concurrent writer can swap ``name`` to a replacement file B in between.
        Instead, atomically rename ``name`` to a private same-directory trash name,
        verify ``(st_dev, st_ino)`` on the private name, unlink ONLY if it matches
        ``expected_key``, and otherwise restore B without overwriting any newer entry.
        """
        if not os.path.lexists(path):
            return True
        if "_delete_path" in self.__dict__ or type(self)._delete_path is not FileRegistry._delete_path:
            if os.path.exists(path) and self._path_key(path) != expected_key:
                return True
            return self._delete_path(path)
        supported = getattr(os, "supports_dir_fd", set())
        if (
            os.name != "nt"
            and hasattr(os, "O_DIRECTORY")
            and os.open in supported
            and os.stat in supported
            and os.rename in supported
            and os.unlink in supported
        ):
            parent = os.path.dirname(os.path.abspath(path))
            name = os.path.basename(os.path.abspath(path))
            if not name or name in {".", ".."}:
                return False
            dir_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
            try:
                dir_fd = os.open(parent, dir_flags)
            except FileNotFoundError:
                return True
            except OSError:
                return not os.path.lexists(path)
            try:
                parent_st = os.fstat(dir_fd)
                try:
                    st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                except FileNotFoundError:
                    return True
                if expected_key.startswith("inode:") and not stat.S_ISLNK(st.st_mode):
                    if f"inode:{st.st_dev}:{st.st_ino}" != expected_key:
                        return True  # A different file has already taken this name.

                # P0-3: Isolate pending unlinks inside a same-volume 0700 private trash subdirectory
                # bound by trash_fd (O_DIRECTORY | O_NOFOLLOW + uid/device/0700 verification).
                # Security contract & POSIX single-UID boundary:
                # - Protects against concurrent parent-directory writers (renaming/replacing files in
                #   the shared parent dir, pre-placing a same-named file in the parent dir, or planting
                #   a symlink at `.lumina-registry-trash`) and isolates cross-OS-user writers via 0700.
                # - POSIX provides no atomic `unlink-if-inode-matches` syscall; therefore, a malicious
                #   or out-of-protocol process running under the SAME OS UID with direct write access
                #   inside the private 0700 trash directory lies outside the single-UID OS boundary
                #   (same boundary as managed object commit and slicer handoff).
                trash_dir_name = ".lumina-registry-trash"
                with _TRASH_DIR_LOCK:
                    for _attempt in range(2):
                        trash_fd: int | None = None
                        try:
                            try:
                                os.mkdir(trash_dir_name, 0o700, dir_fd=dir_fd)
                            except FileExistsError:
                                pass
                            trash_fd = os.open(
                                trash_dir_name,
                                os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
                                dir_fd=dir_fd,
                            )
                            trash_dir_st = os.fstat(trash_fd)
                            if (
                                not stat.S_ISDIR(trash_dir_st.st_mode)
                                or trash_dir_st.st_dev != parent_st.st_dev
                                or (hasattr(os, "geteuid") and trash_dir_st.st_uid != os.geteuid())
                            ):
                                raise OSError("Private trash directory failed ownership/device verification")
                            if stat.S_IMODE(trash_dir_st.st_mode) != 0o700:
                                if hasattr(os, "fchmod"):
                                    os.fchmod(trash_fd, 0o700)
                                    trash_dir_st = os.fstat(trash_fd)
                                if stat.S_IMODE(trash_dir_st.st_mode) != 0o700:
                                    raise OSError("Private trash directory does not have exclusive 0700 permissions")
                        except OSError as exc:
                            if trash_fd is not None:
                                os.close(trash_fd)
                                trash_fd = None
                            _log.warning(
                                "Same-volume 0700 private trash directory unavailable under %s (%s); "
                                "preserving %s for housekeeping instead of blind unlink",
                                parent,
                                exc,
                                path,
                            )
                            return False

                        retry_trash_dir = False
                        try:
                            trash_name = f".lumina-unlink-{uuid.uuid4().hex}"
                            try:
                                os.rename(name, trash_name, src_dir_fd=dir_fd, dst_dir_fd=trash_fd)
                            except FileNotFoundError:
                                try:
                                    if os.fstat(trash_fd).st_nlink == 0 and _attempt == 0:
                                        retry_trash_dir = True
                                        continue
                                except OSError:
                                    pass
                                return True
                            except (PermissionError, OSError):
                                return not os.path.lexists(path)

                            try:
                                trash_st = os.stat(trash_name, dir_fd=trash_fd, follow_symlinks=False)
                            except FileNotFoundError:
                                return True

                            matches_expected = False
                            if expected_key.startswith("inode:"):
                                if stat.S_ISLNK(trash_st.st_mode):
                                    trash_full = os.path.join(parent, trash_dir_name, trash_name)
                                    matches_expected = (not os.path.exists(trash_full)) or self._path_key(trash_full) == expected_key
                                else:
                                    matches_expected = f"inode:{trash_st.st_dev}:{trash_st.st_ino}" == expected_key
                            else:
                                trash_full = os.path.join(parent, trash_dir_name, trash_name)
                                matches_expected = (not os.path.exists(trash_full)) or self._path_key(trash_full) == expected_key

                            if matches_expected:
                                try:
                                    os.remove(trash_name, dir_fd=trash_fd)
                                    return True
                                except FileNotFoundError:
                                    return True
                                except (PermissionError, OSError):
                                    if os.link in supported:
                                        try:
                                            os.link(trash_name, name, src_dir_fd=trash_fd, dst_dir_fd=dir_fd)
                                            os.unlink(trash_name, dir_fd=trash_fd)
                                        except OSError:
                                            pass
                                    return False

                            # Mismatch: a concurrent replacement file B occupied `name` right before rename!
                            # NEVER unlink B; attempt non-overwriting atomic restore via link+unlink.
                            restored = False
                            if os.link in supported:
                                try:
                                    os.link(trash_name, name, src_dir_fd=trash_fd, dst_dir_fd=dir_fd)
                                    try:
                                        os.unlink(trash_name, dir_fd=trash_fd)
                                    except OSError:
                                        pass
                                    restored = True
                                except FileExistsError:
                                    restored = False
                                except OSError:
                                    restored = False
                            if not restored:
                                _log.warning(
                                    "Preserved concurrent replacement file at private trash %s (original %s occupied)",
                                    os.path.join(parent, trash_dir_name, trash_name),
                                    path,
                                )
                            return True
                        finally:
                            os.close(trash_fd)
                            if not retry_trash_dir and os.rmdir in supported:
                                try:
                                    os.rmdir(trash_dir_name, dir_fd=dir_fd)
                                except OSError:
                                    pass
                    return False
            finally:
                os.close(dir_fd)

        if os.path.exists(path) and self._path_key(path) != expected_key:
            return True
        return self._delete_path(path)

    def _path_lock(self, key: str) -> threading.Lock:
        return self._path_locks[hash(key) % len(self._path_locks)]

    def _forget_locked(self, file_id: str, key: str) -> None:
        del self._registry[file_id]
        self._path_references[key] -= 1
        if self._path_references[key] == 0:
            del self._path_references[key]

    def try_delete_unreferenced(self, path: str) -> bool:
        """Delete *path* only when it is not protected and has no active lease or reference."""
        if not self._should_delete_path(path):
            return False
        key = self._path_key(path)
        with self._path_lock(key):
            with self._lock:
                if key in self._path_references:
                    self._pending_unlinks.setdefault(key, set()).add(path)
                    return False
            if os.path.exists(path) and self._path_key(path) != key:
                return False
            return self._delete_path_with_key(path, key)

    def referenced_paths(self, candidates: set[str]) -> set[str]:
        with self._lock:
            return {path for path in candidates if self._path_key(path) in self._path_references}

    @contextmanager
    def read_lease(
        self,
        path: str,
        *,
        file_id: str | None = None,
        expected_key: str | None = None,
        expected_sha256: str | None = None,
    ) -> Iterator[BoundReadLease]:
        """Hold a transient read lease on *path* so concurrent cleanups defer unlinking.

        When *file_id*, *expected_key*, or *expected_sha256* is supplied, binds the lease
        to the originally registered physical identity, content digest, and an opened
        read-only file descriptor so a same-name replacement, in-place overwrite, or
        concurrent cleanup cannot silently swap the payload.
        """
        effective_sha256 = expected_sha256
        if file_id is not None:
            with self._lock:
                entry = self._registry.get(file_id)
                if entry is None:
                    raise FileNotFoundError(f"Registered file {file_id} is no longer available")
                registered_key = entry["_path_key"]
                registered_sha256 = entry.get("content_sha256")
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

        bound_fd: int | None = None
        with self._path_lock(key), self._lock:
            if file_id is not None:
                current = self._registry.get(file_id)
                if current is None:
                    raise FileNotFoundError(f"Registered file {file_id} was removed before read lease")
                if current.get("_path_key") != key:
                    raise FileIdentityMismatchError(
                        f"Registered file {file_id} changed identity before read lease"
                    )
                current_sha256 = current.get("content_sha256")
                if effective_sha256 is not None and current_sha256 is not None and current_sha256 != effective_sha256:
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
            try:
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
            except BaseException:
                try:
                    os.close(bound_fd)
                except OSError:
                    pass
                bound_fd = None
                raise
            self._path_references[key] = self._path_references.get(key, 0) + 1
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
            self._release_reference(key)

    def _release_reference(self, key: str, owned_path: str | None = None) -> None:
        with self._path_lock(key):
            with self._lock:
                if owned_path is not None:
                    self._pending_unlinks.setdefault(key, set()).add(owned_path)
                self._path_references[key] -= 1
                if self._path_references[key]:
                    return
                del self._path_references[key]
                pending = self._pending_unlinks.pop(key, None)
            if pending:
                self._unlink_registered_names(pending, key)

    def _cleanup_entries(
        self, file_ids: list[str], expire_failed_session_bound: bool = False, expired_only: bool = False,
    ) -> int:
        removed = 0
        for file_id in file_ids:
            entry = self.get_entry(file_id)
            if entry is None:
                continue
            path = entry["path"]
            key = entry["_path_key"]
            with self._path_lock(key):
                with self._lock:
                    current = self._registry.get(file_id)
                    if current is None or (expired_only and (
                        current["expires_at"] is None or current["expires_at"] > time.time()
                    )):
                        continue
                    shared = self._path_references[key] > 1
                    owned = self._pending_unlinks.setdefault(key, set())
                    if current["delete_on_cleanup"]:
                        owned.add(path)
                cleaned = shared or self._unlink_registered_names(owned, key)
                with self._lock:
                    if cleaned:
                        self._forget_locked(file_id, key)
                        if not shared:
                            self._pending_unlinks.pop(key, None)
                        removed += 1
                    elif expire_failed_session_bound and current["lifecycle"] == "session_bound":
                        current["expires_at"] = time.time()
            if cleaned and (preview := current.get("library_preview")):
                self._release_reference(preview[1], preview[0])
        return removed

    def _should_delete_path(self, path: str) -> bool:
        try:
            if is_protected_library_path(path):
                return False
            # Unlink removes the directory entry itself, including when it is a symlink.
            name = Path(path).absolute()
            entry = name.parent.resolve() / name.name
            root = Path(MATERIALS_DIR).resolve()
            if entry.is_relative_to(root):
                return False
            if len(entry.parts) < len(root.parts):
                return True
            # Match case aliases on APFS/NTFS without folding distinct case-sensitive names.
            return not Path(*entry.parts[:len(root.parts)]).samefile(root)
        except (ValueError, OSError):
            return True

    def _delete_path(self, path: str) -> bool:
        """Delete one path outside the registry lock.
        在 registry 锁外删除单个路径。
        """
        if not os.path.lexists(path):
            return True

        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except (PermissionError, OSError):
            return not os.path.lexists(path)
