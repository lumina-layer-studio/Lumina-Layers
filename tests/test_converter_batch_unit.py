"""Unit tests for Converter Batch endpoint integration.

Validates:
- LUT name resolution failure returns 404 (Requirement 9)
- Partial failure continues processing remaining images (Requirement 9.3)
- All images succeed returns correct BatchResponse (Requirement 9.1, 9.2)
- Empty successful results returns null download/preview paths (Requirement 9.3)
- asyncio.TimeoutError from pool.submit returns timeout error in results (Requirement 2.3)
- General Exception from pool.submit returns HTTP 500 error in results (Requirement 1.4)
"""

from __future__ import annotations

import asyncio
import errno
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
import inspect
import json
import os
import tempfile
from zipfile import ZipFile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from api.app import app
from api.dependencies import get_file_registry, get_worker_pool
from api.project_resources import ProjectResources

from helpers_converter_batch import (
    _make_fake_3mf,
    _make_test_image_buf,
    _make_worker_result,
    _mock_pool,
    _noop_3mf_write,
    _test_registry,
    _test_store,
    client,
)
from helpers_converter_batch import (  # noqa: F401 - register autouse fixtures in this module
    _app_dependency_overrides,
    native_selection_for_worker_orchestration,
)


# =========================================================================
# 1. LUT not found returns 404 - Requirement 9
# =========================================================================


class TestBatchLutNotFound:
    """Verify unresolvable lut_name returns HTTP 404."""

    def test_batch_missing_lut_name_returns_public_source_selection_error(self) -> None:
        _mock_pool.submit = AsyncMock()

        response = client.post(
            "/api/convert/batch",
            files=[("images", _make_test_image_buf("a.png"))],
            data={"source_kind": "legacy_single"},
        )

        assert response.status_code == 422
        assert response.json()["detail"] == (
            "Choose a valid LUT or complete native material source, then try again."
        )
        assert "legacy_single requires lut_name" not in response.text
        assert '"input"' not in response.text
        assert '"ctx"' not in response.text
        assert "pydantic.dev" not in response.text
        _mock_pool.submit.assert_not_called()

    def test_batch_unknown_lut_returns_404(self) -> None:
        with patch(
            "api.routers.converter.generate.LUTManager.get_lut_path",
            return_value=None,
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("a.png"))],
                data={"lut_name": "nonexistent_lut"},
            )
        assert response.status_code == 404
        assert "LUT" in response.json()["detail"]


class TestBatchMaterialSourceValidation:
    """Verify batch rejects unsupported material source values early."""

    def test_batch_rejects_conflicting_tolerance_fields_before_submit(self) -> None:
        _mock_pool.submit = AsyncMock()
        response = client.post(
            "/api/convert/batch",
            files=[("images", _make_test_image_buf("conflict.png"))],
            data={
                "lut_name": "test_lut",
                "material_delta_e00_tolerance": "0",
                "material_cam16_ucs_tolerance": "0.4",
            },
        )
        assert response.status_code == 409, response.text
        _mock_pool.submit.assert_not_called()

    def test_batch_rejects_invalid_material_source_before_io(self) -> None:
        """Invalid material_source should not resolve LUTs, upload, or submit work."""
        _mock_pool.submit = AsyncMock(
            return_value=_make_worker_result("invalid-source.png", 30.0, 20.0),
        )

        with (
            patch(
                "api.routers.converter.generate.LUTManager.resolve_source_selection",
                return_value=("/tmp/fake.npy", "Fake LUT"),
            ) as resolve_source,
            patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new_callable=AsyncMock,
                return_value="/tmp/uploaded.png",
            ) as ensure_png,
            patch(
                "utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write",
                _noop_3mf_write,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("invalid-source.png"))],
                data={
                    "lut_name": "test_lut",
                    "material_source": "bad-source",
                },
            )

        assert response.status_code == 422
        assert "material_source" in response.json()["detail"]
        resolve_source.assert_not_called()
        ensure_png.assert_not_called()
        _mock_pool.submit.assert_not_called()


class TestBatchColorCardRejected:
    def test_batch_rejects_color_card_mode(self) -> None:
        _mock_pool.submit = AsyncMock()

        with patch(
            "api.routers.converter.generate.LUTManager.get_lut_path",
            return_value="/tmp/fake.npy",
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("a.png"))],
                data={"lut_name": "test_lut", "modeling_mode": "color-card"},
            )

        assert response.status_code == 422
        assert "color-card" in response.json()["detail"]
        _mock_pool.submit.assert_not_called()


# =========================================================================
# 2. Partial failure continues processing - Requirement 9.3
# =========================================================================


