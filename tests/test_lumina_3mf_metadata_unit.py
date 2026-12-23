"""Real project export and legacy material list readback."""

import io
import json
import logging
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from core import lumina_3mf_metadata as metadata
from core.material_lut_synthesis import verify_locked_material_revisions
from core.pipeline._input_validation_common import _apply_material_archive_branch, planar_materials
from core.single_stage import material_sync
from tests.helpers_lumina_3mf_metadata import _make_simple_scene, _write_test_material_archive
from utils.bambu_3mf_writer import export_scene_with_bambu_metadata


def export_planar(root: Path) -> Path:
    _write_test_material_archive(root, "white", material_name="White", extra_archive_fields={
        "material_id": "mat_white", "revision_id": "rev_1",
    })
    _write_test_material_archive(root, "cyan", material_name="Cyan")
    ctx = {"selected_materials": ["white", "cyan"], "materials_dir": str(root)}
    assert _apply_material_archive_branch(ctx, log=logging.getLogger(__name__), event_prefix="s01") == "validated"
    plan = SimpleNamespace(split_backing=False, relief=False, surface=False)
    selected = planar_materials(ctx, plan)
    assert verify_locked_material_revisions(ctx["selected_material_revisions_captured"], selected) is None
    names = ctx["slot_names"]
    path = root / "planar.3mf"
    export_scene_with_bambu_metadata(
        scene=_make_simple_scene(names), output_path=str(path), slot_names=names,
        preview_colors={0: [255, 255, 255, 255], 1: [0, 160, 220, 255]},
        project_slot_names=names, printer_id="bambu-p1s", slicer="BambuStudio",
        nozzle_size="0.4", selected_materials=selected,
    )
    return path


def test_planar_export_with_corrupt_sync_index(tmp_path, monkeypatch):
    (tmp_path / "_sync").mkdir()
    (tmp_path / "_sync/index.json").write_text("{")
    monkeypatch.setattr(material_sync, "_MaterialSyncRefreshFileLock", lambda *a: pytest.fail("export took sync lock"))
    path = export_planar(tmp_path)
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
        assert archive.namelist().count(metadata.LUMINA_MATERIALS_PART_PATH) == 1
        settings = json.loads(archive.read("Metadata/project_settings.config"))
        assert b"application/json" in archive.read("[Content_Types].xml")
    doc = metadata.read_lumina_materials_from_3mf_bytes(path.read_bytes())
    assert doc["schema_version"] == 2 and doc["slot_count"] == 2
    slots = doc["slots"]
    assert [(s["slot_1based"], s["label"]) for s in slots] == [(1, "White"), (2, "Cyan")]
    assert [s["native"]["filament_colour"] for s in slots] == settings["filament_colour"][:2]
    assert slots[0]["ref"]["material_id"] == "mat_white"
    assert slots[0]["ref"]["revision_id"] == "rev_1"
    assert "ref" not in slots[1] and "material_id" not in slots[1]
    assert slots[1]["content_hash"].startswith("sha256:")


def test_metadata_failure_still_exports_native_project(tmp_path, monkeypatch):
    def fail(*args):
        raise ValueError("bad metadata")

    monkeypatch.setattr(metadata, "build_lumina_materials_v2_bytes", fail)
    with zipfile.ZipFile(export_planar(tmp_path)) as archive:
        assert archive.testzip() is None
        assert "3D/3dmodel.model" in archive.namelist()
        assert metadata.LUMINA_MATERIALS_PART_PATH not in archive.namelist()


@pytest.mark.parametrize("doc", [
    {"physical_spools": [{"name": "red"}]},
    {"schema_version": 1, "slots": [{"name": "旧版"}]},
    {"schema_version": 2, "slots": [{"slot_1based": 1, "profile": {"model": "stage_a_ek.v1"}}]},
])
def test_legacy_readback(doc):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as z:
        z.writestr(metadata.LUMINA_MATERIALS_PART_PATH, json.dumps(doc))
    assert metadata.read_lumina_materials_from_3mf_bytes(stream) == doc


def test_missing_oversize_and_invalid_metadata_are_optional():
    assert metadata.read_lumina_materials_from_3mf_bytes(b"broken") is None
    for prefix, payload in [("../", b'{"slots":[]}'), ("", b"{"), ("", b" " * 262145)]:
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(prefix + metadata.LUMINA_MATERIALS_PART_PATH, payload)
        assert metadata.read_lumina_materials_from_3mf_bytes(stream) is None


def test_raster_export_uses_loaded_palette_after_archive_disappears(tmp_path, monkeypatch):
    from config import ModelingMode
    from core.pipeline import s09_export_3mf

    archive = _write_test_material_archive(tmp_path, "local", material_name="PLA #23")
    ctx = {"selected_materials": ["local"], "materials_dir": str(tmp_path)}
    assert _apply_material_archive_branch(ctx, log=logging.getLogger(__name__), event_prefix="s01") == "validated"
    (archive / "material.json").unlink()
    monkeypatch.setattr(s09_export_3mf, "MODELS_DIR", str(tmp_path))
    ctx.update(
        scene=_make_simple_scene(ctx["slot_names"]), valid_slot_names=ctx["slot_names"],
        image_path=str(tmp_path / "source.png"), color_mode="4-Color",
        modeling_mode=ModelingMode.HIGH_FIDELITY, target_w=40, pixel_scale=1.0,
        structure_mode="单面", printer_id="bambu-p1s", slicer="BambuStudio", nozzle_size="0.4",
    )
    result = s09_export_3mf.run(ctx)
    assert "out_path" in result, result.get("error")
    doc = metadata.read_lumina_materials_from_3mf_bytes(Path(result["out_path"]).read_bytes())
    assert [slot["label"] for slot in doc["slots"]] == ["PLA #23"]
