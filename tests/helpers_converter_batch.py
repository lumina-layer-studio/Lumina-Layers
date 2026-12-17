"""App fixtures, uploads and worker artifacts shared by the batch endpoint and merge tests."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import AsyncMock
from zipfile import ZipFile

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest

from api.app import app
from api.dependencies import get_file_registry, get_session_store, get_worker_pool
from api.file_registry import FileRegistry
from api.session_store import SessionStore


_test_store: SessionStore = SessionStore(ttl=1800)
_test_registry: FileRegistry = FileRegistry()


@pytest.fixture(autouse=True)
def native_selection_for_worker_orchestration(monkeypatch):
    """These worker tests use fake LUT/archive paths, not native profile fixtures."""
    monkeypatch.setattr(
        "api.routers.converter.generate.require_material_selection",
        lambda *args, **kwargs: {"ready": True, "materials": []},
    )


class _MockWorkerPool:
    """Mock WorkerPoolManager that delegates submit to a configurable side_effect.
    模拟 WorkerPoolManager，将 submit 委托给可配置的 side_effect。
    """

    def __init__(self) -> None:
        self.submit = AsyncMock()

    @property
    def is_alive(self) -> bool:
        return True

    @property
    def max_workers(self) -> int:
        return 2


_mock_pool = _MockWorkerPool()


@pytest.fixture(autouse=True, scope="module")
def _app_dependency_overrides():
    """Install this module's dependencies and restore the shared app afterwards."""
    original = dict(app.dependency_overrides)
    app.dependency_overrides[get_session_store] = lambda: _test_store
    app.dependency_overrides[get_file_registry] = lambda: _test_registry
    app.dependency_overrides[get_worker_pool] = lambda: _mock_pool
    try:
        yield
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original)


client: TestClient = TestClient(app)


def _make_test_image_buf(name: str = "test.png") -> tuple[str, io.BytesIO, str]:
    """Create a minimal PNG image upload tuple (filename, buf, content_type)."""
    img = Image.fromarray(np.zeros((10, 10, 3), dtype=np.uint8))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return (name, buf, "image/png")


def _make_fake_3mf(suffix: str = ".3mf") -> str:
    """Create a temporary fake 3MF file and return its path."""
    fd, path = tempfile.mkstemp(suffix=suffix)
    os.write(fd, b"fake-3mf-content")
    os.close(fd)
    return path


def _make_sidecar_json(
    source_filename: str,
    width_mm: float = 30.0,
    depth_mm: float = 20.0,
    num_slots: int = 2,
) -> str:
    """Create a temporary sidecar JSON file and return its path."""
    slots = [
        {
            "slot_id": i,
            "slot_name": f"Slot {i}",
            "preview_color": f"#{i:02x}{i:02x}{i:02x}",
            "material_id": f"MAT{i:02d}",
        }
        for i in range(num_slots)
    ]
    sidecar = {
        "schema_version": 1,
        "source_filename": source_filename,
        "xy_bbox_mm": {"width_mm": width_mm, "depth_mm": depth_mm},
        "slots": slots,
    }
    fd, path = tempfile.mkstemp(suffix=".json", prefix="sidecar-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(sidecar, f)
    return path


def _make_worker_result(
    filename: str,
    width_mm: float = 30.0,
    depth_mm: float = 20.0,
    *, bed_size: tuple[int, int] = (350, 320),
) -> dict:
    """Create a full 5-key worker result with real temp files."""
    threemf_path = _make_fake_3mf(".3mf")
    width, depth = bed_size
    with ZipFile(threemf_path, "w") as package:
        package.writestr("Metadata/project_settings.config", json.dumps({
            "printable_area": ["0x0", f"{width}x0", f"{width}x{depth}", f"0x{depth}"],
        }))
        package.writestr("Metadata/model_settings.config", "<config/>")
    glb_fd, glb_path = tempfile.mkstemp(suffix=".glb")
    os.write(glb_fd, b"fake-glb-content")
    os.close(glb_fd)
    sidecar_path = _make_sidecar_json(filename, width_mm, depth_mm)
    return {
        "threemf_path": threemf_path,
        "preview_glb_path": glb_path,
        "metadata_sidecar_path": sidecar_path,
        "xy_bbox_mm": (width_mm, depth_mm),
        "status_msg": "OK",
    }


def _noop_3mf_write(
    self,
    items,
    output_path,
    *,
    plate_width_mm,
    plate_depth_mm,
    enable_wipe_tower_auto_placement=True,
    **kwargs,
):
    """No-op replacement for MergedBambu3MFWriter.write that creates an empty file."""
    Path(output_path).write_bytes(b"fake-merged-3mf")
