"""Compact and preserved native material slots in FatCat project requests and writer output."""

import json
from pathlib import Path
from zipfile import ZipFile

import pytest
import trimesh

from fatcat_material_assertions import assert_native_materials
from fatcat_writer_cases import CASES, make_writer
import utils.bambu_3mf_writer as writer_module
from utils.bambu_3mf_writer import BambuStudio3MFWriter
from utils.fatcat_metadata import (
    build_project_settings_request,
    compose_builtin_project_settings,
    select_metadata_target,
)


# --------------------------------------------------------------------------
# Project request: Lumina sends slot intent, FatCat formats the arrays
# --------------------------------------------------------------------------

def _writer(tmp_path: Path, *, machine="p1s", nozzle="0.2", policy=False):
    writer = BambuStudio3MFWriter(
        str(tmp_path / "compact.3mf"), printer_id=f"bambu-{machine}",
        slicer="BambuStudio", nozzle_size=nozzle,
        device_profile_id=f"BambuStudio:bbl:bambu-lab-{machine}:{nozzle}",
        build_plate_id="textured-pei-plate", preserve_template_filament_slots=policy,
        enable_wipe_tower_auto_placement=False,
    )
    writer.add_mesh(trimesh.creation.box(extents=(4, 4, 1.2)), "White", (240, 240, 240))
    return writer


def _target(writer):
    target = select_metadata_target(
        slicer=writer.slicer, printer_id=writer.printer_id,
        nozzle_size=writer.nozzle_size, device_profile_id=writer.device_profile_id,
        build_plate_id=writer.build_plate_id,
    )
    assert target is not None
    return target


def test_adapter_transmits_compact_intent_without_generating_material_arrays(tmp_path):
    writer = _writer(tmp_path)
    request = build_project_settings_request(
        writer.settings, ["#123456", "#ABCDEF"], target=_target(writer),
        filament_slot_mode="compact", default_filament_source_slot=1,
        filament_source_slots=[None, 0], disable_cut_retraction=True,
    )
    assert request["material_mode"] == "preserve_template"
    assert request["filament_slot_mode"] == "compact"
    assert request["default_filament_source_slot"] == 1
    assert request["filament_source_slots"] == [None, 0]
    assert request["disable_cut_retraction"] is True
    assert "filament_settings_id" not in request
    assert "nozzle_temperature" not in request
    assert "filament_retraction_length" not in request


@pytest.mark.parametrize("policy,count,mode", [
    (None, 4, "auto"), (None, 8, "auto"),
    (True, 8, "preserve"), (False, 4, "compact"),
])
def test_writer_keeps_existing_slot_policy_as_explicit_request(tmp_path, policy, count, mode):
    writer = _writer(tmp_path, machine="a1-mini", nozzle="0.4", policy=policy)
    palette = [(f"Slot {i}", (10, 20, 30)) for i in range(count)]
    request = writer._build_fatcat_project_request(palette, _target(writer))
    assert request["filament_slot_mode"] == mode
    assert not request.get("disable_cut_retraction", False)
    assert len(request["source_materials"]) == count
    final = json.loads(compose_builtin_project_settings(request)["project_settings_json"])
    assert len(final["filament_colour"]) == count


@pytest.mark.parametrize("policy", [True, False])
def test_real_mixed_template_selects_each_native_kind_not_source_parameters(tmp_path, policy):
    writer = _writer(tmp_path, policy=policy)
    base = writer._get_base_config_template()
    request = writer._build_fatcat_project_request(
        [("White", (240, 240, 240)), ("PETG Black", (10, 10, 10))], _target(writer),
    )
    assert request is not None
    assert request["project_source"] == "fatcat_native"
    assert "preserve_source_material_settings" not in request
    final = json.loads(compose_builtin_project_settings(request)["project_settings_json"])
    assert final["filament_type"][:2] == ["PLA", "PETG"]
    assert "filament_source_slots" not in request
    assert base["filament_type"] == ["PLA"]


@pytest.mark.parametrize("policy", [True, False])
def test_petg_without_a_template_source_still_requests_exact_native_petg(tmp_path, policy):
    writer = _writer(tmp_path, machine="a1-mini", nozzle="0.4", policy=policy)
    base = writer._get_base_config_template()
    assert set(base["filament_type"]) == {"PLA"}
    request = writer._build_fatcat_project_request([("PETG Black", (10, 10, 10))], _target(writer))
    final = json.loads(compose_builtin_project_settings(request)["project_settings_json"])
    assert final["filament_type"][0] == "PETG"
    assert writer._build_fatcat_project_request([("White", (240, 240, 240))], _target(writer)) is not None


# --------------------------------------------------------------------------
# Writer output: mixed-source and larger-than-template palettes
# --------------------------------------------------------------------------

