"""Export real 3MFs without depending on other machines' source files."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import zipfile
import xml.etree.ElementTree as ET

import fatcat_metadata as fatcat
import pytest
import trimesh

from utils.bambu_3mf_writer import BambuStudio3MFWriter
from utils.fatcat_metadata import native_project_source_catalog
from core.export_material_selection import resolve_export_material_selection
from types import SimpleNamespace


@pytest.mark.slow
@pytest.mark.parametrize("machine", ["p2s", "x2d"])
def test_export_with_unrelated_machine_sources_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, machine: str,
) -> None:
    package = Path(fatcat.__file__).parent
    shutil.copytree(package / "fatcat_metadata_data", tmp_path / "fatcat_metadata_data")
    monkeypatch.setattr(fatcat, "__file__", str(tmp_path / Path(fatcat.__file__).name))
    native_project_source_catalog.cache_clear()
    sources = tmp_path / "fatcat_metadata_data/native_project_sources/profiles/BambuStudio/BBL/machine"
    for name in ("Bambu Lab H2D Pro 0.4 nozzle template wrapping_detection_gcode.json",
                 "Bambu Lab A1 mini 0.4 nozzle template machine_start_gcode.json"):
        (sources / name).unlink()
    selection = resolve_export_material_selection(
        {"printer_id": "bambu-p2s" if machine == "p2s" else "bambu-lab-x2d",
         "slicer": "BambuStudio", "nozzle_size": "0.4",
         "device_profile_id": f"BambuStudio:bbl:bambu-lab-{machine}:0.4",
         "build_plate_id": "textured-pei-plate", "color_mode": "4-Color (RYBW)"},
        source_context={"lut_metadata": SimpleNamespace(palette=[], extensions={})},
    )
    assert selection["ready"]
    assert selection["device_profile_id"] == f"BambuStudio:bbl:bambu-lab-{machine}:0.4"
    output = tmp_path / f"{machine}.3mf"
    writer = BambuStudio3MFWriter(
        str(output), printer_id="bambu-p2s" if machine == "p2s" else "bambu-lab-x2d",
        slicer="BambuStudio",
        nozzle_size="0.4", device_profile_id=f"BambuStudio:bbl:bambu-lab-{machine}:0.4",
        build_plate_id="textured-pei-plate", watermark="",
    )
    writer.add_mesh(trimesh.creation.box(extents=(10, 10, 1)), "PLA red", (255, 0, 0))
    second = trimesh.creation.box(extents=(10, 10, 1))
    second.apply_translation((12, 0, 0))
    writer.add_mesh(second, "PLA blue", (0, 0, 255))
    assert writer.export() == str(output)
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None
        settings = json.loads(archive.read("Metadata/project_settings.config"))
        assert settings["printer_settings_id"] == f"Bambu Lab {machine.upper()} 0.4 nozzle"
        assert settings["printer_model"] == f"Bambu Lab {machine.upper()}"
        assert settings["nozzle_diameter"] == ["0.4"] * (2 if machine == "x2d" else 1)
        assert len(settings["machine_start_gcode"]) > 100
        assert {"#FF0000", "#0000FF"}.issubset(settings["filament_colour"])
        models = [ET.fromstring(archive.read(name)) for name in archive.namelist()
                  if name.startswith("3D/") and name.endswith(".model")]
        assert sum(len(model.findall(".//{*}triangle")) for model in models) >= 24
    native_project_source_catalog.cache_clear()


@pytest.mark.parametrize(
    ("machine", "slots", "capacity"),
    [("p3c", 8, 23), ("p3c", 24, 23), ("h3c", 10, 25), ("h3c", 26, 25)],
)
def test_supertack_material_capacity(tmp_path: Path, machine: str, slots: int, capacity: int) -> None:
    device = dict(printer_id=f"bambu-{machine}", slicer="BambuStudio", nozzle_size="0.4",
                  device_profile_id=f"BambuStudio:bbl:bambu-lab-{machine}:0.4",
                  build_plate_id="supertack-plate")
    palette = [SimpleNamespace(color=f"PLA {i}", material="PLA", hex_color=f"#{i * 9:02X}3060")
               for i in range(slots - 1)]
    selection = resolve_export_material_selection(
        {**device, "enable_coating": True, "coating_height_mm": 0.08},
        source_context={"lut_metadata": SimpleNamespace(palette=palette)},
    )
    if slots > capacity:
        assert selection["ready"] is False
        issue, = selection["issues"]
        assert issue["code"] == "tool_capacity_exceeded"
        assert issue["material_index"] is None
        return

    assert selection["ready"] is True
    assert selection["issues"] == []
    names = [entry.color for entry in palette] + ["Coating"]
    assert [slot["name"] for slot in selection["materials"]] == names
    colors = [entry.hex_color for entry in palette] + ["#C8C8C8"]
    output = tmp_path / "coated.3mf"
    writer = BambuStudio3MFWriter(str(output), material_types=dict.fromkeys(names, "PLA"), **device)
    for index, (name, color) in enumerate(zip(names, colors)):
        mesh = trimesh.creation.box((4, 4, 1))
        mesh.apply_translation((5 * index, 0, 0))
        writer.add_mesh(mesh, name, tuple(bytes.fromhex(color[1:])))
    writer.export()
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None
        project = json.loads(archive.read("Metadata/project_settings.config"))
    assert "supertack" in project["curr_bed_type"].lower()
    assert project["filament_colour"] == colors
    assert project["filament_type"] == ["PLA"] * slots