class TestBatchPartialFailure:
    """Verify that if some images fail, remaining images still process."""

    def test_batch_partial_failure_continues(self) -> None:
        call_count = 0
        private_path = "/Users/min/private/batch-input/fail.png"
        raw_error_message = f"cannot read {private_path}: Permission denied"
        log_calls: list[tuple[str, str, dict[str, object]]] = []

        async def _mock_submit(fn, *args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise ValueError(raw_error_message)
            return _make_worker_result("ok.png", 30.0, 20.0)

        def _capturing_safe_log(level: str, event: str, **fields: object) -> None:
            log_calls.append((level, event, fields))

        _mock_pool.submit = AsyncMock(side_effect=_mock_submit)

        with (
            patch(
                "api.routers.converter.generate.LUTManager.get_lut_path",
                return_value="/tmp/fake.npy",
            ),
            patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new=AsyncMock(return_value="/tmp/uploaded.png"),
            ),
            patch(
                "utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write",
                _noop_3mf_write,
            ),
            patch(
                "api.routers.converter.generate._safe_log",
                side_effect=_capturing_safe_log,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[
                    ("images", _make_test_image_buf("fail.png")),
                    ("images", _make_test_image_buf("ok.png")),
                ],
                data={"lut_name": "test_lut"},
            )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert len(body["results"]) == 2

        # First image failed
        assert body["results"][0]["filename"] == "fail.png"
        assert body["results"][0]["status"] == "failed"
        assert body["results"][0]["error"] == raw_error_message
        assert private_path in response.text
        failure_logs = [
            (level, fields)
            for level, event, fields in log_calls
            if event == "converter_batch_item_failed"
        ]
        assert len(failure_logs) == 1
        level, fields = failure_logs[0]
        assert level == "warning"
        assert fields["filename"] == "fail.png"
        assert fields["failure_kind"] == "worker_exception"
        assert fields["error_type"] == "ValueError"
        assert private_path in str(fields["error_message"])
        assert "Permission denied" in str(fields["error_message"])

        # Second image succeeded
        assert body["results"][1]["filename"] == "ok.png"
        assert body["results"][1]["status"] == "success"

        # download_url present
        assert body["download_url"].startswith("/api/files/")
        assert body["threemf_disk_path"]
        assert Path(body["threemf_disk_path"]).exists()
        assert body["preview_3d_url"].startswith("/api/files/")
        assert len(body["preview_items"]) == 1
        assert body["preview_items"][0]["filename"] == "ok.png"
        assert body["preview_items"][0]["url"] == body["preview_3d_url"]
        assert body["preview_items"][0]["tx_mm"] == 160.0
        assert body["preview_items"][0]["ty_mm"] == 150.0
        assert body["preview_items"][0]["width_mm"] == 30.0
        assert body["preview_items"][0]["depth_mm"] == 20.0


# =========================================================================
# 3. All images succeed - Requirement 9.1, 9.2
# =========================================================================


@pytest.mark.parametrize("modeling_mode", ["high-fidelity", "vector"])
@pytest.mark.parametrize("source", ["lut", "material_archive", "dynamic_material"])
def test_batch_parallelism_preserves_upload_order_and_partial_success(
    tmp_path: Path, modeling_mode: str, source: str,
) -> None:
    """Separate uploads overlap within capacity and retain their result identity."""

    active = 0
    peak_active = 0
    pair_started: asyncio.Event | None = None
    completed: list[str] = []
    upload_paths: list[Path] = []
    merged_names: list[str] = []
    filenames = [f"image-{index}.png" for index in range(5)]

    async def save_upload(upload):
        path = tmp_path / upload.filename
        path.write_bytes(b"input")
        upload_paths.append(path)
        return str(path)

    async def submit_item(_fn, image_path, *_args):
        nonlocal active, peak_active, pair_started
        filename = Path(image_path).name
        index = filenames.index(filename)
        active += 1
        peak_active = max(peak_active, active)
        try:
            if index < 4:
                if pair_started is None:
                    pair_started = asyncio.Event()
                current_pair = pair_started
                if active == 2:
                    pair_started = None
                    current_pair.set()
                await asyncio.wait_for(current_pair.wait(), timeout=0.5)
                if index % 2 == 0:
                    await asyncio.sleep(0.01)
            assert Path(image_path).exists()
            completed.append(filename)
            if index == 1:
                raise ValueError("one image cannot be converted")
            return _make_worker_result(filename)
        finally:
            active -= 1

    def merge_items(self, items, output_path, **kwargs):
        merged_names.extend(item.source_filename for item in items)
        _noop_3mf_write(self, items, output_path, **kwargs)

    params = {"lut_name": "test_lut", "modeling_mode": modeling_mode}
    if source != "lut":
        params.update({
            "material_source": "material_archive",
            "selected_materials": json.dumps(["Red", "White"]),
            "material_backing_material_index": "1",
            "material_layer_count": "10",
            "material_dynamic_layer_count_enabled": str(source == "dynamic_material").lower(),
        })
    _mock_pool.submit = AsyncMock(side_effect=submit_item)
    with (
        patch("api.routers.converter.generate.LUTManager.get_lut_path", return_value="/tmp/fake.npy"),
        patch("api.routers.converter.generate.ensure_png_tempfile", side_effect=save_upload),
        patch("utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write", merge_items),
    ):
        response = client.post(
            "/api/convert/batch",
            files=[("images", _make_test_image_buf(name)) for name in filenames],
            data=params,
        )

    assert response.status_code == 200, response.text
    assert peak_active == _mock_pool.max_workers
    assert active == 0
    assert completed == [filenames[1], filenames[0], filenames[3], filenames[2], filenames[4]]
    body = response.json()
    assert [item["filename"] for item in body["results"]] == filenames
    assert [item["status"] for item in body["results"]] == [
        "success", "failed", "success", "success", "success",
    ]
    expected_successes = [name for name in filenames if name != filenames[1]]
    assert merged_names == expected_successes
    assert [item["filename"] for item in body["preview_items"]] == expected_successes
    assert all(not path.exists() for path in upload_paths)
    # Changing source sessions must not invalidate the completed batch download.
    sid = _test_store.create()
    _test_store.close(sid)
    _test_registry.cleanup_session(sid)
    download = client.get(body["download_url"])
    assert download.status_code == 200
    assert download.content == b"fake-merged-3mf"


@pytest.mark.parametrize("failure_kind", ["pool", "solver", "template_capacity"])
def test_batch_fatal_failure_drains_sibling_and_cleans_its_outputs(
    tmp_path: Path, failure_kind: str,
) -> None:
    from core.material_dynamic_solver import DynamicMaterialSolverError
    from core.errors import TemplateSlotCapacityError

    sibling_outputs: list[str] = []
    upload_paths: list[Path] = []

    async def save_upload(upload):
        path = tmp_path / upload.filename
        path.write_bytes(b"input")
        upload_paths.append(path)
        return str(path)

    async def submit_item(_fn, image_path, *_args):
        if Path(image_path).name == "fail.png":
            if failure_kind == "pool":
                raise BrokenProcessPool("worker was killed")
            if failure_kind == "template_capacity":
                raise TemplateSlotCapacityError(5, 4)
            raise DynamicMaterialSolverError("solver unavailable")
        await asyncio.sleep(0.01)
        result = _make_worker_result("sibling.png")
        sibling_outputs.extend(result[key] for key in (
            "threemf_path", "preview_glb_path", "metadata_sidecar_path",
        ))
        return result

    _mock_pool.submit = AsyncMock(side_effect=submit_item)
    with (
        patch("api.routers.converter.generate.LUTManager.get_lut_path", return_value="/tmp/fake.npy"),
        patch("api.routers.converter.generate.ensure_png_tempfile", side_effect=save_upload),
        patch("utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write") as merge,
    ):
        response = TestClient(app, raise_server_exceptions=False).post(
            "/api/convert/batch",
            files=[("images", _make_test_image_buf(name)) for name in (
                "fail.png", "sibling.png", "later-1.png", "later-2.png",
            )],
            data={"lut_name": "test_lut"},
        )

    assert response.status_code == (422 if failure_kind == "template_capacity" else 503), response.text
    if failure_kind == "template_capacity":
        detail = response.json()["detail"]
        assert detail["code"] == "template_slot_capacity"
        assert detail["required_slots"] == 5
        assert detail["available_slots"] == 4
    assert _mock_pool.submit.await_count == 2
    assert len(sibling_outputs) == 3
    assert all(not Path(path).exists() for path in sibling_outputs)
    assert all(not path.exists() for path in upload_paths)
    merge.assert_not_called()


@pytest.mark.asyncio
async def test_batch_cancellation_keeps_shared_lut_until_workers_finish(tmp_path: Path) -> None:
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from api.routers.converter import generate as generate_router

    shared_lut = tmp_path / "native-bundle.msgpack"
    shared_lut.write_bytes(b"shared LUT")
    upload_paths: list[Path] = []
    output_paths: list[str] = []
    active = 0
    started = asyncio.Event()
    release = asyncio.Event()

    async def save_upload(upload):
        path = tmp_path / upload.filename
        path.write_bytes(b"input")
        upload_paths.append(path)
        return str(path)

    async def submit_item(_fn, image_path, lut_path, *_args):
        nonlocal active
        active += 1
        if active == 2:
            started.set()
        await release.wait()
        assert Path(image_path).exists()
        assert Path(lut_path).exists()
        result = _make_worker_result(Path(image_path).name)
        output_paths.extend(result[key] for key in (
            "threemf_path", "preview_glb_path", "metadata_sidecar_path",
        ))
        active -= 1
        return result

    _mock_pool.submit = AsyncMock(side_effect=submit_item)
    test_app = FastAPI()
    test_app.include_router(generate_router.router, prefix="/api/convert")
    test_app.dependency_overrides[get_worker_pool] = lambda: _mock_pool
    test_app.dependency_overrides[get_file_registry] = lambda: _test_registry
    with (
        patch.object(generate_router, "TEMP_DIR", str(tmp_path)),
        patch.object(generate_router.LUTManager, "resolve_source_selection", return_value=(str(shared_lut), "Native")),
        patch.object(generate_router, "ensure_png_tempfile", side_effect=save_upload),
    ):
        async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://testserver") as http:
            request = asyncio.create_task(http.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf(f"image-{i}.png")) for i in range(4)],
                data={
                    "source_kind": "native_bundle", "material_type": "PLA",
                    "vendor": "Bambu", "db_names": json.dumps(["red.cdb", "white.cdb"]),
                },
            ))
            try:
                await asyncio.wait_for(started.wait(), timeout=2.0)
                request.cancel()
                await asyncio.sleep(0)
                assert shared_lut.exists()
                assert all(path.exists() for path in upload_paths)
            finally:
                release.set()
                if not request.done() and not request.cancelling():
                    request.cancel()
                await asyncio.gather(request, return_exceptions=True)

    assert request.cancelled()
    assert _mock_pool.submit.await_count == 2
    assert active == 0
    assert len(output_paths) == 6
    assert not shared_lut.exists()
    assert all(not path.exists() for path in upload_paths)
    assert all(not Path(path).exists() for path in output_paths)


