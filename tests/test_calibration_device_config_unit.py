from __future__ import annotations

import json
import zipfile
from collections import UserDict
from pathlib import Path
from types import MappingProxyType

from api.schemas.calibration import CalibrationGenerateRequest
from config import PaletteEntry
from core.calibration import generate_bw_calibration_board
from core.single_stage import generate_single_stage_kit


def test_calibration_request_preserves_registry_native_nozzle_size() -> None:
    request = CalibrationGenerateRequest(
        printer_id="anycubic-kobra-x",
        slicer="AnycubicSlicerNext",
        nozzle_size="0.25",
        device_profile_id="AnycubicSlicerNext:anycubic:anycubic-kobra-x:0.25",
    )

    assert request.nozzle_size == "0.25"


def test_calibration_request_nozzle_size_matches_between_python_and_json_input() -> None:
    native = {
        "printer_id": "anycubic-kobra-x",
        "slicer": "AnycubicSlicerNext",
        "nozzle_size": 0.25,
        "device_profile_id": "AnycubicSlicerNext:anycubic:anycubic-kobra-x:0.25",
    }
    legacy = {"nozzle_size": "0.25mm"}

    for payload, expected in ((native, "0.25"), (legacy, "0.2")):
        from_python = CalibrationGenerateRequest.model_validate(payload)
        from_json = CalibrationGenerateRequest.model_validate_json(json.dumps(payload))

        assert from_python.nozzle_size == expected
        assert from_json.nozzle_size == expected



def test_calibration_request_normalizes_nozzle_size_for_any_mapping_input() -> None:
    native = {
        "printer_id": "anycubic-kobra-x",
        "slicer": "AnycubicSlicerNext",
        "nozzle_size": 0.25,
        "device_profile_id": "AnycubicSlicerNext:anycubic:anycubic-kobra-x:0.25",
    }
    legacy = {"nozzle_size": "0.25mm"}

    for payload, expected in ((native, "0.25"), (legacy, "0.2")):
        for wrapped in (UserDict(payload), MappingProxyType(payload)):
            assert CalibrationGenerateRequest.model_validate(wrapped).nozzle_size == expected

def test_legacy_calibration_board_forwards_device_settings_to_writer(
    monkeypatch,
    tmp_path: Path,
) -> None:
    captured: dict[str, object] = {}

    def _fake_export_scene_with_bambu_metadata(**kwargs: object) -> None:
        captured.update(kwargs)
        Path(str(kwargs["output_path"])).write_bytes(b"3mf")

    monkeypatch.setattr("core.calibration.MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(
        "core.calibration.export_scene_with_bambu_metadata",
        _fake_export_scene_with_bambu_metadata,
    )

    generate_bw_calibration_board(
        block_size_mm=3.0,
        gap_mm=0.4,
        backing_thickness_mm=0.4,
        printer_id="bambu-p1s",
        slicer="OrcaSlicer",
        nozzle_size="0.2",
        device_profile_id="OrcaSlicer:bbl:bambu-lab-p1s:0.2",
    )

    assert captured["printer_id"] == "bambu-p1s"
    assert captured["slicer"] == "OrcaSlicer"
    assert captured["nozzle_size"] == "0.2"
    assert captured["device_profile_id"] == "OrcaSlicer:bbl:bambu-lab-p1s:0.2"


