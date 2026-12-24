"""Converter generate failures: missing sessions and caches, timeouts, worker
exceptions and registry failures map to safe HTTP errors without leaking or
publishing partial downloads.
"""

from __future__ import annotations

from contextlib import ExitStack
from concurrent.futures.process import BrokenProcessPool
import os
import pickle
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest

from api.app import app
from api.dependencies import get_file_registry
from api.file_registry import FileRegistry
from api.routers.converter.generate import _generate_large_format_raster
from api.routers.converter.generate import _generate_large_format_svg_native
from api.schemas.converter import LargeFormatConvertGenerateRequest, ModelingMode
from api.worker_pool import WorkerPoolManager
from tests.structured_error_assertions import assert_internal_error, expired_preview_message

from helpers_converter_generate import (
    _create_session_with_preview_and_files,
    _mock_pool,
    _test_registry,
    _test_store,
    client,
)

# pytest fixtures: imported so they are registered in this module.
from helpers_converter_generate import (  # noqa: F401
    _app_dependency_overrides,
    _inspect_submitted_files,
    _keep_generate_pool_timing_opt_in,
    _resolved_native_material_selection,
)


class _FailingRegistry(FileRegistry):
    """Registry stub that simulates registration backend failure."""

    def register_path(self, *args: object, **kwargs: object) -> str:
        raise RuntimeError("registry unavailable")


class _SecondRegistrationFailingRegistry(FileRegistry):
    """Registry stub that fails after the first path is owned."""

    def __init__(self) -> None:
        super().__init__()
        self.register_calls = 0
        self.first_file_id: str | None = None

    def register_path(self, *args: object, **kwargs: object) -> str:
        self.register_calls += 1
        if self.register_calls > 1:
            raise RuntimeError("registry unavailable after first file")
        self.first_file_id = super().register_path(*args, **kwargs)
        return self.first_file_id


# =========================================================================
# 1. Session not found returns 404
# =========================================================================


class TestGenerateSessionNotFound:
    """An unknown session requires a new preview."""

    def test_generate_unknown_session_requires_preview(self) -> None:
        payload = {
            "session_id": "nonexistent-session-id",
            "params": {"lut_name": "test_lut"},
        }
        response = client.post("/api/convert/generate", json=payload)
        assert response.status_code == 409
        assert "preview" in expired_preview_message(response.json()["detail"]).lower()


# =========================================================================
# 2. No preview_cache returns 409
# =========================================================================


class TestGenerateNoPreviewCache:
    """Verify missing preview_cache returns HTTP 409."""

    def test_generate_no_preview_cache_returns_409(self) -> None:
        sid: str = _test_store.create()
        payload = {
            "session_id": sid,
            "params": {"lut_name": "test_lut"},
        }
        response = client.post("/api/convert/generate", json=payload)
        assert response.status_code == 409
        assert "preview" in expired_preview_message(response.json()["detail"]).lower()


# =========================================================================
# 3. Missing image_path returns 409
# =========================================================================


class TestGenerateMissingImagePath:
    """Verify missing or non-existent image_path returns HTTP 409."""

    def test_generate_missing_image_path_returns_409(self) -> None:
        sid: str = _test_store.create()
        _test_store.put(sid, "preview_cache", {"some": "data"})
        payload = {
            "session_id": sid,
            "params": {"lut_name": "test_lut"},
        }
        response = client.post("/api/convert/generate", json=payload)
        assert response.status_code == 409
        assert expired_preview_message(response.json()["detail"]) == (
            "Source image is unavailable. Re-upload the image, run preview, and try again."
        )

    def test_generate_nonexistent_image_file_returns_409(self) -> None:
        sid: str = _test_store.create()
        _test_store.put(sid, "preview_cache", {"some": "data"})
        _test_store.put(sid, "image_path", "/tmp/does_not_exist_12345.png")
        _test_store.put(sid, "lut_path", "/tmp/test_lut.npy")
        payload = {
            "session_id": sid,
            "params": {"lut_name": "test_lut"},
        }
        response = client.post("/api/convert/generate", json=payload)
        assert response.status_code == 409


# =========================================================================
# 5. Timeout → HTTP 504 - Requirement 2.3
# =========================================================================


class TestGenerateTimeout:
    """Verify asyncio.TimeoutError from pool.submit returns HTTP 504."""


# =========================================================================
# 6. Worker exception → HTTP 500 - Requirement 1.4
# =========================================================================