class TestBatchAllSuccess:
    """Verify all images succeed returns correct BatchResponse."""

    def test_batch_all_success(self) -> None:
        results_iter = iter(
            [
                _make_worker_result("img1.png", 30.0, 20.0),
                _make_worker_result("img2.png", 30.0, 20.0),
            ]
        )

        async def _mock_submit(fn, *args, **kwargs):
            return next(results_iter)

        _mock_pool.submit = AsyncMock(side_effect=_mock_submit)

        with (
            patch(
                "api.routers.converter.generate.LUTManager.get_lut_path",
                return_value="/tmp/fake.npy",
            ),
            patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new=AsyncMock(return_value="/tmp/uploaded.png"),
            ),
            patch(
                "utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write",
                _noop_3mf_write,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[
                    ("images", _make_test_image_buf("img1.png")),
                    ("images", _make_test_image_buf("img2.png")),
                ],
                data={"lut_name": "test_lut"},
            )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert "2/2" in body["message"]
        assert len(body["results"]) == 2
        assert all(r["status"] == "success" for r in body["results"])
        assert body["download_url"].startswith("/api/files/")
        assert body["threemf_disk_path"]
        assert Path(body["threemf_disk_path"]).exists()
        assert body["preview_3d_url"].startswith("/api/files/")
        assert [item["filename"] for item in body["preview_items"]] == [
            "img1.png",
            "img2.png",
        ]
        assert body["preview_items"][0]["url"] == body["preview_3d_url"]
        assert body["preview_items"][0]["tx_mm"] == 144.0
        assert body["preview_items"][1]["tx_mm"] == 176.0
        assert all(item["ty_mm"] == 150.0 for item in body["preview_items"])


# =========================================================================
# 4. All images fail returns status "failed" - Requirement 9.3
# =========================================================================


class TestBatchAllFailed:
    """Verify all images failing returns status 'failed' with null artifacts."""

    def test_batch_all_fail(self) -> None:
        private_path = "/Users/min/private/batch-input/bad.png"
        _mock_pool.submit = AsyncMock(
            side_effect=ValueError(f"cannot read {private_path}: invalid image"),
        )

        with (
            patch(
                "api.routers.converter.generate.LUTManager.get_lut_path",
                return_value="/tmp/fake.npy",
            ),
            patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new=AsyncMock(return_value="/tmp/uploaded.png"),
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("bad.png"))],
                data={"lut_name": "test_lut"},
            )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "failed"
        assert "0/1" in body["message"]
        assert body["results"][0]["status"] == "failed"
        assert body["results"][0]["error"] == f"cannot read {private_path}: invalid image"
        assert private_path in response.text
        assert body["download_url"] is None
        assert body["threemf_disk_path"] is None
        assert body["preview_3d_url"] is None
        assert body["preview_items"] == []


    def test_batch_broken_worker_pool_stops_before_next_group(self) -> None:
        _mock_pool.submit = AsyncMock(
            side_effect=BrokenProcessPool("worker was killed")
        )

        with (
            patch(
                "api.routers.converter.generate.LUTManager.get_lut_path",
                return_value="/tmp/fake.npy",
            ),
            patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new=AsyncMock(return_value="/tmp/uploaded.png"),
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[
                    ("images", _make_test_image_buf("complex-1.png")),
                    ("images", _make_test_image_buf("complex-2.png")),
                    ("images", _make_test_image_buf("complex-3.png")),
                    ("images", _make_test_image_buf("complex-4.png")),
                ],
                data={"lut_name": "test_lut"},
            )

        assert response.status_code == 503
        assert _mock_pool.submit.await_count == _mock_pool.max_workers

    def test_batch_worker_missing_output_preserves_status_message(self) -> None:
        private_path = "/Users/min/private/batch-output/missing.3mf"
        log_calls: list[tuple[str, str, dict[str, object]]] = []

        def _capturing_safe_log(level: str, event: str, **fields: object) -> None:
            log_calls.append((level, event, fields))

        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": None,
                "status_msg": f"failed at {private_path}: Permission denied",
            },
        )

        with (
            patch(
                "api.routers.converter.generate.LUTManager.get_lut_path",
                return_value="/tmp/fake.npy",
            ),
            patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new=AsyncMock(return_value="/tmp/uploaded.png"),
            ),
            patch(
                "api.routers.converter.generate._safe_log",
                side_effect=_capturing_safe_log,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("missing.png"))],
                data={"lut_name": "test_lut"},
            )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "failed"
        assert body["results"][0]["status"] == "failed"
        assert body["results"][0]["error"] == f"failed at {private_path}: Permission denied"
        assert private_path in response.text
        assert "Permission denied" in response.text
        failure_logs = [
            (level, fields)
            for level, event, fields in log_calls
            if event == "converter_batch_item_failed"
        ]
        assert len(failure_logs) == 1
        level, fields = failure_logs[0]
        assert level == "warning"
        assert fields["filename"] == "missing.png"
        assert fields["failure_kind"] == "missing_output"
        assert fields["error_type"] == "MissingBatchOutput"
        assert private_path in str(fields["error_message"])
        assert "Permission denied" in str(fields["error_message"])


