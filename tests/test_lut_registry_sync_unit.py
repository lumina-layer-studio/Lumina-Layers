"""Unit tests for cloud LUT registry sync.

These tests cover the local security boundary for catalog/install without
calling the production registry service.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import sqlite3
import ssl
import time
import zipfile
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from itertools import count
from pathlib import Path, PurePosixPath
from threading import Event
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import msgpack
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.app import create_app
from api.routers import lut as lut_router
from api.routers.lut_registry import router as lut_registry_router
from api.services import lut_registry_sync as sync
from core import registry_catalog_cache
from core.lut_board_preview import lut_board_preview
from utils.lut_manager import LUTManager


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _registry_lut_content_hash(lut_path: str, lut_bytes: bytes) -> str:
    lut_sha = _sha256(lut_bytes)
    logical_name = PurePosixPath(lut_path).name
    return hashlib.sha256(f"{logical_name}:{lut_sha}".encode("utf-8")).hexdigest()


_DEFAULT_LUT_BYTES = json.dumps(
    {
        "color_mode": "4-Color (RYBW)",
        "entries": [
            {
                "recipe": ["White", "White", "White", "White", "White"],
                "rgb": [255, 255, 255],
            }
        ],
    },
    separators=(",", ":"),
).encode("utf-8")


def _npy_lut_bytes() -> bytes:
    output = io.BytesIO()
    np.save(output, np.array([[255, 255, 255]], dtype=np.uint8))
    return output.getvalue()


def _npz_lut_bytes() -> bytes:
    output = io.BytesIO()
    np.savez(
        output,
        rgb=np.array([[255, 255, 255]], dtype=np.uint8),
        stacks=np.array([[0, 0, 0, 0, 0]], dtype=np.int32),
    )
    return output.getvalue()


def _msgpack_lut_bytes() -> bytes:
    return msgpack.packb(
        [
            {
                "recipe": ["White", "White", "White", "White", "White"],
                "rgb": [255, 255, 255],
            }
        ],
        use_bin_type=True,
    )


def _bundle_bytes(
    lut_bytes: bytes = _DEFAULT_LUT_BYTES,
    *,
    lut_path: str = "payload/cloud_lut.json",
    package_extra: dict[str, Any] | None = None,
    file_extra: dict[str, Any] | None = None,
    extra_file: str | None = None,
    extra_dir: str | None = None,
    include_parent_dirs: bool = False,
    symlink_file: str | None = None,
    omit_lut_file: bool = False,
    duplicate_lut_file: bool = False,
    omit_content_hash: bool = False,
) -> bytes:
    file_entry = {
        "role": "lut_file",
        "path": lut_path,
        "sha256": _sha256(lut_bytes),
        "bytes": len(lut_bytes),
        "content_hash": _sha256(lut_bytes),
    }
    if omit_content_hash:
        file_entry.pop("content_hash")
    if file_extra:
        file_entry.update(file_extra)
    files = [] if omit_lut_file else [file_entry]
    if duplicate_lut_file:
        files.append({**file_entry, "path": "payload/second.json"})
    manifest = {
        "schema_version": "1.0",
        "files": files,
    }
    if package_extra:
        manifest.update(package_extra)

    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zf:
        if include_parent_dirs:
            parent = PurePosixPath(lut_path).parent
            parts = parent.parts
            for index in range(1, len(parts) + 1):
                zf.writestr("/".join(parts[:index]) + "/", b"")
        zf.writestr("lumina_lut_bundle.json", json.dumps(manifest))
        if not omit_lut_file:
            zf.writestr(lut_path, lut_bytes)
        if duplicate_lut_file:
            zf.writestr("payload/second.json", lut_bytes)
        if extra_file is not None:
            zf.writestr(extra_file, b"extra")
        if extra_dir is not None:
            zf.writestr(extra_dir.rstrip("/") + "/", b"")
        if symlink_file is not None:
            info = zipfile.ZipInfo(symlink_file)
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, b"target")
    return output.getvalue()


def _entry(package_data: bytes, **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "lut_id": "official/test-lut",
        "revision_id": "rev-1",
        "content_hash": _sha256(_DEFAULT_LUT_BYTES),
        "channel": "official",
        "visibility": "public",
        "local_path": "Official/Test/test_lut.json",
        "display": {"name": "Test LUT"},
        "compatibility": {"color_modes": ["4-Color (RYBW)"]},
        "package_url": "/api/material-registry/v1/luts/packages/test.zip",
        "package_sha256": _sha256(package_data),
        "package_bytes": len(package_data),
    }
    data.update(overrides)
    return data


def _registry_catalog_page(request: httpx.Request, listed: list[dict[str, Any]]) -> httpx.Response:
    start = int(request.url.params["offset"])
    size = int(request.url.params["limit"])
    return httpx.Response(200, json={
        "luts": listed[start:start + size], "offset": start, "total_count": len(listed),
    })


@pytest.mark.parametrize("private_channels", [False, True])
def test_install_failover_keeps_verified_identity_and_private_channel_boundary(monkeypatch, private_channels):
    primary = "https://primary.test/api/material-registry/v1"
    backup = "https://backup.test/api/material-registry/v1"
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", primary)
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_FALLBACK_URL", backup)
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_CHANNELS", "official")
    monkeypatch.delenv("LUMINA_LUT_REGISTRY_TOKEN", raising=False)
    monkeypatch.delenv("LUMINA_MATERIAL_REGISTRY_TOKEN", raising=False)
    package = _bundle_bytes()
    entry = _entry(package, package_url=backup + "/luts/packages/test.zip")
    calls = []
    def handle(request):
        calls.append((request.url.host, request.url.path))
        if request.url.path.endswith("/catalog"):
            if private_channels:
                return httpx.Response(200, json={"items": [{**entry, "package_url": primary + "/luts/packages/test.zip"}]})
            if request.url.host == "primary.test":
                return httpx.Response(503)
            return httpx.Response(200, json={"items": [entry]})
        if request.url.host == "primary.test":
            return httpx.Response(503)
        return httpx.Response(200, content=package)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        if private_channels:
            with pytest.raises(sync.LutRegistryRemoteError):
                sync.install_lut_package(lut_id=entry["lut_id"], revision_id=entry["revision_id"],
                                         channels=["team"], client=client)
            assert all(host == "primary.test" for host, _ in calls)
        else:
            record = sync.install_lut_package(lut_id=entry["lut_id"], revision_id=entry["revision_id"], client=client)
            assert record["revision_id"] == entry["revision_id"]
            assert (Path(LUTManager.LUT_PRESET_DIR) / record["installed_path"]).read_bytes() == _DEFAULT_LUT_BYTES
            assert [host for host, _ in calls] == ["primary.test", "backup.test", "primary.test", "backup.test"]


def _catalog_install_client(
    entry: dict[str, Any],
    package: bytes,
    *,
    requests: list[httpx.Request] | None = None,
    package_status: int = 200,
    package_headers: dict[str, str] | None = None,
) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        if request.url.path.endswith("/luts/catalog"):
            return httpx.Response(200, json={"items": [entry], "total": 1})
        return httpx.Response(
            package_status,
            content=package,
            headers=package_headers,
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def _install_catalog_entry(
    entry: dict[str, Any],
    package: bytes,
    *,
    requests: list[httpx.Request] | None = None,
    package_status: int = 200,
    package_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    client = _catalog_install_client(
        entry,
        package,
        requests=requests,
        package_status=package_status,
        package_headers=package_headers,
    )
    return sync.install_lut_package(
        lut_id=str(entry["lut_id"]),
        revision_id=str(entry["revision_id"]),
        client=client,
    )


@pytest.fixture(autouse=True)
def _isolated_lut_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    original = LUTManager.LUT_PRESET_DIR
    monkeypatch.setattr(LUTManager, "LUT_PRESET_DIR", str(tmp_path / "lut-preset"))
    LUTManager.invalidate_preset_cache()
    try:
        yield Path(LUTManager.LUT_PRESET_DIR)
    finally:
        monkeypatch.setattr(LUTManager, "LUT_PRESET_DIR", original)
        LUTManager.invalidate_preset_cache()


@pytest.fixture
def desktop_registry(monkeypatch):
    base = "https://registry.example/api/material-registry/v1"
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", base)
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_FALLBACK_URL", "")
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_CHANNELS", "official,community")
    monkeypatch.delenv("LUMINA_LUT_REGISTRY_TOKEN", raising=False)
    monkeypatch.delenv("LUMINA_MATERIAL_REGISTRY_TOKEN", raising=False)

    def connect(handler):
        transport = httpx.MockTransport(handler)
        monkeypatch.setattr(sync, "_make_http_client", lambda: httpx.Client(transport=transport))

    return connect


@pytest.fixture
def registry_api() -> Iterator[TestClient]:
    app = FastAPI()
    app.include_router(lut_registry_router)
    with TestClient(app) as client:
        yield client


def _expire_lut_catalog_snapshots():
    directory = LUTManager.cloud_lut_sync_dir() / "catalogs"
    snapshots = list(directory.glob("*.json"))
    assert snapshots
    for path in snapshots:
        payload = json.loads(path.read_text("utf-8"))
        payload["fetched_at"] = "2000-01-01T00:00:00+00:00"
        path.write_text(json.dumps(payload), encoding="utf-8")


@pytest.mark.parametrize("damage", [None, "sha256", "length"])
def test_desktop_install_reuses_browsed_revision_and_verifies_package(
    desktop_registry, _isolated_lut_dir, damage,
):
    package = _bundle_bytes()
    entry = _entry(package)
    calls = []

    def handle(request):
        calls.append(request.url)
        if request.url.path.endswith("/catalog"):
            if len(calls) != 1:
                raise ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
            assert request.url.params["limit"] == "100"
            return httpx.Response(200, json={"items": [entry], "offset": 100, "total": 101})
        assert request.url.path.endswith("/luts/packages/test.zip")
        content = package if damage is None else b"x" * (len(package) - int(damage == "length"))
        return httpx.Response(200, content=content)

    desktop_registry(handle)
    sync.fetch_remote_catalog(limit=100, offset=100)

    def install():
        return sync.install_lut_package(lut_id=entry["lut_id"], revision_id=entry["revision_id"])

    if damage is None:
        record = install()
        assert (_isolated_lut_dir / record["installed_path"]).read_bytes() == _DEFAULT_LUT_BYTES
        assert sync.read_installed_index()["luts"]["official/test-lut@rev-1"]["package_sha256"] == _sha256(package)
    else:
        with pytest.raises(sync.LutRegistryPackageError, match="sha256|Content-Length"):
            install()
        assert not list(LUTManager.cloud_lut_dir().rglob("*.json"))
        assert not sync.read_installed_index()["luts"]
    assert len(calls) == 2


def test_expired_desktop_page_resolves_exact_install_only_after_network_failure(desktop_registry):
    package = _bundle_bytes()
    entry = _entry(package)
    calls = []

    def handle(request):
        calls.append(request.url)
        if request.url.path.endswith("/catalog"):
            if len(calls) > 1:
                raise ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
            return httpx.Response(200, json={"luts": [entry], "total_count": 101, "offset": 100})
        return httpx.Response(200, content=package)

    desktop_registry(handle)
    sync.fetch_remote_catalog(limit=100, offset=100)
    _expire_lut_catalog_snapshots()
    record = sync.install_lut_package(lut_id=entry["lut_id"], revision_id=entry["revision_id"])
    assert record["content_hash"] == entry["content_hash"]
    assert [url.params.get("limit") for url in calls] == ["100", "200", "200", None]


def test_desktop_previews_project_requested_boards_and_retry_missing_art(desktop_registry):
    board = lut_board_preview(np.array([[14, 31, 201]], dtype=np.uint8), None, {})
    def row(lut_id, display):
        return {"lut_id": lut_id, "revision_id": "r1", "content_hash": _sha256(lut_id.encode()), "display": display}
    listed = [row(f"unrelated-{i}", board) for i in range(26)]
    listed += [row("embedded", board), row("separate", {"lut_board_available": True})]
    requests = []
    online = False
    def handle(request):
        ids = request.url.params.get_list("preview_id")
        requests.append(ids)
        if not ids:
            return httpx.Response(200, json={"luts": listed, "total_count": len(listed), "offset": 0})
        if not online:
            raise httpx.ReadError("Connection reset by peer", request=request)
        return httpx.Response(200, json={"previews": [row("separate", board)]})

    desktop_registry(handle)
    listing = sync.fetch_remote_catalog(limit=100)
    previews = sync.fetch_remote_catalog(preview_ids=["embedded"], limit=1)
    assert previews == {"source_scope": listing["source_scope"], "previews": [row("embedded", board)]}
    assert requests == [[]]
    # An availability flag cannot synthesize the missing artwork or prevent a later retry.
    partial = sync.fetch_remote_catalog(preview_ids=["embedded", "separate"], limit=2)
    assert partial["previews"] == [row("embedded", board)]
    assert requests[-1] == ["embedded", "separate"]
    online = True
    assert sync.fetch_remote_catalog(preview_ids=["separate"], limit=1)["previews"] == [row("separate", board)]
    count = len(requests)
    online = False
    combined = sync.fetch_remote_catalog(preview_ids=["embedded", "separate"], limit=2)["previews"]
    assert {item["lut_id"]: item["display"] for item in combined} == {"embedded": board, "separate": board}
    assert len(requests) == count


def test_cached_preview_batch_drops_replaced_revision_after_explicit_refresh(desktop_registry):
    board = lut_board_preview(np.array([[5, 53, 71]], dtype=np.uint8), None, {})
    row = {"lut_id": "paper", "revision_id": "r1", "content_hash": "h1"}
    online = True
    calls = []

    def handle(request):
        calls.append(request)
        if not online:
            raise httpx.ReadError("connection reset", request=request)
        if request.url.params.get("preview_id"):
            return httpx.Response(200, json={"previews": [{**row, "display": board}]})
        return httpx.Response(200, json={"luts": [{**row, "display": {"lut_board_available": True}}], "total_count": 1})

    desktop_registry(handle)
    sync.fetch_remote_catalog(limit=100)
    assert sync.fetch_remote_catalog(preview_ids=["paper"], limit=1)["previews"][0]["revision_id"] == "r1"
    row.update(revision_id="r2", content_hash="h2")
    assert sync.fetch_remote_catalog(limit=100, refresh=True)["items"][0]["content_hash"] == "h2"
    online = False
    assert sync.fetch_remote_catalog(preview_ids=["paper"], limit=1)["previews"] == []
    online = True
    assert sync.fetch_remote_catalog(preview_ids=["paper"], limit=1)["previews"][0]["revision_id"] == "r2"
    assert [r.url.params.get("preview_id") for r in calls] == [None, "paper", None, "paper", "paper", "paper"]


def test_incomplete_preview_refresh_preserves_verified_art_for_later_offline_read(desktop_registry):
    board = lut_board_preview(np.array([[5, 53, 71]], dtype=np.uint8), None, {})
    items = [{"lut_id": key, "revision_id": "r1", "content_hash": key, "display": board} for key in ("A", "B")]
    published = items

    def handle(request):
        if published is None:
            raise httpx.ReadError("connection reset", request=request)
        return httpx.Response(200, json={"previews": published})

    desktop_registry(handle)
    def previews(*, refresh=False):
        return sync.fetch_remote_catalog(preview_ids=["A", "B"], limit=2, refresh=refresh)["previews"]
    assert previews() == items
    published = items[:1]
    assert previews(refresh=True) == items[:1]
    _expire_lut_catalog_snapshots()
    published = None
    assert previews() == items


@pytest.mark.parametrize("b_hash_changes", [False, True], ids=["unchanged-B", "new-hash-for-B-r1"])
@pytest.mark.parametrize("preview_arrives_first", [False, True], ids=["listing-first", "preview-first"])
def test_partial_preview_refresh_persists_new_art_and_only_current_cached_boards(
    desktop_registry, b_hash_changes: bool, preview_arrives_first: bool,
) -> None:
    def artwork(lut_id: str, revision_id: str, first: int) -> dict[str, Any]:
        colors = np.arange(first, first + 12, dtype=np.uint8).reshape(4, 3)
        return {
            "lut_id": lut_id, "revision_id": revision_id, "content_hash": _sha256(colors.tobytes()),
            "display": lut_board_preview(colors, None, {}),
        }

    old_a, new_a = artwork("A", "r1", 10), artwork("A", "r2", 60)
    old_b = artwork("B", "r1", 110)
    listed = delivered = [old_a, old_b]

    def serve(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/luts/catalog")
        if request.url.params.get_list("preview_id"):
            return httpx.Response(200, json={"previews": delivered})
        rows = [{**row, "display": {"lut_board_available": True}} for row in listed]
        return httpx.Response(200, json={"luts": rows, "total_count": len(rows), "offset": 0})

    def previews(*, refresh: bool = False) -> list[dict[str, Any]]:
        response = sync.fetch_remote_catalog(preview_ids=["A", "B"], limit=2, refresh=refresh)
        return sorted(response["previews"], key=lambda row: row["lut_id"])

    desktop_registry(serve)
    assert sync.fetch_remote_catalog(limit=100)["total"] == 2
    assert previews() == [old_a, old_b]
    delivered = [new_a]
    if preview_arrives_first:
        assert previews(refresh=True) == [new_a]
    listed = [new_a, artwork("B", "r1", 160) if b_hash_changes else old_b]
    assert sync.fetch_remote_catalog(limit=100, refresh=True)["items"][0]["content_hash"] == new_a["content_hash"]
    if not preview_arrives_first:
        assert previews() == [new_a]

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("connection reset", request=request)

    _expire_lut_catalog_snapshots()
    desktop_registry(offline)
    assert previews() == ([new_a] if b_hash_changes else [new_a, old_b])


@pytest.mark.parametrize("bad_response", ["malformed", "oversize"])
def test_explicit_refresh_does_not_disguise_bad_response_as_previous_success(
    desktop_registry, monkeypatch, bad_response,
):
    monkeypatch.setattr("core.registry_catalog_cache._MAX_BYTES", 1024)
    phase = "online"
    def handle(request):
        if phase == "offline":
            raise httpx.ReadError("connection reset", request=request)
        if phase == "refresh" and bad_response == "malformed":
            return httpx.Response(200, content=b'{"broken"')
        body = {"items": [{"lut_id": phase}], "total": 1}
        if phase == "refresh":
            body["extra"] = "x" * 1024
        return httpx.Response(200, json=body)

    desktop_registry(handle)
    assert sync.fetch_remote_catalog(limit=100)["items"][0]["lut_id"] == "online"
    phase = "refresh"
    if bad_response == "malformed":
        with pytest.raises(sync.LutRegistryRemoteError, match="not valid JSON"):
            sync.fetch_remote_catalog(limit=100, refresh=True)
    else:
        assert sync.fetch_remote_catalog(limit=100, refresh=True)["items"][0]["lut_id"] == "refresh"
    phase = "offline"
    saved = sync.fetch_remote_catalog(limit=100)
    assert saved["cached"] and saved["items"][0]["lut_id"] == "online"


def test_stale_install_page_not_reused_after_server_sets_session_cookie(desktop_registry):
    package = _bundle_bytes()
    entry = _entry(package)
    calls = []
    def handle(request):
        calls.append(request)
        assert request.url.path.endswith("/catalog")
        if len(calls) == 1:
            return httpx.Response(200, json={"items": [entry], "offset": 100, "total": 101})
        if len(calls) == 2:
            return httpx.Response(503, headers={"Set-Cookie": "session=scoped; Path=/"})
        assert request.headers.get("cookie")
        raise httpx.ReadError("connection reset", request=request)

    desktop_registry(handle)
    sync.fetch_remote_catalog(limit=100, offset=100)
    _expire_lut_catalog_snapshots()
    with pytest.raises(sync.LutRegistryRemoteError, match="connection reset"):
        sync.install_lut_package(lut_id=entry["lut_id"], revision_id=entry["revision_id"])
    assert not sync.read_installed_index()["luts"]
    assert len(calls) == 3


def test_new_complete_listing_removes_old_revision_from_offline_install(desktop_registry):
    package = _bundle_bytes()
    entry = _entry(package)
    published = [entry]
    def handle(request):
        assert request.url.path.endswith("/catalog"), "Removed revision must never trigger a package download"
        if published is None:
            raise httpx.ReadError("connection reset", request=request)
        return httpx.Response(200, json={"luts": published, "total_count": len(published), "offset": 0})

    desktop_registry(handle)
    assert sync.fetch_remote_catalog()["total"] == 1
    published = []
    assert sync.fetch_remote_catalog(limit=100, refresh=True)["total"] == 0
    published = None
    with pytest.raises(sync.LutRegistryPackageError, match="entry was not found"):
        sync.install_lut_package(lut_id=entry["lut_id"], revision_id=entry["revision_id"])
    assert not sync.read_installed_index()["luts"]


@pytest.mark.parametrize("replace_a", [True, False], ids=["replaced", "withdrawn"])
def test_complete_paginated_refresh_retires_old_install_and_preserves_current_rows(
    desktop_registry, _isolated_lut_dir: Path, replace_a: bool,
) -> None:
    packages: dict[str, bytes] = {}

    def catalog_entry(lut_id: str, revision_id: str, content: bytes) -> dict[str, Any]:
        url = f"/api/material-registry/v1/luts/packages/{lut_id}-{revision_id}.zip"
        packages[url] = _bundle_bytes(content)
        return _entry(
            packages[url], lut_id=lut_id, revision_id=revision_id, content_hash=_sha256(content),
            local_path=f"Official/{lut_id}.json", package_url=url,
        )

    old_a = catalog_entry("A", "r1", _DEFAULT_LUT_BYTES)
    new_content = _DEFAULT_LUT_BYTES.replace(b"255,255,255", b"61,93,127")
    new_a = catalog_entry("A", "r2", new_content)
    last = catalog_entry("B", "r1", _DEFAULT_LUT_BYTES)
    current = [{**last, "lut_id": f"other-{n}"} for n in range(100)] + [last]
    listed = current.copy()
    listed[85] = old_a
    catalog_online = True

    def serve(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/luts/catalog"):
            if not catalog_online:
                raise ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
            return _registry_catalog_page(request, listed)
        assert path != old_a["package_url"], "Requested the retired A:r1 package after the catalog refresh"
        return httpx.Response(200, content=packages[path])

    desktop_registry(serve)
    old_page = sync.fetch_remote_catalog(limit=25, offset=75)
    assert ("A", "r1") in {(r["lut_id"], r["revision_id"]) for r in old_page["items"]}
    listed = current
    if replace_a:
        listed[0] = new_a
    first = sync.fetch_remote_catalog(limit=100, offset=0, refresh=True)
    second = sync.fetch_remote_catalog(limit=100, offset=100)
    assert first["total"] == 101 and len(first["items"]) == 100
    assert [row["revision_id"] for row in first["items"] if row["lut_id"] == "A"] == (["r2"] if replace_a else [])
    assert [row["lut_id"] for row in second["items"]] == ["B"]

    catalog_online = False
    assert sync.fetch_remote_catalog(limit=100, offset=100, refresh=True)["cached"]
    with pytest.raises(sync.LutRegistryPackageError, match="entry was not found"):
        sync.install_lut_package(lut_id="A", revision_id="r1")
    valid = [(last, _DEFAULT_LUT_BYTES)]
    if replace_a:
        valid.append((new_a, new_content))
    for row, content in valid:
        record = sync.install_lut_package(lut_id=row["lut_id"], revision_id=row["revision_id"])
        assert (record["lut_id"], record["revision_id"]) == (row["lut_id"], row["revision_id"])
        assert (_isolated_lut_dir / record["installed_path"]).read_bytes() == content

    catalog_online = True
    with pytest.raises(sync.LutRegistryPackageError, match="entry was not found"):
        sync.install_lut_package(lut_id="A", revision_id="r1")
    assert "A@r1" not in sync.read_installed_index()["luts"]


@pytest.mark.parametrize(("late_status", "pause_at_write"), [(200, False), (304, False), (200, True)],
                         ids=["late-200", "late-304", "late-disk-replace"])
def test_inflight_install_rejects_revision_removed_by_completed_refresh(
    desktop_registry, registry_api, monkeypatch, late_status: int, pause_at_write: bool,
) -> None:
    package = _bundle_bytes()
    retired = _entry(
        package, lut_id="A", revision_id="r1", package_url="/api/material-registry/v1/luts/packages/A-r1.zip",
    )
    current = {**retired, "revision_id": "r2", "package_url": "/api/material-registry/v1/luts/packages/A-r2.zip"}
    install_waiting = Event()
    release_install = Event()
    package_reads: list[str] = []
    priming = late_status == 304

    def wait_for_refresh() -> None:
        install_waiting.set()
        assert release_install.wait(15), "The refresh did not finish"

    if pause_at_write:
        catalog_dir = LUTManager.cloud_lut_sync_dir() / "catalogs"
        replace = Path.replace

        def pause_first_catalog_replace(source: Path, target: Path) -> Path:
            if source.parent == catalog_dir and not install_waiting.is_set():
                wait_for_refresh()
            return replace(source, target)

        monkeypatch.setattr(Path, "replace", pause_first_catalog_replace)

    def serve(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/luts/catalog"):
            package_reads.append(request.url.path)
            return httpx.Response(200, content=package)
        if request.url.params["limit"] == "100":
            return _registry_catalog_page(request, [current])
        if priming:
            response = _registry_catalog_page(request, [retired])
            response.headers["ETag"] = '"r1"'
            return response
        if not pause_at_write:
            wait_for_refresh()
        if late_status == 304:
            assert request.headers["If-None-Match"] == '"r1"'
            return httpx.Response(304)
        return _registry_catalog_page(request, [retired])

    desktop_registry(serve)
    if priming:
        assert sync.fetch_remote_catalog()["items"][0]["revision_id"] == "r1"
        _expire_lut_catalog_snapshots()
        priming = False
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(registry_api.post, "/api/lut-registry/install", json={"lut_id": "A", "revision_id": "r1"})
        try:
            assert install_waiting.wait(15), "The install did not reach the selected pause"
            refreshed = sync.fetch_remote_catalog(limit=100, refresh=True)
            assert [row["revision_id"] for row in refreshed["items"]] == ["r2"]
        finally:
            release_install.set()
        result = pending.result(timeout=15)
    assert result.status_code == 422
    assert "entry was not found" in result.json()["detail"]
    assert package_reads == []
    assert not sync.read_installed_index()["luts"]


@pytest.mark.parametrize("refresh_again", [False, True])
def test_install_rechecks_uncovered_page_once_without_retired_etag(
    desktop_registry, registry_api, monkeypatch, refresh_again: bool,
) -> None:
    # Windows Python 3.12 can repeat both clocks across requests. Assign the
    # older request the larger nonce so chance cannot determine the winner.
    tick = time.time_ns()
    monkeypatch.setattr(time, "time_ns", lambda: tick)
    monkeypatch.setattr(time, "monotonic_ns", lambda: tick)
    nonces = count((1 << 48) - 1, -1)
    decreasing_ids = SimpleNamespace(uuid4=lambda: UUID(int=next(nonces) << 80))
    monkeypatch.setattr(registry_catalog_cache, "uuid", decreasing_ids)
    package = _bundle_bytes()
    retired = _entry(package, lut_id="A", revision_id="r1")
    current = [{**retired, "revision_id": "r2"}, {**retired, "lut_id": "B"}]
    validators: list[str | None] = []
    priming = True

    def serve(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/luts/catalog"), "Requested the retired package"
        if request.url.params["limit"] == "1":
            return _registry_catalog_page(request, current)
        if priming:
            response = _registry_catalog_page(request, [retired])
            response.headers["ETag"] = '"retired"'
            return response
        validators.append(request.headers.get("If-None-Match"))
        assert len(validators) <= 2, "The catalog kept retrying under repeated refreshes"
        if len(validators) == 1 or refresh_again:
            # A newer first page is published before this old request returns.
            # Its total of two is known, but its second row is still missing.
            page = sync.fetch_remote_catalog(limit=1, refresh=True)
            assert len(page["items"]) == 1 and page["total"] == 2
            return httpx.Response(304) if len(validators) == 1 else _registry_catalog_page(request, [retired])
        return _registry_catalog_page(request, current)

    desktop_registry(serve)
    assert sync.fetch_remote_catalog()["items"][0]["revision_id"] == "r1"
    # Start both competing reads from the preceding client's on-disk format.
    primed, = (LUTManager.cloud_lut_sync_dir() / "catalogs").glob("*-g*.json")
    prefix, _, query = primed.name.split("-")
    primed.rename(primed.with_name(f"{prefix}-g{tick:020d}.000000000001-{query}"))
    _expire_lut_catalog_snapshots()
    priming = False
    result = registry_api.post("/api/lut-registry/install", json={"lut_id": "A", "revision_id": "r1"})
    assert validators == ['"retired"', None]
    assert result.status_code == (503 if refresh_again else 422)
    assert not sync.read_installed_index()["luts"]


@pytest.mark.parametrize("intervening_refresh", [False, True])
def test_install_with_unwritable_catalog_counter_observes_concurrent_publication(
    desktop_registry, registry_api, intervening_refresh: bool,
) -> None:
    counter = LUTManager.cloud_lut_sync_dir() / "catalogs" / "catalog-order.sqlite3"
    counter.mkdir(parents=True)  # The first request cannot open the counter as a file.
    package = _bundle_bytes()
    retired = _entry(package, lut_id="A", revision_id="r1")
    package_reads = []

    def serve(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/luts/catalog"):
            package_reads.append(request.url.path)
            return httpx.Response(200, content=package)
        if request.url.params["limit"] == "1":
            return _registry_catalog_page(request, [{**retired, "revision_id": "r2"}])
        if intervening_refresh:
            counter.rmdir()
            assert sync.fetch_remote_catalog(limit=1, refresh=True)["items"][0]["revision_id"] == "r2"
        return _registry_catalog_page(request, [retired])

    desktop_registry(serve)
    response = registry_api.post("/api/lut-registry/install", json={"lut_id": "A", "revision_id": "r1"})
    assert response.status_code == (422 if intervening_refresh else 200)
    assert package_reads == ([] if intervening_refresh else [retired["package_url"]])


@pytest.mark.parametrize(("body", "error"), [(b'{"broken"', "not valid JSON"), (b"null", "JSON object or list")])
def test_superseded_explicit_refresh_preserves_invalid_response_error(desktop_registry, body: bytes, error: str) -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.params["limit"] == "1":
            return _registry_catalog_page(request, [{"lut_id": "current"}])
        assert sync.fetch_remote_catalog(limit=1, refresh=True)["total"] == 1
        return httpx.Response(200, content=body)

    desktop_registry(serve)
    with pytest.raises(sync.LutRegistryRemoteError, match=error):
        sync.fetch_remote_catalog(refresh=True)


def test_late_tail_response_cannot_restore_a_retired_install_after_refresh(desktop_registry) -> None:
    package = _bundle_bytes()
    retired = _entry(package, lut_id="A", revision_id="r1")
    current_tail = _entry(package, lut_id="B", revision_id="r1")
    first_page = [{**current_tail, "lut_id": f"other-{n}"} for n in range(100)]
    old_catalog = first_page + [retired]
    listed = old_catalog
    old_tail_started = Event()
    release_old_tail = Event()
    catalog_reads = []

    def serve(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/luts/catalog"), "A retired package download was attempted"
        rows_at_request_start = listed
        offset = int(request.url.params["offset"])
        catalog_reads.append(offset)
        if rows_at_request_start is old_catalog and offset == 100:
            old_tail_started.set()
            assert release_old_tail.wait(15), "The overlapping refresh did not finish"
        return _registry_catalog_page(request, rows_at_request_start)

    desktop_registry(serve)
    assert sync.fetch_remote_catalog(limit=100)["total"] == 101
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(sync.fetch_remote_catalog, limit=100, offset=100)
        try:
            assert old_tail_started.wait(15), "The old tail request did not reach the transport"
            listed = first_page + [current_tail]
            assert sync.fetch_remote_catalog(limit=100, refresh=True)["total"] == 101
            fresh_tail = sync.fetch_remote_catalog(limit=100, offset=100)
            assert [row["lut_id"] for row in fresh_tail["items"]] == ["B"]
        finally:
            release_old_tail.set()
        assert [row["lut_id"] for row in pending.result(timeout=15)["items"]] == ["B"]

    reads_before_install = len(catalog_reads)
    with pytest.raises(sync.LutRegistryPackageError, match="entry was not found"):
        sync.install_lut_package(lut_id="A", revision_id="r1")
    assert len(catalog_reads) > reads_before_install
    assert not sync.read_installed_index()["luts"]


def test_upgrade_reads_the_latest_pages_of_a_warm_legacy_catalog(desktop_registry, _isolated_lut_dir: Path) -> None:
    package = _bundle_bytes()
    current = _entry(package, lut_id="B", revision_id="r1")
    retired = _entry(
        package, lut_id="A", revision_id="r1", package_url="/api/material-registry/v1/luts/packages/A-r1.zip",
    )
    first_page = [{**current, "lut_id": f"other-{n}"} for n in range(100)]
    obsolete_page = first_page[75:100]
    obsolete_page[10] = retired

    # Names, request params and JSON shape written by the previous desktop client (5a44ad520).
    directory = LUTManager.cloud_lut_sync_dir() / "catalogs"
    directory.mkdir(parents=True, exist_ok=True)
    prefix = "e10dd4ec4fb1c7424c3ea4d5701f961be0820e557a40807ec2f9c1e9f689b136-"
    legacy_pages = [
        (25, 75, obsolete_page, "a03e6c86b602f2bc9af5f0aac6167ab9fcbd5a076b2aac2877ec259a440de264"),
        (100, 0, first_page, "5bd928fd511d0c56f1945f3d01695da8cfd510099d2c45d5e4f3be405d85119c"),
        (100, 100, [current], "cc14eaae79f5a0758e9426db0e3bd71042b80783a7ed57db89e5900438d3e30e"),
    ]
    for stamp, (size, offset, rows, suffix) in enumerate(legacy_pages, int(time.time()) - 3):
        path = directory / f"{prefix}{suffix}.json"
        path.write_text(json.dumps({
            "url": "https://registry.example/api/material-registry/v1/luts/catalog",
            "params": [
                ["channel", "official"], ["channel", "community"], ["limit", str(size)], ["offset", str(offset)],
            ],
            "body": {"luts": rows, "offset": offset, "total_count": 101},
            "etag": None, "fetched_at": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
        }), encoding="utf-8")
        os.utime(path, (stamp, stamp))

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/luts/catalog"):
            raise ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
        assert request.url.path == current["package_url"], "Upgrade reused a retired legacy package"
        return httpx.Response(200, content=package)

    desktop_registry(serve)
    record = sync.install_lut_package(lut_id="B", revision_id="r1")
    assert (_isolated_lut_dir / record["installed_path"]).read_bytes() == _DEFAULT_LUT_BYTES
    with pytest.raises(sync.LutRegistryPackageError, match="entry was not found"):
        sync.install_lut_package(lut_id="A", revision_id="r1")
    assert "A@r1" not in sync.read_installed_index()["luts"]


@pytest.fixture
def base_desktop_catalog(request: pytest.FixtureRequest) -> bytes:
    # The golden contains six files written by b2cf2d214's CatalogSnapshot.store
    # and their test LUT package. It also works in a shallow checkout.
    golden = json.loads((Path(__file__).parent / "fixtures/lut_catalog_b2cf2d2.json").read_text(encoding="utf-8"))
    directory = LUTManager.cloud_lut_sync_dir() / "catalogs"
    directory.mkdir(parents=True)
    for name, payload in golden["snapshots"].items():
        if payload["etag"] == '"retired-200"' and not getattr(request, "param", True):
            continue
        path = directory / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        # Copying a cache on upgrade can give every file the same mtime.
        os.utime(path, (1_700_000_000, 1_700_000_000))
    return base64.b64decode(golden["package_base64"])


def _seed_legacy_array_catalog(count: int, offsets: Iterable[int]) -> Path:
    source = "https://registry.example/api/material-registry/v1"
    directory = LUTManager.cloud_lut_sync_dir() / "catalogs"
    channels = [("channel", "official"), ("channel", "community")]
    for offset in offsets:
        params = [*channels, ("limit", "100"), ("offset", str(offset))]
        # Ungrouped snapshots use the b2cf2d21 wire format: hashed query
        # filename and a bare response body with no pagination metadata.
        snapshot = registry_catalog_cache.CatalogSnapshot(directory, source, "/luts/catalog", params)
        snapshot.store(httpx.Response(200, json=[{"lut_id": f"R{i}"} for i in range(offset, min(offset + 100, count))]))
    return directory


@pytest.mark.parametrize("count", [101, 200, 201])
def test_offline_legacy_array_catalog_paginates_through_the_last_cached_lut(
    desktop_registry, registry_api: TestClient, count: int,
) -> None:
    source = "https://registry.example/api/material-registry/v1"
    directory = _seed_legacy_array_catalog(count, range(0, count, 100))
    other = registry_catalog_cache.CatalogSnapshot(
        directory, source, "/luts/catalog", [("channel", "official"), ("limit", "100"), ("offset", "0")],
    )
    other.store(httpx.Response(200, json={"items": [{"lut_id": "other"}], "total": 999}))

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    desktop_registry(offline)
    found = []
    totals = []
    for offset in range(0, count, 100):
        response = registry_api.get("/api/lut-registry/catalog", params={"limit": 100, "offset": offset})
        assert response.status_code == 200
        page = response.json()
        assert page["cached"] is True
        found.extend(item["lut_id"] for item in page["items"])
        totals.append(page["total"])
    assert found == [f"R{i}" for i in range(count)]
    assert totals == [count] * len(totals)


@pytest.mark.parametrize("live_count", [1, 100])
def test_live_array_catalog_uses_only_live_rows_when_the_cache_counter_is_locked(
    desktop_registry, registry_api: TestClient, live_count: int,
) -> None:
    directory = _seed_legacy_array_catalog(201, [0, 100, 200])
    live_rows = [{"lut_id": f"live-{i}"} for i in range(live_count)]
    desktop_registry(lambda request: httpx.Response(200, json=live_rows))
    with closing(sqlite3.connect(directory / "catalog-order.sqlite3")) as writer:
        writer.execute("BEGIN IMMEDIATE")
        response = registry_api.get("/api/lut-registry/catalog", params={"limit": 100, "refresh": True})
    assert response.status_code == 200
    page = response.json()
    assert page["cached"] is False
    assert [item["lut_id"] for item in page["items"]] == [row["lut_id"] for row in live_rows]
    assert page["total"] == live_count


@pytest.mark.parametrize("known_count", [0, 201])
def test_offline_empty_array_page_reports_known_catalog_extent(
    desktop_registry, registry_api: TestClient, known_count: int,
) -> None:
    _seed_legacy_array_catalog(known_count, [*range(0, known_count, 100), 300])

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    desktop_registry(offline)
    response = registry_api.get("/api/lut-registry/catalog", params={"limit": 100, "offset": 300})
    assert response.status_code == 200
    page = response.json()
    assert page["cached"] is True
    assert page["items"] == []
    assert page["total"] == known_count


@pytest.mark.parametrize("base_desktop_catalog", [False, True], ids=["ui-pages-only", "older-exact-page"], indirect=True)
def test_upgrade_reconstructs_base_desktop_pages_from_the_current_query_only(
    desktop_registry, base_desktop_catalog: bytes, _isolated_lut_dir: Path,
) -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/luts/catalog"):
            raise ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
        assert request.url.path == "/api/material-registry/v1/luts/packages/test.zip", "Requested retired A"
        return httpx.Response(200, content=base_desktop_catalog)

    desktop_registry(serve)
    # The UI saved a 100-row object and a one-row list. Neither echoed an
    # offset or limit. Foreign queries are newer than either UI page.
    catalog = sync.fetch_remote_catalog(limit=200)
    assert catalog["cached"] and catalog["total"] == 101
    assert [row["lut_id"] for row in catalog["items"]] == [*(f"row-{i}" for i in range(100)), "B"]
    record = sync.install_lut_package(lut_id="B", revision_id="r1")
    assert (_isolated_lut_dir / record["installed_path"]).read_bytes() == _DEFAULT_LUT_BYTES
    with pytest.raises(sync.LutRegistryPackageError, match="entry was not found"):
        sync.install_lut_package(lut_id="A", revision_id="rev-1")
    assert set(sync.read_installed_index()["luts"]) == {"B@r1"}


def test_upgrade_checks_live_listing_before_downloading_a_recent_retired_base_entry(
    desktop_registry, base_desktop_catalog, monkeypatch,
) -> None:
    class Recent(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2024, 1, 1, 0, 1, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr("core.registry_catalog_cache.datetime", Recent)
    requested = []

    def serve(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        assert request.url.path.endswith("/luts/catalog"), "Downloaded recently cached A before checking the listing"
        return httpx.Response(200, json={"items": [], "total": 0})

    desktop_registry(serve)
    with pytest.raises(sync.LutRegistryPackageError, match="entry was not found"):
        sync.install_lut_package(lut_id="A", revision_id="rev-1")
    assert requested == ["/api/material-registry/v1/luts/catalog"]
    assert not sync.read_installed_index()["luts"]


def test_upgrade_drops_the_validator_of_a_retired_exact_base_page(desktop_registry, base_desktop_catalog) -> None:
    validators = []

    def serve(request: httpx.Request) -> httpx.Response:
        validators.append(request.headers.get("If-None-Match"))
        if validators[-1]:
            return httpx.Response(304)
        return httpx.Response(200, json={"items": [{"lut_id": "live"}], "total": 1})

    desktop_registry(serve)
    catalog = sync.fetch_remote_catalog(limit=200, refresh=True)
    assert validators == [None]
    assert [row["lut_id"] for row in catalog["items"]] == ["live"]


@pytest.mark.parametrize("conflicting_first_page", [False, True])
def test_upgrade_resolves_legacy_pages_written_in_one_clock_tick(
    desktop_registry, registry_api, base_desktop_catalog, conflicting_first_page: bool,
) -> None:
    stamp = datetime.now(timezone.utc).isoformat()
    etags = {'"first-100"', '"tail-100"'}
    if conflicting_first_page:
        etags.add('"retired-200"')
    for path in (LUTManager.cloud_lut_sync_dir() / "catalogs").glob("*.json"):
        snapshot = json.loads(path.read_text("utf-8"))
        if snapshot["etag"] in etags:
            snapshot["fetched_at"] = stamp
            path.write_text(json.dumps(snapshot), encoding="utf-8")

    reads = []

    def serve(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/luts/catalog"), "Requested a retired package"
        reads.append(request.headers.get("If-None-Match"))
        if not conflicting_first_page:
            raise ssl.SSLEOFError(8, "catalog offline")
        return _registry_catalog_page(request, [])

    desktop_registry(serve)
    if conflicting_first_page:
        # The previous format cannot order two differently paginated first
        # pages with the same timestamp. Verify online without either ETag.
        status = registry_api.post("/api/lut-registry/install", json={"lut_id": "A", "revision_id": "r1"})
        assert status.status_code == 422
        assert reads == [None]
    else:
        catalog = sync.fetch_remote_catalog(limit=200)
        assert catalog["cached"] and catalog["total"] == 101
        assert catalog["items"][-1]["lut_id"] == "B"


@pytest.mark.parametrize("scope", ["source", "public-channel", "credential", "injected-client"])
def test_desktop_catalog_lookup_isolated_from_other_request_scopes(desktop_registry, monkeypatch, scope):
    package = _bundle_bytes()
    entry = _entry(package, display=lut_board_preview(np.array([[4, 5, 6]], dtype=np.uint8), None, {}))
    calls = []

    def handle(request):
        calls.append(request)
        assert request.url.path.endswith("/catalog")
        if len(calls) > 1:
            return httpx.Response(403)
        return httpx.Response(200, json={"items": [entry], "total": 1})

    desktop_registry(handle)
    sync.fetch_remote_catalog(limit=100)
    options = {}
    if scope == "source":
        monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://another-source.test/v1")
    elif scope == "public-channel":
        options["channels"] = ["community"]
    elif scope == "credential":
        monkeypatch.setenv("LUMINA_LUT_REGISTRY_TOKEN", "different-scope")
    with httpx.Client(transport=httpx.MockTransport(handle)) as external_client:
        if scope == "injected-client":
            options["client"] = external_client
        with pytest.raises(sync.LutRegistryRemoteError, match="403"):
            sync.fetch_remote_catalog(preview_ids=[entry["lut_id"]], **options)
        with pytest.raises(sync.LutRegistryRemoteError, match="403"):
            sync.install_lut_package(lut_id=entry["lut_id"], revision_id=entry["revision_id"], **options)
    assert not sync.read_installed_index()["luts"]
    assert len(calls) == 3


def test_static_desktop_install_and_preview_share_cached_index_and_validated_sidecar(
    desktop_registry, monkeypatch, _isolated_lut_dir,
):
    base = "https://mirror.test/public/v1"
    monkeypatch.setenv("LUMINA_PUBLIC_CATALOG_URL", base)
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", base)
    package = _bundle_bytes()
    entry = _entry(package, package_url="luts/packages/test.zip")
    board = lut_board_preview(np.array([[17, 28, 61]], dtype=np.uint8), None, {})
    artwork = {key: entry[key] for key in ("lut_id", "revision_id", "content_hash")}
    artwork.update(schema_version=1, display=board)
    raw = json.dumps(artwork, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    entry["preview_sha256"] = _sha256(raw)
    paths = []
    def handle(request):
        paths.append(request.url.path.removeprefix("/public/v1"))
        if paths[-1] == "/luts/catalog.json":
            if len(paths) > 1:
                raise ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
            return httpx.Response(200, json={"schema_version": 1, "items": [entry]})
        if paths[-1] == "/luts/packages/test.zip":
            return httpx.Response(200, content=package)
        assert paths[-1] == f"/luts/previews/{entry['preview_sha256']}.json"
        return httpx.Response(200, content=raw)

    desktop_registry(handle)
    sync.fetch_remote_catalog(limit=100)
    assert sync.fetch_remote_catalog(preview_ids=[entry["lut_id"]])["previews"][0]["display"] == board
    record = sync.install_lut_package(lut_id=entry["lut_id"], revision_id=entry["revision_id"])
    assert (_isolated_lut_dir / record["installed_path"]).read_bytes() == _DEFAULT_LUT_BYTES
    assert paths == ["/luts/catalog.json", f"/luts/previews/{entry['preview_sha256']}.json", "/luts/packages/test.zip"]
    _expire_lut_catalog_snapshots()
    assert sync.fetch_remote_catalog(preview_ids=[entry["lut_id"]])["previews"][0]["display"] == board
    assert all(path == "/luts/catalog.json" for path in paths[3:])
    assert len(paths) > 3


def test_lut_scan_skips_sync_index(_isolated_lut_dir: Path) -> None:
    sync_index = _isolated_lut_dir / "_sync" / "luts" / "index.json"
    sync_index.parent.mkdir(parents=True)
    sync_index.write_text('{"luts": []}', encoding="utf-8")
    real_lut = _isolated_lut_dir / "Cloud" / "Official" / "Test" / "test_lut.json"
    real_lut.parent.mkdir(parents=True)
    real_lut.write_text('{"color_mode":"4-Color (RYBW)","entries":[]}', encoding="utf-8")

    files = LUTManager.get_all_lut_files()

    assert "Cloud - Official - Test - test_lut" in files
    assert all("_sync" not in Path(path).parts for path in files.values())


def test_catalog_uses_configured_channels_and_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "items": [{"lut_id": "one", "package_url": "/packages/one.zip"}],
                "total": 1,
            },
        )

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_CHANNELS", "official, community")
    client = httpx.Client(transport=httpx.MockTransport(handler))

    payload = sync.fetch_remote_catalog(client=client, limit=5000, offset=-1)

    assert payload["configured"] is True
    assert payload["channels"] == ["official", "community"]
    assert payload["items"][0]["lut_id"] == "one"
    assert requests[0].url.path == "/api/material-registry/v1/luts/catalog"
    assert requests[0].url.params.multi_items() == [
        ("channel", "official"),
        ("channel", "community"),
        ("limit", "200"),
        ("offset", "0"),
    ]


def test_catalog_accepts_registry_service_luts_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "schema_version": "1.0",
                "channels": ["official"],
                "count": 1,
                "total_count": 1,
                "offset": 0,
                "limit": 200,
                "luts": [
                    {
                        "lut_id": "registry-lut",
                        "local_path": "Official/Test/Readable LUT.json",
                        "package_url": "/packages/one.zip",
                    }
                ],
            },
        )

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")

    payload = sync.fetch_remote_catalog(
        client=httpx.Client(transport=httpx.MockTransport(handler))
    )

    assert payload["items"][0]["lut_id"] == "registry-lut"
    assert payload["items"][0]["name"] == "Readable LUT"
    assert payload["items"][0]["display"]["name"] == "Readable LUT"
    assert payload["total"] == 1


def test_catalog_marks_existing_local_lut_available(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local_lut = _isolated_lut_dir / "Official" / "Test" / "Readable LUT.json"
    local_lut.parent.mkdir(parents=True)
    lut_bytes = b'{"color_mode":"4-Color (RYBW)","entries":[]}'
    local_lut.write_bytes(lut_bytes)
    content_hash = _registry_lut_content_hash("Official/Test/Readable LUT.json", lut_bytes)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "lut_id": "registry-lut",
                        "revision_id": "rev-1",
                        "content_hash": "sha256:" + content_hash,
                        "local_path": "Official/Test/Readable LUT.json",
                        "package_url": "/packages/one.zip",
                    }
                ],
                "total": 1,
            },
        )

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")

    payload = sync.fetch_remote_catalog(
        client=httpx.Client(transport=httpx.MockTransport(handler))
    )

    item = payload["items"][0]
    assert item["local_state"] == "local_available"
    assert item["local_exists"] is True
    assert item["local_match_path"] == "Official/Test/Readable LUT.json"


def _install_history_pair() -> tuple[dict[str, Any], dict[str, Any]]:
    old_bundle = _bundle_bytes()
    old_entry = _entry(old_bundle)
    old = sync.install_lut_archive_bytes(old_entry, old_bundle, source_url="offline:old")
    new_bytes = _DEFAULT_LUT_BYTES.replace(b"255,255,255", b"220,220,220")
    new_bundle = _bundle_bytes(new_bytes)
    new_entry = _entry(new_bundle, revision_id="rev-2", content_hash=_sha256(new_bytes))
    new = sync.install_lut_archive_bytes(new_entry, new_bundle, source_url="offline:new")
    return old, new


def test_lut_versions_update_restore_and_reinstall_preserve_project_files(_isolated_lut_dir: Path) -> None:
    old, new = _install_history_pair()
    old_path = _isolated_lut_dir / old["installed_path"]
    new_path = _isolated_lut_dir / new["installed_path"]
    old_bytes, new_bytes = old_path.read_bytes(), new_path.read_bytes()
    assert old_path != new_path
    assert sync._catalog_item_local_presence(new)["local_state"] == "installed"
    assert sync._catalog_item_local_presence(old)["local_state"] == "local_available"
    unseen = {**new, "revision_id": "rev-unseen", "content_hash": "sha256:" + "b" * 64}
    assert sync._catalog_item_local_presence(unseen)["local_state"] == "update_available"
    # The restore boundary needs no registry credentials or network download.
    client = TestClient(create_app())
    response = client.post("/api/lut-registry/restore", json={"lut_id": old["lut_id"], "revision_id": old["revision_id"]})
    assert response.status_code == 200
    assert sync._catalog_item_local_presence(old)["local_state"] == "installed"
    assert sync._catalog_item_local_presence(new)["local_state"] == "local_available"
    history = client.get("/api/lut-registry/status").json()["history"][0]
    assert history["current_revision"] == old["revision_id"]
    assert len(history["revisions"]) == 2
    assert all(row["available"] for row in history["revisions"])
    local_catalog = client.get("/api/lut/details/catalog").json()
    versions = {row["path"]: row["local_version"] for group in local_catalog["groups"] for row in group["items"]}
    assert versions[f'lut-preset/{old["installed_path"]}']["current"] is True
    assert versions[f'lut-preset/{new["installed_path"]}']["current"] is False
    assert old_path.read_bytes() == old_bytes and new_path.read_bytes() == new_bytes
    files = LUTManager.get_all_lut_files()
    assert str(old_path) in files.values() and str(new_path) in files.values()
    # An idempotent re-install can make a stored version current again.
    bundle = _bundle_bytes(new_bytes)
    sync.install_lut_archive_bytes(_entry(bundle, revision_id="rev-2", content_hash=_sha256(new_bytes)), bundle, source_url="offline:new")
    assert sync.registry_status()["history"][0]["current_revision"] == "rev-2"
    local_catalog = client.get("/api/lut/details/catalog").json()
    versions = {row["path"]: row["local_version"] for group in local_catalog["groups"] for row in group["items"]}
    assert versions[f'lut-preset/{old["installed_path"]}']["current"] is False
    assert versions[f'lut-preset/{new["installed_path"]}']["current"] is True


@pytest.mark.parametrize("failure", ["missing", "modified"])
def test_lut_history_rejects_unusable_versions_and_download_recovers_without_overwriting(
    _isolated_lut_dir: Path, failure: str,
) -> None:
    old, new = _install_history_pair()
    path = _isolated_lut_dir / new["installed_path"]
    original = path.read_bytes()
    if failure == "missing":
        path.unlink()
    else:
        path.write_bytes(b"user changes")
    assert sync._catalog_item_local_presence(new)["local_state"] == f"local_{failure}"
    before = sync.read_installed_index()
    response = TestClient(create_app()).post("/api/lut-registry/restore", json={"lut_id": new["lut_id"], "revision_id": new["revision_id"]})
    assert response.status_code == 422
    assert sync.read_installed_index() == before
    history = sync.registry_status()["history"][0]
    assert not next(row for row in history["revisions"] if row["revision_id"] == new["revision_id"])["available"]
    bundle = _bundle_bytes(original)
    restored = sync.install_lut_archive_bytes(
        _entry(bundle, revision_id=new["revision_id"], content_hash=_sha256(original)), bundle, source_url="offline:repair",
    )
    assert (_isolated_lut_dir / restored["installed_path"]).read_bytes() == original
    if failure == "modified":
        assert path.read_bytes() == b"user changes"
    assert (_isolated_lut_dir / old["installed_path"]).read_bytes() == _DEFAULT_LUT_BYTES
    assert sync._catalog_item_local_presence(new)["local_state"] == "installed"


def test_lut_legacy_history_uses_last_install_without_rewriting_index() -> None:
    old, new = _install_history_pair()
    index = sync.read_installed_index()
    index.pop("current_revisions")
    index["luts"][sync._record_key(old)]["installed_at"] = "2026-01-01T00:00:00Z"
    index["luts"][sync._record_key(new)]["installed_at"] = "2026-02-01T00:00:00Z"
    sync._write_installed_index(index)
    assert sync.registry_status()["history"][0]["current_revision"] == new["revision_id"]
    assert sync.read_installed_index() == index


def test_catalog_does_not_mark_path_match_available_when_content_hash_differs(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local_lut = _isolated_lut_dir / "Official" / "Test" / "Readable LUT.json"
    local_lut.parent.mkdir(parents=True)
    local_lut.write_bytes(b'{"color_mode":"4-Color (RYBW)","entries":[]}')

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "lut_id": "registry-lut",
                        "revision_id": "rev-1",
                        "content_hash": "sha256:" + "a" * 64,
                        "local_path": "Official/Test/Readable LUT.json",
                        "package_url": "/packages/one.zip",
                    }
                ],
                "total": 1,
            },
        )

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")

    payload = sync.fetch_remote_catalog(
        client=httpx.Client(transport=httpx.MockTransport(handler))
    )

    item = payload["items"][0]
    assert item["local_state"] == "not_installed"
    assert item["local_exists"] is False
    assert item["local_match_path"] == "Official/Test/Readable LUT.json"


def test_registry_status_counts_existing_local_luts(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local_lut = _isolated_lut_dir / "Official" / "Test" / "Readable LUT.json"
    local_lut.parent.mkdir(parents=True)
    local_lut.write_text('{"color_mode":"4-Color (RYBW)","entries":[]}', encoding="utf-8")
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")

    payload = sync.registry_status()

    assert payload["local_lut_count"] == 1
    assert payload["installed_count"] == 0
    assert payload["local_luts"][0]["local_path"] == "Official/Test/Readable LUT.json"


def test_catalog_requires_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "")
    monkeypatch.delenv("LUMINA_MATERIAL_REGISTRY_URL", raising=False)

    with pytest.raises(sync.LutRegistryConfigError):
        sync.fetch_remote_catalog(client=httpx.Client(transport=httpx.MockTransport(lambda request: None)))


def test_catalog_rejects_base_url_userinfo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "LUMINA_LUT_REGISTRY_URL",
        "https://user:pass@registry.example/api/material-registry/v1",
    )

    with pytest.raises(sync.LutRegistryConfigError, match="userinfo|credentials"):
        sync.fetch_remote_catalog(client=httpx.Client(transport=httpx.MockTransport(lambda request: None)))


def test_catalog_falls_back_to_material_registry_url_and_default_channels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"items": [], "total": 0})

    monkeypatch.delenv("LUMINA_LUT_REGISTRY_URL", raising=False)
    monkeypatch.delenv("LUMINA_LUT_REGISTRY_CHANNELS", raising=False)
    monkeypatch.delenv("LUMINA_MATERIAL_REGISTRY_CHANNELS", raising=False)
    monkeypatch.setenv(
        "LUMINA_MATERIAL_REGISTRY_URL",
        "https://material.example/api/material-registry/v1/",
    )

    payload = sync.fetch_remote_catalog(
        client=httpx.Client(transport=httpx.MockTransport(handler))
    )

    assert payload["configured"] is True
    assert payload["channels"] == ["official", "community"]
    assert requests[0].url.host == "material.example"
    assert requests[0].url.params.multi_items()[:2] == [
        ("channel", "official"),
        ("channel", "community"),
    ]


def test_install_valid_package_writes_cloud_lut_index_and_invalidates_scan(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle_bytes()
    display = {"name": "Test LUT", "manufacturer": "Brand", "market_names": {"INTL": "US LUT"}, "sku": "IMG-1"}
    entry = _entry(bundle, display=display)
    requests: list[httpx.Request] = []

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")

    result = _install_catalog_entry(entry, bundle, requests=requests)

    installed_path = _isolated_lut_dir / Path(result["installed_path"])
    assert installed_path == _isolated_lut_dir / "Cloud" / "Official" / "Test" / "test_lut.json"
    assert installed_path.read_bytes() == _DEFAULT_LUT_BYTES
    index = json.loads((_isolated_lut_dir / "_sync" / "luts" / "index.json").read_text(encoding="utf-8"))
    assert index["luts"]["official/test-lut@rev-1"]["content_hash"] == entry["content_hash"]
    assert index["luts"]["official/test-lut@rev-1"]["installed_path"] == "Cloud/Official/Test/test_lut.json"
    assert requests[0].url.path.endswith("/luts/catalog")
    assert requests[1].headers.get("authorization") is None
    assert "Cloud - Official - Test - test_lut" in LUTManager.get_all_lut_files()
    monkeypatch.setattr(lut_router, "_lut_details_service", None)
    lut_router.get_lut_details_service.cache_clear()
    local = lut_router.get_lut_details_catalog().groups[0].items[0]
    assert {k: v for k, v in local.display.items() if k != "lut_board_preview"} == display
    board = local.display["lut_board_preview"]
    assert board["pages"][0]["count"] == 1
    assert local.name == "Cloud - Official - Test - test_lut"
    assert local.path.endswith("Cloud/Official/Test/test_lut.json")
    installed_path.write_bytes(_DEFAULT_LUT_BYTES + b"\n")
    assert lut_router.get_lut_details_catalog().groups[0].items[0].display == {"lut_board_preview": board}


def test_install_accepts_registry_service_sha256_prefixed_content_hash(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lut_bytes = json.dumps(
        {
            "color_mode": "4-Color (RYBW)",
            "entries": [{"recipe": [0, 0, 0, 0, 0], "rgb": [10, 20, 30]}],
        },
        separators=(",", ":"),
    ).encode("utf-8")
    lut_path = "luts/test/registry_lut.json"
    logical_content_hash = _registry_lut_content_hash(lut_path, lut_bytes)
    bundle = _bundle_bytes(
        lut_bytes,
        lut_path=lut_path,
        omit_content_hash=True,
        package_extra={"content_hash": f"sha256:{logical_content_hash}"},
    )
    entry = _entry(
        bundle,
        content_hash=f"sha256:{logical_content_hash}",
        local_path="Official/Test/registry_lut.json",
    )

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")

    result = _install_catalog_entry(entry, bundle)

    installed_path = _isolated_lut_dir / Path(result["installed_path"])
    assert installed_path == _isolated_lut_dir / "Cloud" / "Official" / "Test" / "registry_lut.json"
    assert installed_path.read_bytes() == lut_bytes
    assert result["content_hash"] == logical_content_hash


def test_source_catalog_skips_sync_index(_isolated_lut_dir: Path) -> None:
    sync_index = _isolated_lut_dir / "_sync" / "luts" / "index.json"
    sync_index.parent.mkdir(parents=True)
    sync_index.write_text('{"color_mode":"4-Color (RYBW)","entries":[]}', encoding="utf-8")

    LUTManager.invalidate_source_catalog_cache()
    catalog = LUTManager.get_source_catalog()

    legacy_items = [
        item
        for group in catalog["legacy_groups"]
        for item in group["items"]
    ]
    assert legacy_items == []


def test_details_catalog_skips_sync_index(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sync_index = _isolated_lut_dir / "_sync" / "luts" / "index.json"
    sync_index.parent.mkdir(parents=True)
    sync_index.write_text('{"color_mode":"4-Color (RYBW)","entries":[]}', encoding="utf-8")
    real_lut = _isolated_lut_dir / "Cloud" / "Official" / "Test" / "test_lut.json"
    real_lut.parent.mkdir(parents=True)
    real_lut.write_text('{"color_mode":"4-Color (RYBW)","entries":[]}', encoding="utf-8")
    monkeypatch.setattr(lut_router, "_lut_details_service", None)
    lut_router.get_lut_details_service.cache_clear()

    response = TestClient(create_app()).get("/api/lut/details/catalog")

    assert response.status_code == 200
    payload = response.json()
    serialized = json.dumps(payload)
    assert "_sync" not in serialized
    assert "test_lut" in serialized


def test_install_allows_required_parent_directory_entries(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle_bytes(include_parent_dirs=True)
    entry = _entry(bundle)

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    result = _install_catalog_entry(entry, bundle)

    assert (_isolated_lut_dir / Path(result["installed_path"])).is_file()


def test_install_rejects_extra_directory_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = _bundle_bytes(include_parent_dirs=True, extra_dir="payload/extra_dir")
    entry = _entry(bundle)

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    with pytest.raises(sync.LutRegistryPackageError, match="unexpected|extra|package"):
        _install_catalog_entry(entry, bundle)


def test_install_rolls_back_lut_when_index_write_fails(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle_bytes()
    entry = _entry(bundle)
    target = _isolated_lut_dir / "Cloud" / "Official" / "Test" / "test_lut.json"
    target.parent.mkdir(parents=True)
    target.write_text("previous", encoding="utf-8")

    def fail_index_write(payload: dict[str, Any]) -> None:
        raise OSError("index locked")

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    monkeypatch.setattr(sync, "_write_installed_index", fail_index_write)

    with pytest.raises(sync.LutRegistryPackageError, match="index|install"):
        _install_catalog_entry(entry, bundle)

    assert target.read_text(encoding="utf-8") == "previous"


@pytest.mark.parametrize(
    ("extension", "lut_bytes"),
    [
        (".npy", _npy_lut_bytes()),
        (".npz", _npz_lut_bytes()),
        (".msgpack", _msgpack_lut_bytes()),
    ],
)
def test_install_accepts_supported_lut_extensions(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    extension: str,
    lut_bytes: bytes,
) -> None:
    bundle = _bundle_bytes(lut_bytes, lut_path=f"payload/cloud_lut{extension}")
    entry = _entry(
        bundle,
        content_hash=_sha256(lut_bytes),
        local_path=f"Official/Test/test_lut{extension}",
    )

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    result = _install_catalog_entry(entry, bundle)

    installed_path = _isolated_lut_dir / Path(result["installed_path"])
    assert installed_path.suffix == extension
    assert installed_path.read_bytes() == lut_bytes


@pytest.mark.parametrize(
    ("make_candidate", "message"),
    [
        (lambda package, entry: ({**entry, "package_sha256": "0" * 64}, package), "sha256"),
        (lambda package, entry: ({**entry, "package_bytes": len(package) + 1}, package), "bytes"),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(file_extra={"sha256": "f" * 64}),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "sha256",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(file_extra={"sha256": None}),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "sha256",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(file_extra={"bytes": 999}),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "bytes",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(
                        file_extra={"bytes": None, "size": None}
                    ),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "bytes",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(file_extra={"content_hash": "different"}),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "content_hash",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(lut_path="../escape.json"),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "unsafe",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(lut_path="payload/a:b.json"),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "unsafe",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(lut_path="payload/./cloud_lut.json"),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "unsafe",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(lut_path="payload//cloud_lut.json"),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "unsafe",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(extra_file="unexpected.txt"),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "unexpected",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(symlink_file="payload/link.json"),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "special",
        ),
        (
            lambda package, entry: (
                {**entry, "content_hash": ""},
                package,
            ),
            "content_hash",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(omit_content_hash=True),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "content_hash",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(
                        file_extra={"content_hash": "f" * 64}
                    ),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "content_hash",
        ),
        (
            lambda package, entry: (
                {**entry, "content_hash": "not-a-sha256"},
                package,
            ),
            "content_hash",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(
                        json.dumps(
                            {
                                "color_mode": "4-Color (RYBW)",
                                "entries": [
                                    {"recipe": [0, 0, 0, 0, 0], "rgb": [1, 2, 3]}
                                ],
                            },
                            separators=(",", ":"),
                        ).encode("utf-8"),
                        file_extra={
                            "sha256": _sha256(
                                json.dumps(
                                    {
                                        "color_mode": "4-Color (RYBW)",
                                        "entries": [
                                            {"recipe": [0, 0, 0, 0, 0], "rgb": [1, 2, 3]}
                                        ],
                                    },
                                    separators=(",", ":"),
                                ).encode("utf-8")
                            ),
                            "content_hash": entry["content_hash"],
                        },
                    ),
                    package_url=entry["package_url"],
                    content_hash=entry["content_hash"],
                ),
                bad_package,
            ),
            "content_hash",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(
                        file_extra={"content_hash": "not-a-sha256"}
                    ),
                    package_url=entry["package_url"],
                    content_hash="not-a-sha256",
                ),
                bad_package,
            ),
            "content_hash",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(omit_lut_file=True),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "lut_file",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(duplicate_lut_file=True),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "lut_file",
        ),
        (
            lambda package, entry: (
                _entry(
                    bad_package := _bundle_bytes(lut_path="payload/cloud_lut.txt"),
                    package_url=entry["package_url"],
                ),
                bad_package,
            ),
            "extension",
        ),
        (
            lambda package, entry: (
                {
                    **entry,
                    "package_url": "https://evil.example/api/material-registry/v1/luts/packages/test.zip",
                },
                package,
            ),
            "origin",
        ),
        (
            lambda package, entry: (
                {
                    **entry,
                    "package_url": "https://user:pass@registry.example/api/material-registry/v1/luts/packages/test.zip",
                },
                package,
            ),
            "userinfo|credentials",
        ),
        (
            lambda package, entry: (
                {**entry, "package_url": "/admin/debug"},
                package,
            ),
            "package",
        ),
        (
            lambda package, entry: (
                {**entry, "package_url": "/packages/test.zip"},
                package,
            ),
            "package",
        ),
        (
            lambda package, entry: (
                {**entry, "package_url": "/api/material-registry/v1/luts/packages/%2e%2e/test.zip"},
                package,
            ),
            "package_url",
        ),
        (
            lambda package, entry: (
                {**entry, "package_url": "/api/material-registry/v1/luts/packages/%2E%2E/test.zip"},
                package,
            ),
            "package_url",
        ),
        (
            lambda package, entry: (
                {**entry, "package_url": "/api/material-registry/v1/luts/packages/foo%2ftest.zip"},
                package,
            ),
            "package_url",
        ),
        (
            lambda package, entry: (
                {**entry, "package_url": "/api/material-registry/v1/luts/packages/foo%5ctest.zip"},
                package,
            ),
            "package_url",
        ),
        (
            lambda package, entry: (
                {**entry, "package_url": "/api/material-registry/v1/luts/packages/test.zip?token=secret"},
                package,
            ),
            "query|fragment",
        ),
        (
            lambda package, entry: (
                {**entry, "package_url": "/api/material-registry/v1/luts/packages/test.zip#secret"},
                package,
            ),
            "query|fragment",
        ),
        (
            lambda package, entry: (
                {**entry, "package_url": "ftp://registry.example/test.zip"},
                package,
            ),
            "HTTP",
        ),
        (
            lambda package, entry: (
                {**entry, "local_path": "../escape.json"},
                package,
            ),
            "local_path",
        ),
        (
            lambda package, entry: (
                {**entry, "local_path": "Official/Test/a:b.json"},
                package,
            ),
            "local_path",
        ),
        (
            lambda package, entry: (
                {**entry, "local_path": "Official/./Test/test.json"},
                package,
            ),
            "local_path",
        ),
        (
            lambda package, entry: (
                {**entry, "local_path": "Official//Test/test.json"},
                package,
            ),
            "local_path",
        ),
        (
            lambda package, entry: (
                {**entry, "local_path": "Official/Test/test_lut.txt"},
                package,
            ),
            "extension",
        ),
    ],
)
def test_install_rejects_invalid_packages(
    monkeypatch: pytest.MonkeyPatch,
    make_candidate,
    message: str,
) -> None:
    base_package = _bundle_bytes()
    base_entry = _entry(base_package)
    candidate, package = make_candidate(base_package, base_entry)

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    with pytest.raises(sync.LutRegistryPackageError, match=message):
        _install_catalog_entry(candidate, package)


def test_install_rejects_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    package = _bundle_bytes()
    entry = _entry(package)

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    with pytest.raises(sync.LutRegistryRemoteError, match="redirect"):
        _install_catalog_entry(entry, package, package_status=302)


def test_install_accepts_absolute_package_url_under_registry_package_path(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle_bytes()
    entry = _entry(
        bundle,
        package_url="https://registry.example/api/material-registry/v1/luts/packages/test.zip",
    )

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    result = _install_catalog_entry(entry, bundle)

    assert (_isolated_lut_dir / Path(result["installed_path"])).is_file()
    assert result["source_url"] == entry["package_url"]


def test_install_accepts_registry_base_url_without_path(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle_bytes()
    entry = _entry(
        bundle,
        package_url="/luts/packages/test.zip",
    )
    requests: list[httpx.Request] = []

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example")
    result = _install_catalog_entry(entry, bundle, requests=requests)

    assert (_isolated_lut_dir / Path(result["installed_path"])).is_file()
    assert requests[0].url.path == "/luts/catalog"
    assert requests[1].url.path == "/luts/packages/test.zip"


def test_install_normalizes_catalog_local_path_with_cloud_prefix(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle_bytes()
    entry = _entry(bundle, local_path="Cloud/Official/Test/test_lut.json")

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    result = _install_catalog_entry(entry, bundle)

    assert result["local_path"] == "Official/Test/test_lut.json"
    assert result["installed_path"] == "Cloud/Official/Test/test_lut.json"
    assert (_isolated_lut_dir / "Cloud" / "Official" / "Test" / "test_lut.json").is_file()


def test_install_rejects_catalog_package_larger_than_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle_bytes()
    entry = _entry(bundle, package_bytes=len(bundle) + 1024)
    monkeypatch.setattr(sync, "MAX_LUT_PACKAGE_BYTES", len(bundle) - 1)
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")

    with pytest.raises(sync.LutRegistryPackageError, match="maximum size"):
        _install_catalog_entry(entry, bundle)


def test_install_rejects_package_content_length_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle_bytes()
    entry = _entry(bundle)
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")

    with pytest.raises(sync.LutRegistryPackageError, match="Content-Length"):
        _install_catalog_entry(
            entry,
            bundle,
            package_headers={"content-length": str(len(bundle) + 1)},
        )


def test_install_rejects_lut_file_larger_than_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle_bytes()
    entry = _entry(bundle)
    monkeypatch.setattr(sync, "MAX_LUT_FILE_BYTES", 1)
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")

    with pytest.raises(sync.LutRegistryPackageError, match="maximum size"):
        _install_catalog_entry(entry, bundle)


def test_install_rejects_unloadable_lut_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad_lut_bytes = b'{"color_mode":"4-Color (RYBW)","entries":[]}'
    bundle = _bundle_bytes(bad_lut_bytes)
    entry = _entry(
        bundle,
        content_hash=_sha256(bad_lut_bytes),
    )
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")

    with pytest.raises(sync.LutRegistryPackageError, match="RGB|valid rgb|contains no"):
        _install_catalog_entry(entry, bundle)


def test_install_rejects_when_cross_process_lock_exists(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle_bytes()
    entry = _entry(bundle)
    lock_path = _isolated_lut_dir / "_sync" / "luts" / "install.lock"
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text("active", encoding="utf-8")
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_LOCK_STALE_S", "3600")

    with pytest.raises(sync.LutRegistryPackageError, match="already running"):
        _install_catalog_entry(entry, bundle)

    assert lock_path.exists()


def test_install_removes_stale_cross_process_lock(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle_bytes()
    entry = _entry(bundle)
    lock_path = _isolated_lut_dir / "_sync" / "luts" / "install.lock"
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text("stale", encoding="utf-8")
    old_time = time.time() - 3600
    os.utime(lock_path, (old_time, old_time))
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_LOCK_STALE_S", "1")

    result = _install_catalog_entry(entry, bundle)

    assert (_isolated_lut_dir / Path(result["installed_path"])).is_file()
    assert not lock_path.exists()


def test_router_install_ignores_client_supplied_catalog_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle_bytes()
    server_entry = _entry(bundle, package_url="/api/material-registry/v1/luts/packages/good.zip")
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if request.url.path.endswith("/luts/catalog"):
            return httpx.Response(200, json={"items": [server_entry], "total": 1})
        return httpx.Response(200, content=bundle)

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    monkeypatch.setattr(sync, "_make_http_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    client = TestClient(create_app())

    response = client.post(
        "/api/lut-registry/install",
        json={
            "lut_id": server_entry["lut_id"],
            "revision_id": server_entry["revision_id"],
            "package_url": "/api/material-registry/v1/luts/packages/bad.zip",
            "local_path": "../escape.json",
        },
    )

    assert response.status_code == 200
    assert requested_paths[-1].endswith("/luts/packages/good.zip")


@pytest.mark.parametrize(
    "package_url",
    [
        "/api/material-registry/v1/luts/packages/test.zip?token=secret",
        "/api/material-registry/v1/luts/packages/test.zip#secret",
    ],
)
def test_install_rejects_package_url_query_fragment_without_writing_index(
    _isolated_lut_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    package_url: str,
) -> None:
    bundle = _bundle_bytes()
    entry = _entry(bundle, package_url=package_url)
    requests: list[httpx.Request] = []

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")

    with pytest.raises(sync.LutRegistryPackageError, match="query|fragment"):
        _install_catalog_entry(entry, bundle, requests=requests)

    assert len(requests) == 1
    assert requests[0].url.path.endswith("/luts/catalog")
    assert not (_isolated_lut_dir / "_sync" / "luts" / "index.json").exists()


@pytest.mark.parametrize("missing_field", ["package_sha256", "package_bytes"])
def test_install_requires_package_integrity_fields(
    monkeypatch: pytest.MonkeyPatch,
    missing_field: str,
) -> None:
    package = _bundle_bytes()
    entry = _entry(package)
    entry.pop(missing_field)

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    with pytest.raises(sync.LutRegistryPackageError, match=missing_field):
        _install_catalog_entry(entry, package)


def test_router_catalog_status_install_success(monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = _bundle_bytes()
    entry = _entry(bundle)
    invalidations: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/luts/catalog"):
            return httpx.Response(200, json={"items": [entry], "total": 1})
        return httpx.Response(200, content=bundle)

    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    monkeypatch.setattr(sync, "_make_http_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(
        "api.routers.lut_registry.invalidate_lut_details_service_cache",
        lambda: invalidations.append(True),
    )
    client = TestClient(create_app())

    catalog = client.get("/api/lut-registry/catalog")
    status = client.get("/api/lut-registry/status")
    installed = client.post(
        "/api/lut-registry/install",
        json={"lut_id": entry["lut_id"], "revision_id": entry["revision_id"]},
    )

    assert catalog.status_code == 200
    assert catalog.json()["items"][0]["lut_id"] == entry["lut_id"]
    assert status.status_code == 200
    assert status.json()["configured"] is True
    assert installed.status_code == 200
    assert installed.json()["lut_id"] == entry["lut_id"]
    assert invalidations == [True]


def test_router_maps_config_and_package_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "")
    monkeypatch.delenv("LUMINA_MATERIAL_REGISTRY_URL", raising=False)
    client = TestClient(create_app())

    missing_config = client.get("/api/lut-registry/catalog")
    assert missing_config.status_code == 503

    bundle = _bundle_bytes()
    entry = _entry(bundle, package_sha256="0" * 64)
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.example/api/material-registry/v1")
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/luts/catalog"):
            return httpx.Response(200, json={"items": [entry], "total": 1})
        return httpx.Response(200, content=bundle)

    monkeypatch.setattr(
        sync,
        "_make_http_client",
        lambda: httpx.Client(transport=httpx.MockTransport(handler)),
    )

    invalid_package = client.post(
        "/api/lut-registry/install",
        json={"lut_id": entry["lut_id"], "revision_id": entry["revision_id"]},
    )
    assert invalid_package.status_code == 422
    assert "sha256" in invalid_package.json()["detail"]


@pytest.mark.parametrize("denied", [401, 403])
def test_lut_catalog_route_forwards_denied_access(monkeypatch, denied: int) -> None:
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://private.test/v1")
    transport = httpx.MockTransport(lambda _: httpx.Response(denied))
    monkeypatch.setattr(sync, "_make_http_client", lambda: httpx.Client(transport=transport))
    assert TestClient(create_app()).get("/api/lut-registry/catalog").status_code == denied
