"""Build complete custom-source fixtures from Fat Cat's installed native data."""

import json
from pathlib import Path


# Native slicer source versions bundled with the installed Fat Cat package.
# Update here when Fat Cat adopts a new native snapshot.
NATIVE_SOURCE_VERSIONS = {
    "BambuStudio": "02.09.02.62", "OrcaSlicer": "2.5.3", "QIDIStudio": "02.07.02.73",
    "ElegooSlicer": "1.5.3.5", "AnycubicSlicerNext": "2.0.0.7", "FlashStudio": "1.7.23",
    "SnapmakerOrca": "2.4.2", "PrusaSlicer": "3.0.0-alpha15",
}
NATIVE_TARGET_FILES = {
    "BambuStudio": f"bambu-studio-{NATIVE_SOURCE_VERSIONS['BambuStudio']}.json",
    "OrcaSlicer": f"orca-slicer-{NATIVE_SOURCE_VERSIONS['OrcaSlicer']}.json",
}

# Bambu machines first routed in B7, and the P1P/X1-family aliases added in
# B73 (registry machine suffix -> Lumina printer id).
B7_MACHINES = ("a1-mini", "a1", "p1s")
B73_PRINTERS = {"p1p": "bambu-p1p", "x1": "bambu-lab-x1",
                "x1-carbon": "bambu-x1c", "x1e": "bambu-x1e"}


def bambu_registry_devices(machines):
    """Registry devices for the given Bambu machines on BambuStudio and OrcaSlicer."""
    from core.machine_registry import load_machine_registry, resolve_machine_registry_root

    registry = load_machine_registry(resolve_machine_registry_root() / "registry.json")
    selected = {f"{s}:bbl:bambu-lab-{m}" for s in ("BambuStudio", "OrcaSlicer") for m in machines}
    return [d for d in registry.devices_by_id.values() if d.machine_profile_id in selected]


def complete_native_project(writer, material_types, colours=None, *, material_plate_uid=None):
    """Compose a full native slot set and give it the imported-3MF list shape.

    FatCat emits separate process, material and machine registrations,
    matching native-saved Bambu/Orca projects. Keep those declarations intact.
    """

    from utils.fatcat_metadata import (
        build_builtin_project_settings_request,
        compose_builtin_project_settings,
    )

    target = writer._select_metadata_target()
    materials = [
        {
            "name": f"Native slot {index + 1}",
            "colour": (
                f"#{colours[index][0]:02X}{colours[index][1]:02X}{colours[index][2]:02X}"
                if colours is not None else f"#{index + 1:02X}4050"
            ),
            "material_type": material_type,
        }
        for index, material_type in enumerate(material_types)
    ]
    request = build_builtin_project_settings_request(
        {}, materials, target=target, filament_slot_mode="preserve",
    )
    if material_plate_uid is not None:
        request["build_plate_uid"] = material_plate_uid
    composed = compose_builtin_project_settings(request)
    project = json.loads(composed["project_settings_json"])
    slot_count = len(project["filament_settings_id"])
    if slot_count != len(material_types):
        raise AssertionError(
            f"native source returned {slot_count} slots for {len(material_types)} materials"
        )
    registrations = project["different_settings_to_system"]
    if len(registrations) != slot_count + 2:
        raise AssertionError("native source must register process, each material and machine separately")
    # The template importer records the producer from 3D/3dmodel.model.
    # Simulated imports need the same identity to select the source slot schema.
    project["_lumina_template_source_slicer"] = target.slicer_id
    project["_lumina_template_source_version"] = target.application_version
    return project


def assert_source_material_snapshot(final, source, *, slicer, output_slots):
    """Compare custom-source material fields using their declared slot roles."""
    import fatcat_metadata

    target_name = NATIVE_TARGET_FILES[slicer]
    target = json.loads((Path(fatcat_metadata.__file__).parent / "fatcat_metadata_data"
                         / "translations" / "targets" / target_name).read_text(encoding="utf-8"))
    rules = target["package_dialect"]["filament_snapshot"]["array_rules"]
    material_keys = {key for rule in rules
                     if rule.get("material_source_override") or rule.get("selection") == "slot_index"
                     for key in rule["keys"]}
    material_keys.update(key for key in source if key.startswith("filament_"))
    source_slots = len(source["filament_settings_id"])
    for key in material_keys - {"filament_colour", "filament_multi_colour"}:
        if key not in source:
            continue
        value = source[key]
        expected = value
        if isinstance(value, list) and len(value) % source_slots == 0:
            expected = value[:output_slots * (len(value) // source_slots)]
        assert key in final, key
        assert final[key] == expected, key
