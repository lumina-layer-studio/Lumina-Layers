"""Budget and request-lifecycle regression coverage for calibration uploads."""

import asyncio
from copy import copy
from io import BytesIO
from pathlib import Path
import threading
from time import perf_counter
from types import SimpleNamespace
from zipfile import ZIP_BZIP2, ZIP_DEFLATED, ZIP_LZMA, ZIP_STORED, ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from api.file_registry import FileRegistry
from api.routers import health, session, single_stage
from api.session_store import SessionStore
from core.single_stage import processing


def _dataset(compression: int = ZIP_DEFLATED) -> bytes:
    payload = BytesIO()
    with ZipFile(payload, "w", compression) as archive:
        archive.writestr("dataset/white/Red/sample.json", "{}")
        archive.writestr("dataset/white/Red/sample.png", b"sample")
    return payload.getvalue()


@pytest.fixture
def calibration_app(tmp_path, monkeypatch):
    monkeypatch.setattr("config.TEMP_DIR", str(tmp_path))
    monkeypatch.setattr(processing, "TEMP_DIR", str(tmp_path))
    monkeypatch.setattr(single_stage, "TEMP_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(single_stage.router)
    app.include_router(health.router)
    app.include_router(session.router)
    store = SessionStore()
    registry = FileRegistry()
    app.dependency_overrides[single_stage.get_session_store] = lambda: store
    app.dependency_overrides[single_stage.get_file_registry] = lambda: registry
    app.dependency_overrides[health.get_worker_pool] = lambda: SimpleNamespace(
        is_alive=True, max_workers=1,
    )
    return app, store, registry


@pytest.mark.parametrize(("limit", "value", "code"), [
    ("DATASET_MAX_ARCHIVE_BYTES", 64, "zip_archive_too_large"),
    ("DATASET_MAX_ENTRIES", 1, "zip_too_many_entries"),
    ("DATASET_MAX_ENTRY_BYTES", 4, "zip_entry_too_large"),
    ("DATASET_MAX_EXPANDED_BYTES", 7, "zip_expanded_too_large"),
])
def test_dataset_budget_rejects_before_opening_members(
    calibration_app, monkeypatch, tmp_path, limit, value, code,
):
    app, store, _ = calibration_app
    payload = _dataset()
    monkeypatch.setattr(processing, limit, value, raising=False)
    opened = []
    original_open = ZipFile.open

    def track_open(archive, member, *args, **kwargs):
        opened.append(member)
        return original_open(archive, member, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "open", track_open)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/extractor/extract-single-stage", files={
            "dataset_zip": ("dataset.zip", payload),
        })

    assert response.status_code == 413
    assert response.json()["detail"]["code"] == code
    assert not opened
    assert not store._store
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("compression", [ZIP_STORED, ZIP_DEFLATED])
@pytest.mark.parametrize(("limit", "value", "code"), [
    ("DATASET_MAX_ENTRY_BYTES", 4, "zip_entry_too_large"),
    ("DATASET_MAX_EXPANDED_BYTES", 7, "zip_expanded_too_large"),
])
def test_dataset_lower_declared_size_cannot_hide_stream_bytes(
    calibration_app, monkeypatch, tmp_path, limit, value, code, compression,
):
    app, store, _ = calibration_app
    payload = _dataset(compression)
    original_infolist = ZipFile.infolist

    def underreported_infolist(archive):
        entries = [copy(info) for info in original_infolist(archive)]
        for info in entries:
            if info.filename.endswith(".png"):
                info.file_size = 2
        return entries

    monkeypatch.setattr(ZipFile, "infolist", underreported_infolist)
    monkeypatch.setattr(processing, limit, value, raising=False)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/extractor/extract-single-stage", files={
            "dataset_zip": ("dataset.zip", payload),
        })

    assert response.status_code == 413
    assert response.json()["detail"]["code"] == code
    assert not store._store
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("compression", [ZIP_BZIP2, ZIP_LZMA])
def test_dataset_rejects_unsupported_compression_before_open(calibration_app, monkeypatch, tmp_path, compression):
    app, store, _ = calibration_app
    payload = _dataset(compression)
    opened = []
    original_open = ZipFile.open

    def run_reference(module, args):
        Path(args[args.index("--output") + 1]).write_text("{}", encoding="utf-8")

    def track_open(archive, member, *args, **kwargs):
        opened.append(member)
        return original_open(archive, member, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "open", track_open)
    monkeypatch.setattr(processing, "resolve_single_stage_colorchecker_assets", lambda: ("ref.json", None))
    monkeypatch.setattr(processing, "_run_reference_module", run_reference)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/extractor/extract-single-stage", files={
            "dataset_zip": ("dataset.zip", payload),
        })

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "zip_unsupported_compression"
    assert "Stored or Deflate" in detail["message"]
    assert opened == []
    assert not store._store
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("fails", [False, True])
def test_dataset_reference_work_keeps_health_responsive(
    calibration_app, monkeypatch, tmp_path, fails,
):
    app, store, registry = calibration_app
    monkeypatch.setattr(processing, "resolve_single_stage_colorchecker_assets", lambda: ("ref.json", None))
    release = threading.Event()

    async def exercise():
        loop = asyncio.get_running_loop()
        entered = loop.create_future()

        def run_reference(module, args):
            loop.call_soon_threadsafe(entered.set_result, perf_counter())
            release.wait(timeout=0.5)
            Path(args[args.index("--output") + 1]).write_text('{}', encoding="utf-8")
            if fails:
                raise RuntimeError("reference failed after writing")

        monkeypatch.setattr(processing, "_run_reference_module", run_reference)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            work = asyncio.create_task(client.post("/api/extractor/extract-single-stage", files={
                "dataset_zip": ("dataset.zip", _dataset()),
            }))
            try:
                started = await asyncio.wait_for(entered, timeout=3)
                probe = await client.get("/api/health")
                elapsed_ms = (perf_counter() - started) * 1000
                still_running = not work.done()
            finally:
                release.set()
                response = await work
        print(f"health after reference start: {elapsed_ms:.2f} ms, work pending: {still_running}")
        assert probe.status_code == 200
        assert still_running and elapsed_ms < 250
        return response

    response = asyncio.run(exercise())
    if fails:
        assert response.status_code == 500
        assert not store._store
        assert not list(tmp_path.iterdir())
    else:
        assert response.status_code == 200
        result = response.json()
        assert result["dataset_summary"]["uploaded_dataset"]["image_count"] == 1
        assert result["warnings"] == []
        path, _ = registry.resolve(result["stage_json_url"].rsplit("/", 1)[1])
        assert Path(path).read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("closed_seconds", [None, 0, 1801])
