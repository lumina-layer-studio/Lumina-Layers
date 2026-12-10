"""Unit and route tests for oversized card image uploads (HTTP 413 guardrails)."""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
from PIL import Image

import api.file_bridge as file_bridge
import api.routers.system as system_router
from api.app import create_app
from api.dependencies import get_file_registry, get_session_store
from api.file_bridge import (
    UploadedImageTooLargeError,
    ensure_png_tempfile,
    upload_to_ndarray,
)
from api.file_registry import FileRegistry
from api.session_store import SessionStore


def _make_png_bytes(width: int = 8, height: int = 6) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (120, 140, 160)).save(buf, format="PNG")
    return buf.getvalue()


def _make_tiff_bytes(width: int = 8, height: int = 6) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (120, 140, 160)).save(buf, format="TIFF")
    return buf.getvalue()


def _make_zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", "{}")
    return buf.getvalue()


def _make_upload(filename: str, content: bytes, content_type: str = "image/png") -> UploadFile:
    mock_file = MagicMock(spec=UploadFile)
    mock_file.filename = filename
    mock_file.content_type = content_type
    mock_file.read = AsyncMock(return_value=content)
    return mock_file


def _make_client() -> TestClient:
    app = create_app()
    store = SessionStore(ttl=1800)
    registry = FileRegistry()
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    return TestClient(app, raise_server_exceptions=False)