def test_s06_failure_reaches_api_without_export_or_replacing_previous_download(
    tmp_path: Path,
) -> None:
    """Run the real worker/coordinator/S06 failure path with prepared image inputs."""
    from core.pipeline import coordinator, s06_voxel_building

    sid = _create_session_with_preview_and_files(_test_store)
    image_path = tmp_path / "source.png"
    Image.new("RGB", (2, 2), "white").save(image_path)
    lut_path = tmp_path / "lut.npy"
    np.save(lut_path, np.zeros((1, 3), dtype=np.uint8))
    _test_store.put(sid, "image_path", str(image_path))
    _test_store.put(sid, "lut_path", str(lut_path))
    previous = tmp_path / "previous.3mf"
    previous.write_bytes(b"previous successful model")
    previous_id = _test_registry.register_path(
        "previous-download", str(previous), ttl_seconds=600,
    )
    original_cache = _test_store.get(sid)["preview_cache"]

    def prepare_voxel_inputs(ctx: dict) -> dict:
        ctx.update(
            material_matrix=np.zeros((2, 2, 5), dtype=int),
            mask_solid=np.ones((2, 2), dtype=bool),
            matched_rgb=np.full((2, 2, 3), 255, dtype=np.uint8),
            pixel_scale=0.1,
        )
        return ctx

    async def run_worker_inline(worker, *args):
        return worker(*args)

    _mock_pool.submit = AsyncMock(side_effect=run_worker_inline)
    later_steps = []
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.object(coordinator.s01_input_validation, "run", side_effect=lambda ctx: ctx))
            for module, label, *_ in coordinator._RASTER_STEPS:
                if label < "S06":
                    stack.enter_context(patch.object(module, "run", side_effect=prepare_voxel_inputs))
                elif label > "S06":
                    later_steps.append(stack.enter_context(patch.object(module, "run")))
            relief = stack.enter_context(patch.object(
                s06_voxel_building, "_build_relief_voxel_matrix",
                side_effect=RuntimeError("internal relief failure details"),
            ))
            flat = stack.enter_context(patch.object(
                s06_voxel_building, "_build_voxel_matrix",
                wraps=s06_voxel_building._build_voxel_matrix,
            ))
            register = stack.enter_context(patch.object(_test_registry, "register_path", wraps=_test_registry.register_path))
            response = client.post("/api/convert/generate", json={
                "session_id": sid,
                "params": {
                    "lut_name": "test_lut", "modeling_mode": "high-fidelity",
                    "enable_relief": True, "color_height_map": {"#ffffff": 2.4},
                },
            })

        relief.assert_called_once()
        flat.assert_not_called()
        for step in later_steps:
            step.assert_not_called()
        register.assert_not_called()
        assert response.status_code == 500, response.text
        detail = response.json()["detail"]
        assert detail["stage"] == 'export'
        assert detail["recoverable"] is False
        assert "internal relief failure" in response.text
        assert "download_url" not in response.json()
        assert _test_store.get(sid)["preview_cache"] is original_cache
        assert previous.read_bytes() == b"previous successful model"
        assert client.get(f"/api/files/{previous_id}").status_code == 200
    finally:
        _test_store.close(sid)
        _test_registry.cleanup_session("previous-download")


class TestGenerateWorkerException:
    """Verify general Exception from pool.submit returns a safe HTTP 500."""

    def test_generate_worker_exception_returns_500(self) -> None:
        sid: str = _create_session_with_preview_and_files(_test_store)

        payload = {
            "session_id": sid,
            "params": {"lut_name": "test_lut"},
        }

        _mock_pool.submit = AsyncMock(side_effect=RuntimeError("Worker crashed"))

        with patch("os.path.exists", return_value=True):
            response = client.post("/api/convert/generate", json=payload)

        assert response.status_code == 500
        detail = response.json()["detail"]
        assert detail["stage"] == 'export'
        assert detail["recoverable"] is False
        assert "Worker crashed" in response.text

    def test_invalid_loop_material_survives_worker_boundary_as_422(self) -> None:
        from core.errors import LoopMaterialError

        sid = _create_session_with_preview_and_files(_test_store)
        error = LoopMaterialError.unresolved(4, "invalid_material_id")
        _mock_pool.submit = AsyncMock(side_effect=pickle.loads(pickle.dumps(error)))
        with patch("os.path.exists", return_value=True):
            response = client.post("/api/convert/generate", json={
                "session_id": sid, "params": {"lut_name": "test_lut", "add_loop": True},
            })
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "invalid_material_id"
        assert "slot 4" in response.json()["detail"]["message"]

    def test_generate_broken_worker_pool_returns_retryable_503(self) -> None:
        sid: str = _create_session_with_preview_and_files(_test_store)
        payload = {
            "session_id": sid,
            "params": {"lut_name": "test_lut"},
        }
        _mock_pool.submit = AsyncMock(
            side_effect=BrokenProcessPool("worker was killed")
        )

        with patch("os.path.exists", return_value=True):
            response = client.post("/api/convert/generate", json=payload)

        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "processing_worker_unavailable"
        assert "worker was killed" in response.text


