"""Native-saved user tuning crosses the real persistent-template boundary."""

from io import BytesIO
import json
from pathlib import Path
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import pytest
import trimesh
import numpy as np

from core import custom_3mf_templates
from fatcat_native_source_fixtures import NATIVE_SOURCE_VERSIONS
import utils.bambu_3mf_writer as writer_module
from utils.fatcat_metadata import compose_builtin_project_settings

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "fatcat"
SOURCE = FIXTURES / "bambu-p1s-02-user-tuned-native-template.3mf"


@pytest.mark.parametrize("case", [
    "system", "two-systems", "stock-printer", "unrestricted", "stale-parent", "wrong-nozzle",
    "mixed-types", "integer", "blank-name", "bambu-import", "bambu-unrestricted",
])
def test_orca_251_seven_slot_export_preserves_scoped_rows_and_system_printer(tmp_path, monkeypatch, case):
    from utils.merged_bambu_3mf_writer import MaterialSlot, MergedBambu3MFWriter, MergedItem, read_merge_source_info

    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: tmp_path / "templates")
    colours = [(i * 21, 110, 170) for i in range(9)]
    materials = [{"name": f"Slot {i}", "colour": "#%02X%02X%02X" % rgb, "material_type": "PLA"}
                 for i, rgb in enumerate(colours)]
    request = {"project_source": "fatcat_native", "slicer_id": "OrcaSlicer",
               "application_version": NATIVE_SOURCE_VERSIONS["OrcaSlicer"], "machine_uid": "bambu-lab:p1s",
               "nozzle_uid": "nozzle:0.4mm", "source_materials": materials}
    native = json.loads(compose_builtin_project_settings(request)["project_settings_json"])
    # Fields shared by the saved 2.5.1 project format and the current P1S preset.
    fields = (
        "version", "printer_model", "printer_settings_id", "print_settings_id",
        "print_compatible_printers", "nozzle_diameter", "printable_area", "printable_height",
        "filament_settings_id", "filament_type", "filament_colour", "filament_multi_colour",
        "filament_self_index", "filament_extruder_variant", "different_settings_to_system",
    )
    source = {key: native[key] for key in fields}
    system_printer = source["printer_settings_id"]
    source["printer_settings_id"] = f"{system_printer} - custom"
    source["filament_settings_id"] = [f"Saved PLA {i}" for i in range(9)]
    source["inherits_group"] = ["", *[f"Parent {i}" for i in range(9)], system_printer]
    foreign = "Bambu Lab A1 0.4 nozzle"
    wrong_nozzle = "Bambu Lab P1S 0.6 nozzle"
    source["print_compatible_printers"] = {
        "system": [system_printer], "two-systems": [system_printer, foreign],
        "stock-printer": [system_printer, foreign], "unrestricted": [],
        "stale-parent": [foreign], "wrong-nozzle": [wrong_nozzle], "mixed-types": [system_printer, 7],
        "integer": [7], "blank-name": [system_printer, "  "],
        "bambu-import": [system_printer, foreign], "bambu-unrestricted": [],
    }[case]
    if case in {"stale-parent", "wrong-nozzle"}:
        source["inherits_group"][-1] = source["print_compatible_printers"][0]
    if case == "stock-printer":
        source["printer_settings_id"] = system_printer
        source["inherits_group"][-1] = ""
    source["flush_volumes_matrix"] = [str(0 if i == j else 100 + 9*i + j)
                                      for i in range(9) for j in range(9)]
    payload = BytesIO()
    with ZipFile(payload, "w") as package:
        package.writestr("Metadata/project_settings.config", json.dumps(source))
        producer = ('<metadata name="BambuStudio:3mfVersion">1</metadata><metadata name="Application">BambuStudio-02.09.02.62</metadata>'
                    if case.startswith("bambu-") else '<metadata name="OrcaSlicer">2.5.1</metadata>')
        package.writestr("3D/3dmodel.model", f'<model>{producer}</model>')
    record = custom_3mf_templates.import_template(payload.getvalue(), "Seven-slot selection", slicer_hint="OrcaSlicer")
    assert record["source_slicer"] == ("BambuStudio" if case.startswith("bambu-") else "OrcaSlicer")
    output = tmp_path / "seven.3mf"
    writer = writer_module.BambuStudio3MFWriter(
        str(output), printer_id="bambu-p1s", slicer="OrcaSlicer", nozzle_size="0.4",
        custom_3mf_template_id=record["id"], preserve_template_filament_slots=False,
    )
    for i in range(7):
        mesh = trimesh.creation.box((3, 3, 0.6))
        mesh.apply_translation((4*i, 0, 0.3))
        writer.add_mesh(mesh, materials[i]["name"], colours[i])
    writer.export()
    with ZipFile(output) as package:
        final = json.loads(package.read("Metadata/project_settings.config"))
    assert final["filament_settings_id"] == source["filament_settings_id"][:7]
    assert final["inherits_group"] == [*source["inherits_group"][:8], source["inherits_group"][-1]]
    assert len(final["different_settings_to_system"]) == 9
    assert final["filament_extruder_variant"] == source["filament_extruder_variant"][:14]
    assert final["flush_volumes_matrix"] == [source["flush_volumes_matrix"][9*i + j]
                                              for i in range(7) for j in range(7)]
    assert final["printer_settings_id"] == source["printer_settings_id"]
    expected = (source["print_compatible_printers"] if case in {"system", "two-systems", "stock-printer", "unrestricted"}
                else [source["printer_settings_id"]])
    assert final["print_compatible_printers"] == expected
    if not case.startswith("bambu-"):
        # Feed the original whitelist to the batch path independently of single-export cleanup.
        merge_source = tmp_path / "merge-input.3mf"
        with ZipFile(output) as original, ZipFile(merge_source, "w") as rewritten:
            for member in original.infolist():
                data = original.read(member)
                if member.filename == "Metadata/project_settings.config":
                    data = json.dumps({**final, "print_compatible_printers": source["print_compatible_printers"]}).encode()
                rewritten.writestr(member, data)
        _, raw_slots = read_merge_source_info(merge_source)
        slots = tuple(MaterialSlot(**slot) for slot in raw_slots)
        items = [MergedItem(f"piece-{i}", merge_source, slots, 50 + 80*i, 70) for i in range(2)]
        merged = tmp_path / "merged.3mf"
        MergedBambu3MFWriter().write(items, merged, plate_width_mm=256, plate_depth_mm=256,
                                     printer_id="bambu-p1s", enable_wipe_tower_auto_placement=False)
        with ZipFile(merged) as package:
            assert json.loads(package.read("Metadata/project_settings.config"))["print_compatible_printers"] == expected


