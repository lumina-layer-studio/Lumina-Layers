"""Tests for Workshop Registry JSON client, offline fallback, and online compatibility."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from core.workshop.errors import WorkshopRegistryError
from core.workshop.registry_client import (
    DEFAULT_REGISTRY_INDEX_URL,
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


def test_parse_unified_registry_json_with_v1_v2_v3_and_icon_url(tmp_path: Path) -> None:
    unified = {
        "generatedAt": "2026-12-24T00:00:00Z",
        "modules": [
            {
                "moduleId": "example.usb-meter",
                "repository": "https://github.com/example/usb-meter",
                "official": False,
                "publisher": "example",
                "name": {"zh-CN": "Demo USB", "en-US": "Demo USB"},
                "description": {"zh-CN": "Demo USB", "en-US": "Demo USB"},
                "versions": [
                    {
                        "version": "0.1.0",
                        "manifestVersion": 3,
                        "downloadUrl": "https://github.com/example/usb-meter/releases/download/v0.1.0/example.usb-meter-0.1.0.lumina-workshop",
                        "assetBytes": 498,
                        "sha256": "a" * 64,
                        "nativeApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
                        "requiredCapabilities": ["serial", "materials", "ui"],
                        "hardwareMatch": {"device_models": ["demo.meter"]},
                    }
                ],
            },
            {
                "moduleId": "kolvum.probe",
                "repository": "https://github.com/MESFET5198/kolvum-probe-workshop",
                "official": False,
                "publisher": "Kolvum",
                "name": {"zh-CN": "Kolvum 探头", "en-US": "Kolvum Probe"},
                "description": {"zh-CN": "探头", "en-US": "Probe"},
                "iconUrl": "https://lumina-layer-studio.github.io/Lumina-Workshop-Registry/icons/kolvum.probe/1.0.1.png",
                "versions": [
                    {
                        "version": "1.0.1",
                        "manifestVersion": 2,
                        "downloadUrl": "https://github.com/MESFET5198/kolvum-probe-workshop/releases/download/v1.0.1/kolvum.probe-1.0.1.lumina-workshop",
                        "assetBytes": 134115,
                        "sha256": "b" * 64,
                        "workshopApi": {"min": "1.2.0", "maxExclusive": "2.0.0"},
                        "luminaVersion": {"min": "2.0.0"},
                        "permissions": [{"name": "material.import", "reason": "Import"}],
                        "backendCapabilities": [{"name": "network", "reason": "LAN"}],
                    }
                ],
            },
        ],
    }
    index = parse_registry_index(json.dumps(unified).encode("utf-8"))
    assert len(index.modules) == 2
    assert index.modules[0].icon_url is None
    assert index.modules[0].versions[0].manifest_version == 3
    assert index.modules[0].versions[0].asset_name == "example.usb-meter-0.1.0.lumina-workshop"
    assert index.modules[1].icon_url == "https://lumina-layer-studio.github.io/Lumina-Workshop-Registry/icons/kolvum.probe/1.0.1.png"
    assert index.modules[1].versions[0].manifest_version == 2

    picked_v3 = select_install_candidate(
        index,
        "example.usb-meter",
        lumina_version="2.0.1",
        workshop_api_version="1.2.0",
        platform="darwin",
    )
    assert picked_v3 is not None
    assert picked_v3.version == "0.1.0"


def test_registry_client_falls_back_from_404_registry_json_to_v1(tmp_path: Path) -> None:
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_bytes(_sample_registry_payload(version="1.0.0"))
    v1_remote = _sample_registry_payload(version="1.2.0")
    requested_urls: list[str] = []

    def fetch(url: str, _etag: str | None) -> RegistryFetchResponse:
        requested_urls.append(url)
        if url.endswith("/registry.json"):
            return RegistryFetchResponse(status_code=404, body=b"", etag=None)
        return RegistryFetchResponse(status_code=200, body=v1_remote, etag='"v1-etag"')

    client = RegistryClient(
        cache_dir=tmp_path / "cache",
        snapshot_path=snapshot,
        fetch_bytes=fetch,
    )
    result = client.refresh()
    assert result.source == "remote"
    assert result.index.modules[0].versions[0].version == "1.2.0"
    assert requested_urls[0].endswith("/registry.json")
    assert requested_urls[1].endswith("/registry-v1.json")


def _unified_v3_registry_payload() -> bytes:
    return json.dumps(
        {
            "generatedAt": "2026-12-24T00:00:00Z",
            "modules": [
                {
                    "moduleId": "lumina.picture-frame-generator",
                    "repository": "https://github.com/MOVIBALE/lumina-picture-frame-generator",
                    "official": False,
                    "publisher": "MOVIBALE",
                    "name": {"zh-CN": "装裱画框生成器", "en-US": "Picture Frame Generator"},
                    "description": {"zh-CN": "画框", "en-US": "Frame"},
                    "versions": [
                        {
                            "version": "0.0.1",
                            "manifestVersion": 3,
                            "downloadUrl": (
                                "https://github.com/MOVIBALE/lumina-picture-frame-generator/"
                                "releases/download/v0.0.1/"
                                "lumina.picture-frame-generator-0.0.1.lumina-workshop"
                            ),
                            "assetBytes": 178714,
                            "sha256": "a" * 64,
                            "nativeApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
                            "requiredCapabilities": ["ui"],
                        }
                    ],
                }
            ],
        }
    ).encode("utf-8")


def _install_registry_http_mock(
    monkeypatch: pytest.MonkeyPatch,
    respond,
) -> None:
    original_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: original_client(transport=httpx.MockTransport(respond), **kwargs),
    )


def test_registry_client_prefers_upstream_unified_over_mirror_legacy_v1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mirror = "https://mirror.example/api/workshop-mirror/v1"
    monkeypatch.setenv("LUMINA_WORKSHOP_MIRROR_URL", mirror)
    monkeypatch.delenv("LUMINA_WORKSHOP_MIRROR_TOKEN", raising=False)
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_bytes(_sample_registry_payload(version="1.0.0"))
    unified = _unified_v3_registry_payload()
    legacy = _sample_registry_payload(version="1.2.0")
    requested: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested.append(url)
        if url == f"{mirror}/registry.json":
            return httpx.Response(404)
        if url == f"{mirror}/registry-v1.json":
            return httpx.Response(200, content=legacy)
        if url == DEFAULT_REGISTRY_INDEX_URL:
            return httpx.Response(200, content=unified)
        return httpx.Response(404)

    _install_registry_http_mock(monkeypatch, respond)
    client = RegistryClient(cache_dir=tmp_path / "cache", snapshot_path=snapshot)
    result = client.refresh()
    assert result.source == "remote"
    assert [module.module_id for module in result.index.modules] == [
        "lumina.picture-frame-generator"
    ]
    assert result.index.modules[0].versions[0].manifest_version == 3
    assert requested == [f"{mirror}/registry.json", DEFAULT_REGISTRY_INDEX_URL]


def test_registry_client_uses_mirror_unified_registry_json_without_upstream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mirror = "https://mirror.example/api/workshop-mirror/v1"
    monkeypatch.setenv("LUMINA_WORKSHOP_MIRROR_URL", mirror)
    monkeypatch.delenv("LUMINA_WORKSHOP_MIRROR_TOKEN", raising=False)
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_bytes(_sample_registry_payload(version="1.0.0"))
    unified = _unified_v3_registry_payload()
    requested: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested.append(url)
        if url == f"{mirror}/registry.json":
            return httpx.Response(200, content=unified)
        return httpx.Response(500)

    _install_registry_http_mock(monkeypatch, respond)
    client = RegistryClient(cache_dir=tmp_path / "cache", snapshot_path=snapshot)
    result = client.refresh()
    assert result.source == "remote"
    assert result.index.modules[0].module_id == "lumina.picture-frame-generator"
    assert requested == [f"{mirror}/registry.json"]


def test_registry_client_falls_back_to_legacy_v1_after_unified_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mirror = "https://mirror.example/api/workshop-mirror/v1"
    monkeypatch.setenv("LUMINA_WORKSHOP_MIRROR_URL", mirror)
    monkeypatch.delenv("LUMINA_WORKSHOP_MIRROR_TOKEN", raising=False)
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_bytes(_sample_registry_payload(version="1.0.0"))
    legacy = _sample_registry_payload(version="1.2.0")
    requested: list[str] = []
    mirror_v1_ok = True

    def respond(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested.append(url)
        if url == f"{mirror}/registry.json" or url == DEFAULT_REGISTRY_INDEX_URL:
            return httpx.Response(404)
        if url == f"{mirror}/registry-v1.json":
            return httpx.Response(200, content=legacy) if mirror_v1_ok else httpx.Response(404)
        if url.endswith("/registry-v1.json"):
            return httpx.Response(200, content=legacy)
        return httpx.Response(404)

    _install_registry_http_mock(monkeypatch, respond)
    client = RegistryClient(cache_dir=tmp_path / "cache", snapshot_path=snapshot)
    mirrored = client.refresh()
    assert mirrored.source == "remote"
    assert mirrored.index.modules[0].versions[0].version == "1.2.0"
    assert requested == [
        f"{mirror}/registry.json",
        DEFAULT_REGISTRY_INDEX_URL,
        f"{mirror}/registry-v1.json",
    ]

    requested.clear()
    mirror_v1_ok = False
    upstream_legacy = client.refresh()
    assert upstream_legacy.source == "remote"
    assert upstream_legacy.index.modules[0].versions[0].version == "1.2.0"
    assert requested[-1].endswith("/registry-v1.json")
    assert requested[-1] != f"{mirror}/registry-v1.json"