def test_interrupted_fit_discards_its_result(calibration_app, monkeypatch, tmp_path, closed_seconds):
    from api import session_store

    app, store, registry = calibration_app
    clock = SimpleNamespace(now=1_000.0)
    monkeypatch.setattr(session_store, "time", SimpleNamespace(time=lambda: clock.now))
    close_session = closed_seconds is not None
    source = tmp_path / "source.json"
    source.write_text("{}", encoding="utf-8")
    session_id = store.create()
    store.register_temp_file(session_id, str(source))
    store.put(session_id, "single_stage_stage_json_path", str(source))
    previous_summary = {"colors": ["existing"]}
    store.put(session_id, "stage_a_fit_summary", previous_summary)
    release = threading.Event()

    async def exercise():
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()

        def run_reference(module, args):
            assert Path(args[args.index("--input") + 1]).is_file()
            loop.call_soon_threadsafe(entered.set)
            release.wait(timeout=0.5)
            Path(args[args.index("--output") + 1]).write_text("{}", encoding="utf-8")

        monkeypatch.setattr(processing, "_run_reference_module", run_reference)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            request = asyncio.create_task(client.post("/api/extractor/fit-stage-a", data={"session_id": session_id}))
            try:
                await asyncio.wait_for(entered.wait(), timeout=3)
                if close_session:
                    closed = await client.post("/api/session/close", json={"session_id": session_id})
                    assert closed.status_code == 200
                    clock.now += closed_seconds
                else:
                    request.cancel()
            finally:
                release.set()
            if close_session:
                assert (await request).status_code == 409
            else:
                with pytest.raises(asyncio.CancelledError):
                    await request

    asyncio.run(exercise())
    if close_session:
        assert store.get(session_id) is None
        # Closing creates the shared cross-process lock directory; no fit
        # input or output may remain beside it.
        assert [path for path in tmp_path.iterdir() if path.name != ".session-asset-locks"] == []
        assert not registry._registry
    else:
        assert store.get(session_id)["stage_a_fit_summary"] == previous_summary
        assert list(tmp_path.iterdir()) == [source]