def test_cross_slicer_merge_keeps_native_eligibility_and_source_identity_check(tmp_path):
    from unittest.mock import patch
    import utils.merged_bambu_3mf_writer as merger
    from utils.fatcat_metadata import select_metadata_target
    from utils.merged_bambu_3mf_writer import MaterialSlot, MergedBambu3MFWriter, MergedItem, read_merge_source_info

    original = tmp_path / "bambu.3mf"
    writer = writer_module.BambuStudio3MFWriter(str(original), printer_id="bambu-p1s", slicer="BambuStudio")
    writer.add_mesh(trimesh.creation.box((5, 5, 1)), "Red", (200, 30, 20))
    writer.export()
    source = tmp_path / "saved-bambu.3mf"
    with ZipFile(original) as before, ZipFile(source, "w") as after:
        for member in before.infolist():
            data = before.read(member)
            if member.filename == "Metadata/project_settings.config":
                native = json.loads(data)
                shared = {key: native[key] for key in (
                    "version", "printer_model", "printer_settings_id", "print_settings_id",
                    "nozzle_diameter", "printable_area", "printable_height", "filament_settings_id",
                    "filament_type", "filament_colour", "filament_self_index",
                )}
                system = shared["printer_settings_id"]
                derived = system + " - custom"
                shared.update(printer_settings_id=derived, inherits_group=["", "", system],
                              print_compatible_printers=[system, "Bambu Lab A1 0.4 nozzle"])
                data = json.dumps(shared).encode()
            after.writestr(member, data)
    target = select_metadata_target(slicer="OrcaSlicer", printer_id="bambu-p1s", nozzle_size="0.4",
                                    device_profile_id=None, build_plate_id=None)
    _, raw_slots = read_merge_source_info(source)
    item = MergedItem("Bambu piece", source, tuple(MaterialSlot(**s) for s in raw_slots), 50, 50)
    output = tmp_path / "orca.3mf"
    with patch.object(merger, "compose_model_metadata", wraps=merger.compose_model_metadata) as native:
        with pytest.raises(ValueError, match="source identity does not match target OrcaSlicer"):
            MergedBambu3MFWriter().write([item], output, metadata_target=target, printer_id="bambu-p1s",
                                         plate_width_mm=256, plate_depth_mm=256, enable_wipe_tower_auto_placement=False)
    assert native.call_args.args[0]["print_compatible_printers"] == [derived]
    assert not output.exists()


