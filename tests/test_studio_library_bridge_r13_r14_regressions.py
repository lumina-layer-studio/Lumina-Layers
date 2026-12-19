"""Astra 6.3 R13-R14 regression tests for Item #287 Studio-Launcher Library Bridge."""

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

from tests.test_studio_library_bridge_r10_r12_regressions import _write_sparse_layer_3mf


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
