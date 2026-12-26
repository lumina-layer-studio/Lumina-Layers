"""Physical board, extraction and reconstructed LUTs must agree row for row."""

from pathlib import Path

import numpy as np
import pytest

from config import get_asset_path
from core import calibration
from core.extractor import _generate_recipes
from core.lut_merger import LUTMerger
from core.pipeline.processing_ops.lut_loader import load_lut
from utils.lut_manager import LUTManager


BOARDS = [
    ("5-Color Extended", "smart_5color_page2_stacks.npy", 1444, np.uint8),
    ("6-Color", "smart_6color_stacks.npy", 1296, np.int16),
]


@pytest.mark.parametrize("mode,name,count,dtype", BOARDS)
def test_packaged_boards_and_consumers(
    mode: str,
    name: str,
    count: int,
    dtype: type,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = Path(get_asset_path(name))
    assert path.samefile(Path(__file__).parents[1] / "assets" / name)
    raw = np.load(path)
    assert raw.dtype == dtype
    expected = raw if count == 1444 else raw[:, ::-1]
    np.testing.assert_equal(_generate_recipes(mode, count, "Page 2"), expected)

    total = 2468 if count == 1444 else 1296
    lut = tmp_path / "board.npy"
    np.save(lut, np.zeros((total, 3), dtype=np.uint8))
    np.testing.assert_equal(
        LUTManager._legacy_standard_stacks_for_count(total)[-count:], expected
    )
    np.testing.assert_equal(load_lut(str(lut), mode)["ref_stacks"][-count:], expected)
    _, merged = LUTMerger.load_lut_with_stacks(str(lut), mode)
    palette = np.array([0, 5, 3, 6, 4] if count == 1444 else [0, 1, 2, 7, 3, 4])
    np.testing.assert_equal(merged[-count:], palette[expected])

    # One voxel per patch plus one gap. Inspect the actual data area before meshing.
    class Captured(Exception):
        pass

    def inspect(matrix: np.ndarray, *args: object) -> None:
        interior = matrix[: expected.shape[1], 2:-2:2, 2:-2:2]
        np.testing.assert_equal(interior.reshape(expected.shape[1], -1).T, expected)
        raise Captured

    monkeypatch.setattr(calibration, "_generate_voxel_mesh", inspect)
    with pytest.raises(Captured):
        if count == 1444:
            calibration.generate_5color_extended_board(0.1, 0.1, page_index=1)
        else:
            calibration.generate_smart_board(0.1, 0.1)


@pytest.mark.parametrize("mode,name,count,dtype", BOARDS)
@pytest.mark.parametrize(
    "damage",
    ["missing", "truncated", "shape", "dtype", "range", "duplicate", "reordered"],
)
def test_damaged_board_fails_without_fallback(
    mode: str,
    name: str,
    count: int,
    dtype: type,
    damage: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = np.load(get_asset_path(name))
    path = tmp_path / name
    if damage == "truncated":
        path.write_bytes(b"broken")
    elif damage != "missing":
        if damage == "shape":
            raw = raw[:-1]
        elif damage == "dtype":
            raw = raw.astype(np.int32)
        elif damage == "range":
            raw[0, 0] = 9
        elif damage == "duplicate":
            raw[0] = raw[1]
        else:
            raw[[0, 1]] = raw[[1, 0]]
        np.save(path, raw)
    monkeypatch.setattr(
        calibration, "get_asset_path", lambda filename: str(tmp_path / filename)
    )
    calibration._load_5color_page2_stacks.cache_clear()
    calibration._load_smart_6color_stacks_bottom_to_top.cache_clear()
    with pytest.raises((ValueError, OSError), match=name):
        _generate_recipes(mode, count, "Page 2")
    total = 2468 if count == 1444 else 1296
    with pytest.raises((ValueError, OSError), match=name):
        LUTManager._legacy_standard_stacks_for_count(total)
    lut_path = tmp_path / "broken-board.npy"
    np.save(lut_path, np.zeros((total, 3), dtype=np.uint8))
    with pytest.raises((ValueError, OSError), match=name):
        load_lut(str(lut_path), mode)
    with pytest.raises((ValueError, OSError), match=name):
        LUTMerger._rebuild_stacks_from_index(
            np.zeros((total, 3)), total, mode, "board.npy"
        )