@pytest.fixture(autouse=True)
def public_four_colour_lut(tmp_path, monkeypatch):
    """These routing tests use a real local LUT, not a user's catalog install."""
    from config import ColorSystem, LUTMetadata, PaletteEntry
    from utils.lut_manager import LUTManager

    # A bare 1296-row NPY is a 6-colour table; state the RYBW palette instead.
    metadata = LUTMetadata(
        palette=[
            PaletteEntry(color=name, material="PLA Basic")
            for name in ColorSystem.get("4-Color (RYBW)")["slots"]
        ],
        color_mode="4-Color (RYBW)",
    )
    path = tmp_path / "four-colour.npz"
    np.savez(path, rgb=np.zeros((1024, 3), dtype=np.uint8),
             metadata_json=np.array(json.dumps(metadata.to_dict())))
    original = LUTManager.get_lut_path
    monkeypatch.setattr(LUTManager, "get_lut_path", classmethod(
        lambda cls, name: str(path) if name == "bambulab - bambulab_pla_basic_rybw" else original(name)
    ))


def test_material_preflight_rejects_palette_larger_than_imported_template(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from api.app import app

    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: tmp_path / "templates")
    record = custom_3mf_templates.import_template(SOURCE.read_bytes(), "Two slots")
    with TestClient(app) as client:
        response = client.post("/api/convert/export-materials", json={"params": {
            "printer_id": "bambu-p1s", "slicer": "BambuStudio", "nozzle_size": "0.2",
            "device_profile_id": "BambuStudio:bbl:bambu-lab-p1s:0.2",
            "custom_3mf_template_id": record["id"],
            "lut_name": "bambulab - bambulab_pla_basic_rybw", "color_mode": "4-Color (RYBW)",
        }})
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "template_slot_capacity"
    assert detail["required_slots"] == detail["target_slots"] == 4
    assert detail["available_slots"] == detail["source_slots"] == 2
    assert detail["field"] == "filament_settings_id"
    assert detail["source_slicer"] == "BambuStudio"


def test_direct_template_export_reports_capacity_before_queuing_meshes(tmp_path, monkeypatch):
    from core.errors import CoreValidationError

    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: tmp_path / "templates")
    record = custom_3mf_templates.import_template(SOURCE.read_bytes(), "Two slots")
    writer = writer_module.BambuStudio3MFWriter(
        str(tmp_path / "output.3mf"), printer_id="bambu-p1s", slicer="BambuStudio",
        nozzle_size="0.2", custom_3mf_template_id=record["id"],
        enable_wipe_tower_auto_placement=False,
    )
    for name, colour in (("White", (255, 255, 255)), ("Black", (0, 0, 0)), ("Blue", (0, 0, 255))):
        writer.add_mesh(trimesh.creation.box(), name, colour)
    monkeypatch.setattr(
        writer, "_queue_meshes",
        lambda *args: pytest.fail("Template capacity must be checked before queuing meshes"),
    )
    with pytest.raises(CoreValidationError) as error:
        writer.export()
    assert error.value.required_slots == 3
    assert error.value.available_slots == 2
    assert not (tmp_path / "output.3mf").exists()


