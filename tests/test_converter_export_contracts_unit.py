"""Cross-stage contracts for material archive export, storage and preview files."""
import errno
from io import BytesIO
import json
import pickle
from pathlib import Path
import zipfile

import numpy as np
from PIL import Image
import pytest
from fastapi import HTTPException

from api.errors import to_http_exception
from api.file_registry import FileRegistry
from core.errors import ExportStorageError
from core.pipeline import s06_voxel_building, vector_branch
from utils.threemf_io import write_3mf_document


@pytest.mark.parametrize("stage", [
    s06_voxel_building._update_bambu_base_layer_ctx_from_voxels,
    vector_branch._update_bambu_base_layer_ctx_for_vector,
])
@pytest.mark.parametrize(("source", "face"), [("material_archive", "down"), ("lut", "up")])
def test_coated_single_sided_export_obeys_material_source(stage, source, face):
    ctx = {"material_source": source, "enable_coating": True, "coating_height_mm": 0.12}
    stage(ctx, color_mode="5-Color Extended", structure_mode="Single-sided",
          num_layers=5, thickness_mm=1.6)
    assert ctx["bambu_face_orientation"] == face


def test_cleanup_shared_preview_path_survives_until_last_owner(tmp_path, monkeypatch):
    registry = FileRegistry()
    monkeypatch.setattr(registry, "_should_delete_path", lambda path: True)
    path = tmp_path / "layer.png"
    path.write_bytes(b"layer")
    old = registry.register_path("previous", str(path))
    retained = registry.register_path("current", str(path))
    registry.cleanup_session("previous")
    assert registry.resolve(old) is None
    assert registry.resolve(retained) == (str(path), "layer.png")
    registry.cleanup_file(retained)
    assert not path.exists()


@pytest.mark.parametrize(("code", "status"), [(errno.ENOSPC, 507), (errno.EACCES, 403)])
def test_export_io_error_survives_worker_and_preserves_destination(tmp_path, monkeypatch, code, status):
    import neroued_3mf

    destination = tmp_path / "complete.3mf"
    destination.write_bytes(b"previous complete 3MF")
    def fail(path, doc, options):
        Path(path).write_bytes(b"partial")
        raise OSError(code, "write failed")
    monkeypatch.setattr(neroued_3mf, "write_to_file", fail)
    with pytest.raises(ExportStorageError) as caught:
        write_3mf_document(destination, None, None)
    error = to_http_exception(pickle.loads(pickle.dumps(caught.value)), "Export")
    assert error.status_code == status
    assert error.detail["stage"] == "write"
    assert error.detail["available_bytes"] >= 0
    assert destination.read_bytes() == b"previous complete 3MF"
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize(("winerror", "status"), [(39, 507), (112, 507), (5, 403), (32, 409), (33, 409)])
def test_windows_storage_failures_keep_os_code(tmp_path, winerror, status):
    from utils.threemf_io import export_storage_error

    cause = OSError("Windows export failed")
    cause.winerror = winerror
    failure = export_storage_error(tmp_path / "result.3mf", "replace", cause, False)
    assert failure.winerror == winerror
    assert to_http_exception(failure, "Export").status_code == status


@pytest.mark.parametrize(("stage", "target"), [("mkdir", "pathlib.Path.mkdir"), ("mkstemp", "tempfile.mkstemp"), ("replace", "os.replace")])
def test_io_stage_and_quota_survive_serialization(tmp_path, monkeypatch, stage, target):
    import neroued_3mf

    def quota(*args, **kwargs):
        raise OSError(errno.EDQUOT, "quota exhausted")
    monkeypatch.setattr(neroued_3mf, "write_to_file", lambda path, *args: Path(path).write_bytes(b"zip"))
    monkeypatch.setattr(target, quota)
    with pytest.raises(ExportStorageError) as caught:
        write_3mf_document(tmp_path / "out.3mf", None, None)
    failure = pickle.loads(pickle.dumps(caught.value))
    assert failure.stage == stage and failure.errno == errno.EDQUOT
    assert to_http_exception(failure, "Export").status_code == 507
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(("free", "status"), [(96 * 1024 ** 2, 507), (2**30, 500)])
def test_native_message_without_errno_needs_low_space_evidence(tmp_path, monkeypatch, free, status):
    from types import SimpleNamespace
    import neroued_3mf
    from utils.threemf_io import export_storage_error

    monkeypatch.setattr("shutil.disk_usage", lambda path: SimpleNamespace(free=free))
    failure = export_storage_error(tmp_path / "out.3mf", "write", neroued_3mf.IOError("Failed to write to 3MF file"), True)
    assert failure.available_bytes == free
    assert to_http_exception(failure, "Export").status_code == status


