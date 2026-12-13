"""LUT list ordering (Property 6).

Validates: Requirements 10.1, 10.2

Property 6: ``LUTManager.get_all_lut_files()`` returns display names in sorted
order, and ``GET /api/lut/list`` exposes them in that same order.

Both checks scan a preset directory written by the test in a scrambled
creation order, so the ordering is observed on real scan results rather
than on whatever LUTs happen to be installed or on pre-sorted mocks.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import app
from utils.lut_manager import LUTManager

client: TestClient = TestClient(app)

# Relative preset paths, deliberately created out of order, mixing case,
# digits, spaces, nesting and every scanned extension.
_SCRAMBLED_PRESETS = (
    "zeta.json",
    "Alpha.npy",
    "mid/beta.npz",
    "10.npy",
    "2.json",
    "a b.msgpack",
    "Zone/alpha.json",
)
_EXPECTED_NAMES = sorted(
    ["zeta", "Alpha", "mid - beta", "10", "2", "a b", "Zone - alpha"]
)


@pytest.fixture()
def scrambled_preset_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "lut-preset"
    for relative in _SCRAMBLED_PRESETS:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"{}")
    monkeypatch.setattr(LUTManager, "LUT_PRESET_DIR", str(root))
    LUTManager.invalidate_preset_cache()
    yield root
    monkeypatch.undo()
    LUTManager.invalidate_preset_cache()


def test_get_all_lut_files_returns_scanned_names_sorted(scrambled_preset_dir: Path) -> None:
    """**Validates: Requirements 10.1, 10.2**"""
    names = list(LUTManager.get_all_lut_files())

    assert names == sorted(names)
    assert [name for name in names if name in _EXPECTED_NAMES] == _EXPECTED_NAMES


def test_lut_list_endpoint_keeps_manager_order(scrambled_preset_dir: Path) -> None:
    """**Validates: Requirements 10.1, 10.2**"""
    expected = list(LUTManager.get_all_lut_files())

    response = client.get("/api/lut/list")

    assert response.status_code == 200
    assert [item["name"] for item in response.json()["luts"]] == expected