@pytest.mark.parametrize("case", CASES)
def test_real_compact_writer_uses_each_native_material_and_no_legacy(tmp_path, monkeypatch, case):
    output = tmp_path / f"{case}.3mf"
    writer, source, _ = make_writer(output, case)


    writer.export()
    with ZipFile(output) as package:
        final = json.loads(package.read("Metadata/project_settings.config"))
    slicer, machine, nozzle, material_types = {
        "bambu-p1s-02-mixed2": ("BambuStudio", "p1s", "0.2", ["PLA", "PETG"]),
        "orca-p1s-06-mixed2": ("OrcaSlicer", "p1s", "0.6", ["PLA", "PETG"]),
        "orca-p1s-06-distinct2": ("OrcaSlicer", "p1s", "0.6", ["PLA"] * 2),
        "bambu-a1mini-04-expanded10": ("BambuStudio", "a1-mini", "0.4", ["PLA"] * 10),
    }[case]
    assert_native_materials(final, slicer_id=slicer, machine_uid=f"bambu-lab:{machine}",
                            nozzle_uid=f"nozzle:{nozzle}mm", material_types=material_types,
                            skip_material_keys=(
                                ("filament_flow_ratio", "filament_retraction_length", "nozzle_temperature",
                                 "nozzle_temperature_initial_layer")
                                if case == "orca-p1s-06-distinct2" else ()
                            ))
    if case == "bambu-p1s-02-mixed2":
        assert final["filament_type"] == ["PLA", "PETG"]
        assert final["nozzle_temperature"] == ["220", "220", "255", "255"]
        assert final["filament_flow_ratio"][:2] == ["0.98", "0.98"]
        assert final["filament_max_volumetric_speed"][:2] == ["2", "2"]
        assert final["filament_self_index"] == ["1", "1", "2", "2"]
        # Native values replace stale PETG-source tuning, rather than retaining
        # those values under a newly selected PLA name.
        overrides = set(";".join(final["different_settings_to_system"]).split(";"))
        assert not {"filament_flow_ratio", "filament_max_volumetric_speed"} & overrides
    elif case == "orca-p1s-06-distinct2":
        # These four explicit source overrides are excluded from the native
        # comparison above and checked independently, including initial heat.
        for key in ("filament_flow_ratio", "filament_retraction_length", "nozzle_temperature",
                    "nozzle_temperature_initial_layer"):
            assert final[key] == source[key], key
        assert len(final["different_settings_to_system"]) == 4
    elif case == "bambu-a1mini-04-expanded10":
        assert len(final["filament_settings_id"]) == 10
        assert len(final["filament_colour"]) == 10
        if "flush_volumes_matrix" in source:
            assert final["flush_volumes_matrix"] == source["flush_volumes_matrix"]
        else:
            assert "flush_volumes_matrix" not in final
    if case != "orca-p1s-06-distinct2":
        assert len(final["different_settings_to_system"]) == len(final["filament_settings_id"]) + 2


@pytest.mark.parametrize("active_count", [16, 32])
def test_compact_palette_size_does_not_confuse_source_group_width(tmp_path, monkeypatch, active_count):
    writer, source, _ = make_writer(tmp_path / "expanded.3mf", "bambu-a1mini-04-expanded10")
    names = [f"Material {index + 1}" for index in range(active_count)]
    writer._set_project_palette(names, {name: (120, 30, 40) for name in names})
    writer.enable_wipe_tower_auto_placement = False


    writer.export()
    with ZipFile(writer.output_path) as package:
        final = json.loads(package.read("Metadata/project_settings.config"))
    assert len(final["filament_settings_id"]) == active_count
    assert len(final["different_settings_to_system"]) == len(final["filament_settings_id"]) + 2
    # The approved A1 first-variant rule has one effective variant per slot.
    assert final["filament_self_index"] == [str(slot + 1) for slot in range(active_count)]
    if "flush_volumes_matrix" in source:
        source_count = len(source["filament_settings_id"])
        source_matrix = source["flush_volumes_matrix"]
        final_matrix = final["flush_volumes_matrix"]
        assert len(source_matrix) == source_count * source_count
        assert len(final_matrix) == active_count * active_count
        # Row strides change with the palette; transitions between the original
        # slots retain their values at the corresponding two-dimensional index.
        for row in range(source_count):
            for column in range(source_count):
                assert final_matrix[row * active_count + column] == (
                    source_matrix[row * source_count + column]
                )
        assert all(float(final_matrix[slot * active_count + slot]) == 0
                   for slot in range(active_count))
    else:
        assert "flush_volumes_matrix" not in final


def test_compact_cpp_failure_is_not_retried_through_legacy(tmp_path, monkeypatch):
    writer, _, _ = make_writer(tmp_path / "failure.3mf", "bambu-a1mini-04-expanded10")

    def fail_cpp(*_args, **_kwargs):
        raise RuntimeError("installed compact composer failed")


    monkeypatch.setattr(writer_module, "compose_builtin_project_settings", fail_cpp)
    with pytest.raises(RuntimeError, match="installed compact composer failed"):
        writer.export()


def test_petg_without_a_source_slot_does_not_use_generic_fallback(tmp_path, monkeypatch):
    writer, source, _ = make_writer(tmp_path / "native-petg.3mf", "bambu-a1mini-04-expanded10")
    writer.objects.clear()
    writer._set_project_palette(["PETG Black"], {"PETG Black": (10, 10, 10)})
    import trimesh
    writer.add_mesh(trimesh.creation.box(extents=(4, 4, 1.2)), "PETG Black", (10, 10, 10))


    writer.export()
    with ZipFile(writer.output_path) as package:
        final = json.loads(package.read("Metadata/project_settings.config"))
    assert final["filament_type"] == ["PETG"]
    assert_native_materials(final, slicer_id="BambuStudio", machine_uid="bambu-lab:a1-mini",
                            nozzle_uid="nozzle:0.4mm", material_types=["PETG"])
