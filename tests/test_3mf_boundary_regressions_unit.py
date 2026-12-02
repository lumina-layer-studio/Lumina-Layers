"""Reject damaged assets at the HTTP boundary and keep native 3MF paths usable."""

from copy import copy
from io import BytesIO
import json
from pathlib import Path
from uuid import uuid4
import zipfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest
import trimesh

from api.routers.converter import export_materials
from api.routers import projects, system
from core import custom_3mf_templates
from utils.bambu_3mf_writer import BambuStudio3MFWriter


NATIVE_TEMPLATE = Path(__file__).parent / "fixtures/fatcat/bambu-p1s-02-user-tuned-native-template.3mf"
TEMPLATE_ROUTE = "/api/system/3mf-templates"
SETTINGS_PART = "Metadata/project_settings.config"


@pytest.fixture
def template_api(tmp_path, monkeypatch):
    root = tmp_path / "本地 数据" / "3mf-templates"
    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: root)
    app = FastAPI()
    app.include_router(system.router)
    app.include_router(export_materials.router)
    app.include_router(projects.router)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, root


def _rewritten_template(settings: str | bytes) -> bytes:
    payload = BytesIO()
    with ZipFile(NATIVE_TEMPLATE) as source, ZipFile(payload, "w", ZIP_DEFLATED) as target:
        for name in source.namelist():
            target.writestr(name, settings if name == SETTINGS_PART else source.read(name))
    return payload.getvalue()


@pytest.mark.parametrize("payload", [b"damaged zip", b"PK\x03\x04"])
def test_invalid_3mf_container_returns_readable_json_and_writes_no_template(template_api, payload):
    client, root = template_api
    response = client.post(TEMPLATE_ROUTE, files={"file": ("损坏 模板.3mf", payload)})
    assert response.status_code == 422
    assert "printer and material settings" in response.json()["detail"]
    assert list(root.glob("*")) == []


def test_3mf_import_rejects_undecodable_settings_without_publishing_a_template(template_api):
    client, root = template_api
    response = client.post(TEMPLATE_ROUTE, files={"file": ("bad config.3mf", _rewritten_template(b"\xff"))})
    assert response.status_code == 422
    assert "printer and material settings" in response.json()["detail"]
    assert list(root.glob("*")) == []


def test_invalid_template_id_returns_json_before_touching_local_storage(template_api):
    client, root = template_api
    response = client.delete(f"{TEMPLATE_ROUTE}/invalid:template")
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid custom 3MF template ID"
    assert not root.exists()


@pytest.mark.parametrize(("limit", "value", "code"), [
    ("TEMPLATE_MAX_ARCHIVE_BYTES", 64, "zip_archive_too_large"),
    ("TEMPLATE_MAX_ENTRIES", 1, "zip_too_many_entries"),
    ("TEMPLATE_MAX_PART_BYTES", 4, "zip_entry_too_large"),
    ("TEMPLATE_MAX_EXPANDED_BYTES", 8, "zip_expanded_too_large"),
])
def test_import_budget_preserves_existing_template(template_api, monkeypatch, limit, value, code):
    client, root = template_api
    payload = NATIVE_TEMPLATE.read_bytes()
    original = client.post(TEMPLATE_ROUTE, files={"file": ("original.3mf", payload)})
    assert original.status_code == 200, original.text
    saved = root / f"{original.json()['id']}.json"
    saved_bytes = saved.read_bytes()
    monkeypatch.setattr(custom_3mf_templates, limit, value, raising=False)

    response = client.post(TEMPLATE_ROUTE, files={"file": ("over budget.3mf", payload)})

    assert response.status_code == 413
    assert response.json()["detail"]["code"] == code
    assert list(root.iterdir()) == [saved]
    assert saved.read_bytes() == saved_bytes


@pytest.mark.parametrize(("limit", "code"), [
    ("TEMPLATE_MAX_ENTRIES", "zip_too_many_entries"),
    ("ZIP_MAX_CENTRAL_DIRECTORY_BYTES", "zip_central_directory_too_large"),
    ("underreported_count", "zip_too_many_entries"),
])
def test_native_template_directory_budget_rejects_before_allocating_zipinfo(template_api, monkeypatch, limit, code):
    from core import zip_budget

    client, root = template_api
    payload = NATIVE_TEMPLATE.read_bytes()
    with ZipFile(BytesIO(payload)) as original:
        assert len(original.infolist()) == 19
    allocated = []
    original_init = ZipInfo.__init__

    def track_init(info, *args, **kwargs):
        allocated.append(info)
        original_init(info, *args, **kwargs)

    monkeypatch.setattr(ZipInfo, "__init__", track_init)
    if limit == "underreported_count":
        read_end_record = zipfile._EndRecData

        def underreported_end_record(stream):
            end = read_end_record(stream)
            end[zipfile._ECD_ENTRIES_TOTAL] = 1
            return end

        monkeypatch.setattr(zipfile, "_EndRecData", underreported_end_record)
    if limit == "ZIP_MAX_CENTRAL_DIRECTORY_BYTES":
        monkeypatch.setattr(zip_budget, limit, 1, raising=False)
    else:
        monkeypatch.setattr(custom_3mf_templates, "TEMPLATE_MAX_ENTRIES", 1)
    response = client.post(TEMPLATE_ROUTE, files={"file": ("native.3mf", payload)})

    assert response.status_code == 413
    assert response.json()["detail"]["code"] == code
    assert allocated == []
    assert not root.exists()


