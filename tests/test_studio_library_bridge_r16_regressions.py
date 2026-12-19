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
