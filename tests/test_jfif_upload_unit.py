"""JFIF uploads must pass extension validation and produce readable previews."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from api.app import create_app
from api.dependencies import get_file_registry
from api.file_registry import FileRegistry
from tests.structured_error_assertions import assert_internal_error


@pytest.mark.parametrize("filename", ["photo.jfif", "photo.JFIF"])
@pytest.mark.parametrize("content_type", ["image/jpeg", "application/octet-stream"])
def test_jfif_upload_preview_is_readable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    filename: str,
    content_type: str,
) -> None:
    monkeypatch.setattr("config.TEMP_DIR", str(tmp_path))
    buffer = io.BytesIO()
    Image.new("RGB", (6, 5), (230, 40, 70)).save(buffer, format="JPEG")
    payload = buffer.getvalue()
    assert b"JFIF\x00" in payload

    app = create_app()
    registry = FileRegistry()
    app.dependency_overrides[get_file_registry] = lambda: registry
    with TestClient(app) as client:
        response = client.post(
            "/api/system/image-preview",
            files={"file": (filename, payload, content_type)},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["width"], body["height"]) == (6, 5)

        preview = client.get(body["preview_url"])
        assert preview.status_code == 200
        assert preview.headers["content-type"] == "image/png"
        assert preview.content.startswith(b"\x89PNG\r\n\x1a\n")
        with Image.open(io.BytesIO(payload)) as original, Image.open(
            io.BytesIO(preview.content)
        ) as image:
            image.load()
            assert image.format == "PNG"
            assert image.size == (6, 5)
            assert image.convert("RGB").tobytes() == original.convert("RGB").tobytes()
        registry.clear_all()
        assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("failure_stage", ["rename", "register"])
def test_jfif_preview_preparation_failure_removes_owned_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure_stage: str,
) -> None:
    monkeypatch.setattr("config.TEMP_DIR", str(tmp_path))
    buffer = io.BytesIO()
    Image.new("RGB", (6, 5), (230, 40, 70)).save(buffer, format="JPEG")
    app = create_app()
    registry = FileRegistry()
    app.dependency_overrides[get_file_registry] = lambda: registry

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("Preview storage unavailable")

    with TestClient(app, raise_server_exceptions=False) as client:
        with monkeypatch.context() as fault:
            if failure_stage == "rename":
                fault.setattr("api.routers.system.os.replace", fail)
            else:
                fault.setattr(registry, "register_path", fail)
            response = client.post(
                "/api/system/image-preview",
                files={"file": ("photo.jfif", buffer.getvalue(), "image/jpeg")},
            )
    assert response.status_code == 500
    assert_internal_error(response.json()["detail"], "preview")
    assert list(tmp_path.iterdir()) == []


def test_corrupt_jfif_upload_is_rejected_and_cleaned_up(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("config.TEMP_DIR", str(tmp_path))
    with TestClient(create_app()) as client:
        response = client.post(
            "/api/system/image-preview",
            files={"file": ("broken.jfif", b"not an image", "image/jpeg")},
        )
    assert response.status_code == 422, response.text
    assert list(tmp_path.iterdir()) == []