class TestUploadToNdarrayOversizedGuard:
    """upload_to_ndarray must convert Pillow bomb errors/warnings into UploadedImageTooLargeError."""

    def test_decompression_bomb_error_raises_uploaded_image_too_large(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            file_bridge.Image,
            "open",
            lambda _buf: (_ for _ in ()).throw(
                Image.DecompressionBombError("private pixel diagnostic")
            ),
        )
        upload = _make_upload("card_200mp.jpg", b"fake-jpeg", "image/jpeg")

        with pytest.raises(UploadedImageTooLargeError) as exc_info:
            asyncio.run(upload_to_ndarray(upload))

        err = exc_info.value
        assert err.status_code == 413
        assert err.http_detail["code"] == "source_image_too_large"
        assert "private pixel diagnostic" not in err.http_detail["message"]

    def test_decompression_bomb_warning_is_promoted_and_raises_too_large(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # 4x3 = 12 pixels > MAX_IMAGE_PIXELS=8 triggers DecompressionBombWarning (< 2x threshold).
        monkeypatch.setattr(file_bridge.Image, "MAX_IMAGE_PIXELS", 8)
        upload = _make_upload("card_100mp.png", _make_png_bytes(4, 3), "image/png")

        with pytest.raises(UploadedImageTooLargeError) as exc_info:
            asyncio.run(upload_to_ndarray(upload))

        assert exc_info.value.status_code == 413
        assert exc_info.value.http_detail["code"] == "source_image_too_large"

    def test_normal_image_decodes_to_rgb_ndarray(self) -> None:
        upload = _make_upload("normal.png", _make_png_bytes(8, 6), "image/png")

        arr = asyncio.run(upload_to_ndarray(upload))

        assert arr.shape == (6, 8, 3)


class TestCardRoutesReturn413OnOversizedImages:
    """All LUT extractor, ColorChecker, and gradient-card routes return 413 instead of 500."""

    def test_extractor_extract_returns_413(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(file_bridge.Image, "MAX_IMAGE_PIXELS", 8)
        client = _make_client()

        response = client.post(
            "/api/extractor/extract",
            files={"image": ("card.png", _make_png_bytes(4, 3), "image/png")},
            data={
                "corner_points": json.dumps([[0, 0], [3, 0], [3, 2], [0, 2]]),
                "color_mode": "4-Color",
            },
        )

        assert response.status_code == 413
        assert response.json()["detail"]["code"] == "source_image_too_large"

    def test_extractor_rotate_returns_413(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(file_bridge.Image, "MAX_IMAGE_PIXELS", 8)
        client = _make_client()

        response = client.post(
            "/api/extractor/rotate",
            files={"image": ("card.png", _make_png_bytes(4, 3), "image/png")},
            data={"direction": "cw"},
        )

        assert response.status_code == 413
        assert response.json()["detail"]["code"] == "source_image_too_large"

    def test_extractor_preview_wb_returns_413(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(file_bridge.Image, "MAX_IMAGE_PIXELS", 8)
        client = _make_client()

        response = client.post(
            "/api/extractor/preview-wb",
            files={"image": ("card.png", _make_png_bytes(4, 3), "image/png")},
        )

        assert response.status_code == 413
        assert response.json()["detail"]["code"] == "source_image_too_large"

    def test_extractor_colorchecker_source_returns_413(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import core.colorchecker.image_io as cc_image_io

        monkeypatch.setattr(cc_image_io.Image, "MAX_IMAGE_PIXELS", 8)
        client = _make_client()

        response = client.post(
            "/api/extractor/colorchecker-source",
            files={"image": ("cc.png", _make_png_bytes(4, 3), "image/png")},
        )

        assert response.status_code == 413
        assert response.json()["detail"]["code"] == "source_image_too_large"

    def test_system_preview_resources_colorchecker_returns_413(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import core.colorchecker.image_io as cc_image_io

        monkeypatch.setattr(cc_image_io.Image, "MAX_IMAGE_PIXELS", 8)
        client = _make_client()

        response = client.post(
            "/api/system/preview-resources",
            data={"context": "colorchecker"},
            files={"file": ("cc.png", _make_png_bytes(4, 3), "image/png")},
        )

        assert response.status_code == 413
        assert response.json()["detail"]["code"] == "source_image_too_large"

    @pytest.mark.parametrize("oversized_substrate", ["white", "black"])
    def test_gradient_card_extract_returns_413_for_oversized_substrate(
        self,
        monkeypatch: pytest.MonkeyPatch,
        oversized_substrate: str,
    ) -> None:
        client = _make_client()
        white_bytes = _make_png_bytes(12, 8)
        black_bytes = _make_png_bytes(12, 8)

        async def _fake_upload_to_ndarray(upload: UploadFile):  # noqa: ANN001
            if oversized_substrate == "white" and upload.filename == "white.png":
                raise UploadedImageTooLargeError()
            if oversized_substrate == "black" and upload.filename == "black.png":
                raise UploadedImageTooLargeError()
            return SimpleNamespace(shape=(8, 12, 3))

        monkeypatch.setattr(
            "api.routers.single_stage.upload_to_ndarray",
            _fake_upload_to_ndarray,
        )

        response = client.post(
            "/api/extractor/extract-gradient-card-stage-a",
            files={
                "white_image": ("white.png", white_bytes, "image/png"),
                "black_image": ("black.png", black_bytes, "image/png"),
                "dataset_zip": ("kit.zip", _make_zip_bytes(), "application/zip"),
            },
            data={
                "white_corner_points": json.dumps([[0, 0], [10, 0], [10, 7], [0, 7]]),
                "black_corner_points": json.dumps([[0, 0], [10, 0], [10, 7], [0, 7]]),
            },
        )

        assert response.status_code == 413
        assert response.json()["detail"]["code"] == "source_image_too_large"


class TestImagePreviewOversizedGuard:
    """ensure_png_tempfile, _prepare_browser_preview, and /api/system/image-preview return 413 cleanly."""

    def test_ensure_png_tempfile_decompression_bomb_error_returns_413_and_cleans_temp(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path,
    ) -> None:
        monkeypatch.setattr("config.TEMP_DIR", str(tmp_path))
        monkeypatch.setattr(file_bridge, "HAS_HEIF", True)
        monkeypatch.setattr(
            file_bridge.Image,
            "open",
            lambda _path: (_ for _ in ()).throw(
                Image.DecompressionBombError("private bomb detail")
            ),
        )
        upload = _make_upload("huge.heic", _make_png_bytes(4, 3), "image/heic")

        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(ensure_png_tempfile(upload))

        assert exc_info.value.status_code == 413
        assert exc_info.value.detail["code"] == "source_image_too_large"
        assert "private bomb detail" not in exc_info.value.detail["message"]
        assert list(tmp_path.iterdir()) == []

    def test_ensure_png_tempfile_decompression_bomb_warning_returns_413_and_cleans_temp(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path,
    ) -> None:
        monkeypatch.setattr("config.TEMP_DIR", str(tmp_path))
        monkeypatch.setattr(file_bridge, "HAS_HEIF", True)
        monkeypatch.setattr(file_bridge.Image, "MAX_IMAGE_PIXELS", 8)
        upload = _make_upload("huge.heic", _make_png_bytes(4, 3), "image/heic")

        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(ensure_png_tempfile(upload))

        assert exc_info.value.status_code == 413
        assert exc_info.value.detail["code"] == "source_image_too_large"
        assert list(tmp_path.iterdir()) == []

    def test_prepare_browser_preview_decompression_bomb_raises_uploaded_image_too_large(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path,
    ) -> None:
        image_path = tmp_path / "huge.tiff"
        image_path.write_bytes(_make_tiff_bytes(4, 3))
        monkeypatch.setattr(system_router.Image, "MAX_IMAGE_PIXELS", 8)

        with pytest.raises(UploadedImageTooLargeError) as exc_info:
            system_router._prepare_browser_preview(str(image_path))

        assert exc_info.value.status_code == 413
        assert exc_info.value.http_detail["code"] == "source_image_too_large"

    @pytest.mark.parametrize(
        ("filename", "payload_fn", "mime_type"),
        [
            ("oversized.png", _make_png_bytes, "image/png"),
            ("oversized.tiff", _make_tiff_bytes, "image/tiff"),
        ],
    )
    def test_system_image_preview_route_returns_413_and_cleans_temp(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path,
        filename: str,
        payload_fn,
        mime_type: str,
    ) -> None:
        monkeypatch.setattr("config.TEMP_DIR", str(tmp_path))
        monkeypatch.setattr(system_router.Image, "MAX_IMAGE_PIXELS", 8)
        client = _make_client()

        response = client.post(
            "/api/system/image-preview",
            files={"file": (filename, payload_fn(4, 3), mime_type)},
        )

        assert response.status_code == 413
        assert response.json()["detail"]["code"] == "source_image_too_large"
        assert list(tmp_path.iterdir()) == []

    def test_system_image_preview_route_decompression_bomb_error_returns_413_and_cleans_temp(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path,
    ) -> None:
        monkeypatch.setattr("config.TEMP_DIR", str(tmp_path))
        monkeypatch.setattr(
            system_router.Image,
            "open",
            lambda _path: (_ for _ in ()).throw(
                Image.DecompressionBombError("200MP bomb")
            ),
        )
        client = _make_client()

        response = client.post(
            "/api/system/image-preview",
            files={"file": ("oversized_200mp.tiff", _make_tiff_bytes(4, 3), "image/tiff")},
        )

        assert response.status_code == 413
        assert response.json()["detail"]["code"] == "source_image_too_large"
        assert list(tmp_path.iterdir()) == []