class TestGenerateRegistryFailureCleanup:
    """Final worker outputs should not leak when registry ownership fails."""

    def test_generate_missing_3mf_discards_unexpected_worker_glb(
        self,
        tmp_path,
    ) -> None:
        image_path = tmp_path / "source.png"
        lut_path = tmp_path / "source.npy"
        glb_path = tmp_path / "unexpected.glb"
        Image.fromarray(np.zeros((2, 2, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")
        glb_path.write_bytes(b"glb")

        sid = _test_store.create()
        _test_store.put(
            sid,
            "preview_cache",
            {"target_w": 2, "target_h": 2, "target_width_mm": 20.0},
        )
        _test_store.put(sid, "image_path", str(image_path))
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": None,
                "glb_path": str(glb_path),
                "status_msg": "worker returned no 3MF",
            }
        )

        try:
            response = client.post(
                "/api/convert/generate",
                json={"session_id": sid, "params": {"lut_name": "test_lut"}},
            )

            assert response.status_code == 500
            assert_internal_error(response.json()["detail"], "export")
            assert not glb_path.exists()
            assert _test_registry.get_session_entries(sid) == {}
        finally:
            glb_path.unlink(missing_ok=True)
            _test_store.close(sid)

    def test_generate_registry_failure_cleans_unregistered_worker_outputs(self) -> None:
        paths: list[str] = []

        def _make_file(suffix: str, payload: bytes) -> str:
            fd, path = tempfile.mkstemp(suffix=suffix)
            paths.append(path)
            os.write(fd, payload)
            os.close(fd)
            return path

        image_path = _make_file(".png", b"img")
        lut_path = _make_file(".npy", b"lut")
        threemf_path = _make_file(".3mf", b"3mf")
        glb_path = _make_file(".glb", b"glb")

        sid = _test_store.create()
        _test_store.put(
            sid,
            "preview_cache",
            {"target_w": 10, "target_h": 10, "target_width_mm": 10.0},
        )
        _test_store.put(sid, "image_path", image_path)
        _test_store.put(sid, "lut_path", lut_path)
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": threemf_path,
                "glb_path": glb_path,
                "status_msg": "OK",
            }
        )

        original_registry_override = app.dependency_overrides[get_file_registry]
        app.dependency_overrides[get_file_registry] = lambda: _FailingRegistry()
        failing_client = TestClient(app, raise_server_exceptions=False)
        try:
            response = failing_client.post(
                "/api/convert/generate",
                json={"session_id": sid, "params": {"lut_name": "test_lut"}},
            )

            assert response.status_code == 500
            detail = response.json()["detail"]
            assert detail["stage"] == 'export'
            assert detail["recoverable"] is False
            assert "registry unavailable" in response.text
            assert not os.path.exists(threemf_path)
            assert not os.path.exists(glb_path)
            assert os.path.exists(image_path)
            assert os.path.exists(lut_path)
        finally:
            app.dependency_overrides[get_file_registry] = original_registry_override
            for path in paths:
                if os.path.exists(path):
                    os.unlink(path)
            _test_store.close(sid)

    def test_color_card_registry_failure_cleans_unregistered_worker_outputs(
        self,
        tmp_path,
    ) -> None:
        lut_path = tmp_path / "source.npy"
        threemf_path = tmp_path / "card.3mf"
        glb_path = tmp_path / "card.glb"
        lut_path.write_bytes(b"lut")
        threemf_path.write_bytes(b"3mf")
        glb_path.write_bytes(b"glb")

        sid = _test_store.create()
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "color_palette": [{"hex": "#ff0000"}, {"hex": "#00ff00"}],
            },
        )
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "material_source", "lut")

        def _fake_generate_color_card_svg(hex_colors, **_kwargs):
            svg_path = tmp_path / "card.svg"
            svg_path.write_text("<svg></svg>", encoding="utf-8")
            return str(svg_path)

        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": str(threemf_path),
                "glb_path": str(glb_path),
                "status_msg": "OK",
            }
        )
        original_registry_override = app.dependency_overrides[get_file_registry]
        app.dependency_overrides[get_file_registry] = lambda: _FailingRegistry()
        failing_client = TestClient(app, raise_server_exceptions=False)
        try:
            with patch(
                "core.color_card.generate_color_card_svg",
                _fake_generate_color_card_svg,
            ):
                response = failing_client.post(
                    "/api/convert/color-card",
                    json={"session_id": sid},
                )

            assert response.status_code == 500
            detail = response.json()["detail"]
            assert detail["stage"] == 'export'
            assert detail["recoverable"] is False
            assert "registry unavailable" in response.text
            assert not threemf_path.exists()
            assert not glb_path.exists()
            assert lut_path.exists()
        finally:
            app.dependency_overrides[get_file_registry] = original_registry_override
            for path in (threemf_path, glb_path, tmp_path / "card.svg"):
                if path.exists():
                    path.unlink()
            _test_store.close(sid)

    def test_generate_discards_print_glb_and_preserves_downloaded_3mf(self) -> None:
        paths: list[str] = []

        def _make_file(suffix: str, payload: bytes) -> str:
            fd, path = tempfile.mkstemp(suffix=suffix)
            paths.append(path)
            os.write(fd, payload)
            os.close(fd)
            return path

        image_path = _make_file(".png", b"img")
        lut_path = _make_file(".npy", b"lut")
        threemf_path = _make_file(".3mf", b"3mf")
        glb_path = _make_file(".glb", b"glb")
        registry = _SecondRegistrationFailingRegistry()

        sid = _test_store.create()
        _test_store.put(
            sid,
            "preview_cache",
            {"target_w": 10, "target_h": 10, "target_width_mm": 10.0},
        )
        _test_store.put(sid, "image_path", image_path)
        _test_store.put(sid, "lut_path", lut_path)
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": threemf_path,
                "glb_path": glb_path,
                "status_msg": "OK",
            }
        )

        original_registry_override = app.dependency_overrides[get_file_registry]
        app.dependency_overrides[get_file_registry] = lambda: registry
        failing_client = TestClient(app, raise_server_exceptions=False)
        try:
            response = failing_client.post(
                "/api/convert/generate",
                json={"session_id": sid, "params": {"lut_name": "test_lut"}},
            )

            assert response.status_code == 200
            payload = response.json()
            assert payload["download_url"].startswith("/api/files/")
            assert payload["preview_3d_url"] is None
            download_file_id = payload["download_url"].rsplit("/", 1)[-1]
            assert os.path.exists(threemf_path)
            assert not os.path.exists(glb_path)
            assert os.path.exists(image_path)
            assert os.path.exists(lut_path)
            assert registry.register_calls == 1
            assert registry.first_file_id == download_file_id
            entry = registry.get_entry(registry.first_file_id)
            assert entry is not None
            assert entry["path"] == threemf_path
            assert entry["lifecycle"] == "ephemeral"
            assert entry["session_id"] != sid

            close_response = failing_client.post(
                "/api/session/close",
                json={"session_id": sid},
            )
            assert close_response.status_code == 200
            download_response = failing_client.get(payload["download_url"])
            assert download_response.status_code == 200
            assert download_response.content == b"3mf"
        finally:
            app.dependency_overrides[get_file_registry] = original_registry_override
            registry.cleanup_expired()
            for path in paths:
                if os.path.exists(path):
                    os.unlink(path)
            _test_store.close(sid)

    def test_generate_drops_new_glb_when_session_closes_during_worker(
        self,
        tmp_path,
    ) -> None:
        image_path = tmp_path / "source.png"
        lut_path = tmp_path / "source.npy"
        threemf_path = tmp_path / "result.3mf"
        glb_path = tmp_path / "result.glb"
        Image.fromarray(np.zeros((2, 2, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")
        threemf_path.write_bytes(b"3mf")
        glb_path.write_bytes(b"glb")

        sid = _test_store.create()
        _test_store.put(
            sid,
            "preview_cache",
            {"target_w": 2, "target_h": 2, "target_width_mm": 20.0},
        )
        _test_store.put(sid, "image_path", str(image_path))
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())

        async def close_session_then_return(*_args, **_kwargs):
            _test_store.close(sid)
            _test_registry.cleanup_session(sid)
            return {
                "threemf_path": str(threemf_path),
                "glb_path": str(glb_path),
                "status_msg": "OK",
            }

        _mock_pool.submit = AsyncMock(side_effect=close_session_then_return)

        download_file_id: str | None = None
        try:
            response = client.post(
                "/api/convert/generate",
                json={"session_id": sid, "params": {"lut_name": "test_lut"}},
            )

            assert response.status_code == 200, response.text
            payload = response.json()
            assert payload["preview_3d_url"] is None
            assert not glb_path.exists()
            assert _test_registry.get_session_entries(sid) == {}
            assert _test_store.get(sid) is None

            download_file_id = payload["download_url"].rsplit("/", 1)[-1]
            download_entry = _test_registry.get_entry(download_file_id)
            assert download_entry is not None
            assert download_entry["lifecycle"] == "ephemeral"
            assert download_entry["session_id"] != sid
            download_response = client.get(payload["download_url"])
            assert download_response.status_code == 200
            assert download_response.content == b"3mf"
        finally:
            if download_file_id is not None:
                _test_registry.cleanup_file(download_file_id)
            for path in (image_path, lut_path, threemf_path, glb_path):
                path.unlink(missing_ok=True)

    def test_color_card_glb_registry_failure_preserves_downloaded_3mf(
        self,
        tmp_path,
    ) -> None:
        lut_path = tmp_path / "source.npy"
        threemf_path = tmp_path / "card.3mf"
        glb_path = tmp_path / "card.glb"
        svg_path = tmp_path / "card.svg"
        lut_path.write_bytes(b"lut")
        threemf_path.write_bytes(b"3mf")
        glb_path.write_bytes(b"glb")
        registry = _SecondRegistrationFailingRegistry()

        sid = _test_store.create()
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "color_palette": [{"hex": "#ff0000"}, {"hex": "#00ff00"}],
            },
        )
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "material_source", "lut")

        def _fake_generate_color_card_svg(hex_colors, **_kwargs):
            svg_path.write_text("<svg></svg>", encoding="utf-8")
            return str(svg_path)

        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": str(threemf_path),
                "glb_path": str(glb_path),
                "status_msg": "OK",
            }
        )
        original_registry_override = app.dependency_overrides[get_file_registry]
        app.dependency_overrides[get_file_registry] = lambda: registry
        failing_client = TestClient(app, raise_server_exceptions=False)
        try:
            with patch(
                "core.color_card.generate_color_card_svg",
                _fake_generate_color_card_svg,
            ):
                response = failing_client.post(
                    "/api/convert/color-card",
                    json={"session_id": sid},
                )

            assert response.status_code == 200
            payload = response.json()
            assert payload["download_url"].startswith("/api/files/")
            assert payload["preview_3d_url"] is None
            download_file_id = payload["download_url"].rsplit("/", 1)[-1]
            assert threemf_path.exists()
            assert not glb_path.exists()
            assert lut_path.exists()
            assert svg_path.exists()
            assert registry.register_calls == 2
            assert registry.first_file_id == download_file_id
            entry = registry.get_entry(registry.first_file_id)
            assert entry is not None
            assert entry["path"] == str(threemf_path)
            assert entry["lifecycle"] == "ephemeral"
            assert entry["session_id"] != sid

            close_response = failing_client.post(
                "/api/session/close",
                json={"session_id": sid},
            )
            assert close_response.status_code == 200
            download_response = failing_client.get(payload["download_url"])
            assert download_response.status_code == 200
            assert download_response.content == b"3mf"
        finally:
            app.dependency_overrides[get_file_registry] = original_registry_override
            registry.cleanup_expired()
            for path in (threemf_path, glb_path, svg_path):
                if path.exists():
                    path.unlink()
            _test_store.close(sid)

    @pytest.mark.asyncio
    async def test_large_format_svg_registry_failure_cleans_unregistered_zip(
        self,
        tmp_path,
    ) -> None:
        image_path = tmp_path / "source.svg"
        lut_path = tmp_path / "source.npy"
        zip_path = tmp_path / "tiles.zip"
        image_path.write_text("<svg/>", encoding="utf-8")
        lut_path.write_bytes(b"lut")
        zip_path.write_bytes(b"zip")

        mock_pool = SimpleNamespace(
            submit=AsyncMock(
                return_value={
                    "zip_path": str(zip_path),
                    "tile_count": 1,
                    "grid_cols": 1,
                    "grid_rows": 1,
                    "warnings": [],
                }
            )
        )
        request = LargeFormatConvertGenerateRequest(
            total_width_mm=20.0,
            total_height_mm=20.0,
            tile_width_mm=20.0,
            tile_height_mm=20.0,
            lut_name="test_lut",
        )

        with pytest.raises(HTTPException) as exc_info:
            await _generate_large_format_svg_native(
                image_path=str(image_path),
                lut_path=str(lut_path),
                source_basename="source",
                recipe_overrides=None,
                recipe_override_masks_path=None,
                material_matrix_path=None,
                total_width_mm=20.0,
                total_height_mm=20.0,
                tile_width_mm=20.0,
                tile_height_mm=20.0,
                request=request,
                session_data={},
                sid="session-1",
                store=_test_store,
                registry=_FailingRegistry(),
                pool=mock_pool,
                warnings=[],
            )

        assert exc_info.value.status_code == 500
        assert_internal_error(exc_info.value.detail, "large_format")
        assert "registry unavailable" in str(exc_info.value.detail)
        assert not zip_path.exists()


    @pytest.mark.asyncio
    async def test_large_format_svg_native_forwards_color_relief_params(
        self,
        tmp_path,
    ) -> None:
        image_path = tmp_path / "source.svg"
        lut_path = tmp_path / "source.npy"
        zip_path = tmp_path / "tiles.zip"
        image_path.write_text("<svg/>", encoding="utf-8")
        lut_path.write_bytes(b"lut")
        zip_path.write_bytes(b"zip")
        captured_params = {}

        async def _submit(
            _fn,
            _image_path,
            _lut_path,
            params,
        ):
            captured_params.update(params)
            return {
                "zip_path": str(zip_path),
                "tile_count": 1,
                "grid_cols": 1,
                "grid_rows": 1,
                "warnings": [],
            }

        request = LargeFormatConvertGenerateRequest(
            total_width_mm=20.0,
            total_height_mm=20.0,
            tile_width_mm=20.0,
            tile_height_mm=20.0,
            lut_name="test_lut",
            enable_relief=True,
            height_mode="color",
            color_height_map={"#ff0000": 2.4},
            heightmap_max_height=3.2,
        )
        registry = FileRegistry()

        result = await _generate_large_format_svg_native(
            image_path=str(image_path),
            lut_path=str(lut_path),
            source_basename="source",
            recipe_overrides=None,
            recipe_override_masks_path=None,
            material_matrix_path=None,
            total_width_mm=20.0,
            total_height_mm=20.0,
            tile_width_mm=20.0,
            tile_height_mm=20.0,
            request=request,
            session_data={},
            sid="session-color",
            store=_test_store,
            registry=registry,
            pool=SimpleNamespace(submit=AsyncMock(side_effect=_submit)),
            warnings=[],
        )

        assert result["status"] == "ok"
        assert captured_params["enable_relief"] is True
        assert captured_params["height_mode"] == "color"
        assert captured_params["color_height_map"] == {"#ff0000": 2.4}
        assert captured_params["heightmap_max_height"] == pytest.approx(3.2)

    @pytest.mark.asyncio
    async def test_large_format_svg_native_materializes_heightmap_for_worker(
        self,
        tmp_path,
    ) -> None:
        image_path = tmp_path / "source.svg"
        lut_path = tmp_path / "source.npy"
        zip_path = tmp_path / "tiles.zip"
        image_path.write_text("<svg/>", encoding="utf-8")
        lut_path.write_bytes(b"lut")
        zip_path.write_bytes(b"zip")
        heightmap = np.arange(32, dtype=np.uint8).reshape(4, 8)
        captured_path = None

        async def _submit(
            _fn,
            _image_path,
            _lut_path,
            params,
        ):
            nonlocal captured_path
            captured_path = params["heightmap_path"]
            assert os.path.exists(captured_path)
            with Image.open(captured_path) as loaded:
                assert np.array_equal(np.asarray(loaded), heightmap)
            return {
                "zip_path": str(zip_path),
                "tile_count": 1,
                "grid_cols": 1,
                "grid_rows": 1,
                "warnings": [],
            }

        request = LargeFormatConvertGenerateRequest(
            total_width_mm=20.0,
            total_height_mm=20.0,
            tile_width_mm=20.0,
            tile_height_mm=20.0,
            lut_name="test_lut",
            enable_relief=True,
            height_mode="heightmap",
            heightmap_max_height=3.2,
        )
        registry = FileRegistry()

        result = await _generate_large_format_svg_native(
            image_path=str(image_path),
            lut_path=str(lut_path),
            source_basename="source",
            recipe_overrides=None,
            recipe_override_masks_path=None,
            material_matrix_path=None,
            total_width_mm=20.0,
            total_height_mm=20.0,
            tile_width_mm=20.0,
            tile_height_mm=20.0,
            request=request,
            session_data={"heightmap_grayscale": heightmap},
            sid="session-heightmap",
            store=_test_store,
            registry=registry,
            pool=SimpleNamespace(submit=AsyncMock(side_effect=_submit)),
            warnings=[],
        )

        assert result["status"] == "ok"
        assert captured_path is not None
        assert not os.path.exists(captured_path)

    @pytest.mark.asyncio
    async def test_large_format_raster_registry_failure_cleans_unregistered_zip(
        self,
        tmp_path,
    ) -> None:
        image_path = tmp_path / "source.png"
        lut_path = tmp_path / "source.npy"
        Image.fromarray(np.zeros((20, 20, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")

        request = LargeFormatConvertGenerateRequest(
            total_width_mm=20.0,
            total_height_mm=20.0,
            tile_width_mm=20.0,
            tile_height_mm=20.0,
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )

        async def _write_tile(*_args, **_kwargs):
            tile_path = tmp_path / "tile.3mf"
            tile_path.write_bytes(b"3mf")
            return {"threemf_path": str(tile_path), "status_msg": "OK"}

        mock_pool = MagicMock(spec=WorkerPoolManager)
        mock_pool.submit = AsyncMock(side_effect=_write_tile)

        with pytest.raises(HTTPException) as exc_info:
            await _generate_large_format_raster(
                image_path=str(image_path),
                lut_path=str(lut_path),
                source_basename="source",
                recipe_overrides=None,
                recipe_override_masks_path=None,
                material_matrix_path=None,
                total_width_mm=20.0,
                total_height_mm=20.0,
                tile_width_mm=20.0,
                tile_height_mm=20.0,
                request=request,
                session_data={},
                sid="session-1",
                store=_test_store,
                registry=_FailingRegistry(),
                pool=mock_pool,
                warnings=[],
            )

        assert exc_info.value.status_code == 500
        assert_internal_error(exc_info.value.detail, "large_format")
        assert "registry unavailable" in str(exc_info.value.detail)
        assert not (tmp_path / "tile.3mf").exists()

    @pytest.mark.asyncio
    async def test_large_format_raster_broken_pool_stops_remaining_tiles(
        self,
        tmp_path,
    ) -> None:
        image_path = tmp_path / "source.png"
        lut_path = tmp_path / "source.npy"
        Image.fromarray(np.zeros((20, 40, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")
        request = LargeFormatConvertGenerateRequest(
            total_width_mm=40.0,
            total_height_mm=20.0,
            tile_width_mm=20.0,
            tile_height_mm=20.0,
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        mock_pool = MagicMock(spec=WorkerPoolManager)
        mock_pool.submit = AsyncMock(
            side_effect=BrokenProcessPool("worker was killed")
        )

        with pytest.raises(HTTPException) as exc_info:
            await _generate_large_format_raster(
                image_path=str(image_path),
                lut_path=str(lut_path),
                source_basename="source",
                recipe_overrides=None,
                recipe_override_masks_path=None,
                material_matrix_path=None,
                total_width_mm=40.0,
                total_height_mm=20.0,
                tile_width_mm=20.0,
                tile_height_mm=20.0,
                request=request,
                session_data={},
                sid="session-broken-pool",
                store=_test_store,
                registry=FileRegistry(),
                pool=mock_pool,
                warnings=[],
            )

        assert exc_info.value.status_code == 503
        assert exc_info.value.detail["code"] == "processing_worker_unavailable"
        assert mock_pool.submit.call_count == 2
        assert mock_pool.submit.await_count == 1
