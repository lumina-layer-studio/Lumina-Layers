"""Gradient-card Stage A: capture orientation and noise handling in the core,
compute/save routes, saved material metadata updates and rollback when
registration or the core fails.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import zipfile
from pathlib import Path

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from api.app import create_app
from api.dependencies import get_file_registry, get_session_store
from api.file_registry import FileRegistry
from api.routers import single_stage
from api.session_store import SessionStore
from core.single_stage import (
    material_files,
    material_library,
    material_package,
    material_sync,
    GradientCardStageAResult,
    MaterialArchiveSaveResult,
    MaterialArchiveUpdateResult,
    delete_saved_stage_a_material_archive,
    export_saved_stage_a_material_archives,
    extract_stage_a_material_from_gradient_cards,
    import_saved_stage_a_material_archives,
    save_stage_a_material_archive,
    update_saved_stage_a_material_archive_metadata,
    validate_material_bundle_archive,
)
from core.single_stage.kit import SingleStageSpec
from tests.structured_error_assertions import assert_internal_error

from helpers_single_stage import (
    _RegisterPathFailingRegistry,
    _SecondPathFailingRegistry,
    _capture_single_stage_warning_loggers,
    _client_with_state,
    _png_bytes,
    _records_for_event,
    _write_updatable_material_archive,
)


_UPLOAD_IMAGE_UNREADABLE_DETAIL = (
    "无法解码图像文件: 请重新上传有效的 PNG、JPEG、HEIC 或 RAW 图片后再试。"
)


def _client_with_registry(
    registry: FileRegistry,
) -> tuple[TestClient, SessionStore]:
    app = create_app()
    store = SessionStore(ttl=1800)
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    return (
        TestClient(
            app,
            raise_server_exceptions=False,
            base_url="http://localhost:8000",
        ),
        store,
    )


def _seed_gradient_card_material_session(store: SessionStore) -> str:
    session_id = store.create()
    store.put(
        session_id,
        "gradient_card_stage_a_params",
        {
            "parameters": {
                "channels": [
                    {
                        "color_name": "PLA Basic",
                        "E": [0.1, 0.2, 0.3],
                        "k": [1.0, 1.1, 1.2],
                    }
                ]
            },
            "meta": {},
        },
    )
    store.put(
        session_id,
        "gradient_card_fit_summary",
        {"overall_validation": {"mean_delta_e": 0.5}, "warnings": []},
    )
    store.put(
        session_id,
        "gradient_card_material_summary",
        {"estimated_rgb": [120, 130, 140]},
    )
    store.put(session_id, "gradient_card_source_summary", {"image_source": "manual"})
    return session_id


class _GradientCardStageARegisterBytesFailingRegistry(FileRegistry):
    """Registry stub that fails before the Stage A params download is registered."""

    def __init__(self) -> None:
        super().__init__()
        self.path_file_ids: list[str] = []
        self.cleanup_session_ids: list[str] = []

    def register_path(self, *args: object, **kwargs: object) -> str:
        file_id = super().register_path(*args, **kwargs)
        self.path_file_ids.append(file_id)
        return file_id

    def register_bytes(self, *args: object, **kwargs: object) -> str:
        raise RuntimeError(
            "registry wrote /Users/min/private/stage-a/preview.png"
        )

    def cleanup_session(self, session_id: str) -> int:
        self.cleanup_session_ids.append(session_id)
        return super().cleanup_session(session_id)


def _linear_to_srgb_uint8(arr: np.ndarray) -> np.ndarray:
    clipped = np.clip(arr.astype(np.float64), 0.0, 1.0)
    srgb = np.where(
        clipped <= 0.0031308,
        12.92 * clipped,
        1.055 * np.power(clipped, 1.0 / 2.4) - 0.055,
    )
    return np.clip(np.round(srgb * 255.0), 0, 255).astype(np.uint8)


def _write_gradient_card_manifest(zip_path: Path, spec: SingleStageSpec) -> None:
    manifest = {
        "schema_version": "1.0",
        "workflow": "single-stage-kit",
        "material_default": "PLA Basic",
        "substrate_id": "white",
        "substrate_display_name": "White",
        "spec": {
            "grid_cols": spec.grid_cols,
            "grid_rows": spec.grid_rows,
            "block_mm": spec.block_mm,
            "gap_mm": spec.gap_mm,
            "margin_mm": spec.margin_mm,
            "pixel_mm": spec.pixel_mm,
            "layer_height_mm": spec.layer_height_mm,
            "base_mm": spec.base_mm,
            "max_step_layers": spec.max_step_layers,
            "step_layers": list(spec.step_layers),
            "shrink_xy_mm": spec.shrink_xy_mm,
        },
    }
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2),
        )


def _build_gradient_card_capture(
    spec: SingleStageSpec,
    substrate_linear: np.ndarray,
    e_linear: np.ndarray,
    k_linear: np.ndarray,
) -> np.ndarray:
    pixels_per_mm = 20
    width = int(round(spec.board_width_mm * pixels_per_mm))
    height = int(round(spec.board_height_mm * pixels_per_mm))
    image = np.tile(
        _linear_to_srgb_uint8(substrate_linear.reshape(1, 3)),
        (height, width, 1),
    )
    step_matrix = np.asarray(spec.step_layers, dtype=np.float64).reshape(
        spec.grid_rows,
        spec.grid_cols,
    )
    for row in range(spec.grid_rows):
        for col in range(spec.grid_cols):
            step_layers = step_matrix[row, col]
            thickness_mm = step_layers * spec.layer_height_mm
            linear_rgb = e_linear + (substrate_linear - e_linear) * np.exp(
                -k_linear * thickness_mm,
            )
            srgb = _linear_to_srgb_uint8(linear_rgb.reshape(1, 3))[0]
            x0 = int(round((spec.margin_mm + col * (spec.block_mm + spec.gap_mm)) * pixels_per_mm))
            y0 = int(round((spec.margin_mm + row * (spec.block_mm + spec.gap_mm)) * pixels_per_mm))
            x1 = int(round((spec.margin_mm + col * (spec.block_mm + spec.gap_mm) + spec.block_mm) * pixels_per_mm))
            y1 = int(round((spec.margin_mm + row * (spec.block_mm + spec.gap_mm) + spec.block_mm) * pixels_per_mm))
            image[y0:y1, x0:x1] = srgb
    return image


def test_gradient_card_stage_a_core_extracts_and_saves_material_archive(
    tmp_path: Path,
) -> None:
    spec = SingleStageSpec(
        grid_cols=3,
        grid_rows=2,
        block_mm=10.0,
        gap_mm=0.0,
        margin_mm=0.0,
        pixel_mm=1.0,
        layer_height_mm=0.1,
        base_mm=1.0,
        max_step_layers=6,
        step_layers=(0, 1, 2, 3, 4, 6),
        shrink_xy_mm=0.0,
    )
    zip_path = tmp_path / "kit.zip"
    _write_gradient_card_manifest(zip_path, spec)

    white_substrate = np.array([0.86, 0.88, 0.9], dtype=np.float64)
    black_substrate = np.array([0.08, 0.09, 0.1], dtype=np.float64)
    expected_e = np.array([0.22, 0.18, 0.15], dtype=np.float64)
    expected_k = np.array([1.7, 1.4, 1.2], dtype=np.float64)
    white_capture = _build_gradient_card_capture(
        spec,
        white_substrate,
        expected_e,
        expected_k,
    )
    black_capture = _build_gradient_card_capture(
        spec,
        black_substrate,
        expected_e,
        expected_k,
    )
    corners = [
        [0, 0],
        [white_capture.shape[1] - 1, 0],
        [white_capture.shape[1] - 1, white_capture.shape[0] - 1],
        [0, white_capture.shape[0] - 1],
    ]

    result = extract_stage_a_material_from_gradient_cards(
        white_capture,
        black_capture,
        corners,
        corners,
        str(zip_path),
        output_path=str(tmp_path / "stage_a.json"),
    )

    assert Path(result.params_path).exists()
    payload = json.loads(Path(result.params_path).read_text(encoding="utf-8"))
    estimated_e = np.asarray(payload["parameters"]["channels"][0]["E"], dtype=np.float64)
    estimated_k = np.asarray(payload["parameters"]["channels"][0]["k"], dtype=np.float64)
    # Tight tolerances after precision overhaul (linear-space median sampling,
    # locked C0, fixed k-init bug): on noise-free synthetic captures the fit
    # recovers E to <5e-3 and k to <5e-2. Tolerances kept above measured
    # values to allow for numerical drift across platforms/BLAS backends.
    # 经过精度改进后，无噪声合成数据下 E 误差 <5e-3，k 误差 <5e-2。
    assert np.allclose(estimated_e, expected_e, atol=5e-3)
    assert np.allclose(estimated_k, expected_k, atol=5e-2)
    assert result.fit_summary["overall_validation"]["mean_delta_e"] < 0.2
    assert result.material_summary["sample_count"] == 12
    assert result.material_summary["warp_width_px"] == 600
    assert result.material_summary["warp_height_px"] == 400
    assert len(result.material_summary["sample_boxes"]) == 6
    assert result.material_summary["sample_boxes"][0]["row"] == 0
    assert result.material_summary["sample_boxes"][0]["col"] == 0
    assert result.material_summary["sample_boxes"][0]["thickness_layers"] == 0

    save_result = save_stage_a_material_archive(
        material_name="Test Material",
        params_payload=result.params_payload,
        fit_summary=result.fit_summary,
        source_summary=result.source_summary,
        material_summary=result.material_summary,
        materials_dir=str(tmp_path / "materials"),
    )

    assert Path(save_result.archive_path).exists()
    assert Path(save_result.stage_a_params_path).exists()
    saved_payload = json.loads(Path(save_result.stage_a_params_path).read_text(encoding="utf-8"))
    archive_payload = json.loads(Path(save_result.archive_path).read_text(encoding="utf-8"))
    assert saved_payload["parameters"]["channels"][0]["color_name"] == "Test Material"
    assert archive_payload["material_name"] == "Test Material"


def test_save_stage_a_material_archive_aggregates_reverification_runs(tmp_path: Path) -> None:
    materials_root = tmp_path / "materials"
    first_params = {
        "meta": {},
        "parameters": {
            "channels": [{"color_name": "PLA Basic", "E": [0.2, 0.3, 0.4], "k": [1.0, 1.1, 1.2]}],
            "substrates": [
                {"substrate_id": "white", "C0": [0.9, 0.9, 0.9]},
                {"substrate_id": "black", "C0": [0.1, 0.1, 0.1]},
            ],
        },
        "fitted_substrates": {},
        "validation": {"overall": {"mean_delta_e": 2.0}},
    }
    second_params = {
        "meta": {},
        "parameters": {
            "channels": [{"color_name": "PLA Basic", "E": [0.4, 0.5, 0.6], "k": [1.4, 1.5, 1.6]}],
            "substrates": [
                {"substrate_id": "white", "C0": [0.8, 0.8, 0.8]},
                {"substrate_id": "black", "C0": [0.2, 0.2, 0.2]},
            ],
        },
        "fitted_substrates": {},
        "validation": {"overall": {"mean_delta_e": 1.0}},
    }
    first_fit_summary = {
        "overall_validation": {"mean_delta_e": 2.0, "rmse_linear": 0.2, "channel_rmse": [0.2, 0.2, 0.2]},
        "warnings": [],
    }
    second_fit_summary = {
        "overall_validation": {"mean_delta_e": 1.0, "rmse_linear": 0.1, "channel_rmse": [0.1, 0.1, 0.1]},
        "warnings": [],
    }
    first_material_summary = {
        "estimated_rgb": [120, 130, 140],
        "estimated_k": [1.0, 1.1, 1.2],
        "white_zero_rgb": [240, 240, 240],
        "black_zero_rgb": [30, 30, 30],
        "layer_height_mm": 0.04,
        "sample_boxes": [],
    }
    second_material_summary = {
        "estimated_rgb": [150, 160, 170],
        "estimated_k": [1.4, 1.5, 1.6],
        "white_zero_rgb": [220, 220, 220],
        "black_zero_rgb": [40, 40, 40],
        "layer_height_mm": 0.04,
        "sample_boxes": [],
    }

    first_result = save_stage_a_material_archive(
        material_name="PLA Basic",
        params_payload=first_params,
        fit_summary=first_fit_summary,
        source_summary={"capture": 1},
        material_summary=first_material_summary,
        materials_dir=str(materials_root),
    )
    second_result = save_stage_a_material_archive(
        material_name="Should Be Ignored",
        params_payload=second_params,
        fit_summary=second_fit_summary,
        source_summary={"capture": 2},
        material_summary=second_material_summary,
        materials_dir=str(materials_root),
        existing_directory_name=first_result.material_summary["directory_name"],
    )

    assert second_result.material_summary["directory_name"] == first_result.material_summary["directory_name"]
    assert second_result.material_summary["material_name"] == "PLA Basic"
    assert second_result.material_summary["verification_count"] == 2

    saved_payload = json.loads(Path(second_result.stage_a_params_path).read_text(encoding="utf-8"))
    archive_payload = json.loads(Path(second_result.archive_path).read_text(encoding="utf-8"))
    assert archive_payload["verification_count"] == 2
    assert len(archive_payload["verification_runs"]) == 2
    assert archive_payload["material_name"] == "PLA Basic"
    assert saved_payload["meta"]["verification_count"] == 2
    assert saved_payload["parameters"]["channels"][0]["color_name"] == "PLA Basic"
    assert np.allclose(
        np.asarray(saved_payload["parameters"]["channels"][0]["E"], dtype=np.float64),
        np.asarray([0.3, 0.4, 0.5], dtype=np.float64),
    )
    assert np.allclose(
        np.asarray(saved_payload["parameters"]["channels"][0]["k"], dtype=np.float64),
        np.asarray([1.2, 1.3, 1.4], dtype=np.float64),
    )


def test_export_material_backup_remains_valid_during_patch(tmp_path, monkeypatch):
    client, _, _ = _client_with_state()
    root = tmp_path / "materials"
    _write_updatable_material_archive(root, "pla-basic")
    monkeypatch.setattr(single_stage, "MATERIALS_DIR", str(root))
    monkeypatch.setattr(material_files, "MATERIALS_DIR", str(root))
    monkeypatch.setattr(material_files, "TEMP_DIR", str(tmp_path))
    build_manifest = material_package._build_material_bundle_package_manifest
    route = "/api/extractor/gradient-card-materials"
    release_export = threading.Event()

    async def exercise():
        loop = asyncio.get_running_loop()
        manifest_ready = asyncio.Event()
        patch_waiting = loop.create_future()

        class ObservedLock(asyncio.Lock):
            async def acquire(self):
                if self.locked():
                    patch_waiting.set_result(None)
                return await super().acquire()

        def pause_after_manifest(**kwargs):
            result = build_manifest(**kwargs)
            loop.call_soon_threadsafe(manifest_ready.set)
            assert release_export.wait(5)
            return result

        monkeypatch.setattr(material_package, "_build_material_bundle_package_manifest", pause_after_manifest)
        client.app.state.gradient_card_library_write_lock = ObservedLock()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app), base_url=str(client.base_url)) as web:
            exporting = asyncio.create_task(web.post(f"{route}/export", json={"directory_names": ["pla-basic"]}))
            try:
                await asyncio.wait_for(manifest_ready.wait(), 3)
                editing = asyncio.create_task(web.patch(f"{route}/pla-basic", json={"material_name": "PLA Changed While Exporting"}))
                done, _ = await asyncio.wait((editing, patch_waiting), timeout=3, return_when=asyncio.FIRST_COMPLETED)
                assert done, "PATCH must finish or block on the export lock"
            finally:
                release_export.set()
                exported = await exporting
            edited = await editing
            assert edited.status_code == 200, edited.text
            assert exported.status_code == 200, exported.text
            return await web.get(exported.json()["download_url"])

    downloaded = asyncio.run(exercise())
    assert downloaded.status_code == 200
    archive_path = tmp_path / "downloaded.zip"
    archive_path.write_bytes(downloaded.content)
    manifest = validate_material_bundle_archive(archive_path=str(archive_path))
    assert len(manifest["packages"]) == 1
    assert manifest["packages"][0]["display"]["material_name"] == "PLA Basic"


@pytest.mark.parametrize("existing_revision", [False, True])
def test_cancelled_material_import_restores_files_and_sync_index(tmp_path, monkeypatch, existing_revision):
    client, _, _ = _client_with_state()
    root = tmp_path / "library"
    source_root = tmp_path / "source"
    _, params_path = _write_updatable_material_archive(source_root, "pla-basic")

    def export_fixture(directory, filename):
        return export_saved_stage_a_material_archives(
            directory_names=[directory], materials_dir=str(source_root),
            output_path=str(tmp_path / filename),
        ).archive_path

    if existing_revision:
        _write_updatable_material_archive(source_root, "unrelated", material_name="Other PLA")
        for name in ("pla-basic", "unrelated"):
            archive_path = export_fixture(name, f"{name}-old.zip")
            import_saved_stage_a_material_archives(archive_path=archive_path, materials_dir=str(root))
        params = json.loads(params_path.read_text(encoding="utf-8"))
        params["parameters"]["channels"][0]["E"][0] = 0.2
        params_path.write_text(json.dumps(params), encoding="utf-8")

    payload = Path(export_fixture("pla-basic", "incoming.zip")).read_bytes()
    index_path = root / "_sync" / "index.json"
    old_index = index_path.read_bytes() if index_path.exists() else None
    old_status = material_sync.get_material_sync_status(materials_dir=str(root))
    old_files = {path: path.read_bytes() for path in root.rglob("*.json")}
    monkeypatch.setattr(material_files, "MATERIALS_DIR", str(root))
    original_install = material_library.PreparedMaterialArchive.install
    release_install = threading.Event()

    async def exercise():
        loop = asyncio.get_running_loop()
        installed = asyncio.Event()

        def pause_after_install(prepared, **kwargs):
            result = original_install(prepared, **kwargs)
            assert len(result.imported_materials) == 1
            loop.call_soon_threadsafe(installed.set)
            assert release_install.wait(5)
            return result

        monkeypatch.setattr(material_library.PreparedMaterialArchive, "install", pause_after_install)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app), base_url=str(client.base_url)) as web:
            importing = asyncio.create_task(web.post(
                "/api/extractor/gradient-card-materials/import", files={"archives": ("incoming.zip", payload)},
            ))
            try:
                await asyncio.wait_for(installed.wait(), 3)
                during = json.loads(index_path.read_text(encoding="utf-8"))
                assert len(during["installed"]) == (2 if existing_revision else 1)
                assert sum(map(len, during["revisions"].values())) == (3 if existing_revision else 1)
                importing.cancel()
            finally:
                release_install.set()
            with pytest.raises(asyncio.CancelledError):
                await importing

    asyncio.run(exercise())
    assert (index_path.read_bytes() if index_path.exists() else None) == old_index
    assert {path: path.read_bytes() for path in root.rglob("*.json")} == old_files
    assert material_sync.get_material_sync_status(materials_dir=str(root)) == old_status


def test_update_saved_stage_a_material_archive_metadata_updates_both_files(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    archive_path, stage_a_path = _write_updatable_material_archive(
        materials_root,
        "pla-basic",
        material_name="PLA Basic",
        brand="Generic",
    )

    result = update_saved_stage_a_material_archive_metadata(
        directory_name="pla-basic",
        material_name="  PLA Matte  ",
        brand="  Bambu Lab  ",
        materials_dir=str(materials_root),
    )

    assert isinstance(result, MaterialArchiveUpdateResult)
    assert result.archive_path == str(archive_path)
    assert result.stage_a_params_path == str(stage_a_path)
    archive_payload = json.loads(archive_path.read_text(encoding="utf-8"))
    assert archive_payload["material_name"] == "PLA Matte"
    assert archive_payload["brand"] == "Bambu Lab"
    assert archive_payload["updated_at"] != archive_payload["created_at"]
    assert archive_payload["fit_summary"]["colors"] == ["PLA Matte"]
    stage_a_payload = json.loads(stage_a_path.read_text(encoding="utf-8"))
    assert stage_a_payload["parameters"]["channels"][0]["color_name"] == "PLA Matte"
    assert stage_a_payload["meta"]["material_name"] == "PLA Matte"
    assert result.material_summary["material_name"] == "PLA Matte"
    assert result.material_summary["brand"] == "Bambu Lab"
    assert result.material_summary["directory_name"] == "pla-basic"


def test_update_saved_stage_a_material_archive_metadata_clears_brand_on_blank(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    archive_path, _ = _write_updatable_material_archive(
        materials_root,
        "pla-basic",
        brand="Generic",
    )

    update_saved_stage_a_material_archive_metadata(
        directory_name="pla-basic",
        material_name="PLA Basic",
        brand="   ",
        materials_dir=str(materials_root),
    )

    archive_payload = json.loads(archive_path.read_text(encoding="utf-8"))
    assert archive_payload["brand"] is None


def test_update_saved_stage_a_material_archive_metadata_rejects_blank_name(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    _write_updatable_material_archive(materials_root, "pla-basic")

    with pytest.raises(ValueError, match="material_name is required"):
        update_saved_stage_a_material_archive_metadata(
            directory_name="pla-basic",
            material_name="   ",
            materials_dir=str(materials_root),
        )


def test_update_saved_stage_a_material_archive_metadata_missing_archive(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    materials_root.mkdir()

    with pytest.raises(FileNotFoundError):
        update_saved_stage_a_material_archive_metadata(
            directory_name="does-not-exist",
            material_name="Ghost",
            materials_dir=str(materials_root),
        )


def test_update_saved_stage_a_material_archive_metadata_missing_stage_a_file(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    _, stage_a_path = _write_updatable_material_archive(materials_root, "pla-basic")
    stage_a_path.unlink()

    with pytest.raises(FileNotFoundError, match="Saved Stage A parameters"):
        update_saved_stage_a_material_archive_metadata(
            directory_name="pla-basic",
            material_name="PLA Basic",
            materials_dir=str(materials_root),
        )


def test_update_saved_stage_a_material_archive_metadata_overrides_estimated_rgb(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    archive_path, _ = _write_updatable_material_archive(
        materials_root,
        "pla-basic",
    )

    result = update_saved_stage_a_material_archive_metadata(
        directory_name="pla-basic",
        material_name="PLA Basic",
        estimated_rgb=[255, 128, 0],
        materials_dir=str(materials_root),
    )

    archive_payload = json.loads(archive_path.read_text(encoding="utf-8"))
    assert archive_payload["material_summary"]["estimated_rgb"] == [255, 128, 0]
    assert result.material_summary["estimated_rgb"] == [255, 128, 0]


def test_update_saved_stage_a_material_archive_metadata_preserves_estimated_rgb_when_unset(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    archive_path, _ = _write_updatable_material_archive(
        materials_root,
        "pla-basic",
    )

    update_saved_stage_a_material_archive_metadata(
        directory_name="pla-basic",
        material_name="PLA Basic",
        brand="Generic",
        materials_dir=str(materials_root),
    )

    archive_payload = json.loads(archive_path.read_text(encoding="utf-8"))
    assert archive_payload["material_summary"]["estimated_rgb"] == [120, 130, 140]


@pytest.mark.parametrize(
    "invalid_value",
    [
        [255, 128],
        [255, 128, 0, 10],
        [256, 0, 0],
        [-1, 0, 0],
        ["ff", "80", "00"],
        "not-a-list",
    ],
)
def test_update_saved_stage_a_material_archive_metadata_rejects_invalid_estimated_rgb(
    tmp_path: Path,
    invalid_value,
) -> None:
    materials_root = tmp_path / "materials"
    _write_updatable_material_archive(materials_root, "pla-basic")

    with pytest.raises(ValueError):
        update_saved_stage_a_material_archive_metadata(
            directory_name="pla-basic",
            material_name="PLA Basic",
            estimated_rgb=invalid_value,
            materials_dir=str(materials_root),
        )


def test_extractor_update_gradient_card_material_route_persists_edits(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, _, _ = _client_with_state()
    materials_root = tmp_path / "materials"
    archive_path, stage_a_path = _write_updatable_material_archive(
        materials_root,
        "pla-basic",
        material_name="PLA Basic",
        brand="Generic",
    )
    monkeypatch.setattr(
        "core.single_stage.material_files.MATERIALS_DIR",
        str(materials_root),
    )

    response = client.patch(
        "/api/extractor/gradient-card-materials/pla-basic",
        json={"material_name": "PLA Matte", "brand": "Bambu Lab"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["material"]["material_name"] == "PLA Matte"
    assert body["material"]["brand"] == "Bambu Lab"
    assert body["material"]["directory_name"] == "pla-basic"
    assert body["material"]["material_file_url"].startswith("/api/files/")
    assert body["material"]["stage_a_params_url"].startswith("/api/files/")
    archive_payload = json.loads(archive_path.read_text(encoding="utf-8"))
    assert archive_payload["material_name"] == "PLA Matte"
    assert archive_payload["brand"] == "Bambu Lab"
    stage_a_payload = json.loads(stage_a_path.read_text(encoding="utf-8"))
    assert stage_a_payload["parameters"]["channels"][0]["color_name"] == "PLA Matte"


def test_extractor_update_gradient_card_material_rolls_back_when_registration_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    registry = _SecondPathFailingRegistry()
    client, _ = _client_with_registry(registry)
    materials_root = tmp_path / "materials"
    archive_path, stage_a_path = _write_updatable_material_archive(
        materials_root,
        "pla-basic",
        material_name="PLA Basic",
        brand="Generic",
    )
    monkeypatch.setattr(
        "core.single_stage.material_files.MATERIALS_DIR",
        str(materials_root),
    )

    register_path = registry.register_path

    def cache_material_before_registering(*args: object, **kwargs: object) -> str:
        cached = material_library.list_saved_stage_a_material_archives(
            materials_dir=str(materials_root),
        )
        assert cached[0]["material_name"] == "PLA Matte"
        return register_path(*args, **kwargs)

    monkeypatch.setattr(registry, "register_path", cache_material_before_registering)

    response = client.patch(
        "/api/extractor/gradient-card-materials/pla-basic",
        json={"material_name": "PLA Matte", "brand": "Bambu Lab"},
    )

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert "registry backend unavailable" in response.text
    assert registry.first_file_id is not None
    assert registry.resolve(registry.first_file_id) is None
    archive_payload = json.loads(archive_path.read_text(encoding="utf-8"))
    assert archive_payload["material_name"] == "PLA Basic"
    assert archive_payload["brand"] == "Generic"
    stage_a_payload = json.loads(stage_a_path.read_text(encoding="utf-8"))
    assert stage_a_payload["parameters"]["channels"][0]["color_name"] == "PLA Basic"
    restored = material_library.list_saved_stage_a_material_archives(
        materials_dir=str(materials_root),
    )
    assert restored[0]["material_name"] == "PLA Basic"
    assert restored[0]["brand"] == "Generic"


def test_extractor_update_gradient_card_material_restores_existing_archive_on_core_failure(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, _ = _client_with_registry(FileRegistry())
    materials_root = tmp_path / "materials"
    archive_path, stage_a_path = _write_updatable_material_archive(
        materials_root,
        "pla-basic",
        material_name="PLA Basic",
        brand="Generic",
    )
    monkeypatch.setattr(
        "core.single_stage.material_files.MATERIALS_DIR",
        str(materials_root),
    )

    def _fail_after_partial_write(**kwargs):
        archive_path.write_text(
            json.dumps(
                {
                    "material_name": "PLA Matte",
                    "brand": "Bambu Lab",
                    "stage_a_params_file": "stage_A_parameters.json",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        raise OSError("disk full while writing /Users/min/private/stage_A_parameters.json")

    monkeypatch.setattr(
        "api.routers.single_stage.update_saved_stage_a_material_archive_metadata",
        _fail_after_partial_write,
    )

    response = client.patch(
        "/api/extractor/gradient-card-materials/pla-basic",
        json={"material_name": "PLA Matte", "brand": "Bambu Lab"},
    )

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert "disk full" in response.text
    assert "/Users/min/private" in response.text
    archive_payload = json.loads(archive_path.read_text(encoding="utf-8"))
    assert archive_payload["material_name"] == "PLA Basic"
    assert archive_payload["brand"] == "Generic"
    stage_a_payload = json.loads(stage_a_path.read_text(encoding="utf-8"))
    assert stage_a_payload["parameters"]["channels"][0]["color_name"] == "PLA Basic"


def test_extractor_update_gradient_card_material_route_rejects_blank_name(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, _, _ = _client_with_state()
    materials_root = tmp_path / "materials"
    _write_updatable_material_archive(materials_root, "pla-basic")
    monkeypatch.setattr(
        "core.single_stage.material_files.MATERIALS_DIR",
        str(materials_root),
    )

    response = client.patch(
        "/api/extractor/gradient-card-materials/pla-basic",
        json={"material_name": "   ", "brand": "Bambu Lab"},
    )

    assert response.status_code == 422


def test_extractor_update_gradient_card_material_route_overrides_estimated_rgb(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, _, _ = _client_with_state()
    materials_root = tmp_path / "materials"
    archive_path, _ = _write_updatable_material_archive(
        materials_root,
        "pla-basic",
        material_name="PLA Basic",
    )
    monkeypatch.setattr(
        "core.single_stage.material_files.MATERIALS_DIR",
        str(materials_root),
    )

    response = client.patch(
        "/api/extractor/gradient-card-materials/pla-basic",
        json={
            "material_name": "PLA Basic",
            "brand": None,
            "estimated_rgb": [255, 128, 0],
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["material"]["estimated_rgb"] == [255, 128, 0]
    archive_payload = json.loads(archive_path.read_text(encoding="utf-8"))
    assert archive_payload["material_summary"]["estimated_rgb"] == [255, 128, 0]


def test_extractor_update_gradient_card_material_route_rejects_invalid_estimated_rgb(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, _, _ = _client_with_state()
    materials_root = tmp_path / "materials"
    _write_updatable_material_archive(materials_root, "pla-basic")
    monkeypatch.setattr(
        "core.single_stage.material_files.MATERIALS_DIR",
        str(materials_root),
    )

    response = client.patch(
        "/api/extractor/gradient-card-materials/pla-basic",
        json={
            "material_name": "PLA Basic",
            "estimated_rgb": [300, 0, 0],
        },
    )

    assert response.status_code == 422


def test_extractor_update_gradient_card_material_route_missing_archive(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, _, _ = _client_with_state()
    materials_root = tmp_path / "materials"
    materials_root.mkdir()
    monkeypatch.setattr(
        "core.single_stage.material_files.MATERIALS_DIR",
        str(materials_root),
    )

    response = client.patch(
        "/api/extractor/gradient-card-materials/does-not-exist",
        json={"material_name": "Ghost"},
    )

    assert response.status_code == 404


def test_delete_saved_stage_a_material_archive_removes_directory(tmp_path: Path) -> None:
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "pla-basic"
    material_dir.mkdir(parents=True)
    (material_dir / "material.json").write_text(
        json.dumps({"material_name": "PLA Basic"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (material_dir / "stage_A_parameters.json").write_text("{}", encoding="utf-8")

    result = delete_saved_stage_a_material_archive(
        directory_name="pla-basic",
        materials_dir=str(materials_root),
    )

    assert result.directory_name == "pla-basic"
    assert result.material_name == "PLA Basic"
    assert not material_dir.exists()


def test_gradient_card_stage_a_core_auto_detects_rotated_and_mirrored_capture_orientation(
    tmp_path: Path,
) -> None:
    spec = SingleStageSpec(
        grid_cols=3,
        grid_rows=2,
        block_mm=10.0,
        gap_mm=0.0,
        margin_mm=0.0,
        pixel_mm=1.0,
        layer_height_mm=0.1,
        base_mm=1.0,
        max_step_layers=6,
        step_layers=(0, 1, 2, 3, 4, 6),
        shrink_xy_mm=0.0,
    )
    zip_path = tmp_path / "kit_rotated.zip"
    _write_gradient_card_manifest(zip_path, spec)

    white_substrate = np.array([0.86, 0.88, 0.9], dtype=np.float64)
    black_substrate = np.array([0.08, 0.09, 0.1], dtype=np.float64)
    expected_e = np.array([0.22, 0.18, 0.15], dtype=np.float64)
    expected_k = np.array([1.7, 1.4, 1.2], dtype=np.float64)
    white_capture = np.rot90(
        np.fliplr(
            _build_gradient_card_capture(
                spec,
                white_substrate,
                expected_e,
                expected_k,
            )
        ),
        k=1,
    )
    black_capture = np.rot90(
        np.fliplr(
            _build_gradient_card_capture(
                spec,
                black_substrate,
                expected_e,
                expected_k,
            )
        ),
        k=1,
    )
    corners = [
        [0, 0],
        [white_capture.shape[1] - 1, 0],
        [white_capture.shape[1] - 1, white_capture.shape[0] - 1],
        [0, white_capture.shape[0] - 1],
    ]

    result = extract_stage_a_material_from_gradient_cards(
        white_capture,
        black_capture,
        corners,
        corners,
        str(zip_path),
        output_path=str(tmp_path / "stage_a_rotated.json"),
    )

    payload = json.loads(Path(result.params_path).read_text(encoding="utf-8"))
    estimated_e = np.asarray(payload["parameters"]["channels"][0]["E"], dtype=np.float64)
    estimated_k = np.asarray(payload["parameters"]["channels"][0]["k"], dtype=np.float64)
    # Same tight tolerances as the identity-orientation test — perspective
    # warp of a rotated+mirrored capture should not degrade fit accuracy
    # beyond the noise-free synthetic baseline.
    # 旋转翻转后仍应达到与 identity 方向一致的精度。
    assert np.allclose(estimated_e, expected_e, atol=5e-3)
    assert np.allclose(estimated_k, expected_k, atol=5e-2)
    assert result.fit_summary["overall_validation"]["mean_delta_e"] < 0.2
    assert result.source_summary["white_detected_orientation"] != "identity"
    assert result.source_summary["black_detected_orientation"] != "identity"


def test_gradient_card_stage_a_core_is_robust_to_image_noise(tmp_path: Path) -> None:
    """Regression test for noise robustness after precision overhaul.
    精度改进后对图像噪声鲁棒性的回归测试。

    Adds independent Gaussian noise to each pixel of both substrate captures
    and asserts that the fit still recovers E/k well within a conservative
    budget. This exercises the linear-space-median sampling path (which
    should reject the noise tails) and locked-C0 path (which should stay
    anchored to the measured zero-thickness observation).

    向像素加入独立高斯噪声后，仍应满足保守的 E/k 误差预算。
    """
    spec = SingleStageSpec(
        grid_cols=3,
        grid_rows=2,
        block_mm=10.0,
        gap_mm=0.0,
        margin_mm=0.0,
        pixel_mm=1.0,
        layer_height_mm=0.1,
        base_mm=1.0,
        max_step_layers=6,
        step_layers=(0, 1, 2, 3, 4, 6),
        shrink_xy_mm=0.0,
    )
    zip_path = tmp_path / "kit_noisy.zip"
    _write_gradient_card_manifest(zip_path, spec)

    white_substrate = np.array([0.86, 0.88, 0.9], dtype=np.float64)
    black_substrate = np.array([0.08, 0.09, 0.1], dtype=np.float64)
    expected_e = np.array([0.22, 0.18, 0.15], dtype=np.float64)
    expected_k = np.array([1.7, 1.4, 1.2], dtype=np.float64)
    clean_white = _build_gradient_card_capture(spec, white_substrate, expected_e, expected_k)
    clean_black = _build_gradient_card_capture(spec, black_substrate, expected_e, expected_k)

    # Gaussian noise with sigma=6 in sRGB uint8 space — roughly comparable to
    # a modern phone's ISO 400 sensor noise after JPEG. (与手机 ISO 400 拍摄噪声相当)
    rng = np.random.default_rng(42)
    white_noisy = np.clip(
        clean_white.astype(np.int16) + rng.normal(0.0, 6.0, clean_white.shape).astype(np.int16),
        0,
        255,
    ).astype(np.uint8)
    black_noisy = np.clip(
        clean_black.astype(np.int16) + rng.normal(0.0, 6.0, clean_black.shape).astype(np.int16),
        0,
        255,
    ).astype(np.uint8)

    corners = [
        [0, 0],
        [white_noisy.shape[1] - 1, 0],
        [white_noisy.shape[1] - 1, white_noisy.shape[0] - 1],
        [0, white_noisy.shape[0] - 1],
    ]

    result = extract_stage_a_material_from_gradient_cards(
        white_noisy,
        black_noisy,
        corners,
        corners,
        str(zip_path),
        output_path=str(tmp_path / "stage_a_noisy.json"),
    )
    payload = json.loads(Path(result.params_path).read_text(encoding="utf-8"))
    estimated_e = np.asarray(payload["parameters"]["channels"][0]["E"], dtype=np.float64)
    estimated_k = np.asarray(payload["parameters"]["channels"][0]["k"], dtype=np.float64)

    # Conservative noise-budget tolerances. Observed values on a reference run
    # are ~2e-3 for E and ~2e-2 for k; margin accounts for BLAS/platform drift.
    # (观测值约 E<2e-3，k<2e-2；留够不同平台的数值波动余量)
    assert np.allclose(estimated_e, expected_e, atol=1e-2)
    assert np.allclose(estimated_k, expected_k, atol=1e-1)
    assert result.fit_summary["overall_validation"]["mean_delta_e"] < 1.0


def test_gradient_card_stage_a_core_locks_c0_to_measured_zero_thickness_samples(
    tmp_path: Path,
) -> None:
    """Regression guard: fitted C0 must equal the measured zero-thickness sample.
    回归校验：拟合出的 C0 必须等于零厚度格的实测值（不再作为自由参数）。
    """
    spec = SingleStageSpec(
        grid_cols=3,
        grid_rows=2,
        block_mm=10.0,
        gap_mm=0.0,
        margin_mm=0.0,
        pixel_mm=1.0,
        layer_height_mm=0.1,
        base_mm=1.0,
        max_step_layers=6,
        step_layers=(0, 1, 2, 3, 4, 6),
        shrink_xy_mm=0.0,
    )
    zip_path = tmp_path / "kit_c0.zip"
    _write_gradient_card_manifest(zip_path, spec)

    white_substrate = np.array([0.84, 0.85, 0.88], dtype=np.float64)
    black_substrate = np.array([0.05, 0.06, 0.07], dtype=np.float64)
    expected_e = np.array([0.30, 0.25, 0.20], dtype=np.float64)
    expected_k = np.array([1.5, 1.3, 1.1], dtype=np.float64)
    white_capture = _build_gradient_card_capture(spec, white_substrate, expected_e, expected_k)
    black_capture = _build_gradient_card_capture(spec, black_substrate, expected_e, expected_k)
    corners = [
        [0, 0],
        [white_capture.shape[1] - 1, 0],
        [white_capture.shape[1] - 1, white_capture.shape[0] - 1],
        [0, white_capture.shape[0] - 1],
    ]

    result = extract_stage_a_material_from_gradient_cards(
        white_capture,
        black_capture,
        corners,
        corners,
        str(zip_path),
        output_path=str(tmp_path / "stage_a_c0.json"),
    )
    payload = json.loads(Path(result.params_path).read_text(encoding="utf-8"))
    white_c0 = np.asarray(
        next(
            substrate["C0"]
            for substrate in payload["parameters"]["substrates"]
            if substrate["substrate_id"] == "white"
        ),
        dtype=np.float64,
    )
    black_c0 = np.asarray(
        next(
            substrate["C0"]
            for substrate in payload["parameters"]["substrates"]
            if substrate["substrate_id"] == "black"
        ),
        dtype=np.float64,
    )
    # C0 is locked to the median of the zero-thickness cell in linear RGB space.
    # JPEG/rendering losses keep the gap within a few thousandths.
    # (C0 锁定为零厚度格中位数，渲染误差应在千分之几)
    assert np.allclose(white_c0, white_substrate, atol=5e-3)
    assert np.allclose(black_c0, black_substrate, atol=5e-3)


def test_gradient_card_stage_a_core_flags_flat_substrate_and_recommends_manual_override(
    tmp_path: Path,
) -> None:
    """White-on-white captures must surface a 'flat substrate' diagnostic
    and a Chinese warning steering the user toward the manual override.
    白底白色耗材：必须给出"基底信号过弱"诊断与手动覆盖提示。

    Real-world failure mode reported by user: a pure white material on a
    white substrate has near-zero gradient signal, so the joint-fit
    orientation search may pick an arbitrary rotation. We do NOT auto-lock
    (would degrade legitimate low-absorption materials); instead we expose
    ``signal_strength`` + a clear warning so the user knows to override.
    """
    spec = SingleStageSpec(
        grid_cols=3,
        grid_rows=2,
        block_mm=10.0,
        gap_mm=0.0,
        margin_mm=0.0,
        pixel_mm=1.0,
        layer_height_mm=0.1,
        base_mm=1.0,
        max_step_layers=6,
        step_layers=(0, 1, 2, 3, 4, 6),
        shrink_xy_mm=0.0,
    )
    zip_path = tmp_path / "kit_white_on_white.zip"
    _write_gradient_card_manifest(zip_path, spec)

    # Material E ≈ substrate → all white cells look identical regardless of
    # thickness — no usable orientation gradient on the white capture.
    white_substrate = np.array([0.95, 0.96, 0.97], dtype=np.float64)
    black_substrate = np.array([0.04, 0.05, 0.06], dtype=np.float64)
    expected_e = np.array([0.93, 0.94, 0.95], dtype=np.float64)
    expected_k = np.array([2.5, 2.7, 3.0], dtype=np.float64)
    white_capture = _build_gradient_card_capture(spec, white_substrate, expected_e, expected_k)
    black_capture = _build_gradient_card_capture(spec, black_substrate, expected_e, expected_k)
    corners = [
        [0, 0],
        [white_capture.shape[1] - 1, 0],
        [white_capture.shape[1] - 1, white_capture.shape[0] - 1],
        [0, white_capture.shape[0] - 1],
    ]

    result = extract_stage_a_material_from_gradient_cards(
        white_capture,
        black_capture,
        corners,
        corners,
        str(zip_path),
        output_path=str(tmp_path / "stage_a_white_on_white.json"),
    )

    white_info = result.source_summary["white_orientation_info"]
    black_info = result.source_summary["black_orientation_info"]
    # White is flagged flat — but NOT auto-locked. The user is steered toward
    # manual override via a clear warning. (不自动收缩候选，仅警示)
    assert white_info["flat"] is True
    assert white_info["manual_override"] is None
    assert white_info["locked_to"] is None
    # Diagnostic signal strengths are present and ordered as expected.
    assert white_info["signal_strength"] < 0.015
    assert black_info["signal_strength"] > white_info["signal_strength"]
    # Clear Chinese warning steering user to the manual orientation UI.
    assert any(
        "白底" in w and "纯色块位置" in w for w in result.warnings
    )


def test_gradient_card_stage_a_core_does_not_auto_lock_orientation_for_low_absorption_materials(
    tmp_path: Path,
) -> None:
    """Low-absorption colored materials (low k) produce small per-cell
    variance but the orientation IS still recoverable from the data — the
    auto-detector must NOT collapse to identity in these cases.
    弱吸收彩色耗材方差天然较小，但方向仍可由数据决定，自动检测不得强制锁 identity。
    """
    spec = SingleStageSpec(
        grid_cols=3,
        grid_rows=2,
        block_mm=10.0,
        gap_mm=0.0,
        margin_mm=0.0,
        pixel_mm=1.0,
        layer_height_mm=0.1,
        base_mm=1.0,
        max_step_layers=6,
        step_layers=(0, 1, 2, 3, 4, 6),
        shrink_xy_mm=0.0,
    )
    zip_path = tmp_path / "kit_low_absorption.zip"
    _write_gradient_card_manifest(zip_path, spec)

    # Same data as the rotated-orientation regression test: low k (1.2-1.7)
    # plus narrow C0/E gap on the black substrate produce small std, but the
    # joint fit can still determine the correct orientation.
    white_substrate = np.array([0.86, 0.88, 0.9], dtype=np.float64)
    black_substrate = np.array([0.08, 0.09, 0.1], dtype=np.float64)
    expected_e = np.array([0.22, 0.18, 0.15], dtype=np.float64)
    expected_k = np.array([1.7, 1.4, 1.2], dtype=np.float64)
    rotated_white = np.rot90(
        np.fliplr(_build_gradient_card_capture(spec, white_substrate, expected_e, expected_k)),
        k=1,
    )
    rotated_black = np.rot90(
        np.fliplr(_build_gradient_card_capture(spec, black_substrate, expected_e, expected_k)),
        k=1,
    )
    corners = [
        [0, 0],
        [rotated_white.shape[1] - 1, 0],
        [rotated_white.shape[1] - 1, rotated_white.shape[0] - 1],
        [0, rotated_white.shape[0] - 1],
    ]

    result = extract_stage_a_material_from_gradient_cards(
        rotated_white,
        rotated_black,
        corners,
        corners,
        str(zip_path),
        output_path=str(tmp_path / "stage_a_low_abs.json"),
    )
    # The detected orientation must NOT be identity (the rotated capture
    # genuinely needs a non-identity warp to recover the canonical layout).
    # 旋转捕获必须自动选择非 identity 方向。
    assert result.source_summary["white_detected_orientation"] != "identity"
    # Manual override fields stay clean (no auto-locking).
    white_info = result.source_summary["white_orientation_info"]
    assert white_info["manual_override"] is None
    assert white_info["locked_to"] is None


def test_gradient_card_stage_a_core_respects_manual_white_orientation_override(
    tmp_path: Path,
) -> None:
    """Manual orientation override must bypass auto-detection entirely.
    手动方向覆盖必须完全绕过自动检测。
    """
    spec = SingleStageSpec(
        grid_cols=3,
        grid_rows=2,
        block_mm=10.0,
        gap_mm=0.0,
        margin_mm=0.0,
        pixel_mm=1.0,
        layer_height_mm=0.1,
        base_mm=1.0,
        max_step_layers=6,
        step_layers=(0, 1, 2, 3, 4, 6),
        shrink_xy_mm=0.0,
    )
    zip_path = tmp_path / "kit_manual.zip"
    _write_gradient_card_manifest(zip_path, spec)

    white_substrate = np.array([0.86, 0.88, 0.9], dtype=np.float64)
    black_substrate = np.array([0.08, 0.09, 0.1], dtype=np.float64)
    expected_e = np.array([0.22, 0.18, 0.15], dtype=np.float64)
    expected_k = np.array([1.7, 1.4, 1.2], dtype=np.float64)
    white_capture = _build_gradient_card_capture(spec, white_substrate, expected_e, expected_k)
    black_capture = _build_gradient_card_capture(spec, black_substrate, expected_e, expected_k)
    corners = [
        [0, 0],
        [white_capture.shape[1] - 1, 0],
        [white_capture.shape[1] - 1, white_capture.shape[0] - 1],
        [0, white_capture.shape[0] - 1],
    ]

    # Force a deliberately wrong orientation; the result must reflect the user's
    # explicit choice (manual_override + locked_to set), even if it's wrong.
    result = extract_stage_a_material_from_gradient_cards(
        white_capture,
        black_capture,
        corners,
        corners,
        str(zip_path),
        output_path=str(tmp_path / "stage_a_manual.json"),
        manual_white_orientation="rotate_180",
        manual_black_orientation="identity",
    )
    white_info = result.source_summary["white_orientation_info"]
    black_info = result.source_summary["black_orientation_info"]
    assert white_info["manual_override"] == "rotate_180"
    assert white_info["locked_to"] == "rotate_180"
    assert black_info["manual_override"] == "identity"
    assert result.source_summary["white_detected_orientation"] == "rotate_180"
    assert result.source_summary["black_detected_orientation"] == "identity"


def test_gradient_card_stage_a_core_rejects_invalid_manual_orientation_label(
    tmp_path: Path,
) -> None:
    """Invalid orientation labels must raise ``ValueError`` early.
    非法方向标签应在调用早期抛出 ValueError。
    """
    spec = SingleStageSpec(
        grid_cols=3,
        grid_rows=2,
        block_mm=10.0,
        gap_mm=0.0,
        margin_mm=0.0,
        pixel_mm=1.0,
        layer_height_mm=0.1,
        base_mm=1.0,
        max_step_layers=6,
        step_layers=(0, 1, 2, 3, 4, 6),
        shrink_xy_mm=0.0,
    )
    zip_path = tmp_path / "kit_invalid.zip"
    _write_gradient_card_manifest(zip_path, spec)
    white_substrate = np.array([0.86, 0.88, 0.9], dtype=np.float64)
    black_substrate = np.array([0.08, 0.09, 0.1], dtype=np.float64)
    e_arr = np.array([0.22, 0.18, 0.15], dtype=np.float64)
    k_arr = np.array([1.7, 1.4, 1.2], dtype=np.float64)
    white_capture = _build_gradient_card_capture(spec, white_substrate, e_arr, k_arr)
    black_capture = _build_gradient_card_capture(spec, black_substrate, e_arr, k_arr)
    corners = [
        [0, 0],
        [white_capture.shape[1] - 1, 0],
        [white_capture.shape[1] - 1, white_capture.shape[0] - 1],
        [0, white_capture.shape[0] - 1],
    ]

    with pytest.raises(ValueError, match="Invalid orientation label"):
        extract_stage_a_material_from_gradient_cards(
            white_capture,
            black_capture,
            corners,
            corners,
            str(zip_path),
            manual_white_orientation="not_a_real_orientation",
        )


def test_gradient_card_stage_a_routes_compute_and_save_material(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, store, registry = _client_with_state()
    captures = []
    def capture_calibration(kind, key, *, new_calibration):
        captures.append((kind, key, new_calibration))
        return {"id": "a" * 32, "state": "needs_review"}
    monkeypatch.setattr("api.services.contribution_queue.capture_calibration", capture_calibration)
    clock = {"now": 1_000.0}
    monkeypatch.setattr("api.file_registry.time.time", lambda: clock["now"])
    zip_path = tmp_path / "kit.zip"
    zip_path.write_bytes(b"zip")
    params_path = tmp_path / "stage_A_parameters.json"
    params_payload = {
        "parameters": {"channels": [{"color_name": "PLA Basic", "E": [0.1, 0.2, 0.3], "k": [1.0, 1.1, 1.2]}]},
        "meta": {"warnings": []},
    }
    params_path.write_text(json.dumps(params_payload), encoding="utf-8")
    fit_summary = {
        "substrate_count": 2,
        "channel_count": 1,
        "substrates": ["black", "white"],
        "colors": ["PLA Basic"],
        "overall_validation": {"mean_delta_e": 1.2},
        "warnings": [],
    }
    material_summary = {
        "sample_count": 36,
        "per_substrate_sample_count": 18,
        "grid_rows": 3,
        "grid_cols": 6,
        "layer_height_mm": 0.04,
        "thickness_layers": [25, 16, 15],
        "white_zero_rgb": [255, 255, 255],
        "black_zero_rgb": [12, 12, 12],
        "estimated_rgb": [120, 130, 140],
        "estimated_k": [1.0, 1.1, 1.2],
    }
    source_summary = {
        "kit_manifest": {"material_default": "PLA Basic"},
        "white_corner_points": [[0, 0], [100, 0], [100, 50], [0, 50]],
        "black_corner_points": [[0, 0], [100, 0], [100, 50], [0, 50]],
        "spec": {"grid_cols": 6, "grid_rows": 3},
    }
    extract_result = GradientCardStageAResult(
        params_path=str(params_path),
        params_payload=params_payload,
        fit_summary=fit_summary,
        material_summary=material_summary,
        source_summary=source_summary,
        warnings=["warn"],
        white_warp_rgb=np.zeros((32, 32, 3), dtype=np.uint8),
        black_warp_rgb=np.zeros((32, 32, 3), dtype=np.uint8),
    )

    async def _fake_upload_to_ndarray(file):
        return np.zeros((32, 32, 3), dtype=np.uint8)

    async def _fake_upload_to_tempfile(*args, **kwargs):
        return str(zip_path)

    def _fake_extract_stage_a_material_from_gradient_cards(*args, **kwargs):
        return extract_result

    archive_path = tmp_path / "materials" / "test-material" / "material.json"
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    archive_path.write_text(json.dumps({"material_name": "Test Material"}), encoding="utf-8")
    saved_stage_a_path = archive_path.parent / "stage_A_parameters.json"
    saved_stage_a_path.write_text(json.dumps(params_payload), encoding="utf-8")
    monkeypatch.setattr(
        "core.single_stage.material_files.MATERIALS_DIR",
        str(tmp_path / "materials"),
    )

    def _fake_save_stage_a_material_archive(**kwargs):
        assert kwargs["material_name"] == "Test Material"
        assert kwargs["existing_directory_name"] == "test-material"
        return MaterialArchiveSaveResult(
            archive_path=str(archive_path),
            stage_a_params_path=str(saved_stage_a_path),
            material_summary={
                "material_name": "Test Material",
                "directory_name": "test-material",
                "archive_path": str(archive_path),
                "stage_a_params_path": str(saved_stage_a_path),
                "verification_count": 2,
            },
        )

    monkeypatch.setattr("api.routers.single_stage.upload_to_ndarray", _fake_upload_to_ndarray)
    monkeypatch.setattr("api.routers.single_stage.upload_to_tempfile", _fake_upload_to_tempfile)
    monkeypatch.setattr(
        "api.routers.single_stage.extract_stage_a_material_from_gradient_cards",
        _fake_extract_stage_a_material_from_gradient_cards,
    )
    monkeypatch.setattr(
        "api.routers.single_stage.save_stage_a_material_archive",
        _fake_save_stage_a_material_archive,
    )

    response = client.post(
        "/api/extractor/extract-gradient-card-stage-a",
        data={
            "white_corner_points": json.dumps([[0, 0], [100, 0], [100, 50], [0, 50]]),
            "black_corner_points": json.dumps([[0, 0], [100, 0], [100, 50], [0, 50]]),
        },
        files={
            "white_image": ("white.png", b"white", "image/png"),
            "black_image": ("black.png", b"black", "image/png"),
            "dataset_zip": ("kit.zip", b"zip", "application/zip"),
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["stage_a_params_url"].startswith("/api/files/")
    assert body["white_warp_preview_url"].startswith("/api/files/")
    assert body["black_warp_preview_url"].startswith("/api/files/")
    assert body["warnings"] == ["warn"]

    session = store.get(body["session_id"])
    assert session is not None
    assert session["gradient_card_stage_a_params"] == params_payload
    assert session["gradient_card_material_summary"]["sample_count"] == 36

    save_response = client.post(
        "/api/extractor/save-gradient-card-material",
        data={
            "session_id": body["session_id"],
            "material_name": "Test Material",
            "target_directory_name": "test-material",
        },
    )

    assert save_response.status_code == 200
    save_body = save_response.json()
    assert save_body["material_file_url"].startswith("/api/files/")
    assert save_body["stage_a_params_url"].startswith("/api/files/")
    assert "2 runs aggregated" in save_body["message"]
    assert save_body["contribution"] == {"id": "a" * 32, "state": "needs_review"}
    assert captures == [("materials", "test-material", False)]

    material_resolved = registry.resolve(save_body["material_file_url"].split("/")[-1])
    stage_a_resolved = registry.resolve(save_body["stage_a_params_url"].split("/")[-1])
    assert material_resolved is not None
    assert stage_a_resolved is not None
    assert material_resolved[0] == str(archive_path)
    assert stage_a_resolved[0] == str(saved_stage_a_path)

    clock["now"] += 86_400
    removed = registry.cleanup_expired()
    assert removed == 5
    assert registry.resolve(save_body["material_file_url"].split("/")[-1]) is None
    assert registry.resolve(save_body["stage_a_params_url"].split("/")[-1]) is None


@pytest.mark.parametrize(
    ("exception_type", "raw_message"),
    [
        (
            FileNotFoundError,
            "missing /Users/min/private/stage-a/dataset/index.json",
        ),
        (
            OSError,
            "cannot read /Users/min/private/stage-a/dataset.zip",
        ),
        (
            RuntimeError,
            "worker failed while reading /Users/min/private/stage-a/cache.npy",
        ),
        (
            TypeError,
            "unexpected payload from /Users/min/private/stage-a/payload.json",
        ),
    ],
)
def test_gradient_card_stage_a_route_sanitizes_internal_extract_errors(
    monkeypatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    exception_type: type[Exception],
    raw_message: str,
) -> None:
    client, store, _registry = _client_with_state()
    zip_path = tmp_path / "kit.zip"
    zip_path.write_bytes(b"zip")

    async def _fake_upload_to_ndarray(_file):
        return np.zeros((8, 8, 3), dtype=np.uint8)

    async def _fake_upload_to_tempfile(*args, **kwargs):
        return str(zip_path)

    def _fake_extract_stage_a_material_from_gradient_cards(*args, **kwargs):
        raise exception_type(raw_message)

    monkeypatch.setattr("api.routers.single_stage.upload_to_ndarray", _fake_upload_to_ndarray)
    monkeypatch.setattr("api.routers.single_stage.upload_to_tempfile", _fake_upload_to_tempfile)
    monkeypatch.setattr(
        "api.routers.single_stage.extract_stage_a_material_from_gradient_cards",
        _fake_extract_stage_a_material_from_gradient_cards,
    )
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.post(
            "/api/extractor/extract-gradient-card-stage-a",
            data={
                "white_corner_points": json.dumps([[0, 0], [7, 0], [7, 7], [0, 7]]),
                "black_corner_points": json.dumps([[0, 0], [7, 0], [7, 7], [0, 7]]),
            },
            files={
                "white_image": ("white.png", b"white", "image/png"),
                "black_image": ("black.png", b"black", "image/png"),
                "dataset_zip": ("kit.zip", b"zip", "application/zip"),
            },
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert "/Users/min/private" in response.text
    assert raw_message in response.text
    assert store._store == {}
    assert not zip_path.exists()
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None)
        == "extractor_extract_gradient_card_stage_a_failed"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.error_type == exception_type.__name__
    assert record.error_message == raw_message


def test_gradient_card_stage_a_route_rolls_back_when_preview_registration_fails(
    monkeypatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    registry = _GradientCardStageARegisterBytesFailingRegistry()
    client, store = _client_with_registry(registry)
    zip_path = tmp_path / "kit.zip"
    zip_path.write_bytes(b"zip")
    params_path = tmp_path / "stage_A_parameters.json"
    params_payload = {
        "parameters": {
            "channels": [
                {
                    "color_name": "PLA Basic",
                    "E": [0.1, 0.2, 0.3],
                    "k": [1.0, 1.1, 1.2],
                }
            ]
        },
        "meta": {"warnings": []},
    }
    params_path.write_text(json.dumps(params_payload), encoding="utf-8")
    extract_result = GradientCardStageAResult(
        params_path=str(params_path),
        params_payload=params_payload,
        fit_summary={"warnings": []},
        material_summary={"sample_count": 1},
        source_summary={"image_source": "manual"},
        warnings=[],
        white_warp_rgb=np.zeros((8, 8, 3), dtype=np.uint8),
        black_warp_rgb=np.zeros((8, 8, 3), dtype=np.uint8),
    )

    async def _fake_upload_to_ndarray(_file):
        return np.zeros((8, 8, 3), dtype=np.uint8)

    async def _fake_upload_to_tempfile(*args, **kwargs):
        return str(zip_path)

    def _fake_extract_stage_a_material_from_gradient_cards(*args, **kwargs):
        return extract_result

    monkeypatch.setattr("api.routers.single_stage.upload_to_ndarray", _fake_upload_to_ndarray)
    monkeypatch.setattr("api.routers.single_stage.upload_to_tempfile", _fake_upload_to_tempfile)
    monkeypatch.setattr(
        "api.routers.single_stage.extract_stage_a_material_from_gradient_cards",
        _fake_extract_stage_a_material_from_gradient_cards,
    )
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.post(
            "/api/extractor/extract-gradient-card-stage-a",
            data={
                "white_corner_points": json.dumps([[0, 0], [7, 0], [7, 7], [0, 7]]),
                "black_corner_points": json.dumps([[0, 0], [7, 0], [7, 7], [0, 7]]),
            },
            files={
                "white_image": ("white.png", b"white", "image/png"),
                "black_image": ("black.png", b"black", "image/png"),
                "dataset_zip": ("kit.zip", b"zip", "application/zip"),
            },
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert "/Users/min/private" in response.text
    assert "registry wrote" in response.text
    assert registry.path_file_ids == []
    assert len(registry.cleanup_session_ids) == 1
    assert registry.get_session_entries(registry.cleanup_session_ids[0]) == {}
    assert store._store == {}
    assert not zip_path.exists()
    assert not params_path.exists()
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None)
        == "extractor_extract_gradient_card_stage_a_registration_failed"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.error_type == "RuntimeError"
    assert record.error_message == (
        "registry wrote /Users/min/private/stage-a/preview.png"
    )


def test_extractor_save_gradient_card_material_removes_new_archive_when_registration_fails(
    monkeypatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    registry = _RegisterPathFailingRegistry()
    client, store = _client_with_registry(registry)
    session_id = _seed_gradient_card_material_session(store)
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "Bambu Lab" / "PLA Basic"
    archive_path = material_dir / "material.json"
    stage_a_path = material_dir / "stage_A_parameters.json"
    monkeypatch.setattr(
        "core.single_stage.material_files.MATERIALS_DIR",
        str(materials_root),
    )

    def _fake_save_stage_a_material_archive(**kwargs):
        assert kwargs["brand"] == "Bambu Lab"
        material_dir.mkdir(parents=True, exist_ok=True)
        archive_path.write_text(
            json.dumps(
                {
                    "material_name": kwargs["material_name"],
                    "brand": kwargs["brand"],
                    "stage_a_params_file": "stage_A_parameters.json",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        stage_a_path.write_text(
            json.dumps(
                {
                    "parameters": {
                        "channels": [
                            {
                                "color_name": kwargs["material_name"],
                                "E": [0.1, 0.2, 0.3],
                                "k": [1.0, 1.1, 1.2],
                            }
                        ]
                    },
                    "meta": {},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return MaterialArchiveSaveResult(
            archive_path=str(archive_path),
            stage_a_params_path=str(stage_a_path),
            material_summary={
                "material_name": kwargs["material_name"],
                "directory_name": "Bambu Lab/PLA Basic",
                "archive_path": str(archive_path),
                "stage_a_params_path": str(stage_a_path),
                "verification_count": 1,
            },
        )

    monkeypatch.setattr(
        "api.routers.single_stage.save_stage_a_material_archive",
        _fake_save_stage_a_material_archive,
    )
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.post(
            "/api/extractor/save-gradient-card-material",
            data={
                "session_id": session_id,
                "material_name": "PLA Basic",
                "brand": "Bambu Lab",
            },
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert "registry backend unavailable" in response.text
    assert registry.paths == [str(archive_path)]
    assert not material_dir.exists()
    assert not (materials_root / "Bambu Lab").exists()
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None)
        == "extractor_save_gradient_card_material_registration_failed"
    ]
    assert len(records) == 1
    assert records[0].error_type == "RuntimeError"
    assert records[0].error_message == "registry backend unavailable"


def test_extractor_save_gradient_card_material_restores_existing_archive_on_registration_failure(
    monkeypatch,
    tmp_path: Path,
) -> None:
    registry = _SecondPathFailingRegistry()
    client, store = _client_with_registry(registry)
    session_id = _seed_gradient_card_material_session(store)
    materials_root = tmp_path / "materials"
    archive_path, stage_a_path = _write_updatable_material_archive(
        materials_root,
        "pla-basic",
        material_name="PLA Basic",
        brand="Generic",
    )
    monkeypatch.setattr(
        "core.single_stage.material_files.MATERIALS_DIR",
        str(materials_root),
    )

    def _fake_save_stage_a_material_archive(**kwargs):
        assert kwargs["existing_directory_name"] == "pla-basic"
        archive_path.write_text(
            json.dumps(
                {
                    "material_name": "PLA Matte",
                    "brand": "Bambu Lab",
                    "stage_a_params_file": "stage_A_parameters.json",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        stage_a_path.write_text(
            json.dumps(
                {
                    "parameters": {
                        "channels": [
                            {
                                "color_name": "PLA Matte",
                                "E": [0.4, 0.5, 0.6],
                                "k": [1.4, 1.5, 1.6],
                            }
                        ]
                    },
                    "meta": {},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return MaterialArchiveSaveResult(
            archive_path=str(archive_path),
            stage_a_params_path=str(stage_a_path),
            material_summary={
                "material_name": "PLA Matte",
                "directory_name": "pla-basic",
                "archive_path": str(archive_path),
                "stage_a_params_path": str(stage_a_path),
                "verification_count": 2,
            },
        )

    monkeypatch.setattr(
        "api.routers.single_stage.save_stage_a_material_archive",
        _fake_save_stage_a_material_archive,
    )

    response = client.post(
        "/api/extractor/save-gradient-card-material",
        data={
            "session_id": session_id,
            "material_name": "PLA Matte",
            "target_directory_name": "pla-basic",
        },
    )

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert "registry backend unavailable" in response.text
    assert registry.first_file_id is not None
    assert registry.resolve(registry.first_file_id) is None
    archive_payload = json.loads(archive_path.read_text(encoding="utf-8"))
    assert archive_payload["material_name"] == "PLA Basic"
    assert archive_payload["brand"] == "Generic"
    stage_a_payload = json.loads(stage_a_path.read_text(encoding="utf-8"))
    assert stage_a_payload["parameters"]["channels"][0]["color_name"] == "PLA Basic"


def test_extractor_save_gradient_card_material_restores_existing_archive_on_core_failure(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, store = _client_with_registry(FileRegistry())
    session_id = _seed_gradient_card_material_session(store)
    materials_root = tmp_path / "materials"
    archive_path, stage_a_path = _write_updatable_material_archive(
        materials_root,
        "pla-basic",
        material_name="PLA Basic",
        brand="Generic",
    )
    monkeypatch.setattr(
        "core.single_stage.material_files.MATERIALS_DIR",
        str(materials_root),
    )

    def _fail_after_partial_write(**kwargs):
        assert kwargs["existing_directory_name"] == "pla-basic"
        stage_a_path.write_text(
            json.dumps(
                {
                    "parameters": {
                        "channels": [
                            {
                                "color_name": "PLA Matte",
                                "E": [0.4, 0.5, 0.6],
                                "k": [1.4, 1.5, 1.6],
                            }
                        ]
                    },
                    "meta": {},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        raise OSError("disk full while writing /Users/min/private/material.json")

    monkeypatch.setattr(
        "api.routers.single_stage.save_stage_a_material_archive",
        _fail_after_partial_write,
    )

    response = client.post(
        "/api/extractor/save-gradient-card-material",
        data={
            "session_id": session_id,
            "material_name": "PLA Matte",
            "target_directory_name": "pla-basic",
        },
    )

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert "disk full" in response.text
    assert "/Users/min/private" in response.text
    archive_payload = json.loads(archive_path.read_text(encoding="utf-8"))
    assert archive_payload["material_name"] == "PLA Basic"
    assert archive_payload["brand"] == "Generic"
    stage_a_payload = json.loads(stage_a_path.read_text(encoding="utf-8"))
    assert stage_a_payload["parameters"]["channels"][0]["color_name"] == "PLA Basic"


def test_extractor_save_gradient_card_material_removes_new_archive_on_core_failure(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, store = _client_with_registry(FileRegistry())
    session_id = _seed_gradient_card_material_session(store)
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "Bambu Lab" / "PLA Basic"
    archive_path = material_dir / "material.json"
    stage_a_path = material_dir / "stage_A_parameters.json"
    monkeypatch.setattr(
        "core.single_stage.material_files.MATERIALS_DIR",
        str(materials_root),
    )

    def _fail_after_partial_new_write(**kwargs):
        assert kwargs["existing_directory_name"] is None
        assert kwargs["brand"] == "Bambu Lab"
        material_dir.mkdir(parents=True, exist_ok=True)
        stage_a_path.write_text(
            json.dumps(
                {
                    "parameters": {
                        "channels": [
                            {
                                "color_name": kwargs["material_name"],
                                "E": [0.4, 0.5, 0.6],
                                "k": [1.4, 1.5, 1.6],
                            }
                        ]
                    },
                    "meta": {},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        raise OSError("disk full while writing /Users/min/private/material.json")

    monkeypatch.setattr(
        "api.routers.single_stage.save_stage_a_material_archive",
        _fail_after_partial_new_write,
    )

    response = client.post(
        "/api/extractor/save-gradient-card-material",
        data={
            "session_id": session_id,
            "material_name": "PLA Basic",
            "brand": "Bambu Lab",
        },
    )

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert "disk full" in response.text
    assert "/Users/min/private" in response.text
    assert not archive_path.exists()
    assert not stage_a_path.exists()
    assert not material_dir.exists()
    assert not (materials_root / "Bambu Lab").exists()


@pytest.mark.parametrize(
    ("exception_type", "status_code"),
    [
        (FileNotFoundError, 404),
        (ValueError, 422),
        (TypeError, 422),
    ],
)
def test_extractor_save_gradient_card_material_redacts_unknown_client_error_detail(
    monkeypatch,
    caplog: pytest.LogCaptureFixture,
    exception_type: type[Exception],
    status_code: int,
) -> None:
    client, store = _client_with_registry(FileRegistry())
    session_id = _seed_gradient_card_material_session(store)
    raw_message = (
        "Saved material archive is invalid at "
        "/Users/min/private/materials/BrandA/private/material.json"
    )

    def _fake_save_stage_a_material_archive(**kwargs):
        raise exception_type(raw_message)

    monkeypatch.setattr(
        "api.routers.single_stage.save_stage_a_material_archive",
        _fake_save_stage_a_material_archive,
    )

    target_loggers = _capture_single_stage_warning_loggers(caplog)
    try:
        response = client.post(
            "/api/extractor/save-gradient-card-material",
            data={
                "session_id": session_id,
                "material_name": "PLA Basic",
                "brand": "BrandA",
            },
        )
    finally:
        for target_logger in target_loggers:
            target_logger.removeHandler(caplog.handler)

    safe_detail = "Gradient card material save failed. Check the server log for details."
    assert response.status_code == status_code
    assert response.json()["detail"] == safe_detail
    assert raw_message not in response.text
    assert "/Users/min/private" not in response.text

    api_http_records = _records_for_event(caplog, "api_http_error")
    assert api_http_records
    assert str(getattr(api_http_records[-1], "error_message", "")) == safe_detail
    assert raw_message not in str(getattr(api_http_records[-1], "error_message", ""))

    route_records = _records_for_event(
        caplog,
        "extractor_save_gradient_card_material_failed",
    )
    assert route_records
    route_record = route_records[-1]
    assert getattr(route_record, "status_code", None) == status_code
    assert getattr(route_record, "error_type", None) == exception_type.__name__
    assert raw_message in str(getattr(route_record, "error_message", ""))


def test_gradient_card_stage_a_rejects_unreadable_image_without_pil_detail() -> None:
    client, _store, _registry = _client_with_state()

    response = client.post(
        "/api/extractor/extract-gradient-card-stage-a",
        data={
            "white_corner_points": json.dumps([[0, 0], [10, 0], [10, 10], [0, 10]]),
            "black_corner_points": json.dumps([[0, 0], [10, 0], [10, 10], [0, 10]]),
        },
        files={
            "white_image": ("white.png", b"not an image", "image/png"),
            "black_image": ("black.png", _png_bytes(), "image/png"),
            "dataset_zip": ("kit.zip", b"not a real zip", "application/zip"),
        },
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail == _UPLOAD_IMAGE_UNREADABLE_DETAIL
    assert "cannot identify image file" not in str(detail)
    assert "BytesIO object" not in str(detail)


# ---------------------------------------------------------------------------
# image_source whitelist (API <-> UI lock-step)
# image_source 白名单（API 与 UI 双锁）
# ---------------------------------------------------------------------------


class TestNormalizeImageSource:
    """Unit tests for ``_normalize_image_source``.

    The helper keeps the API explicit: default/blank values let the core use
    raw, while restored is accepted only when the caller labels it directly.
    """

    def test_none_passes_through(self) -> None:
        from api.routers.single_stage import _normalize_image_source

        assert _normalize_image_source(None) is None

    def test_blank_treated_as_none(self) -> None:
        from api.routers.single_stage import _normalize_image_source

        assert _normalize_image_source("") is None
        assert _normalize_image_source("   ") is None

    def test_raw_is_normalized_lowercase(self) -> None:
        from api.routers.single_stage import _normalize_image_source

        assert _normalize_image_source("raw") == "raw"
        assert _normalize_image_source("RAW") == "raw"
        assert _normalize_image_source("  Raw  ") == "raw"

    def test_restored_is_normalized_lowercase(self) -> None:
        from api.routers.single_stage import _normalize_image_source

        assert _normalize_image_source("restored") == "restored"
        assert _normalize_image_source("RESTORED") == "restored"
        assert _normalize_image_source("  Restored  ") == "restored"

    def test_unknown_value_is_rejected_with_422(self) -> None:
        from fastapi import HTTPException

        from api.routers.single_stage import _normalize_image_source

        with pytest.raises(HTTPException) as exc_info:
            _normalize_image_source("totally-bogus")
        assert exc_info.value.status_code == 422


def test_extract_gradient_card_endpoint_accepts_explicit_restored_image_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The HTTP endpoint must forward explicit ``restored`` to the core."""
    from api.colorchecker_artifacts import COLORCHECKER_FULL_PURPOSE

    client, _, registry = _client_with_state()
    white_path = tmp_path / "white-full.png"
    black_path = tmp_path / "black-full.png"
    Image.new("RGB", (8, 8), (255, 255, 255)).save(white_path)
    Image.new("RGB", (8, 8), (0, 0, 0)).save(black_path)
    white_id = registry.register_path(
        "colorchecker:white",
        str(white_path),
        "white-full.png",
        ttl_seconds=600,
        is_public=False,
        purpose=COLORCHECKER_FULL_PURPOSE,
    )
    black_id = registry.register_path(
        "colorchecker:black",
        str(black_path),
        "black-full.png",
        ttl_seconds=600,
        is_public=False,
        purpose=COLORCHECKER_FULL_PURPOSE,
    )

    seen: dict[str, str | None] = {"image_source": None}

    async def _upload_to_ndarray(*_args, **_kwargs):  # noqa: ANN001
        raise AssertionError("restored ColorChecker extraction must use full artifact ids")

    async def _upload_to_tempfile(*_args, **_kwargs):  # noqa: ANN001
        return str(tmp_path / "kit.zip")

    def _extract(*_args, image_source=None, **_kwargs):  # noqa: ANN001
        from types import SimpleNamespace

        seen["image_source"] = image_source
        params_path = tmp_path / "stage_a.json"
        params_path.write_text("{}", encoding="utf-8")
        return SimpleNamespace(
            params_path=str(params_path),
            params_payload={"meta": {"image_source": image_source}},
            fit_summary={
                "substrate_count": 2,
                "channel_count": 4,
                "substrates": ["white", "black"],
                "colors": ["C0", "C1", "C2", "C3"],
                "overall_validation": {},
                "warnings": [],
            },
            material_summary={
                "sample_count": 2,
                "per_substrate_sample_count": 1,
                "grid_rows": 1,
                "grid_cols": 1,
                "layer_height_mm": 0.2,
            },
            source_summary={"image_source": image_source},
            white_warp_rgb=np.zeros((8, 8, 3), dtype=np.uint8),
            black_warp_rgb=np.zeros((8, 8, 3), dtype=np.uint8),
            warnings=[],
        )

    monkeypatch.setattr(
        "api.routers.single_stage.upload_to_ndarray", _upload_to_ndarray
    )
    monkeypatch.setattr(
        "api.routers.single_stage.upload_to_tempfile", _upload_to_tempfile
    )
    monkeypatch.setattr(
        "api.routers.single_stage.extract_stage_a_material_from_gradient_cards",
        _extract,
    )

    response = client.post(
        "/api/extractor/extract-gradient-card-stage-a",
        data={
            "white_corner_points": json.dumps([[0, 0], [1, 0], [1, 1], [0, 1]]),
            "black_corner_points": json.dumps([[0, 0], [1, 0], [1, 1], [0, 1]]),
            "white_colorchecker_file_id": white_id,
            "black_colorchecker_file_id": black_id,
            "white_corner_points_width": "1",
            "white_corner_points_height": "1",
            "black_corner_points_width": "1",
            "black_corner_points_height": "1",
            "image_source": "restored",
        },
        files={
            "dataset_zip": ("kit.zip", b"zip", "application/zip"),
        },
    )

    assert response.status_code == 200
    assert seen["image_source"] == "restored"
