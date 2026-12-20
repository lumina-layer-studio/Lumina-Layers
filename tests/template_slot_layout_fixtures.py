"""Public synthetic native templates with explicit, independently testable slot axes.

Shapes mirror FatCat's public slot-layout fixtures. All values are generated
here; no user template, preset name, geometry or diagnostic archive is embedded.
"""

from __future__ import annotations

from io import BytesIO
import json
from typing import Any, Mapping
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from fatcat_native_source_fixtures import NATIVE_SOURCE_VERSIONS
from utils.fatcat_metadata import (
    build_builtin_project_settings_request,
    compose_builtin_project_settings,
    select_metadata_target,
)


P2S_SOURCE_VERSION = "02.08.02.61"
H2C_SOURCE_VERSION = NATIVE_SOURCE_VERSIONS["BambuStudio"]
VARIANT_NAMES = ("Direct Drive Standard", "Direct Drive High Flow", "Direct Drive E3D High Flow")
H2C_DEVICE_WIDTHS = {
    "filament_dev_ams_drying_ams_limitations": 4,
    "filament_dev_ams_drying_temperature": 8,
    "filament_dev_ams_drying_time": 8,
    "filament_dev_ams_drying_heat_distortion_temperature": 4,
    "filament_dev_drying_softening_temperature": 4,
    "filament_dev_chamber_drying_bed_temperature": 1,
    "filament_dev_chamber_drying_time": 1,
    "filament_dev_drying_cooling_temperature": 1,
}


def width_directory(widths: Mapping[str, list[int]]) -> list[str]:
    return [f"{key}:" + ",".join(map(str, sizes)) for key, sizes in widths.items()]


def project_values(values: list[Any], widths: list[int], slots: list[int]) -> list[Any]:
    """Project declared fixture groups; expected data never infers a group size."""
    groups: list[list[Any]] = []
    start = 0
    for width in widths:
        groups.append(values[start:start + width])
        start += width
    assert start == len(values)
    return [value for slot in slots for value in groups[slot]]


