"""Path resolution, strict ID contracts, and boundary guards for the Lumina local work library.

Lumina 本地作品库路径解析、单段标识契约与越界隔离守卫。
"""

from __future__ import annotations

import errno
import os
import re
import stat
import sys
import time
import uuid
from pathlib import Path
from typing import Literal

from config import MODELS_DIR, OUTPUT_DIR, TEMP_DIR, _desktop_user_data_dir

LIBRARY_SCHEMA_VERSION = 1
LIBRARY_PROTOCOL = "lumina-library"

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
_RUNTIME_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_EXT_RE = re.compile(r"^[a-z0-9]{1,16}$")
_WIN_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400

LibraryMode = Literal["disabled", "managed", "standalone"]


def validate_single_segment_uuid(value: str, *, field_name: str = "id") -> str:
    """Validate and normalize a strict single-segment canonical UUID string.

    Rejects path separators, parent components, whitespace, NUL bytes, and non-UUIDs.
    """
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string UUID")
    if "\0" in value or "/" in value or "\\" in value or ".." in value:
        raise ValueError(f"{field_name} must be a single-segment UUID")
    if not _UUID_RE.fullmatch(value):
        raise ValueError(f"{field_name} must be a canonical UUID")
    parsed = uuid.UUID(value)
    canonical = str(parsed)
    if canonical != value.lower():
        raise ValueError(f"{field_name} must be a canonical UUID")
    return canonical


def validate_sha256(value: str, *, field_name: str = "sha256") -> str:
    """Validate and lowercase a 64-character hexadecimal SHA-256 digest."""
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(f"{field_name} must be a 64-character hex SHA-256 digest")
    return value.lower()


def validate_runtime_key(value: str | None) -> str | None:
    """Validate a Launcher runtimeKey under the unified Studio/Electron contract."""
    if not isinstance(value, str) or not value:
        return None
    if ".." in value or not _RUNTIME_KEY_RE.fullmatch(value):
        return None
    return value


def validate_safe_extension(ext: str) -> str:
    """Validate a normalized lowercase extension without leading dot."""
    cleaned = ext.lower().strip().lstrip(".")
    if not _SAFE_EXT_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid managed file extension: {ext!r}")
    return cleaned