@pytest.mark.parametrize("operation", ["compose_project_settings", "compose_model_metadata"])
def test_late_native_template_contract_error_preserves_source_and_palette(tmp_path, monkeypatch, operation):
    import fatcat_metadata as sdk
    from api.errors import to_http_exception
    from core.errors import TemplateLayoutError

    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: tmp_path / "templates")
    record = custom_3mf_templates.import_template(SOURCE.read_bytes(), "Two slots")
    writer = writer_module.BambuStudio3MFWriter(
        str(tmp_path / "output.3mf"), printer_id="bambu-p1s", slicer="BambuStudio",
        nozzle_size="0.2", custom_3mf_template_id=record["id"], enable_wipe_tower_auto_placement=False,
    )
    writer.add_mesh(trimesh.creation.box(), "White", (255, 255, 255))

    def invalid_native_field(*_):
        raise ValueError("invalid filament_colour projection")

    monkeypatch.setattr(sdk, operation, invalid_native_field)
    with pytest.raises(TemplateLayoutError) as failure:
        writer.export()
    response = to_http_exception(failure.value, "template")
    assert response.status_code == 422
    assert response.detail["field"] == "filament_colour"
    assert response.detail["source_slicer"] == record["source_slicer"]
    assert response.detail["source_version"] == record["source_version"]
    assert (response.detail["source_slots"], response.detail["target_slots"]) == (2, 1)
    assert not (tmp_path / "output.3mf").exists()


def test_native_template_hardware_mismatch_is_a_structured_422(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from api.app import app

    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: tmp_path / "templates")
    record = custom_3mf_templates.import_template(SOURCE.read_bytes(), "P1S 0.2")
    with TestClient(app) as client:
        response = client.post("/api/convert/export-materials", json={"params": {
            "printer_id": "bambu-p1s", "slicer": "BambuStudio", "nozzle_size": "0.4",
            "custom_3mf_template_id": record["id"], "lut_name": "bambulab - bambulab_pla_basic_rybw",
        }})
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "template_hardware_mismatch"
    assert detail["field"] == "nozzle_diameter"
    assert detail["source_slicer"] == record["source_slicer"]
    assert detail["source_version"] == record["source_version"]


def test_material_preflight_counts_actual_preview_slots_instead_of_ui_color_mode(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from api.app import app
    from api.dependencies import get_session_store
    from api.session_store import SessionStore
    from config import ColorSystem
    from utils.lut_manager import LUTManager

    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: tmp_path / "templates")
    record = custom_3mf_templates.import_template(SOURCE.read_bytes(), "Two slots")
    store = SessionStore()
    session_id = store.create()
    store.put(session_id, "lut_path", LUTManager.get_lut_path("bambulab - bambulab_pla_basic_rybw"))
    colour_config = ColorSystem.get("6-Color")
    store.put(session_id, "preview_cache", {
        "slot_names": colour_config["slots"],
        "preview_colors": colour_config["preview"],
        "color_conf": colour_config,
    })
    monkeypatch.setitem(app.dependency_overrides, get_session_store, lambda: store)

    try:
        with TestClient(app) as client:
            response = client.post("/api/convert/export-materials", json={
                "session_id": session_id,
                "params": {
                    "printer_id": "bambu-p1s", "slicer": "BambuStudio", "nozzle_size": "0.2",
                    "device_profile_id": "BambuStudio:bbl:bambu-lab-p1s:0.2",
                    "custom_3mf_template_id": record["id"],
                    "lut_name": "bambulab - bambulab_pla_basic_rybw",
                    "color_mode": "4-Color (RYBW)",
                },
            })
        assert response.status_code == 422, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "template_slot_capacity"
        assert detail["required_slots"] == 6
        assert detail["available_slots"] == 2
    finally:
        store.clear_all()


