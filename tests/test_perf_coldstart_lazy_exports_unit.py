"""Regression tests for cold-start colormath deferral and frozen extractor asset paths."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np

from core.lut_merger import LUTMerger


def test_cold_imports_avoid_colormath_and_networkx() -> None:
    script = """
import json, sys
import core.calibration
import core.lut_merger
print(json.dumps({
    "colormath": "colormath" in sys.modules,
    "networkx": "networkx" in sys.modules,
}))
"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
    )
    report = json.loads(proc.stdout.strip().splitlines()[-1])
    assert report == {
        "colormath": False,
        "networkx": False,
    }


def test_lut_merger_lazy_colormath_compare_and_merge() -> None:
    rgb_a = np.array([[250, 20, 20], [20, 250, 20]], dtype=np.uint8)
    stacks_a = np.array([[0, 0, 0, 0, 0], [1, 1, 1, 1, 1]], dtype=np.int32)
    rgb_b = np.array([[251, 20, 20], [20, 20, 250]], dtype=np.uint8)
    stacks_b = np.array([[0, 0, 0, 0, 0], [1, 1, 1, 1, 1]], dtype=np.int32)

    comparison = LUTMerger.compare_luts_by_recipe(rgb_a, stacks_a, rgb_b, stacks_b)
    assert comparison["stats"]["matched_recipe_count"] == 2
    assert comparison["stats"]["max_delta_e00"] > 10.0

    merged_rgb, merged_stacks, stats = LUTMerger.merge_luts(
        [
            (rgb_a, stacks_a, "8-Color"),
            (np.array([[251, 21, 20], [20, 20, 250]], dtype=np.uint8), stacks_b, "4-Color"),
        ],
        dedup_threshold=3.0,
    )[:3]
    assert stats["similar_removed"] == 1
    assert merged_rgb.shape == (3, 3)
    assert merged_stacks.shape[0] == 3


def test_frozen_extractor_assets_dir_resolves_via_resource_path(tmp_path: Path) -> None:
    internal = tmp_path / "bundle_internal"
    (internal / "assets").mkdir(parents=True)
    readonly_cwd = tmp_path / "readonly_cwd"
    readonly_cwd.mkdir()
    session_dir = tmp_path / "session_pages"
    session_dir.mkdir()

    repo_root = str(Path(__file__).resolve().parents[1])
    script = """
import json, os, sys
import numpy as np
repo_root, internal, cwd, session_dir = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
sys.path.insert(0, repo_root)
os.chdir(cwd)
sys.frozen = True
sys._MEIPASS = internal
from api.routers.extractor import _get_assets_dir
from config import LUTMetadata
from core.extractor import manual_fix_cell
from core.resource_paths import resource_path
from utils.lut_manager import LUTManager

page_path = os.path.join(session_dir, "temp_8c_page_1.json")
rgb = np.zeros((32, 3), dtype=np.uint8)
stacks = np.zeros((32, 5), dtype=np.int32)
LUTManager.save_keyed_json(page_path, rgb, stacks, LUTMetadata(color_mode="BW"))
preview, status = manual_fix_cell(color_input="#112233", lut_path=page_path, row_index=0)
mirrored = os.path.join(internal, "assets", "temp_8c_page_1.json")
mirrored_rgb, _, _ = LUTManager.load_lut_with_metadata(mirrored)
print(json.dumps({
    "router_assets": _get_assets_dir(),
    "core_assets": str(resource_path("assets")),
    "preview_ok": preview is not None,
    "status": status,
    "mirrored_first": mirrored_rgb[0].tolist(),
    "cwd_assets_exists": os.path.exists(os.path.join(cwd, "assets")),
}))
"""
    proc = subprocess.run(
        [sys.executable, "-c", script, repo_root, str(internal), str(readonly_cwd), str(session_dir)],
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    expected = str((internal / "assets").resolve())
    assert data["router_assets"] == expected
    assert data["core_assets"] == expected
    assert data["preview_ok"] is True
    assert data["mirrored_first"] == [0x11, 0x22, 0x33]
    assert data["cwd_assets_exists"] is False
