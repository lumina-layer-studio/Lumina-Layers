"""Calibration board layout and backing-layer contracts in ``core.calibration``."""

from pathlib import Path

import numpy as np
import pytest

from api.schemas.calibration import (
    DEFAULT_BACKING_THICKNESS_MM,
    MAX_BACKING_THICKNESS_MM,
    MIN_BACKING_THICKNESS_MM,
)
from config import PrinterConfig
from core import calibration


def _capture_board_matrix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, np.ndarray]:
    """Stub mesh, 3MF and preview output; keep the voxel matrix passed to the previews."""
    captured: dict[str, np.ndarray] = {}

    def _capture_previews(full_matrix: np.ndarray, *_args: object, **_kwargs: object) -> list[object]:
        captured["matrix"] = full_matrix.copy()
        return []

    monkeypatch.setattr(calibration, "MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(calibration, "_generate_voxel_mesh", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(calibration, "_generate_layer_previews", _capture_previews)
    monkeypatch.setattr(calibration, "export_scene_with_bambu_metadata", lambda **_kwargs: None)
    monkeypatch.setattr(calibration.Stats, "increment", lambda *_args, **_kwargs: None)
    return captured


def test_8color_board_grid_uses_one_voxel_gap_below_nozzle_width(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The smallest gap (0.4 mm < 0.42 mm nozzle) still separates blocks by one voxel.

    3.0 mm blocks are 7 voxels wide, so the 39x39 physical grid has a stride of 8.
    """
    captured = _capture_board_matrix(monkeypatch, tmp_path)

    calibration.generate_8color_board(
        page_index=0,
        block_size_mm=3.0,
        gap_mm=0.4,
        backing_thickness_mm=PrinterConfig.LAYER_HEIGHT,
    )

    matrix = captured["matrix"]
    stride = 7 + 1
    assert calibration.EIGHT_COLOR_TOTAL_DIM == 39
    assert matrix.shape == (5 + 1, 39 * stride, 39 * stride)
    # Bottom-right corner marker (material 5) fills its 7x7 block on all five colour layers,
    # and the one-voxel gap column after the top-left marker stays empty.
    corner = 38 * stride
    assert np.all(matrix[:5, corner:corner + 7, corner:corner + 7] == 5)
    assert np.all(matrix[:5, 0:7, 7] == 0)


@pytest.mark.parametrize(
    ("thickness_mm", "expected_layers"),
    [
        (MIN_BACKING_THICKNESS_MM, 5),
        (DEFAULT_BACKING_THICKNESS_MM, 15),
        (1.25, 15),
        (MAX_BACKING_THICKNESS_MM, 43),
        (0.05, 1),
        (None, 15),
    ],
)
def test_resolve_backing_layers_truncates_to_whole_layers(
    thickness_mm: float | None,
    expected_layers: int,
) -> None:
    """Backing thickness becomes whole 0.08 mm layers, at least one; None uses the printer default."""
    assert PrinterConfig.LAYER_HEIGHT == 0.08
    assert calibration._resolve_backing_layers(thickness_mm) == expected_layers


def test_default_backing_thickness_constant_matches_printer_config() -> None:
    """Schema default backing thickness must match ``PrinterConfig.BACKING_MM``."""
    assert DEFAULT_BACKING_THICKNESS_MM == PrinterConfig.BACKING_MM


def test_5color_page1_generation_uses_equalized_physical_board_layout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """5-Color Page 1 uses a 40x40 physical frame like Page 2.

    The data area remains 32x32, but it is centered with four physical
    padding cells so Page 1 and Page 2 honor the same custom size envelope.
    """
    captured = _capture_board_matrix(monkeypatch, tmp_path)
    block_size_mm = 4.2
    gap_mm = 0.42
    px_blk = max(1, int(block_size_mm / PrinterConfig.NOZZLE_WIDTH))
    px_gap = max(1, int(gap_mm / PrinterConfig.NOZZLE_WIDTH))
    stride = px_blk + px_gap
    expected_physical_dim = 40
    expected_padding = 4

    calibration.generate_5color_extended_board(
        block_size_mm=block_size_mm,
        gap_mm=gap_mm,
        page_index=0,
        backing_thickness_mm=PrinterConfig.LAYER_HEIGHT,
    )

    matrix = captured["matrix"]
    assert matrix.shape[1:] == (
        expected_physical_dim * stride,
        expected_physical_dim * stride,
    )

    y = expected_padding * stride
    x = (expected_padding + 1) * stride
    assert [int(matrix[z, y, x]) for z in range(5)] == [0, 0, 0, 0, 1]
