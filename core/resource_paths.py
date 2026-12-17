"""Immutable assets live with the interpreter or in the staged offline resources."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def resource_root() -> Path:
    # PyInstaller sets this before importing business modules, including in spawn.
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1])).resolve()


def resource_path(relative: str) -> Path:
    root = resource_root()
    path = (root / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(root):
        raise ValueError("Resource path escapes its installation")
    return path


def offline_root() -> Path:
    configured = os.environ.get("LUMINA_OFFLINE_RESOURCES_DIR")
    if configured:
        path = Path(configured)
        if not path.is_absolute() or not path.is_dir():
            raise ValueError("Invalid offline resource directory")
        return path.resolve(strict=True)
    if hasattr(sys, "_MEIPASS"):
        return resource_root().parent.parent
    return resource_root() / "resources"


def seed_path(family: str) -> Path:
    configured = os.environ.get(f"LUMINA_{family.upper()}_SEED_PATH", "").strip()
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise ValueError("Expected an absolute seed path")
        return path
    return offline_root() / family / f"lumina-{family}-seed.zip"
