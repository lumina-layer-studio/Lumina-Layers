"""Tests for the long-request -> pollable job middleware."""

from __future__ import annotations

import asyncio
import errno
import io
import json
import os
import pickle
from functools import partial
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI, File, Request, UploadFile
from fastapi.responses import JSONResponse

from api.async_jobs import AsyncJobMiddleware

ASYNC = {"X-Lumina-Async": "1"}


def _logged_worker_failure() -> None:
    from api.structured_logging import get_logger

    get_logger(__name__).error("Injected worker failure", extra={
        "event": "async_worker_test_failure", "error_type": "RuntimeError",
    })
    raise RuntimeError("injected worker failure")


def _preview_worker_with_cache_write_failure(
    image_path: str, *args, field: str, failure: OSError,
) -> dict:
    """Fail the selected write in the spawned worker after leaving partial data."""
    import numpy as np
    from api.workers.converter_workers import worker_generate_preview

    real_save = np.save
    real_dump = pickle.dump

    def save(handle, array, **kwargs):
        if field == "mask_solid" and array.dtype == np.bool_ and hasattr(handle, "write"):
            handle.write(b"partial")
            raise failure
        if field == "gradient_region_id_map" and isinstance(handle, (str, os.PathLike)):
            path = Path(handle)
            if path.name.startswith("gradient_region_id_map_"):
                path.write_bytes(b"partial")
                raise failure
        return real_save(handle, array, **kwargs)

    def dump(payload, handle, *args, **kwargs):
        if field == "cache_metadata" and str(handle.name).endswith(".pkl"):
            handle.write(b"partial")
            raise failure
        return real_dump(payload, handle, *args, **kwargs)

    with (
        patch("config.TEMP_DIR", str(Path(image_path).parent)),
        patch("numpy.save", save),
        patch("pickle.dump", dump),
    ):
        return worker_generate_preview(image_path, *args)


def _app() -> FastAPI:
    app = FastAPI()
    app.state.slow_calls = 0
    app.add_middleware(AsyncJobMiddleware, inline_wait=0.2, poll_wait=0.2, ttl=60)

    @app.post("/api/fast")
    async def fast(payload: dict):
        return {"echo": payload}

    @app.post("/api/slow")
    async def slow(payload: dict):
        app.state.slow_calls += 1
        await asyncio.sleep(0.7)
        return JSONResponse({"echo": payload}, status_code=201, headers={"X-Extra": "yes"})

    @app.post("/api/slow-error")
    async def slow_error():
        await asyncio.sleep(0.5)
        return JSONResponse({"detail": "nope"}, status_code=422)

    @app.post("/api/crash")
    async def crash():
        await asyncio.sleep(0.5)
        raise RuntimeError("boom")

    @app.post("/api/upload")
    async def upload(image: UploadFile = File(...)):
        await asyncio.sleep(0.5)
        return {"size": len(await image.read())}

    @app.get("/api/plain")
    async def plain():
        return {"ok": True}

    return app


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _poll(client: httpx.AsyncClient, job_id: str) -> httpx.Response:
    for _ in range(50):
        response = await client.get(f"/api/jobs/{job_id}")
        if response.status_code != 202:
            return response
    raise AssertionError("job never finished")


@pytest.mark.anyio
async def test_quick_request_is_answered_inline():
    async with _client(_app()) as client:
        response = await client.post("/api/fast", json={"a": 1}, headers=ASYNC)
    assert response.status_code == 200
    assert response.json() == {"echo": {"a": 1}}


@pytest.mark.anyio
async def test_requests_without_opt_in_are_untouched():
    async with _client(_app()) as client:
        slow = await client.post("/api/slow", json={"a": 1})
        plain = await client.get("/api/plain", headers=ASYNC)
    assert slow.status_code == 201
    assert plain.json() == {"ok": True}


@pytest.mark.anyio
async def test_slow_request_becomes_a_job_and_replays_the_response():
    app = _app()
    async with _client(app) as client:
        first = await client.post("/api/slow", json={"a": 2}, headers=ASYNC)
        assert first.status_code == 202
        job_id = first.headers["x-lumina-job"]
        assert first.json()["job_id"] == job_id
        final = await _poll(client, job_id)
        assert final.status_code == 201
        assert final.headers["x-extra"] == "yes"
        assert final.json() == {"echo": {"a": 2}}
        # A proxy may lose the first completed response; retry the same job.
        again = await client.get(f"/api/jobs/{job_id}")
        assert again.status_code == final.status_code
        assert again.content == final.content
        assert again.headers["x-extra"] == "yes"
        assert app.state.slow_calls == 1


@pytest.mark.anyio
async def test_completed_result_expires_at_existing_ttl(monkeypatch):
    from types import SimpleNamespace

    clock = [100.0]
    monkeypatch.setattr("api.async_jobs.time", SimpleNamespace(monotonic=lambda: clock[0]))
    app = _app()
    async with _client(app) as client:
        first = await client.post("/api/slow", json={}, headers=ASYNC)
        job_id = first.json()["job_id"]
        assert (await _poll(client, job_id)).status_code == 201
        clock[0] += 59
        assert (await client.get(f"/api/jobs/{job_id}")).status_code == 201
        clock[0] += 2
        assert (await client.get(f"/api/jobs/{job_id}")).status_code == 404
        assert app.state.slow_calls == 1


