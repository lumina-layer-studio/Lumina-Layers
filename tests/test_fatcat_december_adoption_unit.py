"""Verify the public SDK catalog and the native P3C export contract."""

from datetime import date
from io import BytesIO
import json
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import fatcat_metadata
import pytest
import trimesh

from config import get_printer_profile
from core import custom_3mf_templates
from core.machine_registry import load_machine_registry
import utils.bambu_3mf_writer as exporter
from utils.merged_bambu_3mf_writer import MaterialSlot, MergedBambu3MFWriter, MergedItem
from utils.slicer_3mf_metadata import complete_native_metadata


SNAPSHOTS = {
    "BambuStudio": "02.09.02.62", "OrcaSlicer": "2.5.3", "QIDIStudio": "02.07.02.73",
    "ElegooSlicer": "1.5.3.5", "AnycubicSlicerNext": "2.0.0.7", "FlashStudio": "1.7.23",
    "SnapmakerOrca": "2.4.2", "PrusaSlicer": "3.0.0-alpha15",
}


def test_picker_matches_every_published_machine_and_nozzle():
    targets = fatcat_metadata.list_targets()["targets"]
    assert {row["slicer_id"]: row["application_version"] for row in targets} == SNAPSHOTS
    root = Path(__file__).resolve().parents[1] / "machine_registry"
    registry = load_machine_registry(root / "registry.json")
    for slicer, version in SNAPSHOTS.items():
        devices = [d for d in registry.devices_by_id.values() if d.slicer_id == slicer]
        sources = fatcat_metadata.list_machines(slicer, version)["sources"]
        assert sorted((d.source_profile_name, d.nozzle_size) for d in devices) == sorted(
            (row["source_machine_profile_name"], row["nozzle_uid"].removeprefix("nozzle:").removesuffix("mm"))
            for row in sources
        )


@pytest.mark.parametrize("nozzle", ["0.2", "0.4", "0.6", "0.8"])
def test_p3c_exports_native_inventory_and_single_assembly(tmp_path, monkeypatch, nozzle):
    profile = get_printer_profile("bambu-p3c")
    assert (profile.bed_width, profile.bed_depth, profile.bed_height) == (256, 256, 260)
    assert profile.nozzle_count == 7 and nozzle in profile.supported_nozzle_sizes
    output = tmp_path / "p3c.3mf"
    writer = exporter.BambuStudio3MFWriter(
        str(output), printer_id=profile.id, slicer="BambuStudio", nozzle_size=nozzle,
        device_profile_id=f"BambuStudio:bbl:bambu-lab-p3c:{nozzle}", build_plate_id="textured-pei-plate",
    )
    writer.add_mesh(trimesh.creation.box((5, 5, 1)), "Red", (220, 20, 30))
    native_xml = []
    original = exporter.compose_model_metadata

    def capture(project, request):
        description = original(project, request)
        part = next(p for p in description["parts"] if p["role"] == "model_settings")
        native_xml.append(part["content"].encode())
        # Exercise a nonzero offset as well as the ordinary writer's centered placement.
        placed = {**request, "offset_mm": [1.5, -2.75, 3.25]}
        probe = original(project, placed)
        model = next(p for p in probe["parts"] if p["role"] == "model_settings")
        before = model["content"].encode()
        root = ET.fromstring(before)
        item, = root.findall("assemble/assemble_item")
        assert len(root.findall("assemble")) == 1
        assert item.get("object_id") == str(request["assembly_id"])
        assert list(map(float, item.attrib["transform"].split())) == request["transform"]
        assert list(map(float, item.attrib["offset"].split())) == placed["offset_mm"]
        for _ in range(2):
            complete_native_metadata(probe, placed, {}, output_path=str(output), metadata_date=date(2026, 12, 2))
            assert model["content"].encode() == before
        return description

    monkeypatch.setattr(exporter, "compose_model_metadata", capture)
    writer.export()
    with ZipFile(output) as package:
        assert [package.read("Metadata/model_settings.config")] == native_xml
        project = json.loads(package.read("Metadata/project_settings.config"))
    assert project["printer_settings_id"] == f"Bambu Lab P3C {nozzle} nozzle"
    assert project["extruder_max_nozzle_count"] == project["extruder_nozzle_count"] == ["7"]
    assert project["extruder_nozzle_diameter"] == [nozzle] * 7
    assert project["extruder_nozzle_volume_type"] == ["Standard"] * 7


