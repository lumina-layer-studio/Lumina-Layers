"""Installed lumina-svg-core wheel includes and executes the compensation extension."""

import importlib.metadata
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_installed_wheel_ships_compensation_extension_and_licenses():
    files = {str(entry).replace("\\", "/") for entry in (importlib.metadata.files("lumina-svg-core") or ())}
    assert any(
        Path(name).name.startswith("_lumina_svg_compensation")
        and name.endswith((".pyd", ".so"))
        for name in files
    )
    assert "lumina_svg_core/THIRD_PARTY_NOTICES.md" in files
    for license_name in (
        "Clipper2.txt",
        "FreeType-Project.txt",
        "LunaSVG.txt",
        "PlutoVG.txt",
        "stb.txt",
        "pybind11.txt",
        "ChromaPrint3D.txt",
    ):
        assert f"lumina_svg_core/THIRD_PARTY_LICENSES/{license_name}" in files


def test_installed_wheel_exercises_real_compensation():
    from lumina_svg_core._lumina_svg_compensation import find_holes_mm

    shell = np.array([[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]])
    hole = np.array([[4.8, 4.8], [4.8, 5.2], [5.2, 5.2], [5.2, 4.8]])
    patches, coverage = find_holes_mm([shell, hole], 0.5, 0.0)
    assert len(patches) == len(coverage) == 1
    assert patches[0][0].dtype == np.float64
    assert not coverage[0][1]


def test_cli_exercises_compensation_before_server_start():
    completed = subprocess.run(
        [sys.executable, str(ROOT / "api_server.py"), "--svg-hole-compensation-self-test"],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["status"] == "ok"
    assert result["filled_holes"] == 1
    assert result["input_regions"] == 2
    assert result["output_regions"] == 3
    assert result["added_area_mm2"] == pytest.approx(0.16)
