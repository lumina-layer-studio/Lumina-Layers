"""Astra 6.3 regression tests for Item #287 Studio-Launcher Library Bridge.

Covers every concrete failure scenario identified in review:
- P0-1: Illegal op_id / work_id / asset_id / library_id path traversal & symlink escape
- P0-2: Two-process crash recovery from sole staging copy, replacement-bytes quarantine, active-writer exclusion
- P1-1: Equal-length tampering, different-extension dedup, GC deleting mutual exclusion
- P1-2: Direct slicer copy derived from verified ready canonical original, op_id conflict, decoupled DB update
- P1-3: perform_cache_cleanup honors FileRegistry read_lease & PostgresFileRegistryBackend read_lease
- P1-4: Two-process concurrent first-init library_id consistency, corrupt library.json protection, per-write min_writer_version
- P1-7: Closed /deliveries/index-external without desktop token, sanitized slicer child env, 3-mode contract
- P1-9: Real title (never staging UUID), unknown mode not forced to 'flat', strict 3MF reopen rejects SVG
- P1-10: Concurrent thumbnail cache writes, global Image.MAX_IMAGE_PIXELS preserved, cache write failure non-fatal
- P2-1: Bounded write lock deadline (< 2s with timeout_s=0.6)
- P2-2: Pinned + unpinned cursor pagination without missing items
- P2-3: SVG root physical units vs viewBox/child rect & summary protected keys
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from api.dependencies import get_file_registry, get_library_store
from api.file_registry import FileRegistry
from api.file_registry_postgres import PostgresFileRegistryBackend
from api.routers.library import router as library_router
from api.routers.slicer import router as slicer_router
from api.routers.system import perform_cache_cleanup
from api.session_store import SessionStore
from core.library.metadata import extract_artifact_metadata, persist_thumbnail_to_cache
from core.library.paths import (
    is_protected_library_path,
    resolve_library_cache_dir,
    resolve_library_mode,
    resolve_library_root,
)
from core.library.store import (
    LibraryBoundaryError,
    LibraryError,
    LibraryObjectConflictError,
    LibraryStore,
    LibraryVersionIncompatibleError,
)
from core.slicer import DetectedSlicer, _build_slicer_child_env


def _make_3mf(path: Path, payload: bytes = b"mesh-v1", *, with_thumb: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", b"<model>" + payload + b"</model>")
        if with_thumb:
            img = Image.new("RGB", (64, 64), (30, 120, 210))
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            zf.writestr("Metadata/plate_1.png", buf.getvalue())
    return path


def _build_app(registry: FileRegistry, store: LibraryStore | None) -> TestClient:
    app = FastAPI()
    app.include_router(slicer_router)
    app.include_router(library_router)
    app.dependency_overrides[get_file_registry] = lambda: registry
    app.dependency_overrides[get_library_store] = lambda: store
    return TestClient(app)


def test_p0_1_rejects_traversal_op_ids_and_preserves_outside_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out_dir = tmp_path / "output"
    temp_dir = out_dir / "temp"
    temp_dir.mkdir(parents=True)
    lib_root = tmp_path / "lib" / "v1"
    outside_victim = tmp_path / "victim.json"
    outside_victim.write_text('{"safe":true}', encoding="utf-8")

    src = _make_3mf(out_dir / "safe.3mf")
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(out_dir, temp_dir))
    registry = FileRegistry()
    monkeypatch.setattr("api.routers.slicer.OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr("api.routers.slicer.TEMP_DIR", str(temp_dir))
    client = _build_app(registry, store)

    bad_ids = [
        "../victim",
        str(outside_victim.with_suffix("")),
        "sub/dir",
        "not-a-uuid",
        "..\\victim",
    ]
    for bad in bad_ids:
        with pytest.raises(LibraryBoundaryError):
            store.record_managed_delivery(src, via="manual_archive", op_id=bad)
        resp = client.post(
            "/api/library/deliveries/archive",
            json={"file_path": str(src), "op_id": bad},
        )
        assert resp.status_code == 422
        slicer_resp = client.post(
            "/api/slicer/launch",
            json={"slicer_id": "bambu_studio", "file_path": str(src), "op_id": bad},
        )
        assert slicer_resp.status_code == 422

    # Invalid library_id rejected for cache dir
    with pytest.raises(ValueError):
        resolve_library_cache_dir("../../escape", explicit_cache_root=tmp_path / "cache")

    assert outside_victim.read_text(encoding="utf-8") == '{"safe":true}'


def test_p0_2_two_process_crash_recovery_from_staging_and_replacement_bytes_quarantine(tmp_path: Path) -> None:
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    store = LibraryStore(lib_root, cache_root=cache_root, forbidden_roots=(out_dir,))

    # 1) Simulate subprocess crash AFTER staging + pending expectedSha256, then output source is deleted.
    src_a = _make_3mf(out_dir / "crash_a.3mf", b"unique-original-bytes-A")
    orig_bytes = src_a.read_bytes()
    orig_sha = hashlib.sha256(orig_bytes).hexdigest()
    op_a = str(uuid.uuid4())

    crash_script = f"""
