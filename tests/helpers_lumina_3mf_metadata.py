"""Shared test helpers for lumina_3mf_metadata v2 unit and E2E suites."""

from __future__ import annotations

import ast
import io
import json
import math
from pathlib import Path
from xml.etree import ElementTree
import zipfile

import pytest
import trimesh

from core.lumina_3mf_metadata import (
    LUMINA_MATERIALS_PART_PATH,
    LUMINA_MATERIALS_SCHEMA,
    LUMINA_MATERIALS_SCHEMA_VERSION,
    LUMINA_MATERIALS_V2_JSON_SCHEMA,
    MaterialExportIdentity,
    MaterialIdentityConflictError,
    MaterialRef,
    NativeSlotFields,
    SlotMetadata,
    StageALayer,
    StageAOpticalProfile,
    ValidationError,
    build_lumina_materials_v2_bytes,
    evaluate_stage_a_stack,
    linear_to_display_rgb,
    parse_lumina_materials_bytes,
    read_lumina_materials_from_3mf_bytes,
    validate_v2_document_dict,
)
from core.material_lut_synthesis import load_material_params
from utils.bambu_3mf_writer import (
    _attach_lumina_materials_metadata_part,
    export_scene_with_bambu_metadata,
)

_VALID_SHA256 = "a" * 64
_VALID_CONTENT_HASH = f"sha256:{'b' * 64}"


def _valid_stage_a_dict(
    *,
    e_vec: list[float] | None = None,
    k_vec: list[float] | None = None,
    white_c0: list[float] | None = None,
    black_c0: list[float] | None = None,
) -> dict:
    return {
        "model": "stage_a_ek.v1",
        "space": "linear_srgb",
        "E": e_vec if e_vec is not None else [0.85, 0.2, 0.1],
        "k_per_mm": k_vec if k_vec is not None else [12.5, 45.0, 220.0],
        "white_c0": white_c0 if white_c0 is not None else [0.95, 0.94, 0.92],
        "black_c0": black_c0 if black_c0 is not None else [0.02, 0.02, 0.02],
    }


def _valid_v2_doc_dict(**overrides: object) -> dict:
    doc: dict = {
        "schema": LUMINA_MATERIALS_SCHEMA,
        "schema_version": LUMINA_MATERIALS_SCHEMA_VERSION,
        "mode": "planar_single_plate",
        "slot_count": 2,
        "slots": [
            {
                "slot_1based": 1,
                "role": "physical",
                "native": {
                    "filament_type": "PLA",
                    "filament_settings_id": "Bambu PLA Basic @BBL H2D",
                    "filament_colour": "#FFFFFF",
                },
                "ref": {
                    "material_id": "mat_white_001",
                    "revision_id": "rev_white_001",
                    "content_hash": _VALID_CONTENT_HASH,
                    "package_sha256": _VALID_SHA256,
                },
                "profile": _valid_stage_a_dict(e_vec=[1.25, 0.9, 0.8], k_vec=[220.0, 199.999997, 8.5]),
                "label": "Fluorescent White",
            }
        ],
    }
    doc.update(overrides)
    return doc


def _make_simple_scene(slot_names: list[str]) -> trimesh.Scene:
    scene = trimesh.Scene()
    for idx, name in enumerate(slot_names):
        box = trimesh.creation.box(extents=[10.0, 10.0, 0.4])
        box.apply_translation([idx * 12.0 + 20.0, 20.0, 0.2])
        scene.add_geometry(box, node_name=name, geom_name=name)
    return scene


def _write_test_material_archive(
    root: Path,
    rel_dir: str,
    *,
    material_name: str | None = "Test Red",
    e_vec: list[object] | None = None,
    k_vec: list[object] | None = None,
    white_c0: list[object] | None = None,
    black_c0: list[object] | None = None,
    extra_channels: list[dict] | None = None,
    extra_archive_fields: dict | None = None,
) -> Path:
    mat_dir = root / rel_dir
    mat_dir.mkdir(parents=True, exist_ok=True)
    archive: dict = {
        "schema_version": 1,
        "stage_a_params_file": "stage_A_parameters.json",
    }
    if material_name is not None:
        archive["material_name"] = material_name
    if extra_archive_fields:
        archive.update(extra_archive_fields)
    (mat_dir / "material.json").write_text(json.dumps(archive), encoding="utf-8")

    channels: list[dict] = [
        {
            "E": e_vec if e_vec is not None else [0.8, 0.15, 0.1],
            "k": k_vec if k_vec is not None else [12.0, 40.0, 50.0],
        }
    ]
    if extra_channels:
        channels.extend(extra_channels)
    substrates: list[dict] = [
        {"substrate_id": "white", "C0": white_c0 if white_c0 is not None else [0.95, 0.95, 0.95]},
    ]
    if black_c0 is not None:
        substrates.append({"substrate_id": "black", "C0": black_c0})
    stage_a = {"parameters": {"channels": channels, "substrates": substrates}}
    (mat_dir / "stage_A_parameters.json").write_text(json.dumps(stage_a), encoding="utf-8")
    return mat_dir


def _export_and_repack_bundle_with_overrides(
    src_root: Path,
    dir_name: str,
    out_zip: Path,
    package_overrides: dict,
) -> Path:
    """Export a real Studio material archive ZIP and patch lumina_material_bundle.json package fields."""
    from core.single_stage.material_library import export_saved_stage_a_material_archives

    exported = export_saved_stage_a_material_archives(
        directory_names=[dir_name],
        materials_dir=str(src_root),
    )
    raw_zip = Path(exported.archive_path)
    try:
        with zipfile.ZipFile(raw_zip, "r") as zin, zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename.endswith("lumina_material_bundle.json"):
                    manifest = json.loads(data.decode("utf-8"))
                    for pkg in manifest.get("packages", []):
                        pkg.update(package_overrides)
                    data = json.dumps(manifest).encode("utf-8")
                zout.writestr(item, data)
    finally:
        raw_zip.unlink(missing_ok=True)
    return out_zip