def test_material_facts_keep_cached_order_before_virtual_materials_and_coating():
    from core.export_material_selection import _source_materials
    from utils.lut_manager import LUTManager

    materials = _source_materials(
        {"color_mode": "4-Color (RYBW)", "enable_coating": True},
        {
            "lut_path": LUTManager.get_lut_path("bambulab - bambulab_pla_basic_rybw"),
            "slot_names": ["Blue", "White", "Red", "Yellow"],
            "preview_colors": {
                0: [10, 20, 30, 255], 1: [240, 241, 242, 255],
                2: [210, 20, 30, 255], 3: [230, 220, 20, 255],
            },
            "recipe_overrides": [{
                "region_id": "custom",
                "virtual_materials": [{"name": "Silver", "hex": "#8899AA"}],
            }],
        },
    )

    assert [material["name"] for material in materials] == [
        "Blue", "White", "Red", "Yellow", "Silver", "Coating",
    ]
    assert [material["colour"] for material in materials] == [
        "#0A141E", "#F0F1F2", "#D2141E", "#E6DC14", "#8899AA", "#C8C8C8",
    ]


def test_cached_six_colour_slots_keep_generation_material_types():
    from config import ColorSystem
    from core.export_material_selection import _source_materials
    from utils.lut_manager import LUTManager

    colours = ColorSystem.get("6-Color")
    materials = _source_materials(
        {"color_mode": "4-Color (RYBW)"},
        {
            "lut_path": LUTManager.get_lut_path("bambulab - bambulab_pla_basic_rybw"),
            "lut_metadata": None,
            "slot_names": colours["slots"],
            "preview_colors": colours["preview"],
            "color_conf": colours,
        },
    )

    assert [material["name"] for material in materials] == colours["slots"]
    assert [material["material_type"] for material in materials] == ["PLA Basic"] * 6


def test_used_slot_subset_does_not_drop_the_full_source_palette():
    from config import LUTMetadata, PaletteEntry
    from core.export_material_selection import _source_materials

    materials = _source_materials(
        {"color_mode": "4-Color (CMYW)"},
        {
            "lut_metadata": LUTMetadata(palette=[
                PaletteEntry(color=name, material="PLA Basic")
                for name in ("White", "Cyan", "Magenta", "Yellow")
            ]),
            "slot_names": ["White"],
            "preview_colors": {"White": [255, 255, 255, 255]},
        },
    )

    assert [material["name"] for material in materials] == ["White", "Cyan", "Magenta", "Yellow"]
    assert [material["material_type"] for material in materials] == ["PLA Basic"] * 4
    assert [material["colour"] for material in materials] == ["#FFFFFF", "#0086D6", "#EC008C", "#F4EE2A"]


def test_cached_lut_material_types_and_coating_follow_final_slot_names():
    from config import LUTMetadata, PaletteEntry
    from core.export_material_selection import _source_materials

    materials = _source_materials(
        {"enable_coating": True},
        {
            "lut_metadata": LUTMetadata(palette=[
                PaletteEntry(color="White", material="PETG"),
                PaletteEntry(color="Blue", material="PETG"),
            ]),
            "slot_names": ["Blue", "White"],
            "preview_colors": {0: [10, 20, 30, 255], 1: [240, 241, 242, 255]},
            "recipe_overrides": [{
                "region_id": "custom", "virtual_materials": [{"name": "Silver", "hex": "#8899AA"}],
            }],
        },
    )

    assert [(material["name"], material.get("material_type")) for material in materials] == [
        ("Blue", "PETG"), ("White", "PETG"), ("Silver", None), ("Coating", "PETG"),
    ]


def test_cached_archive_material_types_follow_names_after_reordering(monkeypatch):
    import numpy as np
    from core.export_material_selection import _source_materials
    from core.material_color_solver import MaterialParams

    archive_materials = [
        MaterialParams(
            name=name, directory_name=name, E=np.ones(3), k=np.ones(3),
            C0_white=np.ones(3), estimated_rgb=np.asarray(colour, dtype=np.uint8),
            material_type=kind,
        )
        for name, colour, kind in (
            ("White", (240, 241, 242), "PLA"), ("Blue", (10, 20, 30), "PETG"),
        )
    ]
    monkeypatch.setattr("core.export_material_selection.load_materials", lambda *args, **kwargs: archive_materials)

    materials = _source_materials(
        {"enable_coating": True},
        {
            "material_source": "material_archive", "selected_materials": ["White", "Blue"],
            "slot_names": ["Blue", "White"],
            "preview_colors": {0: [10, 20, 30, 255], 1: [240, 241, 242, 255]},
        },
    )

    assert [(material["name"], material["material_type"]) for material in materials] == [
        ("Blue", "PETG"), ("White", "PLA"), ("Coating", "PLA"),
    ]


