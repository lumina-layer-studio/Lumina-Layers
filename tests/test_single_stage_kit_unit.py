"""Single-stage kit and calibration generation routes, stage matrices and the
material solver cache status routes.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from api.app import create_app
from api.dependencies import get_file_registry
from api.file_registry import FileRegistry
from config import PaletteEntry
from core.single_stage import SingleStageKitResult, generate_single_stage_kit
from core.single_stage.kit import SingleStageSpec, _build_stage_matrix, _build_stage_scene
from tests.structured_error_assertions import assert_internal_error

from helpers_single_stage import (
    _RegisterPathFailingRegistry,
    _SecondPathFailingRegistry,
    _client_with_state,
    _minimal_solver_stage_a_bytes,
)


def test_material_solver_cache_list_hides_storage_error_detail(
    monkeypatch,
) -> None:
    client, _, _ = _client_with_state()
    private_path = "/Users/min/private/material-cache/index.json"

    def _fail_list_cached_entries():
        raise OSError(f"cannot read {private_path}: permission denied")

    monkeypatch.setattr(
        "api.routers.single_stage.list_cached_entries",
        _fail_list_cached_entries,
    )

    response = client.get("/api/extractor/material-solver-caches")

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert private_path in response.text
    assert "permission denied" in response.text


def test_material_solver_cache_list_hides_cache_file_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client, _, _ = _client_with_state()
    private_cache_path = tmp_path / "material-cache" / "solver-cache.npz"
    private_cache_path.parent.mkdir()
    private_cache_path.write_bytes(b"cache bytes")
    monkeypatch.setattr(
        "api.routers.single_stage.list_cached_entries",
        lambda: [
            {
                "cache_id": "stub_hash",
                "canonical_materials": [
                    {"directory_name": "BrandA/pla-basic"},
                    {"directory_name": "BrandB/pla-red"},
                ],
                "layer_count": 8,
                "layer_height_mm": 0.04,
                "substrate": "white",
                "grid_resolution": 64,
                "total_combinations": 256,
                "valid_cell_count": 200,
                "total_cell_count": 4096,
                "mean_delta_e": 1.5,
                "max_delta_e": 4.0,
                "build_time_seconds": 1.0,
                "cache_file_size_bytes": private_cache_path.stat().st_size,
                "cache_file_path": str(private_cache_path),
            }
        ],
    )

    response = client.get("/api/extractor/material-solver-caches")

    assert response.status_code == 200
    body = response.json()
    assert body["entries"][0]["palette_hash"] == "stub_hash"
    assert body["entries"][0]["cache_file_size_bytes"] == private_cache_path.stat().st_size
    assert "cache_file_path" not in body["entries"][0]
    assert str(private_cache_path) not in response.text


def test_material_solver_cache_status_rejects_malformed_local_material(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "BrandA" / "pla-bad"
    material_dir.mkdir(parents=True)
    (material_dir / "material.json").write_text(
        json.dumps(
            {
                "brand": "BrandA",
                "material_name": "Bad Stage A",
                "stage_a_params_file": "stage_A_parameters.json",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (material_dir / "stage_A_parameters.json").write_text(
        json.dumps(
            {
                "parameters": {
                    "channels": [{"color_name": "Bad Stage A"}],
                    "substrates": [{"substrate_id": "white", "C0": [1.0, 1.0, 1.0]}],
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("core.material_lut_synthesis.MATERIALS_DIR", str(materials_root))
    client, _, _ = _client_with_state()

    response = client.post(
        "/api/extractor/material-solver-cache/status",
        data={
            "material_directory_names": json.dumps(["BrandA/pla-bad"]),
            "layer_count": "5",
            "layer_height_mm": "0.1",
            "substrate": "white",
        },
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "cannot be used by the material solver" in detail
    assert "parameters.channels[0].E" in detail
    assert str(tmp_path) not in str(detail)


@pytest.mark.parametrize(
    ("stage_a_params_file", "unsafe_fragment"),
    [
        ("/Users/min/private/stage_A_parameters.json", "/Users/min/private"),
        (r"C:\Users\min\private\stage_A_parameters.json", r"C:\Users\min"),
        ("C:/Users/min/private/stage_A_parameters.json", "C:/Users/min"),
        (r"\\server\share\stage_A_parameters.json", r"\\server\share"),
        ("../stage_A_parameters.json", "../stage_A_parameters.json"),
        ("missing_stage_A_parameters.json", "missing_stage_A_parameters.json"),
    ],
)
def test_material_solver_cache_status_redacts_invalid_stage_a_params_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stage_a_params_file: str,
    unsafe_fragment: str,
) -> None:
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "BrandA" / "pla-bad"
    material_dir.mkdir(parents=True)
    (material_dir / "material.json").write_text(
        json.dumps(
            {
                "brand": "BrandA",
                "material_name": "Bad Stage A",
                "stage_a_params_file": stage_a_params_file,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("core.material_lut_synthesis.MATERIALS_DIR", str(materials_root))
    client, _, _ = _client_with_state()

    response = client.post(
        "/api/extractor/material-solver-cache/status",
        data={
            "material_directory_names": json.dumps(["BrandA/pla-bad"]),
            "layer_count": "5",
            "layer_height_mm": "0.1",
            "substrate": "white",
        },
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "cannot be used by the material solver" in detail
    assert (
        "stage_a_params_file must reference an existing file inside the material directory"
        in detail
    )
    assert stage_a_params_file not in str(detail)
    assert unsafe_fragment not in response.text
    assert str(tmp_path) not in response.text


def test_material_solver_cache_status_accepts_relative_stage_a_params_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "BrandA" / "pla-basic"
    material_dir.mkdir(parents=True)
    (material_dir / "material.json").write_text(
        json.dumps(
            {
                "brand": "BrandA",
                "material_name": "PLA Basic",
                "stage_a_params_file": "stage_A_parameters.json",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (material_dir / "stage_A_parameters.json").write_bytes(
        _minimal_solver_stage_a_bytes("PLA Basic"),
    )
    monkeypatch.setattr("core.material_lut_synthesis.MATERIALS_DIR", str(materials_root))
    client, _, _ = _client_with_state()

    response = client.post(
        "/api/extractor/material-solver-cache/status",
        data={
            "material_directory_names": json.dumps(["BrandA/pla-basic"]),
            "layer_count": "5",
            "layer_height_mm": "0.1",
            "substrate": "white",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["cached"] is False
    assert str(tmp_path) not in response.text


class _RegisterBytesFailingRegistry(FileRegistry):
    """Registry stub that fails after path registrations succeed."""

    def __init__(self) -> None:
        super().__init__()
        self.path_file_ids: list[str] = []

    def register_path(self, *args: object, **kwargs: object) -> str:
        file_id = super().register_path(*args, **kwargs)
        self.path_file_ids.append(file_id)
        return file_id

    def register_bytes(self, *args: object, **kwargs: object) -> str:
        raise RuntimeError("registry byte storage unavailable")


def test_generate_single_stage_kit_route(monkeypatch, tmp_path: Path) -> None:
    client, _, _ = _client_with_state()
    kit_path = tmp_path / "kit.zip"
    manifest_path = tmp_path / "manifest.json"
    kit_path.write_bytes(b"zip")
    manifest_path.write_text("{}", encoding="utf-8")
    captured: dict[str, object] = {}

    def _fake_generate_single_stage_kit(*args, **kwargs):
        captured.update(kwargs)
        return SingleStageKitResult(
            zip_path=str(kit_path),
            manifest_path=str(manifest_path),
            preview_image=Image.new("RGB", (32, 32), (255, 255, 255)),
            jobs=[],
            message="ok",
        )

    monkeypatch.setattr(
        "api.routers.calibration.generate_single_stage_kit",
        _fake_generate_single_stage_kit,
    )

    response = client.post(
        "/api/calibration/generate-single-stage-kit",
        json={
            "palette": [
                {
                    "color": "White",
                    "material": "PLA Basic",
                    "hex_color": "#FFFFFF",
                    "color_name": "White",
                }
            ],
            "substrate_id": "white",
            "substrate_display_name": "White",
            "material_default": "PLA Basic",
            "layer_height_mm": 0.1,
            "printer_id": "bambu-p1s",
            "slicer": "OrcaSlicer",
            "nozzle_size": "0.2",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["kit_download_url"].startswith("/api/files/")
    assert body["manifest_url"].startswith("/api/files/")
    assert body["preview_url"].startswith("/api/files/")
    assert body["jobs"] == []
    assert captured["layer_height_mm"] == 0.1
    assert captured["printer_id"] == "bambu-p1s"
    assert captured["slicer"] == "OrcaSlicer"
    assert captured["nozzle_size"] == "0.2"


def test_generate_single_stage_kit_hides_core_error_detail(
    monkeypatch,
) -> None:
    client, _, _ = _client_with_state()
    private_path = "/Users/min/private/single-stage-kit.zip"

    def _fail_generate_single_stage_kit(*args, **kwargs):
        raise RuntimeError(f"permission denied while writing {private_path}")

    monkeypatch.setattr(
        "api.routers.calibration.generate_single_stage_kit",
        _fail_generate_single_stage_kit,
    )

    response = client.post(
        "/api/calibration/generate-single-stage-kit",
        json={
            "palette": [
                {
                    "color": "White",
                    "material": "PLA Basic",
                    "hex_color": "#FFFFFF",
                    "color_name": "White",
                }
            ],
        },
    )

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["code"] == "calibration_core_operation_failed"
    assert "permission denied" in response.text
    assert private_path in response.text


def test_generate_single_stage_kit_cleans_zip_when_first_registration_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    app = create_app()
    registry = _RegisterPathFailingRegistry()
    app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(app, raise_server_exceptions=False)
    kit_path = tmp_path / "kit.zip"
    manifest_path = tmp_path / "manifest.json"
    kit_path.write_bytes(b"zip")
    manifest_path.write_text("{}", encoding="utf-8")

    def _fake_generate_single_stage_kit(*args, **kwargs):
        return SingleStageKitResult(
            zip_path=str(kit_path),
            manifest_path=str(manifest_path),
            preview_image=Image.new("RGB", (32, 32), (255, 255, 255)),
            jobs=[],
            message="ok",
        )

    monkeypatch.setattr(
        "api.routers.calibration.generate_single_stage_kit",
        _fake_generate_single_stage_kit,
    )

    response = client.post(
        "/api/calibration/generate-single-stage-kit",
        json={
            "palette": [
                {
                    "color": "White",
                    "material": "PLA Basic",
                    "hex_color": "#FFFFFF",
                    "color_name": "White",
                }
            ],
        },
    )

    assert response.status_code == 500
    assert registry.paths == [str(kit_path)]
    assert not kit_path.exists()
    assert not manifest_path.exists()


def test_generate_single_stage_kit_cleans_manifest_when_second_registration_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    app = create_app()
    registry = _SecondPathFailingRegistry()
    app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(app, raise_server_exceptions=False)
    kit_path = tmp_path / "kit.zip"
    manifest_path = tmp_path / "manifest.json"
    kit_path.write_bytes(b"zip")
    manifest_path.write_text("{}", encoding="utf-8")

    def _fake_generate_single_stage_kit(*args, **kwargs):
        return SingleStageKitResult(
            zip_path=str(kit_path),
            manifest_path=str(manifest_path),
            preview_image=Image.new("RGB", (32, 32), (255, 255, 255)),
            jobs=[],
            message="ok",
        )

    monkeypatch.setattr(
        "api.routers.calibration.generate_single_stage_kit",
        _fake_generate_single_stage_kit,
    )

    response = client.post(
        "/api/calibration/generate-single-stage-kit",
        json={
            "palette": [
                {
                    "color": "White",
                    "material": "PLA Basic",
                    "hex_color": "#FFFFFF",
                    "color_name": "White",
                }
            ],
        },
    )

    assert response.status_code == 500
    assert registry.first_file_id is not None
    assert registry.get_entry(registry.first_file_id) is None
    assert registry.resolve(registry.first_file_id) is None
    assert not kit_path.exists()
    assert not manifest_path.exists()


def test_generate_single_stage_kit_preserves_paths_when_preview_registration_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    app = create_app()
    registry = _RegisterBytesFailingRegistry()
    app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(app, raise_server_exceptions=False)
    kit_path = tmp_path / "kit.zip"
    manifest_path = tmp_path / "manifest.json"
    kit_path.write_bytes(b"zip")
    manifest_path.write_text("{}", encoding="utf-8")

    def _fake_generate_single_stage_kit(*args, **kwargs):
        return SingleStageKitResult(
            zip_path=str(kit_path),
            manifest_path=str(manifest_path),
            preview_image=Image.new("RGB", (32, 32), (255, 255, 255)),
            jobs=[],
            message="ok",
        )

    monkeypatch.setattr(
        "api.routers.calibration.generate_single_stage_kit",
        _fake_generate_single_stage_kit,
    )

    response = client.post(
        "/api/calibration/generate-single-stage-kit",
        json={
            "palette": [
                {
                    "color": "White",
                    "material": "PLA Basic",
                    "hex_color": "#FFFFFF",
                    "color_name": "White",
                }
            ],
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["kit_download_url"].startswith("/api/files/")
    assert body["manifest_url"].startswith("/api/files/")
    assert body["preview_url"] is None
    assert len(registry.path_file_ids) == 2
    kit_id, manifest_id = registry.path_file_ids
    assert body["kit_download_url"].endswith(kit_id)
    assert body["manifest_url"].endswith(manifest_id)
    assert registry.get_entry(kit_id) is not None
    assert registry.get_entry(manifest_id) is not None
    resolved_kit = registry.resolve(kit_id)
    resolved_manifest = registry.resolve(manifest_id)
    assert resolved_kit is not None
    assert resolved_manifest is not None
    assert resolved_kit[0] == str(kit_path)
    assert resolved_manifest[0] == str(manifest_path)
    assert client.get(body["kit_download_url"]).status_code == 200
    assert client.get(body["manifest_url"]).status_code == 200
    assert kit_path.exists()
    assert manifest_path.exists()


def test_calibration_generate_preserves_download_when_preview_registration_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    app = create_app()
    registry = _RegisterBytesFailingRegistry()
    app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(app, raise_server_exceptions=False)
    board_path = tmp_path / "board.3mf"
    board_path.write_bytes(b"3mf")

    monkeypatch.setattr(
        "api.routers.calibration.generate_calibration_board",
        lambda **kwargs: (
            str(board_path),
            Image.new("RGB", (8, 8), (255, 255, 255)),
            "ok",
        ),
    )

    response = client.post(
        "/api/calibration/generate",
        json={
            "color_mode": "4-Color (RYBW)",
            "block_size": 5,
            "gap": 0.84,
            "backing": "White",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["download_url"].startswith("/api/files/")
    assert body["preview_url"] is None
    assert body["layer_urls"] is None
    assert len(registry.path_file_ids) == 1
    download_id = registry.path_file_ids[0]
    assert body["download_url"].endswith(download_id)
    assert registry.get_entry(download_id) is not None
    resolved_download = registry.resolve(download_id)
    assert resolved_download is not None
    assert resolved_download[0] == str(board_path)
    assert client.get(body["download_url"]).status_code == 200
    assert board_path.exists()


def test_calibration_generate_registers_stateless_outputs_with_ttl(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, _, registry = _client_with_state()
    clock = {"now": 10_000.0}
    board_path = tmp_path / "board.3mf"
    board_path.write_bytes(b"3mf")

    monkeypatch.setattr("api.file_registry.time.time", lambda: clock["now"])
    monkeypatch.setattr(
        "api.routers.calibration.generate_calibration_board",
        lambda **kwargs: (
            str(board_path),
            Image.new("RGB", (8, 8), (255, 255, 255)),
            "ok",
        ),
    )

    response = client.post(
        "/api/calibration/generate",
        json={
            "color_mode": "4-Color (RYBW)",
            "block_size": 5,
            "gap": 0.84,
            "backing": "White",
        },
    )

    assert response.status_code == 200
    body = response.json()
    download_id = body["download_url"].rsplit("/", 1)[-1]
    preview_id = body["preview_url"].rsplit("/", 1)[-1]

    download_entry = registry.get_entry(download_id)
    preview_entry = registry.get_entry(preview_id)
    assert download_entry is not None
    assert preview_entry is not None
    assert download_entry["ttl_seconds"] == 8 * 60 * 60
    assert preview_entry["ttl_seconds"] == 8 * 60 * 60

    clock["now"] += (8 * 60 * 60) + 1
    removed = registry.cleanup_expired()

    assert removed == 2
    assert registry.resolve(download_id) is None
    assert registry.resolve(preview_id) is None
    assert not board_path.exists()


def test_calibration_generate_uses_unique_registry_session_ids_per_request(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, _, registry = _client_with_state()
    first_board_path = tmp_path / "board-1.3mf"
    second_board_path = tmp_path / "board-2.3mf"
    first_board_path.write_bytes(b"3mf-1")
    second_board_path.write_bytes(b"3mf-2")
    call_count = {"count": 0}

    def _fake_generate_calibration_board(**kwargs):
        call_count["count"] += 1
        path = first_board_path if call_count["count"] == 1 else second_board_path
        return str(path), Image.new("RGB", (8, 8), (255, 255, 255)), "ok"

    monkeypatch.setattr(
        "api.routers.calibration.generate_calibration_board",
        _fake_generate_calibration_board,
    )

    payload = {
        "color_mode": "4-Color (RYBW)",
        "block_size": 5,
        "gap": 0.84,
        "backing": "White",
    }
    response_one = client.post("/api/calibration/generate", json=payload)
    response_two = client.post("/api/calibration/generate", json=payload)

    assert response_one.status_code == 200
    assert response_two.status_code == 200

    download_id_one = response_one.json()["download_url"].rsplit("/", 1)[-1]
    download_id_two = response_two.json()["download_url"].rsplit("/", 1)[-1]
    entry_one = registry.get_entry(download_id_one)
    entry_two = registry.get_entry(download_id_two)
    assert entry_one is not None
    assert entry_two is not None
    assert entry_one["session_id"] != entry_two["session_id"]


def test_generate_single_stage_kit_route_registers_ttl_files(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, _, registry = _client_with_state()
    clock = {"now": 20_000.0}
    kit_path = tmp_path / "kit.zip"
    manifest_path = tmp_path / "manifest.json"
    kit_path.write_bytes(b"zip")
    manifest_path.write_text("{}", encoding="utf-8")

    monkeypatch.setattr("api.file_registry.time.time", lambda: clock["now"])

    def _fake_generate_single_stage_kit(*args, **kwargs):
        return SingleStageKitResult(
            zip_path=str(kit_path),
            manifest_path=str(manifest_path),
            preview_image=Image.new("RGB", (32, 32), (255, 255, 255)),
            jobs=[],
            message="ok",
        )

    monkeypatch.setattr(
        "api.routers.calibration.generate_single_stage_kit",
        _fake_generate_single_stage_kit,
    )

    response = client.post(
        "/api/calibration/generate-single-stage-kit",
        json={
            "palette": [
                {
                    "color": "White",
                    "material": "PLA Basic",
                    "hex_color": "#FFFFFF",
                    "color_name": "White",
                }
            ],
            "substrate_id": "white",
            "substrate_display_name": "White",
            "material_default": "PLA Basic",
            "layer_height_mm": 0.1,
        },
    )

    assert response.status_code == 200
    body = response.json()

    file_ids = [
        body["kit_download_url"].rsplit("/", 1)[-1],
        body["manifest_url"].rsplit("/", 1)[-1],
        body["preview_url"].rsplit("/", 1)[-1],
    ]
    entries = [registry.get_entry(file_id) for file_id in file_ids]
    assert all(entry is not None for entry in entries)
    assert all(entry["ttl_seconds"] == 8 * 60 * 60 for entry in entries)

    clock["now"] += (8 * 60 * 60) + 1
    removed = registry.cleanup_expired()

    assert removed == 3
    assert all(registry.resolve(file_id) is None for file_id in file_ids)
    assert not kit_path.exists()
    assert not manifest_path.exists()


def test_build_stage_matrix_creates_flat_face_down_board() -> None:
    spec = SingleStageSpec(
        grid_cols=2,
        grid_rows=1,
        block_mm=2.0,
        gap_mm=0.0,
        margin_mm=0.0,
        pixel_mm=1.0,
        layer_height_mm=0.5,
        base_mm=1.0,
        max_step_layers=2,
        step_layers=(0, 2),
        shrink_xy_mm=0.0,
    )

    voxel = _build_stage_matrix(spec)

    assert voxel.shape == (4, 2, 4)
    assert np.all(np.isin(voxel, [0, 1]))
    assert np.all(voxel[-1] == 0)
    assert int(np.count_nonzero(voxel[:, 0, 0] == 1)) == 0
    assert int(np.count_nonzero(voxel[:, 0, 3] == 1)) == 2


def test_build_stage_scene_applies_face_down_mirror_compensation() -> None:
    spec = SingleStageSpec(
        grid_cols=2,
        grid_rows=1,
        block_mm=2.0,
        gap_mm=0.0,
        margin_mm=0.0,
        pixel_mm=1.0,
        layer_height_mm=0.5,
        base_mm=1.0,
        max_step_layers=1,
        step_layers=(1, 0),
        shrink_xy_mm=0.0,
    )
    entry = PaletteEntry(
        color="Red",
        material="PLA Basic",
        hex_color="#FF0000",
        color_name="Red",
    )

    scene, preview = _build_stage_scene(
        entry,
        "white",
        "White",
        (255, 255, 255),
        spec,
    )

    step_bounds = scene.geometry["Step - Red"].bounds
    assert step_bounds[0][0] == 2.0
    assert step_bounds[1][0] == 4.0
    assert preview.getpixel((0, 0)) == (255, 0, 0)
    assert preview.getpixel((3, 0)) == (255, 255, 255)


def test_build_stage_scene_preserves_step_material_name_for_slicer_metadata() -> None:
    spec = SingleStageSpec(
        grid_cols=1,
        grid_rows=1,
        block_mm=2.0,
        gap_mm=0.0,
        margin_mm=0.0,
        pixel_mm=1.0,
        layer_height_mm=0.5,
        base_mm=1.0,
        max_step_layers=1,
        step_layers=(1,),
        shrink_xy_mm=0.0,
    )
    entry = PaletteEntry(
        color="Sample",
        material="PETG Basic",
        hex_color="#808080",
        color_name="Sample",
    )

    scene, _ = _build_stage_scene(
        entry,
        "white",
        "White",
        (255, 255, 255),
        spec,
    )

    assert scene.geometry["Step - Sample"].metadata["bambu_material_name"] == "PETG Basic"
    assert "bambu_material_name" not in scene.geometry["Base - White"].metadata


def test_generate_single_stage_kit_overrides_layer_height_in_manifest_spec(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("core.single_stage.kit.MODELS_DIR", str(tmp_path))
    monkeypatch.setattr("core.single_stage.kit.TEMP_DIR", str(tmp_path))
    monkeypatch.setattr(
        "core.single_stage.kit.export_scene_with_bambu_metadata",
        lambda scene, output_path, **kwargs: Path(output_path).write_bytes(b"3mf"),
    )
    monkeypatch.setattr(
        "core.single_stage.kit._resolve_colorchecker_bundle",
        lambda: (None, None),
    )

    result = generate_single_stage_kit(
        palette=[
            PaletteEntry(
                color="Red",
                material="PLA Basic",
                hex_color="#FF0000",
                color_name="Red",
            )
        ],
        layer_height_mm=0.1,
    )

    manifest = json.loads(Path(result.manifest_path).read_text(encoding="utf-8"))
    assert manifest["spec"]["layer_height_mm"] == 0.1


def test_generate_single_stage_kit_packages_one_shared_3mf(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("core.single_stage.kit.MODELS_DIR", str(tmp_path))
    monkeypatch.setattr("core.single_stage.kit.TEMP_DIR", str(tmp_path))
    monkeypatch.setattr(
        "core.single_stage.kit.export_scene_with_bambu_metadata",
        lambda scene, output_path, **kwargs: Path(output_path).write_bytes(b"3mf"),
    )
    monkeypatch.setattr(
        "core.single_stage.kit._resolve_colorchecker_bundle",
        lambda: (None, None),
    )

    result = generate_single_stage_kit(
        palette=[
            PaletteEntry(
                color="White",
                material="PLA Basic",
                hex_color="#FFFFFF",
                color_name="White",
            ),
            PaletteEntry(
                color="Red",
                material="PLA Basic",
                hex_color="#FF0000",
                color_name="Red",
            ),
            PaletteEntry(
                color="Blue",
                material="PLA Basic",
                hex_color="#0000FF",
                color_name="Blue",
            ),
        ],
        substrate_id="white",
        substrate_display_name="White",
    )

    with zipfile.ZipFile(result.zip_path, "r") as archive:
        names = archive.namelist()

    manifest = json.loads(Path(result.manifest_path).read_text(encoding="utf-8"))
    model_entries = [name for name in names if name.endswith(".3mf")]
    template_entries = [
        name
        for name in names
        if name.startswith("dataset_template/")
        and name.endswith("PUT_PHOTOS_AND_LABELME_JSON_HERE.txt")
    ]

    assert len(model_entries) == 1
    assert template_entries == [
        "dataset_template/white/Sample/PUT_PHOTOS_AND_LABELME_JSON_HERE.txt"
    ]
    assert manifest["shared_model_filename"] == model_entries[0]
    assert manifest["jobs"] == []