# =========================================================================
# 5. Timeout returns timeout error in batch item - Requirement 2.3
# =========================================================================


class TestBatchTimeout:
    """Verify asyncio.TimeoutError from pool.submit is handled per-item."""


def _injected_batch_worker(kind, footprint, fn, args):
    """Inject a fault inside a spawned process, including artifact inspection."""
    failures = {
        "disk": OSError(errno.ENOSPC, "private disk path"),
        "permission": PermissionError(errno.EACCES, "private input path"),
        "eperm": OSError(errno.EPERM, "private input path"),
        "memory": MemoryError("private allocation"),
        "enomem": OSError(errno.ENOMEM, "private allocation"),
        "timeout": TimeoutError("private timeout"),
        "unknown": RuntimeError("private runtime failure"),
        "input": ValueError("private invalid image"),
    }
    if kind == "success":
        return _make_worker_result("ok.png", 30.0, 20.0)
    if not footprint:
        with patch("core.converter.convert_image_to_3d", side_effect=failures[kind]):
            return fn(*args)
    path = _make_fake_3mf()
    with (
        patch("core.converter.convert_image_to_3d", return_value=(path, None, None, "ok", None)),
        patch("utils.merged_bambu_3mf_writer.read_merge_source_info", side_effect=failures[kind]),
    ):
        return fn(*args)


@pytest.fixture(scope="module")
def batch_process_executor():
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as executor:
        yield executor


@pytest.mark.parametrize("footprint", [False, True])
@pytest.mark.parametrize(("kind", "status", "code"), [
    ("disk", 507, "insufficient_storage"),
    ("permission", 403, "file_permission_denied"),
    ("eperm", 403, "file_permission_denied"),
    ("memory", 507, "processing_out_of_memory"),
    ("enomem", 507, "processing_out_of_memory"),
    ("timeout", 504, "processing_timeout"),
    ("unknown", 500, "internal_processing_error"),
])
def test_batch_spawned_system_failure_is_terminal(batch_process_executor, kind, status, code, footprint):
    async def submit(fn, *args, **kwargs):
        return await asyncio.wrap_future(batch_process_executor.submit(_injected_batch_worker, kind, footprint, fn, args))

    _mock_pool.submit = AsyncMock(side_effect=submit)
    with patch("api.routers.converter.generate.LUTManager.get_lut_path", return_value="/tmp/fake.npy"):
        response = client.post("/api/convert/batch", files=[("images", _make_test_image_buf())], data={"lut_name": "test"})
    assert response.status_code == status, response.text
    assert response.headers["X-Request-ID"]
    assert response.json()["detail"]["code"] == code
    assert "private" in response.text


def _real_3mf_reader_failure(kind, fn, args):
    """Exercise the actual footprint reader after exporting a valid 3MF."""
    import trimesh
    from utils.bambu_3mf_writer import export_scene_with_bambu_metadata
    from utils.merged_bambu_3mf_writer import read_merge_source_info

    with tempfile.TemporaryDirectory(prefix="batch-reader-") as directory:
        path = Path(directory) / "source.3mf"
        box = trimesh.creation.box(extents=[10.0, 8.0, 2.0])
        box.metadata["bambu_material_name"] = "Bambu PLA Black"
        scene = trimesh.Scene()
        scene.add_geometry(box, geom_name="Bambu PLA Black")
        export_scene_with_bambu_metadata(
            scene=scene, output_path=str(path), slot_names=["Bambu PLA Black"],
            preview_colors={"Bambu PLA Black": (16, 16, 16, 255)},
            settings={}, color_mode="4-Color",
        )
        footprint, slots = read_merge_source_info(path)
        assert footprint == pytest.approx((10.0, 8.0))
        assert slots
        failures = {
            "enomem": OSError(errno.ENOMEM, "private ZIP allocation"),
            "enospc": OSError(errno.ENOSPC, "private ZIP storage"),
            "memory": MemoryError("private ZIP allocation"),
            "timeout": TimeoutError("private ZIP timeout"),
            "unknown": RuntimeError("private ZIP failure"),
        }
        original_mode = path.stat().st_mode
        try:
            with patch("core.converter.convert_image_to_3d", return_value=(str(path), None, None, "ok", None)):
                if kind == "permission":
                    path.chmod(0)
                    return fn(*args)
                with patch.object(ZipFile, "open", side_effect=failures[kind]):
                    return fn(*args)
        finally:
            if path.exists():
                path.chmod(original_mode)


@pytest.mark.parametrize(("kind", "status", "code"), [
    ("permission", 403, "file_permission_denied"),
    ("enomem", 507, "processing_out_of_memory"),
    ("enospc", 507, "insufficient_storage"),
    ("memory", 507, "processing_out_of_memory"),
    ("timeout", 504, "processing_timeout"),
    ("unknown", 500, "internal_processing_error"),
])
def test_batch_real_3mf_read_failure_preserves_status(batch_process_executor, kind, status, code):
    if kind == "permission" and (os.name == "nt" or os.geteuid() == 0):
        pytest.skip("chmod denial requires an unprivileged POSIX account")

    async def submit(fn, *args, **kwargs):
        return await asyncio.wrap_future(batch_process_executor.submit(_real_3mf_reader_failure, kind, fn, args))

    _mock_pool.submit = AsyncMock(side_effect=submit)
    with patch("api.routers.converter.generate.LUTManager.get_lut_path", return_value="/tmp/fake.npy"):
        response = client.post("/api/convert/batch", files=[("images", _make_test_image_buf())], data={"lut_name": "test"})
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code
    assert response.headers["X-Request-ID"]
    assert "private" in response.text or "Permission denied" in response.text


