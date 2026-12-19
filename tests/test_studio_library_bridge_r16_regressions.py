"""R16 targeted regressions closing Item #287 R15 findings (P1-1, P1-2, P2)."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import dependencies as deps
from api.routers import library as library_router
from core.library import store as store_mod
from core.library.store import LibraryStore

_LARGE_EXTERNAL_BYTES = 268_435_457  # 256 MiB + 1 B
_HEAD_SAMPLE_BYTES = 64 * 1024


def _write_sized_stl(path: Path, total_size: int, tag: bytes) -> tuple[str, str, int]:
    """Create a deterministic binary/ASCII STL file of exact *total_size* bytes.

    Returns ``(full_sha256, head_sha256, head_sample_bytes)``.
    """
    assert len(tag) == 4
    header = (b"solid r16_" + tag + b"\n" + (tag * 16) + b"\n").ljust(min(356, total_size), b" ")
    tail = (b"\nendsolid r16_" + tag + b"\n")
    full_hasher = hashlib.sha256()
    head_hasher = hashlib.sha256()
    head_remaining = min(total_size, _HEAD_SAMPLE_BYTES)

    def _feed(fh: Any, chunk: bytes) -> None:
        nonlocal head_remaining
        fh.write(chunk)
        full_hasher.update(chunk)
        if head_remaining > 0:
            take = min(head_remaining, len(chunk))
            head_hasher.update(chunk[:take])
            head_remaining -= take

    with open(path, "wb") as fh:
        if total_size <= len(header):
            _feed(fh, header[:total_size])
        elif total_size <= len(header) + len(tail):
            _feed(fh, header[: total_size - len(tail)])
            _feed(fh, tail)
        else:
            _feed(fh, header)
            middle_len = total_size - len(header) - len(tail)
            zero_chunk = b"\x00" * (1024 * 1024)
            while middle_len > 0:
                step = min(len(zero_chunk), middle_len)
                _feed(fh, zero_chunk[:step])
                middle_len -= step
            _feed(fh, tail)
        fh.flush()
        os.fsync(fh.fileno())

    assert path.stat().st_size == total_size
    return full_hasher.hexdigest().lower(), head_hasher.hexdigest().lower(), min(total_size, _HEAD_SAMPLE_BYTES)


def _publish_pending_via_node(pending_path: Path, payload_text: str) -> tuple[int, int]:
    """Atomically publish *pending_path* from an independent Node child process."""
    script = (
        "const fs = require('fs');"
        "const path = require('path');"
        "const dst = process.argv[1];"
        "const body = process.argv[2];"
        "const tmp = path.join(path.dirname(dst), '.r16-node-' + process.pid + '-' + Date.now() + '.tmp');"
        "fs.writeFileSync(tmp, body, { mode: 0o600 });"
        "fs.linkSync(tmp, dst);"
        "fs.unlinkSync(tmp);"
    )
    proc = subprocess.run(
        ["node", "-e", script, str(pending_path), payload_text],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"node pending publish failed: {proc.stderr}"
    st = pending_path.lstat()
    return (st.st_dev, st.st_ino)


def _atomic_rename_via_node(src_path: Path, dst_path: Path) -> None:
    """Atomically replace *dst_path* with *src_path* from an independent Node process."""
    script = "const fs = require('fs'); fs.renameSync(process.argv[1], process.argv[2]);"
    proc = subprocess.run(
        ["node", "-e", script, str(src_path), str(dst_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"node rename failed: {proc.stderr}"


def _make_library_test_client(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    token: str,
) -> tuple[LibraryStore, TestClient, dict[str, str]]:
    lib_root = tmp_path / "library" / "v1"
    cache_root = tmp_path / "cache"
    store = LibraryStore(lib_root, cache_root=cache_root)
    monkeypatch.setenv("LUMINA_LIBRARY_ROOT", str(lib_root))
    monkeypatch.setenv("LUMINA_LIBRARY_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("LUMINA_LIBRARY_DESKTOP_TOKEN", token)
    monkeypatch.delenv("LUMINA_LIBRARY_DISABLED", raising=False)
    monkeypatch.setattr(deps, "_library_store_cache", None)
    app = FastAPI()
    app.include_router(library_router.router)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:5173", "X-Lumina-Library-Token": token}
    return store, client, headers


@pytest.mark.parametrize("file_size", [356, _LARGE_EXTERNAL_BYTES])
def test_r16_p1_1_post_read_lstat_rejects_atomic_rename_during_digestless_verify(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    file_size: int,
) -> None:
    """R15 P1-1: Atomic rename swapping A->B during the final _hash_open_fd read MUST fail
    post-read lstat(source_path) vs fstat(fd) binding on both active retry (HTTP 409 preserving B)
    and independent reconcile_pending (unrecoverable_pending=1, cleared_already_committed=0)."""
    store, client, headers = _make_library_test_client(monkeypatch, tmp_path, "r16-p1-1-token")

    work_path = tmp_path / f"sample_r16_p1_1_{file_size}.stl"
    staged_b = tmp_path / f"staged_b_r16_p1_1_{file_size}.stl"
    staged_a_copy = tmp_path / f"staged_a_r16_p1_1_{file_size}.stl"
    sha_a, _, _ = _write_sized_stl(work_path, file_size, b"AAAA")
    sha_b, _, _ = _write_sized_stl(staged_b, file_size, b"BBBB")
    assert sha_a != sha_b

    # 1) Commit A with digest
    op_id = str(uuid.uuid4())
    r_commit = client.post(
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
    assert r_commit.status_code == 200, r_commit.text
    assert store.get_delivery(op_id).sha256 == sha_a

    # 2) Publish offline digestless pending B WITHOUT sourceIdentity (simulating chmod 000 publish)
    pending_file = store.pending_dir / f"{op_id}.json"
    pending_payload = json.dumps(
        {
            "protocol": 1,
            "opId": op_id,
            "ownership": "external",
            "via": "electron_download",
            "sourcePath": str(work_path.resolve()),
            "expectedSha256": None,
            "bytes": file_size,
            "format": "stl",
            "title": f"r16_p1_1_{file_size}",
            "createdAt": "2026-12-19T00:00:00.000Z",
        }
    )
    pending_id = _publish_pending_via_node(pending_file, pending_payload)

    # 3) Active retry: right after the 3rd _hash_open_fd call (the final pre-cleanup verification
    #    inside _assert_pending_consistent_with_committed), swap work_path from A to B via Node rename.
    orig_hash_open_fd = store_mod._hash_open_fd
    retry_calls = {"count": 0, "swapped": False}

    def _retry_hash_hook(fd: int, *, max_bytes: int | None = None) -> Any:
        res = orig_hash_open_fd(fd, max_bytes=max_bytes)
        retry_calls["count"] += 1
        # Call 1: initial pending check; Call 2: main retry hash; Call 3: post-hash pending check
        if retry_calls["count"] == 3 and not retry_calls["swapped"]:
            retry_calls["swapped"] = True
            _atomic_rename_via_node(staged_b, work_path)
        return res

    monkeypatch.setattr(store_mod, "_hash_open_fd", _retry_hash_hook)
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
    assert retry_calls["swapped"] is True, f"Expected swap on 3rd hash call, got {retry_calls}"
    assert r_retry.status_code == 409, f"Expected 409, got {r_retry.status_code}: {r_retry.text}"
    assert r_retry.json().get("code") == "library_object_conflict"
    assert pending_file.is_file(), "Pending record B must be preserved on post-read lstat conflict"
    assert pending_file.read_text(encoding="utf-8") == pending_payload
    assert (pending_file.lstat().st_dev, pending_file.lstat().st_ino) == pending_id
    assert list(store.quarantine_dir.iterdir()) == []
    assert store.get_delivery(op_id).sha256 == sha_a

    # 4) Independent reconcile_pending: restore A on work_path, stage B again, and swap A->B via Node
    #    rename right after _hash_open_fd reads A during reconcile_pending.
    _write_sized_stl(staged_a_copy, file_size, b"AAAA")
    _atomic_rename_via_node(work_path, staged_b)
    _atomic_rename_via_node(staged_a_copy, work_path)

    rec_state = {"swapped": False}

    def _reconcile_hash_hook(fd: int, *, max_bytes: int | None = None) -> Any:
        res = orig_hash_open_fd(fd, max_bytes=max_bytes)
        if not rec_state["swapped"]:
            rec_state["swapped"] = True
            _atomic_rename_via_node(staged_b, work_path)
        return res

    monkeypatch.setattr(store_mod, "_hash_open_fd", _reconcile_hash_hook)
    rec_stats = store.reconcile_pending()
    assert rec_state["swapped"] is True
    assert rec_stats["unrecoverable_pending"] == 1, rec_stats
    assert rec_stats["cleared_already_committed"] == 0, rec_stats
    assert rec_stats["reconciled_deliveries"] == 0, rec_stats
    assert not pending_file.exists()
    quarantined = [p.name for p in store.quarantine_dir.iterdir() if op_id in p.name]
    assert len(quarantined) == 1, f"Expected quarantined pending for {op_id}, got {quarantined}"
    assert store.get_delivery(op_id).sha256 == sha_a


def test_r16_p1_2_large_digestless_persists_committed_identity_and_blocks_in_place_mutation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """R15 P1-2: >256 MiB digestless first commit A MUST persist A's verifiable sourceIdentity.
    Unchanged retry/reconcile succeeds idempotently; in-place byte-7 mutation to B with matching
    pending B sourceIdentity MUST return 409 preserving B on retry and quarantine B on reconcile.
    Missing persisted evidence MUST fail closed."""
    store, client, headers = _make_library_test_client(monkeypatch, tmp_path, "r16-p1-2-token")

    work_path = tmp_path / "sample_r16_p1_2_large.stl"
    _, head_sha_a, head_len_a = _write_sized_stl(work_path, _LARGE_EXTERNAL_BYTES, b"AAAA")
    orig_st = work_path.stat()

    # 1) First commit A WITHOUT expected_sha256 (>256 MiB -> location.sha256 is NULL)
    op_id = str(uuid.uuid4())
    r1 = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "format_hint": "stl",
        },
    )
    assert r1.status_code == 200, r1.text
    committed = store.get_delivery(op_id)
    assert committed is not None
    assert committed.sha256 is None
    persisted_id = committed.summary.get("sourceIdentity")
    assert isinstance(persisted_id, dict), committed.summary
    assert persisted_id["size"] == _LARGE_EXTERNAL_BYTES
    assert str(persisted_id["dev"]) == str(orig_st.st_dev)
    assert str(persisted_id["ino"]) == str(orig_st.st_ino)
    assert str(persisted_id["mtimeNs"]) == str(orig_st.st_mtime_ns)
    assert persisted_id["headSampleBytes"] == head_len_a
    assert persisted_id["headSha256"] == head_sha_a

    # 2) Positive control: unchanged large file idempotent retry & reconcile both succeed
    r_idem = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "format_hint": "stl",
        },
    )
    assert r_idem.status_code == 200, r_idem.text

    pending_file = store.pending_dir / f"{op_id}.json"
    ok_payload = json.dumps(
        {
            "protocol": 1,
            "opId": op_id,
            "ownership": "external",
            "via": "electron_download",
            "sourcePath": str(work_path.resolve()),
            "expectedSha256": None,
            "sourceIdentity": persisted_id,
            "format": "stl",
            "title": "r16_p1_2_large_unchanged",
            "createdAt": "2026-12-19T00:00:00.000Z",
        }
    )
    _publish_pending_via_node(pending_file, ok_payload)
    ok_rec = store.reconcile_pending()
    assert ok_rec["cleared_already_committed"] == 1, ok_rec
    assert ok_rec["unrecoverable_pending"] == 0, ok_rec
    assert not pending_file.exists()

    # 3) Mutate byte 7 in place (keep new mtimeNs, head 65,536 B digest changes) and publish
    #    offline digestless pending B carrying B's own full sourceIdentity.
    with open(work_path, "r+b") as fh:
        fh.seek(7)
        fh.write(b"Z")
        fh.flush()
        os.fsync(fh.fileno())
    b_st = work_path.stat()
    assert b_st.st_size == _LARGE_EXTERNAL_BYTES
    assert (b_st.st_dev, b_st.st_ino) == (orig_st.st_dev, orig_st.st_ino)
    with open(work_path, "rb") as fh:
        b_head = fh.read(_HEAD_SAMPLE_BYTES)
    head_sha_b = hashlib.sha256(b_head).hexdigest().lower()
    assert head_sha_b != head_sha_a

    b_identity = {
        "size": int(b_st.st_size),
        "mtimeMs": float(b_st.st_mtime * 1000.0),
        "mtimeNs": str(b_st.st_mtime_ns),
        "ino": str(b_st.st_ino),
        "dev": str(b_st.st_dev),
        "headSampleBytes": len(b_head),
        "headSha256": head_sha_b,
    }
    b_payload = json.dumps(
        {
            "protocol": 1,
            "opId": op_id,
            "ownership": "external",
            "via": "electron_download",
            "sourcePath": str(work_path.resolve()),
            "expectedSha256": None,
            "sourceIdentity": b_identity,
            "format": "stl",
            "title": "r16_p1_2_large_mutated_b",
            "createdAt": "2026-12-19T00:00:00.000Z",
        }
    )
    b_pending_id = _publish_pending_via_node(pending_file, b_payload)

    # 4) Digestless retry MUST return HTTP 409 library_object_conflict and preserve pending B intact
    r_conflict = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "format_hint": "stl",
        },
    )
    assert r_conflict.status_code == 409, f"Expected 409, got {r_conflict.status_code}: {r_conflict.text}"
    assert r_conflict.json().get("code") == "library_object_conflict"
    assert pending_file.is_file()
    assert pending_file.read_text(encoding="utf-8") == b_payload
    assert (pending_file.lstat().st_dev, pending_file.lstat().st_ino) == b_pending_id
    assert list(store.quarantine_dir.iterdir()) == []

    # 5) Independent reconcile_pending MUST quarantine pending B (never clear as committed)
    rec_conflict = store.reconcile_pending()
    assert rec_conflict["unrecoverable_pending"] == 1, rec_conflict
    assert rec_conflict["cleared_already_committed"] == 0, rec_conflict
    assert rec_conflict["reconciled_deliveries"] == 0, rec_conflict
    assert not pending_file.exists()
    quarantined = [p.name for p in store.quarantine_dir.iterdir() if op_id in p.name]
    assert len(quarantined) == 1, quarantined

    # 6) Fail-closed fallback: legacy committed digestless delivery lacking persisted sourceIdentity
    #    MUST refuse to clear any pending record on both retry (409) and reconcile (quarantine).
    conn = sqlite3.connect(str(store.db_path))
    try:
        conn.execute("UPDATE asset SET summary_json = '{}' WHERE id = ?", (committed.asset_id,))
        conn.commit()
    finally:
        conn.close()
    legacy_pending_id = _publish_pending_via_node(pending_file, b_payload)
    r_legacy = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "format_hint": "stl",
        },
    )
    assert r_legacy.status_code == 409, r_legacy.text
    assert r_legacy.json().get("code") == "library_object_conflict"
    assert pending_file.is_file()
    assert (pending_file.lstat().st_dev, pending_file.lstat().st_ino) == legacy_pending_id

    rec_legacy = store.reconcile_pending()
    assert rec_legacy["unrecoverable_pending"] == 1, rec_legacy
    assert rec_legacy["cleared_already_committed"] == 0, rec_legacy
    assert not pending_file.exists()


def test_r16_p2_unreadable_or_missing_source_on_existing_or_pending_returns_409_conflict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """R15 P2: When opId already has a committed delivery and coexisting pending record, retrying
    while source is chmod 000 or removed MUST return HTTP 409 with top-level
    code='library_object_conflict' and preserve pending/<opId>.json intact. Fresh external
    indexing of a missing path still returns HTTP 404."""
    store, client, headers = _make_library_test_client(monkeypatch, tmp_path, "r16-p2-token")

    # Control: fresh missing path (no committed delivery, no pending) still returns 404
    missing_fresh = tmp_path / "never_existed.stl"
    r_404 = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(missing_fresh),
            "via": "electron_download",
            "op_id": str(uuid.uuid4()),
            "format_hint": "stl",
        },
    )
    assert r_404.status_code == 404, r_404.text

    work_path = tmp_path / "sample_r16_p2_356.stl"
    sha_a, _, _ = _write_sized_stl(work_path, 356, b"AAAA")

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

    pending_file = store.pending_dir / f"{op_id}.json"
    pending_payload = json.dumps(
        {
            "protocol": 1,
            "opId": op_id,
            "ownership": "external",
            "via": "electron_download",
            "sourcePath": str(work_path.resolve()),
            "expectedSha256": None,
            "bytes": 356,
            "format": "stl",
            "title": "r16_p2_digestless_no_id",
            "createdAt": "2026-12-19T00:00:00.000Z",
        }
    )
    pending_id = _publish_pending_via_node(pending_file, pending_payload)

    # Case 1: Source is chmod 000 (POSIX) -> HTTP 409 library_object_conflict, pending preserved
    if os.name != "nt":
        os.chmod(work_path, 0o000)
        try:
            for exp_sha in (sha_a, None):
                body: dict[str, Any] = {
                    "external_path": str(work_path),
                    "via": "electron_download",
                    "op_id": op_id,
                    "format_hint": "stl",
                }
                if exp_sha is not None:
                    body["expected_sha256"] = exp_sha
                r_unr = client.post("/api/library/deliveries/index-external", headers=headers, json=body)
                assert r_unr.status_code == 409, f"Expected 409 for chmod 000, got {r_unr.status_code}: {r_unr.text}"
                assert r_unr.json().get("code") == "library_object_conflict"
                assert pending_file.is_file()
                assert pending_file.read_text(encoding="utf-8") == pending_payload
                assert (pending_file.lstat().st_dev, pending_file.lstat().st_ino) == pending_id
        finally:
            os.chmod(work_path, 0o600)

    # Case 2: Source is removed -> HTTP 409 library_object_conflict, pending preserved
    work_path.unlink()
    for exp_sha in (sha_a, None):
        body = {
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "format_hint": "stl",
        }
        if exp_sha is not None:
            body["expected_sha256"] = exp_sha
        r_gone = client.post("/api/library/deliveries/index-external", headers=headers, json=body)
        assert r_gone.status_code == 409, f"Expected 409 for removed source, got {r_gone.status_code}: {r_gone.text}"
        assert r_gone.json().get("code") == "library_object_conflict"
        assert pending_file.is_file()
        assert pending_file.read_text(encoding="utf-8") == pending_payload
        assert (pending_file.lstat().st_dev, pending_file.lstat().st_ino) == pending_id


# ---------------------------------------------------------------------------
# R17 P1-1: Atomic rename right before final os.pread inside _commit MUST
# roll back, return HTTP 409 on active retry (preserving pending), and
# quarantine on independent reconcile_pending (zero deliveries committed).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("file_size", [356, _LARGE_EXTERNAL_BYTES])
def test_r17_p1_1_commit_final_pread_atomic_rename_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    file_size: int,
) -> None:
    token = "r17-p1-1-token"
    store, client, headers = _make_library_test_client(monkeypatch, tmp_path, token)

    def _make_source_identity(p: Path, head_sha: str, head_len: int) -> dict[str, Any]:
        st = p.stat()
        return {
            "size": st.st_size,
            "mtimeMs": float(st.st_mtime * 1000.0),
            "mtimeNs": str(st.st_mtime_ns),
            "ino": str(st.st_ino),
            "dev": str(st.st_dev),
            "headSampleBytes": head_len,
            "headSha256": head_sha,
        }

    # --- Sub-case A: Active retry returns HTTP 409, preserves pending, commits nothing ---
    work_a = tmp_path / f"r17_p1_1_retry_{file_size}.stl"
    alt_b = tmp_path / f"r17_p1_1_retry_B_{file_size}.stl"
    _, head_a, head_len = _write_sized_stl(work_a, file_size, b"AAAA")
    _write_sized_stl(alt_b, file_size, b"BBBB")
    source_id_a = _make_source_identity(work_a, head_a, head_len)

    op_id_retry = str(uuid.uuid4())
    pending_retry = store.pending_dir / f"{op_id_retry}.json"
    pending_retry_payload = json.dumps(
        {
            "protocol": 1,
            "opId": op_id_retry,
            "ownership": "external",
            "via": "electron_download",
            "sourcePath": str(work_a.resolve()),
            "expectedSha256": None,
            "bytes": file_size,
            "format": "stl",
            "title": "r17_p1_1_retry",
            "sourceIdentity": source_id_a,
            "createdAt": "2026-12-19T00:00:00.000Z",
        }
    )
    _publish_pending_via_node(pending_retry, pending_retry_payload)

    # For 356 B, _commit runs 2 os.preads (pre-rehash + post-rehash final sample).
    # For >256 MiB digestless, _commit runs 1 os.pread (the sole final sample).
    target_commit_pread = 2 if file_size <= 268_435_456 else 1
    orig_run_write_tx = LibraryStore._run_write_tx
    orig_pread = os.pread
    state = {"in_commit": False, "commit_preads": 0, "swapped": False}

    def _wrapped_run_write_tx(self_store: LibraryStore, fn: Any, *args: Any, **kwargs: Any) -> Any:
        state["in_commit"] = True
        try:
            return orig_run_write_tx(self_store, fn, *args, **kwargs)
        finally:
            state["in_commit"] = False

    def _wrapped_pread(fd: int, n: int, offset: int) -> bytes:
        if state["in_commit"]:
            state["commit_preads"] += 1
            if state["commit_preads"] == target_commit_pread and not state["swapped"]:
                state["swapped"] = True
                _atomic_rename_via_node(alt_b, work_a)
        return orig_pread(fd, n, offset)

    monkeypatch.setattr(LibraryStore, "_run_write_tx", _wrapped_run_write_tx)
    monkeypatch.setattr(os, "pread", _wrapped_pread)
    try:
        r_retry = client.post(
            "/api/library/deliveries/index-external",
            headers=headers,
            json={
                "external_path": str(work_a),
                "via": "electron_download",
                "op_id": op_id_retry,
                "format_hint": "stl",
            },
        )
    finally:
        monkeypatch.setattr(os, "pread", orig_pread)
        monkeypatch.setattr(LibraryStore, "_run_write_tx", orig_run_write_tx)

    assert state["swapped"] is True, "Hook must fire right before final os.pread inside _commit"
    assert r_retry.status_code == 409, f"Expected 409, got {r_retry.status_code}: {r_retry.text}"
    assert r_retry.json().get("code") == "library_object_conflict"
    assert store.get_delivery(op_id_retry) is None
    assert pending_retry.is_file(), "Pending record must be preserved on 409 conflict"
    assert json.loads(pending_retry.read_text(encoding="utf-8")).get("sourceIdentity") == source_id_a

    # Clean up Sub-case A pending so Sub-case B reconcile_pending sees only its own pending item
    pending_retry.unlink()

    # --- Sub-case B: Independent reconcile_pending quarantines & commits 0 ---
    work_rec = tmp_path / f"r17_p1_1_rec_{file_size}.stl"
    alt_b_rec = tmp_path / f"r17_p1_1_rec_B_{file_size}.stl"
    _, head_rec, head_rec_len = _write_sized_stl(work_rec, file_size, b"AAAA")
    _write_sized_stl(alt_b_rec, file_size, b"BBBB")
    source_id_rec = _make_source_identity(work_rec, head_rec, head_rec_len)

    op_id_rec = str(uuid.uuid4())
    pending_rec = store.pending_dir / f"{op_id_rec}.json"
    pending_rec_payload = json.dumps(
        {
            "protocol": 1,
            "opId": op_id_rec,
            "ownership": "external",
            "via": "electron_download",
            "sourcePath": str(work_rec.resolve()),
            "expectedSha256": None,
            "bytes": file_size,
            "format": "stl",
            "title": "r17_p1_1_rec",
            "sourceIdentity": source_id_rec,
            "createdAt": "2026-12-19T00:00:00.000Z",
        }
    )
    _publish_pending_via_node(pending_rec, pending_rec_payload)

    state_rec = {"in_commit": False, "commit_preads": 0, "swapped": False}

    def _wrapped_run_write_tx_rec(self_store: LibraryStore, fn: Any, *args: Any, **kwargs: Any) -> Any:
        state_rec["in_commit"] = True
        try:
            return orig_run_write_tx(self_store, fn, *args, **kwargs)
        finally:
            state_rec["in_commit"] = False

    def _wrapped_pread_rec(fd: int, n: int, offset: int) -> bytes:
        if state_rec["in_commit"]:
            state_rec["commit_preads"] += 1
            if state_rec["commit_preads"] == target_commit_pread and not state_rec["swapped"]:
                state_rec["swapped"] = True
                _atomic_rename_via_node(alt_b_rec, work_rec)
        return orig_pread(fd, n, offset)

    monkeypatch.setattr(LibraryStore, "_run_write_tx", _wrapped_run_write_tx_rec)
    monkeypatch.setattr(os, "pread", _wrapped_pread_rec)
    try:
        stats = store.reconcile_pending()
    finally:
        monkeypatch.setattr(os, "pread", orig_pread)
        monkeypatch.setattr(LibraryStore, "_run_write_tx", orig_run_write_tx)

    assert state_rec["swapped"] is True, "Reconcile hook must fire right before final os.pread inside _commit"
    assert stats["reconciled_deliveries"] == 0, stats
    assert stats["unrecoverable_pending"] == 1, stats
    assert store.get_delivery(op_id_rec) is None
    assert not pending_rec.exists()


# ---------------------------------------------------------------------------
# R17 P1-2: Legacy digestless delivery (sha256=NULL, summary_json without
# sourceIdentity, no pending) MUST fail closed with HTTP 409
# library_object_conflict on all retry variants.
# ---------------------------------------------------------------------------


def test_r17_p1_2_legacy_digestless_without_persisted_identity_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    token = "r17-p1-2-token"
    store, client, headers = _make_library_test_client(monkeypatch, tmp_path, token)

    work_path = tmp_path / "r17_p1_2_legacy_large.stl"
    _write_sized_stl(work_path, _LARGE_EXTERNAL_BYTES, b"AAAA")

    op_id = str(uuid.uuid4())
    r1 = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "format_hint": "stl",
        },
    )
    assert r1.status_code == 200, r1.text
    delivery = store.get_delivery(op_id)
    assert delivery is not None
    asset_id = delivery.asset_id
    assert delivery.sha256 is None
    assert not (store.pending_dir / f"{op_id}.json").exists()

    # Simulate legacy c47c5361a committed row: sha256=NULL and summary_json has NO sourceIdentity
    with sqlite3.connect(str(store.db_path)) as conn:
        row = conn.execute("SELECT summary_json FROM asset WHERE id = ?", (asset_id,)).fetchone()
        assert row is not None
        summary_obj = json.loads(row[0] or "{}")
        summary_obj.pop("sourceIdentity", None)
        conn.execute(
            "UPDATE asset SET summary_json = ? WHERE id = ?",
            (json.dumps(summary_obj), asset_id),
        )
        conn.commit()

    # Variant 1: In-place edit byte 7 (keeping new mtimeNs), retry omitting expected_sha256 -> 409
    with open(work_path, "r+b") as fh:
        fh.seek(7)
        fh.write(b"Z")
        fh.flush()
        os.fsync(fh.fileno())

    r_var1 = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "format_hint": "stl",
        },
    )
    assert r_var1.status_code == 409, f"Expected 409 for Variant 1, got {r_var1.status_code}: {r_var1.text}"
    assert r_var1.json().get("code") == "library_object_conflict"

    # Variant 2: Explicitly pass modified B's full SHA-256 -> 409
    hasher_b = hashlib.sha256()
    with open(work_path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            hasher_b.update(chunk)
    sha_b = hasher_b.hexdigest().lower()

    r_var2 = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "expected_sha256": sha_b,
            "format_hint": "stl",
        },
    )
    assert r_var2.status_code == 409, f"Expected 409 for Variant 2, got {r_var2.status_code}: {r_var2.text}"
    assert r_var2.json().get("code") == "library_object_conflict"

    # Variant 3: Replace with a different-inode 356 B file -> 409 (both omitting and passing digest)
    small_path = tmp_path / "r17_p1_2_small_356.stl"
    sha_small, _, _ = _write_sized_stl(small_path, 356, b"CCCC")
    _atomic_rename_via_node(small_path, work_path)

    for exp_sha in (None, sha_small):
        body: dict[str, Any] = {
            "external_path": str(work_path),
            "via": "electron_download",
            "op_id": op_id,
            "format_hint": "stl",
        }
        if exp_sha is not None:
            body["expected_sha256"] = exp_sha
        r_var3 = client.post("/api/library/deliveries/index-external", headers=headers, json=body)
        assert r_var3.status_code == 409, f"Expected 409 for Variant 3 ({exp_sha}), got {r_var3.status_code}: {r_var3.text}"
        assert r_var3.json().get("code") == "library_object_conflict"


def test_r18_p1_1_spoofed_legacy_committed_identity_vs_location_columns_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R18 P1-1: Persisted sourceIdentity MUST cross-check against committed location.file_id/size/mtime
    and caller summary.sourceIdentity MUST NEVER be trusted or persisted."""
    token = "r18-p1-1-token"
    store, client, headers = _make_library_test_client(monkeypatch, tmp_path, token)

    file_a = tmp_path / "r18_p1_1_large_a.stl"
    file_b = tmp_path / "r18_p1_1_small_b.stl"
    _, head_a, sample_a = _write_sized_stl(file_a, _LARGE_EXTERNAL_BYTES, b"AAAA")
    sha_b, head_b, sample_b = _write_sized_stl(file_b, 356, b"BBBB")

    st_a = file_a.stat()
    st_b = file_b.stat()
    b_identity = {
        "dev": str(st_b.st_dev),
        "ino": str(st_b.st_ino),
        "size": int(st_b.st_size),
        "mtimeNs": str(st_b.st_mtime_ns),
        "headSampleBytes": sample_b,
        "headSha256": head_b,
    }

    # 1) New registration passing spoofed summary.sourceIdentity=B MUST ignore caller spoofing
    #    and persist A's real 6-field sourceIdentity.
    op_id = str(uuid.uuid4())
    r1 = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(file_a),
            "via": "electron_download",
            "op_id": op_id,
            "format_hint": "stl",
            "summary": {"sourceIdentity": b_identity, "downloadFileId": "dl_A"},
        },
    )
    assert r1.status_code == 200, r1.text
    delivery = store.get_delivery(op_id)
    assert delivery is not None
    assert delivery.sha256 is None
    assert delivery.file_id == f"{st_a.st_dev}:{st_a.st_ino}"
    assert delivery.location_size == _LARGE_EXTERNAL_BYTES
    persisted_id = delivery.summary.get("sourceIdentity")
    assert isinstance(persisted_id, dict)
    assert persisted_id["ino"] == str(st_a.st_ino)
    assert persisted_id["size"] == _LARGE_EXTERNAL_BYTES
    assert persisted_id["headSha256"] == head_a
    assert persisted_id["headSampleBytes"] == sample_a
    assert delivery.summary.get("downloadFileId") == "dl_A"

    # 2) Simulate legacy c47c5361a row where summary_json.sourceIdentity was spoofed to B
    #    while location.file_id / location.size / location.mtime belong to A.
    with sqlite3.connect(str(store.db_path)) as conn:
        row = conn.execute("SELECT summary_json FROM asset WHERE id = ?", (delivery.asset_id,)).fetchone()
        assert row is not None
        summary_obj = json.loads(row[0] or "{}")
        summary_obj["sourceIdentity"] = dict(b_identity)
        conn.execute(
            "UPDATE asset SET summary_json = ? WHERE id = ?",
            (json.dumps(summary_obj), delivery.asset_id),
        )
        conn.commit()

    # Overwrite A with B (different inode, 356 B)
    _atomic_rename_via_node(file_b, file_a)

    # Active retries (omitting digest AND explicitly passing B's digest) MUST return 409
    for exp_sha in (None, sha_b):
        body: dict[str, Any] = {
            "external_path": str(file_a),
            "via": "electron_download",
            "op_id": op_id,
            "format_hint": "stl",
        }
        if exp_sha is not None:
            body["expected_sha256"] = exp_sha
        r_retry = client.post("/api/library/deliveries/index-external", headers=headers, json=body)
        assert r_retry.status_code == 409, f"Expected 409 ({exp_sha}), got {r_retry.status_code}: {r_retry.text}"
        assert r_retry.json().get("code") == "library_object_conflict"

    # Publish pending for B and run independent reconcile_pending -> MUST quarantine B (never clear)
    pending_b_payload = {
        "protocol": 1,
        "opId": op_id,
        "ownership": "external",
        "via": "electron_download",
        "sourcePath": str(file_a),
        "expectedSha256": None,
        "sourceIdentity": b_identity,
        "format": "stl",
        "title": "b-override",
        "mode": "",
        "source": "lumina",
        "summary": {},
        "createdAt": "2026-12-19T00:00:00.000Z",
    }
    _publish_pending_via_node(store.pending_dir / f"{op_id}.json", json.dumps(pending_b_payload))
    stats = store.reconcile_pending()
    assert stats["unrecoverable_pending"] == 1
    assert stats["cleared_already_committed"] == 0
    assert not (store.pending_dir / f"{op_id}.json").exists()
    assert any(p.name.startswith(f"committed_conflict_{op_id}") for p in store.quarantine_dir.iterdir())


