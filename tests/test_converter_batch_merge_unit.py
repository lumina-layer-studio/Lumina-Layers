"""Batch merge flow, artifact registration and cleanup on failure."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

from api.app import app
from api.dependencies import get_file_registry
from api.file_registry import FileRegistry
from utils.merged_bambu_3mf_writer import MergedWriteError

from helpers_converter_batch import _make_test_image_buf, _make_worker_result, _mock_pool, _noop_3mf_write, client
from helpers_converter_batch import (  # noqa: F401 - register autouse fixtures in this module
    _app_dependency_overrides,
    native_selection_for_worker_orchestration,
)


class _PreviewRegistrationFailingRegistry(FileRegistry):
    """FileRegistry that accepts the merged 3MF and rejects preview GLBs."""

    def __init__(self) -> None:
        super().__init__()
        self.download_id: str | None = None
        self.download_path: str | None = None
        self.preview_path: str | None = None

    def register_path(
        self,
        session_id: str,
        path: str,
        filename: str | None = None,
        ttl_seconds: int | None = None,
        is_public: bool = True,
        purpose: str | None = None,
    ) -> str:
        if filename == "batch.3mf":
            file_id = super().register_path(
                session_id=session_id,
                path=path,
                filename=filename,
                ttl_seconds=ttl_seconds,
                is_public=is_public,
                purpose=purpose,
            )
            self.download_id = file_id
            self.download_path = path
            return file_id
        if filename and filename.endswith(".glb"):
            self.preview_path = path
            raise RuntimeError("preview registry unavailable")
        return super().register_path(
            session_id=session_id,
            path=path,
            filename=filename,
            ttl_seconds=ttl_seconds,
            is_public=is_public,
            purpose=purpose,
        )


class TestBatchMergeFlow:
    """Batch merge flow integration tests (R10 §4).

    Validates: Requirements 1.1, 1.4, 4.1, 4.2, 4.3, 4.6, 4.7, 6.1, 6.2, 6.3, 6.4, 9.4, 10.4
    Properties: P11, P12
    """

    def test_template_capacity_during_merge_returns_422_without_partial_downloads(self) -> None:
        from core.errors import TemplateSlotCapacityError

        worker_result = _make_worker_result("img.png", 30.0, 20.0)
        intermediate_paths = [worker_result[key] for key in (
            "threemf_path", "preview_glb_path", "metadata_sidecar_path",
        )]
        _mock_pool.submit = AsyncMock(return_value=worker_result)

        with (
            patch("api.routers.converter.generate.LUTManager.get_lut_path", return_value="/tmp/fake.npy"),
            patch("api.routers.converter.generate.ensure_png_tempfile", new=AsyncMock(return_value="/tmp/uploaded.png")),
            patch(
                "utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write",
                side_effect=TemplateSlotCapacityError(5, 4),
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("img.png"))],
                data={"lut_name": "test_lut"},
            )

        try:
            assert response.status_code == 422, response.text
            detail = response.json()["detail"]
            assert detail["code"] == "template_slot_capacity"
            assert detail["required_slots"] == 5
            assert detail["available_slots"] == 4
            assert all(not Path(path).exists() for path in intermediate_paths)
            assert "download_url" not in response.json()
        finally:
            for path in intermediate_paths:
                Path(path).unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # 1. all-success-fits: 3 images succeed, layout fits within plate
    # ------------------------------------------------------------------
    def test_selected_printer_bed_drives_batch_layout(self) -> None:
        """Batch layout uses the selected printer bed dimensions."""
        _mock_pool.submit = AsyncMock(
            return_value=_make_worker_result("img.png", 30.0, 20.0, bed_size=(270, 270)),
        )
        writer_plate_dims: list[tuple[float, float]] = []

        def _tracking_3mf_write(
            self,
            items,
            output_path,
            *,
            plate_width_mm,
            plate_depth_mm,
            enable_wipe_tower_auto_placement=True,
            **kwargs,
        ):
            writer_plate_dims.append((plate_width_mm, plate_depth_mm))
            Path(output_path).write_bytes(b"fake-merged-3mf")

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
                _tracking_3mf_write,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("img.png"))],
                data={
                    "lut_name": "test_lut",
                    "printer_id": "snapmaker-u1",
                    "slicer": "SnapmakerOrca",
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert writer_plate_dims == [(270.0, 270.0)]
        assert body["preview_items"][0]["tx_mm"] == 120.0
        assert body["preview_items"][0]["ty_mm"] == 125.0

    def test_all_success_fits(self) -> None:
        """3 images all succeed + layout fits within plate.

        Asserts: download_url non-null, preview_3d_url non-null,
        warnings has no plate-overflow, all results are success.
        """
        results_iter = iter(
            [
                _make_worker_result("img1.png", 30.0, 20.0),
                _make_worker_result("img2.png", 30.0, 20.0),
                _make_worker_result("img3.png", 30.0, 20.0),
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
                    ("images", _make_test_image_buf("img3.png")),
                ],
                data={"lut_name": "test_lut"},
            )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert body["download_url"] is not None
        assert body["download_url"].startswith("/api/files/")
        assert body["threemf_disk_path"] is not None
        assert body["preview_3d_url"] is not None
        assert body["preview_3d_url"].startswith("/api/files/")
        assert body["preview_items"] == [
            {
                "url": body["preview_3d_url"],
                "filename": "img1.png",
                "tx_mm": 128.0,
                "ty_mm": 150.0,
                "width_mm": 30.0,
                "depth_mm": 20.0,
            },
            {
                "url": body["preview_items"][1]["url"],
                "filename": "img2.png",
                "tx_mm": 160.0,
                "ty_mm": 150.0,
                "width_mm": 30.0,
                "depth_mm": 20.0,
            },
            {
                "url": body["preview_items"][2]["url"],
                "filename": "img3.png",
                "tx_mm": 192.0,
                "ty_mm": 150.0,
                "width_mm": 30.0,
                "depth_mm": 20.0,
            },
        ]
        # No plate-overflow warning
        overflow_warnings = [
            w for w in body["warnings"] if w["code"] == "plate-overflow"
        ]
        assert len(overflow_warnings) == 0
        # All results are success
        assert len(body["results"]) == 3
        assert all(r["status"] == "success" for r in body["results"])

    def test_merged_wipe_tower_warning_is_returned_with_download(self) -> None:
        _mock_pool.submit = AsyncMock(
            return_value=_make_worker_result("img.png", 30.0, 20.0),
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
                "utils.merged_bambu_3mf_writer.MergedBambu3MFWriter.write",
                _noop_3mf_write,
            ),
            patch(
                "api.routers.converter.generate.read_export_warnings",
                return_value=["wipe_tower_manual_adjustment_required", "anycubic_save_copy_fine_layer_notice"],
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[("images", _make_test_image_buf("img.png"))],
                data={"lut_name": "test_lut"},
            )

        assert response.status_code == 200
        body = response.json()
        assert body["download_url"] is not None
        assert body["warnings"][1]["code"] == "anycubic_save_copy_fine_layer_notice"
        assert body["warnings"][:1] == [
            {
                "code": "wipe_tower_manual_adjustment_required",
                "message": (
                    "文件已继续生成，但当前模型和擦料塔无法在所选热床上同时安全摆放。"
                    "请务必在切片软件中手动移动模型，或调整擦料塔的宽度和位置后再打印。"
                ),
            }
        ]

    def test_preview_registration_failure_preserves_final_download(self) -> None:
        """Preview registration failure should not discard the merged 3MF."""
        _mock_pool.submit = AsyncMock(
            return_value=_make_worker_result("img.png", 30.0, 20.0),
        )
        registry = _PreviewRegistrationFailingRegistry()
        log_calls: list[tuple[str, str, dict[str, object]]] = []

        def _capturing_safe_log(level: str, event: str, **fields: object) -> None:
            log_calls.append((level, event, fields))

        original_registry_override = app.dependency_overrides[get_file_registry]
        app.dependency_overrides[get_file_registry] = lambda: registry
        try:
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
                    files=[("images", _make_test_image_buf("img.png"))],
                    data={"lut_name": "test_lut"},
                )

            assert response.status_code == 200
            body = response.json()
            assert body["status"] == "ok"
            assert body["download_url"].startswith("/api/files/")
            assert body["preview_3d_url"] is None
            assert body["preview_items"] == []
            assert [
                warning["code"]
                for warning in body["warnings"]
                if warning["code"] == "preview-unavailable"
            ] == ["preview-unavailable"]

            download_response = client.get(body["download_url"])
        finally:
            app.dependency_overrides[get_file_registry] = original_registry_override

        assert download_response.status_code == 200
        assert download_response.content == b"fake-merged-3mf"
        assert registry.download_path is not None
        assert Path(registry.download_path).exists()
        assert registry.preview_path is not None
        assert not Path(registry.preview_path).exists()

        assert not any(
            event == "batch_merge_3mf_failed" for _level, event, _fields in log_calls
        )
        warning_logs = [
            (level, fields)
            for level, event, fields in log_calls
            if event == "batch_merge_preview_unavailable"
        ]
        assert len(warning_logs) == 1
        level, fields = warning_logs[0]
        assert level == "warning"
        assert fields["error_type"] == "RuntimeError"
        assert fields["stage"] == "preview_file_registry"

    def test_later_preview_path_failure_keeps_earlier_preview(self) -> None:
        """One bad preview path should not hide previews already registered."""
        worker_results = [
            _make_worker_result("ok-preview.png", 30.0, 20.0),
            _make_worker_result("bad-preview.png", 30.0, 20.0),
        ]
        bad_preview_path = worker_results[1]["preview_glb_path"]
        results_iter = iter(worker_results)

        async def _mock_submit(fn, *args, **kwargs):
            return next(results_iter)

        _mock_pool.submit = AsyncMock(side_effect=_mock_submit)
        registry = FileRegistry()
        log_calls: list[tuple[str, str, dict[str, object]]] = []
        original_path_exists = Path.exists

        def _exists_with_late_preview_failure(path: Path) -> bool:
            if str(path) == bad_preview_path:
                raise ValueError("preview source path could not be inspected")
            return original_path_exists(path)

        def _capturing_safe_log(level: str, event: str, **fields: object) -> None:
            log_calls.append((level, event, fields))

        original_registry_override = app.dependency_overrides[get_file_registry]
        app.dependency_overrides[get_file_registry] = lambda: registry
        try:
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
                patch.object(Path, "exists", _exists_with_late_preview_failure),
            ):
                response = client.post(
                    "/api/convert/batch",
                    files=[
                        ("images", _make_test_image_buf("ok-preview.png")),
                        ("images", _make_test_image_buf("bad-preview.png")),
                    ],
                    data={"lut_name": "test_lut"},
                )
        finally:
            app.dependency_overrides[get_file_registry] = original_registry_override

        assert response.status_code == 200
        body = response.json()
        assert body["download_url"].startswith("/api/files/")
        assert body["preview_3d_url"] == body["preview_items"][0]["url"]
        assert [item["filename"] for item in body["preview_items"]] == [
            "ok-preview.png"
        ]
        assert [
            warning["code"]
            for warning in body["warnings"]
            if warning["code"] == "preview-unavailable"
        ] == ["preview-unavailable"]
        assert not any(
            event == "batch_merge_3mf_failed" for _level, event, _fields in log_calls
        )
        warning_logs = [
            (level, fields)
            for level, event, fields in log_calls
            if event == "batch_merge_preview_unavailable"
        ]
        assert len(warning_logs) == 1
        level, fields = warning_logs[0]
        assert level == "warning"
        assert fields["error_type"] == "ValueError"
        assert fields["stage"] == "preview_source"

    # ------------------------------------------------------------------
    # 2. all-success-overflows: layout exceeds plate → plate-overflow warning
    # ------------------------------------------------------------------
    def test_all_success_overflows(self) -> None:
        """All images succeed but layout exceeds plate.

        Asserts: download_url non-null, preview_3d_url non-null,
        warnings contains exactly 1 plate-overflow entry (P11).
        """
        results_iter = iter(
            [
                _make_worker_result("big1.png", 200.0, 200.0),
                _make_worker_result("big2.png", 200.0, 200.0),
                _make_worker_result("big3.png", 200.0, 200.0),
            ]
        )

        async def _mock_submit(fn, *args, **kwargs):
            return next(results_iter)

        _mock_pool.submit = AsyncMock(side_effect=_mock_submit)

        # Mock layout_shelf_by_row to return exceeds_plate=True
        from core.batch_layout.layout_helper import LayoutResult, Placement

        fake_layout = LayoutResult(
            placements=(
                Placement(tx_mm=0.0, ty_mm=0.0),
                Placement(tx_mm=203.0, ty_mm=0.0),
                Placement(tx_mm=0.0, ty_mm=203.0),
            ),
            exceeds_plate=True,
        )

        from api.routers.converter.generate import (
            BATCH_PLATE_OVERFLOW_FALLBACK_MESSAGE,
        )
        from scripts.log_quality_check import _has_actionable_warning_error_field

        log_calls: list[tuple[str, str, dict[str, object]]] = []

        def _capturing_safe_log(level: str, event: str, **fields: object) -> None:
            log_calls.append((level, event, fields))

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
                "api.routers.converter.generate.layout_shelf_by_row",
                return_value=fake_layout,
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
                    ("images", _make_test_image_buf("big1.png")),
                    ("images", _make_test_image_buf("big2.png")),
                    ("images", _make_test_image_buf("big3.png")),
                ],
                data={"lut_name": "test_lut"},
            )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert body["download_url"] is not None
        assert body["download_url"].startswith("/api/files/")
        assert body["threemf_disk_path"] is not None
        assert body["preview_3d_url"] is not None
        assert body["preview_3d_url"].startswith("/api/files/")
        assert len(body["preview_items"]) == 1
        assert [item["filename"] for item in body["preview_items"]] == [
            "big1.png",
        ]
        # Exactly 1 plate-overflow warning (P11)
        overflow_warnings = [
            w for w in body["warnings"] if w["code"] == "plate-overflow"
        ]
        assert len(overflow_warnings) == 1
        assert overflow_warnings[0]["code"] == "plate-overflow"
        assert isinstance(overflow_warnings[0]["message"], str)
        overflow_log = next(
            (
                (level, event, fields)
                for level, event, fields in log_calls
                if event == "batch_merge_plate_overflow_warning"
            ),
            None,
        )
        assert overflow_log is not None
        log_level, log_event, log_fields = overflow_log
        assert log_level == "warning"
        assert log_event == "batch_merge_plate_overflow_warning"
        assert (
            log_fields["error_message"]
            == BATCH_PLATE_OVERFLOW_FALLBACK_MESSAGE
        )
        assert (
            log_fields["fallback_action"]
            == "merged_3mf_returned_with_plate_overflow_warning"
        )
        assert _has_actionable_warning_error_field(log_fields)

    # ------------------------------------------------------------------
    # 2b. large-success-preview-limited: full 3MF keeps all, preview fits current bed
    # ------------------------------------------------------------------
    def test_large_success_preview_limited(self) -> None:
        """Large batches keep all results but preview only the prefix that fits."""
        item_count = 44
        results_iter = iter(
            [
                _make_worker_result(f"img{i}.png", 30.0, 80.0)
                for i in range(item_count)
            ]
        )

        async def _mock_submit(fn, *args, **kwargs):
            return next(results_iter)

        _mock_pool.submit = AsyncMock(side_effect=_mock_submit)

        written_item_counts: list[int] = []

        def _tracking_3mf_write(
            self,
            items,
            output_path,
            *,
            plate_width_mm,
            plate_depth_mm,
            enable_wipe_tower_auto_placement=True,
            **kwargs,
        ):
            written_item_counts.append(len(items))
            Path(output_path).write_bytes(b"fake-merged-3mf")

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
                _tracking_3mf_write,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[
                    ("images", _make_test_image_buf(f"img{i}.png"))
                    for i in range(item_count)
                ],
                data={"lut_name": "test_lut"},
            )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert len(body["results"]) == item_count
        assert all(r["status"] == "success" for r in body["results"])
        assert written_item_counts == [item_count]
        assert len(body["preview_items"]) == 33
        assert body["preview_items"][0]["tx_mm"] == 0.0
        assert body["preview_items"][0]["ty_mm"] == 38.0
        assert body["preview_items"][10]["tx_mm"] == 320.0
        assert body["preview_items"][10]["ty_mm"] == 38.0
        assert body["preview_items"][11]["tx_mm"] == 0.0
        assert body["preview_items"][11]["ty_mm"] == 120.0
        assert body["preview_items"][32]["tx_mm"] == 320.0
        assert body["preview_items"][32]["ty_mm"] == 202.0
        assert all(
            0 <= item["tx_mm"]
            and 0 <= item["ty_mm"]
            and item["tx_mm"] + item["width_mm"] <= 350
            and item["ty_mm"] + item["depth_mm"] <= 320
            for item in body["preview_items"]
        )
        preview_limit_warnings = [
            w for w in body["warnings"] if w["code"] == "preview-limited"
        ]
        assert len(preview_limit_warnings) == 1

    # ------------------------------------------------------------------
    # 3. partial-failure: 3 succeed + 1 fails
    # ------------------------------------------------------------------
    def test_partial_failure(self) -> None:
        """3 images succeed, 1 fails.

        Asserts: failed item in results, merged 3MF/GLB only contain 3 items.
        """
        call_count = 0

        async def _mock_submit(fn, *args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                raise ValueError("Invalid image data")
            filenames = ["ok1.png", "fail.png", "ok2.png", "ok3.png"]
            return _make_worker_result(filenames[call_count - 1], 30.0, 20.0)

        _mock_pool.submit = AsyncMock(side_effect=_mock_submit)

        write_call_items_count = []

        def _tracking_3mf_write(
            self,
            items,
            output_path,
            *,
            plate_width_mm,
            plate_depth_mm,
            enable_wipe_tower_auto_placement=True,
            **kwargs,
        ):
            write_call_items_count.append(len(items))
            Path(output_path).write_bytes(b"fake-merged-3mf")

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
                _tracking_3mf_write,
            ),
        ):
            response = client.post(
                "/api/convert/batch",
                files=[
                    ("images", _make_test_image_buf("ok1.png")),
                    ("images", _make_test_image_buf("fail.png")),
                    ("images", _make_test_image_buf("ok2.png")),
                    ("images", _make_test_image_buf("ok3.png")),
                ],
                data={"lut_name": "test_lut"},
            )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert len(body["results"]) == 4

        # Failed item is in results
        failed_items = [r for r in body["results"] if r["status"] == "failed"]
        assert len(failed_items) == 1
        assert failed_items[0]["filename"] == "fail.png"
        assert failed_items[0]["error"] is not None

        # Successful items
        success_items = [r for r in body["results"] if r["status"] == "success"]
        assert len(success_items) == 3

        # MergedBambu3MFWriter.write was called with N=3 items
        assert len(write_call_items_count) == 1
        assert write_call_items_count[0] == 3

        # download_url and preview_3d_url are present
        assert body["download_url"] is not None
        assert body["threemf_disk_path"] is not None
        assert body["preview_3d_url"] is not None
        assert len(body["preview_items"]) == 3
        assert [item["filename"] for item in body["preview_items"]] == [
            "ok1.png",
            "ok2.png",
            "ok3.png",
        ]

    # ------------------------------------------------------------------
    # 4. all-failure: all images fail
    # ------------------------------------------------------------------
    def test_all_failure(self) -> None:
        """All images fail.

        Asserts: download_url == None, preview_3d_url == None,
        warnings == [], all results are failed.
        """
        _mock_pool.submit = AsyncMock(
            side_effect=ValueError("Invalid image data"),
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
                    ("images", _make_test_image_buf("bad1.png")),
                    ("images", _make_test_image_buf("bad2.png")),
                    ("images", _make_test_image_buf("bad3.png")),
                ],
                data={"lut_name": "test_lut"},
            )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "failed"
        assert body["download_url"] is None
        assert body["threemf_disk_path"] is None
        assert body["preview_3d_url"] is None
        assert body["preview_items"] == []
        assert body["warnings"] == []
        assert len(body["results"]) == 3
        assert all(r["status"] == "failed" for r in body["results"])

    # ------------------------------------------------------------------
    # 5. A failed merge retains independently downloadable completed exports.
    # ------------------------------------------------------------------
    def test_writer_failure_keeps_completed_items(self) -> None:
        """MergedBambu3MFWriter.write raises MergedWriteError.

        The response preserves completed items and logs the private failure.
        """
        worker_results = [
            _make_worker_result("img1.png", 30.0, 20.0),
            _make_worker_result("img2.png", 30.0, 20.0),
        ]
        results_iter = iter(worker_results)

        async def _mock_submit(fn, *args, **kwargs):
            return next(results_iter)

        _mock_pool.submit = AsyncMock(side_effect=_mock_submit)

        # Collect all intermediate file paths for residual check
        intermediate_paths = []
        for wr in worker_results:
            intermediate_paths.append(wr["threemf_path"])
            intermediate_paths.append(wr["preview_glb_path"])
            intermediate_paths.append(wr["metadata_sidecar_path"])

        private_path = "/Users/min/private/batch-output/merged.3mf"
        raw_error_message = f"cannot write {private_path}: Permission denied"

        def _failing_3mf_write(
            self,
            items,
            output_path,
            *,
            plate_width_mm,
            plate_depth_mm,
            enable_wipe_tower_auto_placement=True,
            **kwargs,
        ):
            raise MergedWriteError(raw_error_message)

        # Capture _safe_log calls to verify structured log emission
        log_calls: list[tuple] = []
        original_safe_log = None

        def _capturing_safe_log(level, event, **fields):
            log_calls.append((level, event, fields))

        with (
            patch(
                "api.routers.converter.generate.read_export_warnings",
                return_value=["anycubic_save_copy_fine_layer_notice"],
            ),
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
                _failing_3mf_write,
            ),
            patch(
                "api.routers.converter.generate._safe_log",
                side_effect=_capturing_safe_log,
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
        assert body["status"] == "partial"
        assert body["download_url"] is None
        assert [entry["code"] for entry in body["warnings"]] == [
            "merge-unavailable", "anycubic_save_copy_fine_layer_notice",
        ]
        assert all(item["download_url"] for item in body["results"])
        assert private_path not in response.text
        assert "Permission denied" not in response.text
        assert "Batch merge failed at stage=" not in response.text
        assert "merge_3mf" not in response.text

        # Verify structured log: batch_merge_3mf_failed with stage=="merge_3mf"
        error_logs = [
            (level, event, fields)
            for level, event, fields in log_calls
            if event == "batch_merge_3mf_failed"
        ]
        assert len(error_logs) == 1, (
            f"Expected exactly 1 batch_merge_3mf_failed log, got {len(error_logs)}. "
            f"All log calls: {log_calls}"
        )
        level, event, fields = error_logs[0]
        assert level == "error"
        assert fields["stage"] == "merge_3mf"
        assert fields["error_type"] == "MergedWriteError"
        assert private_path in fields["error_message"]
        assert "Permission denied" in fields["error_message"]

        # Only the completed single-model downloads survive.
        retained = {wr["threemf_path"] for wr in worker_results}
        for p in intermediate_paths:
            assert os.path.exists(p) == (p in retained)