def test_batch_spawned_invalid_image_preserves_partial_success(batch_process_executor):
    kinds = iter(["input", "success"])

    async def submit(fn, *args, **kwargs):
        return await asyncio.wrap_future(batch_process_executor.submit(_injected_batch_worker, next(kinds), False, fn, args))

    _mock_pool.submit = AsyncMock(side_effect=submit)
    with (
        patch("api.routers.converter.generate.LUTManager.get_lut_path", return_value="/tmp/fake.npy"),
        patch("utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write", _noop_3mf_write),
    ):
        response = client.post("/api/convert/batch", files=[
            ("images", _make_test_image_buf("bad.png")), ("images", _make_test_image_buf("ok.png")),
        ], data={"lut_name": "test"})
    assert response.status_code == 200, response.text
    assert [item["status"] for item in response.json()["results"]] == ["failed", "success"]
    assert "private" in response.text


def test_batch_unreadable_image_remains_a_file_failure(batch_process_executor):
    async def submit(fn, *args, **kwargs):
        return await asyncio.wrap_future(batch_process_executor.submit(_decode_batch_image, fn, args))

    _mock_pool.submit = AsyncMock(side_effect=submit)
    with (
        patch("api.routers.converter.generate.LUTManager.get_lut_path", return_value="/tmp/fake.npy"),
        patch("utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write", _noop_3mf_write),
    ):
        response = client.post("/api/convert/batch", files=[
            ("images", ("bad.png", b"invalid image bytes", "image/png")),
            ("images", _make_test_image_buf("ok.png")),
        ], data={"lut_name": "test"})
    assert response.status_code == 200, response.text
    assert [item["status"] for item in response.json()["results"]] == ["failed", "success"]


def _decode_batch_image(fn, args):
    with Image.open(args[0]) as image:
        image.load()
    return _make_worker_result("ok.png", 30.0, 20.0)


def test_batch_wrapped_storage_failure_is_terminal():
    from fastapi import HTTPException
    async def fail(upload):
        try:
            raise OSError(errno.ENOSPC, "private image destination")
        except OSError as exc:
            raise HTTPException(422, "Image unreadable") from exc
    with (
        patch("api.routers.converter.generate.LUTManager.get_lut_path", return_value="/tmp/fake.npy"),
        patch("api.routers.converter.generate.ensure_png_tempfile", fail),
    ):
        response = client.post("/api/convert/batch", files=[("images", _make_test_image_buf())], data={"lut_name": "test"})
    assert response.status_code == 507
    assert response.json()["detail"]["code"] == "insufficient_storage"


@pytest.mark.parametrize("height_field", ["material_layer_height_mm", "layer_height_mm"])
def test_batch_relief_normalizes_height_alias_before_preflight(height_field):
    _mock_pool.submit = AsyncMock(return_value={"threemf_path": None, "status_msg": "fixture"})
    response = client.post("/api/convert/batch", files=[("images", _make_test_image_buf())], data={
        "material_source": "material_archive", "selected_materials": '["white"]',
        "material_layer_count": "4", height_field: "0.04", "enable_relief": "true",
        "height_mode": "color", "color_height_map": '{"#ffffff":0.20}', "heightmap_max_height": "0.20",
        "structure_mode": "Single-sided",
    })
    assert response.status_code == 200, response.text
    _mock_pool.submit.assert_awaited_once()



# =========================================================================
# 6. Worker pool receives correct function and args - Requirement 1.2, 2.1
# =========================================================================


