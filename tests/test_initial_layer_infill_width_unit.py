"""Check the first-layer infill width written to native slicer projects."""

import json
from pathlib import Path
from zipfile import ZipFile

import pytest
import trimesh

from config import ModelingMode
from core.machine_registry import load_machine_registry
from utils.bambu_3mf_writer import BambuStudio3MFWriter


_INFILL = "initial_layer_infill_line_width"
_TOWER = "prime_tower_line_width"


def _registered_devices():
    registry = load_machine_registry(Path(__file__).resolve().parents[1] / "machine_registry" / "registry.json")
    return [device for device in registry.devices_by_id.values() if device.nozzle_size in {"0.2", "0.4"}]


# One registered device per (slicer, nozzle, native preset declares the infill
# width, native preset declares the tower width) class observed in the
# registry. Composing all 140 native presets costs ~0.3 s per device, so the
# full sweep runs in the release gate (``scripts/run_full_tests.py``).
_REPRESENTATIVE_DEVICES: list[tuple[str, bool, bool]] = [
    ("AnycubicSlicerNext:anycubic:anycubic-kobra-3:0.2", False, False),
    ("AnycubicSlicerNext:anycubic:anycubic-kobra-1:0.4", False, False),
    ("BambuStudio:bbl:bambu-lab-a1:0.2", True, True),
    ("BambuStudio:bbl:bambu-lab-a1:0.4", True, True),
    ("ElegooSlicer:elegoo:elegoo-centauri:0.2", False, False),
    ("ElegooSlicer:elegoo:elegoo-centauri:0.4", False, False),
    ("FlashStudio:flashforge:flashforge-ad5x:0.4", False, False),
    ("OrcaSlicer:elegoo:elegoo-centauri:0.2", False, False),
    ("OrcaSlicer:bbl:bambu-lab-a1:0.2", True, False),
    ("OrcaSlicer:elegoo:elegoo-centauri:0.4", False, False),
    ("OrcaSlicer:bbl:bambu-lab-a1:0.4", True, False),
    ("PrusaSlicer:prusa-coreone:0.4", False, False),
    ("QIDIStudio:qidi:q2:0.2", False, False),
    ("QIDIStudio:qidi:q2:0.4", False, False),
    ("SnapmakerOrca:snapmaker:snapmaker-u1:0.2", False, False),
    ("SnapmakerOrca:snapmaker:snapmaker-u1:0.4", False, False),
]


def _export_native_project(tmp_path, device):
    output = tmp_path / "first-layer.3mf"
    writer = BambuStudio3MFWriter(
        str(output), printer_id=device.machine_profile_id, slicer=device.slicer_id,
        nozzle_size=device.nozzle_size, device_profile_id=device.device_profile_id,
        enable_wipe_tower_auto_placement=False,
    )
    writer.add_mesh(trimesh.creation.box((15, 15, 1)), "White", (230, 230, 230))
    native = writer._get_base_config_template()
    writer.export()

    part = (
        "Metadata/PrusaSlicer3_project.json" if device.slicer_id == "PrusaSlicer"
        else "Metadata/project_settings.config"
    )
    with ZipFile(output) as package:
        project = json.loads(package.read(part))
    return native, project


def _assert_only_supported_infill_field_is_overridden(device, native, project):
    if device.slicer_id == "BambuStudio":
        assert project["print_settings_id"] == native["default_print_profile"]
        overrides = project["different_settings_to_system"][0].split(";")
        assert (_INFILL in overrides) == (native[_INFILL] != project[_INFILL])
    assert (_INFILL in project) == (_INFILL in native)
    assert (_TOWER in project) == (_TOWER in native)
    assert project.get(_TOWER) == native.get(_TOWER)
    if _INFILL in native:
        assert project[_INFILL] == {"0.2": "0.25", "0.4": "0.42"}[device.nozzle_size]


@pytest.mark.parametrize(
    ("device_profile_id", "declares_infill", "declares_tower"),
    _REPRESENTATIVE_DEVICES,
    ids=[row[0] for row in _REPRESENTATIVE_DEVICES],
)
def test_native_preset_only_overrides_supported_first_layer_infill_field(
    tmp_path, device_profile_id, declares_infill, declares_tower,
):
    device = {d.device_profile_id: d for d in _registered_devices()}[device_profile_id]
    native, project = _export_native_project(tmp_path, device)
    assert (_INFILL in native, _TOWER in native) == (declares_infill, declares_tower)
    _assert_only_supported_infill_field_is_overridden(device, native, project)


def test_representative_devices_cover_every_registered_slicer_and_nozzle():
    registered = {(d.slicer_id, d.nozzle_size) for d in _registered_devices()}
    chosen = {
        (device_id.split(":", 1)[0], device_id.rsplit(":", 1)[1])
        for device_id, _, _ in _REPRESENTATIVE_DEVICES
    }
    assert chosen == registered


@pytest.mark.release
@pytest.mark.parametrize("device", _registered_devices(), ids=lambda device: device.device_profile_id)
def test_every_registered_native_preset_only_overrides_supported_infill_field(tmp_path, device):
    native, project = _export_native_project(tmp_path, device)
    _assert_only_supported_infill_field_is_overridden(device, native, project)


