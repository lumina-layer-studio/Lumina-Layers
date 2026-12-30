from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from fatcat_native_source_fixtures import NATIVE_SOURCE_VERSIONS
from utils import bambu_3mf_writer
from utils.fatcat_metadata import (
    MetadataTarget,
    build_model_metadata_request,
    build_project_settings_request,
    compose_model_metadata,
    compose_project_settings,
    register_machine_layer_minimum,
    select_metadata_target,
)


@pytest.mark.parametrize("scopes", [[], ["layer_height"], ["layer_height", "filament_flow_ratio"]])
def test_anycubic_machine_override_expands_trailing_scopes_without_moving_keys(scopes: list[str]) -> None:
    project = {"filament_colour": ["#111111", "#222222"], "different_settings_to_system": scopes.copy()}
    register_machine_layer_minimum(project, slicer_id="AnycubicSlicerNext")
    register_machine_layer_minimum(project, slicer_id="AnycubicSlicerNext")
    assert project["different_settings_to_system"] == scopes + [""] * (3 - len(scopes)) + ["min_layer_height"]


@pytest.mark.parametrize("slicer", [
    "BambuStudio", "OrcaSlicer", "QIDIStudio", "FlashStudio", "CrealityPrint", "ElegooSlicer",
])
def test_machine_minimum_preserves_existing_multiscope_overrides(slicer: str) -> None:
    scopes = ["layer_height", "filament_flow_ratio", "filament_colour", "max_layer_height"]
    project = {"different_settings_to_system": scopes.copy()}
    register_machine_layer_minimum(project, slicer_id=slicer)
    assert project["different_settings_to_system"] == [*scopes[:3], "max_layer_height;min_layer_height"]


def test_root_external_metadata_uses_fatcat_explicit_scope_not_name_suffix() -> None:
    class RecordingBuilder:
        def __init__(self) -> None:
            self.root_metadata: list[tuple[str, str]] = []
            self.external_metadata: list[tuple[str, str]] = []

        def add_namespace(self, prefix: str, uri: str) -> None:
            pass

        def add_metadata(self, name: str, value: str) -> None:
            self.root_metadata.append((name, value))

        def add_external_model_metadata(self, name: str, value: str) -> None:
            self.external_metadata.append((name, value))

    builder = RecordingBuilder()
    root_model = {
        "namespaces": [],
        "metadata": [
            {"name": "Vendor:3mfVersion", "value": "1"},
            {"name": "Application", "value": "BambuStudio-test"},
        ],
        "external_metadata": [
            {"name": "Application", "value": "BambuStudio-test"}
        ],
    }

    bambu_3mf_writer._apply_root_model_metadata(builder, root_model)

    assert builder.root_metadata == [
        ("Vendor:3mfVersion", "1"),
        ("Application", "BambuStudio-test"),
    ]
    assert builder.external_metadata == [("Application", "BambuStudio-test")]


@pytest.mark.parametrize("slicer,version", [(slicer, NATIVE_SOURCE_VERSIONS[slicer]) for slicer in ("BambuStudio", "OrcaSlicer")])
def test_target_selection_uses_exact_runtime_profile(slicer: str, version: str) -> None:
    common = {
        "slicer": slicer,
        "printer_id": "bambu-a1-mini",
        "nozzle_size": "0.4",
        "device_profile_id": f"{slicer}:bbl:bambu-lab-a1-mini:0.4",
        "build_plate_id": "textured-pei-plate",
    }
    target = select_metadata_target(**common)
    assert target is not None
    assert target.application_version == version
    assert target.machine_uid == "bambu-lab:a1-mini"
    assert target.nozzle_uid == "nozzle:0.4mm"
    assert target.build_plate_uid == "plate:textured-pei"
    wide_nozzle = select_metadata_target(**{
        **common,
        "nozzle_size": "0.6",
        "device_profile_id": f"{slicer}:bbl:bambu-lab-a1-mini:0.6",
    })
    assert wide_nozzle.nozzle_uid == "nozzle:0.6mm"
    alternative_plate = "smooth-pei-plate" if slicer == "BambuStudio" else "smooth-high-temp-plate"
    alternative_uid = "plate:smooth-pei"
    assert select_metadata_target(**{
        **common,
        "build_plate_id": alternative_plate,
    }).build_plate_uid == alternative_uid
    flashstudio = select_metadata_target(
        slicer="FlashStudio", printer_id="flashforge-ad5x", nozzle_size="0.4",
        device_profile_id="FlashStudio:flashforge:flashforge-ad5x:0.4",
        build_plate_id="engineering-plate",
    )
    assert flashstudio.slicer_id == "FlashStudio"


