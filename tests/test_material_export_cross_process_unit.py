"""Two backend processes must serialize edits against material backup exports."""

import errno
import json
import multiprocessing
import os
from pathlib import Path
from zipfile import ZipFile

import pytest


_ROUTE = "/api/extractor/gradient-card-materials"
_TIMEOUT = 30


def _material_request_process(connection, action, release_export, temp_dir):
    from fastapi.testclient import TestClient

    import config
    from api.app import create_app
    from api.routers import single_stage
    from core.single_stage import material_files, material_package

    config.TEMP_DIR = single_stage.TEMP_DIR = material_files.TEMP_DIR = str(temp_dir)
    client = TestClient(create_app(), base_url="http://localhost:8000")
    if action == "export":
        build_manifest = material_package._build_material_bundle_package_manifest

        def pause_after_manifest(**kwargs):
            result = build_manifest(**kwargs)
            connection.send("manifest_ready")
            if not release_export.wait(_TIMEOUT):
                raise TimeoutError("Test did not release the paused export")
            return result

        material_package._build_material_bundle_package_manifest = pause_after_manifest
        exported = client.post(f"{_ROUTE}/export", json={"directory_names": ["pla-basic"]})
        if exported.status_code != 200:
            connection.send((exported.status_code, None, exported.text))
            return
        downloaded = client.get(exported.json()["download_url"])
        connection.send((exported.status_code, downloaded.status_code, downloaded.content))
        return

    if os.name == "nt":
        import msvcrt as lock_module
        lock_name = "locking"
    else:
        import fcntl as lock_module
        lock_name = "flock"
    acquire = getattr(lock_module, lock_name)
    blocked = False

    def observe_contention(*args):
        nonlocal blocked
        try:
            return acquire(*args)
        except OSError as exc:
            if not blocked and exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                blocked = True
                connection.send("lock_contended")
            raise

    setattr(lock_module, lock_name, observe_contention)
    if action == "patch":
        response = client.patch(f"{_ROUTE}/pla-basic", json={"material_name": "PLA Renamed in Another Process"})
    else:
        response = client.delete(f"{_ROUTE}/pla-basic")
    connection.send((response.status_code, response.json()))


def _receive(connection, context):
    assert connection.poll(_TIMEOUT), f"Timed out waiting for {context}"
    return connection.recv()


@pytest.fixture
def saved_material(tmp_path):
    root = tmp_path / "shared-library"
    material = root / "pla-basic"
    material.mkdir(parents=True)
    original_files = {
        "material.json": json.dumps({
            "material_name": "PLA Basic", "stage_a_params_file": "stage_A_parameters.json",
        }).encode(),
        "stage_A_parameters.json": json.dumps({
            "meta": {"material_name": "PLA Basic"},
            "parameters": {
                "channels": [{"color_name": "PLA Basic", "E": [0.1, 0.2, 0.3], "k": [1.0, 1.1, 1.2]}],
                "substrates": [{"substrate_id": "white", "C0": [1.0, 1.0, 1.0]}],
            },
        }).encode(),
    }
    for name, content in original_files.items():
        (material / name).write_bytes(content)
    return root, material, original_files


@pytest.mark.parametrize("action", ["patch", "delete"])
def test_material_export_consistent_across_backend_processes(tmp_path, monkeypatch, saved_material, action):
    from fastapi.testclient import TestClient

    from api.app import create_app
    from core.single_stage import material_files, validate_material_bundle_archive

    root, material, original_files = saved_material
    monkeypatch.setenv("LUMINA_MATERIALS_DIR", str(root))
    monkeypatch.setenv("LUMINA_LOG_PATH", str(tmp_path / "backend.log"))
    export_temp = tmp_path / "export-temp"
    export_temp.mkdir()
    processes = []
    context = multiprocessing.get_context("spawn")
    release_export = context.Event()

    def start(role):
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=_material_request_process, args=(sender, role, release_export, export_temp))
        process.start()
        sender.close()
        processes.append((process, receiver))
        return receiver

    try:
        exporter = start("export")
        assert _receive(exporter, "the export manifest") == "manifest_ready"
        writer = start(action)
        writer_first = _receive(writer, f"{action} contention or response")
        release_export.set()
        write_status, written = _receive(writer, action) if writer_first == "lock_contended" else writer_first
        assert write_status == 200, written
        assert written["status"] == "ok"
        export_status, download_status, payload = _receive(exporter, "archive download")
        assert (export_status, download_status) == (200, 200), payload
        for process, _ in processes:
            process.join(_TIMEOUT)
            assert process.exitcode == 0
    finally:
        release_export.set()
        for process, receiver in processes:
            if process.is_alive():
                process.terminate()
                process.join(5)
            receiver.close()

    if action == "patch":
        assert json.loads((material / "material.json").read_bytes())["material_name"] == "PLA Renamed in Another Process"
    else:
        assert not material.exists()

    archive_path = tmp_path / "backup.zip"
    archive_path.write_bytes(payload)
    manifest = validate_material_bundle_archive(archive_path=str(archive_path))
    assert [package["display"]["material_name"] for package in manifest["packages"]] == ["PLA Basic"]
    empty_library = tmp_path / "restored-library"
    monkeypatch.setattr(material_files, "MATERIALS_DIR", str(empty_library))
    client = TestClient(create_app(), base_url="http://localhost:8000")
    restored = client.post(f"{_ROUTE}/import", files={"archives": ("backup.zip", payload)})
    assert restored.status_code == 200, restored.text
    assert restored.json()["imported_count"] == 1
    installed = empty_library / restored.json()["imported_materials"][0]["directory_name"]
    assert {name: (installed / name).read_bytes() for name in original_files} == original_files
    assert writer_first == "lock_contended"


def test_material_export_uses_the_same_sidecar_bytes_as_its_manifest(tmp_path, monkeypatch, saved_material):
    from core.single_stage import export_saved_stage_a_material_archives, material_package, validate_material_bundle_archive

    root, material, _ = saved_material
    sidecar = material / "notes.txt"
    sidecar.write_bytes(b"original notes")
    build_manifest = material_package._build_material_bundle_package_manifest

    def edit_sidecar_after_manifest(**kwargs):
        result = build_manifest(**kwargs)
        sidecar.write_bytes(b"different notes written by an external editor")
        return result

    monkeypatch.setattr(material_package, "_build_material_bundle_package_manifest", edit_sidecar_after_manifest)
    exported = export_saved_stage_a_material_archives(
        directory_names=["pla-basic"], materials_dir=str(root), output_path=str(tmp_path / "export.zip"),
    )

    validate_material_bundle_archive(archive_path=exported.archive_path)
    with ZipFile(exported.archive_path) as archive:
        assert archive.read("materials/pla-basic/notes.txt") == b"original notes"
    assert sidecar.read_bytes() == b"different notes written by an external editor"
