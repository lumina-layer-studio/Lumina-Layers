"""Single-stage dataset extraction and Stage A fitting routes: sessions, uploads,
unsafe zip entries, registration rollback and redacted internal errors.
"""

from __future__ import annotations

import io
import json
import logging
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.file_bridge as file_bridge
from api.app import create_app
from api.dependencies import get_file_registry, get_session_store
from api.file_registry import FileRegistry
from api.session_store import SessionStore
from core.single_stage import (
    SingleStageExtractResult,
    StageAFitResult,
    extract_single_stage_dataset,
    fit_stage_a_from_stage_json,
)
from core.single_stage.processing import _safe_extract_zip
from tests.structured_error_assertions import assert_internal_error

from helpers_single_stage import (
    _RegisterPathFailingRegistry,
    _SecondPathFailingRegistry,
    _client_with_state,
    _png_bytes,
)


class _RegisterPathAndCleanupFailingRegistry(_RegisterPathFailingRegistry):
    """Registry stub that also fails when cleanup is attempted."""

    def __init__(self) -> None:
        super().__init__()
        self.cleanup_session_ids: list[str] = []

    def cleanup_session(self, session_id: str) -> int:
        self.cleanup_session_ids.append(session_id)
        raise RuntimeError("registry cleanup unavailable")