@pytest.mark.parametrize("target", [
    MetadataTarget("BambuStudio", NATIVE_SOURCE_VERSIONS["BambuStudio"], "bambu-lab:a1-mini", "nozzle:0.4mm", "plate:textured-pei"),
    MetadataTarget("OrcaSlicer", NATIVE_SOURCE_VERSIONS["OrcaSlicer"], "bambu-lab:p1s", "nozzle:0.6mm", "plate:textured-pei"),
])
def test_project_request_preserves_template_materials_and_explicit_process_fields(target: MetadataTarget) -> None:
    settings = {
        "layer_height": "0.12",
        "initial_layer_height": "0.20",
        "line_width": "0.42",
        "wall_loops": "2",
        "top_shell_layers": "3",
        "bottom_shell_layers": "2",
        "bottom_surface_pattern": "monotonicline",
        "sparse_infill_density": "100%",
        "sparse_infill_pattern": "grid",
        "outer_wall_speed": "85",
        "travel_speed": "180",
        "enable_support": "0",
        "brim_type": "auto_brim",
        "brim_width": "5",
    }
    request = build_project_settings_request(
        settings,
        ["#112233", "#445566"],
        target=target,
    )

    assert request["material_mode"] == "preserve_template"
    assert request["filament_colour"] == ["#112233", "#445566"]
    assert request["filament_multi_colour"] == ["#112233", "#445566"]
    assert request["enable_prime_tower"] == "1"
    assert request["process_settings"] == settings
    assert "nozzle_temperature" not in request
    assert "filament_settings_id" not in request
    assert request["slicer_id"] == target.slicer_id
    assert request["application_version"] == target.application_version
    assert request["machine_uid"] == target.machine_uid
    assert request["nozzle_uid"] == target.nozzle_uid
    assert request["build_plate_uid"] == target.build_plate_uid
    assert "material_uid" not in request
    # B7.2 assigns native defaults to ordinary exports; preserve is reserved
    # for actual user tuning and must not inject the ordinary precision choice.
    assert "precise_outer_wall" not in request["process_settings"]


def test_model_request_uses_writer_ids_and_current_geometry_descriptors() -> None:
    entries = [
        SimpleNamespace(
            mesh=SimpleNamespace(
                bounds=np.asarray([[1.0, 2.0, 0.0], [5.0, 8.0, 3.0]])
            ),
            object_name="Cyan",
        ),
        SimpleNamespace(
            mesh=SimpleNamespace(
                bounds=np.asarray([[-2.0, 4.0, 1.0], [0.0, 6.0, 2.0]])
            ),
            object_name="Magenta",
        ),
    ]
    request = build_model_metadata_request(
        target=MetadataTarget("OrcaSlicer", NATIVE_SOURCE_VERSIONS["OrcaSlicer"], "bambu-lab:a1-mini", "nozzle:0.4mm", "plate:textured-pei"),
        assembly_id=9,
        object_ids=[4, 7],
        entries=entries,
        material_index_by_object=[1, 3],
        output_path="/tmp/exported.3mf",
        bed_type="Textured PEI Plate",
    )

    assert request["assembly_id"] == 9
    assert request["slicer_id"] == "OrcaSlicer"
    assert request["application_version"] == NATIVE_SOURCE_VERSIONS["OrcaSlicer"]
    assert request["source_file"] == "exported.3mf"
    assert [part["part_id"] for part in request["parts"]] == [4, 7]
    assert request["parts"][0]["material_index"] == 1
    assert request["parts"][0]["source_object_id"] == 0
    assert request["parts"][0]["source_volume_id"] == 0
    assert request["parts"][0]["source_offset_x"] == "3"
    assert request["parts"][0]["matrix"] == "1 0 0 5 0 1 0 8 0 0 1 3 0 0 0 1"
    assert request["plate"]["bed_type"] == "Textured PEI Plate"
    assert "resources" not in request["plate"]


