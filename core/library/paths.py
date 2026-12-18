"""Path resolution and boundary guards for the Lumina local work library.

Lumina 本地作品库路径解析与越界隔离守卫。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from config import MODELS_DIR, OUTPUT_DIR, TEMP_DIR, _desktop_user_data_dir

LIBRARY_SCHEMA_VERSION = 1
LIBRARY_PROTOCOL = "lumina-library"


def is_library_disabled() -> bool:
    """Return True when the local library bridge is explicitly disabled."""
    raw = os.environ.get("LUMINA_LIBRARY_DISABLED", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def resolve_library_root(explicit_root: str | os.PathLike[str] | None = None) -> Path:
    """Resolve `<shared-data-root>/library/v1` without ever overlapping OUTPUT_DIR.

    Priority:
    1. Explicit argument (for tests / callers).
    2. ``LUMINA_LIBRARY_ROOT`` environment variable (passed by Electron or tests).
    3. ``<LUMINA_MANAGED_USER_DATA>/library/v1`` when managed by Launcher.
    4. ``<desktop userData>/library/v1`` for standalone open-source Studio.
    """
    if explicit_root is not None:
        candidate = Path(explicit_root).expanduser()
        if not candidate.is_absolute():
            raise ValueError("Library root must be an absolute path")
        return candidate

    env_root = os.environ.get("LUMINA_LIBRARY_ROOT", "").strip()
    if env_root:
        candidate = Path(env_root).expanduser()
        if candidate.is_absolute():
            return candidate

    managed_user_data = os.environ.get("LUMINA_MANAGED_USER_DATA", "").strip()
    if managed_user_data:
        managed_path = Path(managed_user_data).expanduser()
        if managed_path.is_absolute():
            return managed_path / "library" / f"v{LIBRARY_SCHEMA_VERSION}"

    return Path(_desktop_user_data_dir()) / "library" / f"v{LIBRARY_SCHEMA_VERSION}"


def resolve_library_cache_dir(
    library_id: str,
    explicit_cache_root: str | os.PathLike[str] | None = None,
) -> Path:
    """Resolve the machine-local reconstructible cache directory for thumbnails."""
    if explicit_cache_root is not None:
        base = Path(explicit_cache_root).expanduser()
        if not base.is_absolute():
            raise ValueError("Library cache root must be an absolute path")
        return base / "library" / library_id

    env_cache = os.environ.get("LUMINA_LIBRARY_CACHE_DIR", "").strip()
    if env_cache:
        base = Path(env_cache).expanduser()
        if base.is_absolute():
            return base / "library" / library_id

    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA") or os.path.join(
            os.path.expanduser("~"),
            "AppData",
            "Local",
        )
        base = Path(local_app_data) / "Lumina Studio" / "cache"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches" / "Lumina Studio"
    else:
        xdg_cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(
            os.path.expanduser("~"),
            ".cache",
        )
        base = Path(xdg_cache) / "lumina-studio"
    return base / "library" / library_id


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
    # Case-insensitive filesystem alias check (APFS/NTFS)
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
    """Return True when *path* resides inside the resolved managed library root."""
    if is_library_disabled():
        return False
    try:
        lib_root = resolve_library_root()
    except ValueError:
        return False
    return is_path_inside_root(path, lib_root)


def ensure_no_symlink_in_ancestors(target: Path, stop_at: Path) -> None:
    """Reject symlink/junction components between *stop_at* and *target*."""
    stop_resolved = stop_at.resolve()
    current = target
    while True:
        if current.is_symlink():
            raise ValueError(f"Symlink component rejected inside managed library: {current}")
        try:
            if current.resolve() == stop_resolved:
                return
        except OSError:
            pass
        if current.parent == current:
            raise ValueError(f"Path {target} escapes managed root {stop_at}")
        current = current.parent
