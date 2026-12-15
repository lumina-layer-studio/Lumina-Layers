"""Material project portability through the save and session APIs."""

import asyncio
import io
import json
from pathlib import Path
import shutil
import zipfile

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient
import pytest

from api import project_resources as resources
from api.routers.projects import router
from core.material_lut_provider import load_materials
from core.projects.materials import pack_material_source, unpack_material_source
from core.single_stage import material_files, material_library, material_package


def _material(root, name):
    directory = root / name
    (directory / "data").mkdir(parents=True)
    (directory / "material.json").write_text(json.dumps({
        "material_name": name.split("/")[-1], "material_type": "PLA", "source_path": "/private/photo",
        "material_summary": {"estimated_rgb": [60, 70, 80], "image": "/private/file"},
        "stage_a_params_file": r"data\参数.json",
    }))
    (directory / "data/参数.json").write_text(json.dumps({
        "parameters": {"channels": [{"E": [.1, .2, .3], "k": [1, 2, 3], "path": "/private/log"}]},
        "fitted_substrates": {"white": {"C0": [.7, .8, .9]}},
    }))
    (directory / "photo.png").write_bytes(bytes(range(256)) * 64)


def _zip(members):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for path, data in members.items():
            archive.writestr(path, data)
    return output.getvalue()


def _open(data, names):
    return asyncio.run(resources.stage_project_resources(None, UploadFile(file=io.BytesIO(data)), names))


def test_save_and_reopen_without_library_or_installer(tmp_path, monkeypatch):
    library = tmp_path / "library"
    names = ["长" * 80 + "/多层/P家/PLA红色", "P家PLA红色", "底板/白"]
    for name in names:
        _material(library, name)
    temp = tmp_path / ("deep" * 32)
    temp.mkdir()
    monkeypatch.setattr(resources, "TEMP_DIR", str(temp))
    monkeypatch.setattr(material_files, "MATERIALS_DIR", str(library))

    def forbidden(*args, **kwargs):
        pytest.fail("Project capture or restore touched the library installer")

    monkeypatch.setattr(material_library, "material_library_lock", forbidden)
    monkeypatch.setattr(material_files, "_invalidate_material_library_cache", forbidden)
    monkeypatch.setattr(material_library.material_access, "publish_material", forbidden)
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).post("/api/projects/material-source", json={"directory_names": names + names})
    assert response.status_code == 200
    data = response.content
    assert not (library / "_sync").exists()
    shutil.rmtree(library)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert len(archive.namelist()) == 7
        assert all(path.endswith(".json") and b"/private" not in archive.read(path) for path in archive.namelist())
    bundle = tmp_path / "bundle.zip"
    bundle.write_bytes(data)
    manifest = material_package.validate_material_bundle_archive(archive_path=str(bundle))
    assert [item["local_directory"] for item in manifest["packages"]] == names
    staged = _open(data, names[:2])
    try:
        root = Path(staged.materials_dir)
        assert sorted(path.name for path in root.iterdir()) == ["0", "1", "2", "project_materials_index.json"]
        assert sorted(path.name for path in root.rglob("*") if path.is_file()) == (
            ["material.json"] * 3 + ["project_materials_index.json"] + ["stage_a.json"] * 3
        )
        assert not list(Path(staged.root).rglob("_sync"))
        actual = load_materials(names[::-1], materials_dir=str(root))
        assert [item.directory_name for item in actual] == names[::-1]
        assert actual[0].name == "白"
        assert actual[0].C0_white.tolist() == [.7, .8, .9]
        assert actual[0].estimated_rgb.tolist() == [60, 70, 80]
        assert material_files.resolve_saved_material_dir(root, r"底板\白") == root / "2"
        (root / material_files.PROJECT_MATERIALS_INDEX).write_text('{"bad":"../escape"}')
        with pytest.raises(ValueError, match="slot"):
            material_files.resolve_saved_material_dir(root, "bad")
    finally:
        resources.discard_project_resources(staged)
    assert not list(temp.iterdir())


@pytest.mark.parametrize("prefix,manifest", [("", False), ("materials/", False), ("materials/", True), ("", True)])
def test_raw_and_export_archives(tmp_path, prefix, manifest):
    name = "P家/红"
    _material(tmp_path, name)
    members = {prefix + path.relative_to(tmp_path).as_posix(): path.read_bytes()
               for path in tmp_path.rglob("*.json")}
    if manifest:
        members["lumina_material_export.json"] = json.dumps({
            "kind": "lumina_material_export", "directory_names": [name],
        })
    root = unpack_material_source(_zip(members), tmp_path / "slots")
    assert load_materials([name], materials_dir=root)[0].name == "红"


@pytest.mark.parametrize("failure,code", [
    ("bad", "corrupt_archive"), ("traversal", "corrupt_archive"), ("drive", "corrupt_archive"),
    ("quota", "corrupt_archive"), ("missing", "missing_material_file"),
    ("hash", "integrity_mismatch"), ("name", "material_not_in_project"),
    ("permission", "filesystem_error"),
])
def test_failures_are_redacted_and_remove_session(tmp_path, monkeypatch, caplog, failure, code):
    monkeypatch.setattr(resources._log, "handlers", [caplog.handler])
    name = "PrivateBrand/Red"
    _material(tmp_path, name)
    data = pack_material_source([name], materials_dir=str(tmp_path))
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = {key: archive.read(key) for key in archive.namelist()}
    stage = f"materials/{name}/stage_a.json"
    if failure == "missing":
        del members[stage]
    if failure == "hash":
        members[stage] = members[stage].replace(b"0.1", b"0.2")
    if failure == "traversal":
        members["../unsafe"] = b"x"
    if failure == "drive":
        members[r"C:\unsafe"] = b"x"
    if failure == "quota":
        monkeypatch.setenv("LUMINA_MATERIAL_PACKAGE_MAX_ZIP_ENTRIES", "1")
    if failure == "permission":
        def denied(*args, **kwargs):
            raise PermissionError("PrivateBrand")
        monkeypatch.setattr(Path, "write_bytes", denied)
    temp = tmp_path / "sessions"
    temp.mkdir()
    monkeypatch.setattr(resources, "TEMP_DIR", str(temp))
    with pytest.raises(HTTPException) as error:
        _open(b"broken" if failure == "bad" else _zip(members), ["other" if failure == "name" else name])
    assert error.value.detail == {"stage": "project_material", "code": code}
    assert not list(temp.iterdir())
    assert any(getattr(record, "error_code", None) == code for record in caplog.records)
    assert "PrivateBrand" not in caplog.text