@pytest.mark.parametrize("mode", ["active", "reconcile"])
def test_r18_p1_2_partial_pending_source_identity_resamples_complete_6_fields_and_retries_200(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    """R18 P1-2: Incomplete pending sourceIdentity (missing headSha256/headSampleBytes) MUST still
    verify provided fields, MUST re-sample a complete 6-field sourceIdentity before persisting,
    and subsequent retries on the unchanged file MUST succeed with HTTP 200."""
    token = f"r18-p1-2-{mode}-token"
    store, client, headers = _make_library_test_client(monkeypatch, tmp_path, token)

    file_a = tmp_path / f"r18_p1_2_{mode}.stl"
    _, head_a, sample_a = _write_sized_stl(file_a, _LARGE_EXTERNAL_BYTES, b"AAAA")
    st_a = file_a.stat()

    op_id = str(uuid.uuid4())
    partial_identity = {
        "size": int(st_a.st_size),
        "mtimeNs": str(st_a.st_mtime_ns),
        "mtimeMs": float(st_a.st_mtime * 1000.0),
        "ino": str(st_a.st_ino),
        "dev": str(st_a.st_dev),
        # Intentionally omitting headSha256 and headSampleBytes
    }
    pending_payload = {
        "protocol": 1,
        "opId": op_id,
        "ownership": "external",
        "via": "electron_download",
        "sourcePath": str(file_a),
        "expectedSha256": None,
        "sourceIdentity": partial_identity,
        "format": "stl",
        "title": "partial-original",
        "mode": "",
        "source": "lumina",
        "summary": {"downloadFileId": "dl_partial"},
        "createdAt": "2026-12-19T00:00:00.000Z",
    }
    _publish_pending_via_node(store.pending_dir / f"{op_id}.json", json.dumps(pending_payload))

    if mode == "active":
        r_first = client.post(
            "/api/library/deliveries/index-external",
            headers=headers,
            json={
                "external_path": str(file_a),
                "via": "electron_download",
                "op_id": op_id,
                "format_hint": "stl",
            },
        )
        assert r_first.status_code == 200, r_first.text
    else:
        stats = store.reconcile_pending()
        assert stats["reconciled_deliveries"] == 1
        assert stats["unrecoverable_pending"] == 0

    delivery = store.get_delivery(op_id)
    assert delivery is not None
    assert delivery.sha256 is None
    persisted_id = delivery.summary.get("sourceIdentity")
    assert isinstance(persisted_id, dict)
    assert persisted_id == {
        "dev": str(st_a.st_dev),
        "ino": str(st_a.st_ino),
        "size": int(st_a.st_size),
        "mtimeNs": str(st_a.st_mtime_ns),
        "headSampleBytes": sample_a,
        "headSha256": head_a,
    }
    assert delivery.summary.get("downloadFileId") == "dl_partial"

    # Subsequent retry on unchanged A MUST return HTTP 200 and the same asset_id
    r_retry = client.post(
        "/api/library/deliveries/index-external",
        headers=headers,
        json={
            "external_path": str(file_a),
            "via": "electron_download",
            "op_id": op_id,
            "format_hint": "stl",
        },
    )
    assert r_retry.status_code == 200, r_retry.text
    assert r_retry.json()["delivery"]["asset_id"] == delivery.asset_id


@pytest.mark.parametrize("file_size", [356, _LARGE_EXTERNAL_BYTES])
def test_r18_p2_commit_conflict_preserves_pending_title_and_summary_download_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_size: int,
) -> None:
    """R18 P2: Active retry omitting title/summary that hits 409 during _commit MUST NOT clobber
    existing pending/<opId>.json title or summary.downloadFileId; restoring A and reconciling
    MUST commit title='saved-original' and summary.downloadFileId='dl_A'."""
    token = f"r18-p2-{file_size}-token"
    store, client, headers = _make_library_test_client(monkeypatch, tmp_path, token)

    work_path = tmp_path / "part.stl"
    backup_a = tmp_path / "backup_a.stl"
    file_b = tmp_path / "swap_b.stl"
    _, head_a, sample_a = _write_sized_stl(work_path, file_size, b"AAAA")
    _write_sized_stl(file_b, file_size, b"BBBB")

    # Keep a hardlink to A's original inode to restore the exact same inode + bytes + mtimeNs
    os.link(work_path, backup_a)
    st_a = work_path.stat()
    orig_identity = {
        "dev": str(st_a.st_dev),
        "ino": str(st_a.st_ino),
        "size": int(st_a.st_size),
        "mtimeNs": str(st_a.st_mtime_ns),
        "mtimeMs": float(st_a.st_mtime * 1000.0),
        "headSampleBytes": sample_a,
        "headSha256": head_a,
    }

    op_id = str(uuid.uuid4())
    pending_payload = {
        "protocol": 1,
        "opId": op_id,
        "ownership": "external",
        "via": "electron_download",
        "sourcePath": str(work_path),
        "expectedSha256": None,
        "sourceIdentity": orig_identity,
        "format": "stl",
        "title": "saved-original",
        "mode": "",
        "source": "lumina",
        "summary": {"downloadFileId": "dl_A"},
        "createdAt": "2026-12-19T00:00:00.000Z",
    }
    pending_path = store.pending_dir / f"{op_id}.json"
    _publish_pending_via_node(pending_path, json.dumps(pending_payload))

    # Inject atomic swap B -> work_path right before the final os.pread inside _commit
    in_write_tx = {"active": False}
    swapped = {"done": False}
    orig_run_write_tx = LibraryStore._run_write_tx
    orig_pread = os.pread

    def _wrapped_run_write_tx(self_store: LibraryStore, fn: Any, *args: Any, **kwargs: Any) -> Any:
        in_write_tx["active"] = True
        try:
            return orig_run_write_tx(self_store, fn, *args, **kwargs)
        finally:
            in_write_tx["active"] = False

    def _wrapped_pread(fd: int, n: int, offset: int) -> bytes:
        if in_write_tx["active"] and not swapped["done"] and offset == 0:
            swapped["done"] = True
            _atomic_rename_via_node(file_b, work_path)
        return orig_pread(fd, n, offset)

    monkeypatch.setattr(LibraryStore, "_run_write_tx", _wrapped_run_write_tx)
    monkeypatch.setattr(os, "pread", _wrapped_pread)

    # Active retry OMITTING title and summary -> MUST fail with 409
    try:
        r_conflict = client.post(
            "/api/library/deliveries/index-external",
            headers=headers,
            json={
                "external_path": str(work_path),
                "via": "electron_download",
                "op_id": op_id,
                "format_hint": "stl",
            },
        )
    finally:
        monkeypatch.setattr(LibraryStore, "_run_write_tx", orig_run_write_tx)
        monkeypatch.setattr(os, "pread", orig_pread)
    assert swapped["done"] is True
    assert r_conflict.status_code == 409, r_conflict.text
    assert r_conflict.json().get("code") == "library_object_conflict"
    assert store.get_delivery(op_id) is None

    # On-disk pending/<opId>.json MUST retain original title, summary.downloadFileId, and sourceIdentity
    assert pending_path.exists()
    surviving_pending = json.loads(pending_path.read_text(encoding="utf-8"))
    assert surviving_pending["title"] == "saved-original"
    assert surviving_pending["summary"]["downloadFileId"] == "dl_A"
    assert surviving_pending["sourceIdentity"] == orig_identity

    # Restore original A inode and reconcile -> committed DB row MUST preserve title & downloadFileId
    _atomic_rename_via_node(backup_a, work_path)
    os.utime(work_path, ns=(st_a.st_atime_ns, st_a.st_mtime_ns))

    stats = store.reconcile_pending()
    assert stats["reconciled_deliveries"] == 1
    assert stats["unrecoverable_pending"] == 0
    assert not pending_path.exists()

    committed = store.get_delivery(op_id)
    assert committed is not None
    assert committed.summary.get("downloadFileId") == "dl_A"
    with sqlite3.connect(str(store.db_path)) as conn:
        row = conn.execute("SELECT title, summary_json FROM asset WHERE id = ?", (committed.asset_id,)).fetchone()
        assert row is not None
        assert row[0] == "saved-original"
        assert json.loads(row[1] or "{}").get("downloadFileId") == "dl_A"


