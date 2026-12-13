"""Shared state, fixtures and session builders for the converter generate tests.

The test_converter_generate_*_unit.py modules share one session store, file
registry and mocked worker pool, installed on the app by the module-scoped
_app_dependency_overrides fixture. Import fixtures by name so pytest registers
them in each module.
"""

from __future__ import annotations

from contextlib import ExitStack
import os
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest

from api.app import app
from api.dependencies import get_file_registry, get_session_store, get_worker_pool
from api.file_registry import FileRegistry
from api.routers.converter.export_inputs import export_resources
from api.session_store import SessionStore
from api.worker_pool import WorkerPoolManager


_test_store: SessionStore = SessionStore(ttl=1800)
_test_registry: FileRegistry = FileRegistry()
_mock_pool: MagicMock = MagicMock(spec=WorkerPoolManager)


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


async def _timed_submit_via_generate_mock(
    *args: object,
    **kwargs: object,
) -> tuple[object, dict[str, float]]:
    return await _mock_pool.submit(*args, **kwargs), {}


@pytest.fixture(autouse=True)
def _inspect_submitted_files(monkeypatch):
    """Keep worker inputs readable for assertions on the mocked pool's recorded call."""
    with ExitStack() as stack:
        monkeypatch.setitem(app.dependency_overrides, export_resources, lambda: stack)
        yield


@pytest.fixture(autouse=True)
def _resolved_native_material_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub material preflight for route tests that use synthetic source files.

    只隔离虚构文件的材料预检，保留设备、缓存、worker 路由及错误断言。
    """
    monkeypatch.setattr(
        "api.routers.converter.generate.require_material_selection",
        MagicMock(return_value={"ready": True}),
    )


@pytest.fixture(autouse=True)
def _keep_generate_pool_timing_opt_in() -> object:
    """Keep legacy submit assertions while the route uses submit_timed."""
    previous = _mock_pool.submit_timed
    _mock_pool.submit_timed = AsyncMock(
        side_effect=_timed_submit_via_generate_mock,
    )
    try:
        yield
    finally:
        _mock_pool.submit_timed = previous


def _create_session_with_preview_and_files(store: SessionStore) -> str:
    """Create a session pre-populated with preview_cache and file paths."""
    sid: str = store.create()
    store.put(
        sid,
        "preview_cache",
        {
            "some": "data",
            "target_w": 120,
            "target_h": 80,
            "target_width_mm": 60.0,
        },
    )
    store.put(sid, "image_path", "/tmp/test_image.png")
    store.put(sid, "source_basename", "test-image")
    store.put(sid, "lut_path", "/tmp/test_lut.npy")
    store.put(sid, "replacement_regions", [])
    store.put(sid, "free_color_set", set())
    return sid


def _create_svg_session(
    store: SessionStore,
    *,
    native_tiling_supported: bool,
    warnings: list[str] | None = None,
) -> tuple[str, str, str]:
    """Create a session for SVG large-format tests with real temp files."""
    fd_svg, svg_path = tempfile.mkstemp(suffix=".svg")
    fd_lut, lut_path = tempfile.mkstemp(suffix=".npy")
    try:
        with open(fd_svg, "w", encoding="utf-8", closefd=False) as svg_file:
            svg_file.write(
                '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80">'
                '<rect x="0" y="0" width="120" height="80" fill="#ff0000"/>'
                "</svg>"
            )
        with open(fd_lut, "wb", closefd=False) as lut_file:
            lut_file.write(b"lut")
    finally:
        import os

        os.close(fd_svg)
        os.close(fd_lut)

    sid = store.create()
    store.put(
        sid,
        "preview_cache",
        {
            "target_w": 120,
            "target_h": 80,
            "target_width_mm": 60.0,
        },
    )
    store.put(sid, "image_path", svg_path)
    store.put(sid, "source_basename", "source-artwork")
    store.put(sid, "lut_path", lut_path)
    store.put(sid, "replacement_regions", [])
    store.put(sid, "free_color_set", set())
    store.put(
        sid,
        "svg_large_format_policy",
        {
            "native_tiling_supported": native_tiling_supported,
            "warnings": list(warnings or []),
            "inspection_source": "preview-vector-svg",
        },
    )
    return sid, svg_path, lut_path


def _create_raster_large_format_session(store: SessionStore) -> tuple[str, str, str]:
    """Create a PNG-backed session for large-format route tests."""
    fd_img, image_path = tempfile.mkstemp(suffix=".png")
    fd_lut, lut_path = tempfile.mkstemp(suffix=".npy")
    try:
        Image.fromarray(np.zeros((20, 20, 3), dtype=np.uint8)).save(image_path)
        with open(lut_path, "wb") as lut_file:
            lut_file.write(b"lut")
    finally:
        os.close(fd_img)
        os.close(fd_lut)

    sid = store.create()
    store.put(
        sid,
        "preview_cache",
        {
            "target_w": 120,
            "target_h": 80,
            "target_width_mm": 60.0,
            "material_matrix": np.zeros((4, 4, 5), dtype=np.uint8),
            "lut_metadata": SimpleNamespace(layer_order="Top2Bottom", base_channel_idx=0),
        },
    )
    store.put(sid, "image_path", image_path)
    store.put(sid, "source_basename", "poster")
    store.put(sid, "lut_path", lut_path)
    store.put(sid, "replacement_regions", [])
    store.put(sid, "free_color_set", set())
    store.put(
        sid,
        "selected_region_masks",
        {"region-1": np.ones((4, 4), dtype=bool)},
    )
    store.put(
        sid,
        "recipe_overrides",
        [{"region_id": "region-1", "recipe": [1, 1, 1, 1, 1], "layer_order": "Top2Bottom"}],
    )
    return sid, image_path, lut_path


def _large_format_success_response(kind: str) -> dict[str, object]:
    """Return a complete large-format helper response for route isolation."""

    return {
        "status": "ok",
        "message": kind,
        "download_url": f"/api/files/{kind}",
        "tile_count": 1,
        "grid_cols": 1,
        "grid_rows": 1,
        "warnings": [],
    }


def _large_format_payload(
    sid: str,
    *,
    modeling_mode: str,
    use_cached_matched_rgb: bool,
    target_width_mm: float = 120.0,
    target_height_mm: float = 80.0,
    request_overrides: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build a large-format route payload with explicit physical dimensions."""

    return {
        "session_id": sid,
        "params": {
            "target_height_mm": target_height_mm,
            "tile_width_mm": 40.0,
            "tile_height_mm": 40.0,
            "params": {
                "lut_name": "test_lut",
                "modeling_mode": modeling_mode,
                "target_width_mm": target_width_mm,
                "use_cached_matched_rgb": use_cached_matched_rgb,
                **(request_overrides or {}),
            },
        },
    }
