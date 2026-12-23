"""Tests for Workshop Registry JSON client, offline fallback, and online compatibility."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.workshop.errors import WorkshopRegistryError
from core.workshop.registry_client import (
    RegistryClient,
    RegistryFetchResponse,
    parse_registry_index,
    select_install_candidate,
)


def _sample_registry_payload(*, version: str = "1.0.0", extra_legacy_fields: bool = False) -> bytes:
    ver: dict[str, object] = {
        "version": version,
        "releaseTag": f"v{version}",
        "assetName": f"fixture.hello-{version}.lumina-workshop",
        "downloadUrl": (
            f"https://github.com/acme/fixture-hello/releases/download/"
            f"v{version}/fixture.hello-{version}.lumina-workshop"
        ),
        "assetBytes": 2048,
        "sha256": "a" * 64,
        "manifestSha256": "b" * 64,
        "workshopApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
        "luminaVersion": {"min": "2.0.0"},
        "permissions": [
            {"name": "project.storage", "reason": "Save fixture projects."},
        ],
        "state": "active",
    }
    if extra_legacy_fields:
        ver["revocation"] = None
        ver["reviewScope"] = ["native-frontend"]
    doc: dict[str, object] = {
        "schemaVersion": 1,
        "generatedAt": "2026-12-01T00:00:00Z",
        "modules": [
            {
                "moduleId": "fixture.hello",
                "repository": "https://github.com/acme/fixture-hello",
                "official": True,
                "publisher": "Lumina",
                "name": {"zh-CN": "测试模块", "en-US": "Fixture Hello"},
                "description": {"zh-CN": "描述", "en-US": "Description"},
                "versions": [ver],
            }
        ],
    }
    if extra_legacy_fields:
        doc["revocations"] = [{"moduleId": "old.mod", "version": "1.0.0"}]
        doc["reviews"] = [{"moduleId": "fixture.hello", "version": version}]
        doc["signature"] = "legacy-ignored"
    return json.dumps(doc).encode("utf-8")


def test_parse_registry_index_silently_ignores_legacy_security_fields() -> None:
    payload = _sample_registry_payload(extra_legacy_fields=True)
    index = parse_registry_index(payload)
    assert len(index.modules) == 1
    assert index.modules[0].module_id == "fixture.hello"
    assert index.modules[0].versions[0].version == "1.0.0"


def test_parse_registry_index_accepts_existing_blocked_state_without_error() -> None:
    raw = json.loads(_sample_registry_payload().decode("utf-8"))
    raw["modules"][0]["versions"][0]["state"] = "blocked"
    raw["modules"][0]["versions"][0]["revocation"] = {
        "reasonCode": "legacy",
        "severity": "low",
        "message": {"zh-CN": "旧字段", "en-US": "Legacy"},
    }
    index = parse_registry_index(json.dumps(raw).encode("utf-8"))
    assert index.modules[0].versions[0].state == "blocked"


def test_registry_client_fetches_caches_supports_304_and_falls_back_offline(tmp_path: Path) -> None:
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_bytes(_sample_registry_payload(version="1.0.0"))
    remote_v2 = _sample_registry_payload(version="1.1.0", extra_legacy_fields=True)

    seen_etags: list[str | None] = []
    mode = "remote"

    def fetch(_url: str, etag: str | None) -> RegistryFetchResponse:
        seen_etags.append(etag)
        if mode == "remote":
            return RegistryFetchResponse(status_code=200, body=remote_v2, etag='"etag-110"')
        if mode == "not-modified":
            return RegistryFetchResponse(status_code=304, body=b"", etag='"etag-110"')
        raise OSError("network offline")

    client = RegistryClient(
        cache_dir=tmp_path / "cache",
        snapshot_path=snapshot,
        fetch_bytes=fetch,
    )

    first = client.refresh()
    assert first.source == "remote"
    assert first.index.modules[0].versions[0].version == "1.1.0"

    mode = "not-modified"
    second = client.refresh()
    assert second.source == "cache"
    assert seen_etags[-1] == '"etag-110"'
    assert second.index.modules[0].versions[0].version == "1.1.0"

    mode = "offline"
    third = client.refresh()
    assert third.source == "cache"
    assert third.index.modules[0].versions[0].version == "1.1.0"


def test_registry_client_falls_back_to_bundled_snapshot_when_no_cache(tmp_path: Path) -> None:
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_bytes(_sample_registry_payload(version="1.0.0"))

    def offline(_url: str, _etag: str | None) -> RegistryFetchResponse:
        raise OSError("offline")

    client = RegistryClient(
        cache_dir=tmp_path / "cache",
        snapshot_path=snapshot,
        fetch_bytes=offline,
    )
    result = client.refresh()
    assert result.source == "snapshot"
    assert result.index.modules[0].versions[0].version == "1.0.0"


def test_registry_client_raises_when_remote_cache_and_snapshot_all_unavailable(tmp_path: Path) -> None:
    def offline(_url: str, _etag: str | None) -> RegistryFetchResponse:
        raise OSError("offline")

    client = RegistryClient(
        cache_dir=tmp_path / "cache",
        snapshot_path=tmp_path / "missing.json",
        fetch_bytes=offline,
    )
    with pytest.raises(WorkshopRegistryError):
        client.refresh()


def test_select_install_candidate_picks_latest_compatible_active_version() -> None:
    raw = json.loads(_sample_registry_payload(version="1.0.0").decode("utf-8"))
    v1 = raw["modules"][0]["versions"][0]
    v2 = {
        **v1,
        "version": "1.1.0",
        "releaseTag": "v1.1.0",
        "assetName": "fixture.hello-1.1.0.lumina-workshop",
        "downloadUrl": "https://github.com/acme/fixture-hello/releases/download/v1.1.0/fixture.hello-1.1.0.lumina-workshop",
        "state": "active",
    }
    v3_future = {
        **v1,
        "version": "2.0.0",
        "releaseTag": "v2.0.0",
        "assetName": "fixture.hello-2.0.0.lumina-workshop",
        "downloadUrl": "https://github.com/acme/fixture-hello/releases/download/v2.0.0/fixture.hello-2.0.0.lumina-workshop",
        "luminaVersion": {"min": "9.0.0"},
        "state": "active",
    }
    raw["modules"][0]["versions"] = [v1, v2, v3_future]
    index = parse_registry_index(json.dumps(raw).encode("utf-8"))

    picked = select_install_candidate(
        index,
        "fixture.hello",
        lumina_version="2.0.1",
        workshop_api_version="1.2.0",
    )
    assert picked is not None
    assert picked.version == "1.1.0"

    exact = select_install_candidate(
        index,
        "fixture.hello",
        lumina_version="2.0.1",
        workshop_api_version="1.2.0",
        requested_version="1.0.0",
    )
    assert exact is not None
    assert exact.version == "1.0.0"