@pytest.mark.parametrize("policy,count", [(None, 2), (False, 2), (False, 1)])
def test_native_saved_template_keeps_real_tuning_and_routes_new_geometry(tmp_path, monkeypatch, policy, count):
    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: tmp_path / "stored-templates")
    template = custom_3mf_templates.import_template(SOURCE.read_bytes(), "Bambu GUI tuned material")
    with ZipFile(SOURCE) as package:
        original = json.loads(package.read("Metadata/project_settings.config"))
    assert original["nozzle_temperature_initial_layer"][:2] == ["217", "220"]
    assert original["nozzle_temperature"][:2] == ["213", "220"]
    assert original["filament_flow_ratio"][:2] == ["0.93", "0.95"]
    assert original["filament_retraction_length"][:2] == ["0.61", "0.72"]

    output = tmp_path / "new-geometry.3mf"
    writer = writer_module.BambuStudio3MFWriter(
        str(output), printer_id="bambu-p1s", slicer="BambuStudio", nozzle_size="0.2",
        device_profile_id="BambuStudio:bbl:bambu-lab-p1s:0.2", build_plate_id="textured-pei-plate",
        custom_3mf_template_id=template["id"], preserve_template_filament_slots=policy,
        settings={"layer_height": "0.12", "initial_layer_print_height": "0.20"},
        enable_base_layer_height_modifier=False, enable_wipe_tower_auto_placement=False,
    )
    palette = [("White", (230, 240, 250)), ("PETG Black", (10, 20, 30))][:count]
    for name, colour in palette:
        writer.add_mesh(trimesh.creation.box(extents=(6, 5, 1.2)), name, colour)


    composer = writer_module.compose_project_settings
    requests = []

    def capture(source, request):
        requests.append(request)
        return composer(source, request)

    monkeypatch.setattr(writer_module, "compose_project_settings", capture)
    writer.export()
    assert len(requests) == 1
    assert requests[0]["material_mode"] == "preserve_template"
    assert requests[0]["preserve_source_material_settings"] is True
    assert "material_uids" not in requests[0]
    with ZipFile(output) as package:
        final = json.loads(package.read("Metadata/project_settings.config"))
        model = package.read("Metadata/model_settings.config").decode("utf-8")
    slots = 2 if policy is None else count
    for key in ("nozzle_temperature", "nozzle_temperature_initial_layer", "filament_flow_ratio", "filament_retraction_length"):
        assert final[key] == original[key][:slots * 2], key
    for key in ("filament_type", "filament_settings_id"):
        assert final[key] == original[key][:slots], key
    assert final["filament_self_index"] == [str(i + 1) for i in range(slots) for _ in range(2)]
    assert final["print_settings_id"] == original["print_settings_id"]
    assert final["outer_wall_speed"] == original["outer_wall_speed"]
    assert final["filament_colour"][:count] == ["#E6F0FA", "#0A141E"][:count]
    assert len(final["different_settings_to_system"]) == slots + 2
    assert "filament_retraction_length" in final["different_settings_to_system"][1].split(";")
    assert model.count('key="extruder"') >= count
    assert not any(key.startswith("_lumina_template_") for key in final)


