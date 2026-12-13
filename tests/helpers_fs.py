"""Filesystem helpers shared by tests."""

from __future__ import annotations

import errno
from pathlib import Path

import pytest


def symlink_or_skip(link: Path, target: Path, *, target_is_directory: bool = False) -> None:
    """Create ``link -> target``, skipping only when the platform refuses symlinks.

    Windows without Developer Mode raises ERROR_PRIVILEGE_NOT_HELD (1314) and some
    filesystems report EOPNOTSUPP/ENOTSUP. Any other ``OSError`` (missing parent,
    permission denied, disk full) is a real failure and is re-raised.
    """
    kind = "Directory" if target_is_directory else "File"
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except NotImplementedError:
        pytest.skip(f"{kind} symlinks are not implemented on this platform")
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314 and exc.errno not in {
            errno.EOPNOTSUPP,
            errno.ENOTSUP,
        }:
            raise
        pytest.skip(f"{kind} symlink creation is unavailable")
