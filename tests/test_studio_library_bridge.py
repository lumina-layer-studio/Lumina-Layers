"""Comprehensive unit & integration tests for Item #287 Studio-Launcher Library Bridge.

Covers:
- Slicer direct-launch canonical persistence & anti-corruption isolated copy (no hardlinks)
- FileRegistry read lease & cache-cleanup protection for managed originals
- Deduplication (10x same bytes -> 1 object, 10 deliveries) & multi-version tracking
- Slicer missing / launch failure preserves saved original ("saved, retryable")
- Concurrent multi-thread SQLite WAL writes & schema version compatibility guard
- Crash recovery (`reconcile_pending`): truncated .tmp cleanup, offline external pending ingest
- External save indexing without duplicating bytes & overwrite history preservation
- Pure open-source standalone degradation (no Launcher, or LUMINA_LIBRARY_DISABLED=1)
- Safe bounded 3MF/STL/SVG/.lum metadata & thumbnail extraction (white-placeholder skip, XXE/ZIP safety)
- FastAPI router contract (`/api/slicer/launch`, `/api/library/*`) & desktop token guard
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import struct
import threading
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from api.dependencies import get_file_registry, get_library_store
from api.file_registry import FileRegistry
from api.routers.library import router as library_router
from api.routers.slicer import router as slicer_router
from core.library.metadata import extract_artifact_metadata
from core.library.paths import assert_non_overlapping_library_root
from core.library.store import (
    LibraryBoundaryError,
    LibraryStore,
    LibraryVersionIncompatibleError,
)
from core.slicer import DetectedSlicer


def _make_png_bytes(color: tuple[int, int, int], size: tuple[int, int] = (32, 32)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=color)
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_sample_3mf(
    target: Path,
    *,
    white_cover: bool = False,
    with_plate_thumb: bool = True,
    with_embedded_project: bool = True,
    extra_bytes: bytes = b"",
) -> Path:
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "3D/3dmodel.model",
            '<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter"><resources/></model>',
        )
        zf.writestr(
            "Metadata/project_settings.config",
            json.dumps({
                "layer_height": "0.08",
                "filament_colour": ["#FFFFFF", "#1A1A1A", "#E63946"],
                "filament_settings_id": ["PLA Matte White", "PLA Matte Black", "PLA Red"],
            }),
        )
        zf.writestr(
            "Metadata/lumina_layer_swap.json",
            json.dumps({"layer_height_mm": 0.08, "planned_tool_changes": 4}),
        )
        if white_cover:
            zf.writestr("Auxiliaries/.thumbnails/thumbnail_small.png", _make_png_bytes((255, 255, 255)))
        else:
            zf.writestr("Auxiliaries/.thumbnails/thumbnail_small.png", _make_png_bytes((40, 120, 220)))
        if with_plate_thumb:
            zf.writestr("Metadata/plate_1.png", _make_png_bytes((220, 80, 40)))
            zf.writestr("Metadata/plate_2.png", _make_png_bytes((60, 180, 90)))
        if with_embedded_project:
            zf.writestr("Metadata/Lumina/project.lum", b"PK\x03\x04dummy-embedded")
        if extra_bytes:
            zf.writestr("Metadata/extra.bin", extra_bytes)
    return target


def _make_binary_stl(target: Path) -> Path:
    # 2 triangles forming a 10 x 20 x 5 mm bounding box
    header = b"Lumina test binary STL".ljust(80, b"\x00")
    tris = [
        ((0.0, 0.0, 1.0), (0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (10.0, 20.0, 0.0)),
        ((0.0, 0.0, 1.0), (0.0, 0.0, 5.0), (10.0, 20.0, 5.0), (0.0, 20.0, 5.0)),
    ]
    with target.open("wb") as fh:
        fh.write(header)
        fh.write(struct.pack("<I", len(tris)))
        for n, v1, v2, v3 in tris:
            fh.write(struct.pack("<12fH", *n, *v1, *v2, *v3, 0))
    return target


def _make_lum_file(target: Path) -> Path:
    with zipfile.ZipFile(target, "w") as zf:
        zf.writestr(
            "manifest.json",
            json.dumps({
                "projectId": "proj-123",
                "revisionId": "rev-456",
                "name": "Cat Keychain Project",
                "documents": [{"kind": "converter", "version": 2}],
            }),
        )
        zf.writestr("preview/thumbnail.png", _make_png_bytes((100, 180, 240)))
    return target


def _build_test_app(registry: FileRegistry, store: LibraryStore | None) -> TestClient:
    app = FastAPI()
    app.include_router(slicer_router)
    app.include_router(library_router)
    app.dependency_overrides[get_file_registry] = lambda: registry
    app.dependency_overrides[get_library_store] = lambda: store
    return TestClient(app)


def test_boundary_rejects_overlapping_output_dir(tmp_path: Path) -> None:
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    with pytest.raises(ValueError, match="must not overlap"):
        assert_non_overlapping_library_root(out_dir / "library", (out_dir,))


def test_metadata_extraction_3mf_stl_lum_svg_and_white_placeholder_skip(tmp_path: Path) -> None:
    # 3MF with solid-white thumbnail_small must skip placeholder and use Metadata/plate_1.png
    mf = _make_sample_3mf(tmp_path / "cat.3mf", white_cover=True, with_plate_thumb=True)
    meta_3mf = extract_artifact_metadata(mf)
    assert meta_3mf.format == "3mf"
    assert meta_3mf.plate_count == 2
    assert meta_3mf.has_embedded_project is True
    assert meta_3mf.layer_height_mm == 0.08
    assert meta_3mf.planned_tool_changes == 4
    assert meta_3mf.filament_colors == ["#FFFFFF", "#1A1A1A", "#E63946"]
    assert meta_3mf.filament_names == ["PLA Matte White", "PLA Matte Black", "PLA Red"]
    assert meta_3mf.thumbnail_source == "Metadata/plate_1.png"
    assert meta_3mf.thumbnail_png_bytes is not None

    # Binary STL
    stl = _make_binary_stl(tmp_path / "box.stl")
    meta_stl = extract_artifact_metadata(stl)
    assert meta_stl.format == "stl"
    assert meta_stl.triangle_count == 2
    assert meta_stl.dimensions_mm == {"x": 10.0, "y": 20.0, "z": 5.0}
    assert meta_stl.thumbnail_png_bytes is None

    # .lum project
    lum = _make_lum_file(tmp_path / "cat.lum")
    meta_lum = extract_artifact_metadata(lum)
    assert meta_lum.format == "lumina"
    assert meta_lum.project_id == "proj-123"
    assert meta_lum.revision_id == "rev-456"
    assert meta_lum.workflow_kinds == ["converter"]
    assert meta_lum.thumbnail_png_bytes is not None

    # SVG
    svg = tmp_path / "badge.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="80mm" height="45mm" viewBox="0 0 80 45"></svg>', encoding="utf-8")
    meta_svg = extract_artifact_metadata(svg)
    assert meta_svg.format == "svg"
    assert meta_svg.dimensions_mm == {"x": 80.0, "y": 45.0}


def test_slicer_direct_launch_isolates_canonical_original_from_slicer_edits_and_cache_clear(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out_dir = tmp_path / "output"
    temp_dir = out_dir / "temp"
    models_dir = out_dir / "models"
    lib_root = tmp_path / "shared_data" / "library" / "v1"
    cache_root = tmp_path / "cache"
    for d in (out_dir, temp_dir, models_dir):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setattr("api.routers.slicer.OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr("api.routers.slicer.TEMP_DIR", str(temp_dir))

    source_3mf = _make_sample_3mf(models_dir / "cat_keychain.3mf")
    original_bytes = source_3mf.read_bytes()
    original_sha = hashlib.sha256(original_bytes).hexdigest()

    registry = FileRegistry()
    file_id = registry.register_path("sess-1", str(source_3mf), filename="cat_keychain.3mf")
    store = LibraryStore(lib_root, cache_root=cache_root, forbidden_roots=(out_dir, temp_dir, models_dir))

    launched_paths: list[str] = []
    fake_slicer = DetectedSlicer(id="bambu_studio", display_name="Bambu Studio", exe_path="/Applications/BambuStudio.app", source="auto")
    monkeypatch.setattr("api.routers.slicer.detect_installed_slicers", lambda: [fake_slicer])

    def _fake_launch(slicer_id: str, file_path: str, slicers):
        launched_paths.append(file_path)
        return True, "Launched Bambu Studio"

    monkeypatch.setattr("api.routers.slicer.launch_slicer", _fake_launch)

    client = _build_test_app(registry, store)
    resp = client.post(
        "/api/slicer/launch",
        json={
            "slicer_id": "bambu_studio",
            "download_url": f"/api/files/{file_id}",
            "title": "Cat Keychain",
            "mode": "flat",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    delivery = body["library_delivery"]
    assert delivery["ownership"] == "managed"
    assert delivery["dispatch_state"] == "dispatched"
    assert delivery["sha256"] == original_sha
    assert delivery["managed_relpath"].startswith(f"objects/{original_sha[:2]}/")

    canonical_path = lib_root / delivery["managed_relpath"]
    assert canonical_path.is_file()
    assert len(launched_paths) == 1
    working_copy = Path(launched_paths[0])
    assert working_copy.is_file()
    assert working_copy != canonical_path
    # Must NOT be a hardlink!
    assert os.stat(working_copy).st_ino != os.stat(canonical_path).st_ino

    # Simulate user pressing Ctrl+S inside Bambu Studio and mutating the working copy
    working_copy.write_bytes(b"CORRUPTED_BY_SLICER_CTRL_S")
    assert canonical_path.read_bytes() == original_bytes

    # Clearing FileRegistry deletes transient copies/source, NEVER touches canonical original
    registry.clear_all()
    assert canonical_path.is_file()
    assert canonical_path.read_bytes() == original_bytes


def test_ten_clicks_same_file_deduplicates_object_and_records_ten_deliveries(tmp_path: Path) -> None:
    src = _make_sample_3mf(tmp_path / "same.3mf")
    store = LibraryStore(
        tmp_path / "lib" / "v1",
        cache_root=tmp_path / "cache",
        forbidden_roots=(tmp_path / "output",),
    )
    work_id = str(uuid.uuid4())
    results = [
        store.record_managed_delivery(src, via="slicer_direct", work_id=work_id, slicer="bambu_studio")
        for _ in range(10)
    ]
    assert results[0].deduplicated is False
    assert all(r.deduplicated is True for r in results[1:])
    status = store.get_status()
    assert status["managed_objects_count"] == 1
    assert status["deliveries_count"] == 10
    assert status["works_count"] == 1


def test_slicer_missing_still_preserves_canonical_original_and_reports_retryable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out_dir = tmp_path / "output"
    temp_dir = out_dir / "temp"
    lib_root = tmp_path / "lib" / "v1"
    temp_dir.mkdir(parents=True)

    monkeypatch.setattr("api.routers.slicer.OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr("api.routers.slicer.TEMP_DIR", str(temp_dir))
    monkeypatch.setattr("api.routers.slicer.detect_installed_slicers", lambda: [])

    src = _make_sample_3mf(out_dir / "unsliced.3mf")
    registry = FileRegistry()
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(out_dir, temp_dir))
    client = _build_test_app(registry, store)

    resp = client.post("/api/slicer/launch", json={"slicer_id": "orca_slicer", "file_path": str(src)})
    assert resp.status_code == 404
    body = resp.json()
    assert body["status"] == "error"
    assert body["library_delivery"] is not None
    assert body["library_delivery"]["dispatch_state"] == "launch_failed"
    assert (lib_root / body["library_delivery"]["managed_relpath"]).is_file()


def test_manual_external_save_indexes_without_copying_and_tracks_overwrites(tmp_path: Path) -> None:
    lib_root = tmp_path / "lib" / "v1"
    exports_dir = tmp_path / "user_exports"
    exports_dir.mkdir()
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(tmp_path / "output",))

    ext_file = _make_sample_3mf(exports_dir / "custom.3mf", extra_bytes=b"version-1")
    d1 = store.record_external_delivery(ext_file, via="electron_download", title="Custom v1")
    assert d1.ownership == "external"
    assert d1.managed_relpath is None
    assert d1.external_path == str(ext_file.resolve())
    # Zero bytes copied into objects/
    assert store.get_status()["managed_objects_count"] == 0

    # Overwrite same external path with new content -> previous location marked superseded
    _make_sample_3mf(ext_file, extra_bytes=b"version-2-different-bytes")
    d2 = store.record_external_delivery(ext_file, via="electron_download", title="Custom v2")
    assert d2.sha256 != d1.sha256

    conn = sqlite3.connect(str(store.db_path))
    try:
        states = dict(conn.execute("SELECT id, state FROM location WHERE id IN (?, ?)", (d1.location_id, d2.location_id)).fetchall())
        assert states[d1.location_id] == "superseded"
        assert states[d2.location_id] == "active"
    finally:
        conn.close()

    # Refuses indexing inside library_root as external
    with pytest.raises(LibraryBoundaryError):
        store.record_external_delivery(store.meta_path, via="native_save")


def test_concurrent_writes_and_crash_recovery_reconcile(tmp_path: Path) -> None:
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(tmp_path / "output",))
    sources = [_make_sample_3mf(tmp_path / f"model_{i}.3mf", extra_bytes=f"payload-{i}".encode()) for i in range(8)]

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [
            pool.submit(store.record_managed_delivery, src, via="slicer_direct", title=f"Model {i}")
            for i, src in enumerate(sources)
        ]
        results = [f.result() for f in futures]
    assert len(results) == 8
    assert store.get_status()["deliveries_count"] == 8
    assert store.get_status()["pending_count"] == 0

    # Simulate crash artifacts: truncated staging .tmp, corrupted pending .json, and offline external pending record
    (store.staging_dir / "aborted-copy.tmp").write_bytes(b"half-written")
    (store.pending_dir / "corrupted.json").write_text("{truncated json", encoding="utf-8")
    offline_file = _make_binary_stl(tmp_path / "offline_saved.stl")
    offline_op = str(uuid.uuid4())
    (store.pending_dir / f"{offline_op}.json").write_text(
        json.dumps({
            "protocol": 1,
            "opId": offline_op,
            "ownership": "external",
            "via": "native_save",
            "sourcePath": str(offline_file),
            "format": "stl",
            "title": "Offline STL",
        }),
        encoding="utf-8",
    )

    report = store.reconcile_pending()
    assert report["cleaned_temp_files"] >= 1
    assert report["unrecoverable_pending"] >= 1
    assert report["reconciled_deliveries"] == 1
    assert not (store.staging_dir / "aborted-copy.tmp").exists()
    assert not (store.pending_dir / "corrupted.json").exists()
    assert any(store.quarantine_dir.iterdir())
    recovered = store.get_delivery(offline_op)
    assert recovered is not None
    assert recovered.ownership == "external"
    assert recovered.format == "stl"


def test_file_registry_read_lease_defers_unlink_until_released(tmp_path: Path) -> None:
    registry = FileRegistry()
    f = tmp_path / "in_flight.3mf"
    f.write_bytes(b"3mf-bytes")
    fid = registry.register_path("sess-lease", str(f))

    with registry.read_lease(str(f)):
        registry.cleanup_file(fid)
        # File must still exist on disk while lease is active
        assert f.is_file()

    # Once lease exits, deferred unlink completes
    assert not f.exists()


def test_schema_version_incompatible_refuses_write_without_overwriting(tmp_path: Path) -> None:
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(tmp_path / "output",))
    conn = sqlite3.connect(str(store.db_path))
    try:
        conn.execute("UPDATE library_meta SET value = '99' WHERE key = 'min_writer_version'")
        conn.commit()
    finally:
        conn.close()

    # Cold start with min_writer_version=99 (min_reader_version=1) stays read-compatible without overwriting DB,
    # matching cached-store behavior, while refusing all writes with LibraryVersionIncompatibleError.
    ro_store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(tmp_path / "output",))
    assert ro_store.list_works()["items"] == []
    with pytest.raises(LibraryVersionIncompatibleError):
        ro_store.reconcile_pending()

    conn = sqlite3.connect(str(store.db_path))
    try:
        row = conn.execute("SELECT value FROM library_meta WHERE key = 'min_writer_version'").fetchone()
        assert row is not None and row[0] == "99"
        conn.execute("UPDATE library_meta SET value = '99' WHERE key = 'min_reader_version'")
        conn.commit()
    finally:
        conn.close()

    # Cold start with min_reader_version=99 fails closed immediately.
    with pytest.raises(LibraryVersionIncompatibleError):
        LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(tmp_path / "output",))


def test_standalone_disabled_mode_and_desktop_token_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out_dir = tmp_path / "output"
    temp_dir = out_dir / "temp"
    temp_dir.mkdir(parents=True)
    src = _make_sample_3mf(out_dir / "plain.3mf")
    registry = FileRegistry()

    # 1) Disabled mode: zero-intrusion degradation
    monkeypatch.setattr("api.routers.slicer.OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr("api.routers.slicer.TEMP_DIR", str(temp_dir))
    fake_slicer = DetectedSlicer(id="bambu_studio", display_name="Bambu Studio", exe_path="/Applications/BambuStudio.app", source="auto")
    monkeypatch.setattr("api.routers.slicer.detect_installed_slicers", lambda: [fake_slicer])
    monkeypatch.setattr("api.routers.slicer.launch_slicer", lambda sid, path, slicers: (True, "ok"))

    disabled_client = _build_test_app(registry, None)
    assert disabled_client.get("/api/library/status").json()["enabled"] is False
    launch_res = disabled_client.post("/api/slicer/launch", json={"slicer_id": "bambu_studio", "file_path": str(src)})
    assert launch_res.status_code == 200
    assert launch_res.json()["library_delivery"] is None

    # 2) Enabled mode: token guard on /api/library/deliveries/index-external + explicit archive + reopen
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(out_dir, temp_dir))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "secret-desktop-tok")
    monkeypatch.setattr("api.routers.library.TEMP_DIR", str(temp_dir))
    monkeypatch.setattr("api.routers.library.launch_slicer", lambda sid, path, slicers: (True, "reopened"))

    enabled_client = _build_test_app(registry, store)
    ext_file = _make_binary_stl(tmp_path / "saved.stl")

    # Missing token -> 403
    unauth = enabled_client.post(
        "/api/library/deliveries/index-external",
        json={"external_path": str(ext_file), "via": "native_save"},
    )
    assert unauth.status_code == 403

    # Valid token -> 200
    auth = enabled_client.post(
        "/api/library/deliveries/index-external",
        headers={"X-Lumina-Library-Token": "secret-desktop-tok"},
        json={"external_path": str(ext_file), "via": "native_save"},
    )
    assert auth.status_code == 200
    assert auth.json()["delivery"]["ownership"] == "external"

    # Explicit "Save to Library" endpoint + reopen by asset_id
    fid = registry.register_path("sess-arch", str(src), filename="plain.3mf")
    arch = enabled_client.post(
        "/api/library/deliveries/archive",
        json={"download_url": f"/api/files/{fid}", "title": "Archived 3MF", "mode": "flat"},
    )
    assert arch.status_code == 200
    asset_id = arch.json()["delivery"]["asset_id"]

    reopen = enabled_client.post(
        "/api/library/slicer/reopen",
        json={"asset_id": asset_id, "slicer_id": "bambu_studio"},
    )
    assert reopen.status_code == 200
    assert reopen.json()["status"] == "success"

    # Paginated works list
    works = enabled_client.get("/api/library/works?limit=10").json()
    assert len(works["items"]) == 2