class TestBatchWorkerPoolSubmit:
    """Verify batch requests submit their settings to the worker pool."""

    @pytest.mark.parametrize("width", ["0.49", "10.01", "nan", "inf", "-inf", "invalid"])
    def test_batch_rejects_invalid_outline_width(self, width: str) -> None:
        _mock_pool.submit = AsyncMock()
        response = client.post(
            "/api/convert/batch",
            files=[("images", _make_test_image_buf())],
            data={"lut_name": "test_lut", "enable_outline": "true", "outline_width": width},
        )
        assert response.status_code == 422
        _mock_pool.submit.assert_not_called()

    @pytest.mark.parametrize("height", ["0.03", "0.21", "nan", "inf"])
    def test_batch_rejects_invalid_coating_height(self, height):
        _mock_pool.submit = AsyncMock()
        response = client.post(
            "/api/convert/batch",
            files=[("images", _make_test_image_buf())],
            data={"lut_name": "test_lut", "enable_coating": "true", "coating_height_mm": height},
        )
        assert response.status_code == 422
        _mock_pool.submit.assert_not_called()

    @pytest.mark.parametrize("height", ["0.14", "0.18", "0.20"])
    def test_batch_accepts_extended_coating_heights(self, height: str) -> None:
        _mock_pool.submit = AsyncMock(
            return_value=_make_worker_result("art.png", 30.0, 20.0),
        )
        with (
            patch(
                "api.routers.converter.generate.LUTManager.get_lut_path",
                return_value="/tmp/fake.npy",
            ),
            patch(
                "utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write",
                _noop_3mf_write,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf())],
                data={
                    "lut_name": "test_lut",
                    "enable_coating": "true",
                    "coating_height_mm": height,
                },
            )
        assert response.status_code == 200
        from api.workers.converter_workers import worker_batch_convert_item

        worker_args = inspect.signature(worker_batch_convert_item).bind(
            *_mock_pool.submit.call_args.args[1:]
        ).arguments
        assert worker_args["enable_coating"] is True
        assert worker_args["coating_height_mm"] == pytest.approx(float(height))

    @pytest.mark.parametrize("coating_enabled", [True, False])
    @pytest.mark.parametrize("compensation_enabled", [True, False])
    def test_batch_submits_to_pool(self, coating_enabled, compensation_enabled) -> None:
        _mock_pool.submit = AsyncMock(
            return_value=_make_worker_result("test.png", 30.0, 20.0),
        )

        with (
            patch(
                "api.routers.converter.generate.LUTManager.get_lut_path",
                return_value="/tmp/fake.npy",
            ),
            patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new_callable=AsyncMock,
                return_value="/tmp/uploaded.svg",
            ),
            patch(
                "utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write",
                autospec=True,
                side_effect=_noop_3mf_write,
            ) as merged_write_mock,
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("test.svg"))],
                data={
                    "lut_name": "test_lut",
                    "target_width_mm": "80.0",
                    "spacer_thick": "1.4",
                    "structure_mode": "Single-sided",
                    "color_mode": "8-Color Max",
                    "modeling_mode": "vector",
                    "color_layers": "10",
                    "layer_height_mm": "0.08",
                    "quantize_colors": "64",
                    "enable_cleanup": "false",
                    "hue_weight": "0.5",
                    "chroma_gate": "12",
                    "enable_relief": "true",
                    "height_mode": "color",
                    "color_height_map": json.dumps(
                        {"#ff0000": 1.7, "#ffffff": 1.3}
                    ),
                    "heightmap_max_height": "4.2",
                    "printer_id": "bambu-p1s",
                    "slicer": "OrcaSlicer",
                    "nozzle_size": "0.2",
                    "enable_base_layer_height_modifier": "false",
                    "enable_wipe_tower_auto_placement": "false",
                    "high_precision_3d_preview": "true",
                    "enable_coating": str(coating_enabled).lower(),
                    "coating_height_mm": "0.12",
                    "svg_hole_compensation_enabled": str(compensation_enabled).lower(),
                    "svg_hole_max_area_mm2": "0.75",
                    "svg_hole_max_width_mm": "0.21",
                },
            )

        assert response.status_code == 200

        # Verify pool.submit was called once (one image)
        assert _mock_pool.submit.call_count == 1

        # Verify the first argument is the worker function
        from api.workers.converter_workers import worker_batch_convert_item

        call_args = _mock_pool.submit.call_args
        assert call_args[0][0] is worker_batch_convert_item

        # Verify file path and lut_path are passed as scalars
        assert call_args[0][1] == "/tmp/uploaded.svg"  # image_path
        assert call_args[0][2] == "/tmp/fake.npy"  # lut_path
        assert call_args[0][3] == 80.0  # target_width_mm
        assert call_args[0][4] == 1.4
        assert call_args[0][5] == "Single-sided"
        assert call_args[0][6] == "8-Color Max"
        assert call_args[0][7] == "vector"
        assert call_args[0][8] == 10
        assert call_args[0][9] == 0.08
        assert call_args[0][10] == 64
        assert call_args[0][11] is False
        # ``artifact_prefix`` is forwarded as a scalar so per-image
        # intermediate artifacts share a stable prefix (task 7/14);
        # the value is f"batch-{batch_run_id}-" where batch_run_id is a uuid4 hex.
        artifact_prefix = call_args[0][12]
        assert artifact_prefix.startswith("batch-")
        assert artifact_prefix.endswith("-")
        assert len(artifact_prefix) > len("batch--")  # has uuid content
        assert call_args[0][13] == 0.5
        assert call_args[0][14] == 12
        assert call_args[0][15] is True
        assert call_args[0][16] == "color"
        assert call_args[0][17] == {"#ff0000": 1.7, "#ffffff": 1.3}
        assert call_args[0][18] == 4.2
        assert call_args[0][20] == "bambu-p1s"
        assert call_args[0][21] == "OrcaSlicer"
        assert call_args[0][22] == "0.2"
        assert call_args[0][23] is False
        assert call_args[0][36] is True
        worker_args = inspect.signature(worker_batch_convert_item).bind(
            *call_args.args[1:]
        ).arguments
        assert worker_args["enable_wipe_tower_auto_placement"] is False
        assert (
            merged_write_mock.call_args.kwargs[
                "enable_wipe_tower_auto_placement"
            ]
            is False
        )
        expected_options = {
            "enable_coating": coating_enabled,
            "coating_height_mm": 0.12,
            "coating_material": None,
            "svg_hole_compensation_enabled": compensation_enabled,
            "svg_hole_max_area_mm2": 0.75,
            "svg_hole_max_width_mm": 0.21,
        }
        assert {key: worker_args.get(key) for key in expected_options} == expected_options

    @pytest.mark.parametrize("wire_enabled,preference", [(False, "up"), (True, "down")])
    def test_batch_preserves_wire_options_and_single_sided_preference(
        self, wire_enabled: bool, preference: str,
    ) -> None:
        _mock_pool.submit = AsyncMock(return_value=_make_worker_result("art.png", 30.0, 20.0))
        with (
            patch("api.routers.converter.generate.LUTManager.get_lut_path", return_value="/tmp/fake.npy"),
            patch("utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write", _noop_3mf_write),
        ):
            response = client.post("/api/convert/batch", files=[("images", _make_test_image_buf())], data={
                "lut_name": "test_lut", "structure_mode": "Single-sided", "face_orientation": preference,
                "enable_cloisonne": str(wire_enabled).lower(), "cloisonne_wire_source": "lineart",
            })
        assert response.status_code == 200
        worker, *args = _mock_pool.submit.call_args.args
        params = inspect.signature(worker).bind(*args).arguments
        assert params["face_orientation"] == preference
        if wire_enabled:
            assert params["cloisonne_options"]["enable_cloisonne"] is True
            assert params["cloisonne_options"]["cloisonne_wire_source"] == "lineart"
        else:
            assert params["cloisonne_options"] is None

    @pytest.mark.parametrize("portable", [False, True])
    @pytest.mark.parametrize("independent", [False, True])
    def test_batch_submits_material_archive_source_to_worker(self, portable: bool, independent: bool, tmp_path: Path) -> None:
        """Batch endpoint forwards material-archive source params to worker."""
        _mock_pool.submit = AsyncMock(
            return_value=_make_worker_result("material.png", 30.0, 20.0),
        )
        resources = ProjectResources(str(tmp_path / "stage"), None, str(tmp_path / "stage/materials")) if portable else None
        files = [("images", _make_test_image_buf("material.png"))]
        if portable:
            files.append(("project_materials", ("materials.zip", b"staged test archive", "application/zip")))

        with (
            patch("api.routers.converter.generate.record_material_usage") as usage,
            patch("api.routers.converter.generate.stage_project_resources", new_callable=AsyncMock, return_value=resources),
            patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new_callable=AsyncMock,
                return_value="/tmp/uploaded.png",
            ),
            patch(
                "utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write",
                _noop_3mf_write,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=files,
                data={
                    "material_source": "material_archive",
                    **({"external_spool_material": "Red", "printer_id": "bambu-lab-x2d"} if portable else {}),
                    "selected_materials": json.dumps(
                        ["brand/red", "brand/white"]
                    ),
                    "material_layer_count": "7",
                    "material_layer_height_mm": "0.06",
                    "material_grid_resolution": "33",
                    "material_backing_material_index": "2" if independent else "1",
                    **({"material_backing_material_dir_name": "Backing/White"} if independent else {}),
                    "material_dynamic_layer_count_enabled": "true",
                    "material_min_layer_count": "6",
                    "material_max_layer_count": "9",
                    ("material_delta_e00_tolerance" if independent else "material_cam16_ucs_tolerance"): "0.4",
                    "separate_backing": "true",
                },
            )

        assert response.status_code == 200
        assert usage.call_count == (0 if portable else 1)
        call_args = _mock_pool.submit.call_args
        from api.workers.converter_workers import worker_batch_convert_item

        worker_args = inspect.signature(worker_batch_convert_item).bind(
            *call_args.args[1:]
        ).arguments
        assert worker_args["lut_path"] == "__material_archive__"
        assert worker_args["materials_dir"] == (resources.materials_dir if resources else None)
        assert worker_args["external_spool_material"] == ("Red" if portable else None)
        assert worker_args["color_layers"] is None
        assert worker_args["layer_height_mm"] == 0.06
        assert worker_args["material_source"] == "material_archive"
        assert worker_args["selected_materials"] == ["brand/red", "brand/white"]
        assert worker_args["material_layer_count"] == 7
        assert worker_args["material_layer_height_mm"] == 0.06
        assert worker_args["material_grid_resolution"] == 33
        assert worker_args["material_backing_material_index"] == (2 if independent else 1)
        assert worker_args["material_backing_material_dir_name"] == ("Backing/White" if independent else None)
        assert worker_args["separate_backing"] is True
        assert worker_args["material_dynamic_layer_count_enabled"] is True
        assert worker_args["material_min_layer_count"] == 6
        assert worker_args["material_max_layer_count"] == 9
        assert worker_args["material_cam16_ucs_tolerance"] == 0.4

    def test_batch_submits_native_bundle_source_to_worker(self) -> None:
        """Batch endpoint resolves reverse-LUT native bundle params."""
        _mock_pool.submit = AsyncMock(
            return_value=_make_worker_result("native.png", 30.0, 20.0),
        )

        with (
            patch(
                "api.routers.converter.generate.LUTManager.resolve_source_selection",
                return_value=("/tmp/native-bundle.msgpack", "Native Bundle"),
            ) as resolve_mock,
            patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new_callable=AsyncMock,
                return_value="/tmp/uploaded.png",
            ),
            patch(
                "utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write",
                _noop_3mf_write,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("native.png"))],
                data={
                    "source_kind": "native_bundle",
                    "material_type": "PLA",
                    "vendor": "Bambu",
                    "db_names": json.dumps(["red.cdb", "white.cdb"]),
                    "color_layers": "6",
                    "layer_height_mm": "0.08",
                    "model_enable": "true",
                    "model_only": "true",
                    "model_threshold": "0.3",
                    "model_margin": "0.1",
                    "use_lut_constrained": "true",
                    "auto_dynamic_range": "true",
                },
            )

        assert response.status_code == 200
        resolve_mock.assert_called_once_with(
            source_kind="native_bundle",
            lut_name=None,
            material_type="PLA",
            vendor="Bambu",
            db_names=["red.cdb", "white.cdb"],
        )
        call_args = _mock_pool.submit.call_args
        assert call_args[0][2] == "/tmp/native-bundle.msgpack"
        assert call_args[0][8] == 6
        assert call_args[0][9] == 0.08
        assert call_args[0][24] is True
        assert call_args[0][25] is True
        assert call_args[0][26] == 0.3
        assert call_args[0][27] == 0.1
        assert call_args[0][28] == "lut"
        assert call_args[0][34] is True
        assert call_args[0][35] is True

    def test_batch_material_archive_source_reaches_worker(self) -> None:
        """Material-archive batch source forwards selected materials."""
        _mock_pool.submit = AsyncMock(
            return_value=_make_worker_result("test.png", 30.0, 20.0),
        )

        with (
            patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new_callable=AsyncMock,
                return_value="/tmp/uploaded.png",
            ),
            patch(
                "utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write",
                _noop_3mf_write,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("test.png"))],
                data={
                    "material_source": "material_archive",
                    "selected_materials": json.dumps(["brand/red", "brand/white"]),
                    "material_layer_count": "7",
                    "material_layer_height_mm": "0.06",
                    "material_grid_resolution": "128",
                    "material_backing_material_index": "1",
                    "lut_name": "__material_archive__",
                },
            )

        assert response.status_code == 200
        call_args = _mock_pool.submit.call_args
        assert call_args[0][2] == "__material_archive__"
        assert call_args[0][28] == "material_archive"
        assert call_args[0][29] == ["brand/red", "brand/white"]
        assert call_args[0][30] == 7
        assert call_args[0][31] == 0.06
        assert call_args[0][32] == 128
        assert call_args[0][33] == 1

    def test_batch_native_source_reaches_worker(self) -> None:
        """Native reverse-LUT batch source resolves and forwards model flags."""
        _mock_pool.submit = AsyncMock(
            return_value=_make_worker_result("test.png", 30.0, 20.0),
        )

        with (
            patch(
                "api.routers.converter.generate.LUTManager.resolve_source_selection",
                return_value=("/tmp/native-bundle.msgpack", "Native Bundle"),
            ) as resolve_mock,
            patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new_callable=AsyncMock,
                return_value="/tmp/uploaded.png",
            ),
            patch(
                "utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write",
                _noop_3mf_write,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("test.png"))],
                data={
                    "source_kind": "native_bundle",
                    "material_type": "PLA",
                    "vendor": "Bambu",
                    "db_names": json.dumps(["red.cdb", "white.cdb"]),
                    "model_enable": "true",
                    "model_only": "true",
                    "model_threshold": "0.3",
                    "model_margin": "0.1",
                    "use_lut_constrained": "true",
                    "auto_dynamic_range": "true",
                },
            )

        assert response.status_code == 200
        resolve_mock.assert_called_once_with(
            source_kind="native_bundle",
            lut_name=None,
            material_type="PLA",
            vendor="Bambu",
            db_names=["red.cdb", "white.cdb"],
        )
        call_args = _mock_pool.submit.call_args
        assert call_args[0][2] == "/tmp/native-bundle.msgpack"
        assert call_args[0][24] is True
        assert call_args[0][25] is True
        assert call_args[0][26] == 0.3
        assert call_args[0][27] == 0.1
        assert call_args[0][34] is True
        assert call_args[0][35] is True

    def test_batch_relief_requires_color_height_map(self) -> None:
        _mock_pool.submit = AsyncMock(
            return_value={"threemf_path": _make_fake_3mf(), "status_msg": "OK"},
        )

        with patch(
            "api.routers.converter.generate.LUTManager.get_lut_path",
            return_value="/tmp/fake.npy",
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("test.png"))],
                data={
                    "lut_name": "test_lut",
                    "enable_relief": "true",
                    "height_mode": "color",
                },
            )

        assert response.status_code == 422
        assert "color_height_map" in response.json()["detail"]
        assert _mock_pool.submit.call_count == 0

    @pytest.mark.parametrize(
        ("structure_mode", "color_mode"),
        [
            ("Double-sided", "4-Color (RYBW)"),
            ("Single-sided", "5-Color Extended"),
        ],
    )
    def test_batch_rejects_unsupported_native_vector_relief(
        self,
        structure_mode,
        color_mode,
    ) -> None:
        _mock_pool.submit = AsyncMock()

        with patch(
            "api.routers.converter.generate.LUTManager.get_lut_path",
            return_value="/tmp/fake.npy",
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("test.svg"))],
                data={
                    "lut_name": "test_lut",
                    "modeling_mode": "vector",
                    "structure_mode": structure_mode,
                    "color_mode": color_mode,
                    "enable_relief": "true",
                    "height_mode": "color",
                    "color_height_map": json.dumps({"#ff0000": 2.0}),
                },
            )

        assert response.status_code == 422
        assert "Native SVG relief supports only" in response.json()["detail"]
        _mock_pool.submit.assert_not_called()

    def test_batch_rejects_heightmap_relief_before_worker(self) -> None:
        """Batch keeps its existing color-relief-only contract for SVGs."""
        _mock_pool.submit = AsyncMock()

        with patch(
            "api.routers.converter.generate.LUTManager.get_lut_path",
            return_value="/tmp/fake.npy",
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("test.svg"))],
                data={
                    "lut_name": "test_lut",
                    "modeling_mode": "vector",
                    "enable_relief": "true",
                    "height_mode": "heightmap",
                },
            )

        assert response.status_code == 422
        assert "not supported" in response.json()["detail"].lower()
        _mock_pool.submit.assert_not_called()