@pytest.mark.parametrize("selected_plate,expected,sidecar", [
    (None, "High Temp Plate", "hot_plate"),
    ("smooth-pei-plate", "High Temp Plate", "hot_plate"),
    ("textured-pei-plate", "Textured PEI Plate", "textured_plate"),
])
def test_imported_native_plate_override_survives_unless_explicitly_reselected(
    tmp_path, monkeypatch, selected_plate, expected, sidecar,
):
    source = FIXTURES / "bambu-a1mini-02-smooth-native-sliced.3mf"
    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: tmp_path / "stored-templates")
    record = custom_3mf_templates.import_template(source.read_bytes(), "Native smooth plate")
    loaded = custom_3mf_templates.load_template(record["id"])
    assert loaded["curr_bed_type"] == "Textured PEI Plate"
    assert loaded["_lumina_template_plate_value"] == "High Temp Plate"
    assert loaded["_lumina_template_sidecar_bed"] == "hot_plate"
    output = tmp_path / "native-plate.3mf"
    writer = writer_module.BambuStudio3MFWriter(
        str(output), printer_id="bambu-a1-mini", slicer="BambuStudio", nozzle_size="0.2",
        device_profile_id="BambuStudio:bbl:bambu-lab-a1-mini:0.2",
        build_plate_id=selected_plate, custom_3mf_template_id=record["id"],
        enable_base_layer_height_modifier=False, enable_wipe_tower_auto_placement=False,
    )
    writer.add_mesh(trimesh.creation.box(extents=(6, 5, 1.2)), "White", (230, 240, 250))
    writer.export()
    with ZipFile(output) as package:
        project = json.loads(package.read("Metadata/project_settings.config"))
        model = ET.fromstring(package.read("Metadata/model_settings.config"))
    assert project["curr_bed_type"] == expected
    assert model.find("./plate/metadata[@key='bed_type']").get("value") == expected
    if selected_plate is None:
        assert writer._template_build_plate["sidecar_value"] == sidecar
    for key in ("hot_plate_temp", "textured_plate_temp"):
        assert project[key] == loaded[key]


@pytest.mark.parametrize("policy", [None, True, False])
def test_orca_imported_process_tuning_is_not_an_ordinary_export_default(tmp_path, monkeypatch, policy):
    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: tmp_path / "stored-templates")
    options = dict(
        printer_id="bambu-p1s", slicer="OrcaSlicer", nozzle_size="0.6",
        device_profile_id="OrcaSlicer:bbl:bambu-lab-p1s:0.6",
        build_plate_id="textured-pei-plate", enable_wipe_tower_auto_placement=False,
        enable_base_layer_height_modifier=False,
    )
    source_writer = writer_module.BambuStudio3MFWriter(
        str(tmp_path / "unused.3mf"), **options,
    )
    source_writer.add_mesh(
        trimesh.creation.box(extents=(6, 5, 1.2)), "White", (230, 240, 250)
    )
    source = source_writer._get_base_config_template()
    tuning = {"precise_outer_wall": "1", "outer_wall_speed": "47", "normal_acceleration": "1234"}
    source.update(tuning)
    tokens = set(source["different_settings_to_system"][0].split(";")) | tuning.keys()
    source["different_settings_to_system"][0] = ";".join(sorted(tokens - {""}))
    payload = BytesIO()
    with ZipFile(payload, "w") as package:
        package.writestr("Metadata/project_settings.config", json.dumps(source))
        package.writestr("3D/3dmodel.model", '<model><metadata name="OrcaSlicer">2.4.2</metadata></model>')
    record = custom_3mf_templates.import_template(payload.getvalue(), "Orca process tuning")
    output = tmp_path / "custom-orca.3mf"
    writer = writer_module.BambuStudio3MFWriter(
        str(output), **options, custom_3mf_template_id=record["id"],
        preserve_template_filament_slots=policy,
    )
    writer.add_mesh(trimesh.creation.box(extents=(6, 5, 1.2)), "White", (230, 240, 250))
    writer.export()
    with ZipFile(output) as package:
        final = json.loads(package.read("Metadata/project_settings.config"))
    assert {key: final[key] for key in tuning} == tuning
    assert set(tuning) <= set(final["different_settings_to_system"][0].split(";"))
    slots = 1 if policy is False else len(source["filament_settings_id"])
    assert final["filament_flow_ratio"] == source["filament_flow_ratio"][:slots * 2]