def test_imports_small_zip64_template(template_api, monkeypatch):
    client, _ = template_api
    payload = BytesIO()
    with monkeypatch.context() as writer_settings:
        writer_settings.setattr(zipfile, "ZIP64_LIMIT", 64)
        with ZipFile(NATIVE_TEMPLATE) as source, ZipFile(payload, "w", ZIP_DEFLATED) as target:
            for name in source.namelist():
                target.writestr(name, source.read(name))

    assert zipfile.stringEndArchive64 in payload.getvalue()
    response = client.post(TEMPLATE_ROUTE, files={"file": ("native-zip64.3mf", payload.getvalue())})
    assert response.status_code == 200, response.text


def test_3mf_bounds_part_read_when_declared_size_is_lower(template_api, monkeypatch):
    client, root = template_api
    payload = NATIVE_TEMPLATE.read_bytes()
    original_getinfo = ZipFile.getinfo
    original_infolist = ZipFile.infolist

    def declared_info(info):
        if info.filename == SETTINGS_PART:
            info = copy(info)
            info.file_size = 2
        return info

    with ZipFile(BytesIO(payload)) as archive:
        limit = archive.getinfo(SETTINGS_PART).file_size - 1
    monkeypatch.setattr(ZipFile, "getinfo", lambda archive, name: declared_info(original_getinfo(archive, name)))
    monkeypatch.setattr(ZipFile, "infolist", lambda archive: [declared_info(info) for info in original_infolist(archive)])
    monkeypatch.setattr(custom_3mf_templates, "TEMPLATE_MAX_PART_BYTES", limit, raising=False)

    response = client.post(TEMPLATE_ROUTE, files={"file": ("template.3mf", payload)})

    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "zip_entry_too_large"
    assert not root.exists()


@pytest.mark.parametrize("document", [
    b'{"metadata":',
    b'{"metadata":{"slicer":"BambuStudio"}}',
    b'{"metadata":{"slicer":"BambuStudio"},"settings":[]}',
    b'{"metadata":null,"settings":{}}',
    b'\xff',
])
def test_export_preflight_reports_corrupt_saved_template_without_overwriting_it(template_api, document):
    client, root = template_api
    root.mkdir(parents=True)
    template_id = uuid4().hex
    saved = root / f"{template_id}.json"
    saved.write_bytes(document)
    response = client.post("/export-materials", json={"params": {
        "lut_name": "unused.json", "printer_id": "bambu-p1s", "slicer": "BambuStudio",
        "nozzle_size": "0.2", "custom_3mf_template_id": template_id,
    }})
    assert response.status_code == 422
    assert response.json()["detail"] == {
        "code": "core_validation_error",
        "message": "The saved 3MF template is damaged. Import the original template again.",
        "recoverable": True,
    }
    assert saved.read_bytes() == document
    captured = client.get(f"/api/projects/templates/{template_id}")
    assert captured.status_code == 404
    assert captured.json()["detail"] == "The project's custom 3MF template is unavailable"


def test_unrestricted_template_exports_to_unicode_paths_with_real_cover(template_api, tmp_path):
    client, root = template_api
    with ZipFile(NATIVE_TEMPLATE) as source:
        settings = json.loads(source.read(SETTINGS_PART))
    settings["print_compatible_printers"] = []
    response = client.post(TEMPLATE_ROUTE, files={"file": (
        "彩色 模板.3mf", _rewritten_template(json.dumps(settings)),
    )})
    assert response.status_code == 200, response.text
    template = response.json()
    assert template["name"] == "彩色 模板"
    assert (root / f"{template['id']}.json").is_file()
    image_path = tmp_path / "底图 色块.png"
    Image.new("RGB", (30, 20), (180, 30, 60)).save(image_path)
    export_path = tmp_path / "彩色 成品.3mf"
    writer = BambuStudio3MFWriter(
        str(export_path), printer_id="bambu-p1s", slicer="BambuStudio", nozzle_size="0.2",
        custom_3mf_template_id=template["id"], cover_source=str(image_path),
    )
    writer.add_mesh(trimesh.creation.box((3, 3, .6)), "Slot 1", (180, 30, 60))
    writer.export()
    with ZipFile(export_path) as package:
        assert package.testzip() is None
        assert json.loads(package.read(SETTINGS_PART))["print_compatible_printers"] == ["Bambu Lab P1S 0.2 nozzle"]
        with Image.open(BytesIO(package.read("Auxiliaries/.thumbnails/thumbnail_3mf.png"))) as thumbnail:
            assert thumbnail.size == (240, 180)
            assert thumbnail.convert("RGB").getpixel((120, 90)) == (180, 30, 60)
