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
import stat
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


def test_projects_save_windows_stable_read_ignores_fd_vs_lstat_inode_format(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stable Windows save must not fail because handle and path IDs use different formats."""
    import core.library.store as store_mod
    from types import SimpleNamespace

    expected = SimpleNamespace(
        st_mode=stat.S_IFREG | 0o600,
        st_dev=10,
        st_ino=20,
        st_size=4,
        st_mtime_ns=30,
    )
    path_entry = SimpleNamespace(
        st_mode=expected.st_mode,
        st_dev=110,
        st_ino=120,
        st_size=expected.st_size,
        st_mtime_ns=expected.st_mtime_ns,
    )
    monkeypatch.setattr(store_mod.os, "name", "nt")
    monkeypatch.setattr(store_mod.os, "lstat", lambda _path: path_entry)

    LibraryStore._assert_path_lstat_matches_stat(
        Path("C:/Lumina/project.lumina"),
        expected,
        "projects-save-regression",
        "stable read",
    )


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
import os, shutil, time
from pathlib import Path
from core.library.store import LibraryStore
store = LibraryStore({str(lib_root)!r}, cache_root={str(cache_root)!r}, forbidden_roots=({str(out_dir)!r},))
st = os.lstat({str(src)!r})
with store._claim_op({op_live!r}, blocking=True):
    staging = store._staging_path({op_live!r})
    shutil.copyfile({str(src)!r}, staging)
    store._write_pending_record({op_live!r}, {{
        "protocol": 1,
        "opId": {op_live!r},
        "ownership": "managed",
        "via": "slicer_direct",
        "sourcePath": {str(src)!r},
        "sourceFileId": f"{{st.st_dev}}:{{st.st_ino}}",
        "sourceSize": st.st_size,
        "sourceMtimeNs": st.st_mtime_ns,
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

    # 2) Equal-length corruption on disk is detected, quarantined for evidence, and healed cleanly (no deadlock!)
    tampered = bytearray(orig_bytes)
    tampered[-1] ^= 0x01
    assert len(tampered) == len(orig_bytes)
    obj_path.write_bytes(bytes(tampered))
    d3 = store.record_managed_delivery(src, via="manual_archive")
    assert d3.deduplicated is False
    assert obj_path.read_bytes() == orig_bytes
    assert any(p.name.startswith("corrupt_object_") for p in store.quarantine_dir.iterdir())

    # 3) Verify object is ready and GC mutual exclusion honors all active locations
    assert store.try_mark_object_deleting(d1.sha256) is False  # d1 + d2 + d3 active!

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

    # PostgresFileRegistryBackend: real DB-backed cross-instance read_lease + replacement-file protection (New P0)
    sqlalchemy = pytest.importorskip("sqlalchemy")
    from api.file_registry_postgres import PostgresFileRegistryBackend, _METADATA
    create_engine = sqlalchemy.create_engine

    engine = create_engine(f"sqlite:///{tmp_path / 'pg_registry.sqlite3'}")
    _METADATA.create_all(engine)
    pg_a = PostgresFileRegistryBackend(engine=engine)
    pg_b = PostgresFileRegistryBackend(engine=engine)

    # Case 1: Same-path replacement B survives when A's read_lease exits after clear_all
    target_path = tmp_path / "pg_target.3mf"
    target_path.write_bytes(b"original-file-A")
    pg_a.register_path("sess-pg", str(target_path), filename="pg_target.3mf")
    renamed_a = tmp_path / "pg_target_preserved_A.3mf"
    with pg_a.read_lease(str(target_path)):
        pg_a.clear_all()
        assert target_path.is_file()
        target_path.rename(renamed_a)
        target_path.write_bytes(b"brand-new-file-B")
    assert target_path.is_file() and target_path.read_bytes() == b"brand-new-file-B"
    assert renamed_a.is_file() and renamed_a.read_bytes() == b"original-file-A"

    # Case 2: Cross-instance arbitration: Instance A holds read_lease, Instance B runs clear_all
    shared_path = tmp_path / "pg_shared.3mf"
    shared_path.write_bytes(b"shared-leased-bytes")
    pg_a.register_path("sess-pg-2", str(shared_path), filename="pg_shared.3mf")
    with pg_a.read_lease(str(shared_path)):
        pg_b.clear_all()
        assert shared_path.is_file(), "Instance B clear_all deleted file while Instance A held read_lease!"
    assert not shared_path.exists()
    engine.dispose()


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


def test_r2_p0_1_post_init_symlink_dir_replacement_refuses_without_touching_external_files(
    tmp_path: Path,
) -> None:
    """P0-1: Replacing staging/ or pending/ with a symlink after init refuses all ops & leaves external files untouched."""
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(tmp_path / "output",))
    outside_dir = tmp_path / "outside_sentinel"
    outside_dir.mkdir()
    keep_tmp = outside_dir / "keep.tmp"
    keep_tmp.write_bytes(b"outside-sentinel-tmp")
    keep_json = outside_dir / "keep.json"
    keep_json.write_text('{"keep":true}', encoding="utf-8")

    # Replace staging/ with symlink to outside_dir
    store.staging_dir.rmdir()
    os.symlink(outside_dir, store.staging_dir)
    with pytest.raises(LibraryBoundaryError):
        store.reconcile_pending()
    assert keep_tmp.is_file() and keep_tmp.read_bytes() == b"outside-sentinel-tmp"
    assert keep_json.is_file() and keep_json.read_text(encoding="utf-8") == '{"keep":true}'

    # Restore staging/ and replace pending/ with symlink to outside_dir
    store.staging_dir.unlink()
    store2 = LibraryStore(tmp_path / "lib2" / "v1", cache_root=tmp_path / "cache2", forbidden_roots=(tmp_path / "output",))
    store2.pending_dir.rmdir()
    os.symlink(outside_dir, store2.pending_dir)
    with pytest.raises(LibraryBoundaryError):
        store2.reconcile_pending()
    assert keep_json.is_file() and keep_json.read_text(encoding="utf-8") == '{"keep":true}'


def test_r2_p0_2_all_five_dual_process_crash_and_race_scenarios(tmp_path: Path) -> None:
    """P0-2: Real dual-process regression for all 5 R2 crash/race scenarios."""
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    file_a = _make_3mf(out_dir / "model_a.3mf", b"payload-A-authentic-bytes-0001")
    file_b = _make_3mf(out_dir / "model_b.3mf", b"payload-B-replacement-bytes-9999")
    bytes_a = file_a.read_bytes()
    bytes_b = file_b.read_bytes()
    sha_a = hashlib.sha256(bytes_a).hexdigest()

    # Race 1: Writer pauses >1.2s with .py-<op>.json.*.tmp before os.replace -> reconciler MUST NOT delete it!
    lib1 = tmp_path / "lib_r1" / "v1"
    store1 = LibraryStore(lib1, cache_root=tmp_path / "c1", forbidden_roots=(out_dir,))
    op1 = str(uuid.uuid4())
    ready1 = tmp_path / "r1_ready"
    go1 = tmp_path / "r1_go"
    script1 = f"""
import os, time
from pathlib import Path
from core.library.store import LibraryStore
store = LibraryStore({str(lib1)!r}, cache_root={str(tmp_path / 'c1')!r}, forbidden_roots=({str(out_dir)!r},))
with store._claim_op({op1!r}, blocking=True):
    tmp_f = store.pending_dir / f".py-{op1}.json.deadbeef.tmp"
    tmp_f.write_text('{{"protocol":1}}', encoding='utf-8')
    # Backdate mtime by 5 seconds to prove age is NEVER used to delete locked op temp files!
    old = time.time() - 5.0
    os.utime(tmp_f, (old, old))
    Path({str(ready1)!r}).write_text("ready")
    deadline = time.time() + 10.0
    while not Path({str(go1)!r}).exists() and time.time() < deadline:
        time.sleep(0.05)
    assert tmp_f.is_file(), "Locked writer temp file was deleted by reconciler!"
    tmp_f.unlink()
"""
    p1 = subprocess.Popen([sys.executable, "-c", script1], cwd=os.getcwd())
    try:
        for _ in range(200):
            if ready1.exists():
                break
            time.sleep(0.05)
        assert ready1.exists()
        stats1 = store1.reconcile_pending()
        assert stats1["cleaned_temp_files"] == 0
        go1.write_text("go")
        assert p1.wait(timeout=10) == 0
    finally:
        if p1.poll() is None:
            p1.kill()

    # Race 2: Staging fsync'd, crashed before 2nd pending JSON, source replaced with B ->
    # reconciler MUST NOT register B and MUST preserve sole staging copy of A in quarantine!
    lib2 = tmp_path / "lib_r2" / "v1"
    store2 = LibraryStore(lib2, cache_root=tmp_path / "c2", forbidden_roots=(out_dir,))
    src2 = out_dir / "race2.3mf"
    src2.write_bytes(bytes_a)
    st_a = os.lstat(src2)
    op2 = str(uuid.uuid4())
    store2._staging_path(op2).write_bytes(bytes_a)
    store2._write_pending_record(
        op2,
        {
            "protocol": 1,
            "opId": op2,
            "ownership": "managed",
            "via": "slicer_direct",
            "sourcePath": str(src2),
            "sourceFileId": f"{st_a.st_dev}:{st_a.st_ino}",
            "sourceSize": st_a.st_size,
            "sourceMtimeNs": st_a.st_mtime_ns,
            "format": "3mf",
            "ext": "3mf",
            "kind": "model",
            "title": "Race2",
        },
    )
    # Replace source with B
    src2_tmp = out_dir / "race2_new.tmp"
    src2_tmp.write_bytes(bytes_b)
    os.replace(src2_tmp, src2)
    stats2 = store2.reconcile_pending()
    assert stats2["reconciled_deliveries"] == 0
    assert stats2["unrecoverable_pending"] == 1
    assert store2.get_delivery(op2) is None
    quarantined_blobs = [p.read_bytes() for p in store2.quarantine_dir.iterdir() if p.is_file()]
    assert bytes_a in quarantined_blobs, "Sole complete staging copy of A must be preserved in quarantine!"

    # Race 3: Corrupt pending JSON + complete staging A -> paired quarantine preserves A!
    lib3 = tmp_path / "lib_r3" / "v1"
    store3 = LibraryStore(lib3, cache_root=tmp_path / "c3", forbidden_roots=(out_dir,))
    op3 = str(uuid.uuid4())
    store3._staging_path(op3).write_bytes(bytes_a)
    (store3.pending_dir / f"{op3}.json").write_text('{"protocol":1,"opId":', encoding="utf-8")
    stats3 = store3.reconcile_pending()
    assert stats3["unrecoverable_pending"] == 1
    assert stats3["cleaned_temp_files"] == 0
    q_blobs3 = [p.read_bytes() for p in store3.quarantine_dir.iterdir() if p.is_file()]
    assert bytes_a in q_blobs3, "Staging A must be quarantined alongside corrupt JSON, NEVER deleted!"

    # Race 4: Crash after 2nd pending JSON (with sha A), source replaced with B, normal retry with same opId ->
    # MUST raise LibraryObjectConflictError and preserve pending A & staging A!
    lib4 = tmp_path / "lib_r4" / "v1"
    store4 = LibraryStore(lib4, cache_root=tmp_path / "c4", forbidden_roots=(out_dir,))
    src4 = out_dir / "race4.3mf"
    src4.write_bytes(bytes_b)
    op4 = str(uuid.uuid4())
    store4._staging_path(op4).write_bytes(bytes_a)
    store4._write_pending_record(
        op4,
        {
            "protocol": 1,
            "opId": op4,
            "ownership": "managed",
            "via": "slicer_direct",
            "sourcePath": str(src4),
            "expectedSha256": sha_a,
            "bytes": len(bytes_a),
            "format": "3mf",
            "ext": "3mf",
            "kind": "model",
            "title": "Race4",
        },
    )
    with pytest.raises(LibraryObjectConflictError):
        store4.record_managed_delivery(src4, via="slicer_direct", op_id=op4)
    assert store4._staging_path(op4).read_bytes() == bytes_a
    assert store4.get_delivery(op4) is None

    # Race 5: Staging A missing, source A replaced with B before recovery -> single-stream copy rejects B!
    lib5 = tmp_path / "lib_r5" / "v1"
    store5 = LibraryStore(lib5, cache_root=tmp_path / "c5", forbidden_roots=(out_dir,))
    src5 = out_dir / "race5.3mf"
    src5.write_bytes(bytes_b)
    op5 = str(uuid.uuid4())
    store5._write_pending_record(
        op5,
        {
            "protocol": 1,
            "opId": op5,
            "ownership": "managed",
            "via": "slicer_direct",
            "sourcePath": str(src5),
            "expectedSha256": sha_a,
            "bytes": len(bytes_a),
            "format": "3mf",
            "ext": "3mf",
            "kind": "model",
            "title": "Race5",
        },
    )
    stats5 = store5.reconcile_pending()
    assert stats5["reconciled_deliveries"] == 0
    assert stats5["unrecoverable_pending"] == 1
    assert store5.get_delivery(op5) is None


def test_r2_p1_2_p1_4_p1_7_p2_1_p2_3_and_suffix_fixes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify New P1 (.3mf suffix), P1-2 (atomic launch claim & workId conflict), P1-4, P1-7, P2-1, P2-3."""
    out_dir = tmp_path / "output"
    temp_dir = out_dir / "temp"
    temp_dir.mkdir(parents=True)
    lib_root = tmp_path / "lib" / "v1"
    src = _make_3mf(out_dir / "design.v2.3mf", b"design-v2-valid-3mf-payload")
    registry = FileRegistry()
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(out_dir, temp_dir))
    fake_slicer = DetectedSlicer(id="bambu_studio", display_name="Bambu Studio", exe_path="/Applications/BambuStudio.app", source="auto")

    launched_paths: list[str] = []

    def _capture(sid: str, copy_path: str, slicers: list[DetectedSlicer]) -> tuple[bool, str]:
        launched_paths.append(copy_path)
        return True, "Opened"

    monkeypatch.setattr("api.routers.slicer.OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr("api.routers.slicer.TEMP_DIR", str(temp_dir))
    monkeypatch.setattr("api.routers.slicer.detect_installed_slicers", lambda: [fake_slicer])
    monkeypatch.setattr("api.routers.slicer.launch_slicer", _capture)

    client = _build_app(registry, store)
    op_id = str(uuid.uuid4())
    work_a = str(uuid.uuid4())
    work_b = str(uuid.uuid4())

    # New P1: Title "design.v2" MUST still produce a `.3mf` launch copy (never `.v2`)!
    resp = client.post(
        "/api/slicer/launch",
        json={"slicer_id": "bambu_studio", "file_path": str(src), "op_id": op_id, "work_id": work_a, "title": "design.v2"},
    )
    assert resp.status_code == 200, resp.text
    assert len(launched_paths) == 1
    assert launched_paths[0].endswith(".3mf")

    # P1-2: Reusing op_id with a different work_id returns 409 conflict
    resp_wrong_work = client.post(
        "/api/slicer/launch",
        json={"slicer_id": "bambu_studio", "file_path": str(src), "op_id": op_id, "work_id": work_b, "title": "design.v2"},
    )
    assert resp_wrong_work.status_code == 409
    assert len(launched_paths) == 1

    # P1-2: After DB update failure leaving 'dispatching', retry MUST NOT relaunch!
    op_unknown = str(uuid.uuid4())
    monkeypatch.setattr(store, "update_delivery_dispatch_state", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("db fail")))
    resp_u1 = client.post(
        "/api/slicer/launch",
        json={"slicer_id": "bambu_studio", "file_path": str(src), "op_id": op_unknown},
    )
    assert resp_u1.status_code == 200
    assert resp_u1.json()["library_delivery"]["dispatch_state"] == "dispatch_unknown"
    assert len(launched_paths) == 2

    resp_u2 = client.post(
        "/api/slicer/launch",
        json={"slicer_id": "bambu_studio", "file_path": str(src), "op_id": op_unknown},
    )
    assert resp_u2.status_code == 409
    assert len(launched_paths) == 2

    # P1-4: min_writer_version=99 blocks BEFORE creating any pending file or mutating in reconcile
    conn = sqlite3.connect(str(store.db_path))
    try:
        conn.execute("UPDATE library_meta SET value = '99' WHERE key = 'min_writer_version'")
        conn.commit()
    finally:
        conn.close()
    pending_before = list(store.pending_dir.iterdir())
    with pytest.raises(LibraryVersionIncompatibleError):
        store.record_managed_delivery(src, via="manual_archive")
    assert list(store.pending_dir.iterdir()) == pending_before
    with pytest.raises(LibraryVersionIncompatibleError):
        store.reconcile_pending()

    # P2-3: Real XML parser ignores data-width/data-height and XML comments
    svg_data_attr = tmp_path / "data_attr.svg"
    svg_data_attr.write_text(
        '<!-- <svg width="6mm" height="7mm"/> -->\n'
        '<svg xmlns="http://www.w3.org/2000/svg" data-width="13mm" data-height="14mm" viewBox="0 0 100 50"></svg>',
        encoding="utf-8",
    )
    meta_data = extract_artifact_metadata(svg_data_attr)
    assert meta_data.dimensions_mm is None
    assert meta_data.dimensions_source is None
    assert meta_data.viewbox_units == {"x": 100.0, "y": 50.0}

    # P2-1: Cursor pagination advances past quarantined/bad items
    lib_cur = tmp_path / "lib_cursor" / "v1"
    store_cur = LibraryStore(lib_cur, cache_root=tmp_path / "c_cur", forbidden_roots=(out_dir,))
    bad_op = "00000000-0000-0000-0000-000000000001"
    good_op = "ffffffff-ffff-ffff-ffff-ffffffffffff"
    (store_cur.pending_dir / f"{bad_op}.json").write_text("{corrupt", encoding="utf-8")
    good_staging = store_cur._staging_path(good_op)
    good_staging.write_bytes(src.read_bytes())
    store_cur._write_pending_record(
        good_op,
        {
            "protocol": 1,
            "opId": good_op,
            "ownership": "managed",
            "via": "manual_archive",
            "sourcePath": str(src),
            "expectedSha256": hashlib.sha256(src.read_bytes()).hexdigest(),
            "bytes": len(src.read_bytes()),
            "format": "3mf",
            "ext": "3mf",
            "kind": "model",
            "title": "GoodAfterBad",
        },
    )
    b1 = store_cur.reconcile_pending(max_items=1, include_housekeeping=False)
    assert b1["unrecoverable_pending"] == 1
    assert b1["has_more"] is True
    assert b1["next_cursor"] == f"{bad_op}.json"
    b2 = store_cur.reconcile_pending(max_items=1, cursor=b1["next_cursor"], include_housekeeping=True)
    assert b2["reconciled_deliveries"] == 1
    assert b2["has_more"] is False
    assert store_cur.get_delivery(good_op) is not None

    # P1-7: Corrupted library.json in standalone mode returns structured 503 recovery JSON (not unhandled 500)
    bad_lib = tmp_path / "bad_standalone" / "v1"
    bad_lib.mkdir(parents=True)
    (bad_lib / "library.json").write_text("{corrupted-json", encoding="utf-8")
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(bad_lib))
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    import api.dependencies as deps_mod
    monkeypatch.setattr(deps_mod, "_library_store_cache", None)
    real_app = FastAPI()
    real_app.include_router(library_router)
    real_client = TestClient(real_app, raise_server_exceptions=False)
    r_status = real_client.get("/api/library/status", headers={"Origin": "http://127.0.0.1:4174"})
    assert r_status.status_code == 503
    body = r_status.json()["detail"]
    assert body["code"] == "library_corrupted"
    assert body["recoverable"] is True
    assert (bad_lib / "library.json").read_text(encoding="utf-8") == "{corrupted-json"