def _synthetic_template(
    model: str, variants: list[int], devices: dict[str, list[int]], *, directory: bool,
) -> dict[str, Any]:
    count = len(variants)
    target = select_metadata_target(
        slicer="BambuStudio", printer_id=f"bambu-{model.lower()}", nozzle_size="0.4",
        build_plate_id="textured-pei-plate", device_profile_id=None,
    )
    native = json.loads(compose_builtin_project_settings(build_builtin_project_settings_request(
        {}, [{"name": "Public PLA", "colour": "#112233", "material_type": "PLA"}], target=target,
    ))["project_settings_json"])
    extruder_variants = [VARIANT_NAMES, VARIANT_NAMES[:2]] if model == "H2C" else [VARIANT_NAMES]
    machine_rows = [name for row in extruder_variants for name in row]
    machine_ids = [str(index + 1) for index, row in enumerate(extruder_variants) for _ in row]
    values = [slot * 3 + variant for slot, count in enumerate(variants) for variant in range(count)]
    colours = [f"#{slot + 1:02X}2040" for slot in range(count)]
    project: dict[str, Any] = {
        "version": H2C_SOURCE_VERSION if model == "H2C" else P2S_SOURCE_VERSION,
        "printer_model": f"Bambu Lab {model}", "printer_settings_id": f"Bambu Lab {model} 0.4 nozzle",
        "print_settings_id": "Synthetic process", "curr_bed_type": "Textured PEI Plate",
        "printable_area": native["printable_area"], "printable_height": native["printable_height"],
        "bed_exclude_area": native.get("bed_exclude_area", []),
        "printer_extruder_id": machine_ids, "printer_extruder_variant": machine_rows,
        "print_extruder_id": machine_ids, "print_extruder_variant": machine_rows,
        "nozzle_diameter": ["0.4"] * len(extruder_variants),
        "extruder_type": ["Direct Drive"] * len(extruder_variants),
        "extruder_variant_list": [",".join(row) for row in extruder_variants],
        "flush_multiplier": ["0.9", "1.1"][:len(extruder_variants)],
        "enable_prime_tower": "1", "layer_height": "0.08", "initial_layer_print_height": "0.08",
        "outer_wall_speed": "43", "filament_settings_id": [f"Synthetic material {slot}" for slot in range(count)],
        "filament_type": ["PLA"] * count, "filament_colour": colours, "filament_multi_colour": colours.copy(),
        "filament_self_index": [str(slot + 1) for slot, width in enumerate(variants) for _ in range(width)],
        "filament_extruder_variant": [name for width in variants for name in VARIANT_NAMES[:width]],
        "nozzle_temperature": [str(200 + value) for value in values],
        "nozzle_temperature_initial_layer": [str(202 + value) for value in values],
        "filament_flow_ratio": [f"{(92 + value) / 100:.2f}" for value in values],
        "filament_adaptive_volumetric_speed": [str(value % 2) for value in values],
        "inherits_group": ["Synthetic process", *[f"Synthetic parent {slot}" for slot in range(count)], "Synthetic printer"],
        "different_settings_to_system": ["enable_prime_tower;layer_height", *[
            "nozzle_temperature;filament_flow_ratio;nozzle_temperature_initial_layer;filament_adaptive_volumetric_speed"
            for _ in range(count)], "extruder_type"],
        "flush_volumes_vector": [str(80 + slot * 2 + side) for slot in range(count) for side in range(2)],
        "flush_volumes_matrix": [str(0 if row == column else 100 + plane * 500 + row * 15 + column)
                                 for plane in range(len(extruder_variants))
                                 for row in range(count) for column in range(count)],
    }
    for field, widths in devices.items():
        project[field] = [str((slot + index) % 4 if field.endswith("ams_limitations") else 1 + (slot * 8 + index) % 97)
                          for slot, width in enumerate(widths) for index in range(width)]
    if directory:
        project["filament_dev_value_count"] = width_directory(devices)
    return project


def synthetic_p2s_template() -> tuple[dict[str, Any], list[int], dict[str, list[int]]]:
    variants = [3] * 8 + [1]
    devices = {
        "filament_dev_ams_drying_ams_limitations": [2] * 8 + [1],
        "filament_dev_ams_drying_temperature": [4] * 8 + [1],
        "filament_dev_ams_drying_time": [4] * 8 + [1],
    }
    project = _synthetic_template("P2S", variants, devices, directory=False)
    project["filament_settings_id"][0] = "Bambu PLA Basic @BBL P2S"
    project["inherits_group"][2:9] = ["Generic PLA @BBL P2S"] * 7
    return project, variants, devices


def synthetic_h2c_template() -> tuple[dict[str, Any], list[int], dict[str, list[int]]]:
    variants = [3] * 12
    devices = {field: [width] * 12 for field, width in H2C_DEVICE_WIDTHS.items()}
    project = _synthetic_template("H2C", variants, devices, directory=True)
    project["filament_retract_length_toolchange"] = ["nil"] * 12
    return project, variants, devices


def template_payload(project: Mapping[str, Any], *, source_version: str | None = None) -> bytes:
    """A metadata-only native 3MF input with an honest synthetic producer header."""
    root = ET.Element("model", {"unit": "millimeter", "xmlns": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"})
    ET.SubElement(root, "metadata", {"name": "Application"}).text = f"BambuStudio-{source_version or project['version']}"
    ET.SubElement(root, "metadata", {"name": "BambuStudio:3mfVersion"}).text = "1"
    ET.SubElement(root, "resources")
    ET.SubElement(root, "build")
    output = BytesIO()
    with ZipFile(output, "w") as package:
        package.writestr("3D/3dmodel.model", ET.tostring(root, encoding="utf-8"))
        package.writestr("Metadata/project_settings.config", json.dumps(dict(project)))
        package.writestr("Metadata/model_settings.config", "<config/>")
    return output.getvalue()