class TestBatchCleanup:
    """Verify batch route removes uploaded temps and packaged intermediates."""

    def test_batch_deletes_uploaded_png_temps_on_success_and_failure(self) -> None:
        temp_success = _make_fake_3mf(".png")
        temp_failure = _make_fake_3mf(".png")
        temp_paths = iter([temp_success, temp_failure])
        call_count = 0

        async def _mock_submit(fn, *args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return _make_worker_result("ok.png", 30.0, 20.0)
            raise ValueError("invalid image")

        _mock_pool.submit = AsyncMock(side_effect=_mock_submit)

        with (
            patch(
                "api.routers.converter.generate.LUTManager.get_lut_path",
                return_value="/tmp/fake.npy",
            ),
            patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new=AsyncMock(side_effect=lambda _upload: next(temp_paths)),
            ),
            patch(
                "utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write",
                _noop_3mf_write,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[
                    ("images", _make_test_image_buf("ok.png")),
                    ("images", _make_test_image_buf("fail.png")),
                ],
                data={"lut_name": "test_lut"},
            )

        assert response.status_code == 200
        assert not os.path.exists(temp_success)
        assert not os.path.exists(temp_failure)

    def test_batch_deletes_all_successful_3mf_files_after_merge(self) -> None:
        temp_one = _make_fake_3mf(".png")
        temp_two = _make_fake_3mf(".png")
        temp_paths = iter([temp_one, temp_two])

        worker_results = [
            _make_worker_result("img1.png", 30.0, 20.0),
            _make_worker_result("img2.png", 30.0, 20.0),
        ]
        results_iter = iter(worker_results)

        async def _mock_submit(fn, *args, **kwargs):
            return next(results_iter)

        _mock_pool.submit = AsyncMock(side_effect=_mock_submit)

        # Collect intermediate file paths to verify cleanup
        intermediate_3mf_paths = [wr["threemf_path"] for wr in worker_results]
        intermediate_glb_paths = [wr["preview_glb_path"] for wr in worker_results]

        with (
            patch(
                "api.routers.converter.generate.LUTManager.get_lut_path",
                return_value="/tmp/fake.npy",
            ),
            patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new=AsyncMock(side_effect=lambda _upload: next(temp_paths)),
            ),
            patch(
                "utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write",
                _noop_3mf_write,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[
                    ("images", _make_test_image_buf("img1.png")),
                    ("images", _make_test_image_buf("img2.png")),
                ],
                data={"lut_name": "test_lut"},
            )

        assert response.status_code == 200
        # Per-image intermediate 3MF and GLB files should be cleaned up
        for p in intermediate_3mf_paths + intermediate_glb_paths:
            assert not os.path.exists(p), f"Intermediate file not cleaned: {p}"

    def test_batch_typed_dynamic_failure_cleans_prior_successes(self) -> None:
        from core.material_dynamic_solver import DynamicMaterialCandidateError

        first_result = _make_worker_result("ok.png", 30.0, 20.0)
        uploaded_paths = iter([_make_fake_3mf(".png"), _make_fake_3mf(".png")])
        call_count = 0

        async def _mock_submit(_fn, *_args, **_kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return first_result
            raise DynamicMaterialCandidateError(
                "no candidate",
                target_srgb=(12, 34, 56),
                layer_count=6,
                phase="exact_search",
            )

        _mock_pool.submit = AsyncMock(side_effect=_mock_submit)
        artifact_paths = [
            first_result["threemf_path"],
            first_result["preview_glb_path"],
            first_result["metadata_sidecar_path"],
        ]

        try:
            with patch(
                "api.routers.converter.generate.ensure_png_tempfile",
                new=AsyncMock(side_effect=lambda _upload: next(uploaded_paths)),
            ):
                response = client.post(
                    "/api/convert/batch",
                    files=[
                        ("images", _make_test_image_buf("ok.png")),
                        ("images", _make_test_image_buf("fail.png")),
                    ],
                    data={
                        "material_source": "material_archive",
                        "selected_materials": json.dumps(["mat-a", "mat-b"]),
                        "material_dynamic_layer_count_enabled": "true",
                    },
                )
            remaining = [path for path in artifact_paths if os.path.exists(path)]
        finally:
            for path in artifact_paths:
                if path and os.path.exists(path):
                    os.remove(path)

        assert response.status_code == 409
        assert remaining == []