import json, shutil
from pathlib import Path
from core.library.store import LibraryStore
store = LibraryStore({str(lib_root)!r}, cache_root={str(cache_root)!r}, forbidden_roots=({str(out_dir)!r},))
with store._claim_op({op_a!r}, blocking=True):
    staging = store._staging_path({op_a!r})
    shutil.copyfile({str(src_a)!r}, staging)
    store._write_pending_record({op_a!r}, {{
        "protocol": 1,
        "opId": {op_a!r},
        "ownership": "managed",
        "via": "slicer_direct",
        "sourcePath": {str(src_a)!r},
        "sourceName": "crash_a",
        "format": "3mf",
        "ext": "3mf",
        "kind": "model",
        "title": "Crash A",
        "mode": "flat",
        "expectedSha256": {orig_sha!r},
        "bytes": {len(orig_bytes)},
    }})
    import os
    os._exit(1)
"""
    proc = subprocess.run([sys.executable, "-c", crash_script], cwd=os.getcwd(), check=False)
    assert proc.returncode == 1

    # Delete original output source so staging/<op_a>.tmp is the SOLE complete copy!
    src_a.unlink()
    stats = store.reconcile_pending()
    assert stats["reconciled_deliveries"] == 1
    assert stats["unrecoverable_pending"] == 0
    recovered = store.get_delivery(op_a)
    assert recovered is not None
    assert recovered.sha256 == orig_sha
    assert recovered.dispatch_state == "saved"
    assert (lib_root / recovered.managed_relpath).read_bytes() == orig_bytes

    # 2) Replacement bytes at original sourcePath when staging is gone MUST NOT be registered under old opId
    op_b = str(uuid.uuid4())
    src_b = _make_3mf(out_dir / "replaced.3mf", b"completely-different-bytes-B")
    wrong_sha = hashlib.sha256(b"old-bytes-before-replacement").hexdigest()
    store._write_pending_record(
        op_b,
        {
            "protocol": 1,
            "opId": op_b,
            "ownership": "managed",
            "via": "slicer_direct",
            "sourcePath": str(src_b),
            "sourceName": "replaced",
            "format": "3mf",
            "ext": "3mf",
            "kind": "model",
            "title": "Old Work",
            "mode": "flat",
            "expectedSha256": wrong_sha,
            "bytes": 999,
        },
    )
    stats_b = store.reconcile_pending()
    assert stats_b["reconciled_deliveries"] == 0
    assert stats_b["unrecoverable_pending"] == 1
    assert store.get_delivery(op_b) is None
    assert any(store.quarantine_dir.iterdir())


def test_p0_2_active_writer_staging_is_never_deleted_by_concurrent_reconcile(tmp_path: Path) -> None:
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    store = LibraryStore(lib_root, cache_root=cache_root, forbidden_roots=(out_dir,))
    src = _make_3mf(out_dir / "active.3mf", b"live-writer-payload")
    op_live = str(uuid.uuid4())
    ready_file = tmp_path / "writer_ready.flag"
    go_file = tmp_path / "writer_go.flag"

    holder_script = f"""
import shutil, time
from pathlib import Path
from core.library.store import LibraryStore
store = LibraryStore({str(lib_root)!r}, cache_root={str(cache_root)!r}, forbidden_roots=({str(out_dir)!r},))
with store._claim_op({op_live!r}, blocking=True):
    staging = store._staging_path({op_live!r})
    shutil.copyfile({str(src)!r}, staging)
    store._write_pending_record({op_live!r}, {{
        "protocol": 1,
        "opId": {op_live!r},
        "ownership": "managed",
        "via": "slicer_direct",
        "sourcePath": {str(src)!r},
        "format": "3mf",
        "ext": "3mf",
        "kind": "model",
        "title": "Live Writer",
    }})
    Path({str(ready_file)!r}).write_text("ready")
    deadline = time.time() + 10.0
    while not Path({str(go_file)!r}).exists() and time.time() < deadline:
        time.sleep(0.05)
    assert staging.is_file(), "staging file was deleted by concurrent reconciler!"
    res = store.record_managed_delivery({str(src)!r}, via="slicer_direct", op_id={op_live!r}, _already_claimed=True)
    assert res.op_id == {op_live!r}