def test_compose_wrappers_call_the_native_entry_points_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    class FakeFatCat:
        @staticmethod
        def compose_project_settings(base: str, request: str) -> str:
            calls.append("project")
            return '{"project_settings_json":"{\\"layer_height\\":\\"0.12\\"}"}'

        @staticmethod
        def compose_model_metadata(project: str, request: str) -> str:
            calls.append("model")
            return '{"parts":[],"root_model":{},"settings_parts":{}}'

        @staticmethod
        def patch_wipe_tower(project: str, settings: str, dialect: str) -> str:
            return project

    monkeypatch.setattr(
        "utils.fatcat_metadata._load_fatcat",
        lambda: FakeFatCat,
    )
    project = compose_project_settings({}, {"layer_height": "0.12"})
    model = compose_model_metadata({}, {"parts": [], "plate": {}},)

    assert project["project_settings_json"] == '{"layer_height":"0.12"}'
    assert model["parts"] == []
    assert calls == ["project", "model"]


def test_patch_wipe_tower_uses_the_fixed_three_argument_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[tuple[str, str, str]] = []

    class FakeFatCat:
        @staticmethod
        def compose_project_settings(_base: str, _request: str) -> str:
            raise AssertionError("compose_project_settings is not part of this test")

        @staticmethod
        def compose_model_metadata(_project: str, _request: str) -> str:
            raise AssertionError("compose_model_metadata is not part of this test")

        @staticmethod
        def patch_wipe_tower(project: str, settings: str, dialect: str) -> str:
            captured.append((project, settings, dialect))
            return project

    monkeypatch.setattr("utils.fatcat_metadata._load_fatcat", lambda: FakeFatCat)
    from utils.fatcat_metadata import patch_wipe_tower

    result = patch_wipe_tower(
        {"initial_layer_print_height": "0.20"},
        {"enabled": True, "positions": [{"plate_index": 0, "x_mm": 143.0}]},
        {"enabled_key": "selected_target_tower_enabled"},
    )

    assert result["initial_layer_print_height"] == "0.20"
    assert len(captured) == 1
    assert '"enabled_key":"selected_target_tower_enabled"' in captured[0][2]


def test_flashstudio_machine_differences_expand_only_when_needed_and_protect_guider(tmp_path) -> None:
    import json
    from zipfile import ZipFile
    import trimesh
    from utils.fatcat_metadata import has_machine_layer_minimum

    flash_single = {
        "filament_colour": ["#FFFFFF", "#FF0000"],
        "different_settings_to_system": ["layer_height"],
    }
    register_machine_layer_minimum(flash_single, slicer_id="FlashStudio")
    assert flash_single["different_settings_to_system"] == [
        "layer_height", "", "", "min_layer_height",
    ]
    assert has_machine_layer_minimum(flash_single, slicer_id="FlashStudio")

    ad5x_08 = tmp_path / "ad5x_08.3mf"
    w_08 = bambu_3mf_writer.BambuStudio3MFWriter(
        str(ad5x_08),
        printer_id="FlashStudio:flashforge:flashforge-ad5x",
        slicer="FlashStudio",
        nozzle_size="0.25",
        device_profile_id="FlashStudio:flashforge:flashforge-ad5x:0.25",
        settings={"layer_height": "0.08", "initial_layer_height": "0.08"},
        enable_wipe_tower_auto_placement=False,
    )
    w_08.add_mesh(trimesh.creation.box((12, 12, 0.48)), "White", (255, 255, 255))
    w_08.export()
    with ZipFile(ad5x_08) as zf:
        cfg_08 = json.loads(zf.read("Metadata/project_settings.config"))
    assert cfg_08["line_width"] == "0.27"
    assert cfg_08["initial_layer_line_width"] == "0.27"
    assert len(cfg_08["different_settings_to_system"]) == 1

    ad5x_04 = tmp_path / "ad5x_04.3mf"
    w_04 = bambu_3mf_writer.BambuStudio3MFWriter(
        str(ad5x_04),
        printer_id="FlashStudio:flashforge:flashforge-ad5x",
        slicer="FlashStudio",
        nozzle_size="0.25",
        device_profile_id="FlashStudio:flashforge:flashforge-ad5x:0.25",
        settings={"layer_height": "0.04", "initial_layer_height": "0.04"},
        enable_wipe_tower_auto_placement=False,
    )
    w_04.add_mesh(trimesh.creation.box((12, 12, 0.48)), "White", (255, 255, 255))
    w_04.add_mesh(trimesh.creation.box((6, 6, 0.48)), "Red", (220, 20, 60))
    w_04.export()
    with ZipFile(ad5x_04) as zf:
        cfg_04 = json.loads(zf.read("Metadata/project_settings.config"))
    assert cfg_04["min_layer_height"] == ["0.04"]
    assert has_machine_layer_minimum(cfg_04, slicer_id="FlashStudio")
    assert "min_layer_height" in cfg_04["different_settings_to_system"][3].split(";")

    guider = tmp_path / "guider3_ultra.3mf"
    w_guider = bambu_3mf_writer.BambuStudio3MFWriter(
        str(guider),
        printer_id="FlashStudio:flashforge:flashforge-guider-3-ultra",
        slicer="FlashStudio",
        nozzle_size="0.4",
        device_profile_id="FlashStudio:flashforge:flashforge-guider-3-ultra:0.4",
        enable_wipe_tower_auto_placement=False,
    )
    w_guider.add_mesh(trimesh.creation.box((12, 12, 0.48)), "White", (255, 255, 255))
    w_guider.add_mesh(trimesh.creation.box((6, 6, 0.48)), "Red", (220, 20, 60))
    w_guider.export()
    with ZipFile(guider) as zf:
        cfg_guider = json.loads(zf.read("Metadata/project_settings.config"))
    assert "single_extruder_multi_material" in cfg_guider["different_settings_to_system"][3].split(";")


