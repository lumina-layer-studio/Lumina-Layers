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
    from sqlalchemy import create_engine
    from api.file_registry_postgres import _METADATA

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

            staging_id = store._dir_identities[store.staging_dir]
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


# ---------------------------------------------------------------------------
# Astra R5: Complete P0-1 / P0-2 / P0-3 / P1-2 / P1-3 / P1-4 / P1-7 / P1-8 regressions
# ---------------------------------------------------------------------------


def _make_3mf_bytes(tag: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(
            "3D/3dmodel.model",
            f'<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter"><!-- {tag} --></model>',
        )
    return buf.getvalue()


def test_r5_p0_1_sqlite_connect_mode_rw_never_creates_outside_db_on_symlink_swap(
    tmp_path: Path,
) -> None:
    """P0-1: Swapping managed/library to an outside dir with empty v1/ at sqlite3.connect must NEVER create index.sqlite3 outside."""
    if os.name == "nt":
        pytest.skip("POSIX symlink race test")

    managed = tmp_path / "managed"
    lib_root = managed / "library" / "v1"
    out_dir = tmp_path / "out"
    temp_dir = tmp_path / "temp"
    out_dir.mkdir()
    temp_dir.mkdir()

    outside = tmp_path / "outside"
    (outside / "v1").mkdir(parents=True)

    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(out_dir, temp_dir))
    assert store.get_status()["works_count"] == 0

    moved_backup = tmp_path / "moved_library"
    swapped = {"done": False}

    def _audit(event: str, args: tuple) -> None:
        if event == "sqlite3.connect" and not swapped["done"]:
            target = str(args[0]) if args else ""
            if "index.sqlite3" in target and str(managed) in target:
                swapped["done"] = True
                os.rename(managed / "library", moved_backup)
                os.symlink(outside, managed / "library")

    sys.addaudithook(_audit)
    with pytest.raises((sqlite3.OperationalError, LibraryBoundaryError, OSError)):
        store.get_status()

    assert swapped["done"] is True
    assert not (outside / "v1" / "index.sqlite3").exists()


