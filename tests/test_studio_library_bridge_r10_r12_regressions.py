"""Astra 6.3 R10-R12 regression tests for Item #287 Studio-Launcher Library Bridge."""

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

from tests.test_studio_library_bridge_regressions import _make_3mf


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
