"""Registry catalog errors identify a missing service endpoint without exposing URLs."""

from collections.abc import Iterator
from functools import partial
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from api.routers import lut_registry, material_sync
from api.services import lut_registry_sync
from core.single_stage import material_registry_client


@pytest.fixture
def registry_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    for family in ("MATERIAL", "LUT"):
        for suffix in ("URL", "TOKEN", "FALLBACK_URL"):
            monkeypatch.delenv(f"LUMINA_{family}_REGISTRY_{suffix}", raising=False)
        monkeypatch.setenv(f"LUMINA_{family}_REGISTRY_CHANNELS", "official")
    app = FastAPI()
    app.include_router(lut_registry.router)
    app.include_router(material_sync.router)
    with TestClient(app) as client:
        yield client


def _use_registry_transport(
    monkeypatch: pytest.MonkeyPatch, transport: httpx.MockTransport,
) -> None:
    monkeypatch.setattr(
        lut_registry_sync,
        "_make_http_client",
        lambda: httpx.Client(transport=transport),
    )
    monkeypatch.setattr(
        material_sync,
        "list_material_registry_catalog",
        partial(
            material_registry_client.list_material_registry_catalog,
            transport=transport,
            use_cache=False,
        ),
    )


@pytest.mark.parametrize("family", ["LUT", "MATERIAL"])
@pytest.mark.parametrize(
    "base_url",
    [
        "http://127.0.0.1:8000/api/material-registry/v1",
        "https://private-registry.example/confidential/tenant",
    ],
)
def test_catalog_404_identifies_registry_configuration_without_retrying(
    registry_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    family: str,
    base_url: str,
) -> None:
    requests: list[httpx.Request] = []

    def missing_endpoint(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(404, json={"detail": "Not Found"})

    # The LUT client inherits the material Registry address when no separate
    # LUT address is configured, including the original localhost failure.
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_URL", base_url)
    monkeypatch.setenv(f"LUMINA_{family}_REGISTRY_FALLBACK_URL", "https://backup.example/v1")
    _use_registry_transport(monkeypatch, httpx.MockTransport(missing_endpoint))
    route = "/api/lut-registry/catalog" if family == "LUT" else "/api/material-sync/catalog"
    response = registry_client.get(route, params={"limit": 100, "offset": 0})

    assert response.status_code == 502
    detail = response.json()["detail"]
    if family == "MATERIAL":
        assert detail["code"] == "material_registry_catalog_missing" and detail["recoverable"] is True
        detail = detail["message"]
    assert "404" in detail
    assert f"LUMINA_{family}_REGISTRY_URL" in detail
    assert "Registry service" in detail
    assert httpx.URL(base_url).host not in str(detail)
    assert "confidential/tenant" not in str(detail)
    assert len(requests) == 1
    expected_path = "/luts/catalog" if family == "LUT" else "/materials/catalog"
    assert str(requests[0].url).startswith(base_url + expected_path + "?")


@pytest.mark.parametrize("family", ["LUT", "MATERIAL"])
def test_configured_local_registry_catalog_remains_usable(
    registry_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    family: str,
) -> None:
    monkeypatch.setenv(
        "LUMINA_MATERIAL_REGISTRY_URL",
        "http://127.0.0.1:8000/api/material-registry/v1",
    )
    _use_registry_transport(
        monkeypatch,
        httpx.MockTransport(
            lambda request: httpx.Response(200, json={"items": [], "materials": []}),
        ),
    )
    route = "/api/lut-registry/catalog" if family == "LUT" else "/api/material-sync/catalog"
    response = registry_client.get(route)

    assert response.status_code == 200
    assert response.json()["items" if family == "LUT" else "materials"] == []


@pytest.mark.parametrize("has_snapshot", [False, True])
def test_material_catalog_with_unusable_socks_proxy(
    monkeypatch, registry_client, tmp_path, has_snapshot,
):
    import sys
    from core.registry_catalog_cache import CatalogSnapshot
    from core.single_stage import material_files

    registry_url = "https://registry.invalid"
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:1080")
    monkeypatch.setitem(sys.modules, "socksio", None)
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_URL", registry_url)
    monkeypatch.setattr(material_files, "MATERIALS_DIR", str(tmp_path))
    if has_snapshot:
        snapshot = CatalogSnapshot(
            tmp_path / "_sync/catalogs", registry_url, "/materials/catalog", [("channel", "official")],
        )
        snapshot.store(httpx.Response(200, json={"materials": [], "total_count": 0}))

    response = registry_client.get("/api/material-sync/catalog", params={"refresh": True})
    if has_snapshot:
        assert response.status_code == 200
        assert response.json()["cached"] is True
    else:
        assert response.status_code == 502
        assert response.json()["detail"]["code"] == "material_registry_proxy"
        assert "proxy" in response.json()["detail"]["message"].lower()


def test_lut_catalog_with_unusable_proxy(
    monkeypatch: pytest.MonkeyPatch, registry_client: TestClient, tmp_path: Path,
) -> None:
    monkeypatch.setenv("ALL_PROXY", "socks4://127.0.0.1:9")
    monkeypatch.setenv("LUMINA_LUT_REGISTRY_URL", "https://registry.invalid")
    monkeypatch.setattr(lut_registry_sync.LUTManager, "cloud_lut_sync_dir", lambda: tmp_path)

    response = registry_client.get("/api/lut-registry/catalog", params={"refresh": True})

    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "lut_registry_proxy"


def test_material_catalog_connection_failure_keeps_network_code(
    monkeypatch: pytest.MonkeyPatch, registry_client: TestClient,
) -> None:
    def disconnected(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_URL", "https://registry.invalid")
    _use_registry_transport(monkeypatch, httpx.MockTransport(disconnected))
    response = registry_client.get("/api/material-sync/catalog", params={"refresh": True})

    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "material_registry_network"


def test_material_sync_catalog_unexpected_error_returns_structured_500(
    monkeypatch: pytest.MonkeyPatch, registry_client: TestClient,
) -> None:
    def _boom(**_: object) -> dict[str, object]:
        raise TypeError("catalog exploded")

    monkeypatch.setattr(material_sync, "list_material_registry_catalog", _boom)
    response = registry_client.get("/api/material-sync/catalog")
    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["code"] == "internal_processing_error"
    assert detail["stage"] == "material_sync"
    assert "catalog exploded" not in response.text


@pytest.mark.parametrize(
    ("failure", "status", "code"),
    [
        (httpx.ConnectError("offline"), 502, "material_registry_network"),
        (httpx.ReadTimeout("slow"), 504, "material_registry_timeout"),
        (
            httpx.HTTPStatusError(
                "missing",
                request=httpx.Request("GET", "https://registry.invalid/packages/a.zip"),
                response=httpx.Response(404),
            ),
            404,
            "material_registry_package_not_found",
        ),
        (
            httpx.HTTPStatusError(
                "unavailable",
                request=httpx.Request("GET", "https://registry.invalid/packages/a.zip"),
                response=httpx.Response(503),
            ),
            502,
            "material_registry_unavailable",
        ),
    ],
)
def test_install_from_registry_classifies_download_http_failures(
    monkeypatch: pytest.MonkeyPatch,
    registry_client: TestClient,
    failure: Exception,
    status: int,
    code: str,
) -> None:
    classified = material_registry_client._classify_material_registry_http_error(failure)

    def _catalog(**_: object) -> dict[str, object]:
        return {
            "schema_version": "1.0",
            "channels": ["official"],
            "count": 1,
            "materials": [
                {
                    "material_id": "mat_cloud_test",
                    "revision_id": "rev_cloud_test",
                    "package_url": "/v1/packages/material_package.zip",
                    "package_sha256": "a" * 64,
                }
            ],
        }

    def _fake_install(**_: object) -> dict[str, object]:
        raise classified

    monkeypatch.setattr(material_sync, "list_material_registry_catalog", _catalog)
    monkeypatch.setattr(material_sync, "install_material_registry_package", _fake_install)
    response = registry_client.post(
        "/api/material-sync/install-from-registry",
        json={
            "package_url": "/v1/packages/material_package.zip",
            "package_sha256": "a" * 64,
            "material_id": "mat_cloud_test",
            "revision_id": "rev_cloud_test",
        },
    )
    assert response.status_code == status
    detail = response.json()["detail"]
    assert detail["code"] == code and detail["recoverable"] is True
