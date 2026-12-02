"""Imported project layouts retain their producer and fail before geometry work."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from io import BytesIO
import json
import multiprocessing
from pathlib import Path
import pickle
from unittest.mock import AsyncMock
from uuid import uuid4
from zipfile import ZipFile

import pytest

from core import custom_3mf_templates
from core.errors import CoreValidationError, NativeMaterialSelectionError
from utils import fatcat_metadata as adapter


SOURCE = Path(__file__).parent / "fixtures/fatcat/bambu-p1s-02-user-tuned-native-template.3mf"
DEVICE = {"printer_id": "bambu-p1s", "slicer": "BambuStudio", "nozzle_size": "0.2"}


def _project() -> dict:
    with ZipFile(SOURCE) as package:
        return json.loads(package.read("Metadata/project_settings.config"))


def _invalid_project() -> dict:
    project = _project()
    project["filament_self_index"] = ["0"] * len(project["filament_self_index"])
    return project


def _payload(project: dict) -> bytes:
    output = BytesIO()
    with ZipFile(SOURCE) as source, ZipFile(output, "w") as package:
        for part in source.namelist():
            package.writestr(part, json.dumps(project) if part == "Metadata/project_settings.config" else source.read(part))
    return output.getvalue()


def _saved_template(tmp_path: Path, monkeypatch, project: dict, **metadata) -> str:
    root = tmp_path / "templates"
    root.mkdir(exist_ok=True)
    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: root)
    template_id = uuid4().hex
    (root / f"{template_id}.json").write_text(json.dumps({
        "metadata": {"id": template_id, "slicer": "BambuStudio", **metadata},
        "settings": project,
    }), encoding="utf-8")
    return template_id


def _raise_layout_error_in_worker(project: dict) -> None:
    adapter.read_project_layout(project, slicer_id="BambuStudio")


def test_saved_template_preserves_producer_identity(tmp_path, monkeypatch):
    template_id = _saved_template(
        tmp_path, monkeypatch, _project(),
        source_slicer="BambuStudio", source_version="02.08.02.61",
    )
    loaded = custom_3mf_templates.load_template(template_id)
    assert loaded["_lumina_template_slicer"] == "BambuStudio"
    assert loaded.get("_lumina_template_source_slicer") == "BambuStudio"
    assert loaded.get("_lumina_template_source_version") == "02.08.02.61"


def test_old_template_without_producer_metadata_remains_readable(tmp_path, monkeypatch):
    project = _project()
    template_id = _saved_template(tmp_path, monkeypatch, project)
    loaded = custom_3mf_templates.load_template(template_id)
    assert loaded["version"] == project["version"]
    assert loaded["_lumina_template_slicer"] == "BambuStudio"
    assert not loaded.get("_lumina_template_source_version")


@pytest.mark.parametrize("operation", ["layout", "slots", "compose", "metadata"])
def test_native_calls_receive_source_hints_and_no_internal_settings(monkeypatch, operation):
    import fatcat_metadata as sdk

    project = {**_project(), "_lumina_template_source_slicer": "BambuStudio",
               "_lumina_template_source_version": "02.08.02.61",
               "_lumina_template_plate_value": "Textured PEI Plate"}
    before = json.loads(json.dumps(project))
    calls = []
    function = {"layout": "read_project_layout", "slots": "extract_source_material_slots",
                "compose": "compose_project_settings", "metadata": "read_source_metadata"}[operation]
    real = getattr(sdk, function)

    def record(*args):
        request_index = 2 if operation in {"slots", "metadata"} else 1
        calls.append((json.loads(args[0]), json.loads(args[request_index])))
        return real(*args)

    monkeypatch.setattr(sdk, function, record)
    target = adapter.select_user_template_metadata_target(slicer="BambuStudio", build_plate_id=None)
    if operation == "layout":
        adapter.read_project_layout(project, slicer_id="BambuStudio")
    elif operation == "slots":
        adapter.read_project_material_slots(project, target=target)
    elif operation == "metadata":
        adapter.decode_source_metadata(json.dumps(project), "<config/>", target=target)
    else:
        request = {
            "slicer_id": target.slicer_id, "application_version": target.application_version,
            "hardware_mode": "preserve_source", "material_mode": "preserve_template",
            "filament_slot_mode": "preserve",
            "preserve_source_material_settings": True,
            "source_materials": [{"name": name, "colour": colour} for name, colour in
                                 zip(project["filament_settings_id"], project["filament_colour"])],
        }
        result = adapter.compose_project_settings(project, request)
        assert not any(k.startswith("_lumina_template_") for k in json.loads(result["project_settings_json"]))
    assert calls
    sent, request = calls[-1]
    assert request.get("source_slicer") == "BambuStudio"
    assert request.get("source_version") == "02.08.02.61"
    assert not any(k.startswith("_lumina_template_") for k in sent)
    assert project == before


def test_layout_error_survives_a_real_spawn_worker_and_maps_to_422():
    from api.errors import to_http_exception

    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        future = pool.submit(_raise_layout_error_in_worker, _invalid_project())
        with pytest.raises(CoreValidationError) as failure:
            future.result(timeout=45)
    assert not isinstance(failure.value, NativeMaterialSelectionError)
    response = to_http_exception(failure.value, "Model export")
    assert response.status_code == 422
    assert response.detail["code"] == "template_layout_error"
    assert response.detail["field"] == "filament_self_index"
    assert response.detail["source_slots"] == 2
    assert "3MF" in response.detail["message"]


def test_native_selection_error_keeps_its_type_across_serialization():
    selection = {"device_profile_id": "BambuStudio:bbl:bambu-lab-p1s:0.2",
                 "issues": [{"message": "Choose a compatible material preset."}]}
    restored = pickle.loads(pickle.dumps(NativeMaterialSelectionError(selection)))
    assert isinstance(restored, NativeMaterialSelectionError)
    assert restored.material_selection == selection


def test_each_merge_source_keeps_its_own_producer_and_strips_internal_keys():
    from utils.merged_bambu_3mf_writer import MaterialSlot
    from tests.template_slot_layout_fixtures import synthetic_p2s_template, width_directory

    target = adapter.select_user_template_metadata_target(slicer="BambuStudio", build_plate_id=None)
    project, _variants, devices = synthetic_p2s_template()
    first = {**project, "_lumina_template_source_slicer": "BambuStudio",
             "_lumina_template_source_version": "02.08.02.61"}
    second = {**project, "version": "02.09.02.62", "filament_dev_value_count": width_directory(devices),
              "_lumina_template_source_slicer": "BambuStudio",
              "_lumina_template_source_version": "02.09.02.62", "_lumina_template_plate_value": "internal"}
    slots = [MaterialSlot(i, f"Material {i}", colour, f"Public-{i}")
             for i, colour in enumerate(first["filament_colour"])]
    request = adapter.build_merged_project_settings_request(
        target=target, sources=[("0", first, slots), ("1", second, slots)],
    )
    assert [item["source_version"] for item in request["merge_sources"]] == ["02.08.02.61", "02.09.02.62"]
    assert not any(key.startswith("_lumina_template_") for key in request["merge_sources"][1]["project_settings"])
    result = adapter.compose_project_settings(first, request)
    assert not any(key.startswith("_lumina_template_") for key in json.loads(result["project_settings_json"]))


def test_separate_backing_preflight_resolves_legacy_boundaries_before_geometry(tmp_path, monkeypatch):
    from config import LUTMetadata, PaletteEntry
    from core.errors import TemplateLayoutError
    from core.export_material_selection import resolve_export_material_selection
    from tests.template_slot_layout_fixtures import synthetic_p2s_template

    project, _variants, _devices = synthetic_p2s_template()
    # Two or more unidentified old preset groups cannot be split from their
    # flattened device array. Unchanged projects can still preserve it intact.
    project["filament_settings_id"] = [f"Local material {i}" for i in range(9)]
    project["inherits_group"] = ["", *[f"Local parent {i}" for i in range(9)], ""]
    template_id = _saved_template(tmp_path, monkeypatch, project, source_slicer="BambuStudio", source_version="02.08.02.61")
    metadata = LUTMetadata(palette=[PaletteEntry(color="White", material="PLA") for _ in range(9)])
    source = {"lut_metadata": metadata, "slot_names": [f"Optical {i}" for i in range(9)],
              "preview_colors": {i: [i, 20, 40, 255] for i in range(9)}}
    params = {"slicer": "BambuStudio", "custom_3mf_template_id": template_id}
    assert resolve_export_material_selection(params, source_context=source)["ready"]
    with pytest.raises(TemplateLayoutError) as failure:
        resolve_export_material_selection({**params, "backing_output": "separate_project"}, source_context=source)
    assert failure.value.layout["domain"] == "material_device"


@pytest.mark.parametrize("route", ["raster", "vector", "surface", "separate_backing"])
def test_preflight_uses_the_writer_projection_for_each_print_project(tmp_path, monkeypatch, route):
    from config import LUTMetadata, PaletteEntry
    from core.export_material_selection import resolve_export_material_selection
    from tests.template_slot_layout_fixtures import synthetic_p2s_template
    from utils.bambu_3mf_writer import BambuStudio3MFWriter

    project, _, _ = synthetic_p2s_template()
    template_id = _saved_template(tmp_path, monkeypatch, project, source_slicer="BambuStudio", source_version="02.08.02.61")
    names = [f"Optical {i}" for i in range(9)]
    source = {
        "lut_metadata": LUTMetadata(palette=[PaletteEntry(color=name, material="PLA") for name in names]),
        "slot_names": names, "preview_colors": {i: [i, 20, 40, 255] for i in range(9)},
        "surface_overlay_enabled": route == "surface",
    }
    density = 100 if route == "surface" else 40
    params = {"slicer": "BambuStudio", "printer_id": "bambu-p2s", "custom_3mf_template_id": template_id, "layer_height_mm": 0.04,
              "spacer_thick": 1.6, "modeling_mode": "vector" if route == "vector" else "high-fidelity",
              "backing_infill_density_percent": density,
              "backing_output": "separate_project" if route == "separate_backing" else "same_project"}
    captured = []
    monkeypatch.setattr(adapter, "compose_project_settings", lambda template, request: captured.append(request))
    resolve_export_material_selection(params, source_context=source)
    assert len(captured) == 1

    native_settings = {"layer_height": "0.04"}
    if route != "surface":
        native_settings["initial_layer_height"] = "0.04"
    if route == "vector":
        native_settings.update(line_width="0.42", initial_layer_line_width="0.42")
    expected_indices = [0] if route == "separate_backing" else list(range(9))
    palette = [(names[i], (i, 20, 40)) for i in expected_indices]
    writer = BambuStudio3MFWriter(
        str(tmp_path / "comparison.3mf"), printer_id="bambu-p2s", custom_3mf_template_id=template_id, settings=native_settings,
        base_height_mm=1.6, backing_infill_density_percent=density, material_types={name: "PLA" for name, _ in palette},
        preserve_template_filament_slots=False if route == "separate_backing" else None,
    )
    writer._set_project_palette([name for name, _ in palette], dict(palette), {names[i]: i for i in expected_indices})
    writing = writer._build_fatcat_project_request(palette, writer._select_metadata_target())
    assert captured[0] == writing


def test_import_rejects_invalid_layout_without_saving_a_template(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from api.app import app

    root = tmp_path / "templates"
    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: root)
    response = TestClient(app, base_url="http://localhost:8000", raise_server_exceptions=False).post(
        "/api/system/3mf-templates",
        files={"file": ("invalid.3mf", _payload(_invalid_project()), "application/octet-stream")},
        headers={"Origin": "http://localhost:4174"},
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "template_layout_error"
    assert response.json()["detail"]["field"] == "filament_self_index"
    assert not list(root.glob("*.json"))


def test_generate_rejects_a_saved_invalid_layout_before_dispatch(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from api.app import app
    from api.dependencies import get_file_registry, get_session_store, get_worker_pool
    from api.file_registry import FileRegistry
    from api.session_store import SessionStore
    from api.worker_pool import WorkerPoolManager
    from tests.test_converter_generate_error_language_unit import _seed_generate_session

    template_id = _saved_template(tmp_path, monkeypatch, _invalid_project())
    store, registry = SessionStore(), FileRegistry()
    pool = AsyncMock(spec=WorkerPoolManager)
    pool.submit_timed.side_effect = AssertionError("invalid template reached geometry worker")
    session_id = _seed_generate_session(store, tmp_path)
    monkeypatch.setitem(app.dependency_overrides, get_session_store, lambda: store)
    monkeypatch.setitem(app.dependency_overrides, get_file_registry, lambda: registry)
    monkeypatch.setitem(app.dependency_overrides, get_worker_pool, lambda: pool)
    try:
        response = TestClient(app, raise_server_exceptions=False).post("/api/convert/generate", json={
            "session_id": session_id,
            "params": {**DEVICE, "custom_3mf_template_id": template_id, "lut_name": "test_lut"},
        })
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "template_layout_error"
        assert response.json()["detail"]["field"] == "filament_self_index"
        pool.submit_timed.assert_not_awaited()
    finally:
        registry.clear_all()
        store.clear_all()


@pytest.mark.parametrize("value,valid", [
    ("x", False), (2.7, False), ("2.7", False), (True, False), (2.0, False),
    (7, False), (-1, False), ("6", True), (6, True),
])
def test_p3c_manual_slot_validation_at_the_http_boundary(tmp_path, monkeypatch, value, valid):
    from fastapi.testclient import TestClient
    from api.app import app
    from api.dependencies import get_file_registry, get_session_store, get_worker_pool
    from api.file_registry import FileRegistry
    from api.session_store import SessionStore
    from api.worker_pool import WorkerPoolManager
    from tests.test_converter_generate_error_language_unit import _seed_generate_session

    version = "02.09.02.62"
    project = json.loads(adapter.compose_builtin_project_settings({
        "project_source": "fatcat_native", "slicer_id": "BambuStudio", "application_version": version,
        "machine_uid": "bambu-lab:p3c", "nozzle_uid": "nozzle:0.4mm",
        "source_materials": [{"name": str(i), "colour": f"#aa00{i:02x}", "material_type": "PLA"} for i in range(4)],
    })["project_settings_json"])
    project.update(filament_map_mode="Nozzle Manual", filament_nozzle_map=[0, value, 2, 3], filament_volume_map=["0"] * 4)
    original = BytesIO()
    with ZipFile(original, "w") as package:
        package.writestr("Metadata/project_settings.config", json.dumps(project))
        package.writestr("3D/3dmodel.model", f'<model><metadata name="Application">BambuStudio-{version}</metadata></model>')
    template_id = _saved_template(tmp_path, monkeypatch, project, source_slicer="BambuStudio", source_version=version)
    client = TestClient(app, base_url="http://localhost:8000", raise_server_exceptions=False)
    imported = client.post("/api/system/3mf-templates", files={"file": ("manual.3mf", original.getvalue())},
                           headers={"Origin": "http://localhost:4174"})
    if valid:
        assert imported.status_code == 200, imported.text
        return
    store, registry = SessionStore(), FileRegistry()
    pool = AsyncMock(spec=WorkerPoolManager)
    monkeypatch.setitem(app.dependency_overrides, get_session_store, lambda: store)
    monkeypatch.setitem(app.dependency_overrides, get_file_registry, lambda: registry)
    monkeypatch.setitem(app.dependency_overrides, get_worker_pool, lambda: pool)
    try:
        generated = client.post("/api/convert/generate", json={
            "session_id": _seed_generate_session(store, tmp_path), "params": {
                "printer_id": "bambu-p3c", "slicer": "BambuStudio", "nozzle_size": "0.4",
                "custom_3mf_template_id": template_id, "lut_name": "test_lut",
            },
        })
        for response in (imported, generated):
            assert response.status_code == 422, response.text
            detail = response.json()["detail"]
            assert detail["code"] == "template_layout_error"
            assert detail["field"] == "filament_nozzle_map" and detail["material_position"] == 2
            assert detail["source_version"] == version and detail["source_slicer"] == "BambuStudio"
            assert "material 2" in detail["message"] and version in detail["message"]
        pool.submit_timed.assert_not_awaited()
    finally:
        registry.clear_all()
        store.clear_all()


def test_generate_maps_a_deserialized_worker_layout_error_to_422(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from api.app import app
    from api.dependencies import get_file_registry, get_session_store, get_worker_pool
    from api.file_registry import FileRegistry
    from api.session_store import SessionStore
    from api.worker_pool import WorkerPoolManager
    from tests.test_converter_generate_error_language_unit import _seed_generate_session

    class LayoutFailingPool(WorkerPoolManager):
        async def submit_timed(self, _function, *_args, **_kwargs):
            # Simulate a template becoming invalid after API preflight. The
            # actual SDK error still crosses the real spawn worker boundary.
            return await super().submit_timed(_raise_layout_error_in_worker, _invalid_project())

    store, registry, pool = SessionStore(), FileRegistry(), LayoutFailingPool(max_workers=1)
    session_id = _seed_generate_session(store, tmp_path)
    monkeypatch.setitem(app.dependency_overrides, get_session_store, lambda: store)
    monkeypatch.setitem(app.dependency_overrides, get_file_registry, lambda: registry)
    monkeypatch.setitem(app.dependency_overrides, get_worker_pool, lambda: pool)
    pool.start()
    try:
        response = TestClient(app, raise_server_exceptions=False).post("/api/convert/generate", json={
            "session_id": session_id, "params": {**DEVICE, "lut_name": "test_lut"},
        })
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "template_layout_error"
        assert response.json()["detail"]["field"] == "filament_self_index"
        assert pool.is_alive
    finally:
        pool.shutdown(wait=True)
        registry.clear_all()
        store.clear_all()
