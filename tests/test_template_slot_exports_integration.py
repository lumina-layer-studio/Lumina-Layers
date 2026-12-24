"""Real native packages retain material, variant and physical-nozzle identities."""

from __future__ import annotations

from io import BytesIO
import json
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import pytest
import trimesh

from core import custom_3mf_templates
from tests.template_slot_layout_fixtures import (
    project_values, synthetic_h2c_template, synthetic_p2s_template, template_payload,
)
from utils.bambu_3mf_writer import BambuStudio3MFWriter, export_scene_with_slicer_metadata


@pytest.fixture(params=[synthetic_p2s_template, synthetic_h2c_template], ids=["P2S", "H2C"])
def source(request, tmp_path, monkeypatch):
    project, variants, devices = request.param()
    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: tmp_path / "templates")
    record = custom_3mf_templates.import_template(template_payload(project), "Synthetic native template")
    return project, variants, devices, record["id"]


def _device(project):
    return {"slicer": "BambuStudio", "printer_id": "bambu-" + project["printer_model"].split()[-1].lower(),
            "nozzle_size": "0.4"}


def _assert_projection(final, original, variants, devices, slots):
    assert final["filament_settings_id"] == [original["filament_settings_id"][i] for i in slots]
    for field in ("filament_flow_ratio", "nozzle_temperature", "nozzle_temperature_initial_layer",
                  "filament_adaptive_volumetric_speed", "filament_extruder_variant"):
        assert final[field] == project_values(original[field], variants, slots), field
    assert final["filament_self_index"] == [str(i + 1) for i, slot in enumerate(slots) for _ in range(variants[slot])]
    for field, widths in devices.items():
        assert final[field] == project_values(original[field], widths, slots), field
    count, target = len(variants), len(slots)
    # A separate N×N transition plane belongs to each physical print head.
    heads = len(original["nozzle_diameter"])
    assert len(final["flush_volumes_matrix"]) == heads * target * target
    assert final["flush_volumes_matrix"] == [
        original["flush_volumes_matrix"][head * count * count + row * count + column]
        for head in range(heads) for row in slots for column in slots
    ]
    assert final["flush_volumes_vector"] == project_values(original["flush_volumes_vector"], [2] * count, slots)
    assert final["nozzle_diameter"] == original["nozzle_diameter"]
    assert final["printer_extruder_variant"] == original["printer_extruder_variant"]
    assert not any(key.startswith("_lumina_template_") for key in final)


@pytest.mark.parametrize("compact", [False, True], ids=["full-palette", "reordered-tail"])
def test_real_template_export_keeps_coating_and_every_native_axis(source, tmp_path, compact):
    project, variants, devices, template_id = source
    count = len(variants)
    selected = [count - 1, 0] if compact else list(range(count))
    names = ["Coating" if slot == count - 1 else f"Optical {slot}" for slot in selected]
    colours = {name: tuple(bytes.fromhex(project["filament_colour"][slot][1:])) for name, slot in zip(names, selected)}
    output = tmp_path / "template.3mf"
    writer = BambuStudio3MFWriter(
        str(output), **_device(project), custom_3mf_template_id=template_id,
        preserve_template_filament_slots=False if compact else True,
        enable_wipe_tower_auto_placement=False, enable_base_layer_height_modifier=False,
    )
    writer._set_project_palette(names, colours, dict(zip(names, selected)))
    for index, name in enumerate(names):
        mesh = trimesh.creation.box(extents=(4, 4, .08))
        mesh.apply_translation((index * 5, 0, .04))
        writer.add_mesh(mesh, name, colours[name])
    writer.export()
    with ZipFile(output) as package:
        assert package.testzip() is None
        final = json.loads(package.read("Metadata/project_settings.config"))
        model = ET.fromstring(package.read("Metadata/model_settings.config"))
    _assert_projection(final, project, variants, devices, selected)
    coating = next(part for part in model.findall(".//part")
                   if part.find("metadata[@key='name']").get("value") == "Coating")
    assert coating.find("metadata[@key='extruder']").get("value") == str(names.index("Coating") + 1)