def test_r18_p1_slicer_and_archive_reject_same_name_replacement_with_409_never_send_file_b(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R18 P1: When a registered 3MF output path is replaced with a different file B
    between resolve_output_artifact_source and read_lease, BOTH /api/slicer/launch
    and /api/library/deliveries/archive must reject with HTTP 409 (source_file_replaced),
    never return 200, never archive B, and never invoke the slicer with B."""
    import io
    import zipfile

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import dependencies as deps
    from api.file_registry import FileRegistry
    from api.routers import library as lib_router
    from api.routers import slicer as slicer_router
    from core.slicer import DetectedSlicer

    def _make_valid_3mf(tag: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("[Content_Types].xml", "<Types/>")
            zf.writestr("3D/3dmodel.model", f"<model>{tag}</model>")
        return buf.getvalue()

    out_dir = tmp_path / "output"
    out_dir.mkdir(parents=True)
    working_dir = out_dir / "slicer_working_copies"
    working_dir.mkdir(parents=True)
    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    store = LibraryStore(lib_root, cache_root=cache_root)
    registry = FileRegistry()

    file_a = out_dir / "model.3mf"
    file_b_staging = out_dir / "model_b.3mf"
    file_a.write_bytes(_make_valid_3mf("FILE_A_ORIGINAL"))
    file_b_staging.write_bytes(_make_valid_3mf("FILE_B_REPLACEMENT"))
    fid_a = registry.register_path(session_id="s-r18", path=str(file_a), filename="model.3mf")

    launched_paths: list[str] = []
    fake_slicer = DetectedSlicer(
        id="bambu_studio",
        display_name="Bambu Studio",
        exe_path="/Applications/BambuStudio.app",
    )

    monkeypatch.setattr(slicer_router, "OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr(slicer_router, "TEMP_DIR", str(out_dir))
    monkeypatch.setattr(slicer_router, "SLICER_WORKING_COPY_DIR", str(working_dir))
    monkeypatch.setattr(slicer_router, "resolve_available_slicers", lambda *_a, **_kw: ([fake_slicer], True))
    monkeypatch.setattr(
        slicer_router,
        "launch_slicer",
        lambda _sid, path, _slicers: (launched_paths.append(path) or True, "ok"),
    )

    orig_resolve = slicer_router.resolve_output_artifact_source
    replaced = {"done": False}

    def _hooked_resolve(*args, **kwargs):
        res = orig_resolve(*args, **kwargs)
        if not replaced["done"]:
            replaced["done"] = True
            os.replace(file_b_staging, file_a)
        return res

    monkeypatch.setattr(slicer_router, "resolve_output_artifact_source", _hooked_resolve)
    monkeypatch.setattr(lib_router, "resolve_output_artifact_source", _hooked_resolve)

    app = FastAPI()
    app.include_router(slicer_router.router)
    app.include_router(lib_router.router)
    app.dependency_overrides[deps.get_file_registry] = lambda: registry
    app.dependency_overrides[deps.get_library_store] = lambda: store
    client = TestClient(app, raise_server_exceptions=True)

    op_launch = str(uuid.uuid4())
    r_launch = client.post(
        "/api/slicer/launch",
        json={
            "slicer_id": "bambu_studio",
            "download_url": f"/api/files/{fid_a}",
            "op_id": op_launch,
            "title": "ShouldNotLaunchB",
        },
    )
    assert replaced["done"] is True
    assert r_launch.status_code == 409, f"Expected 409 on same-name replacement, got {r_launch.status_code}: {r_launch.text}"
    assert r_launch.json().get("code") == "source_file_replaced"
    assert launched_paths == [], "Slicer must NEVER be launched with replacement file B"
    assert store.get_delivery(op_launch) is None

    # Repeat for /api/library/deliveries/archive
    file_c = out_dir / "archive.3mf"
    file_d_staging = out_dir / "archive_d.3mf"
    file_c.write_bytes(_make_valid_3mf("FILE_C_ORIGINAL"))
    file_d_staging.write_bytes(_make_valid_3mf("FILE_D_REPLACEMENT"))
    fid_c = registry.register_path(session_id="s-r18-arch", path=str(file_c), filename="archive.3mf")
    replaced_arch = {"done": False}

    def _hooked_resolve_arch(*args, **kwargs):
        res = orig_resolve(*args, **kwargs)
        if not replaced_arch["done"]:
            replaced_arch["done"] = True
            os.replace(file_d_staging, file_c)
        return res

    monkeypatch.setattr(lib_router, "resolve_output_artifact_source", _hooked_resolve_arch)
    op_arch = str(uuid.uuid4())
    r_arch = client.post(
        "/api/library/deliveries/archive",
        json={
            "download_url": f"/api/files/{fid_c}",
            "op_id": op_arch,
            "title": "ShouldNotArchiveD",
        },
    )
    assert replaced_arch["done"] is True
    assert r_arch.status_code == 409, f"Expected 409 on archive replacement, got {r_arch.status_code}: {r_arch.text}"
    assert r_arch.json().get("code") == "source_file_replaced"
    assert store.get_delivery(op_arch) is None


def test_r18_p1_slicer_and_archive_return_410_never_500_when_registry_cleared_before_lease(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R18 P1: When registry.clear_all() wins between resolve_output_artifact_source and
    read_lease, both /api/slicer/launch and /api/library/deliveries/archive must return
    structured HTTP 410 (source_file_unavailable), never HTTP 500."""
    import io
    import zipfile

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import dependencies as deps
    from api.file_registry import FileRegistry
    from api.routers import library as lib_router
    from api.routers import slicer as slicer_router
    from core.slicer import DetectedSlicer

    def _make_valid_3mf(tag: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("[Content_Types].xml", "<Types/>")
            zf.writestr("3D/3dmodel.model", f"<model>{tag}</model>")
        return buf.getvalue()

    out_dir = tmp_path / "output"
    out_dir.mkdir(parents=True)
    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    store = LibraryStore(lib_root, cache_root=cache_root)
    registry = FileRegistry()

    file_a = out_dir / "ephemeral.3mf"
    file_a.write_bytes(_make_valid_3mf("EPHEMERAL"))
    fid_a = registry.register_path(session_id="s-r18-clear", path=str(file_a), filename="ephemeral.3mf")

    fake_slicer = DetectedSlicer(
        id="bambu_studio",
        display_name="Bambu Studio",
        exe_path="/Applications/BambuStudio.app",
    )
    monkeypatch.setattr(slicer_router, "OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr(slicer_router, "TEMP_DIR", str(out_dir))
    monkeypatch.setattr(slicer_router, "resolve_available_slicers", lambda *_a, **_kw: ([fake_slicer], True))

    orig_resolve = slicer_router.resolve_output_artifact_source

    def _clear_after_resolve(*args, **kwargs):
        res = orig_resolve(*args, **kwargs)
        registry.clear_all()
        return res

    monkeypatch.setattr(slicer_router, "resolve_output_artifact_source", _clear_after_resolve)
    monkeypatch.setattr(lib_router, "resolve_output_artifact_source", _clear_after_resolve)

    app = FastAPI()
    app.include_router(slicer_router.router)
    app.include_router(lib_router.router)
    app.dependency_overrides[deps.get_file_registry] = lambda: registry
    app.dependency_overrides[deps.get_library_store] = lambda: store
    client = TestClient(app, raise_server_exceptions=True)

    r_launch = client.post(
        "/api/slicer/launch",
        json={
            "slicer_id": "bambu_studio",
            "download_url": f"/api/files/{fid_a}",
            "op_id": str(uuid.uuid4()),
        },
    )
    assert r_launch.status_code == 410, f"Expected 410 after clear_all, got {r_launch.status_code}: {r_launch.text}"
    assert r_launch.json().get("code") == "source_file_unavailable"

    file_b = out_dir / "ephemeral_archive.3mf"
    file_b.write_bytes(_make_valid_3mf("EPHEMERAL_ARCHIVE"))
    fid_b = registry.register_path(session_id="s-r18-clear-arch", path=str(file_b), filename="ephemeral_archive.3mf")
    r_arch = client.post(
        "/api/library/deliveries/archive",
        json={
            "download_url": f"/api/files/{fid_b}",
            "op_id": str(uuid.uuid4()),
        },
    )
    assert r_arch.status_code == 410, f"Expected 410 after clear_all on archive, got {r_arch.status_code}: {r_arch.text}"
    assert r_arch.json().get("code") == "source_file_unavailable"


def test_r18_p2_cold_start_high_min_writer_version_preserves_delete_journal_mode(
    tmp_path: Path,
) -> None:
    """R18 P2: Cold-starting LibraryStore against an existing DB whose min_writer_version
    exceeds SUPPORTED_WRITER_VERSION must probe read-only first and must NOT mutate
    journal_mode from DELETE to WAL."""
    lib_root = tmp_path / "lib_future" / "v1"
    cache_root = tmp_path / "cache_future"
    store = LibraryStore(lib_root, cache_root=cache_root)
    db_path = store.db_path
    del store

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("PRAGMA journal_mode = DELETE;")
        conn.execute("UPDATE library_meta SET value = '999' WHERE key = 'min_writer_version';")
        conn.commit()
        mode_before = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
    assert mode_before == "delete"

    # Cold-start a fresh LibraryStore instance
    reopened = LibraryStore(lib_root, cache_root=cache_root)
    with sqlite3.connect(f"{db_path.absolute().as_uri()}?mode=ro", uri=True) as conn:
        mode_after_open = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
    assert mode_after_open == "delete", f"Cold start must not switch journal_mode to WAL (got {mode_after_open})"

    # Attempting a write operation must still fail with LibraryVersionIncompatibleError without switching WAL
    from core.library.store import LibraryVersionIncompatibleError

    with pytest.raises(LibraryVersionIncompatibleError):
        reopened.reconcile_pending()
    with sqlite3.connect(f"{db_path.absolute().as_uri()}?mode=ro", uri=True) as conn:
        mode_after_reconcile = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
    assert mode_after_reconcile == "delete", f"Rejected write must not switch journal_mode to WAL (got {mode_after_reconcile})"


def _make_equal_length_valid_3mf_pair() -> tuple[bytes, bytes]:
    """Create two distinct, valid 3MF ZIP payloads with identical byte length."""
    import io
    import zipfile

    buf_a = io.BytesIO()
    with zipfile.ZipFile(buf_a, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("3D/3dmodel.model", "<model>PAYLOAD_AAAA_1111</model>")
    buf_b = io.BytesIO()
    with zipfile.ZipFile(buf_b, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("3D/3dmodel.model", "<model>PAYLOAD_BBBB_2222</model>")
    bytes_a = buf_a.getvalue()
    bytes_b = buf_b.getvalue()
    assert len(bytes_a) == len(bytes_b)
    assert hashlib.sha256(bytes_a).hexdigest() != hashlib.sha256(bytes_b).hexdigest()
    return bytes_a, bytes_b


def _make_migrated_006_pg_compat_registry(db_path: Path):
    """Build a PostgresFileRegistryBackend on a migrated 006 SQLite schema."""
    pytest.importorskip("sqlalchemy")
    from sqlalchemy import create_engine, text
    from api.file_registry_postgres import PostgresFileRegistryBackend

    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE sessions (id TEXT PRIMARY KEY);
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE files (
                    id TEXT PRIMARY KEY,
                    session_id TEXT,
                    owner_id TEXT,
                    storage_kind TEXT NOT NULL,
                    storage_key TEXT NOT NULL,
                    physical_path TEXT,
                    physical_key TEXT,
                    content_sha256 TEXT,
                    pending_unlinks JSON,
                    filename TEXT NOT NULL,
                    lifecycle TEXT NOT NULL,
                    delete_on_cleanup BOOLEAN NOT NULL,
                    is_public BOOLEAN NOT NULL,
                    purpose TEXT,
                    created_at TIMESTAMP NOT NULL,
                    expires_at TIMESTAMP,
                    ttl_seconds INTEGER
                );
                """
            )
        )
    return PostgresFileRegistryBackend(engine=engine)


@pytest.mark.parametrize("backend_kind", ["memory", "postgres_compat"])
def test_r19_n1_in_place_same_inode_overwrite_rejected_memory_and_pg_compat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend_kind: str,
) -> None:
    """R19 N1: Same-path, same-inode equal-length in-place overwrite with valid 3MF B
    must be rejected with HTTP 409 source_file_replaced on both launch and archive,
    and on both memory and Postgres-compatible registries, while control and after-open
    rename still deliver A."""
    import api.dependencies as deps
    import api.routers.library as lib_router
    import api.routers.slicer as slicer_router
    from api.file_registry import FileRegistry
    from core.slicer import DetectedSlicer
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    out_dir = tmp_path / "output"
    out_dir.mkdir(parents=True)
    wc_dir = tmp_path / "wc"
    wc_dir.mkdir(parents=True)
    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    store = LibraryStore(lib_root, cache_root=cache_root)

    if backend_kind == "memory":
        registry: FileRegistry = FileRegistry()
    else:
        registry = _make_migrated_006_pg_compat_registry(tmp_path / "pg_compat.sqlite3")

    monkeypatch.setattr(slicer_router, "OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr(slicer_router, "SLICER_WORKING_COPY_DIR", str(wc_dir))
    monkeypatch.setattr(lib_router, "SLICER_WORKING_COPY_DIR", str(wc_dir))
    monkeypatch.setattr(
        slicer_router,
        "resolve_available_slicers",
        lambda sid, spath=None: ([DetectedSlicer(id="bambu_studio", display_name="Bambu Studio", exe_path="/bin/true", source="detected")], True),
    )

    launched_digests: list[str] = []

    def _fake_launch(slicer_id: str, file_path: str, custom_path=None):
        launched_digests.append(hashlib.sha256(Path(file_path).read_bytes()).hexdigest())
        return True, "launched"

    monkeypatch.setattr(slicer_router, "launch_slicer", _fake_launch)

    bytes_a, bytes_b = _make_equal_length_valid_3mf_pair()
    sha_a = hashlib.sha256(bytes_a).hexdigest()

    app = FastAPI()
    app.include_router(slicer_router.router)
    app.include_router(lib_router.router)
    app.dependency_overrides[deps.get_file_registry] = lambda: registry
    app.dependency_overrides[deps.get_library_store] = lambda: store
    client = TestClient(app, raise_server_exceptions=True)

    orig_resolve = slicer_router.resolve_output_artifact_source

    # 1) In-place equal-length overwrite after resolve and before read_lease -> 409 on both endpoints
    for endpoint_kind in ("launch", "archive"):
        target = out_dir / f"inplace_{backend_kind}_{endpoint_kind}.3mf"
        target.write_bytes(bytes_a)
        pre_st = target.stat()
        fid = registry.register_path(session_id=f"s-{backend_kind}-{endpoint_kind}", path=str(target), filename=target.name)

        def _overwrite_in_place(*args, _p=target, **kwargs):
            res = orig_resolve(*args, **kwargs)
            with open(_p, "r+b") as fh:
                fh.seek(0)
                fh.write(bytes_b)
                fh.flush()
            post_st = _p.stat()
            assert (post_st.st_dev, post_st.st_ino) == (pre_st.st_dev, pre_st.st_ino)
            assert post_st.st_size == pre_st.st_size
            return res

        monkeypatch.setattr(slicer_router, "resolve_output_artifact_source", _overwrite_in_place)
        monkeypatch.setattr(lib_router, "resolve_output_artifact_source", _overwrite_in_place)

        op_id = str(uuid.uuid4())
        if endpoint_kind == "launch":
            resp = client.post(
                "/api/slicer/launch",
                json={"slicer_id": "bambu_studio", "download_url": f"/api/files/{fid}", "op_id": op_id},
            )
        else:
            resp = client.post(
                "/api/library/deliveries/archive",
                json={"download_url": f"/api/files/{fid}", "op_id": op_id},
            )
        assert resp.status_code == 409, f"{backend_kind}/{endpoint_kind}: expected 409, got {resp.status_code}: {resp.text}"
        assert resp.json().get("code") == "source_file_replaced"
        assert store.get_delivery(op_id) is None
        assert launched_digests == []

    # 2) Restore normal resolve: control and after-open atomic rename still deliver A
    monkeypatch.setattr(slicer_router, "resolve_output_artifact_source", orig_resolve)
    monkeypatch.setattr(lib_router, "resolve_output_artifact_source", orig_resolve)

    ctrl = out_dir / f"ctrl_{backend_kind}.3mf"
    ctrl.write_bytes(bytes_a)
    fid_ctrl = registry.register_path(session_id=f"s-ctrl-{backend_kind}", path=str(ctrl), filename=ctrl.name)
    op_ctrl = str(uuid.uuid4())
    resp_ctrl = client.post(
        "/api/slicer/launch",
        json={"slicer_id": "bambu_studio", "download_url": f"/api/files/{fid_ctrl}", "op_id": op_ctrl},
    )
    assert resp_ctrl.status_code == 200, resp_ctrl.text
    assert launched_digests == [sha_a]
    assert store.get_delivery(op_ctrl) is not None

    # 3) Disabled library branch: in-place overwrite inside read_lease before copy -> 409 and temp copy removed
    app.dependency_overrides[deps.get_library_store] = lambda: None
    disabled_target = out_dir / f"disabled_inplace_{backend_kind}.3mf"
    disabled_target.write_bytes(bytes_a)
    fid_dis = registry.register_path(session_id=f"s-dis-{backend_kind}", path=str(disabled_target), filename=disabled_target.name)
    import shutil

    orig_copyfileobj = shutil.copyfileobj

    def _mutate_during_copy(fsrc, fdst, *args, **kwargs):
        with open(disabled_target, "r+b") as fh:
            fh.seek(0)
            fh.write(bytes_b)
            fh.flush()
        fsrc.seek(0)
        return orig_copyfileobj(fsrc, fdst, *args, **kwargs)

    monkeypatch.setattr(slicer_router.shutil, "copyfileobj", _mutate_during_copy)
    before_wc = set(wc_dir.iterdir())
    resp_dis = client.post(
        "/api/slicer/launch",
        json={"slicer_id": "bambu_studio", "download_url": f"/api/files/{fid_dis}", "op_id": str(uuid.uuid4())},
    )
    assert resp_dis.status_code == 409, f"disabled launch expected 409, got {resp_dis.status_code}: {resp_dis.text}"
    assert resp_dis.json().get("code") == "source_file_replaced"
    assert set(wc_dir.iterdir()) == before_wc
    if backend_kind != "memory":
        registry.dispose()


@pytest.mark.skipif(os.name == "nt", reason="POSIX chmod 000 permission test")
def test_r19_n2_unreadable_source_file_returns_409_never_500(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R19 N2: Revoking read permission (chmod 000) or replacing with a 000 file after resolve
    must map to structured HTTP 409 (never 500) on both slicer/launch and library/deliveries/archive."""
    import api.dependencies as deps
    import api.routers.library as lib_router
    import api.routers.slicer as slicer_router
    from api.file_registry import FileRegistry
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("chmod 000 does not block root reads")

    out_dir = tmp_path / "output"
    out_dir.mkdir(parents=True)
    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    store = LibraryStore(lib_root, cache_root=cache_root)
    registry = FileRegistry()
    monkeypatch.setattr(slicer_router, "OUTPUT_DIR", str(out_dir))

    bytes_a, bytes_b = _make_equal_length_valid_3mf_pair()
    orig_resolve = slicer_router.resolve_output_artifact_source

    app = FastAPI()
    app.include_router(slicer_router.router)
    app.include_router(lib_router.router)
    app.dependency_overrides[deps.get_file_registry] = lambda: registry
    app.dependency_overrides[deps.get_library_store] = lambda: store
    client = TestClient(app, raise_server_exceptions=True)

    for scenario in ("chmod_000", "replace_000"):
        for endpoint_kind in ("launch", "archive"):
            target = out_dir / f"{scenario}_{endpoint_kind}.3mf"
            target.write_bytes(bytes_a)
            fid = registry.register_path(session_id=f"s-{scenario}-{endpoint_kind}", path=str(target), filename=target.name)

            def _inject(*args, _p=target, _sc=scenario, **kwargs):
                res = orig_resolve(*args, **kwargs)
                if _sc == "chmod_000":
                    os.chmod(_p, 0o000)
                else:
                    locked = _p.with_suffix(".locked.3mf")
                    locked.write_bytes(bytes_b)
                    os.chmod(locked, 0o000)
                    os.replace(locked, _p)
                return res

            monkeypatch.setattr(slicer_router, "resolve_output_artifact_source", _inject)
            monkeypatch.setattr(lib_router, "resolve_output_artifact_source", _inject)
            try:
                if endpoint_kind == "launch":
                    resp = client.post(
                        "/api/slicer/launch",
                        json={"slicer_id": "bambu_studio", "download_url": f"/api/files/{fid}", "op_id": str(uuid.uuid4())},
                    )
                else:
                    resp = client.post(
                        "/api/library/deliveries/archive",
                        json={"download_url": f"/api/files/{fid}", "op_id": str(uuid.uuid4())},
                    )
                assert resp.status_code == 409, f"{scenario}/{endpoint_kind}: got {resp.status_code}: {resp.text}"
                expected_code = "source_file_unreadable" if scenario == "chmod_000" else "source_file_replaced"
                assert resp.json().get("code") == expected_code
            finally:
                if target.exists():
                    os.chmod(target, 0o600)


@pytest.mark.parametrize("field_kind", ["user_version", "schema_version"])
def test_r19_n4_cold_start_high_user_or_schema_version_preserves_delete_journal_mode(
    tmp_path: Path,
    field_kind: str,
) -> None:
    """R19 N4: Cold-starting LibraryStore against an existing DB whose PRAGMA user_version
    or library_meta.schema_version exceeds SUPPORTED_WRITER_VERSION must keep journal_mode=DELETE
    unchanged and reject writes with LibraryVersionIncompatibleError."""
    from core.library.store import LibraryVersionIncompatibleError

    lib_root = tmp_path / f"lib_{field_kind}" / "v1"
    cache_root = tmp_path / f"cache_{field_kind}"
    store = LibraryStore(lib_root, cache_root=cache_root)
    db_path = store.db_path
    del store

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("PRAGMA journal_mode = DELETE;")
        if field_kind == "user_version":
            conn.execute("PRAGMA user_version = 999;")
        else:
            conn.execute("UPDATE library_meta SET value = '999' WHERE key = 'schema_version';")
        conn.commit()
        mode_before = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
    assert mode_before == "delete"

    reopened = LibraryStore(lib_root, cache_root=cache_root)
    with sqlite3.connect(f"{db_path.absolute().as_uri()}?mode=ro", uri=True) as conn:
        mode_after_open = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
    assert mode_after_open == "delete", f"{field_kind}: cold start switched journal_mode to {mode_after_open}"

    with pytest.raises(LibraryVersionIncompatibleError):
        reopened.reconcile_pending()
    with sqlite3.connect(f"{db_path.absolute().as_uri()}?mode=ro", uri=True) as conn:
        mode_after_reject = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
    assert mode_after_reject == "delete", f"{field_kind}: rejected write switched journal_mode to {mode_after_reject}"


def test_r19_n5_disabled_library_launch_copy_failure_no_double_close_ebadf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R19 N5: When shutil.copyfileobj fails in the disabled-library _create_launch_copy branch,
    ownership of dup_fd has already transferred to os.fdopen(closefd=True); no duplicate os.close
    (EBADF) may occur and the caller's source_fd must remain open."""
    import errno
    import api.routers.slicer as slicer_router
    from api.file_registry import FileRegistry

    wc_dir = tmp_path / "wc"
    wc_dir.mkdir(parents=True)
    monkeypatch.setattr(slicer_router, "SLICER_WORKING_COPY_DIR", str(wc_dir))

    src_file = tmp_path / "model.3mf"
    bytes_a, _ = _make_equal_length_valid_3mf_pair()
    src_file.write_bytes(bytes_a)
    registry = FileRegistry()

    close_errors: list[int] = []
    real_close = os.close

    def _tracking_close(fd: int) -> None:
        try:
            real_close(fd)
        except OSError as exc:
            if exc.errno is not None:
                close_errors.append(exc.errno)
            raise

    def _failing_copy(fsrc, fdst, *args, **kwargs):
        raise OSError("simulated disk full during copy")

    monkeypatch.setattr(slicer_router.os, "close", _tracking_close)
    monkeypatch.setattr(slicer_router.shutil, "copyfileobj", _failing_copy)

    src_fd = os.open(str(src_file), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        with pytest.raises(OSError, match="simulated disk full"):
            slicer_router._create_launch_copy(
                str(src_file),
                registry,
                library_store=None,
                asset_id=None,
                source_fd=src_fd,
            )
        assert errno.EBADF not in close_errors, f"Duplicate os.close triggered EBADF: {close_errors}"
        assert os.fstat(src_fd).st_size == len(bytes_a)
        assert list(wc_dir.iterdir()) == []
    finally:
        real_close(src_fd)


def test_r20_n1a_enospc_and_inplace_overwrite_quarantined_by_reconcile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R20 N1-a: First pending JSON must persist lease expectedSha256 before copying so
    ENOSPC + in-place overwrite with B causes reconcile_pending() to quarantine instead of committing B."""
    import errno
    import json
    import core.library.store as store_mod

    out_dir = tmp_path / "output"
    out_dir.mkdir(parents=True)
    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    store = LibraryStore(lib_root, cache_root=cache_root, forbidden_roots=[out_dir])

    bytes_a, bytes_b = _make_equal_length_valid_3mf_pair()
    sha_a = hashlib.sha256(bytes_a).hexdigest()
    target = out_dir / "enospc_inplace.3mf"
    target.write_bytes(bytes_a)

    op_id = str(uuid.uuid4())

    def _enospc_after_overwrite(*args, **kwargs):
        with open(target, "r+b") as fh:
            fh.seek(0)
            fh.write(bytes_b)
            fh.flush()
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(store_mod, "_stream_copy_fd_and_hash", _enospc_after_overwrite)

    with pytest.raises(OSError) as exc_info:
        store.record_managed_delivery(
            str(target),
            via="slicer_direct",
            op_id=op_id,
            format_hint="3mf",
            kind="model",
            expected_source_sha256=sha_a,
        )
    assert exc_info.value.errno == errno.ENOSPC

    pending_file = lib_root / "pending" / f"{op_id}.json"
    assert pending_file.is_file()
    pending_data = json.loads(pending_file.read_text(encoding="utf-8"))
    assert pending_data.get("expectedSha256") == sha_a

    # Restore normal I/O, reopen store, and run reconcile_pending -> must quarantine, never commit B
    monkeypatch.undo()
    reopened = LibraryStore(lib_root, cache_root=cache_root, forbidden_roots=[out_dir])
    report = reopened.reconcile_pending()
    assert report["reconciled_deliveries"] == 0
    assert report["unrecoverable_pending"] >= 1
    assert reopened.get_delivery(op_id) is None


def test_r20_n1b_missing_digest_rejected_and_unmigrated_005_fails_loudly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R20 N1-b: Historical 005 rows with NULL content_sha256 (and digest-less mock entries)
    must be rejected with 409 source_file_replaced on both launch and archive; unmigrated 005
    schemas must NOT be auto-ALTERed and must fail loudly without issuing digest-less IDs."""
    pytest.importorskip("sqlalchemy")
    from datetime import datetime, timezone
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, inspect as sa_inspect, text
    import api.dependencies as deps
    import api.routers.library as lib_router
    import api.routers.slicer as slicer_router
    from api.file_registry import FileRegistry
    from api.file_registry_postgres import PostgresFileRegistryBackend
    from core.slicer import DetectedSlicer

    out_dir = tmp_path / "output"
    out_dir.mkdir(parents=True)
    wc_dir = tmp_path / "wc"
    wc_dir.mkdir(parents=True)
    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    store = LibraryStore(lib_root, cache_root=cache_root)

    monkeypatch.setattr(slicer_router, "OUTPUT_DIR", str(out_dir))
    monkeypatch.setattr(slicer_router, "SLICER_WORKING_COPY_DIR", str(wc_dir))
    monkeypatch.setattr(lib_router, "SLICER_WORKING_COPY_DIR", str(wc_dir))
    monkeypatch.setattr(
        slicer_router,
        "resolve_available_slicers",
        lambda sid, spath=None: ([DetectedSlicer(id="bambu_studio", display_name="Bambu Studio", exe_path="/bin/true", source="detected")], True),
    )
    monkeypatch.setattr(slicer_router, "launch_slicer", lambda *a, **kw: (True, "launched"))

    bytes_a, _ = _make_equal_length_valid_3mf_pair()

    # 1) Unmigrated 005 DB: instantiation must NOT run ALTER TABLE, register_path must raise RuntimeError
    engine_005 = create_engine(f"sqlite:///{tmp_path / 'unmigrated_005.sqlite3'}")
    with engine_005.begin() as conn:
        conn.execute(text("CREATE TABLE sessions (id TEXT PRIMARY KEY);"))
        conn.execute(
            text(
                """
                CREATE TABLE files (
                    id TEXT PRIMARY KEY,
                    session_id TEXT,
                    owner_id TEXT,
                    storage_kind TEXT NOT NULL,
                    storage_key TEXT NOT NULL,
                    physical_path TEXT,
                    physical_key TEXT,
                    pending_unlinks JSON,
                    filename TEXT NOT NULL,
                    lifecycle TEXT NOT NULL,
                    delete_on_cleanup BOOLEAN NOT NULL,
                    is_public BOOLEAN NOT NULL,
                    purpose TEXT,
                    created_at TIMESTAMP NOT NULL,
                    expires_at TIMESTAMP,
                    ttl_seconds INTEGER
                );
                """
            )
        )
    pg_005 = PostgresFileRegistryBackend(engine=engine_005)
    try:
        cols_after_init = {c["name"] for c in sa_inspect(engine_005).get_columns("files")}
        assert "content_sha256" not in cols_after_init, "Startup must not auto-ALTER files table"
        sample = out_dir / "unmigrated.3mf"
        sample.write_bytes(bytes_a)
        with pytest.raises(RuntimeError, match="content_sha256"):
            pg_005.register_path(session_id="s-005", path=str(sample), filename=sample.name)
    finally:
        pg_005.dispose()

    # 2) Migrated 006 DB with historical NULL content_sha256 row -> both launch and archive return 409
    pg_006 = _make_migrated_006_pg_compat_registry(tmp_path / "migrated_006_null.sqlite3")
    try:
        legacy_file = out_dir / "legacy_005_row.3mf"
        legacy_file.write_bytes(bytes_a)
        legacy_id = uuid.uuid4()
        with pg_006._engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO files (
                        id, session_id, owner_id, storage_kind, storage_key, physical_path,
                        physical_key, content_sha256, pending_unlinks, filename, lifecycle,
                        delete_on_cleanup, is_public, purpose, created_at, expires_at, ttl_seconds
                    ) VALUES (
                        :id, NULL, 'legacy-sess', 'local', :path, :path,
                        :pkey, NULL, NULL, :fname, 'session_bound',
                        0, 1, NULL, :created_at, NULL, NULL
                    )
                    """
                ),
                {
                    "id": legacy_id.hex,
                    "path": str(legacy_file),
                    "pkey": pg_006._path_key(str(legacy_file)),
                    "fname": legacy_file.name,
                    "created_at": datetime.now(timezone.utc),
                },
            )

        # Also test in-memory registry entry with content_sha256=None
        mem_reg = FileRegistry()
        mem_file = out_dir / "mem_null_digest.3mf"
        mem_file.write_bytes(bytes_a)
        mem_fid = mem_reg.register_path(session_id="s-mem", path=str(mem_file), filename=mem_file.name)
        mem_reg._registry[mem_fid]["content_sha256"] = None

        for label, reg, fid in (("pg_null", pg_006, str(legacy_id)), ("mem_null", mem_reg, mem_fid)):
            app = FastAPI()
            app.include_router(slicer_router.router)
            app.include_router(lib_router.router)

            def _bind_reg(target_reg: FileRegistry):
                return lambda: target_reg

            app.dependency_overrides[deps.get_file_registry] = _bind_reg(reg)
            app.dependency_overrides[deps.get_library_store] = lambda: store
            client = TestClient(app, raise_server_exceptions=True)

            r_launch = client.post(
                "/api/slicer/launch",
                json={"slicer_id": "bambu_studio", "download_url": f"/api/files/{fid}", "op_id": str(uuid.uuid4())},
            )
            assert r_launch.status_code == 409, f"{label} launch expected 409, got {r_launch.status_code}: {r_launch.text}"
            assert r_launch.json().get("code") == "source_file_replaced"

            r_arch = client.post(
                "/api/library/deliveries/archive",
                json={"download_url": f"/api/files/{fid}", "op_id": str(uuid.uuid4())},
            )
            assert r_arch.status_code == 409, f"{label} archive expected 409, got {r_arch.status_code}: {r_arch.text}"
            assert r_arch.json().get("code") == "source_file_replaced"
    finally:
        pg_006.dispose()


def test_r20_migration_006_upgrade_is_idempotent(tmp_path: Path) -> None:
    """R20: Alembic migration 006 upgrade() must add content_sha256 on 005 schemas and succeed
    idempotently without DuplicateColumn when the column already exists."""
    pytest.importorskip("sqlalchemy")
    alembic_runtime = pytest.importorskip("alembic.runtime.migration")
    alembic_ops = pytest.importorskip("alembic.operations")
    import importlib.util
    from sqlalchemy import create_engine, inspect as sa_inspect, text

    mig_path = Path(__file__).resolve().parent.parent / "api" / "migrations" / "versions" / "006_file_content_sha256.py"
    spec = importlib.util.spec_from_file_location("mig_006_mod", mig_path)
    assert spec is not None and spec.loader is not None
    mig_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig_mod)

    engine = create_engine(f"sqlite:///{tmp_path / 'mig_006_idempotent.sqlite3'}")
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE files (id TEXT PRIMARY KEY, storage_key TEXT NOT NULL);"))
        # First upgrade: adds column
        with engine.begin() as conn:
            ctx = alembic_runtime.MigrationContext.configure(conn)
            with alembic_ops.Operations.context(ctx):
                mig_mod.upgrade()
        assert "content_sha256" in {c["name"] for c in sa_inspect(engine).get_columns("files")}

        # Second upgrade on already-present column: must NOT raise DuplicateColumn
        with engine.begin() as conn:
            ctx = alembic_runtime.MigrationContext.configure(conn)
            with alembic_ops.Operations.context(ctx):
                mig_mod.upgrade()
        assert "content_sha256" in {c["name"] for c in sa_inspect(engine).get_columns("files")}
    finally:
        engine.dispose()


def test_r20_digest_mismatch_cleanup_preserves_foreign_pending_inode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R20 P2: When staging detects a source digest mismatch, pending cleanup must pass
    expected_file_identity so a concurrently replaced foreign pending record is never deleted."""
    import json
    import core.library.store as store_mod
    from core.library.store import LibrarySourceReplacedError

    out_dir = tmp_path / "output"
    out_dir.mkdir(parents=True)
    lib_root = tmp_path / "lib" / "v1"
    cache_root = tmp_path / "cache"
    store = LibraryStore(lib_root, cache_root=cache_root, forbidden_roots=[out_dir])

    bytes_a, bytes_b = _make_equal_length_valid_3mf_pair()
    sha_a = hashlib.sha256(bytes_a).hexdigest()
    target = out_dir / "foreign_pending.3mf"
    target.write_bytes(bytes_a)
    op_id = str(uuid.uuid4())
    pending_path = lib_root / "pending" / f"{op_id}.json"

    orig_stream_copy = store_mod._stream_copy_fd_and_hash

    def _swap_source_and_foreign_pending(*args, **kwargs):
        with open(target, "r+b") as fh:
            fh.seek(0)
            fh.write(bytes_b)
            fh.flush()
        # Atomically replace pending/<op_id>.json with a new inode belonging to another writer
        foreign_tmp = lib_root / "pending" / f".foreign-{uuid.uuid4().hex}.tmp"
        foreign_tmp.write_text(json.dumps({"opId": op_id, "title": "foreign-writer"}), encoding="utf-8")
        os.replace(foreign_tmp, pending_path)
        return orig_stream_copy(*args, **kwargs)

    monkeypatch.setattr(store_mod, "_stream_copy_fd_and_hash", _swap_source_and_foreign_pending)

    with pytest.raises(LibrarySourceReplacedError):
        store.record_managed_delivery(
            str(target),
            via="slicer_direct",
            op_id=op_id,
            format_hint="3mf",
            kind="model",
            expected_source_sha256=sha_a,
        )

    assert pending_path.is_file(), "Foreign pending record with different inode must survive cleanup"
    assert json.loads(pending_path.read_text(encoding="utf-8")).get("title") == "foreign-writer"