@pytest.mark.anyio
async def test_error_status_is_replayed():
    async with _client(_app()) as client:
        first = await client.post("/api/slow-error", headers=ASYNC)
        final = await _poll(client, first.json()["job_id"])
    assert final.status_code == 422
    assert final.json() == {"detail": "nope"}


@pytest.mark.anyio
async def test_unhandled_exception_in_a_job_becomes_a_500():
    async with _client(_app()) as client:
        first = await client.post("/api/crash", headers=ASYNC)
        final = await _poll(client, first.json()["job_id"])
    assert final.status_code == 500
    assert final.json()["detail"]["code"] == "internal_processing_error"
    assert final.json()["detail"]["stage"] == "api"
    assert final.json()["detail"]["recoverable"] is False


@pytest.mark.anyio
async def test_multipart_upload_body_reaches_the_handler():
    async with _client(_app()) as client:
        first = await client.post(
            "/api/upload", files={"image": ("a.png", b"x" * 300_000)}, headers=ASYNC
        )
        final = await _poll(client, first.json()["job_id"])
    assert final.json() == {"size": 300_000}


@pytest.mark.anyio
async def test_cancel_and_unknown_jobs():
    async with _client(_app()) as client:
        first = await client.post("/api/slow", json={}, headers={**ASYNC, "X-Request-ID": "cancelled-task"})
        job_id = first.json()["job_id"]
        cancelled = await client.delete(f"/api/jobs/{job_id}", headers={"X-Request-ID": "cancel-request"})
        assert cancelled.status_code == 200
        assert cancelled.headers["x-request-id"] == "cancelled-task"
        assert (await client.get(f"/api/jobs/{job_id}")).status_code == 404
        assert (await client.get("/api/jobs/does-not-exist")).status_code == 404


def test_real_app_registers_the_middleware():
    from api.app import create_app

    app = create_app()
    names = [m.cls.__name__ for m in app.user_middleware]
    # Inside CORS so 202/job responses still get CORS headers.
    assert names.index("CORSMiddleware") < names.index("AsyncJobMiddleware")


@pytest.mark.anyio
@pytest.mark.parametrize("method,status", [("PATCH", 201), ("POST", 422), ("DELETE", 500)])
async def test_real_app_poll_replays_origin_request_id_and_execution_context(
    monkeypatch, method, status,
):
    from api.app import create_app
    from api.structured_logging import get_request_id

    monkeypatch.setenv("LUMINA_ASYNC_INLINE_SECONDS", "0.001")
    monkeypatch.setenv("LUMINA_ASYNC_POLL_SECONDS", "0.001")
    app = create_app()
    release = asyncio.Event()
    observed = []

    @app.api_route("/api/correlation-probe", methods=[method])
    async def probe(request: Request):
        await release.wait()
        observed.append((request.state.request_id, get_request_id()))
        if status == 500:
            raise RuntimeError("delayed test failure")
        return JSONResponse({"result": "finished"}, status_code=status)

    async with _client(app) as client:
        try:
            first = await client.request(method, "/api/correlation-probe", headers=ASYNC)
            assert first.status_code == 202
            origin = first.headers["x-request-id"]
            job = first.json()["job_id"]
            pending = await client.get(f"/api/jobs/{job}", headers={"X-Request-ID": "poll-request"})
            release.set()
            final = await _poll(client, job)
            again = await client.get(f"/api/jobs/{job}", headers={"X-Request-ID": "another-poll"})
            assert observed == [(origin, origin)]
            assert pending.headers["x-request-id"] == origin
            assert final.status_code == status
            assert final.headers["x-request-id"] == origin
            assert again.headers["x-request-id"] == origin
            assert again.content == final.content
            missing = await client.get("/api/jobs/missing", headers={"X-Request-ID": "missing-poll"})
            assert missing.headers["x-request-id"] == "missing-poll"
        finally:
            release.set()


@pytest.mark.anyio
async def test_async_response_request_id_is_available_to_cross_origin_clients():
    from api.app import create_app

    app = create_app()

    @app.put("/api/correlation-probe")
    async def probe():
        return {"done": True}

    async with _client(app) as client:
        response = await client.put("/api/correlation-probe", headers={
            **ASYNC, "Origin": "https://example.test", "X-Request-ID": "submitted-request",
        })
    assert response.status_code == 200
    assert response.headers["x-request-id"] == "submitted-request"
    exposed = {name.strip().lower() for name in response.headers.get("access-control-expose-headers", "").split(",")}
    assert {"x-request-id", "x-lumina-job"} <= exposed