def test_separate_backing_zip_failure_preserves_existing_output_and_reports_507(tmp_path, monkeypatch):
    import trimesh
    from core.export_plates import export_separate_backing_projects

    scene = trimesh.Scene()
    for name in ("model", "backing"):
        mesh = trimesh.creation.box()
        mesh.metadata["lumina_print_role"] = name
        scene.add_geometry(mesh, geom_name=name)
    target = tmp_path / "export.zip"
    target.write_bytes(b"last successful export")

    def export_plate(*, output_path, **_):
        Path(output_path).write_bytes(b"3mf")

    def full_volume(*_):
        raise OSError(errno.ENOSPC, "volume exhausted")

    monkeypatch.setattr("core.export_plates.ZipFile.write", full_volume)
    with pytest.raises(ExportStorageError) as failure:
        export_separate_backing_projects(
            scene, str(target), project_slot_names=["model", "backing"], exporter=export_plate,
            base_height_mm=1.6, color_height_mm=0.4,
        )
    assert failure.value.stage == "write" and failure.value.output_path == str(target)
    assert to_http_exception(failure.value, "Export").status_code == 507
    assert list(tmp_path.iterdir()) == [target]
    assert target.read_bytes() == b"last successful export"


@pytest.mark.parametrize("height", [0.04, 0.08])
@pytest.mark.parametrize("mode", ["color", "heightmap"])
@pytest.mark.parametrize(("fixed", "override", "optical"), [(5, 0, 5), (8, 10, 10)])
def test_relief_floor_includes_one_physical_backing_layer(height, mode, fixed, override, optical):
    from api.routers.converter.common import _validate_material_archive_relief_minimum_height

    def validate(total):
        _validate_material_archive_relief_minimum_height(
            enable_relief=True, material_source="material_archive", height_mode=mode,
            color_height_map={"ffffff": total}, heightmap_max_height=total,
            material_layer_count=fixed, layer_height_mm=height,
            recipe_overrides=[{"recipe": [1] * override}] if override else [],
        )
    validate((optical + 1) * height)
    with pytest.raises(HTTPException) as caught:
        validate(optical * height)
    assert caught.value.status_code == 422
    assert f"{(optical + 1) * height:.2f} mm" in caught.value.detail


def test_partial_svg_uses_visible_cover_and_hidden_paints_keep_native_geometry(tmp_path):
    from core.pipeline.svg_opacity import should_use_opacity_safe_svg_raster_fallback
    from utils.bambu_3mf_cover import CoverThumbnailBuilder, render_svg_cover

    for opacity, fallback in [("0.5", True), ("0", False)]:
        svg = tmp_path / f"tile-{opacity}.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="64" height="32">'
                       f'<rect width="32" height="32" fill="red" opacity="{opacity}"/></svg>')
        assert should_use_opacity_safe_svg_raster_fallback(
            image_path=str(svg), modeling_mode="vector", color_mode="4-Color (RYBW)", material_source="material_archive",
        ) is fallback
        if fallback:
            image = render_svg_cover(str(svg))
            assert max(image.size) <= 512
            assert image.getchannel("A").getextrema()[0] == 0
            bundle = CoverThumbnailBuilder().build(str(svg))
            assert bundle.warning is None
            cover = np.asarray(Image.open(BytesIO(bundle.plate_main)).convert("RGB"))
            assert np.any(cover[:, :, 0].astype(int) > cover[:, :, 2].astype(int) + 30)