def test_r5_p0_2_reconcile_same_inode_rewrite_preserves_sole_staging_a(
    tmp_path: Path,
) -> None:
    """P0-2.1: Reconcile after crash before 2nd pending JSON must NOT delete sole staging A when source is rewritten in-place (same inode/size/mtime)."""
    out_dir = tmp_path / "out"
    temp_dir = tmp_path / "temp"
    out_dir.mkdir()
    temp_dir.mkdir()
    store = LibraryStore(tmp_path / "lib" / "v1", cache_root=tmp_path / "cache", forbidden_roots=(out_dir, temp_dir))

    bytes_a = _make_3mf_bytes("A" * 256)
    bytes_b = _make_3mf_bytes("B" * 256)
    assert len(bytes_a) == len(bytes_b)
    src = out_dir / "model.3mf"
    src.write_bytes(bytes_a)
    st_a = os.stat(src)

    op_id = str(uuid.uuid4())
    # Simulate crash after staging complete A, before second pending JSON (no expectedSha256)
    (store.staging_dir / f"{op_id}.tmp").write_bytes(bytes_a)
    (store.pending_dir / f"{op_id}.json").write_text(
        json.dumps(
            {
                "protocol": 1,
                "opId": op_id,
                "ownership": "managed",
                "via": "manual_archive",
                "sourcePath": str(src),
                "sourceName": "model",
                "sourceFileId": f"{st_a.st_dev}:{st_a.st_ino}",
                "sourceSize": st_a.st_size,
                "sourceMtimeNs": st_a.st_mtime_ns,
                "format": "3mf",
                "ext": "3mf",
                "kind": "model",
                "title": "model",
                "mode": "flat",
                "workId": str(uuid.uuid4()),
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )

    # In-place rewrite A -> B keeping SAME inode, SAME size, AND restored mtime_ns!
    with open(src, "r+b") as fh:
        fh.seek(0)
        fh.write(bytes_b)
        fh.flush()
    os.utime(src, ns=(st_a.st_atime_ns, st_a.st_mtime_ns))
    st_after = os.stat(src)
    assert st_after.st_ino == st_a.st_ino
    assert st_after.st_size == st_a.st_size
    assert st_after.st_mtime_ns == st_a.st_mtime_ns

    stats = store.reconcile_pending()
    assert stats["reconciled_deliveries"] == 0
    assert stats["unrecoverable_pending"] == 1
    assert store.get_delivery(op_id) is None

    # Complete A MUST be preserved in quarantine alongside candidate B!
    quarantined_blobs = [p.read_bytes() for p in store.quarantine_dir.iterdir() if p.is_file()]
    assert bytes_a in quarantined_blobs
    assert bytes_b in quarantined_blobs


def test_r5_p0_2_external_cannot_hijack_managed_op_id_or_publishing_reservation(
    tmp_path: Path,
) -> None:
    """P0-2.2: record_external_delivery must reject hijacking a managed pending op_id or publishing reservation."""
    out_dir = tmp_path / "out"
    temp_dir = tmp_path / "temp"
    out_dir.mkdir()
    temp_dir.mkdir()
    store = LibraryStore(tmp_path / "lib" / "v1", cache_root=tmp_path / "cache", forbidden_roots=(out_dir, temp_dir))

    bytes_a = _make_3mf_bytes("managed-A")
    bytes_b = _make_3mf_bytes("external-B")
    sha_a = hashlib.sha256(bytes_a).hexdigest()
    ext_b = tmp_path / "external_b.3mf"
    ext_b.write_bytes(bytes_b)

    op_id = str(uuid.uuid4())
    work_a = str(uuid.uuid4())
    work_b = str(uuid.uuid4())

    # Crash before second pending JSON, source deleted, sole A in staging
    (store.staging_dir / f"{op_id}.tmp").write_bytes(bytes_a)
    (store.pending_dir / f"{op_id}.json").write_text(
        json.dumps(
            {
                "protocol": 1,
                "opId": op_id,
                "ownership": "managed",
                "via": "slicer_direct",
                "sourcePath": str(out_dir / "deleted.3mf"),
                "sourceName": "A",
                "expectedSha256": sha_a,
                "bytes": len(bytes_a),
                "format": "3mf",
                "ext": "3mf",
                "kind": "model",
                "title": "A",
                "mode": "flat",
                "workId": work_a,
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(LibraryObjectConflictError):
        store.record_external_delivery(
            ext_b,
            via="native_save",
            op_id=op_id,
            work_id=work_b,
        )

    # Pending & sole staging A MUST remain intact and recoverable!
    assert (store.pending_dir / f"{op_id}.json").is_file()
    assert (store.staging_dir / f"{op_id}.tmp").read_bytes() == bytes_a

    # Reconcile recovers managed A cleanly
    stats = store.reconcile_pending()
    assert stats["reconciled_deliveries"] == 1
    committed = store.get_delivery(op_id)
    assert committed is not None
    assert committed.ownership == "managed"
    assert committed.sha256 == sha_a


def test_r5_p0_2_and_p1_2_bound_handle_identity_rejects_swap_during_final_verify(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P0-2.3 & P1-2: Swapping canonical object or slicer working copy during final hash verification must reject commit/launch."""
    out_dir = tmp_path / "out"
    temp_dir = tmp_path / "temp"
    out_dir.mkdir()
    temp_dir.mkdir()
    store = LibraryStore(tmp_path / "lib" / "v1", cache_root=tmp_path / "cache", forbidden_roots=(out_dir, temp_dir))

    bytes_a = _make_3mf_bytes("canonical-A")
    bytes_b = _make_3mf_bytes("tampered-B")
    src = out_dir / "a.3mf"
    src.write_bytes(bytes_a)

    # 1) Swap canonical objects/ file during final verify before commit
    op_id = str(uuid.uuid4())
    orig_verify = store._verify_existing_object_on_disk
    swapped = {"done": False}

    def _swap_during_verify(relpath: str, expected_sha256: str, expected_bytes: int):
        ok, st = orig_verify(relpath, expected_sha256, expected_bytes)
        if ok and not swapped["done"]:
            swapped["done"] = True
            obj_path = store.root / relpath
            repl = obj_path.parent / "swap.tmp"
            repl.write_bytes(bytes_b)
            os.replace(repl, obj_path)
        return ok, st

    monkeypatch.setattr(store, "_verify_existing_object_on_disk", _swap_during_verify)
    with pytest.raises(LibraryObjectConflictError):
        store.record_managed_delivery(src, via="manual_archive", op_id=op_id)

    assert swapped["done"] is True
    assert store.get_delivery(op_id) is None
    assert (store.pending_dir / f"{op_id}.json").is_file()
    assert (store.staging_dir / f"{op_id}.tmp").is_file()
    assert (store.staging_dir / f"{op_id}.tmp").read_bytes() == bytes_a

    # Restore clean verify and reconcile op_id from the preserved staging + pending materials!
    monkeypatch.setattr(store, "_verify_existing_object_on_disk", orig_verify)
    rec = store.reconcile_pending()
    assert rec["reconciled_deliveries"] == 1
    delivery = store.get_delivery(op_id)
    assert delivery is not None
    copy_path = store.create_isolated_slicer_copy(delivery.asset_id, target_dir=temp_dir, verify_3mf_zip=True)

    # 2) P1-2: Swap working copy to B while _hash_verified_file_bound has opened A
    from core.library import store as store_mod

    orig_open_verified = store_mod.open_verified_regular_file
    swapped_copy = {"done": False}

    def _swap_copy_after_open(path: Path, **kwargs):
        fd, st = orig_open_verified(path, **kwargs)
        if Path(path) == copy_path and not swapped_copy["done"]:
            swapped_copy["done"] = True
            repl = temp_dir / "copy_swap.tmp"
            repl.write_bytes(bytes_b)
            os.replace(repl, copy_path)
        return fd, st

    monkeypatch.setattr(store_mod, "open_verified_regular_file", _swap_copy_after_open)
    with pytest.raises(LibraryObjectConflictError):
        store.verify_slicer_working_copy(delivery.asset_id, copy_path)
    assert swapped_copy["done"] is True


def test_r5_p0_3_lease_release_never_deletes_concurrent_replacement_b(
    tmp_path: Path,
) -> None:
    """P0-3: Swapping A -> A.keep and creating B at lease.data right at os.rename must preserve BOTH A.keep and B."""
    if os.name == "nt":
        pytest.skip("POSIX dir_fd atomic rename test")

    registry = FileRegistry()
    lease_path = tmp_path / "lease.data"
    keep_path = tmp_path / "A.keep"
    lease_path.write_bytes(b"original-A")
    key_a = registry._path_key(str(lease_path))

    swapped = {"done": False}

    def _audit(event: str, args: tuple) -> None:
        if event == "os.rename" and not swapped["done"]:
            src_arg = str(args[0]) if args else ""
            if src_arg == "lease.data":
                swapped["done"] = True
                os.rename(lease_path, keep_path)
                lease_path.write_bytes(b"replacement-B")

    sys.addaudithook(_audit)
    assert registry._delete_path_with_key(str(lease_path), key_a) is True
    assert swapped["done"] is True
    assert keep_path.read_bytes() == b"original-A"
    assert lease_path.read_bytes() == b"replacement-B"


def test_r5_p1_3_slicer_working_copy_retained_until_explicit_cleanup(
    tmp_path: Path,
) -> None:
    """P1-3: Unknown-state slicer_working_copy has no silent TTL auto-delete; retained by clear_all/cleanup_expired until explicit cleanup."""
    from api.routers.slicer import register_slicer_working_copy

    registry = FileRegistry()
    copy_file = tmp_path / "slicer_work.3mf"
    copy_file.write_bytes(_make_3mf_bytes("slicer-copy"))
    register_slicer_working_copy(registry, str(copy_file), session_prefix="slicer-launch")

    # No silent 3600s TTL expiration
    entries = list(registry._registry.values())
    assert len(entries) == 1
    assert entries[0]["purpose"] == "slicer_working_copy"
    assert entries[0]["expires_at"] is None

    assert registry.cleanup_expired() == 0
    assert registry.clear_all() == 0
    assert copy_file.is_file()

    # Explicit cleanup removes unleased working copy
    assert registry.cleanup_slicer_working_copies() == 1
    assert not copy_file.exists()


def test_r5_p1_4_and_p1_7_cached_store_live_checks_version_disabled_and_corruption_zero_500s(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-4 & P1-7: Mutating min_reader_version=99, enabled=false, schemaVersion=false/'oops' AFTER caching must return 409/503 (zero 200/500)."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import api.dependencies as deps
    from api.routers.library import router as library_router

    out_dir = tmp_path / "out"
    temp_dir = tmp_path / "temp"
    lib_root = tmp_path / "lib" / "v1"
    out_dir.mkdir()
    temp_dir.mkdir()

    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setattr(deps, "_library_store_cache", None)
    monkeypatch.setattr("api.routers.slicer.OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr("api.routers.slicer.TEMP_DIR", str(temp_dir))
    monkeypatch.setattr("api.routers.library.TEMP_DIR", str(temp_dir))

    registry = FileRegistry()
    app = FastAPI()
    app.include_router(library_router)
    app.dependency_overrides[deps.get_file_registry] = lambda: registry
    client = TestClient(app)
    headers = {"Origin": "http://127.0.0.1:4174"}

    # Warm the cache & archive one 3MF asset
    src_3mf = out_dir / "cached.3mf"
    src_3mf.write_bytes(_make_3mf_bytes("cached"))
    assert client.get("/api/library/status", headers=headers).status_code == 200
    r_arch = client.post(
        "/api/library/deliveries/archive",
        json={"file_path": str(src_3mf)},
        headers=headers,
    )
    assert r_arch.status_code == 200
    asset_id = r_arch.json()["delivery"]["asset_id"]
    orig_meta = (lib_root / "library.json").read_text(encoding="utf-8")

    # 1) P1-4: min_reader_version=99 in SQLite -> status, works, with-ID reopen, without-ID reopen ALL 409!
    conn = sqlite3.connect(str(lib_root / "index.sqlite3"))
    conn.execute("UPDATE library_meta SET value = '99' WHERE key = 'min_reader_version'")
    conn.commit()
    conn.close()
    assert client.get("/api/library/status", headers=headers).status_code == 409
    assert client.get("/api/library/works", headers=headers).status_code == 409
    assert client.post(
        "/api/library/slicer/reopen",
        json={"asset_id": asset_id, "slicer_id": "bambu_studio", "op_id": str(uuid.uuid4())},
        headers=headers,
    ).status_code == 409
    assert client.post(
        "/api/library/slicer/reopen",
        json={"asset_id": asset_id, "slicer_id": "bambu_studio"},
        headers=headers,
    ).status_code == 409

    # Restore min_reader_version=1
    conn = sqlite3.connect(str(lib_root / "index.sqlite3"))
    conn.execute("UPDATE library_meta SET value = '1' WHERE key = 'min_reader_version'")
    conn.commit()
    conn.close()

    # 2) P1-7: enabled=false in library.json AFTER cache -> status, archive, reconcile ALL 503 library_disabled!
    meta_disabled = json.loads(orig_meta)
    meta_disabled["enabled"] = False
    (lib_root / "library.json").write_text(json.dumps(meta_disabled), encoding="utf-8")
    for resp in (
        client.get("/api/library/status", headers=headers),
        client.post("/api/library/deliveries/archive", json={"file_path": str(src_3mf)}, headers=headers),
        client.post("/api/library/reconcile", headers=headers),
    ):
        assert resp.status_code == 503
        assert resp.json()["detail"]["code"] == "library_disabled"

    # 3) P1-7: schemaVersion=false and schemaVersion="oops" AFTER cache -> ALL 503 library_corrupted (zero 200/500)!
    for bad_ver in (False, "oops"):
        bad_meta = json.loads(orig_meta)
        bad_meta["schemaVersion"] = bad_ver
        (lib_root / "library.json").write_text(json.dumps(bad_meta), encoding="utf-8")
        for resp in (
            client.get("/api/library/status", headers=headers),
            client.post("/api/library/deliveries/archive", json={"file_path": str(src_3mf)}, headers=headers),
            client.post("/api/library/reconcile", headers=headers),
        ):
            assert resp.status_code == 503
            assert resp.json()["detail"]["code"] == "library_corrupted"


def test_r5_p1_8_large_sparse_file_over_512mib_indexes_and_reconciles_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-8: A 512 MiB + 1 byte sparse file with expected_sha256 must stream-verify via HTTP index-external AND reconcile."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import api.dependencies as deps
    from api.routers.library import router as library_router

    out_dir = tmp_path / "out"
    temp_dir = tmp_path / "temp"
    lib_root = tmp_path / "lib" / "v1"
    out_dir.mkdir()
    temp_dir.mkdir()

    sparse_size = 512 * 1024 * 1024 + 1
    sparse_file = tmp_path / "huge_model.bin"
    with open(sparse_file, "wb") as fh:
        fh.truncate(sparse_size)

    # Stream-compute SHA-256 of the 512 MiB + 1 zero-filled sparse file
    hasher = hashlib.sha256()
    with open(sparse_file, "rb") as fh:
        while True:
            chunk = fh.read(4 * 1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    expected_sha = hasher.hexdigest()

    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(out_dir, temp_dir))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r5-large-tok")

    app = FastAPI()
    app.include_router(library_router)
    app.dependency_overrides[deps.get_library_store] = lambda: store
    app.dependency_overrides[deps.get_file_registry] = lambda: FileRegistry()
    client = TestClient(app)

    op_http = str(uuid.uuid4())
    res = client.post(
        "/api/library/deliveries/index-external",
        json={
            "external_path": str(sparse_file),
            "via": "electron_download",
            "op_id": op_http,
            "expected_sha256": expected_sha,
            "title": "huge_model",
        },
        headers={
            "Origin": "http://127.0.0.1:4174",
            "X-Lumina-Library-Token": "r5-large-tok",
        },
    )
    assert res.status_code == 200
    assert res.json()["delivery"]["sha256"] == expected_sha
    assert res.json()["delivery"]["bytes"] == sparse_size

    # Also verify offline pending record reconciles cleanly without unrecoverable_pending!
    op_rec = str(uuid.uuid4())
    (store.pending_dir / f"{op_rec}.json").write_text(
        json.dumps(
            {
                "protocol": 1,
                "opId": op_rec,
                "ownership": "external",
                "via": "electron_download",
                "sourcePath": str(sparse_file),
                "expectedSha256": expected_sha,
                "title": "huge_model_rec",
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )
    rec_stats = store.reconcile_pending()
    assert rec_stats["reconciled_deliveries"] == 1
    assert rec_stats["unrecoverable_pending"] == 0
    rec_delivery = store.get_delivery(op_rec)
    assert rec_delivery is not None
    assert rec_delivery.sha256 == expected_sha
    assert rec_delivery.bytes == sparse_size


def test_r6_p0_2_active_retry_reuses_sole_intact_staging_a_even_if_source_overwritten(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P0-2A: Active retry on a digest-less pending crash site must reuse verified staging A directly,
    never deleting sole intact staging A and re-reading source if source is overwritten to B."""
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache")

    src_a = tmp_path / "model.3mf"
    bytes_a = _make_3mf_bytes("A" * 512)
    bytes_b = _make_3mf_bytes("B" * 512)
    assert len(bytes_a) == len(bytes_b)
    src_a.write_bytes(bytes_a)
    orig_st = src_a.stat()
    sha_a = hashlib.sha256(bytes_a).hexdigest()

    op_id = str(uuid.uuid4())
    # Simulate crash right after staging A was written and before second pending JSON (with expectedSha256) was written
    (store.staging_dir / f"{op_id}.tmp").write_bytes(bytes_a)
    (store.pending_dir / f"{op_id}.json").write_text(
        json.dumps(
            {
                "protocol": 1,
                "opId": op_id,
                "ownership": "managed",
                "via": "archive",
                "sourcePath": str(src_a),
                "sourceName": "model.3mf",
                "sourceFileId": f"{orig_st.st_dev}:{orig_st.st_ino}",
                "sourceSize": orig_st.st_size,
                "sourceMtimeNs": orig_st.st_mtime_ns,
                "format": "3mf",
                "ext": ".3mf",
                "kind": "model",
                "title": "model",
                "mode": "flat",
                "workId": str(uuid.uuid4()),
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )

    # Intercept _write_pending_record (called when persisting frozen expectedSha256) to overwrite source with B
    # and restore original mtime_ns; active retry MUST still publish A from reused staging_tmp!
    orig_write_pending = store._write_pending_record
    tampered = {"done": False}

    def _tamper_source_during_retry(rec_op_id: str, payload: dict[str, object]) -> None:
        orig_write_pending(rec_op_id, payload)
        if not tampered["done"]:
            tampered["done"] = True
            with open(src_a, "r+b") as fh:
                fh.seek(0)
                fh.write(bytes_b)
                fh.flush()
            os.utime(src_a, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))

    monkeypatch.setattr(store, "_write_pending_record", _tamper_source_during_retry)

    res = store.record_managed_delivery(src_a, via="archive", op_id=op_id)
    assert res.sha256 == sha_a
    obj_path = store.root / f"objects/{sha_a[:2]}/{sha_a}.3mf"
    assert obj_path.read_bytes() == bytes_a


def test_r6_p0_2_stale_reservation_refuses_ready_when_disk_object_swapped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P0-2B: Stale reservation recovery must bind verified_st inside the write lock and refuse
    to mark object ready if the canonical file on disk is swapped between verification and commit."""
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache")

    bytes_a = _make_3mf_bytes("A" * 512)
    bytes_b = _make_3mf_bytes("B" * 512)
    sha_a = hashlib.sha256(bytes_a).hexdigest()
    relpath = f"objects/{sha_a[:2]}/{sha_a}.3mf"
    obj_path = store.root / relpath
    obj_path.parent.mkdir(parents=True, exist_ok=True)
    obj_path.write_bytes(bytes_a)

    dead_owner = str(uuid.uuid4())
    conn = store._connect()
    try:
        conn.execute(
            """
            INSERT INTO object(sha256, relpath, bytes, state, owner_op_id, created_at, updated_at)
            VALUES (?, ?, ?, 'publishing', ?, '2026-12-19T00:00:00Z', '2026-12-19T00:00:00Z')
            """,
            (sha_a, relpath, len(bytes_a), dead_owner),
        )
        conn.commit()
    finally:
        conn.close()

    orig_verify = store._verify_existing_object_on_disk

    def _swap_after_verify(rp: str, sha: str, exp_bytes: int | None):
        ok, st = orig_verify(rp, sha, exp_bytes)
        # Atomically replace canonical object A with B (new inode) right after verification!
        replacement = obj_path.parent / "swap_b.tmp"
        replacement.write_bytes(bytes_b)
        os.replace(replacement, obj_path)
        return ok, st

    monkeypatch.setattr(store, "_verify_existing_object_on_disk", _swap_after_verify)

    stats = store.reconcile_pending()
    assert stats["cleared_stale_reservations"] == 0

    conn = store._connect()
    try:
        row = conn.execute("SELECT state FROM object WHERE sha256 = ?", (sha_a,)).fetchone()
        assert row is not None
        assert row["state"] == "publishing"
    finally:
        conn.close()


def test_r6_p0_3_file_registry_private_0700_trash_and_poisoned_trash_guard(tmp_path: Path) -> None:
    """P0-3: FileRegistry isolates deferred unlinks in a same-volume 0700 .lumina-registry-trash/
    subdirectory and refuses blind unlink when .lumina-registry-trash is poisoned/symlinked."""
    reg = FileRegistry()
    target = tmp_path / "lease_a.3mf"
    target.write_bytes(b"PAYLOAD_A")
    fid = reg.register_path(session_id="s1", path=str(target), filename="lease_a.3mf")
    assert reg.clear_all() == 1
    assert not target.exists()
    trash_dir = tmp_path / ".lumina-registry-trash"
    assert trash_dir.is_dir()
    assert (trash_dir.stat().st_mode & 0o777) == 0o700

    # Poison .lumina-registry-trash by replacing it with a symlink -> must NOT blind-unlink target_b!
    import shutil
    shutil.rmtree(trash_dir)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, trash_dir)

    target_b = tmp_path / "lease_b.3mf"
    target_b.write_bytes(b"PAYLOAD_B")
    reg.register_path(session_id="s2", path=str(target_b), filename="lease_b.3mf")
    assert reg._delete_path_with_key(str(target_b), reg._path_key(str(target_b))) is False
    assert target_b.exists()
    assert target_b.read_bytes() == b"PAYLOAD_B"


def test_r6_p1_3_slicer_working_copy_survives_cross_restart_cache_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-3: Slicer working copies are stored in output/slicer_working_copies/ so ordinary
    perform_cache_cleanup after a process restart (fresh memory FileRegistry) never deletes them."""
    import api.routers.slicer as slicer_router
    from api.routers.system import perform_cache_cleanup
    from api.session_store import SessionStore

    output_dir = tmp_path / "output"
    temp_dir = output_dir / "temp"
    working_dir = output_dir / "slicer_working_copies"
    temp_dir.mkdir(parents=True)
    working_dir.mkdir(parents=True)

    monkeypatch.setattr(slicer_router, "TEMP_DIR", str(temp_dir))
    monkeypatch.setattr(slicer_router, "SLICER_WORKING_COPY_DIR", str(working_dir))

    src_3mf = tmp_path / "model.3mf"
    src_3mf.write_bytes(_make_3mf_bytes("COPY-TEST"))

    # Process 1 creates and registers a slicer working copy
    reg_proc1 = FileRegistry()
    copy_path = Path(slicer_router._create_launch_copy(str(src_3mf), reg_proc1, display_name="demo"))
    assert copy_path.exists()
    assert copy_path.parent == working_dir

    # Ordinary temp file in output/temp SHOULD still be cleaned
    stale_temp = temp_dir / "stale.tmp"
    stale_temp.write_bytes(b"stale")

    # Process 2 starts fresh with an empty in-memory FileRegistry and runs ordinary cache cleanup
    reg_proc2 = FileRegistry()
    sess_proc2 = SessionStore()
    result = perform_cache_cleanup(reg_proc2, sess_proc2, str(output_dir))
    assert result.output_files_cleaned == 1
    assert not stale_temp.exists()
    assert copy_path.exists(), "slicer_working_copy must survive cross-restart cache cleanup!"


def test_r6_p1_4_p1_7_sqlite_metadata_corrupted_503_and_version_409_code_across_all_8_routes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-4/P1-7: Live SQLite metadata corruption ('oops', library_id mismatch) returns 503
    library_corrupted (zero 500s / zero stale 200s); min_reader_version=99 & min_writer_version=99
    return structured 409 with explicit 'code' across all 8 bridge endpoints."""
    import sqlite3
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import api.dependencies as deps
    import api.routers.library as library_router_mod
    import api.routers.slicer as slicer_router_mod
    from core.slicer import DetectedSlicer

    lib_root = tmp_path / "lib" / "v1"
    temp_dir = tmp_path / "temp"
    temp_dir.mkdir()
    src_3mf = tmp_path / "model.3mf"
    src_3mf.write_bytes(_make_3mf_bytes("MATRIX-3MF"))
    ext_file = tmp_path / "ext.3mf"
    ext_file.write_bytes(_make_3mf_bytes("EXT-3MF"))

    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r6-matrix-tok")
    monkeypatch.setattr(deps, "_library_store_cache", None)
    monkeypatch.setattr(slicer_router_mod, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(slicer_router_mod, "TEMP_DIR", str(temp_dir))
    monkeypatch.setattr(library_router_mod, "TEMP_DIR", str(temp_dir))
    monkeypatch.setattr(
        slicer_router_mod,
        "detect_installed_slicers",
        lambda: [DetectedSlicer(id="bambu_studio", display_name="Bambu", exe_path="/bin/true")],
    )
    monkeypatch.setattr(
        library_router_mod,
        "resolve_available_slicers",
        lambda _id, _p: ([DetectedSlicer(id="bambu_studio", display_name="Bambu", exe_path="/bin/true")], True),
    )
    monkeypatch.setattr(slicer_router_mod, "launch_slicer", lambda *a, **kw: (True, "ok"))
    monkeypatch.setattr(library_router_mod, "launch_slicer", lambda *a, **kw: (True, "ok"))

    app = FastAPI()
    app.include_router(library_router_mod.router)
    app.include_router(slicer_router_mod.router)
    reg = FileRegistry()
    app.dependency_overrides[deps.get_file_registry] = lambda: reg
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:4174", "X-Lumina-Library-Token": "r6-matrix-tok"}

    # Warm cache and archive one valid 3MF
    assert client.get("/api/library/status", headers=headers).status_code == 200
    arch = client.post("/api/library/deliveries/archive", json={"file_path": str(src_3mf)}, headers=headers)
    assert arch.status_code == 200
    asset_id = arch.json()["delivery"]["asset_id"]

    db_path = lib_root / "index.sqlite3"

    def _set_meta(key: str, value: str) -> None:
        c = sqlite3.connect(str(db_path))
        try:
            c.execute("UPDATE library_meta SET value = ? WHERE key = ?", (value, key))
            c.commit()
        finally:
            c.close()

    def _get_meta(key: str) -> str:
        c = sqlite3.connect(str(db_path))
        try:
            return str(c.execute("SELECT value FROM library_meta WHERE key = ?", (key,)).fetchone()[0])
        finally:
            c.close()

    def _extract_code(resp) -> str | None:
        body = resp.json()
        if isinstance(body, dict):
            if "code" in body:
                return body["code"]
            detail = body.get("detail")
            if isinstance(detail, dict):
                return detail.get("code")
        return None

    def _call_all_8():
        return {
            "status": client.get("/api/library/status", headers=headers),
            "works": client.get("/api/library/works", headers=headers),
            "reopen_with_id": client.post(
                "/api/library/slicer/reopen",
                json={"asset_id": asset_id, "slicer_id": "bambu_studio", "op_id": str(uuid.uuid4())},
                headers=headers,
            ),
            "reopen_no_id": client.post(
                "/api/library/slicer/reopen",
                json={"asset_id": asset_id, "slicer_id": "bambu_studio"},
                headers=headers,
            ),
            "archive": client.post(
                "/api/library/deliveries/archive",
                json={"file_path": str(src_3mf), "op_id": str(uuid.uuid4())},
                headers=headers,
            ),
            "reconcile": client.post("/api/library/reconcile", headers=headers),
            "index_external": client.post(
                "/api/library/deliveries/index-external",
                json={"external_path": str(ext_file), "via": "native_save", "op_id": str(uuid.uuid4())},
                headers=headers,
            ),
            "slicer_launch": client.post(
                "/api/slicer/launch",
                json={"slicer_id": "bambu_studio", "file_path": str(src_3mf), "op_id": str(uuid.uuid4())},
                headers=headers,
            ),
        }

    orig_lib_id = _get_meta("library_id")

    # 1) SQLite min_reader_version="oops" -> ALL 8 return 503 library_corrupted (zero 500s!)
    _set_meta("min_reader_version", "oops")
    try:
        for name, resp in _call_all_8().items():
            assert resp.status_code == 503, f"{name} returned {resp.status_code}"
            assert _extract_code(resp) == "library_corrupted", f"{name} missing code"
    finally:
        _set_meta("min_reader_version", "1")

    # 2) SQLite min_writer_version="oops" -> ALL 8 return 503 library_corrupted (zero 500s!)
    _set_meta("min_writer_version", "oops")
    try:
        for name, resp in _call_all_8().items():
            assert resp.status_code == 503, f"{name} returned {resp.status_code}"
            assert _extract_code(resp) == "library_corrupted", f"{name} missing code"
    finally:
        _set_meta("min_writer_version", "1")

    # 3) SQLite schema_version="oops" -> status & reconcile return 503 library_corrupted (never 200!)
    _set_meta("schema_version", "oops")
    try:
        for ep in ("/api/library/status",):
            r = client.get(ep, headers=headers)
            assert r.status_code == 503 and _extract_code(r) == "library_corrupted"
        r_rec = client.post("/api/library/reconcile", headers=headers)
        assert r_rec.status_code == 503 and _extract_code(r_rec) == "library_corrupted"
    finally:
        _set_meta("schema_version", "1")

    # 4) SQLite library_id changed after cache -> status & reconcile return 503 library_corrupted (never 200!)
    _set_meta("library_id", str(uuid.uuid4()))
    try:
        r_st = client.get("/api/library/status", headers=headers)
        assert r_st.status_code == 503 and _extract_code(r_st) == "library_corrupted"
        r_rec = client.post("/api/library/reconcile", headers=headers)
        assert r_rec.status_code == 503 and _extract_code(r_rec) == "library_corrupted"
    finally:
        _set_meta("library_id", orig_lib_id)

    # 5) SQLite min_reader_version=99 -> ALL 8 return 409 with code="library_version_incompatible"
    _set_meta("min_reader_version", "99")
    try:
        for name, resp in _call_all_8().items():
            assert resp.status_code == 409, f"{name} returned {resp.status_code}"
            assert _extract_code(resp) == "library_version_incompatible", f"{name} missing code"
    finally:
        _set_meta("min_reader_version", "1")

    # 6) SQLite min_writer_version=99 -> write routes return 409 with explicit code
    _set_meta("min_writer_version", "99")
    try:
        res_map = _call_all_8()
        for write_name in ("reopen_with_id", "archive", "reconcile", "index_external", "slicer_launch"):
            assert res_map[write_name].status_code == 409, f"{write_name} returned {res_map[write_name].status_code}"
            assert _extract_code(res_map[write_name]) == "library_version_incompatible", f"{write_name} missing code"
    finally:
        _set_meta("min_writer_version", "1")


def test_r6_p1_8_external_pending_source_identity_catches_first_byte_tampering(tmp_path: Path) -> None:
    """P1-8: When urgent quit persisted an external pending record without full expectedSha256,
    reconcile verifies sourceIdentity (including headSha256) and quarantines if first byte changed."""
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache")

    ext_file = tmp_path / "download.3mf"
    orig_bytes = _make_3mf_bytes("ORIGINAL-CONTENT")
    ext_file.write_bytes(orig_bytes)
    st = ext_file.stat()
    head_sha = hashlib.sha256(orig_bytes).hexdigest()

    op_id = str(uuid.uuid4())
    (store.pending_dir / f"{op_id}.json").write_text(
        json.dumps(
            {
                "protocol": 1,
                "opId": op_id,
                "ownership": "external",
                "via": "electron_download",
                "sourcePath": str(ext_file),
                "expectedSha256": None,
                "sourceIdentity": {
                    "size": st.st_size,
                    "mtimeNs": str(st.st_mtime_ns),
                    "ino": str(st.st_ino),
                    "dev": str(st.st_dev),
                    "headSha256": head_sha,
                    "headSampleBytes": len(orig_bytes),
                },
                "title": "download",
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )

    # Tamper first byte in-place AND restore original mtime_ns!
    with open(ext_file, "r+b") as fh:
        fh.seek(0)
        fh.write(bytes([orig_bytes[0] ^ 0xFF]))
        fh.flush()
    os.utime(ext_file, ns=(st.st_atime_ns, st.st_mtime_ns))

    stats = store.reconcile_pending()
    assert stats["reconciled_deliveries"] == 0
    assert stats["unrecoverable_pending"] == 1
    assert store.get_delivery(op_id) is None


def test_r7_p0_2_active_retry_missing_staging_never_overwrites_frozen_digest_a_with_equal_length_b(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R7 P0-2: Equal-length 642-byte ZIP A->B swap during missing-staging active retry must
    never overwrite frozen expectedSha256 A or commit B."""
    import core.library.store as store_mod

    lib_root = tmp_path / "lib" / "v1"
    out_dir = tmp_path / "output"
    out_dir.mkdir(parents=True)
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache", forbidden_roots=(out_dir,))

    def _make_fixed_zip(fill_char: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            info = zipfile.ZipInfo("3D/3dmodel.model", date_time=(2026, 1, 1, 0, 0, 0))
            zf.writestr(info, fill_char * 512)
        return buf.getvalue()

    bytes_a = _make_fixed_zip("A")
    bytes_b = _make_fixed_zip("B")
    assert len(bytes_a) == len(bytes_b)
    sha_a = hashlib.sha256(bytes_a).hexdigest()
    sha_b = hashlib.sha256(bytes_b).hexdigest()
    assert sha_a != sha_b

    src_path = out_dir / "model.3mf"
    src_path.write_bytes(bytes_a)
    st_a = src_path.stat()
    op_id = str(uuid.uuid4())
    work_id = str(uuid.uuid4())

    # Simulate crashed managed delivery where second-phase pending JSON already froze A's digest & bytes,
    # and staging/<op_id>.tmp is missing.
    pending_path = store.pending_dir / f"{op_id}.json"
    pending_path.write_text(
        json.dumps(
            {
                "protocol": 1,
                "opId": op_id,
                "ownership": "managed",
                "via": "slicer_launch",
                "sourcePath": str(src_path),
                "sourceName": "model.3mf",
                "sourceFileId": f"{st_a.st_dev}:{st_a.st_ino}",
                "sourceSize": len(bytes_a),
                "sourceMtimeNs": st_a.st_mtime_ns,
                "expectedSha256": sha_a,
                "bytes": len(bytes_a),
                "format": "3mf",
                "ext": "3mf",
                "kind": "model",
                "title": "model",
                "mode": "flat",
                "workId": work_id,
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )

    # Intercept right before _stream_copy_fd_and_hash to mutate src_path in-place from A to equal-length B
    # and restore exact mtime_ns (exact R6 Astra reproduction!).
    orig_stream_copy = store_mod._stream_copy_fd_and_hash
    swapped = {"done": False}

    def _swap_before_copy(src_fd: int, dest_dir: Path, dest_name: str, **kwargs: Any):
        if not swapped["done"]:
            swapped["done"] = True
            with open(src_path, "r+b") as fh:
                fh.seek(0)
                fh.write(bytes_b)
                fh.flush()
            os.utime(src_path, ns=(st_a.st_atime_ns, st_a.st_mtime_ns))
        return orig_stream_copy(src_fd, dest_dir, dest_name, **kwargs)

    monkeypatch.setattr(store_mod, "_stream_copy_fd_and_hash", _swap_before_copy)

    with pytest.raises(LibraryObjectConflictError):
        store.record_managed_delivery(
            src_path,
            via="slicer_launch",
            op_id=op_id,
            work_id=work_id,
            title="model",
            mode="flat",
        )

    assert swapped["done"] is True
    assert store.get_delivery(op_id) is None
    assert store.list_works()["items"] == []
    # Original pending JSON MUST still preserve frozen A digest (never overwritten with B!)
    preserved = json.loads(pending_path.read_text(encoding="utf-8"))
    assert preserved["expectedSha256"] == sha_a
    assert preserved["bytes"] == len(bytes_a)
    # Candidate temp file must be cleaned up
    assert list(store.staging_dir.glob(".stage-*.tmp")) == []


def test_r7_p1_1_reconcile_skips_active_stage_and_recover_candidates_under_lock(tmp_path: Path) -> None:
    """R7 P1-1: reconcile_pending must recognize .stage-<opId>.* and .recover-<opId>.*
    and never delete them while the owning opId holds its cross-process op lock."""
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache")

    op_stage = str(uuid.uuid4())
    op_recover = str(uuid.uuid4())
    stage_candidate = store.staging_dir / f".stage-{op_stage}.deadbeef.tmp"
    recover_candidate = store.staging_dir / f".recover-{op_recover}.cafebabe.tmp"
    stray_unknown = store.staging_dir / "stray-not-uuid.tmp"

    stage_candidate.write_bytes(b"active-stage-payload")
    recover_candidate.write_bytes(b"active-recover-payload")
    stray_unknown.write_bytes(b"stray-garbage")

    with store._claim_op(op_stage, blocking=True) as c1, store._claim_op(op_recover, blocking=True) as c2:
        assert c1 and c2
        stats = store.reconcile_pending(include_housekeeping=True)
        # Only the truly unowned stray temp file may be removed; locked candidates MUST survive!
        assert stage_candidate.is_file()
        assert recover_candidate.is_file()
        assert not stray_unknown.exists()
        assert stats["cleaned_temp_files"] == 1

    # Once locks are released (simulating dead writer with no pending/reservation), housekeeping cleans them
    stats_after = store.reconcile_pending(include_housekeeping=True)
    assert not stage_candidate.exists()
    assert not recover_candidate.exists()
    assert stats_after["cleaned_temp_files"] == 2


def test_r7_p1_3_metadata_hardening_cold_start_consistency_and_409_conflict_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R7 P1-3: Superscript '²', 4500-digit version, wrong protocol, deleted SQLite meta rows /
    user_version 0 or -1 all return 503 library_corrupted (never 500 or 200); cold start matches
    cached store for min_writer_version=99; all 409 conflict responses carry code='library_object_conflict'."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import api.dependencies as deps
    import api.routers.library as lib_router
    import api.routers.slicer as slicer_router
    from api.file_registry import FileRegistry

    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    out_dir = tmp_path / "output"
    out_dir.mkdir(parents=True)
    src = out_dir / "part.3mf"
    src.write_bytes(_make_3mf_bytes("PART-R7"))
    ext_file = tmp_path / "ext.3mf"
    ext_file.write_bytes(_make_3mf_bytes("EXT-R7"))

    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r7-test-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    headers = {"Origin": "http://127.0.0.1:4174", "X-Lumina-Library-Token": "r7-test-token"}
    monkeypatch.setattr(deps, "_library_store_cache", None)
    monkeypatch.setattr(slicer_router, "OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr(slicer_router, "TEMP_DIR", str(out_dir))
    monkeypatch.setattr(lib_router, "TEMP_DIR", str(out_dir))
    monkeypatch.setattr(lib_router, "resolve_available_slicers", lambda sid, sp: ([{"id": sid, "exe_path": "/bin/true"}], True))
    monkeypatch.setattr(lib_router, "launch_slicer", lambda sid, p, s: (True, "ok"))
    monkeypatch.setattr(slicer_router, "resolve_available_slicers", lambda sid, sp: ([{"id": sid, "exe_path": "/bin/true"}], True))
    monkeypatch.setattr(slicer_router, "launch_slicer", lambda sid, p, s: (True, "ok"))

    app = FastAPI()
    app.include_router(lib_router.router)
    app.include_router(slicer_router.router)
    registry = FileRegistry()
    fid = registry.register_path("sess-r7", str(src), filename="part.3mf")
    app.dependency_overrides[deps.get_file_registry] = lambda: registry
    client = TestClient(app, raise_server_exceptions=False)

    # Bootstrap & archive valid 3MF
    store = deps.get_library_store()
    assert store is not None
    archived = store.record_managed_delivery(src, via="archive", title="part")
    asset_id = archived.asset_id

    def _extract_code(resp: Any) -> str | None:
        body = resp.json()
        if isinstance(body, dict):
            if isinstance(body.get("code"), str):
                return body["code"]
            if isinstance(body.get("detail"), dict) and isinstance(body["detail"].get("code"), str):
                return body["detail"]["code"]
        return None

    def _call_all_8() -> dict[str, Any]:
        return {
            "status": client.get("/api/library/status"),
            "works": client.get("/api/library/works"),
            "reopen_with_id": client.post(
                "/api/library/slicer/reopen",
                json={"asset_id": asset_id, "slicer_id": "bambu_studio", "op_id": str(uuid.uuid4())},
            ),
            "reopen_no_id": client.post(
                "/api/library/slicer/reopen",
                json={"asset_id": asset_id, "slicer_id": "bambu_studio"},
            ),
            "archive": client.post(
                "/api/library/deliveries/archive",
                json={"download_url": f"/api/files/{fid}", "op_id": str(uuid.uuid4())},
            ),
            "reconcile": client.post("/api/library/reconcile"),
            "index_external": client.post(
                "/api/library/deliveries/index-external",
                headers=headers,
                json={"external_path": str(ext_file), "via": "native_save", "op_id": str(uuid.uuid4())},
            ),
            "slicer_launch": client.post(
                "/api/slicer/launch",
                json={"slicer_id": "bambu_studio", "download_url": f"/api/files/{fid}", "op_id": str(uuid.uuid4())},
            ),
        }

    def _sql(sql_stmt: str, params: tuple[Any, ...] = ()) -> None:
        conn = sqlite3.connect(str(store.db_path))
        try:
            conn.execute(sql_stmt, params)
            conn.commit()
        finally:
            conn.close()

    orig_meta_json = store.meta_path.read_text(encoding="utf-8")
    orig_lib_id = store.library_id

    # 1) SQLite schema_version = '²' (superscript 2) -> ALL 8 return 503 library_corrupted (never 500!)
    _sql("UPDATE library_meta SET value = ? WHERE key = 'schema_version'", ("²",))
    try:
        for name, resp in _call_all_8().items():
            assert resp.status_code == 503, f"superscript {name} returned {resp.status_code}"
            assert _extract_code(resp) == "library_corrupted"
    finally:
        _sql("UPDATE library_meta SET value = '1' WHERE key = 'schema_version'")

    # 2) SQLite min_reader_version = 4500 digits -> ALL 8 return 503 library_corrupted (never 500!)
    _sql("UPDATE library_meta SET value = ? WHERE key = 'min_reader_version'", ("9" * 4500,))
    try:
        for name, resp in _call_all_8().items():
            assert resp.status_code == 503, f"4500-digit {name} returned {resp.status_code}"
            assert _extract_code(resp) == "library_corrupted"
    finally:
        _sql("UPDATE library_meta SET value = '1' WHERE key = 'min_reader_version'")

    # 3) library.json protocol = 'wrong' -> ALL 8 return 503 library_corrupted
    bad_proto = json.loads(orig_meta_json)
    bad_proto["protocol"] = "wrong"
    store.meta_path.write_text(json.dumps(bad_proto), encoding="utf-8")
    try:
        for name, resp in _call_all_8().items():
            assert resp.status_code == 503, f"wrong protocol {name} returned {resp.status_code}"
            assert _extract_code(resp) == "library_corrupted"
    finally:
        store.meta_path.write_text(orig_meta_json, encoding="utf-8")

    # 4) Cached store after deleting library_id or min_reader_version row or user_version=0/-1 -> ALL 8 return 503
    _sql("DELETE FROM library_meta WHERE key = 'library_id'")
    try:
        for name, resp in _call_all_8().items():
            assert resp.status_code == 503, f"deleted library_id {name} returned {resp.status_code}"
            assert _extract_code(resp) == "library_corrupted"
    finally:
        _sql("INSERT OR REPLACE INTO library_meta(key, value) VALUES ('library_id', ?)", (orig_lib_id,))

    _sql("PRAGMA user_version = 0;")
    try:
        for name, resp in _call_all_8().items():
            assert resp.status_code == 503, f"user_version=0 {name} returned {resp.status_code}"
            assert _extract_code(resp) == "library_corrupted"
    finally:
        _sql("PRAGMA user_version = 1;")

    # 5) Cold start with min_writer_version=99 matches cached store: reads=200, writes=409 library_version_incompatible
    _sql("UPDATE library_meta SET value = '99' WHERE key = 'min_writer_version'")
    monkeypatch.setattr(deps, "_library_store_cache", None)  # Force cold start!
    try:
        cold_map = _call_all_8()
        for read_name in ("status", "works", "reopen_no_id"):
            assert cold_map[read_name].status_code == 200, f"cold {read_name} returned {cold_map[read_name].status_code}"
        for write_name in ("reopen_with_id", "archive", "reconcile", "index_external", "slicer_launch"):
            assert cold_map[write_name].status_code == 409, f"cold {write_name} returned {cold_map[write_name].status_code}"
            assert _extract_code(cold_map[write_name]) == "library_version_incompatible"
    finally:
        _sql("UPDATE library_meta SET value = '1' WHERE key = 'min_writer_version'")
        monkeypatch.setattr(deps, "_library_store_cache", None)

    # 6) 409 responses on dispatching duplicate opId & final hash tamper carry code='library_object_conflict'
    op_reopen = str(uuid.uuid4())
    r_ok1 = client.post(
        "/api/library/slicer/reopen",
        json={"asset_id": asset_id, "slicer_id": "bambu_studio", "op_id": op_reopen},
    )
    assert r_ok1.status_code == 200
    _sql("UPDATE delivery SET dispatch_state = 'dispatching' WHERE op_id = ?", (op_reopen,))
    r_dup_reopen = client.post(
        "/api/library/slicer/reopen",
        json={"asset_id": asset_id, "slicer_id": "bambu_studio", "op_id": op_reopen},
    )
    assert r_dup_reopen.status_code == 409
    assert _extract_code(r_dup_reopen) == "library_object_conflict"

    op_launch = str(uuid.uuid4())
    r_ok2 = client.post(
        "/api/slicer/launch",
        json={"slicer_id": "bambu_studio", "download_url": f"/api/files/{fid}", "op_id": op_launch},
    )
    assert r_ok2.status_code == 200
    _sql("UPDATE delivery SET dispatch_state = 'dispatching' WHERE op_id = ?", (op_launch,))
    r_dup_launch = client.post(
        "/api/slicer/launch",
        json={"slicer_id": "bambu_studio", "download_url": f"/api/files/{fid}", "op_id": op_launch},
    )
    assert r_dup_launch.status_code == 409
    assert _extract_code(r_dup_launch) == "library_object_conflict"

    # Final hash verification conflict before launch on both endpoints
    live_store = deps.get_library_store()
    assert live_store is not None
    monkeypatch.setattr(
        live_store,
        "verify_slicer_working_copy",
        lambda aid, cp: (_ for _ in ()).throw(LibraryObjectConflictError("tampered copy")),
    )
    r_tamper_reopen = client.post(
        "/api/library/slicer/reopen",
        json={"asset_id": asset_id, "slicer_id": "bambu_studio", "op_id": str(uuid.uuid4())},
    )
    assert r_tamper_reopen.status_code == 409
    assert _extract_code(r_tamper_reopen) == "library_object_conflict"

    r_tamper_launch = client.post(
        "/api/slicer/launch",
        json={"slicer_id": "bambu_studio", "download_url": f"/api/files/{fid}", "op_id": str(uuid.uuid4())},
    )
    assert r_tamper_launch.status_code == 409
    assert _extract_code(r_tamper_launch) == "library_object_conflict"


def test_r7_p1_5_digestless_external_single_fd_identity_blocks_retry_and_toctou(tmp_path: Path) -> None:
    """R7 P1-5: Digest-less external pending record verifies sourceIdentity on the exact same
    open fd used for registration, blocking both active same-opId retries and TOCTOU swaps."""
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache")

    ext_file = tmp_path / "urgent.3mf"
    orig_bytes = _make_3mf_bytes("ORIGINAL-URGENT")
    ext_file.write_bytes(orig_bytes)
    st = ext_file.stat()
    head_sha = hashlib.sha256(orig_bytes).hexdigest()

    op_id = str(uuid.uuid4())
    (store.pending_dir / f"{op_id}.json").write_text(
        json.dumps(
            {
                "protocol": 1,
                "opId": op_id,
                "ownership": "external",
                "via": "electron_download",
                "sourcePath": str(ext_file),
                "expectedSha256": None,
                "sourceIdentity": {
                    "size": st.st_size,
                    "mtimeNs": str(st.st_mtime_ns),
                    "ino": str(st.st_ino),
                    "dev": str(st.st_dev),
                    "headSha256": head_sha,
                    "headSampleBytes": len(orig_bytes),
                },
                "title": "urgent",
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )

    # Tamper first byte in-place AND restore original mtime_ns!
    with open(ext_file, "r+b") as fh:
        fh.seek(0)
        fh.write(bytes([orig_bytes[0] ^ 0xFF]))
        fh.flush()
    os.utime(ext_file, ns=(st.st_atime_ns, st.st_mtime_ns))

    # Active same-opId retry MUST reject with LibraryObjectConflictError (never register tampered B!)
    with pytest.raises(LibraryObjectConflictError):
        store.record_external_delivery(
            ext_file,
            via="electron_download",
            op_id=op_id,
            expected_sha256=None,
        )
    assert store.get_delivery(op_id) is None

    # Reconcile ALSO rejects on the single open fd and quarantines the pending record
    stats = store.reconcile_pending()
    assert stats["reconciled_deliveries"] == 0
    assert stats["unrecoverable_pending"] == 1
    assert store.get_delivery(op_id) is None


def test_r8_p1_1_secondary_crash_preserves_source_identity_on_large_sparse_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R8 P1-1(1): A secondary crash right after pending rewrite on a >256 MiB digest-less
    external file MUST preserve `sourceIdentity` verbatim so subsequent recovery/retry
    still rejects A->B mutation (even with restored mtime_ns)."""
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache")

    # Create a >256 MiB sparse file (268,435,631 bytes) with deterministic head bytes
    large_file = tmp_path / "sparse_large.3mf"
    target_size = 256 * 1024 * 1024 + 175
    head_bytes = b"PK\x03\x04" + b"A" * 65532
    with open(large_file, "wb") as fh:
        fh.write(head_bytes)
        fh.truncate(target_size)
    st = large_file.stat()
    head_sha = hashlib.sha256(head_bytes).hexdigest()

    op_id = str(uuid.uuid4())
    pending_file = store.pending_dir / f"{op_id}.json"
    pending_file.write_text(
        json.dumps(
            {
                "protocol": 1,
                "opId": op_id,
                "ownership": "external",
                "via": "electron_download",
                "sourcePath": str(large_file),
                "expectedSha256": None,
                "sourceIdentity": {
                    "size": st.st_size,
                    "mtimeNs": str(st.st_mtime_ns),
                    "ino": str(st.st_ino),
                    "dev": str(st.st_dev),
                    "headSha256": head_sha,
                    "headSampleBytes": len(head_bytes),
                },
                "title": "sparse-large",
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )

    # Simulate a crash right after _write_pending_record during reconcile_pending
    orig_write_pending = store._write_pending_record

    def _crash_after_rewrite(oid: str, payload: dict[str, Any]) -> Path:
        res = orig_write_pending(oid, payload)
        raise SystemExit(79)

    monkeypatch.setattr(store, "_write_pending_record", _crash_after_rewrite)
    with pytest.raises(SystemExit) as exc_info:
        store.reconcile_pending()
    assert exc_info.value.code == 79
    monkeypatch.undo()

    # Rewritten pending JSON MUST still carry the original sourceIdentity!
    rewritten = json.loads(pending_file.read_text(encoding="utf-8"))
    assert rewritten["expectedSha256"] is None
    assert isinstance(rewritten.get("sourceIdentity"), dict)
    assert rewritten["sourceIdentity"]["headSha256"] == head_sha

    # Now mutate first byte A -> B in-place and restore mtime_ns
    with open(large_file, "r+b") as fh:
        fh.seek(0)
        fh.write(b"B")
        fh.flush()
    os.utime(large_file, ns=(st.st_atime_ns, st.st_mtime_ns))

    # Active same-opId retry MUST reject with LibraryObjectConflictError
    with pytest.raises(LibraryObjectConflictError):
        store.record_external_delivery(
            large_file,
            via="electron_download",
            op_id=op_id,
            expected_sha256=None,
        )
    assert store.get_delivery(op_id) is None

    # Reconcile in a fresh store MUST quarantine and NEVER register B as completed
    store2 = LibraryStore(lib_root, cache_root=tmp_path / "cache")
    stats = store2.reconcile_pending()
    assert stats["reconciled_deliveries"] == 0
    assert stats["unrecoverable_pending"] == 1
    assert store2.get_delivery(op_id) is None


def test_r8_p1_1_post_extraction_reverify_blocks_inplace_mutation_and_path_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R8 P1-1(2): Mutating head bytes in-place (with restored mtime_ns) OR atomically
    swapping the target path during metadata extraction MUST be caught on post-extraction
    fd + lstat re-verification and rejected/quarantined."""
    import core.library.store as store_mod

    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache")

    # Case A: In-place head-byte mutation with restored mtime_ns during extract_artifact_metadata
    file_a = tmp_path / "inplace_large.3mf"
    target_size = 256 * 1024 * 1024 + 64
    head_a = b"PK\x03\x04" + b"X" * 65532
    with open(file_a, "wb") as fh:
        fh.write(head_a)
        fh.truncate(target_size)
    st_a = file_a.stat()
    op_a = str(uuid.uuid4())
    (store.pending_dir / f"{op_a}.json").write_text(
        json.dumps(
            {
                "protocol": 1,
                "opId": op_a,
                "ownership": "external",
                "via": "electron_download",
                "sourcePath": str(file_a),
                "expectedSha256": None,
                "sourceIdentity": {
                    "size": st_a.st_size,
                    "mtimeNs": str(st_a.st_mtime_ns),
                    "ino": str(st_a.st_ino),
                    "dev": str(st_a.st_dev),
                    "headSha256": hashlib.sha256(head_a).hexdigest(),
                    "headSampleBytes": len(head_a),
                },
                "title": "inplace",
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )

    orig_extract = store_mod.extract_artifact_metadata

    def _mutate_during_extract(p: Path, *args: Any, **kwargs: Any) -> Any:
        with open(file_a, "r+b") as fh:
            fh.seek(0)
            fh.write(b"Y")
            fh.flush()
        os.utime(file_a, ns=(st_a.st_atime_ns, st_a.st_mtime_ns))
        return orig_extract(p, *args, **kwargs)

    monkeypatch.setattr(store_mod, "extract_artifact_metadata", _mutate_during_extract)
    with pytest.raises(LibraryObjectConflictError):
        store.record_external_delivery(file_a, via="electron_download", op_id=op_a, expected_sha256=None)
    assert store.get_delivery(op_a) is None
    monkeypatch.undo()

    # Case B: Atomic path swap during extract_artifact_metadata
    file_b = tmp_path / "swap_large.3mf"
    file_b.write_bytes(_make_3mf_bytes("SWAP-ORIG"))
    replacement = tmp_path / "swap_new.3mf"
    replacement.write_bytes(_make_3mf_bytes("SWAP-REPL"))
    op_b = str(uuid.uuid4())

    def _swap_during_extract(p: Path, *args: Any, **kwargs: Any) -> Any:
        os.replace(replacement, file_b)
        return orig_extract(p, *args, **kwargs)

    monkeypatch.setattr(store_mod, "extract_artifact_metadata", _swap_during_extract)
    with pytest.raises(LibraryObjectConflictError):
        store.record_external_delivery(file_b, via="electron_download", op_id=op_b, expected_sha256=None)
    assert store.get_delivery(op_b) is None


def test_r8_p1_1_frozen_committed_digest_forces_full_rehash_when_retry_omits_sha(
    tmp_path: Path,
) -> None:
    """R8 P1-1(3): When a committed delivery has a frozen sha256 (e.g. >256 MiB file
    indexed with expected_sha256=A), retrying the same op_id after mutating A->B while
    OMITTING expected_sha256 MUST force full hash recompute and raise LibraryObjectConflictError."""
    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache")

    large_file = tmp_path / "frozen_large.bin"
    target_size = 256 * 1024 * 1024 + 1
    with open(large_file, "wb") as fh:
        fh.write(b"A")
        fh.truncate(target_size)

    # Compute exact SHA-256 of A
    h = hashlib.sha256()
    with open(large_file, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    sha_a = h.hexdigest()

    op_id = str(uuid.uuid4())
    res1 = store.record_external_delivery(
        large_file,
        via="electron_download",
        op_id=op_id,
        expected_sha256=sha_a,
    )
    assert res1.sha256 == sha_a

    # Mutate A -> B
    with open(large_file, "r+b") as fh:
        fh.seek(0)
        fh.write(b"B")
        fh.flush()

    # Retry with same op_id OMITTING expected_sha256 -> MUST NOT return 200 with stale A!
    with pytest.raises(LibraryObjectConflictError):
        store.record_external_delivery(
            large_file,
            via="electron_download",
            op_id=op_id,
            expected_sha256=None,
        )


def test_r8_p1_3_sqlite_decode_truncation_non_db_and_whitespace_return_503_across_all_8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R8 P1-3: Non-UTF8 SQLite column, 16-byte non-DB file, 128-byte truncated DB, and
    whitespace-padded schema_version=' 1 ' MUST return 503 detail.code='library_corrupted'
    across all 8 HTTP endpoints (never 500 or 200), while preserving transient lock errors."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import dependencies as deps
    from api.file_registry import FileRegistry
    from api.routers import library as lib_router
    from api.routers import slicer as slicer_router
    from core.library.store import is_sqlite_corruption_error, is_sqlite_transient_error

    # Transient locked/busy errors MUST NOT be classified as corruption
    locked_err = sqlite3.OperationalError("database is locked")
    assert is_sqlite_transient_error(locked_err) is True
    assert is_sqlite_corruption_error(locked_err) is False

    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    src = out_dir / "part.3mf"
    src.write_bytes(_make_3mf_bytes("PART-R8"))
    ext_file = tmp_path / "ext.3mf"
    ext_file.write_bytes(_make_3mf_bytes("EXT-R8"))

    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r8-test-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    headers = {"Origin": "http://127.0.0.1:4174", "X-Lumina-Library-Token": "r8-test-token"}
    monkeypatch.setattr(deps, "_library_store_cache", None)
    monkeypatch.setattr(slicer_router, "OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr(slicer_router, "TEMP_DIR", str(out_dir))
    monkeypatch.setattr(lib_router, "TEMP_DIR", str(out_dir))
    monkeypatch.setattr(lib_router, "resolve_available_slicers", lambda sid, sp: ([{"id": sid, "exe_path": "/bin/true"}], True))
    monkeypatch.setattr(lib_router, "launch_slicer", lambda sid, p, s: (True, "ok"))
    monkeypatch.setattr(slicer_router, "resolve_available_slicers", lambda sid, sp: ([{"id": sid, "exe_path": "/bin/true"}], True))
    monkeypatch.setattr(slicer_router, "launch_slicer", lambda sid, p, s: (True, "ok"))

    app = FastAPI()
    app.include_router(lib_router.router)
    app.include_router(slicer_router.router)
    registry = FileRegistry()
    fid = registry.register_path("sess-r8", str(src), filename="part.3mf")
    app.dependency_overrides[deps.get_file_registry] = lambda: registry
    client = TestClient(app, raise_server_exceptions=False)

    store = deps.get_library_store()
    assert store is not None
    archived = store.record_managed_delivery(src, via="archive", title="part")
    asset_id = archived.asset_id
    clean_db_bytes = store.db_path.read_bytes()

    def _call_all_8() -> dict[str, Any]:
        return {
            "status": client.get("/api/library/status"),
            "works": client.get("/api/library/works"),
            "reopen_with_id": client.post(
                "/api/library/slicer/reopen",
                json={"asset_id": asset_id, "slicer_id": "bambu_studio", "op_id": str(uuid.uuid4())},
            ),
            "reopen_no_id": client.post(
                "/api/library/slicer/reopen",
                json={"asset_id": asset_id, "slicer_id": "bambu_studio"},
            ),
            "archive": client.post(
                "/api/library/deliveries/archive",
                json={"download_url": f"/api/files/{fid}", "op_id": str(uuid.uuid4())},
            ),
            "reconcile": client.post("/api/library/reconcile"),
            "index_external": client.post(
                "/api/library/deliveries/index-external",
                headers=headers,
                json={"external_path": str(ext_file), "via": "native_save", "op_id": str(uuid.uuid4())},
            ),
            "slicer_launch": client.post(
                "/api/slicer/launch",
                json={"slicer_id": "bambu_studio", "download_url": f"/api/files/{fid}", "op_id": str(uuid.uuid4())},
            ),
        }

    def _assert_all_8_corrupted(label: str) -> None:
        for name, resp in _call_all_8().items():
            assert resp.status_code == 503, f"{label} {name} returned {resp.status_code}: {resp.text}"
            body = resp.json()
            assert body.get("detail", {}).get("code") == "library_corrupted", f"{label} {name} body={body}"

    def _restore_db() -> None:
        for suffix in ("-wal", "-shm"):
            side = Path(str(store.db_path) + suffix)
            if side.exists():
                side.unlink()
        store.db_path.write_bytes(clean_db_bytes)
        monkeypatch.setattr(deps, "_library_store_cache", None)
        assert deps.get_library_store() is not None

    # 1) Non-UTF8 value: CAST(x'FF' AS TEXT) — cached & cold start
    conn = sqlite3.connect(str(store.db_path))
    conn.execute("UPDATE library_meta SET value = CAST(x'FF' AS TEXT) WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    _assert_all_8_corrupted("non-utf8 cached")
    monkeypatch.setattr(deps, "_library_store_cache", None)
    _assert_all_8_corrupted("non-utf8 cold")
    _restore_db()

    # 2) Whitespace-padded ' 1 ' — cached & cold start (strict ^[0-9]{1,9}$ without .strip())
    conn = sqlite3.connect(str(store.db_path))
    conn.execute("UPDATE library_meta SET value = ' 1 ' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    _assert_all_8_corrupted("padded-space cached")
    monkeypatch.setattr(deps, "_library_store_cache", None)
    _assert_all_8_corrupted("padded-space cold")
    _restore_db()

    # 3) 16-byte non-database file — cold start
    for suffix in ("-wal", "-shm"):
        side = Path(str(store.db_path) + suffix)
        if side.exists():
            side.unlink()
    store.db_path.write_bytes(b"NOT_A_SQLITE_DB!")
    monkeypatch.setattr(deps, "_library_store_cache", None)
    _assert_all_8_corrupted("16B-non-db cold")
    _restore_db()

    # 4) 128-byte truncated database file — cold start
    for suffix in ("-wal", "-shm"):
        side = Path(str(store.db_path) + suffix)
        if side.exists():
            side.unlink()
    store.db_path.write_bytes(clean_db_bytes[:128])
    monkeypatch.setattr(deps, "_library_store_cache", None)
    _assert_all_8_corrupted("128B-truncated cold")


def test_r8_p1_4_cold_start_incompatible_writer_never_initializes_missing_or_empty_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R8 P1-4: When library.json declares minWriterVersion=99 (minReaderVersion=1) and
    index.sqlite3 is missing or 0 bytes, cold start MUST NOT create/write index.sqlite3
    and MUST return HTTP 409 library_version_incompatible."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import dependencies as deps
    from api.routers import library as lib_router

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)

    for case in ("missing", "zero_bytes"):
        lib_root = tmp_path / f"lib_{case}" / "v1"
        lib_root.mkdir(parents=True, exist_ok=True)
        (lib_root / "library.json").write_text(
            json.dumps(
                {
                    "protocol": "lumina-library",
                    "schemaVersion": 1,
                    "minReaderVersion": 1,
                    "minWriterVersion": 99,
                    "libraryId": str(uuid.uuid4()),
                    "createdAt": "2026-12-19T00:00:00.000Z",
                }
            ),
            encoding="utf-8",
        )
        db_path = lib_root / "index.sqlite3"
        if case == "zero_bytes":
            db_path.write_bytes(b"")

        monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
        monkeypatch.setenv("LUMINA_LIBRARY_CACHE_ROOT", str(tmp_path / f"cache_{case}"))
        monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
        monkeypatch.setattr(deps, "_library_store_cache", None)

        resp = client.get("/api/library/status")
        assert resp.status_code == 409, f"{case} returned {resp.status_code}: {resp.text}"
        assert resp.json().get("detail", {}).get("code") == "library_version_incompatible"

        if case == "missing":
            assert not db_path.exists(), "cold start with minWriterVersion=99 must NOT create index.sqlite3"
        else:
            assert db_path.exists() and db_path.stat().st_size == 0, (
                "cold start with minWriterVersion=99 must leave 0-byte index.sqlite3 untouched"
            )


def _r9_http_first_init_worker(
    barrier: Any, root_str: str, cache_str: str, result_q: Any
) -> None:
    """Subprocess worker for R9 P1-2 concurrent cold-start /api/library/status test."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import dependencies as deps
    from api.routers import library as lib_router

    os.environ["LUMINA_LIBRARY_ROOT"] = root_str
    os.environ["LUMINA_LIBRARY_CACHE_ROOT"] = cache_str
    os.environ.pop("LUMINA_LIBRARY_DISABLED", None)
    deps._library_store_cache = None

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    barrier.wait()
    try:
        resp = client.get("/api/library/status", headers={"Origin": "http://127.0.0.1:5173"})
        body = resp.json() if resp.status_code == 200 else resp.text
        lib_id = body.get("library_id") if isinstance(body, dict) else None
        result_q.put((resp.status_code, lib_id, None if resp.status_code == 200 else str(body)))
    except Exception as exc:
        result_q.put((500, None, repr(exc)))


def test_r9_p1_1_small_zip_digestless_pending_preserves_source_identity_and_blocks_inplace_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R9 P1-1: For <256 MiB small ZIPs with digest-less pending records (sourceIdentity),
    computing sha256 must NOT drop sourceIdentity; in-place mutation with restored mtime_ns
    before metadata extraction must be rejected on both active retry (409, pending preserved)
    and reconcile (recovered=0, quarantined=1)."""
    import io
    import subprocess
    import zipfile

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import core.library.store as store_mod
    from api import dependencies as deps
    from api.routers import library as lib_router

    def _make_small_3mf_zip(tag: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("3D/3dmodel.model", f"<model>{tag}</model>".encode("utf-8"))
        return buf.getvalue()

    zip_a = _make_small_3mf_zip("AAAA")
    zip_b = _make_small_3mf_zip("BBBB")
    assert len(zip_a) == len(zip_b) < 512

    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    store = LibraryStore(lib_root, cache_root=cache_root)
    orig_extract = store_mod.extract_artifact_metadata

    def _write_digestless_pending(op_id: str, file_path: Path, raw_bytes: bytes) -> os.stat_result:
        file_path.write_bytes(raw_bytes)
        st = file_path.stat()
        head = raw_bytes[:65536]
        (store.pending_dir / f"{op_id}.json").write_text(
            json.dumps(
                {
                    "protocol": 1,
                    "opId": op_id,
                    "ownership": "external",
                    "via": "electron_download",
                    "sourcePath": str(file_path),
                    "expectedSha256": None,
                    "format": "3mf",
                    "sourceIdentity": {
                        "size": st.st_size,
                        "mtimeMs": st.st_mtime * 1000.0,
                        "mtimeNs": str(st.st_mtime_ns),
                        "ino": str(st.st_ino),
                        "dev": str(st.st_dev),
                        "headSha256": hashlib.sha256(head).hexdigest(),
                        "headSampleBytes": len(head),
                    },
                    "title": "small_zip",
                    "createdAt": "2026-12-19T00:00:00.000Z",
                }
            ),
            encoding="utf-8",
        )
        return st

    def _mutate_in_subprocess(target: Path, new_bytes: bytes, orig_st: os.stat_result) -> None:
        script = (
            "import os, sys; "
            "p = sys.argv[1]; "
            "data = bytes.fromhex(sys.argv[2]); "
            "atime_ns = int(sys.argv[3]); "
            "mtime_ns = int(sys.argv[4]); "
            "f = open(p, 'r+b'); f.seek(0); f.write(data); f.flush(); os.fsync(f.fileno()); f.close(); "
            "os.utime(p, ns=(atime_ns, mtime_ns))"
        )
        subprocess.run(
            [sys.executable, "-c", script, str(target), new_bytes.hex(), str(orig_st.st_atime_ns), str(orig_st.st_mtime_ns)],
            check=True,
        )

    # 1) Active retry via HTTP POST /api/library/deliveries/index-external
    op_retry = str(uuid.uuid4())
    file_retry = tmp_path / "small_retry.3mf"
    st_retry = _write_digestless_pending(op_retry, file_retry, zip_a)
    mutated_once = False

    def _extract_hook_retry(p: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal mutated_once
        if not mutated_once and p.resolve() == file_retry.resolve():
            mutated_once = True
            _mutate_in_subprocess(file_retry, zip_b, st_retry)
        return orig_extract(p, *args, **kwargs)

    monkeypatch.setattr(store_mod, "extract_artifact_metadata", _extract_hook_retry)
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r9-test-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post(
        "/api/library/deliveries/index-external",
        headers={
            "Origin": "http://127.0.0.1:5173",
            "X-Lumina-Library-Token": "r9-test-token",
        },
        json={
            "external_path": str(file_retry),
            "via": "electron_download",
            "op_id": op_retry,
            "format_hint": "3mf",
        },
    )
    assert resp.status_code == 409, f"Expected 409 conflict, got {resp.status_code}: {resp.text}"
    assert resp.json().get("code") == "library_object_conflict"
    assert store.get_delivery(op_retry) is None
    pending_retry_path = store.pending_dir / f"{op_retry}.json"
    assert pending_retry_path.exists(), "Active retry conflict must preserve pending record"
    preserved_payload = json.loads(pending_retry_path.read_text(encoding="utf-8"))
    assert isinstance(preserved_payload.get("sourceIdentity"), dict), (
        "Original sourceIdentity must be preserved in pending record even for <256 MiB files"
    )
    # Remove retry pending so reconcile test only observes its own op
    pending_retry_path.unlink()

    # 2) Background reconcile path
    op_reconcile = str(uuid.uuid4())
    file_reconcile = tmp_path / "small_reconcile.3mf"
    st_reconcile = _write_digestless_pending(op_reconcile, file_reconcile, zip_a)
    mutated_reconcile = False

    def _extract_hook_reconcile(p: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal mutated_reconcile
        if not mutated_reconcile and p.resolve() == file_reconcile.resolve():
            mutated_reconcile = True
            _mutate_in_subprocess(file_reconcile, zip_b, st_reconcile)
        return orig_extract(p, *args, **kwargs)

    monkeypatch.setattr(store_mod, "extract_artifact_metadata", _extract_hook_reconcile)
    stats = store.reconcile_pending(include_housekeeping=False)
    assert stats["reconciled_deliveries"] == 0
    assert stats["unrecoverable_pending"] == 1
    assert store.get_delivery(op_reconcile) is None
    assert not (store.pending_dir / f"{op_reconcile}.json").exists()
    quarantined = list(store.quarantine_dir.glob(f"*{op_reconcile}*"))
    assert len(quarantined) == 1

    # 3) Mutation past the 64 KiB head sample on a <256 MiB file (same size + restored mtime_ns)
    op_tail = str(uuid.uuid4())
    file_tail = tmp_path / "tail_mutated.3mf"
    tail_a = b"A" * 70000
    tail_b = b"A" * 69999 + b"B"
    st_tail = _write_digestless_pending(op_tail, file_tail, tail_a)
    mutated_tail = False

    def _extract_hook_tail(p: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal mutated_tail
        if not mutated_tail and p.resolve() == file_tail.resolve():
            mutated_tail = True
            _mutate_in_subprocess(file_tail, tail_b, st_tail)
        return orig_extract(p, *args, **kwargs)

    monkeypatch.setattr(store_mod, "extract_artifact_metadata", _extract_hook_tail)
    with pytest.raises(LibraryObjectConflictError):
        store.record_external_delivery(file_tail, via="electron_download", op_id=op_tail, expected_sha256=None)
    assert store.get_delivery(op_tail) is None


def test_r9_p1_2_concurrent_first_init_dual_process_zero_500_and_consistent_library_id(
    tmp_path: Path,
) -> None:
    """R9 P1-2: Two independent processes cold-starting against the same fresh library root
    via FastAPI GET /api/library/status must return 100% HTTP 200 with identical library_id
    and zero FileNotFoundError/HTTP 500 across 35 barrier-synchronized rounds."""
    import multiprocessing as mp

    from core.library.paths import ensure_safe_directory, safe_open_in_dir

    mp_ctx = mp.get_context("fork") if hasattr(os, "fork") else mp.get_context("spawn")
    rounds = 35
    for idx in range(rounds):
        lib_root = tmp_path / f"cold_{idx}" / "v1"
        cache_root = tmp_path / f"cache_{idx}"
        barrier = mp_ctx.Barrier(2)
        result_q = mp_ctx.Queue()
        p1 = mp_ctx.Process(
            target=_r9_http_first_init_worker,
            args=(barrier, str(lib_root), str(cache_root), result_q),
        )
        p2 = mp_ctx.Process(
            target=_r9_http_first_init_worker,
            args=(barrier, str(lib_root), str(cache_root), result_q),
        )
        p1.start()
        p2.start()
        r1 = result_q.get(timeout=20)
        r2 = result_q.get(timeout=20)
        p1.join(timeout=10)
        p2.join(timeout=10)
        assert p1.exitcode == 0 and p2.exitcode == 0
        assert r1[0] == 200, f"round {idx} p1 failed: {r1}"
        assert r2[0] == 200, f"round {idx} p2 failed: {r2}"
        assert r1[1] and r1[1] == r2[1], f"round {idx} library_id mismatch: {r1[1]} vs {r2[1]}"

    # Directory-replacement rejection must remain intact (retry must never bypass identity checks)
    guard_root = tmp_path / "guard" / "v1"
    locks_dir = guard_root / "locks"
    orig_id = ensure_safe_directory(locks_dir, root=guard_root, create=True)
    locks_dir.rename(guard_root / "locks_old")
    locks_dir.mkdir()
    with pytest.raises(ValueError, match="Directory identity changed"):
        safe_open_in_dir(
            locks_dir,
            ".init.lock",
            os.O_RDWR | os.O_CREAT,
            0o600,
            root=guard_root,
            expected_identity=orig_id,
        )


def _make_r10_3mf_zip_with_layer_height(layer_height: str, *, pad_bytes: int = 0) -> bytes:
    """Create a valid 3MF ZIP with Metadata/project_settings.config layer_height and optional padding."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("3D/3dmodel.model", b"<model><resources/></model>")
        zf.writestr(
            "Metadata/project_settings.config",
            json.dumps({"layer_height": layer_height}).encode("utf-8"),
        )
        if pad_bytes > 0:
            zf.writestr("Metadata/pad.bin", b"\x00" * pad_bytes)
    return buf.getvalue()


def test_r10_p1_1_dual_process_atomic_replace_during_rehash_rejected_both_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R10 P1-1: If an independent process atomically replaces the target path during the
    post-extraction rehash (or before SQLite commit), BOTH active retry (HTTP 409, pending
    preserved) and reconcile (reconciled=0, unrecoverable=1, quarantined) MUST reject it."""
    import subprocess

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import core.library.store as store_mod
    from api import dependencies as deps
    from api.routers import library as lib_router

    zip_02 = _make_r10_3mf_zip_with_layer_height("0.2", pad_bytes=3 * 1024 * 1024)
    zip_04 = _make_r10_3mf_zip_with_layer_height("0.4", pad_bytes=3 * 1024 * 1024)
    assert len(zip_02) == len(zip_04) > 3 * 1024 * 1024

    def _write_digestless_pending(store: LibraryStore, op_id: str, file_path: Path, raw_bytes: bytes) -> None:
        file_path.write_bytes(raw_bytes)
        st = file_path.stat()
        head = raw_bytes[:65536]
        (store.pending_dir / f"{op_id}.json").write_text(
            json.dumps(
                {
                    "protocol": 1,
                    "opId": op_id,
                    "ownership": "external",
                    "via": "electron_download",
                    "sourcePath": str(file_path),
                    "expectedSha256": None,
                    "format": "3mf",
                    "sourceIdentity": {
                        "size": st.st_size,
                        "mtimeMs": st.st_mtime * 1000.0,
                        "mtimeNs": str(st.st_mtime_ns),
                        "ino": str(st.st_ino),
                        "dev": str(st.st_dev),
                        "headSha256": hashlib.sha256(head).hexdigest(),
                        "headSampleBytes": len(head),
                    },
                    "title": "r10_rehash_swap",
                    "createdAt": "2026-12-19T00:00:00.000Z",
                }
            ),
            encoding="utf-8",
        )

    def _spawn_atomic_replace(src_replacement: Path, target_path: Path) -> None:
        script = "import os, sys; os.replace(sys.argv[1], sys.argv[2])"
        subprocess.run([sys.executable, "-c", script, str(src_replacement), str(target_path)], check=True)

    orig_hash_open_fd = store_mod._hash_open_fd

    # 1) Active retry via HTTP POST /api/library/deliveries/index-external
    lib_root_1 = tmp_path / "lib1" / "v1"
    cache_root_1 = tmp_path / "cache1"
    store_1 = LibraryStore(lib_root_1, cache_root=cache_root_1)
    op_1 = str(uuid.uuid4())
    target_1 = tmp_path / "swap_retry.3mf"
    replacement_1 = tmp_path / "swap_retry_new.3mf"
    replacement_1.write_bytes(zip_04)
    _write_digestless_pending(store_1, op_1, target_1, zip_02)

    swapped_1 = False

    def _hash_hook_1(src_fd: int, *, max_bytes: int | None = None) -> tuple[str | None, int]:
        nonlocal swapped_1
        res = orig_hash_open_fd(src_fd, max_bytes=max_bytes)
        if not swapped_1:
            swapped_1 = True
            _spawn_atomic_replace(replacement_1, target_1)
        return res

    monkeypatch.setattr(store_mod, "_hash_open_fd", _hash_hook_1)
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root_1))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_ROOT", str(cache_root_1))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r10-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post(
        "/api/library/deliveries/index-external",
        headers={"Origin": "http://127.0.0.1:5173", "X-Lumina-Library-Token": "r10-token"},
        json={"external_path": str(target_1), "via": "electron_download", "op_id": op_1, "format_hint": "3mf"},
    )
    assert swapped_1 is True
    assert resp.status_code == 409, f"Expected 409, got {resp.status_code}: {resp.text}"
    assert resp.json().get("code") == "library_object_conflict"
    assert store_1.get_delivery(op_1) is None
    assert (store_1.pending_dir / f"{op_1}.json").exists()

    # 2) Background reconcile path
    lib_root_2 = tmp_path / "lib2" / "v1"
    cache_root_2 = tmp_path / "cache2"
    store_2 = LibraryStore(lib_root_2, cache_root=cache_root_2)
    op_2 = str(uuid.uuid4())
    target_2 = tmp_path / "swap_reconcile.3mf"
    replacement_2 = tmp_path / "swap_reconcile_new.3mf"
    replacement_2.write_bytes(zip_04)
    _write_digestless_pending(store_2, op_2, target_2, zip_02)

    swapped_2 = False

    def _hash_hook_2(src_fd: int, *, max_bytes: int | None = None) -> tuple[str | None, int]:
        nonlocal swapped_2
        res = orig_hash_open_fd(src_fd, max_bytes=max_bytes)
        if not swapped_2:
            swapped_2 = True
            _spawn_atomic_replace(replacement_2, target_2)
        return res

    monkeypatch.setattr(store_mod, "_hash_open_fd", _hash_hook_2)
    stats = store_2.reconcile_pending(include_housekeeping=False)
    assert swapped_2 is True
    assert stats["reconciled_deliveries"] == 0
    assert stats["unrecoverable_pending"] == 1
    assert store_2.get_delivery(op_2) is None
    assert not (store_2.pending_dir / f"{op_2}.json").exists()
    assert len(list(store_2.quarantine_dir.glob(f"*{op_2}*"))) == 1


def test_r10_p1_2_immutable_snapshot_blocks_aba_tampering_and_secondary_crash_preserves_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R10 P1-2:
    1) For <= 256 MiB files, metadata extraction reads strictly from the immutable snapshot captured
       during the single-pass hash, so A->B->A tampering around extract_artifact_metadata can NEVER
       commit B's layer_height (0.4 mm) alongside A's digest (0.2 mm).
    2) Two consecutive crashes (os._exit(79)) right after pending rewrite must both preserve the
       original 7-field sourceIdentity; a subsequent same-bytes different-inode swap must be rejected.
    """
    import subprocess

    import core.library.store as store_mod

    zip_02 = _make_r10_3mf_zip_with_layer_height("0.2")
    zip_04 = _make_r10_3mf_zip_with_layer_height("0.4")
    assert len(zip_02) == len(zip_04) < 1024

    def _mutate_inplace(target: Path, data: bytes, orig_st: os.stat_result) -> None:
        script = (
            "import os, sys; "
            "f = open(sys.argv[1], 'r+b'); f.seek(0); f.write(bytes.fromhex(sys.argv[2])); "
            "f.flush(); os.fsync(f.fileno()); f.close(); "
            "os.utime(sys.argv[1], ns=(int(sys.argv[3]), int(sys.argv[4])))"
        )
        subprocess.run(
            [sys.executable, "-c", script, str(target), data.hex(), str(orig_st.st_atime_ns), str(orig_st.st_mtime_ns)],
            check=True,
        )

    # Part 1: A -> B -> A tampering around extract_artifact_metadata
    lib_aba = tmp_path / "lib_aba" / "v1"
    store_aba = LibraryStore(lib_aba, cache_root=tmp_path / "cache_aba")
    op_aba = str(uuid.uuid4())
    file_aba = tmp_path / "aba.3mf"
    file_aba.write_bytes(zip_02)
    orig_st = file_aba.stat()

    orig_extract = store_mod.extract_artifact_metadata

    def _extract_with_aba_swap(p: Path, *args: Any, **kwargs: Any) -> Any:
        if p.resolve() == file_aba.resolve():
            _mutate_inplace(file_aba, zip_04, orig_st)
            try:
                return orig_extract(p, *args, **kwargs)
            finally:
                _mutate_inplace(file_aba, zip_02, orig_st)
        return orig_extract(p, *args, **kwargs)

    monkeypatch.setattr(store_mod, "extract_artifact_metadata", _extract_with_aba_swap)
    res_aba = store_aba.record_external_delivery(file_aba, via="electron_download", op_id=op_aba, format_hint="3mf")
    assert res_aba.sha256 == hashlib.sha256(zip_02).hexdigest()
    with sqlite3.connect(str(store_aba.db_path)) as conn:
        summary_raw = conn.execute("SELECT summary_json FROM asset WHERE id = ?", (res_aba.asset_id,)).fetchone()[0]
    summary_obj = json.loads(summary_raw)
    assert summary_obj.get("layerHeightMm") == 0.2, f"A->B->A leaked mutated metadata: {summary_obj}"
    monkeypatch.setattr(store_mod, "extract_artifact_metadata", orig_extract)

    # Part 1b: Disk-backed immutable snapshot (> 16 MiB, <= 256 MiB) cleans up .extsnap-* temp file
    large_snap_zip = _make_r10_3mf_zip_with_layer_height("0.2", pad_bytes=17 * 1024 * 1024)
    file_disk_snap = tmp_path / "disk_snap.3mf"
    file_disk_snap.write_bytes(large_snap_zip)
    op_disk_snap = str(uuid.uuid4())
    res_disk_snap = store_aba.record_external_delivery(
        file_disk_snap, via="electron_download", op_id=op_disk_snap, format_hint="3mf"
    )
    assert res_disk_snap.sha256 == hashlib.sha256(large_snap_zip).hexdigest()
    assert not list(store_aba.staging_dir.glob(".extsnap-*")), "Disk snapshot temp file leaked in staging/"

    # Part 2: Secondary crash (two consecutive os._exit(79) runs) preserves sourceIdentity
    lib_crash = tmp_path / "lib_crash" / "v1"
    cache_crash = tmp_path / "cache_crash"
    store_crash = LibraryStore(lib_crash, cache_root=cache_crash)
    op_crash = str(uuid.uuid4())
    file_crash = tmp_path / "crash_small.3mf"
    file_crash.write_bytes(zip_02)
    st_crash = file_crash.stat()
    head = zip_02[:65536]
    orig_identity = {
        "size": st_crash.st_size,
        "mtimeMs": st_crash.st_mtime * 1000.0,
        "mtimeNs": str(st_crash.st_mtime_ns),
        "ino": str(st_crash.st_ino),
        "dev": str(st_crash.st_dev),
        "headSha256": hashlib.sha256(head).hexdigest(),
        "headSampleBytes": len(head),
    }
    pending_path = store_crash.pending_dir / f"{op_crash}.json"
    pending_path.write_text(
        json.dumps(
            {
                "protocol": 1,
                "opId": op_crash,
                "ownership": "external",
                "via": "electron_download",
                "sourcePath": str(file_crash),
                "expectedSha256": None,
                "format": "3mf",
                "sourceIdentity": orig_identity,
                "title": "crash_small",
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )

    crash_script = (
        "import os, sys\n"
        "from pathlib import Path\n"
        "from core.library.store import LibraryStore\n"
        "store = LibraryStore(Path(sys.argv[1]), cache_root=Path(sys.argv[2]))\n"
        "orig = store._write_pending_record\n"
        "def crash_after_write(*a, **kw):\n"
        "    orig(*a, **kw)\n"
        "    os._exit(79)\n"
        "store._write_pending_record = crash_after_write\n"
        "store.reconcile_pending(include_housekeeping=False)\n"
    )
    for round_no in (1, 2):
        proc = subprocess.run(
            [sys.executable, "-c", crash_script, str(lib_crash), str(cache_crash)],
            check=False,
        )
        assert proc.returncode == 79, f"Crash round {round_no} expected exit 79, got {proc.returncode}"
        payload = json.loads(pending_path.read_text(encoding="utf-8"))
        assert payload.get("expectedSha256") == hashlib.sha256(zip_02).hexdigest()
        assert payload.get("sourceIdentity") == orig_identity, (
            f"Crash round {round_no} lost or altered sourceIdentity: {payload}"
        )

    # Swap in a DIFFERENT inode with IDENTICAL bytes and IDENTICAL mtimeNs
    alt_file = tmp_path / "crash_small_new_inode.3mf"
    alt_file.write_bytes(zip_02)
    os.utime(alt_file, ns=(st_crash.st_atime_ns, st_crash.st_mtime_ns))
    os.replace(alt_file, file_crash)
    assert file_crash.stat().st_ino != st_crash.st_ino

    stats_crash = store_crash.reconcile_pending(include_housekeeping=False)
    assert stats_crash["reconciled_deliveries"] == 0
    assert stats_crash["unrecoverable_pending"] == 1
    assert store_crash.get_delivery(op_crash) is None
    assert len(list(store_crash.quarantine_dir.glob(f"*{op_crash}*"))) == 1


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions check")
def test_r10_p1_3_posix_managed_dirs_0700_db_0600_and_reject_0777(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R10 P1-3: Under umask 022 in managed mode, all managed library directories MUST be 0700,
    index.sqlite3 and archived objects MUST be 0600, legacy 0755 user-owned dirs are tightened
    to 0700, and pre-existing 0777 world-writable v1/objects/pending dirs MUST be rejected."""
    import stat

    managed_root = tmp_path / "managed_user_data"
    managed_root.mkdir(mode=0o755)
    monkeypatch.setenv("LUMINA_MANAGED_USER_DATA", str(managed_root))
    monkeypatch.setenv("LUMINA_MANAGED_RUNTIME_KEY", "studio-r10-test")
    monkeypatch.delenv("LUMINA_LIBRARY_ROOT", raising=False)
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)

    old_umask = os.umask(0o022)
    try:
        store = LibraryStore(cache_root=tmp_path / "cache")
        svg_src = tmp_path / "sample.svg"
        svg_src.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm"></svg>', encoding="utf-8")
        res = store.record_managed_delivery(svg_src, via="manual_archive", title="r10_perm_svg")

        assert res.sha256 is not None
        shard_dir = store.objects_dir / res.sha256[:2]
        obj_file = shard_dir / f"{res.sha256}.svg"

        for d in (
            store.root,
            store.objects_dir,
            shard_dir,
            store.pending_dir,
            store.staging_dir,
            store.quarantine_dir,
            store.locks_dir,
            store.trash_dir,
            store.cache_dir,
        ):
            assert stat.S_IMODE(d.stat().st_mode) == 0o700, f"Expected 0700 on {d}, got {oct(stat.S_IMODE(d.stat().st_mode))}"

        assert stat.S_IMODE(store.db_path.stat().st_mode) == 0o600, (
            f"Expected 0600 on index.sqlite3, got {oct(stat.S_IMODE(store.db_path.stat().st_mode))}"
        )
        assert stat.S_IMODE(obj_file.stat().st_mode) == 0o600, (
            f"Expected 0600 on archived object, got {oct(stat.S_IMODE(obj_file.stat().st_mode))}"
        )

        # Pre-existing 0777 world-writable managed dirs (v1, objects, pending) MUST be rejected!
        for bad_target in ("v1", "objects", "pending"):
            bad_managed = tmp_path / f"bad_{bad_target}"
            v1_dir = bad_managed / "library" / "v1"
            (v1_dir / "objects").mkdir(parents=True, mode=0o700)
            (v1_dir / "pending").mkdir(parents=True, mode=0o700)
            os.chmod(v1_dir, 0o700)
            os.chmod(v1_dir / "objects", 0o700)
            os.chmod(v1_dir / "pending", 0o700)
            target_dir = v1_dir if bad_target == "v1" else (v1_dir / bad_target)
            os.chmod(target_dir, 0o777)
            assert stat.S_IMODE(target_dir.stat().st_mode) == 0o777

            monkeypatch.setenv("LUMINA_MANAGED_USER_DATA", str(bad_managed))
            with pytest.raises(LibraryBoundaryError, match="world-writable"):
                LibraryStore(cache_root=tmp_path / f"cache_bad_{bad_target}")

        # Pre-existing legacy 0755 user-owned v1 directory is automatically tightened to 0700
        legacy_managed = tmp_path / "legacy_0755"
        legacy_v1 = legacy_managed / "library" / "v1"
        legacy_v1.mkdir(parents=True, mode=0o755)
        os.chmod(legacy_v1, 0o755)
        monkeypatch.setenv("LUMINA_MANAGED_USER_DATA", str(legacy_managed))
        legacy_store = LibraryStore(cache_root=tmp_path / "cache_legacy")
        assert stat.S_IMODE(legacy_store.root.stat().st_mode) == 0o700
        assert stat.S_IMODE(legacy_store.objects_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(legacy_store.pending_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(legacy_store.db_path.stat().st_mode) == 0o600
    finally:
        os.umask(old_umask)


def _make_padded_layer_3mf(layer_height_str: str, target_total_size: int) -> bytes:
    """Build a valid ZIP_STORED 3MF of exact *target_total_size* with layer_height in the tail."""
    import io
    import zipfile

    cfg = json.dumps({"layer_height": layer_height_str}).encode("utf-8")
    model = b"<model unit='millimeter'><resources/></model>"

    # First measure overhead with empty padding
    probe = io.BytesIO()
    with zipfile.ZipFile(probe, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("pad.bin", b"")
        zf.writestr("3D/3dmodel.model", model)
        zf.writestr("Metadata/project_settings.config", cfg)
    overhead = len(probe.getvalue())
    pad_len = max(0, target_total_size - overhead)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("pad.bin", b"\x00" * pad_len)
        zf.writestr("3D/3dmodel.model", model)
        zf.writestr("Metadata/project_settings.config", cfg)
    data = buf.getvalue()
    assert len(data) == overhead + pad_len
    return data


def _write_sparse_layer_3mf(path: Path, layer_height_str: str, target_total_size: int) -> str:
    """Write a valid ZIP_STORED 3MF of exact *target_total_size* directly to *path* and return sha256."""
    import io
    import zipfile

    cfg = json.dumps({"layer_height": layer_height_str}).encode("utf-8")
    model = b"<model unit='millimeter'><resources/></model>"

    probe = io.BytesIO()
    with zipfile.ZipFile(probe, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("pad.bin", b"")
        zf.writestr("3D/3dmodel.model", model)
        zf.writestr("Metadata/project_settings.config", cfg)
    overhead = len(probe.getvalue())
    pad_len = max(0, target_total_size - overhead)

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as zf:
        with zf.open("pad.bin", "w") as pf:
            remaining = pad_len
            chunk = b"\x00" * (1024 * 1024)
            while remaining > 0:
                n = min(remaining, len(chunk))
                pf.write(chunk if n == len(chunk) else b"\x00" * n)
                remaining -= n
        zf.writestr("3D/3dmodel.model", model)
        zf.writestr("Metadata/project_settings.config", cfg)

    assert path.stat().st_size == target_total_size
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            b = fh.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def test_r11_p1_1_write_lock_wait_inplace_tail_rewrite_rejected_both_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R11 P1-1: While waiting for SQLite write lock after outer rehash, an independent process
    modifying the tail 1 KiB of a ~3 MiB ZIP in place and restoring mtime_ns MUST be rejected
    inside _commit on both active HTTP retry (409 library_object_conflict, pending preserved)
    and reconcile_pending (reconciled=0, unrecoverable=1, quarantined)."""
    import subprocess
    import sys

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import dependencies as deps
    from api.routers import library as lib_router

    zip_02 = _make_padded_layer_3mf("0.2", 3 * 1024 * 1024 + 512)
    zip_04 = _make_padded_layer_3mf("0.4", 3 * 1024 * 1024 + 512)
    assert len(zip_02) == len(zip_04)
    assert zip_02[:65536] == zip_04[:65536]
    assert zip_02[-1024:] != zip_04[-1024:]
    tail_04_hex = zip_04[-1024:].hex()

    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r11-p1-1-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)
    store = deps.get_library_store()
    assert store is not None

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:4187", "X-Lumina-Library-Token": "r11-p1-1-token"}

    def _run_case(mode: str) -> None:
        ext_file = tmp_path / f"r11_p1_1_{mode}.3mf"
        ext_file.write_bytes(zip_02)
        orig_st = ext_file.stat()
        op_id = str(uuid.uuid4())
        pending_file = store.pending_dir / f"{op_id}.json"
        pending_file.write_text(
            json.dumps(
                {
                    "protocol": 1,
                    "opId": op_id,
                    "ownership": "external",
                    "via": "electron_download",
                    "sourcePath": str(ext_file),
                    "expectedSha256": None,
                    "format": "3mf",
                    "sourceIdentity": {
                        "size": orig_st.st_size,
                        "mtimeMs": orig_st.st_mtime * 1000.0,
                        "mtimeNs": str(orig_st.st_mtime_ns),
                        "ino": str(orig_st.st_ino),
                        "dev": str(orig_st.st_dev),
                        "headSha256": hashlib.sha256(zip_02[:65536]).hexdigest(),
                        "headSampleBytes": 65536,
                    },
                    "title": f"lock_wait_{mode}",
                    "createdAt": "2026-12-19T00:00:00.000Z",
                }
            ),
            encoding="utf-8",
        )

        # Spawn independent process that acquires SQLite BEGIN IMMEDIATE right before _run_write_tx,
        # rewrites the last 1 KiB in place while preserving inode/size/mtime_ns, then releases lock.
        orig_run_write_tx = store._run_write_tx
        mutated = {"done": False}

        def _hooked_run_write_tx(fn: Any) -> Any:
            if not mutated["done"]:
                mutated["done"] = True
                locker_script = (
                    "import os, sqlite3, sys, time; "
                    "db, target, tail_hex, atime_ns, mtime_ns, ready_f = sys.argv[1:7]; "
                    "conn = sqlite3.connect(db, timeout=5.0, isolation_level=None); "
                    "conn.execute('BEGIN IMMEDIATE'); "
                    "open(ready_f, 'w').write('locked'); "
                    "time.sleep(0.15); "
                    "fd = os.open(target, os.O_RDWR); "
                    "tail = bytes.fromhex(tail_hex); "
                    "os.lseek(fd, os.fstat(fd).st_size - len(tail), os.SEEK_SET); "
                    "os.write(fd, tail); "
                    "os.fsync(fd); "
                    "os.close(fd); "
                    "os.utime(target, ns=(int(atime_ns), int(mtime_ns))); "
                    "time.sleep(0.10); "
                    "conn.execute('COMMIT'); "
                    "conn.close()"
                )
                ready_flag = tmp_path / f"locked_{mode}.flag"
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        locker_script,
                        str(store.db_path),
                        str(ext_file),
                        tail_04_hex,
                        str(orig_st.st_atime_ns),
                        str(orig_st.st_mtime_ns),
                        str(ready_flag),
                    ]
                )
                try:
                    deadline = time.monotonic() + 5.0
                    while not ready_flag.exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    assert ready_flag.exists(), "locker subprocess did not acquire SQLite write lock"
                    return orig_run_write_tx(fn)
                finally:
                    proc.wait(timeout=10)
            return orig_run_write_tx(fn)

        monkeypatch.setattr(store, "_run_write_tx", _hooked_run_write_tx)
        try:
            if mode == "http":
                resp = client.post(
                    "/api/library/deliveries/index-external",
                    headers=headers,
                    json={
                        "external_path": str(ext_file),
                        "via": "electron_download",
                        "op_id": op_id,
                        "format_hint": "3mf",
                    },
                )
                assert resp.status_code == 409, f"Expected 409, got {resp.status_code}: {resp.text}"
                assert resp.json().get("code") == "library_object_conflict"
                assert pending_file.exists(), "Active 409 must preserve pending record"
            else:
                stats = store.reconcile_pending()
                assert stats["reconciled_deliveries"] == 0
                assert stats["unrecoverable_pending"] == 1
                assert not pending_file.exists()
                assert any(p.name.endswith(f"{op_id}.json") or op_id in p.name for p in store.quarantine_dir.iterdir())
        finally:
            monkeypatch.setattr(store, "_run_write_tx", orig_run_write_tx)

        assert store.get_delivery(op_id) is None

    _run_case("http")
    # Clean up http pending so reconcile case tests only its own pending record
    for p in store.pending_dir.glob("*.json"):
        p.unlink()
    _run_case("reconcile")


def test_r11_p1_2_large_over_256mib_frozen_digest_immutable_snapshot_blocks_aba_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R11 P1-2: A 256 MiB + 1 B ZIP with frozen expected_sha256 MUST stream once into a 0600
    immutable snapshot so A->B->A (0.2 -> 0.4 -> 0.2 mm) tail mutation during extraction NEVER
    commits mismatched 0.4 mm layer height, and leaves zero snapshot temp files behind."""
    import subprocess
    import sys

    import core.library.store as store_mod

    size_256_plus_1 = 256 * 1024 * 1024 + 1
    big_02 = tmp_path / "big_02.3mf"
    big_04 = tmp_path / "big_04.3mf"
    sha_02 = _write_sparse_layer_3mf(big_02, "0.2", size_256_plus_1)
    _write_sparse_layer_3mf(big_04, "0.4", size_256_plus_1)
    with big_02.open("rb") as f2, big_04.open("rb") as f4:
        f2.seek(size_256_plus_1 - 1024)
        f4.seek(size_256_plus_1 - 1024)
        tail_02 = f2.read(1024)
        tail_04 = f4.read(1024)
    big_04.unlink()
    assert tail_02 != tail_04

    lib_root = tmp_path / "lib" / "v1"
    store = LibraryStore(lib_root, cache_root=tmp_path / "cache")
    orig_extract = store_mod.extract_artifact_metadata

    def _mutate_tail(target: Path, tail_bytes: bytes, orig_st: os.stat_result) -> None:
        script = (
            "import os, sys; "
            "p, hx, at_ns, mt_ns = sys.argv[1:5]; "
            "data = bytes.fromhex(hx); "
            "fd = os.open(p, os.O_RDWR); "
            "os.lseek(fd, os.fstat(fd).st_size - len(data), os.SEEK_SET); "
            "os.write(fd, data); "
            "os.fsync(fd); "
            "os.close(fd); "
            "os.utime(p, ns=(int(at_ns), int(mt_ns)))"
        )
        subprocess.run(
            [sys.executable, "-c", script, str(target), tail_bytes.hex(), str(orig_st.st_atime_ns), str(orig_st.st_mtime_ns)],
            check=True,
        )

    for case in ("explicit_digest", "pending_frozen_reconcile", "pending_frozen_retry_omit_digest"):
        orig_st = big_02.stat()
        op_id = str(uuid.uuid4())

        def _aba_extract(*args: Any, **kwargs: Any) -> Any:
            _mutate_tail(big_02, tail_04, orig_st)
            try:
                return orig_extract(*args, **kwargs)
            finally:
                _mutate_tail(big_02, tail_02, orig_st)

        monkeypatch.setattr(store_mod, "extract_artifact_metadata", _aba_extract)
        try:
            if case == "explicit_digest":
                res = store.record_external_delivery(
                    big_02,
                    via="electron_download",
                    op_id=op_id,
                    expected_sha256=sha_02,
                    format_hint="3mf",
                )
                assert res.sha256 == sha_02
            elif case == "pending_frozen_reconcile":
                (store.pending_dir / f"{op_id}.json").write_text(
                    json.dumps(
                        {
                            "protocol": 1,
                            "opId": op_id,
                            "ownership": "external",
                            "via": "electron_download",
                            "sourcePath": str(big_02),
                            "expectedSha256": sha_02,
                            "format": "3mf",
                            "title": "big_aba_reconcile",
                            "createdAt": "2026-12-19T00:00:00.000Z",
                        }
                    ),
                    encoding="utf-8",
                )
                stats = store.reconcile_pending()
                assert stats["reconciled_deliveries"] == 1
                assert stats["unrecoverable_pending"] == 0
            else:
                (store.pending_dir / f"{op_id}.json").write_text(
                    json.dumps(
                        {
                            "protocol": 1,
                            "opId": op_id,
                            "ownership": "external",
                            "via": "electron_download",
                            "sourcePath": str(big_02),
                            "expectedSha256": sha_02,
                            "format": "3mf",
                            "title": "big_aba_omit",
                            "createdAt": "2026-12-19T00:00:00.000Z",
                        }
                    ),
                    encoding="utf-8",
                )
                res = store.record_external_delivery(
                    big_02,
                    via="electron_download",
                    op_id=op_id,
                    expected_sha256=None,
                    format_hint="3mf",
                )
                assert res.sha256 == sha_02
        finally:
            monkeypatch.setattr(store_mod, "extract_artifact_metadata", orig_extract)

        conn = sqlite3.connect(str(store.db_path))
        try:
            row = conn.execute(
                "SELECT a.summary_json, l.sha256 FROM delivery d "
                "JOIN asset a ON a.id = d.asset_id "
                "JOIN location l ON l.id = d.location_id "
                "WHERE d.op_id = ?",
                (op_id,),
            ).fetchone()
        finally:
            conn.close()
        assert row is not None, f"{case}: delivery not recorded"
        summary_data = json.loads(row[0])
        assert row[1] == sha_02
        assert summary_data.get("layerHeightMm") == 0.2, f"{case}: got mismatched layerHeightMm {summary_data}"
        assert list(store.staging_dir.glob(".extsnap-*")) == [], f"{case}: leftover snapshot temp files"


def test_r11_p1_3_retry_digest_conflict_matrix_returns_409_never_500_or_200(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R11 P1-3: All digest mismatch paths (pending A + disk B + pass A/omit; committed A + disk A + pass B)
    MUST return HTTP 409 code='library_object_conflict' (never 500 or 200) for both 356 B and 256 MiB+1 B."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import dependencies as deps
    from api.routers import library as lib_router

    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r11-p1-3-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)
    store = deps.get_library_store()
    assert store is not None

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:4187", "X-Lumina-Library-Token": "r11-p1-3-token"}

    small_a = tmp_path / "small_a.3mf"
    small_b = tmp_path / "small_b.3mf"
    small_a_bytes = _make_padded_layer_3mf("0.2", 356)
    small_b_bytes = _make_padded_layer_3mf("0.4", 356)
    small_a.write_bytes(small_a_bytes)
    small_b.write_bytes(small_b_bytes)
    sha_small_a = hashlib.sha256(small_a_bytes).hexdigest()
    sha_small_b = hashlib.sha256(small_b_bytes).hexdigest()

    big_a = tmp_path / "big_a.3mf"
    big_b = tmp_path / "big_b.3mf"
    sha_big_a = _write_sparse_layer_3mf(big_a, "0.2", 256 * 1024 * 1024 + 1)
    sha_big_b = _write_sparse_layer_3mf(big_b, "0.4", 256 * 1024 * 1024 + 1)

    for label, path_a, sha_a, path_b, sha_b in (
        ("small_356B", small_a, sha_small_a, small_b, sha_small_b),
        ("large_256MiB_plus_1B", big_a, sha_big_a, big_b, sha_big_b),
    ):
        # 1) Pending frozen A, disk file swapped to B -> pass A => 409; omit => 409
        op_pending = str(uuid.uuid4())
        (store.pending_dir / f"{op_pending}.json").write_text(
            json.dumps(
                {
                    "protocol": 1,
                    "opId": op_pending,
                    "ownership": "external",
                    "via": "electron_download",
                    "sourcePath": str(path_b),
                    "expectedSha256": sha_a,
                    "format": "3mf",
                    "title": f"{label}_pending",
                    "createdAt": "2026-12-19T00:00:00.000Z",
                }
            ),
            encoding="utf-8",
        )
        r_pass_a = client.post(
            "/api/library/deliveries/index-external",
            headers=headers,
            json={
                "external_path": str(path_b),
                "via": "electron_download",
                "op_id": op_pending,
                "expected_sha256": sha_a,
                "format_hint": "3mf",
            },
        )
        assert r_pass_a.status_code == 409, f"{label} pass A returned {r_pass_a.status_code}: {r_pass_a.text}"
        assert r_pass_a.json().get("code") == "library_object_conflict"

        r_omit = client.post(
            "/api/library/deliveries/index-external",
            headers=headers,
            json={
                "external_path": str(path_b),
                "via": "electron_download",
                "op_id": op_pending,
                "format_hint": "3mf",
            },
        )
        assert r_omit.status_code == 409, f"{label} omit returned {r_omit.status_code}: {r_omit.text}"
        assert r_omit.json().get("code") == "library_object_conflict"

        # 2) Committed A, disk still A -> pass B => 409; pass A => 200; omit => 200
        op_committed = str(uuid.uuid4())
        r_init = client.post(
            "/api/library/deliveries/index-external",
            headers=headers,
            json={
                "external_path": str(path_a),
                "via": "electron_download",
                "op_id": op_committed,
                "expected_sha256": sha_a,
                "format_hint": "3mf",
            },
        )
        assert r_init.status_code == 200, f"{label} initial commit failed: {r_init.status_code} {r_init.text}"

        r_pass_b = client.post(
            "/api/library/deliveries/index-external",
            headers=headers,
            json={
                "external_path": str(path_a),
                "via": "electron_download",
                "op_id": op_committed,
                "expected_sha256": sha_b,
                "format_hint": "3mf",
            },
        )
        assert r_pass_b.status_code == 409, f"{label} committed+pass B returned {r_pass_b.status_code}: {r_pass_b.text}"
        assert r_pass_b.json().get("code") == "library_object_conflict"

        r_idem_a = client.post(
            "/api/library/deliveries/index-external",
            headers=headers,
            json={
                "external_path": str(path_a),
                "via": "electron_download",
                "op_id": op_committed,
                "expected_sha256": sha_a,
                "format_hint": "3mf",
            },
        )
        assert r_idem_a.status_code == 200

        r_idem_omit = client.post(
            "/api/library/deliveries/index-external",
            headers=headers,
            json={
                "external_path": str(path_a),
                "via": "electron_download",
                "op_id": op_committed,
                "format_hint": "3mf",
            },
        )
        assert r_idem_omit.status_code == 200


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions and symlink check")
def test_r11_p1_5_cache_dir_thumbnails_symlink_0777_and_existing_object_0666_0644(
    tmp_path: Path,
) -> None:
    """R11 P1-5:
    - 0777 cache_dir or thumbnails MUST be rejected on init and archive.
    - Symlinked cache_dir or thumbnails pointing to an outside 0755 dir MUST be rejected
      on both init and archive, leaving the outside dir at 0755 with zero files written.
    - Existing deduplicated canonical object with 0666 MUST be rejected; 0644 MUST be tightened to 0600."""
    import io
    import shutil
    import stat
    import zipfile

    from PIL import Image

    def _make_3mf_with_thumb(tag: str) -> bytes:
        png_buf = io.BytesIO()
        Image.new("RGB", (16, 16), (40, 120, 200)).save(png_buf, format="PNG")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("3D/3dmodel.model", f"<model>{tag}</model>".encode("utf-8"))
            zf.writestr("Auxiliaries/.thumbnails/thumbnail_small.png", png_buf.getvalue())
        return buf.getvalue()

    # 1) Pre-initialize a library to know its library_id, then test 0777 cache_dir and thumbnails on init
    base_root = tmp_path / "lib_init" / "v1"
    base_cache = tmp_path / "cache_init"
    s0 = LibraryStore(base_root, cache_root=base_cache)
    lib_id = s0.library_id
    assert stat.S_IMODE(s0.cache_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(s0.thumbnails_dir.stat().st_mode) == 0o700

    # 0777 cache_dir rejected on init
    os.chmod(s0.cache_dir, 0o777)
    with pytest.raises(LibraryBoundaryError, match="world-writable"):
        LibraryStore(base_root, cache_root=base_cache)
    os.chmod(s0.cache_dir, 0o700)

    # 0777 thumbnails rejected on init
    os.chmod(s0.thumbnails_dir, 0o777)
    with pytest.raises(LibraryBoundaryError, match="world-writable"):
        LibraryStore(base_root, cache_root=base_cache)
    os.chmod(s0.thumbnails_dir, 0o700)

    # 2) Symlinked cache_dir / thumbnails pointing to outside 0755 dir rejected on init AND archive
    for target_kind in ("cache_dir", "thumbnails"):
        outside = tmp_path / f"outside_{target_kind}"
        outside.mkdir(mode=0o755)
        os.chmod(outside, 0o755)

        sym_cache = tmp_path / f"sym_cache_{target_kind}"
        if target_kind == "cache_dir":
            (sym_cache / "library").mkdir(parents=True)
            os.symlink(outside, sym_cache / "library" / lib_id)
        else:
            cdir = sym_cache / "library" / lib_id
            cdir.mkdir(parents=True, mode=0o700)
            os.chmod(cdir, 0o700)
            os.symlink(outside, cdir / "thumbnails")

        with pytest.raises(LibraryBoundaryError):
            LibraryStore(base_root, cache_root=sym_cache)
        assert stat.S_IMODE(outside.stat().st_mode) == 0o755
        assert list(outside.iterdir()) == []

    # Post-init swap of thumbnails to symlink pointing to outside 0755 dir MUST fail archive
    outside_post = tmp_path / "outside_post_thumbs"
    outside_post.mkdir(mode=0o755)
    os.chmod(outside_post, 0o755)
    src_3mf = tmp_path / "with_thumb.3mf"
    src_3mf.write_bytes(_make_3mf_with_thumb("THUMB-1"))
    shutil.rmtree(s0.thumbnails_dir)
    os.symlink(outside_post, s0.thumbnails_dir)
    with pytest.raises(LibraryBoundaryError):
        s0.record_managed_delivery(src_3mf, via="manual_archive", title="thumb_sym_reject")
    assert stat.S_IMODE(outside_post.stat().st_mode) == 0o755
    assert list(outside_post.iterdir()) == []
    # Restore real thumbnails dir for object permission tests
    s0.thumbnails_dir.unlink()
    s0 = LibraryStore(base_root, cache_root=base_cache)

    # 3) Existing deduplicated object: 0666 MUST be rejected; 0644 MUST be tightened to 0600
    first = s0.record_managed_delivery(src_3mf, via="manual_archive", title="orig_1")
    assert first.sha256 is not None
    obj_path = s0.objects_dir / first.sha256[:2] / f"{first.sha256}.3mf"
    assert stat.S_IMODE(obj_path.stat().st_mode) == 0o600

    os.chmod(obj_path, 0o666)
    assert stat.S_IMODE(obj_path.stat().st_mode) == 0o666
    with pytest.raises(LibraryBoundaryError, match="unsafe writable permissions"):
        s0.record_managed_delivery(src_3mf, via="manual_archive", title="dedup_0666_reject")
    assert stat.S_IMODE(obj_path.stat().st_mode) == 0o666

    os.chmod(obj_path, 0o644)
    assert stat.S_IMODE(obj_path.stat().st_mode) == 0o644
    dedup_ok = s0.record_managed_delivery(src_3mf, via="manual_archive", title="dedup_0644_tighten")
    assert dedup_ok.sha256 == first.sha256
    assert stat.S_IMODE(obj_path.stat().st_mode) == 0o600


def test_r12_p1_1_committed_a_coexisting_conflicting_pending_b_409_and_quarantine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R12 P1-1: When opId already committed A and a coexisting offline pending record freezes
    conflicting B (or conflicting path/identity), active retries (passing A, B, or omitting digest)
    MUST return HTTP 409 code='library_object_conflict' and preserve pending, and reconcile_pending
    MUST quarantine pending (unrecoverable_pending == 1, cleared_already_committed == 0) for both
    356 B and 268,435,457 B."""
    import shutil

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import dependencies as deps
    from api.routers import library as lib_router

    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r12-p1-1-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)
    store = deps.get_library_store()
    assert store is not None

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:4187", "X-Lumina-Library-Token": "r12-p1-1-token"}

    def _make_exact_356_3mf(layer_height: str) -> bytes:
        import io
        import zipfile

        model_base = "<model unit='millimeter'><resources/></model>"
        cfg = f'{{"layer_height": "{layer_height}"}}'
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("3D/3dmodel.model", model_base.encode("utf-8"))
            zf.writestr("Metadata/project_settings.config", cfg.encode("utf-8"))
        pad_needed = 356 - len(buf.getvalue())
        assert pad_needed >= 0
        padded_model = f"<model unit='millimeter'><resources/>{' ' * pad_needed}</model>"
        buf2 = io.BytesIO()
        with zipfile.ZipFile(buf2, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("3D/3dmodel.model", padded_model.encode("utf-8"))
            zf.writestr("Metadata/project_settings.config", cfg.encode("utf-8"))
        out = buf2.getvalue()
        assert len(out) == 356
        return out

    small_a_src = tmp_path / "small_a_src.3mf"
    small_b_src = tmp_path / "small_b_src.3mf"
    small_a_bytes = _make_exact_356_3mf("0.2")
    small_b_bytes = _make_exact_356_3mf("0.4")
    small_a_src.write_bytes(small_a_bytes)
    small_b_src.write_bytes(small_b_bytes)
    sha_small_a = hashlib.sha256(small_a_bytes).hexdigest()
    sha_small_b = hashlib.sha256(small_b_bytes).hexdigest()

    big_a_src = tmp_path / "big_a_src.3mf"
    big_b_src = tmp_path / "big_b_src.3mf"
    sha_big_a = _write_sparse_layer_3mf(big_a_src, "0.2", 256 * 1024 * 1024 + 1)
    sha_big_b = _write_sparse_layer_3mf(big_b_src, "0.4", 256 * 1024 * 1024 + 1)
    assert big_a_src.stat().st_size == 268_435_457
    assert big_b_src.stat().st_size == 268_435_457

    for label, src_a, sha_a, src_b, sha_b in (
        ("small_356B", small_a_src, sha_small_a, small_b_src, sha_small_b),
        ("large_268435457B", big_a_src, sha_big_a, big_b_src, sha_big_b),
    ):
        work_path = tmp_path / f"work_{label}.3mf"
        shutil.copyfile(src_a, work_path)
        op_id = str(uuid.uuid4())

        # 1) Commit A
        r_commit = client.post(
            "/api/library/deliveries/index-external",
            headers=headers,
            json={
                "external_path": str(work_path),
                "via": "electron_download",
                "op_id": op_id,
                "expected_sha256": sha_a,
                "format_hint": "3mf",
            },
        )
        assert r_commit.status_code == 200, f"{label} commit A failed: {r_commit.status_code} {r_commit.text}"

        # 2) Swap disk to B, offline pending freezes B with same opId, then restore disk to A
        shutil.copyfile(src_b, work_path)
        pending_file = store.pending_dir / f"{op_id}.json"
        pending_file.write_text(
            json.dumps(
                {
                    "protocol": 1,
                    "opId": op_id,
                    "ownership": "external",
                    "via": "electron_download",
                    "sourcePath": str(work_path),
                    "expectedSha256": sha_b,
                    "format": "3mf",
                    "title": f"{label}_offline_b",
                    "createdAt": "2026-12-19T00:00:00.000Z",
                }
            ),
            encoding="utf-8",
        )
        shutil.copyfile(src_a, work_path)

        # 3) Active retries: pass B, pass A, or omit digest -> ALL MUST return 409 & preserve pending
        for case_name, payload_sha in (
            ("pass_B", sha_b),
            ("pass_A", sha_a),
            ("omit_sha", None),
        ):
            body: dict[str, Any] = {
                "external_path": str(work_path),
                "via": "electron_download",
                "op_id": op_id,
                "format_hint": "3mf",
            }
            if payload_sha is not None:
                body["expected_sha256"] = payload_sha
            resp = client.post("/api/library/deliveries/index-external", headers=headers, json=body)
            assert resp.status_code == 409, f"{label}/{case_name} returned {resp.status_code}: {resp.text}"
            assert resp.json().get("code") == "library_object_conflict"
            assert pending_file.is_file(), f"{label}/{case_name} unexpectedly deleted conflicting pending"

        # 4) Reconcile MUST quarantine the conflicting pending (never delete as already committed)
        stats = store.reconcile_pending()
        assert stats["unrecoverable_pending"] == 1, f"{label} reconcile stats: {stats}"
        assert stats["cleared_already_committed"] == 0, f"{label} reconcile stats: {stats}"
        assert stats["reconciled_deliveries"] == 0, f"{label} reconcile stats: {stats}"
        assert not pending_file.exists()
        quarantined = [p.name for p in store.quarantine_dir.iterdir() if op_id in p.name]
        assert len(quarantined) == 1, f"{label} expected quarantined pending for {op_id}, got {quarantined}"
        committed = store.get_delivery(op_id)
        assert committed is not None and committed.sha256 == sha_a

    # 5) Also verify path conflict (same opId committed A at path1, pending without digest points to path2)
    path_conflict_op = str(uuid.uuid4())
    path_one = tmp_path / "path_one.3mf"
    path_two = tmp_path / "path_two.3mf"
    path_one.write_bytes(small_a_bytes)
    path_two.write_bytes(small_a_bytes)
    r_one = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(path_one),
            "via": "electron_download",
            "op_id": path_conflict_op,
            "expected_sha256": sha_small_a,
            "format_hint": "3mf",
        },
    )
    assert r_one.status_code == 200
    path_pending = store.pending_dir / f"{path_conflict_op}.json"
    path_pending.write_text(
        json.dumps(
            {
                "protocol": 1,
                "opId": path_conflict_op,
                "ownership": "external",
                "via": "electron_download",
                "sourcePath": str(path_two),
                "expectedSha256": None,
                "format": "3mf",
                "title": "path_conflict",
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )
    r_path_retry = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(path_one),
            "via": "electron_download",
            "op_id": path_conflict_op,
            "format_hint": "3mf",
        },
    )
    assert r_path_retry.status_code == 409
    assert r_path_retry.json().get("code") == "library_object_conflict"
    assert path_pending.is_file()

    path_stats = store.reconcile_pending()
    assert path_stats["unrecoverable_pending"] == 1
    assert path_stats["cleared_already_committed"] == 0
    assert not path_pending.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions and symlink check")
def test_r12_p1_2_missing_empty_cache_or_thumbnails_rebuilds_0700_while_rejecting_0777_and_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R12 P1-2: Removing empty thumbnails or empty cache_dir after store init (pure ENOENT)
    MUST safely rebuild 0700 cache directories without failing indexing (200 x2), managed archive,
    or reconcile_pending (recovered 1, unrecoverable 0), while STILL rejecting 0777 and symlinks."""
    import shutil
    import stat

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import dependencies as deps
    from api.routers import library as lib_router

    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r12-p1-2-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)
    store = deps.get_library_store()
    assert store is not None

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:4187", "X-Lumina-Library-Token": "r12-p1-2-token"}

    import io
    import zipfile

    model_base = "<model unit='millimeter'><resources/></model>"
    cfg = '{"layer_height": "0.2"}'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("3D/3dmodel.model", model_base.encode("utf-8"))
        zf.writestr("Metadata/project_settings.config", cfg.encode("utf-8"))
    pad_needed = 356 - len(buf.getvalue())
    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(
            "3D/3dmodel.model",
            f"<model unit='millimeter'><resources/>{' ' * pad_needed}</model>".encode("utf-8"),
        )
        zf.writestr("Metadata/project_settings.config", cfg.encode("utf-8"))
    sample_bytes = buf2.getvalue()
    assert len(sample_bytes) == 356
    sample_sha = hashlib.sha256(sample_bytes).hexdigest()
    ext_file = tmp_path / "ext_356.3mf"
    ext_file.write_bytes(sample_bytes)
    managed_src = tmp_path / "managed_356.3mf"
    managed_src.write_bytes(sample_bytes)

    def _remove_cache(mode: str) -> None:
        if store.thumbnails_dir.exists():
            store.thumbnails_dir.rmdir()
        if mode == "cache_dir" and store.cache_dir.exists():
            store.cache_dir.rmdir()

    for mode in ("thumbnails", "cache_dir"):
        # 1) Remove empty dir -> two consecutive HTTP external index calls MUST both return 200
        _remove_cache(mode)
        for idx in range(2):
            r_idx = client.post(
                "/api/library/deliveries/index-external",
                headers=headers,
                json={
                    "external_path": str(ext_file),
                    "via": "electron_download",
                    "op_id": str(uuid.uuid4()),
                    "expected_sha256": sample_sha,
                    "format_hint": "3mf",
                },
            )
            assert r_idx.status_code == 200, f"{mode} index #{idx} failed: {r_idx.status_code} {r_idx.text}"
            assert stat.S_IMODE(store.cache_dir.stat().st_mode) == 0o700
            assert stat.S_IMODE(store.thumbnails_dir.stat().st_mode) == 0o700

        # 2) Remove empty dir -> managed archive MUST succeed and rebuild 0700 dirs
        _remove_cache(mode)
        archived = store.record_managed_delivery(
            managed_src,
            via="manual_archive",
            title=f"archive_after_remove_{mode}",
        )
        assert archived.sha256 == sample_sha
        assert stat.S_IMODE(store.cache_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(store.thumbnails_dir.stat().st_mode) == 0o700

        # 3) Remove empty dir -> reconcile_pending MUST recover 1, unrecoverable 0
        _remove_cache(mode)
        rec_op = str(uuid.uuid4())
        (store.pending_dir / f"{rec_op}.json").write_text(
            json.dumps(
                {
                    "protocol": 1,
                    "opId": rec_op,
                    "ownership": "external",
                    "via": "electron_download",
                    "sourcePath": str(ext_file),
                    "expectedSha256": sample_sha,
                    "format": "3mf",
                    "title": f"reconcile_after_remove_{mode}",
                    "createdAt": "2026-12-19T00:00:00.000Z",
                }
            ),
            encoding="utf-8",
        )
        stats = store.reconcile_pending()
        assert stats["reconciled_deliveries"] == 1, f"{mode} reconcile stats: {stats}"
        assert stats["unrecoverable_pending"] == 0, f"{mode} reconcile stats: {stats}"
        assert stat.S_IMODE(store.cache_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(store.thumbnails_dir.stat().st_mode) == 0o700

    # 4) Verify 0777 and symlinked cache_dir / thumbnails are STILL 100% rejected
    os.chmod(store.thumbnails_dir, 0o777)
    with pytest.raises(LibraryBoundaryError, match="world-writable"):
        store.record_managed_delivery(managed_src, via="manual_archive", title="reject_0777_thumbs")
    os.chmod(store.thumbnails_dir, 0o700)

    os.chmod(store.cache_dir, 0o777)
    with pytest.raises(LibraryBoundaryError, match="world-writable"):
        store.record_managed_delivery(managed_src, via="manual_archive", title="reject_0777_cache")
    os.chmod(store.cache_dir, 0o700)

    outside = tmp_path / "outside_r12"
    outside.mkdir(mode=0o755)
    os.chmod(outside, 0o755)
    shutil.rmtree(store.thumbnails_dir)
    os.symlink(outside, store.thumbnails_dir)
    with pytest.raises(LibraryBoundaryError):
        store.record_managed_delivery(managed_src, via="manual_archive", title="reject_symlink_thumbs")
    assert stat.S_IMODE(outside.stat().st_mode) == 0o755
    assert list(outside.iterdir()) == []
    store.thumbnails_dir.unlink()

    shutil.rmtree(store.cache_dir)
    os.symlink(outside, store.cache_dir)
    with pytest.raises(LibraryBoundaryError):
        store.record_managed_delivery(managed_src, via="manual_archive", title="reject_symlink_cache")
    assert stat.S_IMODE(outside.stat().st_mode) == 0o755
    assert list(outside.iterdir()) == []


def test_r13_p1_1_digestless_conflicting_pending_reconcile_quarantines_both_sizes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R13 P1-1: When opId already committed A and a coexisting digest-less offline pending
    record (expectedSha256=None) carries conflicting sourceIdentity (same inode & size,
    different headSha256/mtimeNs), reconcile_pending MUST open the source handle, verify full
    sourceIdentity, and quarantine the pending (unrecoverable_pending == 1,
    cleared_already_committed == 0) for both 356 B and 268,435,457 B."""
    import io
    import zipfile

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import dependencies as deps
    from api.routers import library as lib_router

    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r13-p1-1-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)
    store = deps.get_library_store()
    assert store is not None

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:4187", "X-Lumina-Library-Token": "r13-p1-1-token"}

    def _make_exact_356_3mf(layer_height: str) -> bytes:
        model_base = "<model unit='millimeter'><resources/></model>"
        cfg = f'{{"layer_height": "{layer_height}"}}'
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("3D/3dmodel.model", model_base.encode("utf-8"))
            zf.writestr("Metadata/project_settings.config", cfg.encode("utf-8"))
        pad_needed = 356 - len(buf.getvalue())
        assert pad_needed >= 0
        padded_model = f"<model unit='millimeter'><resources/>{' ' * pad_needed}</model>"
        buf2 = io.BytesIO()
        with zipfile.ZipFile(buf2, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("3D/3dmodel.model", padded_model.encode("utf-8"))
            zf.writestr("Metadata/project_settings.config", cfg.encode("utf-8"))
        out = buf2.getvalue()
        assert len(out) == 356
        return out

    def _overwrite_in_place(dst: Path, src: Path) -> None:
        """Overwrite *dst* in-place preserving its inode."""
        with open(src, "rb") as rf, open(dst, "r+b") as wf:
            wf.seek(0)
            while True:
                chunk = rf.read(1024 * 1024)
                if not chunk:
                    break
                wf.write(chunk)
            wf.truncate()
            wf.flush()

    def _capture_source_identity(path: Path) -> dict[str, Any]:
        st = path.stat()
        with open(path, "rb") as fh:
            head = fh.read(min(st.st_size, 64 * 1024))
        return {
            "dev": st.st_dev,
            "ino": st.st_ino,
            "size": st.st_size,
            "mtimeNs": str(st.st_mtime_ns),
            "headSampleBytes": len(head),
            "headSha256": hashlib.sha256(head).hexdigest().lower(),
        }

    small_a_src = tmp_path / "r13_small_a.3mf"
    small_b_src = tmp_path / "r13_small_b.3mf"
    small_a_bytes = _make_exact_356_3mf("0.2")
    small_b_bytes = _make_exact_356_3mf("0.4")
    small_a_src.write_bytes(small_a_bytes)
    small_b_src.write_bytes(small_b_bytes)
    sha_small_a = hashlib.sha256(small_a_bytes).hexdigest()
    sha_small_b = hashlib.sha256(small_b_bytes).hexdigest()

    big_a_src = tmp_path / "r13_big_a.3mf"
    big_b_src = tmp_path / "r13_big_b.3mf"
    sha_big_a = _write_sparse_layer_3mf(big_a_src, "0.2", 256 * 1024 * 1024 + 1)
    sha_big_b = _write_sparse_layer_3mf(big_b_src, "0.4", 256 * 1024 * 1024 + 1)

    for label, src_a, sha_a, src_b, sha_b in (
        ("small_356B", small_a_src, sha_small_a, small_b_src, sha_small_b),
        ("large_268435457B", big_a_src, sha_big_a, big_b_src, sha_big_b),
    ):
        work_path = tmp_path / f"r13_work_{label}.3mf"
        work_path.write_bytes(b"")
        _overwrite_in_place(work_path, src_a)
        orig_st = work_path.stat()
        orig_ino = orig_st.st_ino
        orig_atime_ns = orig_st.st_atime_ns
        orig_mtime_ns = orig_st.st_mtime_ns
        op_id = str(uuid.uuid4())

        # 1) Commit A
        r_commit = client.post(
            "/api/library/deliveries/index-external",
            headers=headers,
            json={
                "external_path": str(work_path),
                "via": "electron_download",
                "op_id": op_id,
                "expected_sha256": sha_a,
                "format_hint": "3mf",
            },
        )
        assert r_commit.status_code == 200, f"{label} commit A failed: {r_commit.text}"

        # 2) In-place swap to equal-length B (same inode!), capture B's sourceIdentity,
        #    write digest-less pending (expectedSha256=None), then restore A & orig mtimeNs!
        _overwrite_in_place(work_path, src_b)
        assert work_path.stat().st_ino == orig_ino
        b_identity = _capture_source_identity(work_path)

        pending_file = store.pending_dir / f"{op_id}.json"
        pending_payload_text = json.dumps(
            {
                "protocol": 1,
                "opId": op_id,
                "ownership": "external",
                "via": "electron_download",
                "sourcePath": str(work_path),
                "expectedSha256": None,
                "sourceIdentity": b_identity,
                "format": "3mf",
                "title": f"{label}_digestless_b",
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        )
        pending_file.write_text(pending_payload_text, encoding="utf-8")

        _overwrite_in_place(work_path, src_a)
        os.utime(work_path, ns=(orig_atime_ns, orig_mtime_ns))
        assert work_path.stat().st_ino == orig_ino
        assert work_path.stat().st_mtime_ns == orig_mtime_ns

        # 3) Active retries (pass A, pass B, omit digest) -> ALL 409 & preserve pending
        for case_name, payload_sha in (("pass_A", sha_a), ("pass_B", sha_b), ("omit_sha", None)):
            body: dict[str, Any] = {
                "external_path": str(work_path),
                "via": "electron_download",
                "op_id": op_id,
                "format_hint": "3mf",
            }
            if payload_sha is not None:
                body["expected_sha256"] = payload_sha
            resp = client.post("/api/library/deliveries/index-external", headers=headers, json=body)
            assert resp.status_code == 409, f"{label}/{case_name} got {resp.status_code}: {resp.text}"
            assert resp.json().get("code") == "library_object_conflict"
            assert pending_file.read_text(encoding="utf-8") == pending_payload_text

        # 4) Reconcile MUST open source fd, detect sourceIdentity conflict, and quarantine!
        stats = store.reconcile_pending()
        assert stats["unrecoverable_pending"] == 1, f"{label} reconcile stats: {stats}"
        assert stats["cleared_already_committed"] == 0, f"{label} reconcile stats: {stats}"
        assert stats["reconciled_deliveries"] == 0, f"{label} reconcile stats: {stats}"
        assert not pending_file.exists()
        quarantined = [p for p in store.quarantine_dir.iterdir() if op_id in p.name]
        assert len(quarantined) == 1
        assert quarantined[0].read_text(encoding="utf-8") == pending_payload_text
        committed = store.get_delivery(op_id)
        assert committed is not None and committed.sha256 == sha_a


def test_r13_p1_2_concurrent_cross_process_pending_published_during_retry_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R13 P1-2: When retrying an already-committed opId where no pending existed on initial
    check, if an independent process (Node/Electron) publishes a conflicting pending B with the
    same opId during _hash_open_fd, the retry MUST NOT blindly unlink by filename — it MUST
    detect the newly published conflicting pending, return HTTP 409, and preserve pending B."""
    import shutil
    import subprocess

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import dependencies as deps
    from api.routers import library as lib_router
    from core.library import store as store_mod

    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r13-p1-2-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)
    store = deps.get_library_store()
    assert store is not None

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:4187", "X-Lumina-Library-Token": "r13-p1-2-token"}

    big_a_src = tmp_path / "r13_p12_a.3mf"
    big_b_src = tmp_path / "r13_p12_b.3mf"
    sha_a = _write_sparse_layer_3mf(big_a_src, "0.2", 256 * 1024 * 1024 + 1)
    sha_b = _write_sparse_layer_3mf(big_b_src, "0.4", 256 * 1024 * 1024 + 1)

    work_path = tmp_path / "r13_p12_work.3mf"
    shutil.copyfile(big_a_src, work_path)
    op_id = str(uuid.uuid4())

    # 1) Commit A
    r_commit = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "expected_sha256": sha_a,
            "format_hint": "3mf",
        },
    )
    assert r_commit.status_code == 200, r_commit.text

    # 2) Swap to B to capture B's sourceIdentity, then restore A
    shutil.copyfile(big_b_src, work_path)
    st_b = work_path.stat()
    with open(work_path, "rb") as fh:
        head_b = fh.read(64 * 1024)
    b_identity = {
        "dev": st_b.st_dev,
        "ino": st_b.st_ino,
        "size": st_b.st_size,
        "mtimeNs": str(st_b.st_mtime_ns),
        "headSampleBytes": len(head_b),
        "headSha256": hashlib.sha256(head_b).hexdigest().lower(),
    }
    shutil.copyfile(big_a_src, work_path)

    pending_file = store.pending_dir / f"{op_id}.json"
    assert not pending_file.exists()

    pending_b_payload = json.dumps(
        {
            "protocol": 1,
            "opId": op_id,
            "ownership": "external",
            "via": "electron_download",
            "sourcePath": str(work_path),
            "expectedSha256": sha_b,
            "sourceIdentity": b_identity,
            "format": "3mf",
            "title": "concurrent_node_pending_b",
            "createdAt": "2026-12-19T00:00:00.000Z",
        }
    )

    # 3) During _hash_open_fd on retry A, spawn an independent Node process to atomically
    #    publish conflicting pending B to pending/<op_id>.json
    orig_hash_open_fd = store_mod._hash_open_fd
    published_once = {"done": False}
    node_bin = shutil.which("node")

    def _hash_with_concurrent_publish(fd: int, *, max_bytes: int | None = None) -> tuple[str | None, int]:
        res = orig_hash_open_fd(fd, max_bytes=max_bytes)
        if not published_once["done"]:
            published_once["done"] = True
            if node_bin:
                js = (
                    "const fs = require('fs'); const path = require('path');"
                    "const dst = process.argv[1]; const payload = process.argv[2];"
                    "const tmp = dst + '.node.' + process.pid + '.tmp';"
                    "fs.writeFileSync(tmp, payload, { mode: 0o600 });"
                    "fs.renameSync(tmp, dst);"
                )
                subprocess.run([node_bin, "-e", js, str(pending_file), pending_b_payload], check=True)
            else:
                tmp_p = pending_file.with_suffix(".json.sub.tmp")
                tmp_p.write_text(pending_b_payload, encoding="utf-8")
                os.replace(tmp_p, pending_file)
            assert pending_file.is_file()
        return res

    monkeypatch.setattr(store_mod, "_hash_open_fd", _hash_with_concurrent_publish)

    r_retry = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "expected_sha256": sha_a,
            "format_hint": "3mf",
        },
    )
    assert published_once["done"] is True
    assert r_retry.status_code == 409, f"Expected 409 on concurrent pending B, got {r_retry.status_code}: {r_retry.text}"
    assert r_retry.json().get("code") == "library_object_conflict"
    assert pending_file.is_file(), "Concurrently published pending B was unexpectedly deleted!"
    assert pending_file.read_text(encoding="utf-8") == pending_b_payload
    assert list(store.quarantine_dir.iterdir()) == []
    committed = store.get_delivery(op_id)
    assert committed is not None and committed.sha256 == sha_a

    # 4) Also verify _remove_pending_record refuses to delete when (dev, ino) has changed
    st_b_pending = pending_file.stat()
    removed_wrong_id = store._remove_pending_record(
        op_id,
        expected_file_identity=(st_b_pending.st_dev, st_b_pending.st_ino + 999999),
    )
    assert removed_wrong_id is False
    assert pending_file.is_file()


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions and symlink check")
def test_r13_p1_3_two_process_cache_rebuild_and_cache_error_preserves_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R13 P1-3:
    1) Two processes open the same library first -> empty thumbnails or cache_dir removed ->
       child process indexes and rebuilds 0700 dirs -> original process MUST sync cache dir
       identities and succeed on reconcile_pending (recovered 1, unrecoverable 0), HTTP 200
       indexing (x2), and managed archive.
    2) When cache_dir/thumbnails has an unsafe environment error (0777 or outside symlink),
       reconcile_pending MUST defer (never quarantine) valid pending records so they recover
       once the cache directory is restored, while 0777 and symlinks remain 100% rejected."""
    import io
    import shutil
    import stat
    import subprocess
    import zipfile

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import dependencies as deps
    from api.routers import library as lib_router

    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r13-p1-3-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)

    # Process 1 opens the library first (caching old dev/ino in memory)
    store = deps.get_library_store()
    assert store is not None

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:4187", "X-Lumina-Library-Token": "r13-p1-3-token"}

    def _make_356_3mf(tag: str) -> bytes:
        cfg = f'{{"tag": "{tag}"}}'
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("3D/3dmodel.model", b"<model unit='millimeter'><resources/></model>")
            zf.writestr("Metadata/project_settings.config", cfg.encode("utf-8"))
        pad = 356 - len(buf.getvalue())
        assert pad >= 0
        buf2 = io.BytesIO()
        with zipfile.ZipFile(buf2, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("3D/3dmodel.model", f"<model unit='millimeter'><resources/>{' ' * pad}</model>".encode("utf-8"))
            zf.writestr("Metadata/project_settings.config", cfg.encode("utf-8"))
        out = buf2.getvalue()
        assert len(out) == 356
        return out

    sample_bytes = _make_356_3mf("p13")
    sample_sha = hashlib.sha256(sample_bytes).hexdigest()
    ext_file = tmp_path / "ext_r13_p13.3mf"
    ext_file.write_bytes(sample_bytes)
    managed_src = tmp_path / "managed_r13_p13.3mf"
    managed_src.write_bytes(sample_bytes)

    child_script = (
        "import sys, os; from pathlib import Path\n"
        "from core.library.store import LibraryStore\n"
        "lib_root = Path(sys.argv[1]); cache_root = Path(sys.argv[2]); ext_path = Path(sys.argv[3]); mode = sys.argv[4]\n"
        "s2 = LibraryStore(root=lib_root, cache_root=cache_root)\n"
        "if s2.thumbnails_dir.exists(): s2.thumbnails_dir.rmdir()\n"
        "if mode == 'cache_dir' and s2.cache_dir.exists(): s2.cache_dir.rmdir()\n"
        "s2.record_external_delivery(ext_path, via='electron_download', format_hint='3mf')\n"
    )

    for mode in ("thumbnails", "cache_dir"):
        # Child process opens the same library FIRST, removes empty cache/thumbnails dir,
        # and indexes a file to rebuild both dirs with 0700 (new dev/ino!)
        env = dict(os.environ)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
        subprocess.run(
            [sys.executable, "-c", child_script, str(lib_root), str(cache_root), str(ext_file), mode],
            check=True,
            env=env,
        )
        assert stat.S_IMODE(store.cache_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(store.thumbnails_dir.stat().st_mode) == 0o700

        # Original process reconciles a valid 356 B pending -> MUST recover 1, unrecoverable 0
        rec_op = str(uuid.uuid4())
        (store.pending_dir / f"{rec_op}.json").write_text(
            json.dumps(
                {
                    "protocol": 1,
                    "opId": rec_op,
                    "ownership": "external",
                    "via": "electron_download",
                    "sourcePath": str(ext_file),
                    "expectedSha256": sample_sha,
                    "format": "3mf",
                    "title": f"two_proc_reconcile_{mode}",
                    "createdAt": "2026-12-19T00:00:00.000Z",
                }
            ),
            encoding="utf-8",
        )
        stats = store.reconcile_pending()
        assert stats["reconciled_deliveries"] == 1, f"{mode} reconcile stats: {stats}"
        assert stats["unrecoverable_pending"] == 0, f"{mode} reconcile stats: {stats}"

        # Original process indexes twice -> BOTH HTTP 200
        for idx in range(2):
            resp = client.post(
                "/api/library/deliveries/index-external",
                headers=headers,
                json={
                    "external_path": str(ext_file),
                    "via": "electron_download",
                    "op_id": str(uuid.uuid4()),
                    "expected_sha256": sample_sha,
                    "format_hint": "3mf",
                    "title": f"two_proc_idx_{mode}_{idx}",
                },
            )
            assert resp.status_code == 200, f"{mode} idx#{idx}: {resp.status_code} {resp.text}"

        # Original process managed archive -> succeeds
        archived = store.record_managed_delivery(
            managed_src,
            via="manual_archive",
            title=f"two_proc_archive_{mode}",
        )
        assert archived.sha256 == sample_sha

    # Part 2: Cache anomaly (0777 or symlink) MUST defer valid pending (NEVER quarantine!)
    # and recover cleanly once fixed, while still rejecting 0777 and outside symlinks.
    defer_op = str(uuid.uuid4())
    defer_pending = store.pending_dir / f"{defer_op}.json"
    defer_pending.write_text(
        json.dumps(
            {
                "protocol": 1,
                "opId": defer_op,
                "ownership": "external",
                "via": "electron_download",
                "sourcePath": str(ext_file),
                "expectedSha256": sample_sha,
                "format": "3mf",
                "title": "defer_during_cache_error",
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )
    os.chmod(store.thumbnails_dir, 0o777)
    try:
        err_stats = store.reconcile_pending()
        assert err_stats["deferred_transient"] == 1, f"Expected deferred_transient=1, got {err_stats}"
        assert err_stats["unrecoverable_pending"] == 0, f"Valid pending was wrongly quarantined: {err_stats}"
        assert err_stats["reconciled_deliveries"] == 0
        assert defer_pending.is_file(), "Valid pending must remain in pending/ while cache dir is unsafe"
    finally:
        os.chmod(store.thumbnails_dir, 0o700)

    rec_after_fix = store.reconcile_pending()
    assert rec_after_fix["reconciled_deliveries"] == 1, f"Expected recovery after cache fix: {rec_after_fix}"
    assert rec_after_fix["unrecoverable_pending"] == 0
    assert not defer_pending.exists()

    # Symlink to outside 0755 dir: rejected AND preserves valid pending
    outside = tmp_path / "outside_r13"
    outside.mkdir(mode=0o755)
    os.chmod(outside, 0o755)
    sym_op = str(uuid.uuid4())
    sym_pending = store.pending_dir / f"{sym_op}.json"
    sym_pending.write_text(
        json.dumps(
            {
                "protocol": 1,
                "opId": sym_op,
                "ownership": "external",
                "via": "electron_download",
                "sourcePath": str(ext_file),
                "expectedSha256": sample_sha,
                "format": "3mf",
                "title": "defer_during_symlink_cache",
                "createdAt": "2026-12-19T00:00:00.000Z",
            }
        ),
        encoding="utf-8",
    )
    shutil.rmtree(store.thumbnails_dir)
    os.symlink(outside, store.thumbnails_dir)
    try:
        sym_stats = store.reconcile_pending()
        assert sym_stats["deferred_transient"] == 1
        assert sym_stats["unrecoverable_pending"] == 0
        assert sym_pending.is_file()
        with pytest.raises(LibraryBoundaryError):
            store.record_managed_delivery(managed_src, via="manual_archive", title="reject_r13_symlink")
        assert stat.S_IMODE(outside.stat().st_mode) == 0o755
        assert list(outside.iterdir()) == []
    finally:
        store.thumbnails_dir.unlink()

    rec_after_unlink = store.reconcile_pending()
    # Both the deferred external pending AND the managed delivery interrupted by the symlinked
    # thumbnails dir are recovered cleanly once the symlink is removed!
    assert rec_after_unlink["reconciled_deliveries"] == 2
    assert rec_after_unlink["unrecoverable_pending"] == 0
    assert not sym_pending.exists()
    assert stat.S_IMODE(store.thumbnails_dir.stat().st_mode) == 0o700


def _write_sized_stl_variant(path: Path, target_size: int, tag: bytes) -> tuple[str, str, int]:
    """Create a regular file of exact *target_size* bytes with distinct header *tag*.

    Returns ``(full_sha256, head_sha256, head_sample_bytes)``.
    """
    assert target_size >= 356
    header = (b"solid r13_" + tag + b"\n" + (tag * 16) + b"\n").ljust(356, b" ")
    with open(path, "wb") as fh:
        fh.write(header)
        if target_size > len(header):
            fh.seek(target_size - 1)
            fh.write(tag[:1])
    assert path.stat().st_size == target_size
    full_h = hashlib.sha256()
    head_h = hashlib.sha256()
    head_rem = min(target_size, 64 * 1024)
    head_len = 0
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            full_h.update(chunk)
            if head_rem > 0:
                take = min(len(chunk), head_rem)
                head_h.update(chunk[:take])
                head_rem -= take
                head_len += take
    return full_h.hexdigest(), head_h.hexdigest(), head_len


def _publish_pending_via_node(pending_file: Path, payload_json: str) -> tuple[int, int]:
    """Atomically publish *payload_json* to *pending_file* via an independent Node process."""
    import shutil

    node_bin = shutil.which("node")
    if node_bin:
        js = (
            "const fs = require('fs');"
            "const dst = process.argv[1]; const payload = process.argv[2];"
            "const tmp = dst + '.node.' + process.pid + '.' + Date.now() + '.tmp';"
            "fs.writeFileSync(tmp, payload, { mode: 0o600 });"
            "fs.renameSync(tmp, dst);"
        )
        subprocess.run([node_bin, "-e", js, str(pending_file), payload_json], check=True)
    else:
        tmp_p = pending_file.with_suffix(".json.sub.tmp")
        tmp_p.write_text(payload_json, encoding="utf-8")
        os.replace(tmp_p, pending_file)
    st = pending_file.lstat()
    return st.st_dev, st.st_ino


@pytest.mark.parametrize("file_size", [356, 268_435_457])
def test_r13_p1_1_single_pass_head_and_disk_reverify_blocks_digestless_pending_b(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_size: int,
) -> None:
    """R13 P1-1: Single-pass _hash_open_fd binds full_sha256 + head_sha256 together and
    re-verifies current disk digest before cleaning a concurrently published digestless
    pending B (even when B is written in-place with equal length and restored mtimeNs)."""
    import api.dependencies as deps
    import api.routers.library as lib_router
    import core.library.store as store_mod
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    lib_root = tmp_path / f"lib_p1_1_{file_size}" / "v1"
    cache_root = tmp_path / f"cache_p1_1_{file_size}"
    store = LibraryStore(lib_root, cache_root=cache_root)

    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r13-p1-1-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:5173", "X-Lumina-Library-Token": "r13-p1-1-token"}

    work_path = tmp_path / f"sample_p1_1_{file_size}.stl"
    sha_a, head_a, head_len_a = _write_sized_stl_variant(work_path, file_size, b"AAAA")
    assert head_len_a == min(file_size, 64 * 1024)
    orig_st = work_path.stat()

    op_id = str(uuid.uuid4())
    r1 = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "expected_sha256": sha_a,
            "format_hint": "stl",
        },
    )
    assert r1.status_code == 200, r1.text
    assert store.get_delivery(op_id).sha256 == sha_a

    # Prepare equal-length B head bytes to overwrite in-place while restoring orig_st mtimeNs
    b_header = (b"solid r13_" + b"BBBB" + b"\n" + (b"BBBB" * 16) + b"\n").ljust(356, b" ")
    pending_file = store.pending_dir / f"{op_id}.json"
    injected: dict[str, Any] = {"done": False, "payload": None, "identity": None}

    orig_hash_open_fd = store_mod._hash_open_fd

    def _hash_with_inplace_b_and_digestless_pending(
        fd: int, *, max_bytes: int | None = None
    ) -> Any:
        res = orig_hash_open_fd(fd, max_bytes=max_bytes)
        if not injected["done"]:
            injected["done"] = True
            # In-place equal-length overwrite with B + restore original mtimeNs (same dev/ino/size/mtimeNs)
            with open(work_path, "r+b") as fh:
                fh.seek(0)
                fh.write(b_header)
                fh.flush()
                os.fsync(fh.fileno())
            os.utime(work_path, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
            b_st = work_path.stat()
            assert (b_st.st_dev, b_st.st_ino) == (orig_st.st_dev, orig_st.st_ino)
            assert b_st.st_size == orig_st.st_size == file_size
            assert b_st.st_mtime_ns == orig_st.st_mtime_ns

            with open(work_path, "rb") as fh:
                b_head_bytes = fh.read(min(file_size, 64 * 1024))
            b_head_sha = hashlib.sha256(b_head_bytes).hexdigest()
            assert b_head_sha != head_a

            payload_b = json.dumps(
                {
                    "protocol": 1,
                    "opId": op_id,
                    "ownership": "external",
                    "via": "electron_download",
                    "sourcePath": str(work_path.resolve()),
                    "expectedSha256": None,
                    "bytes": file_size,
                    "sourceFileId": f"{b_st.st_dev}:{b_st.st_ino}",
                    "sourceIdentity": {
                        "size": int(b_st.st_size),
                        "mtimeMs": float(b_st.st_mtime * 1000.0),
                        "mtimeNs": str(b_st.st_mtime_ns),
                        "ino": str(b_st.st_ino),
                        "dev": str(b_st.st_dev),
                        "headSampleBytes": len(b_head_bytes),
                        "headSha256": b_head_sha,
                    },
                    "format": "stl",
                    "title": f"digestless_b_{file_size}",
                    "createdAt": "2026-12-19T00:00:00.000Z",
                }
            )
            injected["payload"] = payload_b
            injected["identity"] = _publish_pending_via_node(pending_file, payload_b)
        return res

    monkeypatch.setattr(store_mod, "_hash_open_fd", _hash_with_inplace_b_and_digestless_pending)

    r_retry = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "expected_sha256": sha_a,
            "format_hint": "stl",
        },
    )
    assert injected["done"] is True
    assert r_retry.status_code == 409, f"Expected 409 conflict, got {r_retry.status_code}: {r_retry.text}"
    assert r_retry.json().get("code") == "library_object_conflict"
    assert pending_file.is_file(), "Conflicting digestless pending B must be preserved"
    assert pending_file.read_text(encoding="utf-8") == injected["payload"]
    post_st = pending_file.lstat()
    assert (post_st.st_dev, post_st.st_ino) == injected["identity"]
    assert list(store.quarantine_dir.iterdir()) == []
    assert store.get_delivery(op_id).sha256 == sha_a


@pytest.mark.parametrize("file_size", [356, 268_435_457])
def test_r13_p1_2_first_publish_exclusive_preserves_concurrent_pending_b(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_size: int,
) -> None:
    """R13 P1-2: First pending publish (external index AND managed archive) MUST use
    atomic exclusive link+unlink rather than safe_replace_in_dirs/os.replace, so a
    concurrently published conflicting pending B is never overwritten or deleted."""
    import api.dependencies as deps
    import api.routers.library as lib_router
    import core.library.store as store_mod
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    lib_root = tmp_path / f"lib_p1_2_{file_size}" / "v1"
    cache_root = tmp_path / f"cache_p1_2_{file_size}"
    store = LibraryStore(lib_root, cache_root=cache_root)

    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r13-p1-2-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:5173", "X-Lumina-Library-Token": "r13-p1-2-token"}

    # --- Path 1: First external index ---
    ext_path = tmp_path / f"ext_p1_2_{file_size}.stl"
    sha_b, head_b, head_len_b = _write_sized_stl_variant(ext_path, file_size, b"BBBB")
    b_st = ext_path.stat()
    sha_a, _, _ = _write_sized_stl_variant(ext_path, file_size, b"AAAA")
    assert sha_a != sha_b

    op_ext = str(uuid.uuid4())
    pending_ext = store.pending_dir / f"{op_ext}.json"
    pending_ext_b = json.dumps(
        {
            "protocol": 1,
            "opId": op_ext,
            "ownership": "external",
            "via": "electron_download",
            "sourcePath": str(ext_path.resolve()),
            "expectedSha256": sha_b,
            "bytes": file_size,
            "sourceFileId": f"{b_st.st_dev}:{b_st.st_ino}",
            "sourceIdentity": {
                "size": int(b_st.st_size),
                "mtimeMs": float(b_st.st_mtime * 1000.0),
                "mtimeNs": str(b_st.st_mtime_ns),
                "ino": str(b_st.st_ino),
                "dev": str(b_st.st_dev),
                "headSampleBytes": head_len_b,
                "headSha256": head_b,
            },
            "format": "stl",
            "title": f"race_ext_b_{file_size}",
            "createdAt": "2026-12-19T00:00:00.000Z",
        }
    )

    orig_safe_link = store_mod.safe_link_in_dirs
    race_ext_state: dict[str, Any] = {"done": False, "identity": None}

    def _link_hook_ext(
        src_dir: Path,
        src_name: str,
        dst_dir: Path,
        dst_name: str,
        *,
        root: Path,
        src_identity: tuple[int, int] | None = None,
        dst_identity: tuple[int, int] | None = None,
    ) -> None:
        if not race_ext_state["done"] and dst_name == f"{op_ext}.json":
            race_ext_state["done"] = True
            race_ext_state["identity"] = _publish_pending_via_node(pending_ext, pending_ext_b)
        return orig_safe_link(
            src_dir,
            src_name,
            dst_dir,
            dst_name,
            root=root,
            src_identity=src_identity,
            dst_identity=dst_identity,
        )

    monkeypatch.setattr(store_mod, "safe_link_in_dirs", _link_hook_ext)

    r_ext = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(ext_path),
            "via": "electron_download",
            "op_id": op_ext,
            "expected_sha256": sha_a,
            "format_hint": "stl",
        },
    )
    assert race_ext_state["done"] is True
    assert r_ext.status_code == 409, f"Expected 409, got {r_ext.status_code}: {r_ext.text}"
    assert r_ext.json().get("code") == "library_object_conflict"
    assert pending_ext.is_file(), "Conflicting external pending B must be preserved"
    assert pending_ext.read_text(encoding="utf-8") == pending_ext_b
    ext_post_st = pending_ext.lstat()
    assert (ext_post_st.st_dev, ext_post_st.st_ino) == race_ext_state["identity"]
    assert list(store.pending_dir.glob("*.tmp")) == []
    assert list(store.quarantine_dir.iterdir()) == []
    assert store.get_delivery(op_ext) is None

    # --- Path 2: First managed archive ---
    managed_src = tmp_path / f"managed_p1_2_{file_size}.stl"
    _write_sized_stl_variant(managed_src, file_size, b"AAAA")
    op_mgr = str(uuid.uuid4())
    pending_mgr = store.pending_dir / f"{op_mgr}.json"
    pending_mgr_b = json.dumps(
        {
            "protocol": 1,
            "opId": op_mgr,
            "ownership": "external",
            "via": "electron_download",
            "sourcePath": str(ext_path.resolve()),
            "expectedSha256": sha_b,
            "bytes": file_size,
            "format": "stl",
            "title": f"race_mgr_b_{file_size}",
            "createdAt": "2026-12-19T00:00:00.000Z",
        }
    )

    race_mgr_state: dict[str, Any] = {"done": False, "identity": None}

    def _link_hook_mgr(
        src_dir: Path,
        src_name: str,
        dst_dir: Path,
        dst_name: str,
        *,
        root: Path,
        src_identity: tuple[int, int] | None = None,
        dst_identity: tuple[int, int] | None = None,
    ) -> None:
        if not race_mgr_state["done"] and dst_name == f"{op_mgr}.json":
            race_mgr_state["done"] = True
            race_mgr_state["identity"] = _publish_pending_via_node(pending_mgr, pending_mgr_b)
        return orig_safe_link(
            src_dir,
            src_name,
            dst_dir,
            dst_name,
            root=root,
            src_identity=src_identity,
            dst_identity=dst_identity,
        )

    monkeypatch.setattr(store_mod, "safe_link_in_dirs", _link_hook_mgr)

    with pytest.raises(LibraryObjectConflictError):
        store.record_managed_delivery(
            managed_src,
            via="manual_archive",
            op_id=op_mgr,
            format_hint="stl",
            title=f"managed_a_{file_size}",
        )
    assert race_mgr_state["done"] is True
    assert pending_mgr.is_file(), "Conflicting pending B must be preserved on managed archive race"
    assert pending_mgr.read_text(encoding="utf-8") == pending_mgr_b
    mgr_post_st = pending_mgr.lstat()
    assert (mgr_post_st.st_dev, mgr_post_st.st_ino) == race_mgr_state["identity"]
    assert list(store.pending_dir.glob("*.tmp")) == []
    assert list(store.quarantine_dir.iterdir()) == []
    assert store.get_delivery(op_mgr) is None


@pytest.mark.parametrize(
    ("file_size", "pass_expected_sha"),
    [
        (65_584, True),
        (65_584, False),
        (268_435_457, True),
    ],
)
def test_r14_p1_1_first_publish_race_with_digestless_tail_mutated_b_preserves_b_inode_and_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_size: int,
    pass_expected_sha: bool,
) -> None:
    """R14 P1-1: On first external publish, if FileExistsError discovers a concurrently
    published digestless pending B whose first 65,536 B match A (only tail bytes differ,
    mtimeNs restored), Python MUST re-verify the full on-disk digest against A BEFORE any
    rewrite/replacement of pending B, immediately returning HTTP 409 library_object_conflict
    and preserving B's exact original bytes and inode."""
    import api.dependencies as deps
    import api.routers.library as lib_router
    import core.library.store as store_mod
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    lib_root = tmp_path / f"lib_r14_p1_1_{file_size}_{int(pass_expected_sha)}" / "v1"
    cache_root = tmp_path / f"cache_r14_p1_1_{file_size}_{int(pass_expected_sha)}"
    store = LibraryStore(lib_root, cache_root=cache_root)

    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r14-p1-1-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:5173", "X-Lumina-Library-Token": "r14-p1-1-token"}

    ext_path = tmp_path / f"ext_r14_p1_1_{file_size}_{int(pass_expected_sha)}.stl"
    sha_a, head_a, head_len_a = _write_sized_stl_variant(ext_path, file_size, b"AAAA")
    assert head_len_a == 65_536
    orig_st = ext_path.stat()

    op_id = str(uuid.uuid4())
    pending_file = store.pending_dir / f"{op_id}.json"

    orig_safe_link = store_mod.safe_link_in_dirs
    race_state: dict[str, Any] = {"done": False, "payload": None, "identity": None, "sha_b": None}

    def _link_hook(
        src_dir: Path,
        src_name: str,
        dst_dir: Path,
        dst_name: str,
        *,
        root: Path,
        src_identity: tuple[int, int] | None = None,
        dst_identity: tuple[int, int] | None = None,
    ) -> None:
        if not race_state["done"] and dst_name == f"{op_id}.json":
            race_state["done"] = True
            # Mutate ONLY the last 4 bytes in-place (first 65,536 B unchanged) and restore mtimeNs.
            with open(ext_path, "r+b") as fh:
                fh.seek(file_size - 4)
                fh.write(b"Z9Z9")
                fh.flush()
                os.fsync(fh.fileno())
            os.utime(ext_path, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
            b_st = ext_path.stat()
            assert (b_st.st_dev, b_st.st_ino) == (orig_st.st_dev, orig_st.st_ino)
            assert b_st.st_size == orig_st.st_size == file_size
            assert b_st.st_mtime_ns == orig_st.st_mtime_ns

            # Compute B's head & full digest to confirm head == head_a while full != sha_a
            h_full = hashlib.sha256()
            h_head = hashlib.sha256()
            head_rem = 65_536
            with open(ext_path, "rb") as fh:
                while True:
                    chunk = fh.read(1024 * 1024)
                    if not chunk:
                        break
                    h_full.update(chunk)
                    if head_rem > 0:
                        take = min(len(chunk), head_rem)
                        h_head.update(chunk[:take])
                        head_rem -= take
            sha_b = h_full.hexdigest()
            head_b = h_head.hexdigest()
            assert head_b == head_a
            assert sha_b != sha_a
            race_state["sha_b"] = sha_b

            payload_b = json.dumps(
                {
                    "protocol": 1,
                    "opId": op_id,
                    "ownership": "external",
                    "via": "electron_download",
                    "sourcePath": str(ext_path.resolve()),
                    "expectedSha256": None,
                    "bytes": file_size,
                    "sourceFileId": f"{b_st.st_dev}:{b_st.st_ino}",
                    "sourceIdentity": {
                        "size": int(b_st.st_size),
                        "mtimeMs": float(b_st.st_mtime * 1000.0),
                        "mtimeNs": str(b_st.st_mtime_ns),
                        "ino": str(b_st.st_ino),
                        "dev": str(b_st.st_dev),
                        "headSampleBytes": 65_536,
                        "headSha256": head_b,
                    },
                    "format": "stl",
                    "title": f"digestless_tail_b_{file_size}",
                    "createdAt": "2026-12-19T00:00:00.000Z",
                }
            )
            race_state["payload"] = payload_b
            race_state["identity"] = _publish_pending_via_node(pending_file, payload_b)
        return orig_safe_link(
            src_dir,
            src_name,
            dst_dir,
            dst_name,
            root=root,
            src_identity=src_identity,
            dst_identity=dst_identity,
        )

    monkeypatch.setattr(store_mod, "safe_link_in_dirs", _link_hook)

    req_body: dict[str, Any] = {
        "external_path": str(ext_path),
        "via": "electron_download",
        "op_id": op_id,
        "format_hint": "stl",
    }
    if pass_expected_sha:
        req_body["expected_sha256"] = sha_a

    resp = client.post("/api/library/deliveries/index-external", headers=headers, json=req_body)
    assert race_state["done"] is True
    assert resp.status_code == 409, f"Expected 409, got {resp.status_code}: {resp.text}"
    assert resp.json().get("code") == "library_object_conflict"
    assert pending_file.is_file(), "Digestless pending B must remain on disk untouched"
    assert pending_file.read_text(encoding="utf-8") == race_state["payload"], (
        "Pending B must NOT be rewritten with expectedSha256=A before raising 409"
    )
    post_st = pending_file.lstat()
    assert (post_st.st_dev, post_st.st_ino) == race_state["identity"], (
        "Pending B inode must remain 100% unchanged"
    )
    assert list(store.pending_dir.glob("*.tmp")) == []
    assert list(store.quarantine_dir.iterdir()) == []
    assert store.get_delivery(op_id) is None

    # For the 65,584 B sample, verify untouched original pending B can be reconciled cleanly as B
    if file_size == 65_584:
        monkeypatch.setattr(store_mod, "safe_link_in_dirs", orig_safe_link)
        rec_stats = store.reconcile_pending()
        assert rec_stats["reconciled_deliveries"] == 1, f"Expected B reconciled, got {rec_stats}"
        assert rec_stats["unrecoverable_pending"] == 0, rec_stats
        committed_b = store.get_delivery(op_id)
        assert committed_b is not None and committed_b.sha256 == race_state["sha_b"]


@pytest.mark.parametrize("file_size", [356, 268_435_457])
def test_r14_p1_2_digestless_pending_without_source_identity_rechecks_disk_on_retry_and_reconcile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_size: int,
) -> None:
    """R14 P1-2: When a pending record has expectedSha256=null AND no sourceIdentity
    (e.g. Electron could not read sourcePath during offline capture), BOTH active retries
    and independent reconcile_pending MUST still open and hash the current on-disk file
    against committed delivery A before any pending cleanup."""
    import api.dependencies as deps
    import api.routers.library as lib_router
    import core.library.store as store_mod
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    lib_root = tmp_path / f"lib_r14_p1_2_{file_size}" / "v1"
    cache_root = tmp_path / f"cache_r14_p1_2_{file_size}"
    store = LibraryStore(lib_root, cache_root=cache_root)

    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", "r14-p1-2-token")
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)

    app = FastAPI()
    app.include_router(lib_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:5173", "X-Lumina-Library-Token": "r14-p1-2-token"}

    work_path = tmp_path / f"sample_r14_p1_2_{file_size}.stl"
    sha_a, _, _ = _write_sized_stl_variant(work_path, file_size, b"AAAA")
    orig_st = work_path.stat()

    # 1) Commit A
    op_id = str(uuid.uuid4())
    r1 = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "expected_sha256": sha_a,
            "format_hint": "stl",
        },
    )
    assert r1.status_code == 200, r1.text
    assert store.get_delivery(op_id).sha256 == sha_a

    # 2) Active retry: after _hash_open_fd reads A, overwrite disk in-place with B (restored mtimeNs)
    #    and publish digestless pending WITHOUT sourceIdentity (simulating chmod 000 during Electron capture).
    b_header = (b"solid r14_" + b"BBBB" + b"\n" + (b"BBBB" * 16) + b"\n").ljust(356, b" ")
    pending_file = store.pending_dir / f"{op_id}.json"
    injected: dict[str, Any] = {"done": False, "payload": None, "identity": None}
    orig_hash_open_fd = store_mod._hash_open_fd

    def _hash_hook(fd: int, *, max_bytes: int | None = None) -> Any:
        res = orig_hash_open_fd(fd, max_bytes=max_bytes)
        if not injected["done"]:
            injected["done"] = True
            with open(work_path, "r+b") as fh:
                fh.seek(0)
                fh.write(b_header)
                fh.flush()
                os.fsync(fh.fileno())
            os.utime(work_path, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
            b_st = work_path.stat()
            assert (b_st.st_dev, b_st.st_ino) == (orig_st.st_dev, orig_st.st_ino)
            assert b_st.st_size == orig_st.st_size == file_size
            assert b_st.st_mtime_ns == orig_st.st_mtime_ns

            payload_no_id = json.dumps(
                {
                    "protocol": 1,
                    "opId": op_id,
                    "ownership": "external",
                    "via": "electron_download",
                    "sourcePath": str(work_path.resolve()),
                    "expectedSha256": None,
                    "bytes": file_size,
                    "format": "stl",
                    "title": f"digestless_no_source_id_{file_size}",
                    "createdAt": "2026-12-19T00:00:00.000Z",
                }
            )
            injected["payload"] = payload_no_id
            injected["identity"] = _publish_pending_via_node(pending_file, payload_no_id)
        return res

    monkeypatch.setattr(store_mod, "_hash_open_fd", _hash_hook)

    r_retry = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "expected_sha256": sha_a,
            "format_hint": "stl",
        },
    )
    assert injected["done"] is True
    assert r_retry.status_code == 409, f"Expected 409, got {r_retry.status_code}: {r_retry.text}"
    assert r_retry.json().get("code") == "library_object_conflict"
    assert pending_file.is_file(), "Digestless pending without sourceIdentity must be preserved on conflict"
    assert pending_file.read_text(encoding="utf-8") == injected["payload"]
    post_st = pending_file.lstat()
    assert (post_st.st_dev, post_st.st_ino) == injected["identity"]
    assert list(store.quarantine_dir.iterdir()) == []
    assert store.get_delivery(op_id).sha256 == sha_a

    # 3) Independent reconcile_pending MUST quarantine the conflicting digestless pending
    #    (unrecoverable_pending == 1, cleared_already_committed == 0)
    monkeypatch.setattr(store_mod, "_hash_open_fd", orig_hash_open_fd)
    rec_stats = store.reconcile_pending()
    assert rec_stats["unrecoverable_pending"] == 1, rec_stats
    assert rec_stats["cleared_already_committed"] == 0, rec_stats
    assert rec_stats["reconciled_deliveries"] == 0, rec_stats
    assert not pending_file.exists()
    quarantined = [p.name for p in store.quarantine_dir.iterdir() if op_id in p.name]
    assert len(quarantined) == 1, f"Expected quarantined pending for {op_id}, got {quarantined}"
    assert store.get_delivery(op_id).sha256 == sha_a

    # 4) Positive control + unreadable-source check (356 B):
    if file_size == 356:
        # 4a) Unreadable source (chmod 000 on POSIX): reconcile MUST quarantine (never clear)
        if os.name != "nt":
            unreadable_path = tmp_path / "sample_r14_p1_2_unreadable_356.stl"
            unreadable_sha, _, _ = _write_sized_stl_variant(unreadable_path, 356, b"AAAA")
            unreadable_op = str(uuid.uuid4())
            r_unr = client.post(
                "/api/library/deliveries/index-external",
                headers=headers,
                json={
                    "external_path": str(unreadable_path),
                    "via": "electron_download",
                    "op_id": unreadable_op,
                    "expected_sha256": unreadable_sha,
                    "format_hint": "stl",
                },
            )
            assert r_unr.status_code == 200, r_unr.text
            unr_pending = store.pending_dir / f"{unreadable_op}.json"
            _publish_pending_via_node(
                unr_pending,
                json.dumps(
                    {
                        "protocol": 1,
                        "opId": unreadable_op,
                        "ownership": "external",
                        "via": "electron_download",
                        "sourcePath": str(unreadable_path.resolve()),
                        "expectedSha256": None,
                        "bytes": 356,
                        "format": "stl",
                        "title": "digestless_no_source_id_unreadable",
                        "createdAt": "2026-12-19T00:00:00.000Z",
                    }
                ),
            )
            os.chmod(unreadable_path, 0o000)
            try:
                unr_stats = store.reconcile_pending()
                assert unr_stats["unrecoverable_pending"] == 1, unr_stats
                assert unr_stats["cleared_already_committed"] == 0, unr_stats
                assert not unr_pending.exists()
            finally:
                os.chmod(unreadable_path, 0o600)

        # 4b) Positive control: when disk still matches committed A, digestless pending without
        #     sourceIdentity is verified on disk and cleared as already committed.
        ok_path = tmp_path / "sample_r14_p1_2_ok_356.stl"
        ok_sha, _, _ = _write_sized_stl_variant(ok_path, 356, b"AAAA")
        ok_op = str(uuid.uuid4())
        r_ok = client.post(
            "/api/library/deliveries/index-external",
            headers=headers,
            json={
                "external_path": str(ok_path),
                "via": "electron_download",
                "op_id": ok_op,
                "expected_sha256": ok_sha,
                "format_hint": "stl",
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        ok_pending = store.pending_dir / f"{ok_op}.json"
        _publish_pending_via_node(
            ok_pending,
            json.dumps(
                {
                    "protocol": 1,
                    "opId": ok_op,
                    "ownership": "external",
                    "via": "electron_download",
                    "sourcePath": str(ok_path.resolve()),
                    "expectedSha256": None,
                    "bytes": 356,
                    "format": "stl",
                    "title": "digestless_no_source_id_ok",
                    "createdAt": "2026-12-19T00:00:00.000Z",
                }
            ),
        )
        ok_stats = store.reconcile_pending()
        assert ok_stats["cleared_already_committed"] == 1, ok_stats
        assert ok_stats["unrecoverable_pending"] == 0, ok_stats
        assert not ok_pending.exists()