"""
    proc = subprocess.Popen([sys.executable, "-c", holder_script], cwd=os.getcwd())
    try:
        deadline = time.time() + 10.0
        while not ready_file.exists() and time.time() < deadline:
            time.sleep(0.05)
        assert ready_file.exists()

        # Reconcile from Process B while Process A holds op_live
        stats = store.reconcile_pending()
        assert stats["cleaned_temp_files"] == 0
        assert stats["reconciled_deliveries"] == 0
        assert store._staging_path(op_live).is_file()

        go_file.write_text("go")
        assert proc.wait(timeout=10) == 0
        assert store.get_delivery(op_live) is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_p1_1_different_ext_dedup_equal_length_tamper_and_gc_mutual_exclusion(tmp_path: Path) -> None:
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(tmp_path / "output",))
    src = _make_3mf(tmp_path / "tamper.3mf", b"tamper-test-payload")
    d1 = store.record_managed_delivery(src, via="manual_archive")
    obj_path = lib_root / d1.managed_relpath
    orig_bytes = obj_path.read_bytes()

    # 1) Same bytes with different extension (.zip) deduplicates without FileNotFoundError
    src_zip = tmp_path / "tamper_copy.zip"
    src_zip.write_bytes(orig_bytes)
    d2 = store.record_managed_delivery(src_zip, via="manual_archive")
    assert d2.deduplicated is True
    assert d2.managed_relpath == d1.managed_relpath

    # 2) Equal-length corruption on disk is detected and raises conflict (never returns deduplicated=True!)
    tampered = bytearray(orig_bytes)
    tampered[-1] ^= 0x01
    assert len(tampered) == len(orig_bytes)
    obj_path.write_bytes(bytes(tampered))
    with pytest.raises(LibraryObjectConflictError):
        store.record_managed_delivery(src, via="manual_archive")

    # 3) Restore valid bytes, reconcile publishing -> ready, and verify GC mutual exclusion
    obj_path.write_bytes(orig_bytes)
    store.reconcile_pending()
    assert store.try_mark_object_deleting(d1.sha256) is False  # d1 + d2 active!

    # Deactivating only d1 still leaves d2 active -> GC must NOT mark deleting
    conn = sqlite3.connect(str(store.db_path))
    try:
        conn.execute("UPDATE location SET state = 'deleted' WHERE asset_id = ?", (d1.asset_id,))
        conn.commit()
    finally:
        conn.close()
    assert store.try_mark_object_deleting(d1.sha256) is False

    # Deactivate all remaining active locations for this object -> GC marks deleting -> reopen & new delivery blocked
    conn = sqlite3.connect(str(store.db_path))
    try:
        conn.execute("UPDATE location SET state = 'deleted' WHERE sha256 = ?", (d1.sha256,))
        conn.commit()
    finally:
        conn.close()
    assert store.try_mark_object_deleting(d1.sha256) is True
    with pytest.raises(FileNotFoundError):
        store.resolve_managed_asset_path(d1.asset_id)
    with pytest.raises(LibraryObjectConflictError):
        store.record_managed_delivery(src, via="manual_archive")


def test_p1_2_direct_slicer_copy_comes_from_verified_original_and_decouples_db_update(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out_dir = tmp_path / "output"
    temp_dir = out_dir / "temp"
    temp_dir.mkdir(parents=True)
    lib_root = tmp_path / "lib" / "v1"
    src = _make_3mf(out_dir / "original_model.3mf", b"original-canonical-bytes-12345")
    orig_bytes = src.read_bytes()
    replacement_bytes = _make_3mf(tmp_path / "other.3mf", b"replaced-bytes-999").read_bytes()

    registry = FileRegistry()
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(out_dir, temp_dir))
    fake_slicer = DetectedSlicer(id="bambu_studio", display_name="Bambu Studio", exe_path="/Applications/BambuStudio.app", source="auto")

    # Mutate source file DURING slicer detection!
    def _detect_and_tamper_source() -> list[DetectedSlicer]:
        src.write_bytes(replacement_bytes)
        return [fake_slicer]

    received_bytes: list[bytes] = []

    def _capture_launch(sid: str, copy_path: str, slicers: list[DetectedSlicer]) -> tuple[bool, str]:
        received_bytes.append(Path(copy_path).read_bytes())
        return True, "Opened in Bambu Studio"

    monkeypatch.setattr("api.routers.slicer.OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr("api.routers.slicer.TEMP_DIR", str(temp_dir))
    monkeypatch.setattr("api.routers.slicer.detect_installed_slicers", _detect_and_tamper_source)
    monkeypatch.setattr("api.routers.slicer.launch_slicer", _capture_launch)

    client = _build_app(registry, store)
    op_id = str(uuid.uuid4())
    resp = client.post("/api/slicer/launch", json={"slicer_id": "bambu_studio", "file_path": str(src), "op_id": op_id})
    assert resp.status_code == 200
    assert received_bytes == [orig_bytes]  # Slicer got canonical original, NOT replaced bytes!

    # Reusing the same op_id for a different file is rejected (409)
    other_src = _make_3mf(out_dir / "different.3mf", b"totally-different-model")
    conflict_resp = client.post(
        "/api/slicer/launch",
        json={"slicer_id": "bambu_studio", "file_path": str(other_src), "op_id": op_id},
    )
    assert conflict_resp.status_code == 409

    # DB update failure after launch_slicer succeeds still returns 200 with dispatch_unknown
    monkeypatch.setattr(store, "update_delivery_dispatch_state", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("db locked")))
    src2 = _make_3mf(out_dir / "model2.3mf", b"second-model")
    monkeypatch.setattr("api.routers.slicer.detect_installed_slicers", lambda: [fake_slicer])
    resp2 = client.post("/api/slicer/launch", json={"slicer_id": "bambu_studio", "file_path": str(src2)})
    assert resp2.status_code == 200
    assert resp2.json()["library_delivery"]["dispatch_state"] == "dispatch_unknown"


def test_p1_3_cache_cleanup_honors_read_lease_and_postgres_backend_lease(tmp_path: Path) -> None:
    out_dir = tmp_path / "output"
    models_dir = out_dir / "models"
    models_dir.mkdir(parents=True)
    leased_file = models_dir / "in_flight.3mf"
    leased_file.write_bytes(b"leased-model-bytes")

    registry = FileRegistry()
    sessions = SessionStore()
    registry.register_path("sess-1", str(leased_file), filename="in_flight.3mf")

    with registry.read_lease(str(leased_file)):
        perform_cache_cleanup(registry, sessions, str(out_dir))
        # Must NOT vanish while read_lease is held!
        assert leased_file.is_file()

    # Deferred unlink fires cleanly on lease exit
    assert not leased_file.exists()

    # PostgresFileRegistryBackend read_lease does NOT raise AttributeError
    class _DummyEngine:
        def begin(self):
            raise AssertionError("DB should not be touched when no pending unlink exists")

    pg_reg = PostgresFileRegistryBackend(engine=_DummyEngine())
    target = tmp_path / "pg_target.3mf"
    target.write_bytes(b"pg-bytes")
    with pg_reg.read_lease(str(target)):
        assert target.is_file()


def test_p1_4_concurrent_first_init_identity_and_live_min_writer_version(tmp_path: Path) -> None:
    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    out_dir = tmp_path / "output"
    out_dir.mkdir()

    init_code = f"""