def test_cross_slicer_exports_normalize_qidi_prusa_anycubic_snapmaker_and_rect_tower(tmp_path) -> None:
    import json
    from zipfile import ZipFile
    import trimesh
    from utils.fatcat_metadata import preserve_cross_slicer_project_compatibility

    # 1. QIDI Q2: rear-chute tower flags + [chamber_temperature] macro compatibility
    qidi_path = tmp_path / "qidi_q2_4c.3mf"
    w_qidi = bambu_3mf_writer.BambuStudio3MFWriter(
        str(qidi_path),
        printer_id="qidi-q2",
        slicer="QIDIStudio",
        nozzle_size="0.4",
        device_profile_id="QIDIStudio:qidi:q2:0.4",
    )
    for idx, (name, rgb) in enumerate((("White", (255, 255, 255)), ("Red", (200, 30, 30)))):
        box = trimesh.creation.box((20, 20, 0.48))
        box.apply_translation((10 + idx * 22, 10, 0.24))
        w_qidi.add_mesh(box, name, rgb)
    w_qidi.export()
    with ZipFile(qidi_path) as zf:
        qidi_cfg = json.loads(zf.read("Metadata/project_settings.config"))
    assert qidi_cfg["purge_in_prime_tower"] == "0"
    assert qidi_cfg["enable_filament_ramming"] == "0"
    assert "[chamber_temperatures]" not in qidi_cfg["machine_start_gcode"]
    assert "[chamber_temperature]" in qidi_cfg["machine_start_gcode"]
    qidi_machine_diffs = set(qidi_cfg["different_settings_to_system"][-1].split(";"))
    assert {"purge_in_prime_tower", "enable_filament_ramming", "machine_start_gcode"} <= qidi_machine_diffs

    # 2. Prusa Core One MMU3: G92 E0 in layer_gcode + Orca-readable project_settings.config sidecar
    prusa_path = tmp_path / "prusa_coreone_mmu3.3mf"
    w_prusa = bambu_3mf_writer.BambuStudio3MFWriter(
        str(prusa_path),
        printer_id="prusa-coreone-mmu3",
        slicer="PrusaSlicer",
        nozzle_size="0.4",
        device_profile_id="PrusaSlicer:prusa-coreone-mmu3:0.4",
        build_plate_id="prusa-sheet:satin",
    )
    for idx, (name, rgb) in enumerate((("White", (255, 255, 255)), ("Red", (200, 30, 30)))):
        box = trimesh.creation.box((20, 20, 0.48))
        box.apply_translation((10 + idx * 22, 10, 0.24))
        w_prusa.add_mesh(box, name, rgb)
    w_prusa.export()
    with ZipFile(prusa_path) as zf:
        assert "Metadata/model_settings.config" not in zf.namelist()
        prusa_json = json.loads(zf.read("Metadata/PrusaSlicer3_project.json"))
        prusa_compat = json.loads(zf.read("Metadata/project_settings.config"))
    prusa_prn = prusa_json["config_containers"][0]["configuration"]["printer_settings"]
    assert prusa_prn["use_relative_e_distances"] is True
    assert "G92 E0" in prusa_prn["layer_gcode"]
    assert prusa_compat["use_relative_e_distances"] == "1"
    assert "G92 E0" in prusa_compat["layer_change_gcode"]

    # Non-Prusa Marlin relative-E fallback also receives G92 E0
    marlin_rel = {
        "gcode_flavor": "marlin2",
        "use_relative_e_distances": "1",
        "layer_change_gcode": ";AFTER_LAYER_CHANGE",
        "different_settings_to_system": ["layer_height", "filament_colour", ""],
    }
    preserve_cross_slicer_project_compatibility(marlin_rel, slicer_id="OrcaSlicer")
    assert marlin_rel["layer_change_gcode"].endswith("\nG92 E0")
    assert "layer_change_gcode" in marlin_rel["different_settings_to_system"][-1].split(";")

    # 3. Anycubic Kobra 3 V2: retraction_distances_when_cut normalized into [10, 18]
    anycubic_path = tmp_path / "anycubic_kobra3v2.3mf"
    w_any = bambu_3mf_writer.BambuStudio3MFWriter(
        str(anycubic_path),
        printer_id="anycubic-kobra-3-v2",
        slicer="AnycubicSlicerNext",
        nozzle_size="0.4",
        device_profile_id="AnycubicSlicerNext:anycubic:anycubic-kobra-3-v2:0.4",
        build_plate_id="textured-pei-plate",
    )
    w_any.add_mesh(trimesh.creation.box((20, 20, 0.48)), "White", (255, 255, 255))
    w_any.add_mesh(trimesh.creation.box((10, 10, 0.48)), "Blue", (20, 60, 200))
    w_any.export()
    with ZipFile(anycubic_path) as zf:
        any_cfg = json.loads(zf.read("Metadata/project_settings.config"))
    assert all(10.0 <= float(v) <= 18.0 for v in any_cfg["retraction_distances_when_cut"])
    assert "retraction_distances_when_cut" in any_cfg["different_settings_to_system"][3].split(";")

    # 4. Snapmaker U1: chamber_cooling_mode replaced with portable chamber_temperature branches
    snap_path = tmp_path / "snapmaker_u1.3mf"
    w_snap = bambu_3mf_writer.BambuStudio3MFWriter(
        str(snap_path),
        printer_id="snapmaker-u1",
        slicer="SnapmakerOrca",
        nozzle_size="0.4",
        device_profile_id="SnapmakerOrca:snapmaker:snapmaker-u1:0.4",
        build_plate_id="textured-pei-plate",
    )
    w_snap.add_mesh(trimesh.creation.box((20, 20, 0.48)), "White", (255, 255, 255))
    w_snap.add_mesh(trimesh.creation.box((10, 10, 0.48)), "Yellow", (240, 220, 30))
    w_snap.export()
    with ZipFile(snap_path) as zf:
        snap_cfg = json.loads(zf.read("Metadata/project_settings.config"))
    assert "chamber_cooling_mode" not in snap_cfg["machine_start_gcode"]
    assert "chamber_temperature[initial_extruder]" in snap_cfg["machine_start_gcode"]
    assert "machine_start_gcode" in snap_cfg["different_settings_to_system"][-1].split(";")

    # 5. Bambu rectangular wipe-tower fallback writes Orca-compatible wipe_tower_wall_type=rectangle
    rect_path = tmp_path / "p1s_rect_tower.3mf"
    w_rect = bambu_3mf_writer.BambuStudio3MFWriter(
        str(rect_path),
        printer_id="bambu-p1s",
        slicer="BambuStudio",
        nozzle_size="0.4",
        device_profile_id="BambuStudio:bbl:bambu-lab-p1s:0.4",
        build_plate_id="textured-pei-plate",
    )
    for idx, (name, rgb) in enumerate((
        ("White", (255, 255, 255)), ("Cyan", (0, 134, 214)), ("Magenta", (236, 0, 140)),
        ("Green", (0, 174, 66)), ("Yellow", (244, 238, 42)), ("Black", (0, 0, 0)),
    )):
        box = trimesh.creation.box((191.5, 191.5, 0.2))
        box.apply_translation((95.75, 95.75, 0.1 + idx * 0.2))
        w_rect.add_mesh(box, name, rgb)
    w_rect.export()
    with ZipFile(rect_path) as zf:
        rect_cfg = json.loads(zf.read("Metadata/project_settings.config"))
    assert rect_cfg["prime_tower_rib_wall"] == "0"
    assert rect_cfg["wipe_tower_wall_type"] == "rectangle"
    assert {"prime_tower_rib_wall", "wipe_tower_wall_type"} <= set(
        rect_cfg["different_settings_to_system"][0].split(";"),
    )