def test_extract_single_stage_route_creates_session(monkeypatch, tmp_path: Path) -> None:
    client, store, _ = _client_with_state()
    zip_path = tmp_path / "dataset.zip"
    stage_json_path = tmp_path / "1_single_stage.json"
    extract_root = tmp_path / "dataset"
    zip_path.write_bytes(b"zip")
    stage_json_path.write_text("{}", encoding="utf-8")
    extract_root.mkdir()

    async def _fake_upload_to_tempfile(*args, **kwargs):
        return str(zip_path)

    def _fake_extract_single_stage_dataset(*args, **kwargs):
        return SingleStageExtractResult(
            stage_json_path=str(stage_json_path),
            dataset_summary={
                "substrate_count": 1,
                "color_count": 1,
                "dataset_count": 1,
                "image_count": 2,
                "substrates": ["white"],
                "coverage": [{"substrate_id": "white", "colors": ["White"]}],
                "datasets": [],
            },
            warnings=["warn"],
            extracted_root=str(extract_root),
        )

    monkeypatch.setattr(
        "api.routers.single_stage.upload_to_tempfile",
        _fake_upload_to_tempfile,
    )
    monkeypatch.setattr(
        "api.routers.single_stage.extract_single_stage_dataset",
        _fake_extract_single_stage_dataset,
    )

    response = client.post(
        "/api/extractor/extract-single-stage",
        files={"dataset_zip": ("dataset.zip", b"zip", "application/zip")},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["stage_json_url"].startswith("/api/files/")
    assert body["warnings"] == ["warn"]

    session = store.get(body["session_id"])
    assert session is not None
    assert session["single_stage_stage_json_path"] == str(stage_json_path)


def test_extract_single_stage_route_preserves_upload_after_short_write(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, store, _ = _client_with_state()
    payload = b"single-stage zip bytes that require several writes"
    stage_json_path = tmp_path / "1_single_stage.json"
    extract_root = tmp_path / "dataset"
    stage_json_path.write_text("{}", encoding="utf-8")
    extract_root.mkdir()
    original_write = file_bridge.os.write
    written_lengths: list[int] = []

    def short_write(fd: int, data) -> int:  # noqa: ANN001
        chunk = bytes(data[:7])
        written_lengths.append(len(chunk))
        return original_write(fd, chunk)

    def _fake_extract_single_stage_dataset(zip_path: str) -> SingleStageExtractResult:
        assert Path(zip_path).read_bytes() == payload
        return SingleStageExtractResult(
            stage_json_path=str(stage_json_path),
            dataset_summary={
                "substrate_count": 1,
                "color_count": 1,
                "dataset_count": 1,
                "image_count": 2,
                "substrates": ["white"],
                "coverage": [{"substrate_id": "white", "colors": ["White"]}],
                "datasets": [],
            },
            warnings=[],
            extracted_root=str(extract_root),
        )

    monkeypatch.setattr("config.TEMP_DIR", str(tmp_path))
    monkeypatch.setattr(file_bridge.os, "write", short_write)
    monkeypatch.setattr(
        "api.routers.single_stage.extract_single_stage_dataset",
        _fake_extract_single_stage_dataset,
    )

    response = client.post(
        "/api/extractor/extract-single-stage",
        files={"dataset_zip": ("dataset.zip", payload, "application/zip")},
    )

    assert response.status_code == 200
    assert response.json()["stage_json_url"].startswith("/api/files/")
    assert len(written_lengths) > 1
    assert store.get(response.json()["session_id"]) is not None


def test_extract_single_stage_route_redacts_missing_labelme_json_path() -> None:
    client, _store, _registry = _client_with_state()
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("dataset/white/Red/sample.png", _png_bytes())
    payload.seek(0)

    response = client.post(
        "/api/extractor/extract-single-stage",
        files={
            "dataset_zip": ("dataset.zip", payload.getvalue(), "application/zip")
        },
    )

    assert response.status_code == 422
    detail = str(response.json()["detail"])
    normalized_detail = detail.replace("\\", "/")
    assert detail == "Missing LabelMe JSON files in dataset directory: white/Red"
    assert "output/temp" not in normalized_detail
    assert "single_stage_dataset_" not in normalized_detail
    assert "/private/" not in normalized_detail


def test_extract_single_stage_route_cleans_session_when_registration_fails(
    monkeypatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app()
    store = SessionStore(ttl=1800)
    registry = _RegisterPathAndCleanupFailingRegistry()
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(app, raise_server_exceptions=False)
    zip_path = tmp_path / "dataset.zip"
    stage_json_path = tmp_path / "1_single_stage.json"
    extract_root = tmp_path / "dataset"
    zip_path.write_bytes(b"zip")
    stage_json_path.write_text("{}", encoding="utf-8")
    extract_root.mkdir()

    async def _fake_upload_to_tempfile(*args, **kwargs):
        return str(zip_path)

    def _fake_extract_single_stage_dataset(*args, **kwargs):
        return SingleStageExtractResult(
            stage_json_path=str(stage_json_path),
            dataset_summary={"dataset_count": 1},
            warnings=[],
            extracted_root=str(extract_root),
        )

    monkeypatch.setattr(
        "api.routers.single_stage.upload_to_tempfile",
        _fake_upload_to_tempfile,
    )
    monkeypatch.setattr(
        "api.routers.single_stage.extract_single_stage_dataset",
        _fake_extract_single_stage_dataset,
    )
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.post(
            "/api/extractor/extract-single-stage",
            files={"dataset_zip": ("dataset.zip", b"zip", "application/zip")},
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    assert_internal_error(response.json()["detail"], "extractor")
    assert "registry backend unavailable" not in response.text
    assert registry.paths == [str(stage_json_path)]
    assert len(registry.cleanup_session_ids) == 1
    assert store._store == {}
    assert not zip_path.exists()
    assert not stage_json_path.exists()
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None)
        == "extractor_extract_single_stage_registration_failed"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.error_type == "RuntimeError"
    assert record.error_message == "registry backend unavailable"


def test_extract_single_stage_route_sanitizes_internal_file_error(
    monkeypatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, store, _ = _client_with_state()
    leaked_path = tmp_path / "missing" / "dataset_manifest.json"

    def _fake_extract_single_stage_dataset(*args, **kwargs):
        raise FileNotFoundError(f"manifest missing at {leaked_path}")

    monkeypatch.setattr(
        "api.routers.single_stage.extract_single_stage_dataset",
        _fake_extract_single_stage_dataset,
    )
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.post(
            "/api/extractor/extract-single-stage",
            files={"dataset_zip": ("dataset.zip", b"zip", "application/zip")},
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    assert_internal_error(response.json()["detail"], "extractor")
    assert str(leaked_path) not in response.text
    assert "manifest missing" not in response.text
    assert store._store == {}
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "extractor_extract_single_stage_failed"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.error_type == "FileNotFoundError"
    assert str(leaked_path) in record.error_message


@pytest.mark.parametrize("exception_type", [RuntimeError, ValueError, TypeError, OSError])
def test_extract_single_stage_route_redacts_internal_processing_errors(
    monkeypatch,
    caplog: pytest.LogCaptureFixture,
    exception_type: type[Exception],
) -> None:
    client, store, _ = _client_with_state()
    raw_message = (
        "Traceback in /Users/min/private/reference/step1.py: "
        "Request failed with status code 500"
    )

    def _fake_extract_single_stage_dataset(*args, **kwargs):
        raise exception_type(raw_message)

    monkeypatch.setattr(
        "api.routers.single_stage.extract_single_stage_dataset",
        _fake_extract_single_stage_dataset,
    )
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.post(
            "/api/extractor/extract-single-stage",
            files={"dataset_zip": ("dataset.zip", b"zip", "application/zip")},
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    assert_internal_error(response.json()["detail"], "extractor")
    assert raw_message not in response.text
    assert "/Users/min/private" not in response.text
    assert "Request failed with status code 500" not in response.text
    assert store._store == {}
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "extractor_extract_single_stage_failed"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.error_type == exception_type.__name__
    assert record.error_message == raw_message


def test_fit_stage_a_route_uses_session(monkeypatch, tmp_path: Path) -> None:
    client, store, _ = _client_with_state()
    stage_json_path = tmp_path / "1_single_stage.json"
    params_path = tmp_path / "stage_A_parameters.json"
    stage_json_path.write_text("{}", encoding="utf-8")
    params_path.write_text(json.dumps({"ok": True}), encoding="utf-8")

    session_id = store.create()
    store.put(session_id, "single_stage_stage_json_path", str(stage_json_path))

    def _fake_fit_stage_a_from_stage_json(path: str, output_path: str | None = None):
        assert path == str(stage_json_path)
        return StageAFitResult(
            params_path=str(params_path),
            fit_summary={
                "substrate_count": 1,
                "channel_count": 6,
                "substrates": ["white"],
                "colors": ["White"],
                "overall_validation": {"mean_delta_e": 1.2},
                "warnings": [],
            },
        )

    monkeypatch.setattr(
        "api.routers.single_stage.fit_stage_a_from_stage_json",
        _fake_fit_stage_a_from_stage_json,
    )

    response = client.post(
        "/api/extractor/fit-stage-a",
        data={"session_id": session_id},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["stage_a_params_url"].startswith("/api/files/")
    assert body["fit_summary"]["channel_count"] == 6


def test_fit_stage_a_session_route_rejects_expired_stage_json(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, store, _ = _client_with_state()
    session_id = store.create()
    stage_json_path = tmp_path / "expired_single_stage.json"
    store.put(session_id, "single_stage_stage_json_path", str(stage_json_path))
    fit_called = False

    def _fake_fit_stage_a_from_stage_json(path: str, output_path: str | None = None):
        nonlocal fit_called
        fit_called = True
        raise FileNotFoundError(f"Stage JSON not found: {path}")

    monkeypatch.setattr(
        "api.routers.single_stage.fit_stage_a_from_stage_json",
        _fake_fit_stage_a_from_stage_json,
    )

    response = client.post(
        "/api/extractor/fit-stage-a",
        data={"session_id": session_id},
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "expired" in detail
    assert str(stage_json_path) not in str(detail)
    assert fit_called is False


def test_fit_stage_a_session_route_maps_stage_json_race_to_expired(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, store, _ = _client_with_state()
    session_id = store.create()
    stage_json_path = tmp_path / "1_single_stage.json"
    stage_json_path.write_text("{}", encoding="utf-8")
    store.put(session_id, "single_stage_stage_json_path", str(stage_json_path))

    def _fake_fit_stage_a_from_stage_json(path: str, output_path: str | None = None):
        assert path == str(stage_json_path)
        stage_json_path.unlink()
        raise FileNotFoundError(f"Stage JSON not found: {path}")

    monkeypatch.setattr(
        "api.routers.single_stage.fit_stage_a_from_stage_json",
        _fake_fit_stage_a_from_stage_json,
    )

    response = client.post(
        "/api/extractor/fit-stage-a",
        data={"session_id": session_id},
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "expired" in detail
    assert str(stage_json_path) not in str(detail)


def test_fit_stage_a_session_route_requires_extracted_dataset() -> None:
    client, store, _ = _client_with_state()
    session_id = store.create()

    response = client.post(
        "/api/extractor/fit-stage-a",
        data={"session_id": session_id},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == (
        "Session does not contain an extracted single-stage dataset"
    )


def test_fit_stage_a_route_requires_input() -> None:
    client, _, _ = _client_with_state()
    response = client.post("/api/extractor/fit-stage-a", data={})
    assert response.status_code == 422


def test_fit_stage_a_route_accepts_uploaded_stage_json(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, store, registry = _client_with_state()
    uploaded_stage_json = tmp_path / "uploaded_stage.json"
    params_path = tmp_path / "stage_A_parameters.json"
    uploaded_stage_json.write_text("{}", encoding="utf-8")
    params_path.write_text(json.dumps({"ok": True}), encoding="utf-8")

    async def _fake_upload_to_tempfile(*args, **kwargs):
        return str(uploaded_stage_json)

    def _fake_fit_stage_a_from_stage_json(path: str, output_path: str | None = None):
        assert path == str(uploaded_stage_json)
        return StageAFitResult(
            params_path=str(params_path),
            fit_summary={
                "substrate_count": 1,
                "channel_count": 1,
                "substrates": ["white"],
                "colors": ["White"],
                "overall_validation": {},
                "warnings": [],
            },
        )

    monkeypatch.setattr(
        "api.routers.single_stage.upload_to_tempfile",
        _fake_upload_to_tempfile,
    )
    monkeypatch.setattr(
        "api.routers.single_stage.fit_stage_a_from_stage_json",
        _fake_fit_stage_a_from_stage_json,
    )

    response = client.post(
        "/api/extractor/fit-stage-a",
        files={"stage_json": ("1_single_stage.json", b"{}", "application/json")},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["stage_a_params_url"].startswith("/api/files/")

    resolved = registry.resolve(body["stage_a_params_url"].split("/")[-1])
    assert resolved is not None
    assert resolved[0] != str(params_path)
    assert resolved[1] == "stage_A_parameters.json"
    assert json.loads(Path(resolved[0]).read_text(encoding="utf-8")) == {"ok": True}

    stored_sessions = [
        store.get(session_id)
        for session_id in list(store._store.keys())
    ]
    assert any(
        session is not None
        and session.get("single_stage_stage_json_path") == str(uploaded_stage_json)
        for session in stored_sessions
    )


def test_fit_stage_a_upload_route_cleans_session_when_registration_fails(
    monkeypatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app()
    store = SessionStore(ttl=1800)
    registry = _RegisterPathAndCleanupFailingRegistry()
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(app, raise_server_exceptions=False)
    uploaded_stage_json = tmp_path / "uploaded_stage.json"
    params_path = tmp_path / "stage_A_parameters.json"
    uploaded_stage_json.write_text("{}", encoding="utf-8")
    params_path.write_text("{}", encoding="utf-8")

    async def _fake_upload_to_tempfile(*args, **kwargs):
        return str(uploaded_stage_json)

    def _fake_fit_stage_a_from_stage_json(path: str, output_path: str | None = None):
        assert path == str(uploaded_stage_json)
        return StageAFitResult(
            params_path=str(params_path),
            fit_summary={"ok": True},
        )

    monkeypatch.setattr(
        "api.routers.single_stage.upload_to_tempfile",
        _fake_upload_to_tempfile,
    )
    monkeypatch.setattr(
        "api.routers.single_stage.fit_stage_a_from_stage_json",
        _fake_fit_stage_a_from_stage_json,
    )
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.post(
            "/api/extractor/fit-stage-a",
            files={"stage_json": ("uploaded_stage.json", b"{}", "application/json")},
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    assert_internal_error(response.json()["detail"], "extractor")
    assert "registry backend unavailable" not in response.text
    assert len(registry.paths) == 1
    assert registry.paths[0] != str(params_path)
    assert Path(registry.paths[0]).name.startswith("stage_a_params_")
    assert not Path(registry.paths[0]).exists()
    assert len(registry.cleanup_session_ids) == 1
    assert store._store == {}
    assert not uploaded_stage_json.exists()
    assert not params_path.exists()
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "extractor_fit_stage_a_registration_failed"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.error_type == "RuntimeError"
    assert record.error_message == "registry backend unavailable"


def test_fit_stage_a_upload_route_cleans_session_when_fit_file_missing(
    monkeypatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client_app = create_app()
    store = SessionStore(ttl=1800)
    registry = FileRegistry()
    client_app.dependency_overrides[get_session_store] = lambda: store
    client_app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(client_app, raise_server_exceptions=False)
    uploaded_stage_json = tmp_path / "uploaded_stage.json"
    uploaded_stage_json.write_text("{}", encoding="utf-8")

    async def _fake_upload_to_tempfile(*args, **kwargs):
        return str(uploaded_stage_json)

    def _fake_fit_stage_a_from_stage_json(path: str, output_path: str | None = None):
        assert path == str(uploaded_stage_json)
        raise FileNotFoundError("reference assets missing")

    monkeypatch.setattr(
        "api.routers.single_stage.upload_to_tempfile",
        _fake_upload_to_tempfile,
    )
    monkeypatch.setattr(
        "api.routers.single_stage.fit_stage_a_from_stage_json",
        _fake_fit_stage_a_from_stage_json,
    )
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.post(
            "/api/extractor/fit-stage-a",
            files={"stage_json": ("uploaded_stage.json", b"{}", "application/json")},
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    assert_internal_error(response.json()["detail"], "extractor")
    assert "reference assets missing" not in response.text
    assert store._store == {}
    assert not uploaded_stage_json.exists()
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "extractor_fit_stage_a_failed"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.error_type == "FileNotFoundError"
    assert record.error_message == "reference assets missing"


@pytest.mark.parametrize("exception_type", [RuntimeError, ValueError, TypeError, OSError])
def test_fit_stage_a_upload_route_redacts_internal_processing_errors(
    monkeypatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    exception_type: type[Exception],
) -> None:
    client_app = create_app()
    store = SessionStore(ttl=1800)
    registry = FileRegistry()
    client_app.dependency_overrides[get_session_store] = lambda: store
    client_app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(client_app, raise_server_exceptions=False)
    uploaded_stage_json = tmp_path / "uploaded_stage.json"
    uploaded_stage_json.write_text("{}", encoding="utf-8")
    raw_message = (
        "Stage A traceback at /Users/min/private/reference/fit.py: "
        "Request failed with status code 500"
    )

    async def _fake_upload_to_tempfile(*args, **kwargs):
        return str(uploaded_stage_json)

    def _fake_fit_stage_a_from_stage_json(path: str, output_path: str | None = None):
        assert path == str(uploaded_stage_json)
        raise exception_type(raw_message)

    monkeypatch.setattr(
        "api.routers.single_stage.upload_to_tempfile",
        _fake_upload_to_tempfile,
    )
    monkeypatch.setattr(
        "api.routers.single_stage.fit_stage_a_from_stage_json",
        _fake_fit_stage_a_from_stage_json,
    )
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.post(
            "/api/extractor/fit-stage-a",
            files={"stage_json": ("uploaded_stage.json", b"{}", "application/json")},
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    assert_internal_error(response.json()["detail"], "extractor")
    assert raw_message not in response.text
    assert "/Users/min/private" not in response.text
    assert "Request failed with status code 500" not in response.text
    assert store._store == {}
    assert not uploaded_stage_json.exists()
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "extractor_fit_stage_a_failed"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.error_type == exception_type.__name__
    assert record.error_message == raw_message


def test_fit_stage_a_session_route_does_not_pollute_session_when_registration_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    store = SessionStore(ttl=1800)
    registry = _SecondPathFailingRegistry()
    app = create_app()
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(app, raise_server_exceptions=False)
    session_id = store.create()
    stage_json_path = tmp_path / "1_single_stage.json"
    params_path = tmp_path / "stage_A_parameters.json"
    stage_json_path.write_text("{}", encoding="utf-8")
    params_path.write_text("{}", encoding="utf-8")
    store.register_temp_file(session_id, str(stage_json_path))
    store.put(session_id, "single_stage_stage_json_path", str(stage_json_path))
    first_file_id = registry.register_path(session_id, str(stage_json_path))

    def _fake_fit_stage_a_from_stage_json(path: str, output_path: str | None = None):
        assert path == str(stage_json_path)
        return StageAFitResult(
            params_path=str(params_path),
            fit_summary={"ok": True},
        )

    monkeypatch.setattr(
        "api.routers.single_stage.fit_stage_a_from_stage_json",
        _fake_fit_stage_a_from_stage_json,
    )

    response = client.post(
        "/api/extractor/fit-stage-a",
        data={"session_id": session_id},
    )

    assert response.status_code == 500
    session = store.get(session_id)
    assert session is not None
    assert session["single_stage_stage_json_path"] == str(stage_json_path)
    assert "stage_a_params_path" not in session
    assert "stage_a_fit_summary" not in session
    assert stage_json_path.exists()
    assert not params_path.exists()
    assert registry.resolve(first_file_id) is not None


def test_extract_single_stage_dataset_rejects_invalid_layout(tmp_path: Path) -> None:
    zip_path = tmp_path / "invalid_dataset.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("just_a_file.txt", "x")

    try:
        extract_single_stage_dataset(str(zip_path))
    except ValueError as exc:
        assert "{substrate_id}/{color_name}/" in str(exc)
    else:
        raise AssertionError("Expected invalid dataset layout to raise ValueError")


def test_safe_extract_zip_rejects_sibling_prefix_escape(tmp_path: Path) -> None:
    zip_path = tmp_path / "escape.zip"
    extract_dir = tmp_path / "single_stage_dataset"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("../single_stage_dataset-evil/payload.txt", "x")

    try:
        _safe_extract_zip(str(zip_path), extract_dir)
    except ValueError as exc:
        assert "Unsafe zip entry" in str(exc)
    else:
        raise AssertionError("Expected sibling-prefix escape to be rejected")


def test_extract_single_stage_route_rejects_bad_zip_and_cleans_temp_file(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, store, _ = _client_with_state()
    uploaded_zip = tmp_path / "dataset.zip"
    uploaded_zip.write_bytes(b"not-a-zip")

    async def _fake_upload_to_tempfile(*args, **kwargs):
        return str(uploaded_zip)

    def _fake_extract_single_stage_dataset(*args, **kwargs):
        raise zipfile.BadZipFile("File is not a zip file")

    monkeypatch.setattr(
        "api.routers.single_stage.upload_to_tempfile",
        _fake_upload_to_tempfile,
    )
    monkeypatch.setattr(
        "api.routers.single_stage.extract_single_stage_dataset",
        _fake_extract_single_stage_dataset,
    )

    response = client.post(
        "/api/extractor/extract-single-stage",
        files={"dataset_zip": ("dataset.zip", b"not-a-zip", "application/zip")},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Malformed ZIP archive"
    assert not uploaded_zip.exists()
    assert store._store == {}


def test_extract_single_stage_route_redacts_unsafe_zip_entry_and_cleans_staging(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("config.TEMP_DIR", str(tmp_path))
    monkeypatch.setattr("core.single_stage.processing.TEMP_DIR", str(tmp_path))
    client, store, _ = _client_with_state()
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr(
            "/Users/min/private/dataset/white/Red/payload.png",
            b"payload",
        )
    payload.seek(0)

    response = client.post(
        "/api/extractor/extract-single-stage",
        files={"dataset_zip": ("dataset.zip", payload.getvalue(), "application/zip")},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Dataset ZIP contains an unsafe file path."
    assert "/Users/min/private" not in response.text
    assert "Unsafe zip entry" not in response.text
    assert "Traceback" not in response.text
    assert "Request failed with status code 500" not in response.text
    assert store._store == {}
    assert list(tmp_path.iterdir()) == []


def test_processing_helpers_build_summaries(monkeypatch, tmp_path: Path) -> None:
    dataset_zip = tmp_path / "dataset.zip"
    with zipfile.ZipFile(dataset_zip, "w") as archive:
        archive.writestr("dataset/white/White/img01.png", b"fake")
        archive.writestr("dataset/white/White/img01.json", "{}")

    ref_json = tmp_path / "ColorCheckerjson.json"
    ref_json.write_text("{}", encoding="utf-8")

    stage_output = tmp_path / "1_single_stage.json"
    params_output = tmp_path / "stage_A_parameters.json"

    def _fake_resolve_assets():
        return str(ref_json), None

    def _fake_run_reference_module(module_name: str, args: list[str]) -> None:
        if module_name.endswith("step1_extract_stages"):
            output_path = Path(args[args.index("--output") + 1])
            output_path.write_text(
                json.dumps(
                    {
                        "datasets": [
                            {
                                "substrate_id": "white",
                                "color_name": "White",
                                "image_count": 1,
                                "calibration": {"mode": "ok"},
                            }
                        ],
                        "meta": {"warnings": ["sample warning"]},
                    }
                ),
                encoding="utf-8",
            )
            return

        if module_name.endswith("step2_fit_stage_a"):
            output_path = Path(args[args.index("--output") + 1])
            output_path.write_text(
                json.dumps(
                    {
                        "fitted_substrates": {"white": {"C0": [1, 1, 1]}},
                        "parameters": {"channels": [{"color_name": "White"}]},
                        "validation": {"overall": {"mean_delta_e": 1.23}},
                        "meta": {"warnings": ["fit warning"]},
                    }
                ),
                encoding="utf-8",
            )
            return

        raise AssertionError(f"Unexpected module call: {module_name}")

    monkeypatch.setattr(
        "core.single_stage.processing.resolve_single_stage_colorchecker_assets",
        _fake_resolve_assets,
    )
    monkeypatch.setattr(
        "core.single_stage.processing._run_reference_module",
        _fake_run_reference_module,
    )

    extract_result = extract_single_stage_dataset(
        str(dataset_zip),
        output_path=str(stage_output),
    )
    assert extract_result.stage_json_path == str(stage_output)
    assert extract_result.dataset_summary["substrate_count"] == 1
    assert extract_result.warnings == ["sample warning"]

    fit_result = fit_stage_a_from_stage_json(
        extract_result.stage_json_path,
        output_path=str(params_output),
    )
    assert fit_result.params_path == str(params_output)
    assert fit_result.fit_summary["substrate_count"] == 1
    assert fit_result.fit_summary["channel_count"] == 1
    assert fit_result.fit_summary["warnings"] == ["fit warning"]