def is_library_disabled(env: dict[str, str] | os._Environ[str] | None = None) -> bool:
    """Return True when the local library bridge is explicitly disabled."""
    source = env if env is not None else os.environ
    raw = source.get("LUMINA_LIBRARY_DISABLED", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def is_managed_runtime_env(env: dict[str, str] | os._Environ[str] | None = None) -> bool:
    """Return True iff both LUMINA_MANAGED_USER_DATA and a valid LUMINA_MANAGED_RUNTIME_KEY are set."""
    source = env if env is not None else os.environ
    managed_user_data = source.get("LUMINA_MANAGED_USER_DATA", "").strip()
    if not managed_user_data:
        return False
    managed_path = Path(managed_user_data).expanduser()
    if not managed_path.is_absolute():
        return False
    return validate_runtime_key(source.get("LUMINA_MANAGED_RUNTIME_KEY", "").strip()) is not None


def resolve_library_mode(env: dict[str, str] | os._Environ[str] | None = None) -> LibraryMode:
    """Resolve the frozen three-mode contract: disabled, managed, or standalone."""
    if is_library_disabled(env):
        return "disabled"
    if is_managed_runtime_env(env):
        return "managed"
    return "standalone"


def resolve_library_root(
    explicit_root: str | os.PathLike[str] | None = None,
    *,
    env: dict[str, str] | os._Environ[str] | None = None,
) -> Path:
    """Resolve `<data-root>/library/v1` without ever overlapping OUTPUT_DIR.

    Priority:
    1. Explicit argument (for tests / callers).
    2. ``LUMINA_LIBRARY_ROOT`` environment variable (passed by Electron or tests).
    3. ``<LUMINA_MANAGED_USER_DATA>/library/v1`` ONLY when managed mode is valid
       (requires both absolute ``LUMINA_MANAGED_USER_DATA`` and valid ``LUMINA_MANAGED_RUNTIME_KEY``).
    4. ``<desktop userData>/library/v1`` for standalone open-source Studio.
    """
    source = env if env is not None else os.environ

    if explicit_root is not None:
        candidate = Path(explicit_root).expanduser()
        if not candidate.is_absolute():
            raise ValueError("Library root must be an absolute path")
        return candidate

    env_root = source.get("LUMINA_LIBRARY_ROOT", "").strip()
    if env_root:
        candidate = Path(env_root).expanduser()
        if candidate.is_absolute():
            return candidate

    if is_managed_runtime_env(source):
        managed_path = Path(source["LUMINA_MANAGED_USER_DATA"].strip()).expanduser()
        return managed_path / "library" / f"v{LIBRARY_SCHEMA_VERSION}"

    return Path(_desktop_user_data_dir()) / "library" / f"v{LIBRARY_SCHEMA_VERSION}"


def resolve_library_cache_dir(
    library_id: str,
    explicit_cache_root: str | os.PathLike[str] | None = None,
    *,
    env: dict[str, str] | os._Environ[str] | None = None,
) -> Path:
    """Resolve the machine-local reconstructible cache directory for thumbnails."""
    validated_id = validate_single_segment_uuid(library_id, field_name="library_id")
    source = env if env is not None else os.environ

    if explicit_cache_root is not None:
        base = Path(explicit_cache_root).expanduser()
        if not base.is_absolute():
            raise ValueError("Library cache root must be an absolute path")
        return base / "library" / validated_id

    env_cache = source.get("LUMINA_LIBRARY_CACHE_DIR", "").strip()
    if env_cache:
        base = Path(env_cache).expanduser()
        if base.is_absolute():
            return base / "library" / validated_id

    if os.name == "nt":
        local_app_data = source.get("LOCALAPPDATA") or os.path.join(
            os.path.expanduser("~"),
            "AppData",
            "Local",
        )
        base = Path(local_app_data) / "Lumina Studio" / "cache"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches" / "Lumina Studio"
    else:
        xdg_cache = source.get("XDG_CACHE_HOME") or os.path.join(
            os.path.expanduser("~"),
            ".cache",
        )
        base = Path(xdg_cache) / "lumina-studio"
    return base / "library" / validated_id


def _paths_overlap(a: Path, b: Path) -> bool:
    """Return True if *a* and *b* are the same path or one contains the other."""
    ra = a.resolve()
    rb = b.resolve()
    if ra == rb:
        return True
    try:
        ra.relative_to(rb)
        return True
    except ValueError:
        pass
    try:
        rb.relative_to(ra)
        return True
    except ValueError:
        pass
    if ra.exists() and rb.exists():
        try:
            if ra.samefile(rb):
                return True
        except OSError:
            pass
    return False


def assert_non_overlapping_library_root(
    library_root: Path,
    forbidden_roots: tuple[str | Path, ...] | None = None,
) -> None:
    """Ensure the managed library root never overlaps transient/output directories."""
    roots = forbidden_roots if forbidden_roots is not None else (OUTPUT_DIR, TEMP_DIR, MODELS_DIR)
    for forbidden in roots:
        if not forbidden:
            continue
        if _paths_overlap(library_root, Path(forbidden)):
            raise ValueError(
                f"Library root {library_root} must not overlap transient directory {forbidden}"
            )


def is_path_inside_root(candidate: str | Path, root: str | Path) -> bool:
    """Return True if *candidate* (resolved or lexical parent) lies within *root*."""
    try:
        root_resolved = Path(root).resolve()
        cand_path = Path(candidate).absolute()
        cand_resolved = cand_path.resolve()
        if cand_resolved.is_relative_to(root_resolved):
            return True
        parent_entry = cand_path.parent.resolve() / cand_path.name
        if parent_entry.is_relative_to(root_resolved):
            return True
        if len(parent_entry.parts) >= len(root_resolved.parts):
            prefix = Path(*parent_entry.parts[: len(root_resolved.parts)])
            if prefix.exists() and root_resolved.exists() and prefix.samefile(root_resolved):
                return True
    except (ValueError, OSError):
        return False
    return False


def is_protected_library_path(path: str | Path) -> bool:
    """Return True when *path* resides inside the resolved managed library root.

    Remains active even when ``LUMINA_LIBRARY_DISABLED=1`` so cache cleanup
    never deletes previously persisted canonical originals.
    """
    try:
        lib_root = resolve_library_root()
    except ValueError:
        return False
    return is_path_inside_root(path, lib_root)


def _is_reparse_or_symlink(path: Path) -> bool:
    """Return True if *path* is a POSIX symlink or Windows junction/reparse point."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    file_attrs = getattr(st, "st_file_attributes", 0)
    if file_attrs and (file_attrs & _WIN_FILE_ATTRIBUTE_REPARSE_POINT):
        return True
    return False


def _stat_is_reparse_or_symlink(st: os.stat_result) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    file_attrs = getattr(st, "st_file_attributes", 0)
    if file_attrs and (file_attrs & _WIN_FILE_ATTRIBUTE_REPARSE_POINT):
        return True
    return False


def _validate_single_segment_name(name: str) -> str:
    if (
        not isinstance(name, str)
        or not name
        or name in {".", ".."}
        or "/" in name
        or "\\" in name
        or "\0" in name
    ):
        raise ValueError(f"Unsafe single-segment filename: {name!r}")
    return name


def _supports_dir_fd() -> bool:
    supported = getattr(os, "supports_dir_fd", set())
    return (
        os.name != "nt"
        and hasattr(os, "O_DIRECTORY")
        and os.open in supported
        and os.stat in supported
        and os.unlink in supported
        and os.rename in supported
        and os.mkdir in supported
    )


def resolve_trusted_anchor_root(
    root: Path,
    *,
    env: dict[str, str] | os._Environ[str] | None = None,
) -> Path:
    """Resolve the outer trusted anchor root above *root* so parent aliases (e.g. ``library``) are verified.

    If ``LUMINA_MANAGED_USER_DATA`` is an absolute ancestor of *root*, walk from that
    managed user root. Otherwise, if *root* sits directly under a ``library`` parent
    directory (e.g. ``<base>/library/v1``), walk from ``<base>`` so a pre-existing
    symlink at ``library`` is always rejected.
    """
    root_abs = root.absolute()
    source = env if env is not None else os.environ
    managed_raw = source.get("LUMINA_MANAGED_USER_DATA", "").strip()
    if managed_raw:
        managed_abs = Path(managed_raw).expanduser().absolute()
        if managed_abs.is_absolute():
            try:
                root_abs.relative_to(managed_abs)
                return managed_abs
            except ValueError:
                pass
    if root_abs.parent.name == "library" and root_abs.parent.parent != root_abs.parent:
        return root_abs.parent.parent
    return root_abs


def ensure_no_reparse_point_in_ancestors(target: Path, stop_at: Path) -> None:
    """Reject parent traversal, symlinks, and Windows junctions from trusted anchor through *stop_at* to *target*."""
    if any(part == ".." for part in target.parts):
        raise ValueError(f"Parent directory component rejected inside managed library: {target}")
    anchor_abs = resolve_trusted_anchor_root(stop_at)
    stop_abs = stop_at.absolute()
    target_abs = target.absolute()
    try:
        stop_abs.relative_to(anchor_abs)
        target_abs.relative_to(stop_abs)
        rel_from_anchor = target_abs.relative_to(anchor_abs)
    except ValueError as exc:
        raise ValueError(f"Path {target} escapes managed root {stop_at}") from exc

    if _is_reparse_or_symlink(anchor_abs):
        raise ValueError(f"Trusted anchor root must not be a symlink/reparse point: {anchor_abs}")

    current = anchor_abs
    for part in rel_from_anchor.parts:
        if part in {"", ".", ".."}:
            raise ValueError(f"Unsafe path component {part!r} inside managed library")
        current = current / part
        if _is_reparse_or_symlink(current):
            raise ValueError(f"Symlink/reparse component rejected inside managed library: {current}")

    anchor_resolved = anchor_abs.resolve()
    stop_resolved = stop_abs.resolve()
    target_resolved = target_abs.resolve()
    if not stop_resolved.is_relative_to(anchor_resolved):
        raise ValueError(f"Managed root {stop_resolved} escapes trusted anchor {anchor_resolved}")
    if not target_resolved.is_relative_to(stop_resolved):
        raise ValueError(f"Resolved path {target_resolved} escapes managed root {stop_resolved}")


ensure_no_symlink_in_ancestors = ensure_no_reparse_point_in_ancestors


def _enforce_managed_dir_permissions_fd(fd: int, path_label: str | Path) -> os.stat_result:
    """Enforce current-UID ownership and 0700 isolation on a POSIX managed library directory fd.

    - Rejects directories not owned by the current effective UID.
    - Rejects world-writable directories (mode & 0o002 != 0, e.g. 0777).
    - Tightens legacy user-owned non-world-writable directories (e.g. 0755) to 0700 via fchmod.
    """
    st = os.fstat(fd)
    if os.name == "nt":
        return st
    geteuid = getattr(os, "geteuid", None)
    if geteuid is not None and st.st_uid != geteuid():
        raise ValueError(
            f"Managed library directory not owned by current user (uid={st.st_uid} != {geteuid()}): {path_label}"
        )
    mode = stat.S_IMODE(st.st_mode)
    if (mode & 0o002) != 0:
        raise ValueError(
            f"Managed library directory has unsafe world-writable permissions ({oct(mode)}): {path_label}"
        )
    if mode != 0o700:
        os.fchmod(fd, 0o700)
        st = os.fstat(fd)
        if stat.S_IMODE(st.st_mode) != 0o700:
            raise ValueError(
                f"Failed to enforce 0700 permissions on managed library directory "
                f"({oct(stat.S_IMODE(st.st_mode))}): {path_label}"
            )
    return st


def _open_dir_component_fd(
    parent_fd: int | None,
    name_or_path: str | Path,
    *,
    create: bool = False,
    mode: int = 0o777,
) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    try:
        if parent_fd is None:
            return os.open(name_or_path, flags)
        return os.open(str(name_or_path), flags, dir_fd=parent_fd)
    except FileNotFoundError:
        if not create:
            raise
        if parent_fd is None:
            p = Path(name_or_path)
            if mode == 0o700 and p.parent != p:
                p.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.mkdir(p, 0o700)
                except FileExistsError:
                    pass
            else:
                p.mkdir(parents=True, exist_ok=True)
            return os.open(name_or_path, flags)
        try:
            os.mkdir(str(name_or_path), mode, dir_fd=parent_fd)
        except FileExistsError:
            pass
        return os.open(str(name_or_path), flags, dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise ValueError(
                f"Directory component is symlink/reparse or not a directory: {name_or_path}"
            ) from exc
        raise


def open_verified_dir_fd(
    dir_path: Path,
    *,
    root: Path,
    expected_identity: tuple[int, int] | None = None,
    create: bool = False,
) -> tuple[int | None, tuple[int, int]]:
    """Open a verified directory descriptor by walking component-by-component from the trusted anchor.

    On POSIX, every step uses ``O_DIRECTORY | O_NOFOLLOW`` relative to the previous ``dir_fd``,
    binding the returned descriptor directly to the verified directory inode, and enforces
    current-UID ownership + ``0700`` permissions (rejecting world-writable ``0777`` dirs) on
    *root* and every managed subdirectory beneath it.
    Returns ``(dir_fd_or_none, (st_dev, st_ino))``. Caller must close ``dir_fd`` when not None.
    """
    if any(part == ".." for part in dir_path.parts):
        raise ValueError(f"Parent directory component rejected inside managed library: {dir_path}")
    anchor_abs = resolve_trusted_anchor_root(root)
    stop_abs = root.absolute()
    target_abs = dir_path.absolute()
    try:
        stop_rel = stop_abs.relative_to(anchor_abs)
        target_abs.relative_to(stop_abs)
        rel_from_anchor = target_abs.relative_to(anchor_abs)
    except ValueError as exc:
        raise ValueError(f"Directory {dir_path} escapes managed root {root}") from exc

    stop_depth = len(stop_rel.parts)

    if _supports_dir_fd():
        if _is_reparse_or_symlink(anchor_abs):
            raise ValueError(f"Trusted anchor root must not be a symlink/reparse point: {anchor_abs}")
        anchor_is_managed = stop_depth == 0
        cur_fd = _open_dir_component_fd(
            None,
            anchor_abs,
            create=create,
            mode=0o700 if anchor_is_managed else 0o777,
        )
        try:
            st = os.fstat(cur_fd)
            if _stat_is_reparse_or_symlink(st) or not stat.S_ISDIR(st.st_mode):
                raise ValueError(f"Trusted anchor root is not a real directory: {anchor_abs}")
            if anchor_is_managed:
                st = _enforce_managed_dir_permissions_fd(cur_fd, anchor_abs)
            for idx, part in enumerate(rel_from_anchor.parts, start=1):
                _validate_single_segment_name(part)
                part_is_managed = idx >= stop_depth
                next_fd = _open_dir_component_fd(
                    cur_fd,
                    part,
                    create=create,
                    mode=0o700 if part_is_managed else 0o777,
                )
                os.close(cur_fd)
                cur_fd = next_fd
                st = os.fstat(cur_fd)
                if _stat_is_reparse_or_symlink(st) or not stat.S_ISDIR(st.st_mode):
                    raise ValueError(f"Directory component is not a real directory: {part}")
                if part_is_managed:
                    st = _enforce_managed_dir_permissions_fd(cur_fd, part)
            fd_identity = (st.st_dev, st.st_ino)
            if expected_identity is not None and fd_identity != expected_identity:
                raise ValueError(
                    f"Directory identity changed for {dir_path}: expected {expected_identity}, got {fd_identity}"
                )
            return cur_fd, fd_identity
        except Exception:
            os.close(cur_fd)
            raise

    # Windows / non-dir_fd fallback: component-by-component lstat from trusted anchor
    if _is_reparse_or_symlink(anchor_abs):
        raise ValueError(f"Trusted anchor root must not be a symlink/reparse point: {anchor_abs}")
    if create and not anchor_abs.exists():
        anchor_abs.mkdir(parents=True, exist_ok=True)
    anchor_st = os.lstat(anchor_abs)
    if _stat_is_reparse_or_symlink(anchor_st) or not stat.S_ISDIR(anchor_st.st_mode):
        raise ValueError(f"Trusted anchor root is not a real directory: {anchor_abs}")

    current = anchor_abs
    for part in rel_from_anchor.parts:
        _validate_single_segment_name(part)
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            if not create:
                raise
            try:
                os.mkdir(current)
            except FileExistsError:
                pass
            st = os.lstat(current)
        if _stat_is_reparse_or_symlink(st) or not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"Directory component is symlink/reparse or not a directory: {current}")

    final_st = os.lstat(target_abs)
    if _stat_is_reparse_or_symlink(final_st) or not stat.S_ISDIR(final_st.st_mode):
        raise ValueError(f"Target is not a real directory: {dir_path}")
    ensure_no_reparse_point_in_ancestors(target_abs, stop_abs)
    identity = (final_st.st_dev, final_st.st_ino)
    if expected_identity is not None and identity != expected_identity:
        raise ValueError(
            f"Directory identity changed for {dir_path}: expected {expected_identity}, got {identity}"
        )
    return None, identity


def ensure_safe_directory(
    dir_path: Path,
    *,
    root: Path,
    expected_identity: tuple[int, int] | None = None,
    create: bool = False,
) -> tuple[int, int]:
    """Verify (and optionally create component-by-component) a real directory under *root*.

    Rejects symlinks, Windows junctions/reparse points, non-directories, and post-init
    directory identity replacement. Returns ``(st_dev, st_ino)``.
    """
    dir_fd, identity = open_verified_dir_fd(
        dir_path,
        root=root,
        expected_identity=expected_identity,
        create=create,
    )
    if dir_fd is not None:
        os.close(dir_fd)
    return identity


def safe_listdir_names(
    dir_path: Path,
    *,
    root: Path,
    expected_identity: tuple[int, int] | None = None,
) -> list[str]:
    """List entry names inside a verified directory without ever following symlinks/aliases."""
    dir_fd, _ = open_verified_dir_fd(dir_path, root=root, expected_identity=expected_identity)
    try:
        if dir_fd is not None:
            return os.listdir(dir_fd)
        return os.listdir(dir_path)
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def safe_lstat_in_dir(
    dir_path: Path,
    filename: str,
    *,
    root: Path,
    expected_identity: tuple[int, int] | None = None,
) -> os.stat_result:
    """lstat a single-segment *filename* inside a verified directory."""
    safe_name = _validate_single_segment_name(filename)
    dir_fd, _ = open_verified_dir_fd(dir_path, root=root, expected_identity=expected_identity)
    try:
        if dir_fd is not None:
            return os.stat(safe_name, dir_fd=dir_fd, follow_symlinks=False)
        return os.lstat(dir_path / safe_name)
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def safe_open_in_dir(
    dir_path: Path,
    filename: str,
    flags: int,
    mode: int = 0o600,
    *,
    root: Path,
    expected_identity: tuple[int, int] | None = None,
) -> int:
    """Open a single-segment *filename* inside a verified directory without following symlinks."""
    safe_name = _validate_single_segment_name(filename)
    open_flags = flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    creating = bool(flags & os.O_CREAT)
    max_attempts = 8 if creating else 1
    for attempt in range(max_attempts):
        dir_fd, bound_id = open_verified_dir_fd(
            dir_path,
            root=root,
            expected_identity=expected_identity,
        )
        try:
            if dir_fd is not None:
                try:
                    return os.open(safe_name, open_flags, mode, dir_fd=dir_fd)
                except FileNotFoundError:
                    if not creating or attempt + 1 >= max_attempts:
                        raise
                    # R9 P1-2: On macOS APFS, concurrent openat(O_CREAT | O_NOFOLLOW) on a
                    # newly created file (e.g. locks/.init.lock) can spuriously return ENOENT.
                    # Retry boundedly ONLY when the verified directory inode is still intact;
                    # the next iteration re-walks from the trusted anchor and checks expected_identity.
                    st_after = os.fstat(dir_fd)
                    if (st_after.st_dev, st_after.st_ino) != bound_id or st_after.st_nlink == 0:
                        raise
                    time.sleep(0.002 * (attempt + 1))
                    continue
            target = dir_path / safe_name
            if _is_reparse_or_symlink(target):
                raise ValueError(f"Symlink/reparse target rejected: {target}")
            return os.open(target, open_flags, mode)
        finally:
            if dir_fd is not None:
                os.close(dir_fd)
    raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), safe_name)


def safe_unlink_in_dir(
    dir_path: Path,
    filename: str,
    *,
    root: Path,
    expected_identity: tuple[int, int] | None = None,
    expected_file_identity: tuple[int, int] | None = None,
    missing_ok: bool = True,
) -> bool:
    """Unlink a regular file inside a verified directory (never traverses symlinks/replaced dirs).

    When *expected_file_identity* ``(st_dev, st_ino)`` is supplied, refuse to unlink if the
    current directory entry has a different file identity (e.g. concurrently replaced).
    """
    safe_name = _validate_single_segment_name(filename)
    dir_fd, _ = open_verified_dir_fd(dir_path, root=root, expected_identity=expected_identity)
    try:
        try:
            st = (
                os.stat(safe_name, dir_fd=dir_fd, follow_symlinks=False)
                if dir_fd is not None
                else os.lstat(dir_path / safe_name)
            )
        except FileNotFoundError:
            if missing_ok:
                return False
            raise
        if _stat_is_reparse_or_symlink(st) or not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Refusing to unlink non-regular or symlink entry: {dir_path / safe_name}")
        if expected_file_identity is not None and (st.st_dev, st.st_ino) != expected_file_identity:
            return False
        if dir_fd is not None:
            os.unlink(safe_name, dir_fd=dir_fd)
        else:
            os.unlink(dir_path / safe_name)
        return True
    except FileNotFoundError:
        if missing_ok:
            return False
        raise
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def safe_replace_in_dirs(
    src_dir: Path,
    src_name: str,
    dst_dir: Path,
    dst_name: str,
    *,
    root: Path,
    src_identity: tuple[int, int] | None = None,
    dst_identity: tuple[int, int] | None = None,
    expected_dst_identity: tuple[int, int] | None = None,
) -> None:
    """Atomically replace *dst_name* in *dst_dir* with *src_name* in *src_dir* using verified dirfds.

    When *expected_dst_identity* ``(st_dev, st_ino)`` is supplied, refuse to replace unless
    *dst_name* currently exists with that exact file identity (raising ``FileExistsError`` on
    identity mismatch and ``FileNotFoundError`` if it disappeared).
    """
    safe_src = _validate_single_segment_name(src_name)
    safe_dst = _validate_single_segment_name(dst_name)
    src_fd, _ = open_verified_dir_fd(src_dir, root=root, expected_identity=src_identity)
    dst_fd: int | None = None
    try:
        dst_fd, _ = open_verified_dir_fd(dst_dir, root=root, expected_identity=dst_identity)
        src_st = (
            os.stat(safe_src, dir_fd=src_fd, follow_symlinks=False)
            if src_fd is not None
            else os.lstat(src_dir / safe_src)
        )
        if _stat_is_reparse_or_symlink(src_st) or not stat.S_ISREG(src_st.st_mode):
            raise ValueError(f"Refusing to replace from non-regular or symlink source: {src_dir / safe_src}")
        try:
            dst_st = (
                os.stat(safe_dst, dir_fd=dst_fd, follow_symlinks=False)
                if dst_fd is not None
                else os.lstat(dst_dir / safe_dst)
            )
            if _stat_is_reparse_or_symlink(dst_st) or not stat.S_ISREG(dst_st.st_mode):
                raise ValueError(f"Refusing to overwrite non-regular or symlink destination: {dst_dir / safe_dst}")
            if expected_dst_identity is not None and (dst_st.st_dev, dst_st.st_ino) != expected_dst_identity:
                raise FileExistsError(
                    errno.EEXIST,
                    "Destination file identity changed before replace",
                    str(dst_dir / safe_dst),
                )
        except FileNotFoundError:
            if expected_dst_identity is not None:
                raise
        if src_fd is not None and dst_fd is not None:
            os.rename(safe_src, safe_dst, src_dir_fd=src_fd, dst_dir_fd=dst_fd)
        else:
            os.replace(src_dir / safe_src, dst_dir / safe_dst)
    finally:
        if dst_fd is not None:
            os.close(dst_fd)
        if src_fd is not None:
            os.close(src_fd)


def safe_link_in_dirs(
    src_dir: Path,
    src_name: str,
    dst_dir: Path,
    dst_name: str,
    *,
    root: Path,
    src_identity: tuple[int, int] | None = None,
    dst_identity: tuple[int, int] | None = None,
) -> None:
    """Create a hard link from *src_name* in *src_dir* to *dst_name* in *dst_dir* via verified dirfds."""
    safe_src = _validate_single_segment_name(src_name)
    safe_dst = _validate_single_segment_name(dst_name)
    src_fd, _ = open_verified_dir_fd(src_dir, root=root, expected_identity=src_identity)
    dst_fd: int | None = None
    try:
        dst_fd, _ = open_verified_dir_fd(dst_dir, root=root, expected_identity=dst_identity)
        src_st = (
            os.stat(safe_src, dir_fd=src_fd, follow_symlinks=False)
            if src_fd is not None
            else os.lstat(src_dir / safe_src)
        )
        if _stat_is_reparse_or_symlink(src_st) or not stat.S_ISREG(src_st.st_mode):
            raise ValueError(f"Refusing to link non-regular or symlink source: {src_dir / safe_src}")
        if (
            src_fd is not None
            and dst_fd is not None
            and os.link in getattr(os, "supports_dir_fd", set())
        ):
            os.link(safe_src, safe_dst, src_dir_fd=src_fd, dst_dir_fd=dst_fd, follow_symlinks=False)
        else:
            os.link(src_dir / safe_src, dst_dir / safe_dst)
    finally:
        if dst_fd is not None:
            os.close(dst_fd)
        if src_fd is not None:
            os.close(src_fd)


def open_verified_regular_file(
    target: Path,
    *,
    root: Path | None = None,
    parent_identity: tuple[int, int] | None = None,
) -> tuple[int, os.stat_result]:
    """Open *target* read-only without following final symlinks and verify regular file identity.

    Returns ``(fd, fstat_result)``. Caller is responsible for closing ``fd``.
    """
    if root is not None:
        ensure_no_reparse_point_in_ancestors(target, root)
        fd = safe_open_in_dir(
            target.parent,
            target.name,
            os.O_RDONLY,
            0,
            root=root,
            expected_identity=parent_identity,
        )
    else:
        if _is_reparse_or_symlink(target):
            raise ValueError(f"Symlink/reparse file rejected: {target}")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(target, flags)
    try:
        st = os.fstat(fd)
        if _stat_is_reparse_or_symlink(st) or not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Target is not a regular file: {target}")
        if root is not None:
            lstat_res = safe_lstat_in_dir(target.parent, target.name, root=root, expected_identity=parent_identity)
            if (st.st_dev, st.st_ino) != (lstat_res.st_dev, lstat_res.st_ino):
                raise ValueError(f"File identity changed during open: {target}")
        return fd, st
    except Exception:
        os.close(fd)
        raise
