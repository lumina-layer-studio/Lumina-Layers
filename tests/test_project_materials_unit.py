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


def _members(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {key: archive.read(key) for key in archive.namelist()}


@pytest.mark.parametrize("kind", ["raw_wrapper", "hidden_wrapper", "history", "legacy_case"])
def test_legacy_project_layouts(tmp_path: Path, kind: str) -> None:
    name = "Brand/Red"
    _material(tmp_path, name)
    members = _members(pack_material_source([name], materials_dir=str(tmp_path)))
    if kind == "hidden_wrapper":
        members["lumina_material_export.json"] = json.dumps({
            "kind": "lumina_material_export", "directory_names": [name],
        }).encode()
        members = {"Folder/" + key: data for key, data in members.items()}
        members.update({".DS_Store": b"-", "__MACOSX/Folder/._material.json": b"-"})
    else:
        prefix = ("Folder/" if kind == "raw_wrapper" else "materials/") + name + "/"
        stage = "STAGE_a_PARAMETERS.JSON" if kind == "legacy_case" else "stage_A_parameters.json"
        members = {
            prefix + "material.json": b'{"material_name":"Red","stage_a_params_file":null}',
            prefix + stage: members["materials/Brand/Red/stage_a.json"],
        }
        if kind == "history":
            members[prefix + "runs/001/material.json"] = b"{}"
        if kind == "legacy_case":
            members["lumina_material_export.json"] = json.dumps({
                "kind": "lumina_material_export", "directory_names": [name, name], "material_count": 1,
            }).encode()
    staged = _open(_zip(members), [name])
    try:
        assert load_materials([name], materials_dir=staged.materials_dir)[0].name == "Red"
        assert json.loads((Path(staged.materials_dir) / material_files.PROJECT_MATERIALS_INDEX).read_bytes()) == {name: "0"}
    finally:
        resources.discard_project_resources(staged)


@pytest.mark.parametrize("field", [None, "material_id", "revision_id"])
def test_windows_manifest_paths_and_identity(tmp_path: Path, field: str | None) -> None:
    _material(tmp_path, "Red")
    members = _members(pack_material_source(["Red"], materials_dir=str(tmp_path)))
    members["materials/Red/STAGE_A.JSON"] = members.pop("materials/Red/stage_a.json")
    key = "lumina_material_bundle.json"
    manifest = json.loads(members[key])
    package = manifest["packages"][0]
    for record in package["files"]:
        record["path"] = record["path"].replace("/", "\\")
    if field:
        package[field] = " " if field == "revision_id" else 123
    members[key] = json.dumps(manifest).encode()
    if field:
        with pytest.raises(HTTPException) as error:
            _open(_zip(members), ["Red"])
        assert error.value.detail["code"] == "corrupt_archive"
    else:
        resources.discard_project_resources(_open(_zip(members), ["Red"]))


@pytest.mark.parametrize("value", [-1, 256, float("nan"), float("inf"), None])
def test_invalid_preview_rgb_is_discarded(tmp_path: Path, value: float | None) -> None:
    _material(tmp_path, "Red")
    path = tmp_path / "Red/material.json"
    metadata = json.loads(path.read_bytes())
    metadata["material_summary"]["estimated_rgb"][1] = value
    path.write_text(json.dumps(metadata))
    data = pack_material_source(["Red"], materials_dir=str(tmp_path))
    assert "material_summary" not in json.loads(_members(data)["materials/Red/material.json"])
    resources.discard_project_resources(_open(data, ["Red"]))


def test_replacement_between_identity_and_stage_read_aborts_capture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _material(tmp_path, "Red")
    original = Path.read_bytes

    def replace_after_read(path: Path) -> bytes:
        data = original(path)
        if path == tmp_path / "Red/material.json":
            path.parent.rename(tmp_path / "old")
            _material(tmp_path, "Red")
            stage = tmp_path / "Red/data/参数.json"
            stage.write_bytes(original(stage).replace(b"0.1", b"0.9"))
        return data

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    with pytest.raises(OSError, match="changed during capture"):
        pack_material_source(["Red"], materials_dir=str(tmp_path))


def test_unreadable_project_index_is_filesystem_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _material(tmp_path, "Red")
    data = pack_material_source(["Red"], materials_dir=str(tmp_path))
    original = Path.read_text

    def deny_index(path: Path, **kwargs: object) -> str:
        if path.name == material_files.PROJECT_MATERIALS_INDEX:
            raise PermissionError("index")
        return original(path, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_index)
    with pytest.raises(HTTPException) as error:
        _open(data, ["Red"])
    assert error.value.detail["code"] == "filesystem_error"


def test_cancel_joins_unpack_before_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    started, finish = threading.Event(), threading.Event()
    monkeypatch.setattr(resources, "TEMP_DIR", str(tmp_path))

    def delayed(data: bytes, destination: Path, names: list[str]) -> str:
        started.set()
        assert finish.wait(5)
        destination.mkdir(parents=True)
        return str(destination)

    monkeypatch.setattr(resources, "unpack_material_source", delayed)

    async def cancel() -> None:
        task = asyncio.create_task(resources.stage_project_resources(None, UploadFile(file=io.BytesIO(b"x")), ["Red"]))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("index,backing,expected", [(None, None, 0), (1, None, 1), (2, "Backing/White", 2), (2, "Absent", None)])
def test_project_catalog_backing(tmp_path: Path, index: int | None, backing: str | None, expected: int | None) -> None:
    from api.dependencies import get_worker_pool
    from api.routers.converter import preview
    from core.pipeline._input_validation_common import _apply_material_archive_branch
    import logging

    names = ["Brand/Red", "Blue"]
    for name in [*names, "Backing/White"]:
        _material(tmp_path, name)
    data = pack_material_source([*names, "Backing/White"], materials_dir=str(tmp_path))

    class Pool:
        async def submit(self, worker, *args):
            assert args[:2] == (names, expected)
            assert args[-1] == backing
            for dynamic in (False, True):
                ctx = {"selected_materials": names, "material_backing_material_index": expected,
                       "material_backing_material_dir_name": backing, "materials_dir": args[-2],
                       "material_dynamic_layer_count_enabled": dynamic}
                assert _apply_material_archive_branch(ctx, log=logging.getLogger(), event_prefix="test") == "validated"
                assert ctx["slot_names"][expected] == ["Red", "Blue", "White"][expected]
                assert [m.directory_name for m in ctx["_material_params"] if not m.backing_only] == names
            return True

    app = FastAPI()
    app.include_router(preview.router)
    app.dependency_overrides[get_worker_pool] = Pool
    fields = dict(selected_materials=names, material_min_layer_count=5, material_max_layer_count=6, material_layer_height_mm=.08)
    if index is not None:
        fields["material_backing_material_index"] = index
    if backing:
        fields["material_backing_material_dir_name"] = backing
    with TestClient(app) as client:
        response = client.post("/prepare-material-catalog", data=fields, files={"project_materials": ("m.zip", data)})
    if expected is None:
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "material_not_in_project"
    else:
        assert response.json() == {"cached": True}


def test_draft_requires_embedded_backing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _material(tmp_path, "Red")
    data = pack_material_source(["Red"], materials_dir=str(tmp_path))
    temp = tmp_path / "sessions"
    temp.mkdir()
    monkeypatch.setattr(resources, "TEMP_DIR", str(temp))
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        for names in [["Red"], ["Red", "Backing/White"]]:
            response = client.post("/api/projects/material-source/validate", data={"directory_names": names},
                                   files={"project_materials": ("materials.zip", data)})
            if len(names) == 1:
                assert response.status_code == 204
            else:
                assert response.json()["detail"]["code"] == "material_not_in_project"
            assert not list(temp.iterdir())


@pytest.mark.parametrize("ambiguous", [False, True])
def test_v1_directory_case_requires_unique_match(tmp_path, ambiguous):
    _material(tmp_path, "brand/red")
    members = {"materials/" + path.relative_to(tmp_path).as_posix(): path.read_bytes()
               for path in tmp_path.rglob("*.json")}
    names = ["brand/red"]
    if ambiguous:
        names.append("BRAND/RED")
        members.update({key.replace(names[0], names[1]): data for key, data in members.items()})
    members["lumina_material_export.json"] = json.dumps({
        "kind": "lumina_material_export", "directory_names": names,
    })
    if ambiguous:
        with pytest.raises(HTTPException) as error:
            _open(_zip(members), ["Brand/Red"])
        assert error.value.detail["code"] == "corrupt_archive"
        return
    staged = _open(_zip(members), ["Brand/Red"])
    try:
        assert load_materials(["Brand/Red"], materials_dir=staged.materials_dir)[0].name == "red"
    finally:
        resources.discard_project_resources(staged)


def test_repeated_cancel_waits_for_real_lut_unpack(tmp_path, monkeypatch):
    import threading
    import numpy as np
    from core.projects.dependencies import pack_lut_source

    source = tmp_path / "classic.npy"
    np.save(source, np.zeros((32, 3), dtype=np.uint8))
    upload = UploadFile(file=io.BytesIO(pack_lut_source(str(source))))
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(resources, "TEMP_DIR", str(sessions))
    started, finish = threading.Event(), threading.Event()
    unpack = resources.unpack_lut_source

    def delayed(data, destination):
        started.set()
        assert finish.wait(5)
        return unpack(data, destination)

    monkeypatch.setattr(resources, "unpack_lut_source", delayed)

    async def cancel():
        task = asyncio.create_task(resources.stage_project_resources(upload, None, []))
        assert await asyncio.to_thread(started.wait, 5)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())
    assert not list(sessions.iterdir())
