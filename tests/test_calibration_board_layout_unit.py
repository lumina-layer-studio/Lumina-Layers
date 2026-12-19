"""Calibration board layout and backing-layer contracts in ``core.calibration``."""

import numpy as np
import pytest

from api.schemas.calibration import (
    DEFAULT_BACKING_THICKNESS_MM,
    MAX_BACKING_THICKNESS_MM,
    MIN_BACKING_THICKNESS_MM,
)
from config import PrinterConfig
from core import calibration


@pytest.mark.parametrize(("page_index", "page_mark"), [(0, 1), (1, 2)])
def test_8color_board_grid_uses_one_voxel_gap_below_nozzle_width(
    page_index: int,
    page_mark: int,
) -> None:
    """The smallest gap (0.4 mm < 0.42 mm nozzle) still separates blocks by one voxel.

    3.0 mm blocks are 7 voxels wide, so the 39x39 physical grid has a stride of 8.
    """
    stacks = np.tile(np.array([[6, 7, 3, 2, 1]], dtype=np.int32), (4, 1))

    matrix = calibration.build_8color_board_matrix(
        stacks=stacks,
        page_index=page_index,
        block_size_mm=3.0,
        gap_mm=0.4,
        backing_thickness_mm=PrinterConfig.LAYER_HEIGHT,
    )

    stride = 7 + 1
    assert calibration.EIGHT_COLOR_TOTAL_DIM == 39
    assert matrix.shape == (5 + 1, 39 * stride, 39 * stride)
    # Corner markers fill their 7x7 blocks on all five colour layers: TL=0,
    # TR=page ID, BR=5, BL=4. The TL block and the one-voxel gap after it
    # (column 7) are both empty.
    last = 38 * stride
    assert np.all(matrix[:5, last:last + 7, last:last + 7] == 5)
    assert np.all(matrix[:5, last:last + 7, 0:7] == 4)
    assert np.all(matrix[:5, 0:7, last:last + 7] == page_mark)
    assert np.all(matrix[:5, 0:7, 0:8] == 0)
    # The four data cells follow a one-cell padding along the first data row
    # (37 data columns inside the 39-cell frame) and keep their layer order.
    first_layer = matrix[0, ::stride, ::stride]
    assert np.argwhere(first_layer == 6).tolist() == [[1, 1], [1, 2], [1, 3], [1, 4]]
    assert matrix[:5, stride, stride].tolist() == stacks[0].tolist()
    assert np.all(matrix[5:] == 0)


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


def test_5color_page1_uses_equalized_physical_board_layout() -> None:
    """5-Color Page 1 uses a 40x40 physical frame like Page 2.

    The data area remains 32x32, but it is centered with four physical
    padding cells so Page 1 and Page 2 honor the same custom size envelope.
    """
    block_size_mm = 4.2
    gap_mm = 0.42
    px_blk = max(1, int(block_size_mm / PrinterConfig.NOZZLE_WIDTH))
    px_gap = max(1, int(gap_mm / PrinterConfig.NOZZLE_WIDTH))
    stride = px_blk + px_gap
    expected_physical_dim = 40
    expected_padding = 4

    matrix = calibration.build_5color_base_page_matrix(
        block_size_mm=block_size_mm,
        gap_mm=gap_mm,
        backing_thickness_mm=PrinterConfig.LAYER_HEIGHT,
    )

    assert matrix.shape[1:] == (
        expected_physical_dim * stride,
        expected_physical_dim * stride,
    )

    y = expected_padding * stride
    x = (expected_padding + 1) * stride
    assert [int(matrix[z, y, x]) for z in range(5)] == [0, 0, 0, 0, 1]
