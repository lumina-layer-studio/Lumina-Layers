"""Small on-disk material archive and scene fixtures."""

import json
from pathlib import Path

import trimesh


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
