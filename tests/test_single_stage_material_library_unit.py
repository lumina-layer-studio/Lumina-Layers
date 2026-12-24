"""Saved material library: listing and picker metadata, origin checks on the
library and delete routes, and material swatch generation.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import api.file_bridge as file_bridge
from api.app import create_app
from api.dependencies import get_file_registry
from api.file_registry import FileRegistry
from core.single_stage import (
    material_files,
    material_library,
    MaterialArchiveDeleteResult,
    list_saved_stage_a_material_archives,
    save_stage_a_material_archive,
)
from tests.structured_error_assertions import assert_internal_error

from helpers_single_stage import (
    _client_with_state,
    _minimal_solver_stage_a_bytes,
    _records_for_event,
    _write_updatable_material_archive,
)


_UNTRUSTED_ORIGIN_HEADERS = {
    "Origin": "https://attacker.example",
    "Host": "localhost:8000",
}


def _capture_single_stage_warning_logger(
    caplog: pytest.LogCaptureFixture,
) -> logging.Logger:
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.WARNING, logger=target_logger.name)
    return target_logger


class _SwatchRegisterPathFailingRegistry(FileRegistry):
    """Registry stub that records the swatch path before failing."""

    def __init__(self) -> None:
        super().__init__()
        self.generated_path: str | None = None

    def register_path(self, *args: object, **kwargs: object) -> str:
        path = kwargs.get("path")
        if path is None and len(args) >= 2:
            path = args[1]
        self.generated_path = str(path) if path is not None else None
        raise RuntimeError("registry backend unavailable")


class _SwatchRegisterBytesFailingRegistry(FileRegistry):
    """Registry stub that fails after the swatch path is registered."""

    def __init__(self) -> None:
        super().__init__()
        self.path_file_id: str | None = None

    def register_path(self, *args: object, **kwargs: object) -> str:
        self.path_file_id = super().register_path(*args, **kwargs)
        return self.path_file_id

    def register_bytes(self, *args: object, **kwargs: object) -> str:
        raise RuntimeError("registry byte storage unavailable")


def test_list_saved_stage_a_material_archives_reads_saved_material_directory(tmp_path: Path) -> None:
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "pla-basic"
    material_dir.mkdir(parents=True)
    stage_a_path = material_dir / "stage_A_parameters.json"
    archive_path = material_dir / "material.json"
    stage_a_path.write_bytes(_minimal_solver_stage_a_bytes())
    archive_path.write_text(
        json.dumps(
            {
                "material_name": "PLA Basic",
                "created_at": "2026-04-16T10:00:00Z",
                "updated_at": "2026-04-16T11:00:00Z",
                "stage_a_params_file": "stage_A_parameters.json",
                "verification_count": 3,
                "verification_runs": [
                    {
                        "captured_at": "2026-04-16T10:00:00Z",
                        "params": {
                            "E": [0.2, 0.3, 0.4],
                            "k": [1.1, 1.2, 1.3],
                            "white_C0": [0.9, 0.91, 0.92],
                            "black_C0": [0.1, 0.11, 0.12],
                        },
                        "fit_summary": {
                            "overall_validation": {
                                "mean_delta_e": 1.23,
                                "rmse_linear": 0.015,
                            },
                        },
                        "material_summary": {
                            "estimated_rgb": [100, 120, 140],
                            "estimated_k": [1.1, 1.2, 1.3],
                        },
                        "source": {
                            "white_detected_orientation": "identity",
                            "black_detected_orientation": "rotate_90_cw",
                        },
                    },
                ],
                "fit_summary": {"overall_validation": {"mean_delta_e": 1.23}},
                "material_summary": {
                    "estimated_rgb": [100, 120, 140],
                    "layer_height_mm": 0.04,
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    results = list_saved_stage_a_material_archives(materials_dir=str(materials_root))

    assert len(results) == 1
    assert results[0]["material_name"] == "PLA Basic"
    assert results[0]["directory_name"] == "pla-basic"
    assert results[0]["archive_path"] == str(archive_path)
    assert results[0]["stage_a_params_path"] == str(stage_a_path)
    assert results[0]["estimated_rgb"] == [100, 120, 140]
    assert results[0]["layer_height_mm"] == 0.04
    assert results[0]["mean_delta_e"] == 1.23
    assert results[0]["updated_at"] == "2026-04-16T11:00:00Z"
    assert results[0]["verification_count"] == 3
    assert len(results[0]["verification_history"]) == 1
    assert results[0]["verification_history"][0]["verification_index"] == 1
    assert results[0]["verification_history"][0]["rmse_linear"] == 0.015
    assert results[0]["verification_history"][0]["white_detected_orientation"] == "identity"


def test_saved_material_library_ignores_internal_archives(tmp_path: Path) -> None:
    materials_root = tmp_path / "materials"
    for directory_name in (
        "爱丽兹/PLA 白",
        "爱丽兹/PLA 白/runs/old-profile",
        "_sync/curation-backups/20261117/source-materials/0.04层高/爱丽兹_PLA白",
        "_solver_cache/staging/PLA 黑",
    ):
        archive = materials_root / directory_name / "material.json"
        archive.parent.mkdir(parents=True)
        archive.write_text(json.dumps({"material_name": archive.parent.name}), encoding="utf-8")
    (materials_root / "爱丽兹/PLA 白/stage_A_parameters.json").write_bytes(_minimal_solver_stage_a_bytes())

    assert material_files._discover_saved_material_dirs(materials_root) == [materials_root / "爱丽兹/PLA 白"]
    assert [entry["directory_name"] for entry in list_saved_stage_a_material_archives(
        materials_dir=str(materials_root),
    )] == ["爱丽兹/PLA 白"]


def test_list_saved_stage_a_material_archives_exposes_picker_metadata(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "BrandA" / "PLA Red"
    material_dir.mkdir(parents=True)
    (material_dir / "stage_A_parameters.json").write_bytes(_minimal_solver_stage_a_bytes("PLA Red"))
    (material_dir / "material.json").write_text(
        json.dumps(
            {
                "material_name": "PLA Red",
                "brand": "BrandA",
                "material_type": "PLA",
                "material_product_id": "product-brand-a-pla-red",
                "material_profile_id": "profile-alice",
                "contributor_name": "Alice",
                "stage_a_params_file": "stage_A_parameters.json",
                "material_summary": {"estimated_rgb": [220, 35, 45]},
            }
        ),
        encoding="utf-8",
    )

    [item] = list_saved_stage_a_material_archives(
        materials_dir=str(materials_root)
    )

    assert item["material_type"] == "PLA"
    assert item["material_type_source"] == "archive"
    assert item["material_product_id"] == "product-brand-a-pla-red"
    assert item["material_profile_id"] == "profile-alice"
    assert item["contributor_name"] == "Alice"


@pytest.mark.parametrize(
    ("material_name", "expected_type"),
    [
        ("拓竹PLA Basic 红色", "PLA"),
        ("魔创PETG蓝色", "PETG"),
        ("Plant Fiber Red", None),
    ],
)
def test_saved_material_picker_metadata_classifies_only_exact_legacy_tokens(
    tmp_path: Path,
    material_name: str,
    expected_type: str | None,
) -> None:
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "sample"
    material_dir.mkdir(parents=True)
    (material_dir / "stage_A_parameters.json").write_bytes(_minimal_solver_stage_a_bytes(material_name))
    (material_dir / "material.json").write_text(
        json.dumps(
            {
                "material_name": material_name,
                "stage_a_params_file": "stage_A_parameters.json",
                "material_summary": {"estimated_rgb": [10, 20, 30]},
            }
        ),
        encoding="utf-8",
    )

    [item] = list_saved_stage_a_material_archives(
        materials_dir=str(materials_root)
    )

    assert item["material_type"] == expected_type
    assert item["material_type_source"] == (
        "legacy_name" if expected_type else None
    )


def test_save_stage_a_material_archive_preserves_picker_metadata(
    tmp_path: Path,
) -> None:
    params_payload = {
        "meta": {},
        "parameters": {
            "channels": [
                {
                    "color_name": "PLA Red",
                    "E": [0.2, 0.3, 0.4],
                    "k": [1.0, 1.1, 1.2],
                }
            ],
            "substrates": [
                {"substrate_id": "white", "C0": [0.9, 0.9, 0.9]},
                {"substrate_id": "black", "C0": [0.1, 0.1, 0.1]},
            ],
        },
        "fitted_substrates": {},
        "validation": {"overall": {"mean_delta_e": 1.0}},
    }
    fit_summary = {
        "overall_validation": {
            "mean_delta_e": 1.0,
            "rmse_linear": 0.1,
            "channel_rmse": [0.1, 0.1, 0.1],
        },
        "warnings": [],
    }
    material_summary = {
        "estimated_rgb": [220, 35, 45],
        "estimated_k": [1.0, 1.1, 1.2],
        "white_zero_rgb": [240, 240, 240],
        "black_zero_rgb": [30, 30, 30],
        "layer_height_mm": 0.04,
        "sample_boxes": [],
    }
    materials_root = tmp_path / "materials"
    first = save_stage_a_material_archive(
        material_name="PLA Red",
        params_payload=params_payload,
        fit_summary=fit_summary,
        source_summary={"capture": 1},
        material_summary=material_summary,
        materials_dir=str(materials_root),
    )
    first_payload = json.loads(
        Path(first.archive_path).read_text(encoding="utf-8")
    )
    first_payload.update(
        {
            "material_type": "PLA",
            "material_product_id": "product-red",
            "contributor_name": "Alice",
        }
    )
    Path(first.archive_path).write_text(
        json.dumps(first_payload),
        encoding="utf-8",
    )

    second = save_stage_a_material_archive(
        material_name="Ignored replacement name",
        params_payload=params_payload,
        fit_summary=fit_summary,
        source_summary={"capture": 2},
        material_summary=material_summary,
        materials_dir=str(materials_root),
        existing_directory_name=first.material_summary["directory_name"],
    )
    second_payload = json.loads(
        Path(second.archive_path).read_text(encoding="utf-8")
    )

    assert second_payload["material_profile_id"] == first_payload[
        "material_profile_id"
    ]
    assert second_payload["material_type"] == "PLA"
    assert second_payload["material_product_id"] == "product-red"
    assert second_payload["contributor_name"] == "Alice"


def test_list_saved_stage_a_material_archives_reuses_cached_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "pla-basic"
    material_dir.mkdir(parents=True)
    (material_dir / "stage_A_parameters.json").write_bytes(_minimal_solver_stage_a_bytes())
    (material_dir / "material.json").write_text(
        json.dumps(
            {
                "material_name": "PLA Basic",
                "created_at": "2026-04-16T10:00:00Z",
                "updated_at": "2026-04-16T11:00:00Z",
                "stage_a_params_file": "stage_A_parameters.json",
                "material_summary": {"estimated_rgb": [100, 120, 140]},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    calls = 0
    original_builder = material_library._saved_material_library_item_from_archive

    def counting_builder(
        target_root: Path,
        material_dir: Path,
        archive_payload: dict[str, Any],
    ) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return original_builder(target_root, material_dir, archive_payload)

    monkeypatch.setattr(
        material_library,
        "_saved_material_library_item_from_archive",
        counting_builder,
    )

    first = material_library.list_saved_stage_a_material_archives(
        materials_dir=str(materials_root),
    )
    second = material_library.list_saved_stage_a_material_archives(
        materials_dir=str(materials_root),
    )
    first[0]["material_name"] = "Mutated"
    third = material_library.list_saved_stage_a_material_archives(
        materials_dir=str(materials_root),
    )

    assert calls == 1
    assert second[0]["material_name"] == "PLA Basic"
    assert third[0]["material_name"] == "PLA Basic"


@pytest.mark.parametrize("legacy_env_value", ["", "1"])
def test_gradient_card_material_delete_rejects_untrusted_origin(
    monkeypatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    legacy_env_value: str,
) -> None:
    monkeypatch.setenv("LUMINA_ALLOW_PUBLIC_GRAY_API", legacy_env_value)
    client, _, _ = _client_with_state()
    materials_root = tmp_path / "materials"
    _write_updatable_material_archive(materials_root, "pla-basic")
    monkeypatch.setattr(
        "core.single_stage.material_files.MATERIALS_DIR",
        str(materials_root),
    )
    logger = _capture_single_stage_warning_logger(caplog)

    try:
        response = client.delete(
            "/api/extractor/gradient-card-materials/pla-basic",
            headers=_UNTRUSTED_ORIGIN_HEADERS,
        )
    finally:
        logger.removeHandler(caplog.handler)

    assert response.status_code == 403
    assert (materials_root / "pla-basic").exists()
    records = _records_for_event(
        caplog,
        "extractor_gradient_card_material_library_forbidden",
    )
    assert len(records) == 1


@pytest.mark.parametrize("legacy_env_value", ["", "1"])
def test_gradient_card_material_library_rejects_untrusted_origin(
    monkeypatch,
    tmp_path: Path,
    legacy_env_value: str,
) -> None:
    monkeypatch.setenv("LUMINA_ALLOW_PUBLIC_GRAY_API", legacy_env_value)
    client, _, registry = _client_with_state()
    archive_path = tmp_path / "material.json"
    stage_a_path = tmp_path / "stage_A_parameters.json"
    archive_path.write_text("{}", encoding="utf-8")
    stage_a_path.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        "api.routers.single_stage.list_saved_stage_a_material_archives",
        lambda: [
            {
                "material_name": "PLA Basic",
                "directory_name": "pla-basic",
                "material_type": "PLA",
                "material_type_source": "archive",
                "material_product_id": "product-pla-basic",
                "material_profile_id": "profile-alice",
                "contributor_name": "Alice",
                "created_at": "2026-04-16T10:00:00Z",
                "updated_at": "2026-04-16T11:00:00Z",
                "archive_path": str(archive_path),
                "stage_a_params_path": str(stage_a_path),
                "estimated_rgb": [100, 120, 140],
                "layer_height_mm": 0.04,
                "mean_delta_e": 1.23,
                "verification_count": 3,
                "verification_history": [],
            }
        ],
    )

    response = client.get(
        "/api/extractor/gradient-card-materials?include_file_urls=true",
        headers=_UNTRUSTED_ORIGIN_HEADERS,
    )

    assert response.status_code == 403
    assert registry.cleanup_expired() == 0


@pytest.mark.parametrize("legacy_env_value", ["", "1"])
def test_gradient_card_material_library_rejects_direct_non_loopback_host(
    monkeypatch,
    legacy_env_value: str,
) -> None:
    monkeypatch.setenv("LUMINA_ALLOW_PUBLIC_GRAY_API", legacy_env_value)
    client, _, _ = _client_with_state()
    calls: list[str] = []
    monkeypatch.setattr(
        "api.routers.single_stage.list_saved_stage_a_material_archives",
        lambda: calls.append("list") or [],
    )

    response = client.get(
        "/api/extractor/gradient-card-materials",
        headers={"Host": "studio.lan:8000"},
    )

    assert response.status_code == 403
    assert calls == []


def test_gradient_card_material_delete_allows_local_frontend_origin(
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

    response = client.delete(
        "/api/extractor/gradient-card-materials/pla-basic",
        headers={"Origin": "http://localhost:5174", "Host": "localhost:8000"},
    )

    assert response.status_code == 200
    assert response.json()["directory_name"] == "pla-basic"
    assert not (materials_root / "pla-basic").exists()


def test_gradient_card_material_delete_allows_local_origin_even_when_fetch_site_cross_site(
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

    response = client.delete(
        "/api/extractor/gradient-card-materials/pla-basic",
        headers={
            "Origin": "http://localhost:5174",
            "Host": "127.0.0.1:8000",
            "Sec-Fetch-Site": "cross-site",
        },
    )

    assert response.status_code == 200
    assert response.json()["directory_name"] == "pla-basic"
    assert not (materials_root / "pla-basic").exists()


@pytest.mark.parametrize("legacy_env_value", ["", "1"])
def test_gradient_card_material_library_rejects_originless_cross_site_fetch(
    monkeypatch,
    legacy_env_value: str,
) -> None:
    monkeypatch.setenv("LUMINA_ALLOW_PUBLIC_GRAY_API", legacy_env_value)
    client, _, _ = _client_with_state()
    calls: list[str] = []
    monkeypatch.setattr(
        "api.routers.single_stage.list_saved_stage_a_material_archives",
        lambda: calls.append("list") or [],
    )

    response = client.get(
        "/api/extractor/gradient-card-materials",
        headers={"Host": "localhost:8000", "Sec-Fetch-Site": "cross-site"},
    )

    assert response.status_code == 403
    assert calls == []


def test_gradient_card_material_delete_allows_direct_local_request(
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

    response = client.delete("/api/extractor/gradient-card-materials/pla-basic")

    assert response.status_code == 200
    assert response.json()["directory_name"] == "pla-basic"
    assert not (materials_root / "pla-basic").exists()


def test_gradient_card_material_library_route_lists_saved_materials(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, _, registry = _client_with_state()
    clock = {"now": 2_000.0}
    monkeypatch.setattr("api.file_registry.time.time", lambda: clock["now"])
    archive_path = tmp_path / "material.json"
    stage_a_path = tmp_path / "stage_A_parameters.json"
    archive_path.write_text("{}", encoding="utf-8")
    stage_a_path.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        "api.routers.single_stage.list_saved_stage_a_material_archives",
        lambda: [
            {
                "material_name": "PLA Basic",
                "directory_name": "pla-basic",
                "brand": "爱丽兹",
                "material_type": "PLA",
                "material_type_source": "archive",
                "material_product_id": "product-pla-basic",
                "material_profile_id": "profile-alice",
                "contributor_name": "Alice",
                "created_at": "2026-04-16T10:00:00Z",
                "updated_at": "2026-04-16T11:00:00Z",
                "archive_path": str(archive_path),
                "stage_a_params_path": str(stage_a_path),
                "estimated_rgb": [100, 120, 140],
                "layer_height_mm": 0.04,
                "mean_delta_e": 1.23,
                "verification_count": 3,
                "verification_history": [
                    {
                        "verification_index": 1,
                        "captured_at": "2026-04-16T10:00:00Z",
                        "mean_delta_e": 1.23,
                        "rmse_linear": 0.015,
                        "estimated_rgb": [100, 120, 140],
                        "estimated_k": [1.1, 1.2, 1.3],
                        "e_values": [0.2, 0.3, 0.4],
                        "k_values": [1.1, 1.2, 1.3],
                        "white_c0_values": [0.9, 0.91, 0.92],
                        "black_c0_values": [0.1, 0.11, 0.12],
                        "white_detected_orientation": "identity",
                        "black_detected_orientation": "rotate_90_cw",
                    }
                ],
            }
        ],
    )

    response = client.get("/api/extractor/gradient-card-materials")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert len(body["materials"]) == 1
    item = body["materials"][0]
    assert item["material_name"] == "PLA Basic"
    assert item["brand"] == "Aliz"
    assert item["material_type"] == "PLA"
    assert item["material_type_source"] == "archive"
    assert item["material_product_id"] == "product-pla-basic"
    assert item["material_profile_id"] == "profile-alice"
    assert item["contributor_name"] == "Alice"
    assert item["updated_at"] == "2026-04-16T11:00:00Z"
    assert item["verification_count"] == 3
    assert len(item["verification_history"]) == 1
    assert item["verification_history"][0]["rmse_linear"] == 0.015
    assert item["material_file_url"] is None
    assert item["stage_a_params_url"] is None
    assert "archive_path" not in item
    assert "stage_a_params_path" not in item
    assert str(archive_path) not in response.text
    assert str(stage_a_path) not in response.text
    assert registry.cleanup_expired() == 0


def test_gradient_card_material_library_route_can_include_file_urls(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, _, registry = _client_with_state()
    clock = {"now": 2_000.0}
    monkeypatch.setattr("api.file_registry.time.time", lambda: clock["now"])
    archive_path = tmp_path / "material.json"
    stage_a_path = tmp_path / "stage_A_parameters.json"
    archive_path.write_text("{}", encoding="utf-8")
    stage_a_path.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        "api.routers.single_stage.list_saved_stage_a_material_archives",
        lambda: [
            {
                "material_name": "PLA Basic",
                "directory_name": "pla-basic",
                "created_at": "2026-04-16T10:00:00Z",
                "updated_at": "2026-04-16T11:00:00Z",
                "archive_path": str(archive_path),
                "stage_a_params_path": str(stage_a_path),
                "estimated_rgb": [100, 120, 140],
                "layer_height_mm": 0.04,
                "mean_delta_e": 1.23,
                "verification_count": 3,
                "verification_history": [],
            }
        ],
    )

    response = client.get("/api/extractor/gradient-card-materials?include_file_urls=true")

    assert response.status_code == 200
    item = response.json()["materials"][0]
    assert item["material_file_url"].startswith("/api/files/")
    assert item["stage_a_params_url"].startswith("/api/files/")
    assert "archive_path" not in item
    assert "stage_a_params_path" not in item
    assert str(archive_path) not in response.text
    assert str(stage_a_path) not in response.text
    material_resolved = registry.resolve(item["material_file_url"].split("/")[-1])
    stage_a_resolved = registry.resolve(item["stage_a_params_url"].split("/")[-1])
    assert material_resolved is not None
    assert stage_a_resolved is not None
    assert material_resolved[0] == str(archive_path)
    assert stage_a_resolved[0] == str(stage_a_path)

    clock["now"] += 86_400
    removed = registry.cleanup_expired()
    assert removed == 2
    assert registry.resolve(item["material_file_url"].split("/")[-1]) is None
    assert registry.resolve(item["stage_a_params_url"].split("/")[-1]) is None


def test_gradient_card_material_library_route_hides_scan_error_detail(
    monkeypatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, _, _ = _client_with_state()
    private_path = "/Users/min/private/materials/gradient-card"

    def _fail_list_saved_materials():
        raise OSError(f"Permission denied: '{private_path}'")

    monkeypatch.setattr(
        "api.routers.single_stage.list_saved_stage_a_material_archives",
        _fail_list_saved_materials,
    )
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.get("/api/extractor/gradient-card-materials")
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert private_path in response.text
    assert "Permission denied" in response.text
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None)
        == "extractor_gradient_card_material_library_failed"
    ]
    assert len(records) == 1
    assert records[0].error_type == "OSError"
    assert private_path in records[0].error_message


def test_gradient_card_material_library_route_hides_registration_error_detail(
    monkeypatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, _, registry = _client_with_state()
    private_path = "/Users/min/private/materials/gradient-card"
    archive_path = tmp_path / "material.json"
    stage_a_path = tmp_path / "stage_A_parameters.json"
    archive_path.write_text("{}", encoding="utf-8")
    stage_a_path.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        "api.routers.single_stage.list_saved_stage_a_material_archives",
        lambda: [
            {
                "material_name": "PLA Basic",
                "directory_name": "pla-basic",
                "created_at": "2026-04-16T10:00:00Z",
                "updated_at": "2026-04-16T11:00:00Z",
                "archive_path": str(archive_path),
                "stage_a_params_path": str(stage_a_path),
                "estimated_rgb": [100, 120, 140],
                "layer_height_mm": 0.04,
                "mean_delta_e": 1.23,
                "verification_count": 3,
                "verification_history": [],
            }
        ],
    )

    def _fail_register_path(*args, **kwargs):
        raise RuntimeError(f"registry failed at {private_path}/material.json")

    monkeypatch.setattr(registry, "register_path", _fail_register_path)
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.get(
            "/api/extractor/gradient-card-materials?include_file_urls=true"
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert private_path in response.text
    assert "registry failed" in response.text
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None)
        == "extractor_gradient_card_material_library_registration_failed"
    ]
    assert len(records) == 1
    assert records[0].error_type == "RuntimeError"
    assert private_path in records[0].error_message


def test_gradient_card_material_library_route_handles_registry_backend_error(
    monkeypatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, _, registry = _client_with_state()
    private_path = "/Users/min/private/materials/gradient-card"
    archive_path = tmp_path / "material.json"
    archive_path.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        "api.routers.single_stage.list_saved_stage_a_material_archives",
        lambda: [
            {
                "material_name": "PLA Basic",
                "directory_name": "pla-basic",
                "created_at": "2026-04-16T10:00:00Z",
                "updated_at": "2026-04-16T11:00:00Z",
                "archive_path": str(archive_path),
                "stage_a_params_path": "",
                "estimated_rgb": [100, 120, 140],
                "layer_height_mm": 0.04,
                "mean_delta_e": 1.23,
                "verification_count": 3,
                "verification_history": [],
            }
        ],
    )

    def _fail_register_path(*args, **kwargs):
        raise Exception(f"database registry failed at {private_path}/material.json")

    monkeypatch.setattr(registry, "register_path", _fail_register_path)
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.get(
            "/api/extractor/gradient-card-materials?include_file_urls=true"
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert private_path in response.text
    assert "database registry failed" in response.text
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None)
        == "extractor_gradient_card_material_library_registration_failed"
    ]
    assert len(records) == 1
    assert records[0].error_type == "Exception"
    assert private_path in records[0].error_message


def test_gradient_card_material_delete_route_removes_saved_material(
    monkeypatch,
) -> None:
    client, _, _ = _client_with_state()

    monkeypatch.setattr(
        "api.routers.single_stage.delete_saved_stage_a_material_archive",
        lambda directory_name: MaterialArchiveDeleteResult(
            directory_name=directory_name,
            material_name="PLA Basic",
            deleted_path=f"materials/{directory_name}",
        ),
    )

    response = client.delete("/api/extractor/gradient-card-materials/pla-basic")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["directory_name"] == "pla-basic"
    assert body["material_name"] == "PLA Basic"


def test_gradient_card_material_delete_route_redacts_storage_errors(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, _, _ = _client_with_state()
    private_path = "/Users/min/private/materials/pla-basic"

    def _fail_delete(*, directory_name: str) -> MaterialArchiveDeleteResult:
        raise OSError(f"permission denied: {private_path}")

    monkeypatch.setattr(
        "api.routers.single_stage.delete_saved_stage_a_material_archive",
        _fail_delete,
    )
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.delete("/api/extractor/gradient-card-materials/pla-basic")
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert "permission denied" in response.text
    assert private_path in response.text
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None)
        == "extractor_delete_gradient_card_material_failed"
    ]
    assert len(records) == 1
    assert records[0].error_type == "OSError"
    assert private_path in records[0].error_message


def test_generate_material_swatch_cleans_output_when_registry_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    app = create_app()
    registry = _SwatchRegisterPathFailingRegistry()
    app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(app, raise_server_exceptions=False)
    swatch_path = tmp_path / "material-swatch.3mf"
    swatch_path.write_bytes(b"3mf")

    monkeypatch.setattr(
        "api.routers.single_stage._load_palette_or_raise",
        lambda directory_names: [
            SimpleNamespace(
                directory_name="pla-basic",
                name="PLA Basic",
                estimated_rgb=np.array([255, 255, 255], dtype=np.uint8),
                material_type=None,
            )
        ],
    )

    def _fake_generate_material_recipe_swatch(*, recipes, **kwargs):
        return str(swatch_path), None, "ok"

    monkeypatch.setattr(
        "core.material_recipe_swatch.generate_material_recipe_swatch",
        _fake_generate_material_recipe_swatch,
    )

    response = client.post(
        "/api/extractor/generate-material-swatch",
        json={
            "recipes": [
                {
                    "directory_names": ["pla-basic"],
                    "result_hex": "#FFFFFF",
                    "layer_height_mm": 0.08,
                    "substrate": "white",
                }
            ],
        },
    )

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert "registry backend unavailable" in response.text
    assert registry.generated_path == str(swatch_path)
    assert not swatch_path.exists()


def test_generate_material_swatch_hides_export_failure_detail(
    monkeypatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, _, _ = _client_with_state()
    private_path = "/Users/min/private/MaterialSwatch.3mf"
    status_msg = (
        f"3MF export failed: cannot write {private_path}: permission denied"
    )
    safe_detail = (
        "Material swatch export failed. Check the selected material recipes "
        "and export settings, then try again."
    )

    monkeypatch.setattr(
        "api.routers.single_stage._load_palette_or_raise",
        lambda directory_names: [
            SimpleNamespace(
                directory_name="pla-basic",
                name="PLA Basic",
                estimated_rgb=np.array([255, 255, 255], dtype=np.uint8),
                material_type=None,
            )
        ],
    )

    def _fake_generate_material_recipe_swatch(*, recipes, **kwargs):
        return None, None, status_msg

    monkeypatch.setattr(
        "core.material_recipe_swatch.generate_material_recipe_swatch",
        _fake_generate_material_recipe_swatch,
    )

    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.WARNING, logger=target_logger.name)
    try:
        response = client.post(
            "/api/extractor/generate-material-swatch",
            json={
                "recipes": [
                    {
                        "directory_names": ["pla-basic"],
                        "result_hex": "#FFFFFF",
                        "layer_height_mm": 0.08,
                        "substrate": "white",
                    }
                ],
            },
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    assert_internal_error(response.json()["detail"], "extractor")
    assert private_path not in response.text
    assert "3MF export failed" not in response.text

    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "extractor_material_swatch_failed"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.WARNING
    assert record.status_code == 500
    assert record.error_type == "MaterialSwatchGenerationFailed"
    assert record.error_message == status_msg
    assert record.recipe_count == 1


def test_generate_material_swatch_preserves_download_when_preview_registration_fails(
    monkeypatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app()
    registry = _SwatchRegisterBytesFailingRegistry()
    app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(app, raise_server_exceptions=False)
    swatch_path = tmp_path / "material-swatch.3mf"
    swatch_path.write_bytes(b"3mf")

    monkeypatch.setattr(
        "api.routers.single_stage._load_palette_or_raise",
        lambda directory_names: [
            SimpleNamespace(
                directory_name="pla-basic",
                name="PLA Basic",
                estimated_rgb=np.array([255, 255, 255], dtype=np.uint8),
                material_type=None,
            )
        ],
    )

    def _fake_generate_material_recipe_swatch(*, recipes, **kwargs):
        return (
            str(swatch_path),
            Image.new("RGB", (1, 1), (255, 255, 255)),
            "ok",
        )

    monkeypatch.setattr(
        "core.material_recipe_swatch.generate_material_recipe_swatch",
        _fake_generate_material_recipe_swatch,
    )

    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.WARNING, logger=target_logger.name)
    try:
        response = client.post(
            "/api/extractor/generate-material-swatch",
            json={
                "recipes": [
                    {
                        "directory_names": ["pla-basic"],
                        "result_hex": "#FFFFFF",
                        "layer_height_mm": 0.08,
                        "substrate": "white",
                    }
                ],
            },
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 200
    body = response.json()
    assert body["download_url"].startswith("/api/files/")
    assert body["preview_url"] is None
    download_response = client.get(body["download_url"])
    assert download_response.status_code == 200
    assert download_response.content == b"3mf"
    assert "registry byte storage unavailable" not in response.text
    assert registry.path_file_id is not None
    assert registry.get_entry(registry.path_file_id) is not None
    assert registry.resolve(registry.path_file_id) is not None
    assert swatch_path.exists()
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None)
        == "extractor_material_swatch_registration_failed"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.WARNING
    assert record.error_type == "RuntimeError"
    assert record.error_message == "registry byte storage unavailable"
    assert record.registration_stage == "preview"
    assert record.download_id == body["download_url"].rsplit("/", 1)[-1]
    assert record.recipe_count == 1


def test_generate_material_swatch_preserves_download_when_preview_encoding_fails(
    monkeypatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app()
    registry = FileRegistry()
    app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(app, raise_server_exceptions=False)
    swatch_path = tmp_path / "material-swatch.3mf"
    swatch_path.write_bytes(b"3mf")

    monkeypatch.setattr(
        "api.routers.single_stage._load_palette_or_raise",
        lambda directory_names: [
            SimpleNamespace(
                directory_name="pla-basic",
                name="PLA Basic",
                estimated_rgb=np.array([255, 255, 255], dtype=np.uint8),
                material_type=None,
            )
        ],
    )

    def _fake_generate_material_recipe_swatch(*, recipes, **kwargs):
        return (
            str(swatch_path),
            Image.new("RGB", (1, 1), (255, 255, 255)),
            "ok",
        )

    monkeypatch.setattr(
        "core.material_recipe_swatch.generate_material_recipe_swatch",
        _fake_generate_material_recipe_swatch,
    )

    def _fail_png_encoding(_image):
        raise OSError("material preview encoder unavailable")
    monkeypatch.setattr(file_bridge, "pil_to_png_bytes", _fail_png_encoding)

    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.WARNING, logger=target_logger.name)
    try:
        response = client.post(
            "/api/extractor/generate-material-swatch",
            json={
                "recipes": [
                    {
                        "directory_names": ["pla-basic"],
                        "result_hex": "#FFFFFF",
                        "layer_height_mm": 0.08,
                        "substrate": "white",
                    }
                ],
            },
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 200
    body = response.json()
    assert body["download_url"].startswith("/api/files/")
    assert body["preview_url"] is None
    download_response = client.get(body["download_url"])
    assert download_response.status_code == 200
    assert download_response.content == b"3mf"
    assert "material preview encoder unavailable" not in response.text
    assert swatch_path.exists()
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None)
        == "extractor_material_swatch_registration_failed"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.WARNING
    assert record.error_type == "OSError"
    assert record.error_message == "material preview encoder unavailable"
    assert record.registration_stage == "preview"
    assert record.download_id == body["download_url"].rsplit("/", 1)[-1]
    assert record.recipe_count == 1
