"""Unit tests for 5-Color Extended merge endpoint and calibration generation.

Validates:
- merge-5color-extended endpoint success scenario (Requirement 2.1, 2.2, 2.3)
- merge-5color-extended returns HTTP 400 when temp files missing (Requirement 1.5)
- Calibration board generation for 5-Color Extended mode (Requirement 3.3, 3.4)
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from api.app import app
from tests.structured_error_assertions import assert_internal_error

client: TestClient = TestClient(app)

# Shared mock preview image for calibration tests
_mock_preview: Image.Image = Image.fromarray(
    np.zeros((10, 10, 3), dtype=np.uint8)
)

# Save real os.path.join to avoid recursion when patching
_real_path_join = os.path.join

# Explicit page LUTs covering the RGB extremes and a cross-page collision:
# [10, 20, 30] appears on both pages with different recipes and must survive
# the merge twice, in page order, with its own stack each time.
_PAGE1_RGB = np.array([[0, 0, 0], [255, 255, 255], [10, 20, 30]], dtype=np.uint8)
_PAGE1_STACKS = np.array(
    [[4, 4, 4, 4, 4], [0, 0, 0, 0, 0], [1, 2, 3, 0, 0]], dtype=np.int32
)
_PAGE2_RGB = np.array([[10, 20, 30], [255, 0, 0]], dtype=np.uint8)
_PAGE2_STACKS = np.array(
    [[3, 2, 1, 0, 0, 0], [0, 0, 0, 1, 1, 1]], dtype=np.int32
)


def _save_page(tmpdir: str, page: int, rgb: np.ndarray, stacks: np.ndarray, metadata: Any) -> None:
    from utils.lut_manager import LUTManager

    LUTManager.save_keyed_json(
        _real_path_join(tmpdir, f"temp_5c_ext_page_{page}.json"), rgb, stacks, metadata
    )


def test_merged_calibration_preserves_board_order(tmp_path: Path) -> None:
    from core.calibration import merge_5color_extended
    from core.extractor import _generate_recipes

    base, extended = tmp_path / "base.npy", tmp_path / "extended.npy"
    np.save(base, np.zeros((1024, 3), dtype=np.uint8))
    np.save(extended, np.ones((1444, 3), dtype=np.uint8))
    _, _, output = merge_5color_extended(base, extended, tmp_path / "merged.npz")
    with np.load(output) as merged:
        stacks = merged["stacks"]
    np.testing.assert_equal(stacks[:1024, 0], -1)
    np.testing.assert_equal(stacks[:1024, 1:], _generate_recipes("5-Color Extended", 1024, "Page 1"))
    np.testing.assert_equal(stacks[1024:], _generate_recipes("5-Color Extended", 1444, "Page 2"))

    with pytest.raises(ValueError, match="1024 base and 1444 extended"):
        merge_5color_extended(extended, base, tmp_path / "swapped.npz")


def _make_join_redirector(assets_dir: str):
    """Create an os.path.join side_effect that redirects temp_5c files to assets_dir."""
    def _join(*args: Any) -> str:
        last = args[-1] if args else ""
        if isinstance(last, str) and ("temp_5c" in last or "lumina_lut" in last):
            return _real_path_join(assets_dir, last)
        return _real_path_join(*args)
    return _join


# =========================================================================
# 1. merge-5color-extended endpoint — success scenario
#    Requirements: 2.1, 2.2, 2.3
# =========================================================================


class TestMerge5ColorExtendedSuccess:
    """Verify merge endpoint reads two temp files, vstacks, and returns ExtractResponse."""

    def test_merge_success_returns_200_with_extract_response(self) -> None:
        """Both temp files exist → merge produces correct result and returns 200."""
        from utils.lut_manager import LUTManager
        from config import LUTMetadata, PaletteEntry

        metadata = LUTMetadata(palette=[
            PaletteEntry(color="White", material="PLA Basic"),
            PaletteEntry(color="Cyan", material="PLA Basic"),
            PaletteEntry(color="Magenta", material="PLA Basic"),
            PaletteEntry(color="Yellow", material="PLA Basic"),
            PaletteEntry(color="Black", material="PLA Basic"),
        ])

        with tempfile.TemporaryDirectory() as tmpdir:
            _save_page(tmpdir, 1, _PAGE1_RGB, _PAGE1_STACKS, metadata)
            _save_page(tmpdir, 2, _PAGE2_RGB, _PAGE2_STACKS, metadata)
            merged_path = _real_path_join(tmpdir, "lumina_lut.json")

            with (
                patch("api.routers.extractor.os.path.join", side_effect=_make_join_redirector(tmpdir)),
                patch("config.LUT_FILE_PATH", merged_path),
            ):
                response = client.post("/api/extractor/merge-5color-extended")

            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "ok"
            assert data["session_id"]
            assert "/api/files/" in data["lut_download_url"]
            assert "5-Color Extended" in data["message"]

            merged_rgb, merged_stacks, _ = LUTManager.load_lut_with_metadata(merged_path)
            np.testing.assert_array_equal(merged_rgb, np.vstack([_PAGE1_RGB, _PAGE2_RGB]))
            assert merged_stacks.tolist() == [
                [-1, 4, 4, 4, 4, 4],
                [-1, 0, 0, 0, 0, 0],
                [-1, 1, 2, 3, 0, 0],
                [3, 2, 1, 0, 0, 0],
                [0, 0, 0, 1, 1, 1],
            ]

    @pytest.mark.parametrize("n, m", [(1, 1), (50, 70), (100, 1), (1, 100)])
    def test_merge_produces_correct_shape(self, n: int, m: int) -> None:
        """Merged LUT is page 1 rows followed by page 2 rows, shape (N+M, 3)."""
        from utils.lut_manager import LUTManager
        from config import LUTMetadata, PaletteEntry

        rng = np.random.default_rng(n * 1000 + m)
        lut1 = rng.integers(0, 256, (n, 3), dtype=np.uint8)
        lut2 = rng.integers(0, 256, (m, 3), dtype=np.uint8)
        metadata = LUTMetadata(palette=[
            PaletteEntry(color="White", material="PLA Basic"),
            PaletteEntry(color="Cyan", material="PLA Basic"),
            PaletteEntry(color="Magenta", material="PLA Basic"),
            PaletteEntry(color="Yellow", material="PLA Basic"),
            PaletteEntry(color="Black", material="PLA Basic"),
        ])

        with tempfile.TemporaryDirectory() as tmpdir:
            LUTManager.save_keyed_json(
                _real_path_join(tmpdir, "temp_5c_ext_page_1.json"),
                lut1, np.zeros((n, 5), dtype=np.int32), metadata)
            LUTManager.save_keyed_json(
                _real_path_join(tmpdir, "temp_5c_ext_page_2.json"),
                lut2, np.zeros((m, 5), dtype=np.int32), metadata)
            merged_path = _real_path_join(tmpdir, "lumina_lut.json")

            with (
                patch("api.routers.extractor.os.path.join", side_effect=_make_join_redirector(tmpdir)),
                patch("config.LUT_FILE_PATH", merged_path),
            ):
                response = client.post("/api/extractor/merge-5color-extended")

            assert response.status_code == 200
            merged_rgb, _, _ = LUTManager.load_lut_with_metadata(merged_path)
            assert merged_rgb.shape == (n + m, 3)
            np.testing.assert_array_equal(merged_rgb[:n], lut1)
            np.testing.assert_array_equal(merged_rgb[n:], lut2)

    def test_merge_pads_page1_and_exports_six_layer_metadata(self) -> None:
        """5-color merged JSON should keep Page 2's 6-layer recipes."""
        from utils.lut_manager import LUTManager
        from config import LUTMetadata, PaletteEntry

        lut1 = np.zeros((2, 3), dtype=np.uint8)
        lut2 = np.zeros((2, 3), dtype=np.uint8)
        metadata = LUTMetadata(palette=[
            PaletteEntry(color="White", material="PETG"),
            PaletteEntry(color="Red", material="PETG"),
            PaletteEntry(color="Yellow", material="PETG"),
            PaletteEntry(color="Blue", material="PETG"),
            PaletteEntry(color="Black", material="PETG"),
        ], color_mode="5-Color Extended")
        stacks1 = np.array([[0, 0, 0, 0, 0], [0, 0, 0, 0, 1]], dtype=np.int32)
        stacks2 = np.array([[4, 0, 0, 0, 0, 0], [1, 0, 0, 0, 0, 0]], dtype=np.int32)

        with tempfile.TemporaryDirectory() as tmpdir:
            LUTManager.save_keyed_json(
                _real_path_join(tmpdir, "temp_5c_ext_page_1.json"),
                lut1,
                stacks1,
                metadata,
            )
            LUTManager.save_keyed_json(
                _real_path_join(tmpdir, "temp_5c_ext_page_2.json"),
                lut2,
                stacks2,
                metadata,
            )
            merged_path = _real_path_join(tmpdir, "lumina_lut.json")

            with (
                patch("api.routers.extractor.os.path.join", side_effect=_make_join_redirector(tmpdir)),
                patch("config.LUT_FILE_PATH", merged_path),
            ):
                response = client.post("/api/extractor/merge-5color-extended")

            assert response.status_code == 200
            _rgb, merged_stacks, merged_meta = LUTManager.load_lut_with_metadata(merged_path)
            assert merged_meta.max_color_layers == 6
            assert merged_stacks is not None
            assert merged_stacks.shape == (4, 6)
            assert merged_stacks[0].tolist() == [-1, 0, 0, 0, 0, 0]
            assert merged_stacks[2].tolist() == [4, 0, 0, 0, 0, 0]

    def test_merge_preserves_colordb_metadata_from_temp_pages(self) -> None:
        """Merged LUT should preserve manufacturer, type, and palette color_name metadata."""
        from utils.lut_manager import LUTManager
        from config import LUTMetadata, PaletteEntry

        metadata = LUTMetadata(
            palette=[
                PaletteEntry(color="White", material="PLA Basic", color_name="Jade White"),
                PaletteEntry(color="Cyan", material="PLA Basic", color_name="Ocean Cyan"),
                PaletteEntry(color="Magenta", material="PLA Basic", color_name="Rose Magenta"),
                PaletteEntry(color="Yellow", material="PLA Basic", color_name="Sun Yellow"),
                PaletteEntry(color="Black", material="PLA Basic", color_name="Carbon Black"),
            ],
            manufacturer="Bambu Lab",
            type="PLA Basic",
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            _save_page(tmpdir, 1, _PAGE1_RGB, _PAGE1_STACKS, metadata)
            _save_page(tmpdir, 2, _PAGE2_RGB, _PAGE2_STACKS, metadata)
            merged_path = _real_path_join(tmpdir, "lumina_lut.json")

            with (
                patch("api.routers.extractor.os.path.join", side_effect=_make_join_redirector(tmpdir)),
                patch("config.LUT_FILE_PATH", merged_path),
            ):
                response = client.post("/api/extractor/merge-5color-extended")

            assert response.status_code == 200
            _, _, merged_meta = LUTManager.load_lut_with_metadata(merged_path)
            assert merged_meta.manufacturer == "Bambu Lab"
            assert merged_meta.type == "PLA Basic"
            assert [entry.color_name for entry in merged_meta.palette] == [
                "Jade White",
                "Ocean Cyan",
                "Rose Magenta",
                "Sun Yellow",
                "Carbon Black",
            ]


# =========================================================================
# 2. merge-5color-extended endpoint — missing temp files → HTTP 400
#    Requirements: 1.5
# =========================================================================


class TestMerge5ColorExtendedMissingFiles:
    """Verify merge returns 400 when temp page files are missing."""

    def test_missing_both_pages_returns_400(self) -> None:
        """Neither page file exists → HTTP 400."""
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch(
                "api.routers.extractor.os.path.join",
                side_effect=_make_join_redirector(tmpdir),
            ):
                response = client.post("/api/extractor/merge-5color-extended")

        assert response.status_code == 400
        assert "Missing temp pages" in response.json()["detail"]

    def test_missing_page2_returns_400(self) -> None:
        """Only a valid page 1 JSON exists → HTTP 400."""
        from config import LUTMetadata

        with tempfile.TemporaryDirectory() as tmpdir:
            _save_page(tmpdir, 1, _PAGE1_RGB, _PAGE1_STACKS, LUTMetadata())

            with patch(
                "api.routers.extractor.os.path.join",
                side_effect=_make_join_redirector(tmpdir),
            ):
                response = client.post("/api/extractor/merge-5color-extended")

        assert response.status_code == 400
        assert "Missing temp pages" in response.json()["detail"]

    def test_missing_page1_returns_400(self) -> None:
        """Only a valid page 2 JSON exists → HTTP 400."""
        from config import LUTMetadata

        with tempfile.TemporaryDirectory() as tmpdir:
            _save_page(tmpdir, 2, _PAGE2_RGB, _PAGE2_STACKS, LUTMetadata())

            with patch(
                "api.routers.extractor.os.path.join",
                side_effect=_make_join_redirector(tmpdir),
            ):
                response = client.post("/api/extractor/merge-5color-extended")

        assert response.status_code == 400
        assert "Missing temp pages" in response.json()["detail"]


# =========================================================================
# 3. Calibration generation — 5-Color Extended mode
#    Requirements: 3.3, 3.4
# =========================================================================


class TestCalibration5ColorExtended:
    """Verify calibration generate endpoint dispatches to correct core function for 5-Color Extended."""

    def test_5color_extended_routes_to_generate_5color_extended_batch_zip(self, tmp_path) -> None:
        """5-Color Extended (1444) mode dispatches to generate_5color_extended_batch_zip()."""
        output = tmp_path / "five-color.zip"
        output.touch()
        mock_return = (str(output), _mock_preview, "OK")
        with patch(
            "api.routers.calibration.generate_5color_extended_batch_zip",
            return_value=mock_return,
        ) as mock_fn:
            response = client.post(
                "/api/calibration/generate",
                json={
                    "color_mode": "5-Color Extended (1444)",
                    "block_size": 5,
                    "gap": 0.84,
                    "backing": "White",
                },
            )
            assert response.status_code == 200
            mock_fn.assert_called_once()
            kwargs = mock_fn.call_args.kwargs
            assert kwargs["block_size_mm"] == 5.0
            assert kwargs["gap_mm"] == 0.84
            assert kwargs["backing_thickness_mm"] == 1.2
            assert kwargs["printer_id"] == "bambu-h2d"
            assert kwargs["slicer"] == "BambuStudio"
            assert kwargs["nozzle_size"] == "0.4"

    def test_5color_extended_response_contains_download_and_preview_urls(self, tmp_path) -> None:
        """Response should contain download_url and preview_url."""
        output = tmp_path / "five-color.zip"
        output.touch()
        mock_return = (str(output), _mock_preview, "5-Color Extended OK")
        with patch(
            "api.routers.calibration.generate_5color_extended_batch_zip",
            return_value=mock_return,
        ):
            response = client.post(
                "/api/calibration/generate",
                json={
                    "color_mode": "5-Color Extended (1444)",
                    "block_size": 5,
                    "gap": 0.84,
                    "backing": "White",
                },
            )
            data = response.json()
            assert data["status"] == "ok"
            assert "/api/files/" in data["download_url"]
            assert "/api/files/" in data["preview_url"]
            assert data["threemf_disk_path"] is not None
            assert data["message"] == "5-Color Extended OK"

    def test_5color_extended_core_error_returns_500(self) -> None:
        """Return an actionable HTTP 500 and keep core diagnostics in logs."""
        with (
            patch(
                "api.routers.calibration.generate_5color_extended_batch_zip",
                side_effect=RuntimeError("generation failed"),
            ),
            patch("api.routers.calibration.log.error") as log_error,
        ):
            response = client.post(
                "/api/calibration/generate",
                json={
                    "color_mode": "5-Color Extended (1444)",
                    "block_size": 5,
                    "gap": 0.84,
                    "backing": "White",
                },
            )
            assert response.status_code == 500
            detail = response.json()["detail"]
            assert detail["code"] == "calibration_core_operation_failed"
            log_error.assert_called_once()
            diagnostics = log_error.call_args.kwargs["extra"]
            assert diagnostics["event"] == "calibration_core_operation_failed"
            assert diagnostics["error_type"] == "RuntimeError"
            assert diagnostics["error_message"] == "generation failed"
