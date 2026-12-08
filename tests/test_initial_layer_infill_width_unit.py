"""Check the first-layer infill width written to native slicer projects."""

import json
from pathlib import Path
from zipfile import ZipFile

import pytest
import trimesh

from config import ModelingMode
from core.machine_registry import load_machine_registry
from utils.bambu_3mf_writer import BambuStudio3MFWriter


def _registered_devices():
    registry = load_machine_registry(Path(__file__).resolve().parents[1] / "machine_registry" / "registry.json")
    return [device for device in registry.devices_by_id.values() if device.nozzle_size in {"0.2", "0.4"}]


@pytest.mark.parametrize("device", _registered_devices(), ids=lambda device: device.device_profile_id)
def test_native_preset_only_overrides_supported_first_layer_infill_field(tmp_path, device):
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
    infill = "initial_layer_infill_line_width"
    tower = "prime_tower_line_width"
    assert (infill in project) == (infill in native)
    assert (tower in project) == (tower in native)
    assert project.get(tower) == native.get(tower)
    if infill in native:
        assert project[infill] == {"0.2": "0.25", "0.4": "0.42"}[device.nozzle_size]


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
    assert project["prime_tower_line_width"] == factory_tower_width