def test_separate_backing_uses_original_coating_slot_not_local_palette_index(source, tmp_path):
    project, variants, devices, template_id = source
    count = len(variants)
    optical_names = [f"Optical {slot}" for slot in range(count - 1)]
    colours = {name: tuple(bytes.fromhex(project["filament_colour"][slot][1:]))
               for slot, name in enumerate([*optical_names, "Coating"])}
    scene = trimesh.Scene()
    for name, height, z, backing in ((optical_names[0], .4, .28, False),
                                     (optical_names[1], 1.0, .98, True), ("Coating", .08, .04, False)):
        mesh = trimesh.creation.box(extents=(4, 4, height))
        mesh.apply_translation((0, 0, z))
        mesh.metadata["bambu_material_name"] = name
        if backing:
            mesh.metadata["lumina_print_role"] = "backing"
        scene.add_geometry(mesh, geom_name=name)
    output = export_scene_with_slicer_metadata(
        scene, str(tmp_path / "plates.3mf"), list(scene.geometry), colours,
        **_device(project), custom_3mf_template_id=template_id,
        project_slot_names=optical_names, backing_output="separate_project",
        base_height_mm=1.0, color_height_mm=.48, coating_height_mm=.08,
        enable_wipe_tower_auto_placement=False, enable_base_layer_height_modifier=False,
    )
    with ZipFile(output) as plates:
        for name, selected in (("plate_1_model.3mf", [0, count - 1]), ("plate_2_backing.3mf", [1])):
            with ZipFile(BytesIO(plates.read(name))) as package:
                final = json.loads(package.read("Metadata/project_settings.config"))
                _assert_projection(final, project, variants, devices, selected)


@pytest.mark.parametrize("source_index", [-1, 99])
def test_invalid_explicit_source_slot_never_copies_the_first_material(source, tmp_path, source_index):
    from core.errors import TemplateLayoutError

    project, _variants, _devices, template_id = source
    output = tmp_path / "invalid-slot.3mf"
    writer = BambuStudio3MFWriter(
        str(output), **_device(project), custom_3mf_template_id=template_id,
        preserve_template_filament_slots=False, enable_wipe_tower_auto_placement=False,
    )
    writer._set_project_palette(["Coating"], {"Coating": (200, 200, 200)}, {"Coating": source_index})
    writer.add_mesh(trimesh.creation.box(), "Coating", (200, 200, 200))
    with pytest.raises(TemplateLayoutError) as failure:
        writer.export()
    assert failure.value.layout["field"] == "filament_source_slots"
    assert not output.exists()


@pytest.mark.parametrize("template_value", ["1", None, "0"])
def test_bambu_3series_custom_template_disables_mixed_color_sublayer(
    tmp_path, monkeypatch, template_value,
):
    template_path = tmp_path / "p3c-custom-template.3mf"
    seed_writer = BambuStudio3MFWriter(
        str(template_path), slicer="BambuStudio", printer_id="bambu-p3c", nozzle_size="0.4",
    )
    seed_writer.add_mesh(trimesh.creation.box(extents=(2, 2, 0.08)), "White", (255, 255, 255))
    seed_writer.export()

    patched_template = tmp_path / "p3c-custom-patched.3mf"
    with ZipFile(template_path, "r") as src, ZipFile(patched_template, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "Metadata/project_settings.config":
                cfg = json.loads(data.decode("utf-8"))
                if template_value is None:
                    cfg.pop("enable_mixed_color_sublayer", None)
                else:
                    cfg["enable_mixed_color_sublayer"] = template_value
                diffs = cfg.get("different_settings_to_system", [])
                if diffs and isinstance(diffs[0], str):
                    diffs[0] = ";".join(
                        k for k in diffs[0].split(";") if k and k != "enable_mixed_color_sublayer"
                    )
                data = json.dumps(cfg).encode("utf-8")
            dst.writestr(info, data)

    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: tmp_path / "templates")
    record = custom_3mf_templates.import_template(
        patched_template.read_bytes(), "P3C custom template",
    )
    output = tmp_path / "p3c-from-template.3mf"
    writer = BambuStudio3MFWriter(
        str(output),
        slicer="BambuStudio",
        printer_id="bambu-p3c",
        nozzle_size="0.4",
        custom_3mf_template_id=record["id"],
    )
    writer.add_mesh(trimesh.creation.box(extents=(2, 2, 0.08)), "White", (255, 255, 255))
    writer.export()
    with ZipFile(output) as archive:
        project = json.loads(archive.read("Metadata/project_settings.config"))
    process_overrides = set(project["different_settings_to_system"][0].split(";"))
    assert project["enable_mixed_color_sublayer"] == "0"
    assert "enable_mixed_color_sublayer" in process_overrides