@pytest.mark.parametrize("printer", ["p3c", "h3c"])
@pytest.mark.parametrize(
    ("nozzle", "infill_width", "factory_tower_width"),
    [("0.2", "0.25", "0.6"), ("0.4", "0.42", "0.8")],
)
def test_bambu_project_aligns_first_layer_infill_and_preserves_factory_tower(
    tmp_path, printer, nozzle, infill_width, factory_tower_width,
):
    output = tmp_path / "first-layer.3mf"
    writer = BambuStudio3MFWriter(
        str(output), printer_id=f"bambu-{printer}", slicer="BambuStudio",
        nozzle_size=nozzle, device_profile_id=f"BambuStudio:bbl:bambu-lab-{printer}:{nozzle}",
    )
    writer.add_mesh(trimesh.creation.box((15, 15, 1)), "White", (230, 230, 230))
    writer.export()

    with ZipFile(output) as package:
        project = json.loads(package.read("Metadata/project_settings.config"))
    assert project["initial_layer_infill_line_width"] == project["initial_layer_line_width"] == infill_width
    assert project["print_settings_id"] == project["default_print_profile"]
    assert _INFILL in project["different_settings_to_system"][0].split(";")
    assert project["prime_tower_line_width"] == factory_tower_width


@pytest.mark.parametrize(
    ("nozzle", "wall_width", "infill_width", "factory_tower_width"),
    [("0.2", "0.22", "0.25", "0.6"), ("0.4", "0.42", "0.42", "0.8")],
)
def test_native_svg_project_uses_nozzle_first_layer_infill_width(
    tmp_path, monkeypatch, nozzle, wall_width, infill_width, factory_tower_width,
):
    from core.converter import convert_image_to_3d

    monkeypatch.setattr("config.MODELS_DIR", str(tmp_path))
    svg = tmp_path / "first-layer.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40">'
        '<rect width="40" height="40" fill="#ffffff"/></svg>',
        encoding="utf-8",
    )
    lut = tmp_path / "palette.json"
    lut.write_text(json.dumps({
        "palette": {
            "White": {"material": "PLA", "hex_color": "#ffffff", "color_name": "White"},
        },
        "max_color_layers": 5,
        "layer_height_mm": 0.08,
        "layer_order": "Top2Bottom",
        "entries": [{"rgb": [255, 255, 255], "recipe": [0] * 5}],
    }), encoding="utf-8")

    output, _, _, message, _ = convert_image_to_3d(
        image_path=str(svg), lut_path=str(lut), target_width_mm=20,
        spacer_thick=1.2, structure_mode="Single-sided", color_mode="Merged",
        add_loop=False, loop_width=5, loop_length=20, loop_hole=3, loop_pos="Top",
        modeling_mode=ModelingMode.VECTOR, slicer="BambuStudio", printer_id="bambu-p3c",
        nozzle_size=nozzle, device_profile_id=f"BambuStudio:bbl:bambu-lab-p3c:{nozzle}",
    )

    assert output is not None, message
    with ZipFile(output) as package:
        project = json.loads(package.read("Metadata/project_settings.config"))
    assert project["initial_layer_line_width"] == wall_width
    assert project["initial_layer_infill_line_width"] == infill_width
    assert project["print_settings_id"] == project["default_print_profile"]
    assert _INFILL in project["different_settings_to_system"][0].split(";")
    assert project["prime_tower_line_width"] == factory_tower_width


@pytest.mark.parametrize(
    ("nozzle", "expected_vector", "expected_line", "expected_initial"),
    [
        ("0.2", "0.22", "0.22", "0.25"),
        ("0.25", "0.27", "0.27", "0.27"),
        ("0.4", "0.42", "0.42", "0.42"),
        ("0.6", "0.62", "0.62", "0.62"),
        ("0.8", "0.82", "0.82", "0.82"),
        ("-0.4", "0.42", "0.42", "0.42"),
        ("nan", "0.42", "0.42", "0.42"),
    ],
)
def test_all_nozzle_diameters_resolve_consistent_line_and_initial_widths(
    nozzle: str,
    expected_vector: str,
    expected_line: str,
    expected_initial: str,
) -> None:
    from core.machine_process_overlay import build_lumina_process_settings
    from core.print_layers import resolve_vector_line_width_mm

    assert resolve_vector_line_width_mm(nozzle) == expected_vector
    process = build_lumina_process_settings({}, nozzle_size=nozzle, slicer_id="BambuStudio")
    assert process["line_width"] == expected_line
    assert process["initial_layer_line_width"] == expected_initial


def test_align_native_initial_layer_infill_width_handles_quarter_and_large_nozzles() -> None:
    from core.machine_process_overlay import align_native_initial_layer_infill_width

    quarter = {"initial_layer_infill_line_width": "0.25", "different_settings_to_system": ["layer_height"]}
    align_native_initial_layer_infill_width(quarter, "0.25", "FlashStudio")
    assert quarter["initial_layer_infill_line_width"] == "0.27"
    assert _INFILL in quarter["different_settings_to_system"][0].split(";")

    large = {"initial_layer_infill_line_width": "0.62", "different_settings_to_system": ["layer_height"]}
    align_native_initial_layer_infill_width(large, "0.6", "BambuStudio")
    assert large["initial_layer_infill_line_width"] == "0.62"
    assert _INFILL not in large["different_settings_to_system"][0].split(";")

    mismatch_large = {"initial_layer_infill_line_width": "0.75", "different_settings_to_system": ["layer_height"]}
    align_native_initial_layer_infill_width(mismatch_large, "0.8", "OrcaSlicer")
    assert mismatch_large["initial_layer_infill_line_width"] == "0.82"
    assert _INFILL in mismatch_large["different_settings_to_system"][0].split(";")

    untouched = {"initial_layer_infill_line_width": "0.42", "different_settings_to_system": ["layer_height"]}
    for invalid in ("0", "-0.2", float("nan"), float("inf")):
        align_native_initial_layer_infill_width(untouched, invalid, "BambuStudio")
    assert untouched["initial_layer_infill_line_width"] == "0.42"
    assert _INFILL not in untouched["different_settings_to_system"][0].split(";")

