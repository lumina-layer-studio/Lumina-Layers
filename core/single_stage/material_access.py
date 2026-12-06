"""Publish material trees with inherited permissions and repair denied archive paths."""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import uuid
from pathlib import Path

from api.structured_logging import get_logger

_log = get_logger(__name__)
_WINDOWS = sys.platform == "win32"
PUBLISH_PREFIX = ".lumina-publish-"


def is_publication_stage(name: str) -> bool:
    return re.fullmatch(re.escape(PUBLISH_PREFIX) + "[0-9a-f]{32}", name) is not None


def _copy_contents(source: str, destination: str) -> None:
    with open(source, "rb") as reader, open(destination, "xb") as writer:
        shutil.copyfileobj(reader, writer)


def publish_material(source: Path, destination: Path) -> None:
    if not _WINDOWS:
        source.replace(destination)
        return
    # mkdtemp can explicitly restrict its DACL on Windows. Ordinary mkdir
    # and file creation inherit from the final parent, even after a rename.
    sibling = destination.with_name(PUBLISH_PREFIX + uuid.uuid4().hex)
    sibling.mkdir()
    try:
        shutil.copytree(source, sibling, dirs_exist_ok=True, copy_function=_copy_contents)
        sibling.replace(destination)
    finally:
        if sibling.exists():
            shutil.rmtree(sibling)


def restore_inheritance(root: Path, path: Path) -> bool:
    """Reset one denied object. Skip links, mount points and shared files."""
    if not _WINDOWS:
        return False
    try:
        parts = path.relative_to(root).parts
        if not parts or any(p in {".", ".."} or any(c in p for c in "*?:") for p in parts):
            return False
        current = root
        for part in parts:
            current /= part
            state = current.lstat()
            if state.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return False
        if stat.S_ISREG(state.st_mode) and state.st_nlink != 1:
            return False
        command = Path(os.environ["SystemRoot"]) / "System32/icacls.exe"
        result = subprocess.run(
            [str(command), str(path), "/reset", "/L"], capture_output=True,
            timeout=10, creationflags=subprocess.CREATE_NO_WINDOW, check=False,
        )
        if result.returncode != 0:
            return False
        _log.warning("Restored inherited permissions on a denied material path", extra={
            "event": "material_library_access_restored", "path": path.relative_to(root).as_posix(),
        })
        return True
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def report_denied(root: Path, path: Path) -> None:
    _log.warning("Material access denied; restore inherited permissions or import again", extra={
        "event": "material_library_access_denied", "directory_name": path.relative_to(root).as_posix(),
    })
