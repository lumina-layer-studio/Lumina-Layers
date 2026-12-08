"""Unit tests for material sync contributor fallback and provenance forwarding."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from api.schemas.responses import MaterialRegistryCatalogEntryResponse
from core.single_stage import material_library, material_package, material_sync


def test_resolve_sync_display_prefers_explicit_contributor_name() -> None:
    resolved = material_sync._resolve_sync_display(
        {
            "brand": "Bambu Lab",
            "material_name": "调色盘 白色",
            "contributor_name": "  大胖肥猫  ",
        },
        {"calibrator_display_name": "w27***44"},
    )
    assert resolved["contributor_name"] == "大胖肥猫"


def test_resolve_sync_display_falls_back_to_calibration_provenance() -> None:
    resolved = material_sync._resolve_sync_display(
        {
            "brand": "Bambu Lab",
            "material_name": "调色盘 白色",
            "contributor_name": "   ",
        },
        {"calibrator_display_name": "w27***44"},
    )
    assert resolved["contributor_name"] == "w27***44"


@pytest.mark.parametrize(
    "placeholder",
    [
        "",
        "   ",
        "原作者未留署名",
        "未署名",
        "未留署名",
        "匿名",
        "匿名用户",
        "社区校准者",
        "Lumina 用户",
        "lumina 用户",
        "Anonymous",
        "UNKNOWN",
    ],
)
def test_resolve_sync_display_ignores_empty_or_no_attribution_placeholder(
    placeholder: str,
) -> None:
    resolved = material_sync._resolve_sync_display(
        {
            "brand": "Bambu Lab",
            "material_name": "调色盘 白色",
            "contributor_name": placeholder,
            "author": placeholder,
        },
        {"calibrator_display_name": placeholder},
    )
    assert "contributor_name" not in resolved
    assert "author" not in resolved


def test_resolve_sync_display_replaces_placeholder_display_contributor_with_provenance() -> None:
    resolved = material_sync._resolve_sync_display(
        {
            "brand": "Bambu Lab",
            "material_name": "调色盘 品红",
            "contributor_name": "原作者未留署名",
        },
        {"calibrator_display_name": "PaletteCalibrator"},
    )
    assert resolved["contributor_name"] == "PaletteCalibrator"


def test_record_material_sync_entries_persists_provenance_contributor(tmp_path: Path) -> None:
    material_dir = tmp_path / "bambu_palette_white"
    material_dir.mkdir(parents=True)
    package = {
        "material_id": "mat_06216da2e618bb1886bd2b9aa3",
        "revision_id": "rev_test_1",
        "content_hash": "sha256:" + "a" * 64,
        "channel": "community",
        "display": {
            "brand": "Bambu Lab",
            "material_name": "调色盘 白色",
            "material_type": "PLA",
            "series": "Palette",
            "color_code": "18100",
        },
        "calibration_provenance": {
            "calibrator_kind": "user",
            "calibrator_display_name": "w27***44",
        },
    }

    material_sync._record_material_sync_entries(
        target_root=tmp_path,
        installed_packages=[(package, material_dir)],
        source="catalog",
    )

    index_payload = json.loads((tmp_path / "_sync" / "index.json").read_text(encoding="utf-8"))
    installed = index_payload["installed"]["mat_06216da2e618bb1886bd2b9aa3"]
    assert installed["display"]["contributor_name"] == "w27***44"

    metadata = material_sync._material_sync_metadata_by_directory(tmp_path)
    assert metadata["bambu_palette_white"]["display"]["contributor_name"] == "w27***44"


def test_catalog_entry_response_preserves_calibration_provenance() -> None:
    entry = MaterialRegistryCatalogEntryResponse(
        material_id="mat_06216da2e618bb1886bd2b9aa3",
        revision_id="rev_1",
        content_hash="sha256:" + "b" * 64,
        channel="community",
        visibility="community",
        local_directory="mat_06216da2e618bb1886bd2b9aa3",
        display={"brand": "Bambu Lab", "material_name": "调色盘 白色"},
        package_url="/packages/test.zip",
        package_sha256="c" * 64,
        package_bytes=1024,
        calibration_provenance={
            "calibrator_kind": "user",
            "calibrator_display_name": "w27***44",
        },
    )
    assert entry.calibration_provenance == {
        "calibrator_kind": "user",
        "calibrator_display_name": "w27***44",
    }


def test_list_saved_materials_propagates_synced_contributor_to_top_level(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    material_dir = tmp_path / "bambu_palette_cyan"
    material_dir.mkdir(parents=True)
    stage_a_payload = {
        "k_values": [0.1, 0.2, 0.3],
        "e_values": [0.9, 0.8, 0.7],
        "white_c0_values": [1.0, 1.0, 1.0],
        "black_c0_values": [0.0, 0.0, 0.0],
    }
    (material_dir / "stage_A_parameters.json").write_text(
        json.dumps(stage_a_payload),
        encoding="utf-8",
    )
    archive_payload = {
        "material_name": "调色盘 青色",
        "brand": "Bambu Lab",
        "material_type": "PLA",
        "stage_a_params_file": "stage_A_parameters.json",
        "estimated_rgb": [9, 112, 208],
        "layer_height_mm": 0.08,
    }
    (material_dir / "material.json").write_text(
        json.dumps(archive_payload, ensure_ascii=False),
        encoding="utf-8",
    )
    content_hash = material_package._local_material_content_hash(material_dir, archive_payload)
    assert content_hash

    material_sync._record_material_sync_entries(
        target_root=tmp_path,
        installed_packages=[
            (
                {
                    "material_id": "mat_92ed2e719b5392f5bf4db1fe93",
                    "revision_id": "rev_cyan_1",
                    "content_hash": content_hash,
                    "channel": "community",
                    "display": {
                        "brand": "Bambu Lab",
                        "material_name": "调色盘 青色",
                        "material_type": "PLA",
                        "series": "Palette",
                        "color_code": "18600",
                    },
                    "calibration_provenance": {
                        "calibrator_kind": "user",
                        "calibrator_display_name": "w27***44",
                    },
                },
                material_dir,
            )
        ],
        source="catalog",
    )

    monkeypatch.setattr(
        "core.material_lut_synthesis.load_material_params",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "core.single_stage.material_registry_client._apply_official_registry_metadata",
        lambda items: items,
    )

    items = material_library.list_saved_stage_a_material_archives(materials_dir=str(tmp_path))
    assert len(items) == 1
    assert items[0]["contributor_name"] == "w27***44"
    assert items[0]["display"]["contributor_name"] == "w27***44"


def _write_local_palette_archive(
    tmp_path: Path,
    directory_name: str,
    *,
    contributor_name: str | None = None,
    display: dict[str, object] | None = None,
) -> tuple[Path, str]:
    material_dir = tmp_path / directory_name
    material_dir.mkdir(parents=True)
    stage_a_payload = {
        "k_values": [0.1, 0.2, 0.3],
        "e_values": [0.9, 0.8, 0.7],
        "white_c0_values": [1.0, 1.0, 1.0],
        "black_c0_values": [0.0, 0.0, 0.0],
    }
    (material_dir / "stage_A_parameters.json").write_text(
        json.dumps(stage_a_payload),
        encoding="utf-8",
    )
    archive_payload: dict[str, object] = {
        "material_name": "调色盘 白色",
        "brand": "Bambu Lab",
        "material_type": "PLA",
        "stage_a_params_file": "stage_A_parameters.json",
        "estimated_rgb": [182, 193, 204],
        "layer_height_mm": 0.08,
    }
    if contributor_name is not None:
        archive_payload["contributor_name"] = contributor_name
    if display is not None:
        archive_payload["display"] = display
    (material_dir / "material.json").write_text(
        json.dumps(archive_payload, ensure_ascii=False),
        encoding="utf-8",
    )
    content_hash = material_package._local_material_content_hash(material_dir, archive_payload)
    assert content_hash
    return material_dir, content_hash


def test_list_saved_materials_replaces_local_placeholder_with_synced_contributor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    material_dir, content_hash = _write_local_palette_archive(
        tmp_path,
        "bambu_palette_white_fallback",
        contributor_name="原作者未留署名",
        display={
            "brand": "Bambu Lab",
            "material_name": "调色盘 白色",
            "contributor_name": "原作者未留署名",
            "author": "Anonymous",
        },
    )
    material_sync._record_material_sync_entries(
        target_root=tmp_path,
        installed_packages=[
            (
                {
                    "material_id": "mat_placeholder_fallback",
                    "revision_id": "rev_1",
                    "content_hash": content_hash,
                    "channel": "community",
                    "display": {
                        "brand": "Bambu Lab",
                        "material_name": "调色盘 白色",
                        "contributor_name": "原作者未留署名",
                    },
                    "calibration_provenance": {
                        "calibrator_kind": "user",
                        "calibrator_display_name": "w27***44",
                    },
                },
                material_dir,
            )
        ],
        source="catalog",
    )

    monkeypatch.setattr(
        "core.material_lut_synthesis.load_material_params",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "core.single_stage.material_registry_client._apply_official_registry_metadata",
        lambda items: items,
    )

    items = material_library.list_saved_stage_a_material_archives(materials_dir=str(tmp_path))
    assert len(items) == 1
    assert items[0]["contributor_name"] == "w27***44"
    assert items[0]["display"]["contributor_name"] == "w27***44"
    assert "author" not in items[0]["display"]


def test_list_saved_materials_clears_placeholder_when_both_local_and_sync_unattributed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    material_dir, content_hash = _write_local_palette_archive(
        tmp_path,
        "bambu_palette_white_anonymous",
        contributor_name="原作者未留署名",
        display={
            "brand": "Bambu Lab",
            "material_name": "调色盘 白色",
            "contributor_name": "Lumina 用户",
            "author": "UNKNOWN",
        },
    )
    material_sync._record_material_sync_entries(
        target_root=tmp_path,
        installed_packages=[
            (
                {
                    "material_id": "mat_placeholder_both",
                    "revision_id": "rev_1",
                    "content_hash": content_hash,
                    "channel": "community",
                    "display": {
                        "brand": "Bambu Lab",
                        "material_name": "调色盘 白色",
                        "contributor_name": "原作者未留署名",
                        "author": "Anonymous",
                    },
                    "calibration_provenance": {
                        "calibrator_kind": "user",
                        "calibrator_display_name": "社区校准者",
                    },
                },
                material_dir,
            )
        ],
        source="catalog",
    )

    monkeypatch.setattr(
        "core.material_lut_synthesis.load_material_params",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "core.single_stage.material_registry_client._apply_official_registry_metadata",
        lambda items: items,
    )

    items = material_library.list_saved_stage_a_material_archives(materials_dir=str(tmp_path))
    assert len(items) == 1
    assert items[0]["contributor_name"] is None
    assert "contributor_name" not in items[0]["display"]
    assert "author" not in items[0]["display"]
