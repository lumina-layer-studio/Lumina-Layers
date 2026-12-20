"""Pytest global configuration for test stability and smoke tagging."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from hypothesis import HealthCheck, settings

@pytest.fixture(scope="module")
def calibration_artifacts(tmp_path_factory):
    """Supply on-disk writer outputs to routing tests, including Hypothesis examples."""
    from zipfile import ZipFile

    root = tmp_path_factory.mktemp("calibration")
    paths = {suffix: str(root / f"board.{suffix}") for suffix in ("zip", "3mf")}
    for path in paths.values():
        with ZipFile(path, "w"):
            pass
    return paths


SMOKE_TEST_FILES = {
    "test_api_app_unit.py",
    "test_api_errors_unit.py",
    "test_converter_puzzle_unit.py",
    "test_converter_structure_contract_unit.py",
    "test_structured_logging_unit.py",
    "test_heightmap_upload_unit.py",
    "test_converter_preview_unit.py",
    "test_puzzle_3mf_unit.py",
}

REPO_ROOT = Path(__file__).resolve().parents[1]
REFERENCE_ROOT = REPO_ROOT / "reference" / "ChromaPrint3D"
SVG_DIAGNOSIS_ROOT = REPO_ROOT / "artifacts" / "svg_diagnosis"

REFERENCE_ASSET_TESTS = {
    "test_native_reference_compatibility_unit.py": {
        "test_native_colordb_infers_rybwgk_variant_from_palette_contents",
    },
}

SVG_DIAGNOSIS_ASSET_TESTS = {
    "test_fill_eq_stroke_default_matches_b2_no_stroke_bounds",
    "test_fill_eq_stroke_legacy_mode_matches_b2_baseline_bounds",
}


@pytest.fixture(autouse=True)
def _isolate_local_library_root(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prevent tests from writing into the host user's real library directory."""
    lib_base = tmp_path_factory.mktemp("lumina_test_library")
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_base / "v1"))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_DIR", str(lib_base / "cache"))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_ROOT", str(lib_base / "cache"))


@pytest.fixture(autouse=True)
def _finish_preview_jobs_before_capture_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Keep actual preview tasks within the test that owns their resources."""
    async_glb = sys.modules.get("api.routers.converter.async_glb")
    if async_glb is None:
        yield
        return
    mesh_cache = async_glb.RecentPreviewMesh()
    monkeypatch.setattr(async_glb, "_RECENT_MESH", mesh_cache)
    try:
        with ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="test-glb-build",
        ) as executor:
            monkeypatch.setattr(async_glb, "_GLB_EXECUTOR", executor)
            yield
    finally:
        mesh_cache.clear()


def pytest_configure(config: pytest.Config) -> None:
    """Register deterministic Hypothesis defaults for CI and local runs."""
    settings.register_profile(
        "lumina",
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow],
    )
    settings.load_profile("lumina")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark smoke tests, and mark external-asset tests as integration (skipped when absent)."""
    smoke_marker = pytest.mark.smoke
    for item in items:
        filename = Path(str(item.fspath)).name
        if filename in SMOKE_TEST_FILES:
            item.add_marker(smoke_marker)
        asset_root = None
        if filename in REFERENCE_ASSET_TESTS and item.name in REFERENCE_ASSET_TESTS[filename]:
            asset_root = REFERENCE_ROOT
        if filename == "test_vector_engine_stroke_unit.py" and item.name in SVG_DIAGNOSIS_ASSET_TESTS:
            asset_root = SVG_DIAGNOSIS_ROOT
        if asset_root is not None:
            item.add_marker(pytest.mark.integration)
            if not asset_root.exists():
                item.add_marker(pytest.mark.skip(reason=f"requires external test asset: {asset_root}"))