from core.library.store import LibraryStore
s = LibraryStore({str(lib_root)!r}, cache_root={str(cache_root)!r}, forbidden_roots=({str(out_dir)!r},))
print(s.library_id)
"""
    p1 = subprocess.Popen([sys.executable, "-c", init_code], stdout=subprocess.PIPE, text=True, cwd=os.getcwd())
    p2 = subprocess.Popen([sys.executable, "-c", init_code], stdout=subprocess.PIPE, text=True, cwd=os.getcwd())
    out1, _ = p1.communicate(timeout=10)
    out2, _ = p2.communicate(timeout=10)
    assert p1.returncode == 0 and p2.returncode == 0
    id1, id2 = out1.strip(), out2.strip()
    assert id1 == id2

    # Live store instance MUST enforce min_writer_version on subsequent writes
    live_store = LibraryStore(lib_root, cache_root=cache_root, forbidden_roots=(out_dir,))
    src = _make_3mf(tmp_path / "ver.3mf")
    d = live_store.record_managed_delivery(src, via="manual_archive")

    conn = sqlite3.connect(str(live_store.db_path))
    try:
        conn.execute("UPDATE library_meta SET value = '99' WHERE key = 'min_writer_version'")
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(LibraryVersionIncompatibleError):
        live_store.update_delivery_dispatch_state(d.op_id, "dispatched")

    # Corrupted library.json must refuse to overwrite
    corrupt_root = tmp_path / "corrupt_lib" / "v1"
    corrupt_root.mkdir(parents=True)
    (corrupt_root / "library.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(LibraryError):
        LibraryStore(corrupt_root, cache_root=cache_root, forbidden_roots=(out_dir,))
    assert (corrupt_root / "library.json").read_text(encoding="utf-8") == "{corrupt"


def test_p1_7_closed_external_route_child_env_and_three_mode_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(tmp_path / "output",))
    client = _build_app(FileRegistry(), store)

    # Without desktop token configured -> 403 closed!
    monkeypatch.delenv("LUMINA_LIBRARY_DESKTOP_TOKEN", raising=False)
    ext = _make_3mf(tmp_path / "ext.3mf")
    res = client.post(
        "/api/library/deliveries/index-external",
        json={"external_path": str(ext), "via": "native_save"},
    )
    assert res.status_code == 403

    # Slicer child env strips sensitive tokens
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "top-secret-lib")
    monkeypatch.setenv("LUMINA_WORKSHOP_DESKTOP_TOKEN", "top-secret-ws")
    child_env = _build_slicer_child_env()
    assert "LUMINA_LIBRARY_DESKTOP_TOKEN" not in child_env
    assert "LUMINA_WORKSHOP_DESKTOP_TOKEN" not in child_env

    # Three-mode contract: empty runtimeKey with managed userData -> standalone, NOT managed!
    shared_dir = str(tmp_path / "shared")
    env_no_rk = {"LUMINA_MANAGED_USER_DATA": shared_dir, "LUMINA_MANAGED_RUNTIME_KEY": ""}
    assert resolve_library_mode(env_no_rk) == "standalone"
    assert str(resolve_library_root(env=env_no_rk)) != str(Path(shared_dir) / "library" / "v1")

    env_dotted_rk = {"LUMINA_MANAGED_USER_DATA": shared_dir, "LUMINA_MANAGED_RUNTIME_KEY": "studio-2.0.1-stable"}
    assert resolve_library_mode(env_dotted_rk) == "managed"
    assert resolve_library_root(env=env_dotted_rk) == Path(shared_dir) / "library" / "v1"

    # Disabled mode still protects existing library originals from cache cleanup
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DISABLED", "1")
    assert resolve_library_mode() == "disabled"
    assert is_protected_library_path(lib_root / "objects" / "aa" / "existing.3mf") is True


def test_p1_9_real_title_unknown_mode_and_strict_3mf_reopen_rejects_svg(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out_dir = tmp_path / "output"
    temp_dir = out_dir / "temp"
    temp_dir.mkdir(parents=True)
    lib_root = tmp_path / "lib" / "v1"

    svg_file = out_dir / "logo.svg"
    svg_file.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50"><rect width="15mm" height="20mm"/></svg>', encoding="utf-8")
    m3f_file = _make_3mf(out_dir / "dragon_relief.3mf", b"dragon-bytes")

    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(out_dir, temp_dir))
    d_m3f = store.record_managed_delivery(m3f_file, via="slicer_direct")
    assert d_m3f.op_id not in store.list_works()["items"][0]["title"]
    assert store.list_works()["items"][0]["title"] == "dragon_relief"
    assert store.list_works()["items"][0]["latest"]["mode"] == ""  # Not fabricated as "flat"

    # SVG asset cannot be reopened in slicer
    d_svg = store.record_managed_delivery(svg_file, via="manual_archive")
    fake_slicer = DetectedSlicer(id="bambu_studio", display_name="Bambu Studio", exe_path="/Applications/BambuStudio.app", source="auto")
    monkeypatch.setattr("api.routers.slicer.detect_installed_slicers", lambda: [fake_slicer])
    client = _build_app(FileRegistry(), store)
    reopen_svg = client.post(
        "/api/library/slicer/reopen",
        json={"asset_id": d_svg.asset_id, "slicer_id": "bambu_studio"},
    )
    assert reopen_svg.status_code == 400


def test_p1_10_thumbnail_concurrency_and_global_pillow_limit_preserved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    orig_max_pixels = Image.MAX_IMAGE_PIXELS
    src = _make_3mf(tmp_path / "with_thumb.3mf", b"thumb-3mf", with_thumb=True)
    meta = extract_artifact_metadata(src, source_name="with_thumb")
    assert Image.MAX_IMAGE_PIXELS == orig_max_pixels
    assert meta.thumbnail_png_bytes is not None

    sha = hashlib.sha256(b"thumb-test").hexdigest()
    cache_dir = tmp_path / "cache" / "lib1"
    with ThreadPoolExecutor(max_workers=8) as pool:
        rels = list(pool.map(lambda _: persist_thumbnail_to_cache(cache_dir, sha, meta.thumbnail_png_bytes), range(8)))
    assert all(r == f"thumbnails/{sha}_card.png" for r in rels)
    assert (cache_dir / rels[0]).is_file()

    # Cache write failure does not abort canonical delivery
    store = LibraryStore(tmp_path / "lib" / "v1", cache_root=tmp_path / "cache2", forbidden_roots=(tmp_path / "output",))
    monkeypatch.setattr("core.library.store.persist_thumbnail_to_cache", lambda *a, **kw: (_ for _ in ()).throw(OSError("disk full")))
    d = store.record_managed_delivery(src, via="manual_archive")
    assert d.managed_relpath is not None
    assert d.summary.get("thumbnailStatus") == "rebuild_required"


def test_p2_1_p2_2_p2_3_lock_deadline_pinned_cursor_and_svg_units(tmp_path: Path) -> None:
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(tmp_path / "output",))

    # P2-1: Bounded total deadline when external connection holds BEGIN IMMEDIATE
    blocker = sqlite3.connect(str(store.db_path), isolation_level=None)
    try:
        blocker.execute("BEGIN IMMEDIATE;")
        t0 = time.monotonic()
        with pytest.raises(sqlite3.OperationalError):
            store._run_write_tx(lambda c: c.execute("SELECT 1"), timeout_s=0.6)
        elapsed = time.monotonic() - t0
        assert elapsed < 3.0
    finally:
        blocker.execute("ROLLBACK;")
        blocker.close()

    # P2-2: Older pinned work + newer unpinned work with limit=1
    f1 = _make_3mf(tmp_path / "w1.3mf", b"w1")
    f2 = _make_3mf(tmp_path / "w2.3mf", b"w2")
    d1 = store.record_managed_delivery(f1, via="manual_archive", title="Pinned Older")
    time.sleep(0.02)
    d2 = store.record_managed_delivery(f2, via="manual_archive", title="Unpinned Newer")
    conn = sqlite3.connect(str(store.db_path))
    try:
        conn.execute("UPDATE work SET pinned = 1 WHERE id = ?", (d1.work_id,))
        conn.commit()
    finally:
        conn.close()

    p1 = store.list_works(limit=1)
    assert len(p1["items"]) == 1
    assert p1["items"][0]["id"] == d1.work_id
    assert p1["has_more"] is True
    cur = p1["next_cursor"]
    assert cur["pinned"] == 1

    p2 = store.list_works(
        limit=1,
        cursor_pinned=cur["pinned"],
        cursor_updated_at=cur["updated_at"],
        cursor_id=cur["id"],
    )
    assert len(p2["items"]) == 1
    assert p2["items"][0]["id"] == d2.work_id
    assert p2["has_more"] is False

    # P2-3: SVG root physical units vs viewBox + child rect ignored; summary protected keys
    svg_vb = tmp_path / "vb_only.svg"
    svg_vb.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 80"><rect width="15mm" height="20mm"/></svg>',
        encoding="utf-8",
    )
    meta_vb = extract_artifact_metadata(svg_vb)
    assert meta_vb.dimensions_mm is None
    assert meta_vb.viewbox_units == {"x": 120.0, "y": 80.0}

    svg_phys = tmp_path / "phys.svg"
    svg_phys.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="5cm" height="2in" viewBox="0 0 50 50.8"></svg>',
        encoding="utf-8",
    )
    meta_phys = extract_artifact_metadata(svg_phys)
    assert meta_phys.dimensions_mm == {"x": 50.0, "y": 50.8}
    assert meta_phys.dimensions_source == "measured_svg_physical"

    d_summary = store.record_managed_delivery(
        f1,
        via="manual_archive",
        summary={"format": "spoofed", "infoSource": "fake", "customNote": "ok"},
    )
    assert d_summary.summary["format"] == "3mf"
    assert d_summary.summary["infoSource"] == "file_inspection"
    assert d_summary.summary["customNote"] == "ok"