@pytest.mark.parametrize("backend", ["memory", "sql"])
def test_expired_file_keeps_other_download_until_its_own_ttl(tmp_path, backend):
    if backend == "sql":
        sqlalchemy = pytest.importorskip("sqlalchemy")
        from api.file_registry_postgres import PostgresFileRegistryBackend, _METADATA

        engine = sqlalchemy.create_engine("sqlite://")
        _METADATA.create_all(engine)
        registry = PostgresFileRegistryBackend(engine)
    else:
        registry = FileRegistry()
    path = tmp_path / "layers.png"
    path.write_bytes(b"PNG")
    alias = str(tmp_path / "subdir") + "/../layers.png"
    (tmp_path / "subdir").mkdir()
    old = registry.register_path("old", alias, ttl_seconds=-1)
    kept = registry.register_path("new", str(path), ttl_seconds=60)
    assert registry.resolve(old) is None
    assert registry.referenced_paths({str(path), alias}) == {str(path), alias}
    assert registry.resolve(kept) == (str(path), "layers.png")
    registry.cleanup_file(kept)
    assert not path.exists()


@pytest.mark.parametrize("mode", ["5-Color Extended (1444)", "5-Color (Extended)"])
@pytest.mark.parametrize("source", ["sentinel", "material_archive", "lut"])
def test_historical_five_color_separate_backing_uses_active_source(mode, source):
    from pydantic import ValidationError
    from api.schemas.converter import ConvertGenerateRequest
    params = dict(lut_name="__material_archive__" if source == "sentinel" else "sample",
                  material_source=source if source != "sentinel" else "lut", color_mode=mode,
                  structure_mode="Single-sided", separate_backing=True, backing_output="separate_project")
    if source == "lut":
        with pytest.raises(ValidationError, match="Independent backing"):
            ConvertGenerateRequest.model_validate(params)
    else:
        assert ConvertGenerateRequest.model_validate(params).color_mode.value == "5-Color Extended"


@pytest.mark.parametrize(("source", "color", "structure", "face", "density"), [
    ("lut", "5-Color Extended", "Double-sided", "up", "35%"),
    ("lut", "5-Color (Extended)", "Double-sided", "up", "35%"),
    ("material_archive", "5-Color Extended", "Double-sided", "double", "100%"),
    ("material_archive", "5-Color Extended", "Single-sided", "down", "35%"),
])
def test_template_infill_uses_actual_voxel_face(tmp_path, source, color, structure, face, density):
    import trimesh
    from core.custom_3mf_templates import template_export_process_settings
    from core.pipeline.s06_voxel_building import run
    from utils.bambu_3mf_writer import BambuStudio3MFWriter
    ctx = dict(color_mode=color, structure_mode=structure, material_source=source, layer_height_mm=0.08,
               material_matrix=np.ones((2, 2, 5), dtype=np.int16), mask_solid=np.ones((2, 2), dtype=bool),
               matched_rgb=np.zeros((2, 2, 3), dtype=np.uint8), pixel_scale=0.1, spacer_thick=4.0,
               backing_infill_density_percent=35)
    preflight = template_export_process_settings(ctx, slicer="OrcaSlicer", backing_height_mm=4.0)
    run(ctx)
    writer = BambuStudio3MFWriter(str(tmp_path/"print.3mf"), slicer="OrcaSlicer", printer_id="bambu-p2s",
                                  base_height_mm=ctx["bambu_base_height_mm"], face_orientation=ctx["bambu_face_orientation"],
                                  backing_infill_density_percent=35)
    assert ctx["bambu_face_orientation"] == face
    writer.add_mesh(trimesh.creation.box(extents=[5, 5, 4]), "Backing", (255, 255, 255))
    with zipfile.ZipFile(writer.export()) as project:
        actual = json.loads(project.read("Metadata/project_settings.config"))
    assert preflight["sparse_infill_density"] == actual["sparse_infill_density"] == density


def test_local_replacement_preserves_visible_groups_and_their_real_height_identities():
    from api.preview_response_payload import build_preview_response_palette
    red, blue, black = [255, 0, 0], [0, 0, 255], [0, 0, 0]
    matched = np.array([[red, red, red, blue]], dtype=np.uint8)
    palette = build_preview_response_palette({
        "color_palette": [{"hex": "#ff0000", "count": 3, "percentage": 75}, {"hex": "#0000ff", "count": 1, "percentage": 25}],
        "matched_rgb": matched, "height_identity_rgb": np.array([[red, red, black, red]], dtype=np.uint8),
        "mask_solid": np.ones((1, 4), dtype=bool),
    })
    assert {p["matched_hex"]: p["height_key_counts"] for p in palette} == {
        "#ff0000": {"ff0000": 2, "000000": 1}, "#0000ff": {"ff0000": 1},
    }