@pytest.mark.anyio
async def test_async_500_id_matches_real_spawn_worker_log(tmp_path, monkeypatch):
    from api.app import create_app
    from api.worker_pool import WorkerPoolManager

    log_path = tmp_path / "worker.jsonl"
    monkeypatch.setenv("LUMINA_LOG_PATH", str(log_path))
    monkeypatch.setenv("LUMINA_LOG_INIT_BY_PARENT", "1")
    monkeypatch.setenv("LUMINA_ASYNC_INLINE_SECONDS", "0.001")
    monkeypatch.setenv("LUMINA_ASYNC_POLL_SECONDS", "0.2")
    pool = WorkerPoolManager(max_workers=1)
    pool.start()
    app = create_app()
    release = asyncio.Event()

    @app.post("/api/worker-correlation-probe")
    async def probe():
        await release.wait()
        return await pool.submit(_logged_worker_failure)

    try:
        async with _client(app) as client:
            first = await client.post("/api/worker-correlation-probe", headers=ASYNC)
            assert first.status_code == 202
            release.set()
            final = await _poll(client, first.json()["job_id"])
            assert final.status_code == 500
            records = [json.loads(line) for line in log_path.read_text().splitlines()]
            failure = [row for row in records if row.get("event") == "async_worker_test_failure"]
            assert len(failure) == 1
            assert failure[0]["request_id"] == final.headers["x-request-id"] == first.headers["x-request-id"]
    finally:
        release.set()
        pool.shutdown(wait=True)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("field", "failure", "expected_code"),
    [
        ("mask_solid", OSError(errno.ENOSPC, "Disk full"), "preview_cache_insufficient_storage"),
        ("mask_solid", OSError("16 requested and 0 written"), "preview_cache_short_write"),
        (
            "gradient_region_id_map",
            OSError(errno.ENOSPC, "Disk full"),
            "preview_cache_insufficient_storage",
        ),
        ("cache_metadata", OSError(errno.ENOSPC, "Disk full"), "preview_cache_insufficient_storage"),
        ("gradient_region_id_map", PermissionError(errno.EACCES, "Permission denied"), "file_permission_denied"),
        ("cache_metadata", OSError("16 requested and 0 written"), None),
    ],
    ids=["mask-full", "mask-short", "region-full", "metadata-full", "region-denied", "metadata-io"],
)
async def test_preview_storage_error_survives_worker_transport_and_async_poll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str,
    failure: OSError, expected_code: str | None,
) -> None:
    from PIL import Image
    from api.app import create_app
    from api.dependencies import get_worker_pool
    from api.worker_pool import WorkerPoolManager

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    log_path = tmp_path / "worker.jsonl"
    monkeypatch.setenv("LUMINA_LOG_PATH", str(log_path))
    monkeypatch.setenv("LUMINA_LOG_INIT_BY_PARENT", "1")
    monkeypatch.setenv("LUMINA_ASYNC_INLINE_SECONDS", "0.001")
    monkeypatch.setenv("LUMINA_ASYNC_POLL_SECONDS", "1")
    monkeypatch.setattr("config.TEMP_DIR", str(cache_dir))
    monkeypatch.setattr(
        "api.routers.converter.preview.worker_generate_preview",
        partial(_preview_worker_with_cache_write_failure, field=field, failure=failure),
    )
    lut = Path("tests/fixtures/lut_regression/Bambulab&PLA&RYBW&红-黄-蓝-白.npy").resolve()
    monkeypatch.setattr(
        "api.routers.converter.preview.LUTManager.resolve_source_selection",
        lambda *a, **kw: (str(lut), "RYBW"),
    )
    image = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(image, "PNG")

    app = create_app()
    pool = WorkerPoolManager(max_workers=1)
    app.dependency_overrides[get_worker_pool] = lambda: pool
    pool.start()
    try:
        async with _client(app) as client:
            first = await client.post(
                "/api/convert/preview",
                headers=ASYNC,
                files={"image": ("input.png", image.getvalue(), "image/png")},
                data={"lut_name": "RYBW", "color_mode": "4-Color (RYBW)", "target_width_mm": "8"},
            )
            assert first.status_code == 202, first.text
            final = await _poll(client, first.json()["job_id"])
    finally:
        pool.shutdown(wait=True)

    expected_status = 403 if expected_code == "file_permission_denied" else 507 if expected_code else 500
    assert final.status_code == expected_status, final.text
    assert str(tmp_path) not in final.text
    assert list(cache_dir.iterdir()) == []
    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    (record,) = (row for row in records if row.get("event") == "preview_cache_artifact_write_failed")
    assert record["request_id"] == first.headers["x-request-id"] == final.headers["x-request-id"]
    assert record["field"] == field
    assert record["errno"] == (failure.errno if failure.errno is not None else "unreported")
    assert record["free_bytes"] >= 0
    assert record["artifact_dir"] == str(cache_dir)
    requested_bytes = None if field == "cache_metadata" else record["requested_bytes"]
    if requested_bytes is None:
        assert record["requested_bytes"] == "unknown"
    else:
        assert requested_bytes > 0
    detail = final.json()["detail"]
    assert detail["code"] == (expected_code or "internal_processing_error")
    assert detail["recoverable"] is bool(expected_code)
    if expected_status == 507:
        assert "空间" in detail["message"] and "space" in detail["message"]
        assert detail["field"] == field
        assert detail["requested_bytes"] == requested_bytes
        assert detail["free_bytes"] == record["free_bytes"]