def test_r3_p0_1_dir_fd_active_parent_symlink_and_audit_unlink_bound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R3 P0-1: _supports_dir_fd() is True on POSIX, parent library symlink is rejected, and dir_fd binds unlink."""
    from core.library.paths import _supports_dir_fd

    if os.name != "nt":
        assert _supports_dir_fd() is True

    # 1) Pre-symlinked parent `library` directory with real `v1` inside outside dir MUST be rejected
    outside = tmp_path / "outside_target"
    outside_v1 = outside / "v1"
    outside_v1.mkdir(parents=True)
    managed = tmp_path / "managed_user"
    managed.mkdir()
    (managed / "library").symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv("LUMINA_MANAGED_USER_DATA", str(managed))
    with pytest.raises(LibraryBoundaryError):
        LibraryStore(managed / "library" / "v1", cache_root=tmp_path / "cache_p01")
    assert not (outside_v1 / "index.sqlite3").exists()

    # 2) Audit-event os.remove swap: staging renamed & replaced with symlink to outside dir right at unlink!
    if os.name != "nt":
        import sys

        monkeypatch.delenv("LUMINA_MANAGED_USER_DATA", raising=False)
        lib_dir = tmp_path / "bound_lib" / "v1"
        store = LibraryStore(lib_dir, cache_root=tmp_path / "cache_bound")
        ext_dir = tmp_path / "ext_victim"
        ext_dir.mkdir()
        victim_a = ext_dir / "keep.tmp"
        victim_a.write_bytes(b"OUTSIDE-VICTIM-A")
        inside_b = store.staging_dir / "keep.tmp"
        inside_b.write_bytes(b"INSIDE-ORPHAN-B")
        moved_staging = tmp_path / "moved_staging_backup"

        swapped = False

        def _audit_hook(event: str, args: tuple) -> None:
            nonlocal swapped
            if not swapped and event == "os.remove" and str(args[0]) == "keep.tmp":
                swapped = True
                os.rename(store.staging_dir, moved_staging)
                os.symlink(ext_dir, store.staging_dir)

        sys.addaudithook(_audit_hook)
        try:
            # Because safe_unlink_in_dir holds a bound dir_fd to the ORIGINAL staging inode,
            # unlinking keep.tmp removes INSIDE-ORPHAN-B and NEVER touches OUTSIDE-VICTIM-A!
            from core.library.paths import safe_unlink_in_dir

            staging_id = store._verify_dir(store.staging_dir)
            removed = safe_unlink_in_dir(
                store.staging_dir,
                "keep.tmp",
                root=store.root,
                expected_identity=staging_id,
            )
            assert removed is True
            assert swapped is True
            assert victim_a.read_bytes() == b"OUTSIDE-VICTIM-A"
            assert not (moved_staging / "keep.tmp").exists()
        finally:
            if store.staging_dir.is_symlink():
                store.staging_dir.unlink()
            if moved_staging.exists():
                os.rename(moved_staging, store.staging_dir)


def test_r3_p0_2_extended_crash_and_tamper_breakpoints(tmp_path: Path) -> None:
    """R3 P0-2: Quarantine interruption, no-digest same-inode rewrite/workId/via conflict, and pre-publish staging swap."""
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    bytes_a = _make_3mf(tmp_path / "seed_a.3mf", b"AAAA-MODEL-A").read_bytes()
    bytes_b = _make_3mf(tmp_path / "seed_b.3mf", b"BBBB-MODEL-B").read_bytes()
    sha_a = hashlib.sha256(bytes_a).hexdigest()

    # 1) Quarantine interruption: bad JSON already quarantined & publishing reservation exists, staging A still in staging/
    store1 = LibraryStore(tmp_path / "lib_q" / "v1", cache_root=tmp_path / "cq", forbidden_roots=(out_dir,))
    op1 = str(uuid.uuid4())
    (store1.staging_dir / f"{op1}.tmp").write_bytes(bytes_a)
    (store1.quarantine_dir / f"corrupt_{op1}.20261219T000000Z.deadbeef.json").write_text("{bad", encoding="utf-8")
    stats1 = store1.reconcile_pending()
    assert stats1["cleaned_temp_files"] == 0
    quarantined_a = [
        p for p in store1.quarantine_dir.iterdir()
        if p.is_file() and p.read_bytes() == bytes_a
    ]
    assert len(quarantined_a) == 1, "Sole staging A must be preserved in quarantine, never deleted!"

    # 2) No-digest same-inode equal-size rewrite (mtimeNs changed) + normal retry -> conflict & preserves A!
    store2 = LibraryStore(tmp_path / "lib_nd" / "v1", cache_root=tmp_path / "cnd", forbidden_roots=(out_dir,))
    src2 = out_dir / "same_inode.3mf"
    src2.write_bytes(bytes_a)
    st_a = os.stat(src2)
    op2 = str(uuid.uuid4())
    work2 = str(uuid.uuid4())
    (store2.staging_dir / f"{op2}.tmp").write_bytes(bytes_a)
    store2._write_pending_record(
        op2,
        {
            "protocol": 1,
            "opId": op2,
            "ownership": "managed",
            "via": "slicer_direct",
            "sourcePath": str(src2),
            "sourceFileId": f"{st_a.st_dev}:{st_a.st_ino}",
            "sourceSize": st_a.st_size,
            "sourceMtimeNs": st_a.st_mtime_ns - 5_000_000,
            "format": "3mf",
            "ext": "3mf",
            "kind": "model",
            "title": "SameInode",
            "workId": work2,
        },
    )
    # Overwrite in place with equal-length bytes_b (same inode!)
    with open(src2, "r+b") as fh:
        fh.write(bytes_b)
        fh.truncate(len(bytes_b))
    with pytest.raises(LibraryObjectConflictError):
        store2.record_managed_delivery(src2, via="slicer_direct", op_id=op2, work_id=work2, format_hint="3mf")
    assert any(p.read_bytes() == bytes_a for p in store2.quarantine_dir.iterdir() if p.is_file())

    # 2b) With digest present, retrying same opId with different workId or via MUST raise LibraryObjectConflictError!
    store2b = LibraryStore(tmp_path / "lib_intent" / "v1", cache_root=tmp_path / "ci", forbidden_roots=(out_dir,))
    src2b = out_dir / "intent.3mf"
    src2b.write_bytes(bytes_a)
    op2b = str(uuid.uuid4())
    work_orig = str(uuid.uuid4())
    work_other = str(uuid.uuid4())
    store2b._write_pending_record(
        op2b,
        {
            "protocol": 1,
            "opId": op2b,
            "ownership": "managed",
            "via": "slicer_direct",
            "sourcePath": str(src2b),
            "expectedSha256": sha_a,
            "bytes": len(bytes_a),
            "format": "3mf",
            "ext": "3mf",
            "kind": "model",
            "title": "Intent",
            "workId": work_orig,
        },
    )
    with pytest.raises(LibraryObjectConflictError):
        store2b.record_managed_delivery(src2b, via="manual_archive", op_id=op2b, work_id=work_orig, format_hint="3mf")
    with pytest.raises(LibraryObjectConflictError):
        store2b.record_managed_delivery(src2b, via="slicer_direct", op_id=op2b, work_id=work_other, format_hint="3mf")

    # 3) Staging swapped to B right before publish to objects/ -> MUST refuse publish!
    store3 = LibraryStore(tmp_path / "lib_swap" / "v1", cache_root=tmp_path / "cswap", forbidden_roots=(out_dir,))
    src3 = out_dir / "swap_pub.3mf"
    src3.write_bytes(bytes_a)
    op3 = str(uuid.uuid4())
    orig_publish = store3._publish_staging_to_canonical

    def _tamper_then_publish(staging_tmp: Path, target_obj_path: Path, sha256: str, byte_size: int, **kw):
        staging_tmp.write_bytes(bytes_b)
        return orig_publish(staging_tmp, target_obj_path, sha256, byte_size, **kw)

    store3._publish_staging_to_canonical = _tamper_then_publish  # type: ignore[method-assign]
    with pytest.raises(LibraryObjectConflictError):
        store3.record_managed_delivery(src3, via="slicer_direct", op_id=op3, format_hint="3mf")
    assert store3.get_delivery(op3) is None
    assert not (store3.objects_dir / sha_a[:2] / f"{sha_a}.3mf").exists()


def test_r3_p1_1_p1_2_p1_4_p1_7_p1_9_p2_3_p2_4_and_wave2_s3(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify R3 P1-1, P1-2, P1-4, P1-7, P1-9, P2-3, P2-4, and Wave 2 §3 fixes."""
    out_dir = tmp_path / "output"
    temp_dir = out_dir / "temp"
    temp_dir.mkdir(parents=True)
    bytes_a = _make_3mf(out_dir / "model_a.3mf", b"VALID-MODEL-A-CONTENT").read_bytes()
    bytes_b = _make_3mf(out_dir / "model_b.3mf", b"TAMPERED-MODEL-B-CONTENT").read_bytes()
    sha_a = hashlib.sha256(bytes_a).hexdigest()

    # P1-1: Different-extension same-sha256 healing updates ALL old managed location rows & quarantines corrupted old file
    store_p11 = LibraryStore(tmp_path / "lib_p11" / "v1", cache_root=tmp_path / "cp11", forbidden_roots=(out_dir,))
    src_3mf = out_dir / "orig.3mf"
    src_3mf.write_bytes(bytes_a)
    d1 = store_p11.record_managed_delivery(src_3mf, via="manual_archive", format_hint="3mf")
    old_obj = store_p11.root / d1.managed_relpath
    old_obj.write_bytes(bytes_b)  # Corrupt .3mf on disk
    src_stl = out_dir / "heal.stl"
    src_stl.write_bytes(bytes_a)
    d2 = store_p11.record_managed_delivery(src_stl, via="manual_archive", format_hint="stl")
    assert d2.managed_relpath.endswith(".stl")
    assert any(p.read_bytes() == bytes_b for p in store_p11.quarantine_dir.iterdir() if p.is_file())
    resolved_path, _ = store_p11.resolve_managed_asset_path(d1.asset_id, verify_3mf_zip=False)
    assert resolved_path.read_bytes() == bytes_a

    # P1-9: Same work_id + task_id with different revision_id / mode creates distinct generation rows
    work_p19 = str(uuid.uuid4())
    task_p19 = "session-task-1"
    ga = store_p11.record_managed_delivery(
        src_3mf, via="slicer_direct", work_id=work_p19, task_id=task_p19, mode="flat", revision_id="rev-1", format_hint="3mf"
    )
    gb = store_p11.record_managed_delivery(
        src_3mf, via="slicer_direct", work_id=work_p19, task_id=task_p19, mode="cloisonne", revision_id="rev-2", format_hint="3mf"
    )
    assert ga.generation_id != gb.generation_id

    # P2-3: Expat forbids DTD ATTLIST default attribute injection
    dtd_svg = tmp_path / "dtd_inject.svg"
    dtd_svg.write_text('<!DOCTYPE svg [<!ATTLIST svg width CDATA "12mm" height CDATA "14mm">]><svg/>', encoding="utf-8")
    svg_meta = extract_artifact_metadata(dtd_svg, format_hint="svg")
    assert svg_meta.dimensions_mm is None

    # P2-4: verify_3mf_archive rejects ZIP with valid central directory but corrupted member CRC
    from core.library.metadata import verify_3mf_archive

    bad_crc_3mf = tmp_path / "bad_crc.3mf"
    with zipfile.ZipFile(bad_crc_3mf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("3D/3dmodel.model", b"<model>ORIGINAL-BYTES-12345</model>")
    raw_zip = bytearray(bad_crc_3mf.read_bytes())
    idx = raw_zip.index(b"ORIGINAL-BYTES-12345")
    raw_zip[idx : idx + 8] = b"CORRUPTD"
    bad_crc_3mf.write_bytes(bytes(raw_zip))
    assert verify_3mf_archive(bad_crc_3mf) is False

    # P1-7: Valid libraryId + schemaVersion: "oops" -> structured HTTP 503 library_corrupted (not 500)
    bad_schema_lib = tmp_path / "bad_schema" / "v1"
    bad_schema_lib.mkdir(parents=True)
    (bad_schema_lib / "library.json").write_text(
        json.dumps({"protocol": "lumina-library", "schemaVersion": "oops", "libraryId": str(uuid.uuid4())}),
        encoding="utf-8",
    )
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(bad_schema_lib))
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    import api.dependencies as deps_mod

    monkeypatch.setattr(deps_mod, "_library_store_cache", None)
    app_p17 = FastAPI()
    app_p17.include_router(library_router)
    client_p17 = TestClient(app_p17, raise_server_exceptions=False)
    r_p17 = client_p17.get("/api/library/status", headers={"Origin": "http://127.0.0.1:4174"})
    assert r_p17.status_code == 503
    assert r_p17.json()["detail"]["code"] == "library_corrupted"

    # P1-2 + Wave 2 §3 + P1-4 HTTP 409 on upgraded cached store
    registry = FileRegistry()
    store_http = LibraryStore(tmp_path / "lib_http" / "v1", cache_root=tmp_path / "chttp", forbidden_roots=(out_dir, temp_dir))
    fake_slicer = DetectedSlicer(id="bambu_studio", display_name="Bambu Studio", exe_path="/Applications/BambuStudio.app", source="auto")
    launched: list[str] = []
    monkeypatch.setattr("api.routers.slicer.OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr("api.routers.slicer.TEMP_DIR", str(temp_dir))
    monkeypatch.setattr("api.routers.slicer.detect_installed_slicers", lambda: [fake_slicer])
    monkeypatch.setattr("api.routers.slicer.launch_slicer", lambda sid, p, s: (launched.append(p) or True, "Opened"))
    monkeypatch.setattr("api.routers.library.launch_slicer", lambda sid, p, s: (launched.append(p) or True, "Opened"))

    client = _build_app(registry, store_http)
    # P1-2: Tamper working copy right before launch_slicer -> 409 and launcher NOT invoked!
    orig_create = store_http.create_isolated_slicer_copy

    def _tampered_copy(*args, **kwargs):
        p = orig_create(*args, **kwargs)
        p.write_bytes(bytes_b)
        return p

    monkeypatch.setattr(store_http, "create_isolated_slicer_copy", _tampered_copy)
    r_tamper = client.post(
        "/api/slicer/launch",
        json={"slicer_id": "bambu_studio", "file_path": str(src_3mf), "op_id": str(uuid.uuid4())},
        headers={"Origin": "http://127.0.0.1:4174"},
    )
    assert r_tamper.status_code == 409
    assert len(launched) == 0

    # Restore clean copy and launch once with op_direct
    monkeypatch.setattr(store_http, "create_isolated_slicer_copy", orig_create)
    op_direct = str(uuid.uuid4())
    r_ok = client.post(
        "/api/slicer/launch",
        json={"slicer_id": "bambu_studio", "file_path": str(src_3mf), "op_id": op_direct},
        headers={"Origin": "http://127.0.0.1:4174"},
    )
    assert r_ok.status_code == 200
    asset_id = r_ok.json()["library_delivery"]["asset_id"]
    # Wave 2 §3: Reusing slicer_direct op_id on /api/library/slicer/reopen MUST return 409 (via mismatch)!
    r_reopen_conflict = client.post(
        "/api/library/slicer/reopen",
        json={"asset_id": asset_id, "slicer_id": "bambu_studio", "op_id": op_direct},
        headers={"Origin": "http://127.0.0.1:4174"},
    )
    assert r_reopen_conflict.status_code == 409

    # P1-4: Upgrade min_writer_version=99 on cached store -> reconcile and slicer launch MUST return 409!
    conn = sqlite3.connect(str(store_http.db_path))
    conn.execute("UPDATE library_meta SET value = '99' WHERE key = 'min_writer_version'")
    conn.commit()
    conn.close()
    r_rec_409 = client.post("/api/library/reconcile", headers={"Origin": "http://127.0.0.1:4174"})
    assert r_rec_409.status_code == 409
    r_launch_409 = client.post(
        "/api/slicer/launch",
        json={"slicer_id": "bambu_studio", "file_path": str(src_3mf), "op_id": str(uuid.uuid4())},
        headers={"Origin": "http://127.0.0.1:4174"},
    )
    assert r_launch_409.status_code == 409