@pytest.mark.parametrize(("last_hotend", "installed"), [
    ("6", list("0123456")), (6, list("0123456")), (6, ["0", "6"]),
], ids=["string", "integer", "sparse-inventory"])
def test_p3c_imported_manual_routing_keeps_physical_hotends(tmp_path, monkeypatch, last_hotend, installed):
    options = dict(printer_id="bambu-p3c", slicer="BambuStudio", nozzle_size="0.4",
                   device_profile_id="BambuStudio:bbl:bambu-lab-p3c:0.4")
    base = tmp_path / "base.3mf"
    writer = exporter.BambuStudio3MFWriter(str(base), **options)
    materials = [("Red", (200, 30, 20)), ("White", (230, 230, 230))]
    meshes = []
    for index, (name, colour) in enumerate(materials):
        mesh = trimesh.creation.box((5, 5, 1))
        mesh.apply_translation((6 * index, 0, 0.5))
        meshes.append((mesh, name, colour))
        writer.add_mesh(mesh, name, colour)
    writer.export()
    with ZipFile(base) as package:
        source = json.loads(package.read("Metadata/project_settings.config"))
        model = package.read("3D/3dmodel.model")
    source.update(filament_map_mode="Nozzle Manual", filament_nozzle_map=[last_hotend, "0"],
                  filament_volume_map=["0", "0"], extruder_nozzle_count=[str(len(installed))],
                  extruder_nozzle_slot=installed, extruder_nozzle_volume_type=["Standard"] * len(installed),
                  extruder_nozzle_diameter=["0.4"] * len(installed))
    template = BytesIO()
    with ZipFile(template, "w") as package:
        package.writestr("Metadata/project_settings.config", json.dumps(source))
        package.writestr("3D/3dmodel.model", model)
    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: tmp_path / "templates")
    record = custom_3mf_templates.import_template(template.getvalue(), "SwapTek slots 7 and 1")
    output = tmp_path / "mapped.3mf"
    writer = exporter.BambuStudio3MFWriter(str(output), custom_3mf_template_id=record["id"], **options)
    for mesh, name, colour in meshes:
        writer.add_mesh(mesh, name, colour)
    writer.export()
    slots = tuple(MaterialSlot(index, name, "#%02X%02X%02X" % colour, "GFA00")
                  for index, (name, colour) in enumerate(materials))
    items = [MergedItem(source_filename=f"Piece {index}", source_3mf_path=output, slots=slots,
                        tx_mm=40 + 40 * index, ty_mm=50) for index in range(2)]
    merged = tmp_path / "merged.3mf"
    MergedBambu3MFWriter().write(items, merged, plate_width_mm=256, plate_depth_mm=256,
                                 enable_wipe_tower_auto_placement=False, printer_id="bambu-p3c")
    for path in (output, merged):
        with ZipFile(path) as package:
            final = json.loads(package.read("Metadata/project_settings.config"))
            plate = ET.fromstring(package.read("Metadata/model_settings.config")).find("plate")
        assert final["filament_nozzle_map"] == ["6", "0"]
        assert final["filament_map_mode"] == "Nozzle Manual"
        assert final["extruder_nozzle_slot"] == installed
        assert plate.find("metadata[@key='filament_map_mode']").get("value") == "Nozzle Manual"
        assert plate.find("metadata[@key='filament_maps']").get("value") == "1 1"

    # An invalid assignment in the second source must fail even when all its materials deduplicate.
    from core.errors import TemplateLayoutError

    broken = tmp_path / "broken.3mf"
    with ZipFile(output) as original, ZipFile(broken, "w") as changed:
        for member in original.infolist():
            data = original.read(member)
            if member.filename == "Metadata/project_settings.config":
                raw = json.loads(data)
                raw["filament_nozzle_map"][1] = 2.7 if len(installed) == 7 else 3
                data = json.dumps(raw).encode()
            changed.writestr(member, data)
    rejected = tmp_path / "rejected.3mf"
    with pytest.raises(TemplateLayoutError) as error:
        MergedBambu3MFWriter().write(
            [items[0], MergedItem("Broken piece", broken, slots, 80, 50)], rejected,
            plate_width_mm=256, plate_depth_mm=256, printer_id="bambu-p3c",
        )
    assert error.value.layout["material_position"] == 2
    assert error.value.layout["source_version"] == "02.09.02.62"
    assert error.value.layout["field"] == "filament_nozzle_map"
    assert not rejected.exists()
