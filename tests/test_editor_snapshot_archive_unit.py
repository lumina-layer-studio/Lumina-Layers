"""Binary snapshots preserve values without raw JSON expansion."""
from io import BytesIO
from collections.abc import Callable
import json
import tempfile
import time
import tracemalloc
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest

from api.editor_project import build_editor_project, decode_editor_project
from test_editor_project_unit import _session, source_image  # noqa: F401


def _rewrite_manifest(payload: bytes, mutate: Callable[[dict], None]) -> bytes:
    output = BytesIO()
    with ZipFile(BytesIO(payload)) as original, ZipFile(output, "w") as changed:
        for name in original.namelist():
            data = original.read(name)
            if name == "manifest.json":
                document = json.loads(data)
                mutate(document)
                data = json.dumps(document).encode()
            changed.writestr(name, data)
    return output.getvalue()


@pytest.mark.parametrize("values,storage", [([-1, 0, 127], "|i1"), ([-129, 0, 300], "<i2"), ([-32769, 0, 70000], "<i4")])
def test_zip_snapshot_compacts_without_losing_original_dtype(source_image: Path, values: list[int], storage: str) -> None:
    session = _session(source_image)
    session["preview_cache"]["material_matrix"] = np.broadcast_to(np.array(values, dtype=np.int32), (4, 6, 3))
    payload = build_editor_project(session)
    assert payload.startswith(b"PK")
    with ZipFile(BytesIO(payload)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["version"] == 2
        assert any(a["dtype"] == "<i4" and a["storage_dtype"] == storage for a in manifest["arrays"].values())
    restored = decode_editor_project(payload, _session(source_image))["preview_cache_arrays"]["material_matrix"]
    assert restored.dtype == np.dtype("int32")
    np.testing.assert_array_equal(restored, session["preview_cache"]["material_matrix"])


def test_actual_historical_v1_fixture_remains_readable() -> None:
    fixture = Path(__file__).parent / "fixtures/editor_snapshot_v1"
    restored = decode_editor_project((fixture / "editor.json.gz").read_bytes(), _session(fixture / "source.png"))
    np.testing.assert_array_equal(restored["preview_cache_arrays"]["material_matrix"][0, 0], [-1, 127, 300])
    assert restored["preview_cache_arrays"]["material_matrix"].dtype == np.int16
    np.testing.assert_array_equal(restored["session_fields"]["editor_selection_mask"], _session()["editor_selection_mask"])


@pytest.mark.parametrize("member", ["../escape", "/absolute", "arrays/../escape", "unreferenced.bin"])
def test_archive_rejects_unexpected_members_before_restore(source_image: Path, member: str) -> None:
    stream = BytesIO(build_editor_project(_session(source_image)))
    with ZipFile(stream, "a") as archive:
        archive.writestr(member, b"bad")
    with pytest.raises(ValueError):
        decode_editor_project(stream.getvalue(), _session(source_image))


@pytest.mark.parametrize("corruption", ["object", "shape", "pickle", "dtype", "missing", "unreferenced"])
def test_archive_rejects_malformed_descriptors_and_executable_codecs(source_image: Path, corruption: str) -> None:
    payload = build_editor_project(_session(source_image))
    def mutate(document: dict) -> None:
        first = next(iter(document["arrays"].values()))
        if corruption == "object":
            first["dtype"] = "O"
        elif corruption == "shape":
            first["shape"] = [2**60, 100]
        elif corruption == "pickle":
            document["checkpoint"] = {"__lumina_session_type__": "pickle", "data": "AA=="}
        elif corruption == "dtype":
            first["storage_dtype"] = "<f4"
        elif corruption == "missing":
            document["arrays"].pop(next(iter(document["arrays"])))
        else:
            document["checkpoint"] = None
    with pytest.raises(ValueError):
        decode_editor_project(_rewrite_manifest(payload, mutate), _session(source_image))


def test_uint64_and_strided_values_round_trip_without_truncation() -> None:
    from api.editor_snapshot_archive import read_snapshot, write_snapshot
    matrix = np.array([0, 2**63, 2**64 - 1], dtype=np.uint64)[::-1]
    stream = BytesIO()
    write_snapshot(stream, {}, {"matrix": matrix, "packed": b"\x00\xff"})
    restored = read_snapshot(stream)["checkpoint"]
    np.testing.assert_array_equal(restored["matrix"], matrix)
    assert restored["matrix"].dtype == matrix.dtype
    assert restored["packed"] == b"\x00\xff"


def test_restored_current_and_original_arrays_remain_independent() -> None:
    from api.editor_snapshot_archive import read_snapshot, write_snapshot
    array = np.zeros((2, 3), dtype=np.int32)
    stream = BytesIO()
    write_snapshot(stream, {}, {"current": array, "original": array})
    restored = read_snapshot(stream)["checkpoint"]
    restored["current"][0, 0] = 7
    assert restored["original"][0, 0] == 0


def test_import_checks_live_memory_before_array_allocation(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from api.editor_snapshot_archive import read_snapshot, write_snapshot
    stream = BytesIO()
    write_snapshot(stream, {}, {"matrix": np.zeros((100, 100), dtype=np.int32)})
    monkeypatch.setattr("api.editor_snapshot_archive.psutil.virtual_memory", lambda: SimpleNamespace(available=1))
    # Reading only binding metadata must not allocate the arrays.
    assert read_snapshot(stream, load_arrays=False)["version"] == 2
    with pytest.raises(MemoryError, match="available memory"):
        read_snapshot(stream)


def test_thirty_layer_full_resolution_export_has_bounded_allocations(source_image: Path) -> None:
    from api.editor_project import write_editor_project
    height, width, layers = 2626, 1810, 30
    matrix = np.broadcast_to(np.array([-1, 0, 3] * 10, dtype=np.int32), (height, width, layers))
    rgb = np.broadcast_to(np.array([20, 40, 60], dtype=np.uint8), (height, width, 3))
    session = _session(source_image)
    session["editor_selection_mask"] = np.broadcast_to(False, (height, width))
    session["preview_cache"] = {
        "material_matrix": matrix, "original_material_matrix": matrix,
        "matched_rgb": rgb, "mask_solid": np.broadcast_to(True, (height, width)),
        "target_h": height, "target_w": width, "target_width_mm": 181, "pixel_scale": 0.1,
        "modeling_mode": "high-fidelity",
    }
    tracemalloc.start()
    start = time.monotonic()
    try:
        with tempfile.TemporaryFile() as stream:
            write_editor_project(session, stream)
            archive_bytes = stream.tell()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 32 * 1024**2
    assert archive_bytes < 1024**2
    print(json.dumps({"matrix_bytes": matrix.nbytes, "archive_bytes": archive_bytes,
                      "traced_peak_bytes": peak, "seconds": round(time.monotonic() - start, 3)}))


def test_export_disk_full_returns_storage_error_and_closes_spool(source_image: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import errno
    from fastapi.testclient import TestClient
    from api.app import app
    from api.dependencies import get_session_store
    from api.session_store import SessionStore
    store = SessionStore(ttl=1800)
    sid = store.create()
    for key, value in _session(source_image).items():
        store.put(sid, key, value)
    streams = []
    def fail(session: dict, stream: object) -> None:
        streams.append(stream)
        raise OSError(errno.ENOSPC, "disk full")
    monkeypatch.setattr("api.routers.converter.replace.write_editor_project", fail)
    previous = dict(app.dependency_overrides)
    app.dependency_overrides[get_session_store] = lambda: store
    try:
        with TestClient(app) as client:
            response = client.get(f"/api/convert/editor-project/{sid}")
        assert response.status_code == 507
        assert response.json()["detail"]["code"] == "insufficient_storage"
        assert streams[0].closed
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
        store.close(sid)


@pytest.mark.asyncio
async def test_stream_response_closes_spool_on_transport_failure() -> None:
    from api.routers.converter.replace import _EditorProjectResponse
    stream = BytesIO(b"archive")
    response = _EditorProjectResponse(stream, 7)
    async def receive() -> dict:
        return {"type": "http.disconnect"}
    async def send(message: dict) -> None:
        raise OSError("connection closed")
    with pytest.raises(Exception):
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    assert stream.closed


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("rolled", [False, True])
def test_snapshot_reads_writable_upload_stream(version: int, rolled: bool) -> None:
    from api.editor_project import _read_document
    fixture = Path(__file__).parent / "fixtures/editor_snapshot_v1"
    payload = (fixture / "editor.json.gz").read_bytes() if version == 1 else build_editor_project(_session(fixture / "source.png"))
    with tempfile.SpooledTemporaryFile(mode="w+b") as stream:
        stream.write(payload)
        if rolled:
            stream.rollover()
        stream.seek(0)
        assert _read_document(stream)["version"] == version
        restored = decode_editor_project(stream, _session(fixture / "source.png"))
        assert restored["preview_cache_arrays"]["material_matrix"].dtype == np.int16
        stream.seek(0)
        assert stream.read() == payload


@pytest.mark.parametrize("version", [1, 2])
def test_historical_snapshot_multipart_restore(version: int, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient
    from api.app import create_app
    from api.dependencies import get_session_store, get_file_registry
    from api.session_store import SessionStore
    from api.file_registry import FileRegistry
    from api.preview_cache_artifacts import hydrate_preview_cache_for_worker

    fixture = Path(__file__).parent / "fixtures/editor_snapshot_v1"
    source = _session(fixture / "source.png")
    source["preview_cache"]["material_matrix"][0, 0] = [-1, 127, 300]
    payload = (fixture / "editor.json.gz").read_bytes() if version == 1 else build_editor_project(source)
    app = create_app()
    store = SessionStore(ttl=1800)
    registry = FileRegistry()
    sid = store.create()
    for key, value in _session(fixture / "source.png").items():
        store.put(sid, key, value)
    store.put(sid, "editor_selection_revision", 0)
    store.put(sid, "editor_selection_mask", None)
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    monkeypatch.setattr("api.routers.converter.replace._schedule_or_run_overridden_glb_build", lambda *args, **kwargs: None)
    client = TestClient(app)
    try:
        response = client.post(f"/api/convert/editor-project/{sid}/restore", files={"file": ("editor.snapshot", payload, "application/octet-stream")}, data={"operation_id": "historical-multipart"})
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "committed"
        session = store.get(sid)
        cache = hydrate_preview_cache_for_worker(session["preview_cache"], mmap=False)
        np.testing.assert_array_equal(cache["material_matrix"][0, 0], [-1, 127, 300])
        np.testing.assert_array_equal(session["editor_selection_mask"], source["editor_selection_mask"])
    finally:
        client.close()
        store.clear_all()
        registry.clear_all()