def test_legacy_calibration_board_manifest_uses_selected_template(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("core.calibration.MODELS_DIR", str(tmp_path))

    output_path, _preview, _status = generate_bw_calibration_board(
        block_size_mm=3.0,
        gap_mm=0.4,
        backing_thickness_mm=0.4,
        printer_id="bambu-p1s",
        slicer="OrcaSlicer",
        nozzle_size="0.2",
    )

    with zipfile.ZipFile(output_path, "r") as archive:
        settings = json.loads(
            archive.read("Metadata/project_settings.config").decode("utf-8")
        )

    assert settings["printer_model"] == "Bambu Lab P1S"
    assert settings["printer_settings_id"] == "Bambu Lab P1S 0.2 nozzle"
    assert settings["nozzle_diameter"] == ["0.2"]


def test_calibration_board_registry_quarter_nozzle_keeps_ac_project_profiles(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("core.calibration.MODELS_DIR", str(tmp_path))

    output_path, _preview, _status = generate_bw_calibration_board(
        block_size_mm=3.0,
        gap_mm=0.4,
        backing_thickness_mm=0.4,
        printer_id="anycubic-kobra-x",
        slicer="AnycubicSlicerNext",
        nozzle_size="0.25",
        device_profile_id="AnycubicSlicerNext:anycubic:anycubic-kobra-x:0.25",
    )

    with zipfile.ZipFile(output_path, "r") as archive:
        settings = json.loads(
            archive.read("Metadata/project_settings.config").decode("utf-8")
        )

    assert settings["printer_settings_id"] == "Anycubic Kobra X 0.25 nozzle"
    from core.machine_process_overlay import LUMINA_PROJECT_PRESET_NAME

    assert settings["print_settings_id"] == LUMINA_PROJECT_PRESET_NAME
    assert settings["default_print_profile"] == "0.10mm Standard @Anycubic Kobra X 0.25 nozzle"
    assert settings["filament_settings_id"] == [
        "Anycubic PLA @Anycubic Kobra X 0.25 nozzle",
    ] * 2
    assert settings["nozzle_diameter"] == ["0.25"]
    assert "0.2 nozzle" not in json.dumps(settings)


def test_single_stage_kit_forwards_device_settings_to_writer(
    monkeypatch,
    tmp_path: Path,
) -> None:
    captured: dict[str, object] = {}

    def _fake_export_scene_with_bambu_metadata(**kwargs: object) -> None:
        captured.update(kwargs)
        Path(str(kwargs["output_path"])).write_bytes(b"3mf")

    monkeypatch.setattr("core.single_stage.kit.MODELS_DIR", str(tmp_path))
    monkeypatch.setattr("core.single_stage.kit.TEMP_DIR", str(tmp_path))
    monkeypatch.setattr(
        "core.single_stage.kit.export_scene_with_bambu_metadata",
        _fake_export_scene_with_bambu_metadata,
    )
    monkeypatch.setattr(
        "core.single_stage.kit._resolve_colorchecker_bundle",
        lambda: (None, None),
    )

    generate_single_stage_kit(
        palette=[
            PaletteEntry(
                color="White",
                material="PLA Basic",
                hex_color="#FFFFFF",
                color_name="White",
            )
        ],
        printer_id="bambu-p1s",
        slicer="OrcaSlicer",
        nozzle_size="0.2",
        device_profile_id="OrcaSlicer:bbl:bambu-lab-p1s:0.2",
    )

    assert captured["printer_id"] == "bambu-p1s"
    assert captured["slicer"] == "OrcaSlicer"
    assert captured["nozzle_size"] == "0.2"
    assert captured["device_profile_id"] == "OrcaSlicer:bbl:bambu-lab-p1s:0.2"


def test_calibration_kits_and_swatches_emit_monotonic_optical_shell_protocol(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from core.calibration import generate_5color_extended_board
    from core.material_recipe_swatch import MaterialRecipeSwatchItem, generate_material_recipe_swatch
    from core.recipe_swatch import RecipeSwatchItem, generate_recipe_swatch

    monkeypatch.setattr("core.calibration.MODELS_DIR", str(tmp_path))
    monkeypatch.setattr("core.single_stage.kit.MODELS_DIR", str(tmp_path))
    monkeypatch.setattr("core.single_stage.kit.TEMP_DIR", str(tmp_path))
    monkeypatch.setattr("core.recipe_swatch.MODELS_DIR", str(tmp_path))
    monkeypatch.setattr("core.material_recipe_swatch.MODELS_DIR", str(tmp_path))

    def _read_3mf_project(path: str) -> tuple[dict, set[str]]:
        with zipfile.ZipFile(path, "r") as zf:
            return json.loads(zf.read("Metadata/project_settings.config")), set(zf.namelist())

    kit = generate_single_stage_kit(
        palette=[PaletteEntry(color="Cyan", material="PLA Basic", hex_color="#00AEEF", color_name="Cyan")],
    )
    with zipfile.ZipFile(kit.zip_path, "r") as kit_zip:
        model_member = next(name for name in kit_zip.namelist() if name.endswith(".3mf"))
        kit_3mf = tmp_path / "single_stage_extracted.3mf"
        kit_3mf.write_bytes(kit_zip.read(model_member))
    kit_cfg, kit_entries = _read_3mf_project(str(kit_3mf))
    assert kit_cfg["bottom_shell_layers"] == "25"
    assert kit_cfg["top_shell_layers"] == "0"
    assert kit_cfg["infill_direction"] == "0"
    assert kit_cfg["internal_solid_infill_pattern"] == "monotonic"
    assert kit_cfg["bottom_shell_thickness"] == "0"
    assert kit_cfg["top_shell_thickness"] == "0"
    assert "Metadata/layer_config_ranges.xml" not in kit_entries

    p1_path, _, _ = generate_5color_extended_board(block_size_mm=2.0, gap_mm=0.4, page_index=0)
    p2_path, _, _ = generate_5color_extended_board(block_size_mm=2.0, gap_mm=0.4, page_index=1)
    p1_cfg, p1_entries = _read_3mf_project(p1_path)
    p2_cfg, p2_entries = _read_3mf_project(p2_path)
    assert p1_cfg["bottom_shell_layers"] == "5"
    assert p2_cfg["bottom_shell_layers"] == "6"
    assert p2_cfg["infill_direction"] == "0"
    assert p2_cfg["internal_solid_infill_pattern"] == "monotonic"
    assert "Metadata/layer_config_ranges.xml" not in p1_entries | p2_entries

    swatch_6 = RecipeSwatchItem(
        selected_indices=[0, 1, 2, 3, 0, 4],
        result_hex="#112233",
        base_color_names=["White", "Cyan", "Magenta", "Yellow", "Black"],
        base_color_hexes=["#FFFFFF", "#00FFFF", "#FF00FF", "#FFFF00", "#000000"],
    )
    sw_double_path, _, _ = generate_recipe_swatch([swatch_6], structure_mode="Double-sided")
    assert sw_double_path is not None
    sw_double_cfg, sw_double_entries = _read_3mf_project(sw_double_path)
    assert sw_double_cfg["bottom_shell_layers"] == "6"
    assert sw_double_cfg["top_shell_layers"] == "6"
    assert sw_double_cfg["top_surface_pattern"] == "monotonicline"
    assert sw_double_cfg["internal_solid_infill_pattern"] == "monotonic"
    assert "Metadata/layer_config_ranges.xml" not in sw_double_entries

    mat_7 = MaterialRecipeSwatchItem(
        directory_names=["m0"] * 7,
        material_names=["Red"] * 7,
        material_hexes=["#EE2222"] * 7,
        result_hex="#EE2222",
        layer_height_mm=0.06,
    )
    for mode, face_arg, exp_bottom, exp_top in (
        ("Single-sided", "down", "7", "0"),
        ("Single-sided", "up", "1", "7"),
        ("Double-sided", None, "7", "7"),
    ):
        m_path, _, _ = generate_material_recipe_swatch(
            [mat_7],
            structure_mode=mode,
            face_orientation=face_arg,
        )
        assert m_path is not None
        m_cfg, m_entries = _read_3mf_project(m_path)
        assert m_cfg["bottom_shell_layers"] == exp_bottom
        assert m_cfg["top_shell_layers"] == exp_top
        assert m_cfg["infill_direction"] == "0"
        assert m_cfg["internal_solid_infill_pattern"] == "monotonic"
        if exp_top != "0":
            assert m_cfg["top_surface_pattern"] == "monotonicline"
        assert "Metadata/layer_config_ranges.xml" not in m_entries

