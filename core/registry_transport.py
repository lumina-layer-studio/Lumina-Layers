"""Bounded failover for public material and LUT registry reads."""
from __future__ import annotations

import os
import ssl
from time import sleep
from pathlib import Path
from typing import Any, Callable, Sequence, TypeVar
from urllib.parse import urljoin, urlsplit

import httpx
from api.structured_logging import get_logger
from core.registry_catalog_cache import CatalogPageSuperseded, CatalogSnapshot
from core.public_resources import (
    PUBLIC_REGISTRY_URL, PUBLIC_REGISTRY_FALLBACK_URL, material_registry_url, is_static_catalog,
)

_Result = TypeVar("_Result")


class RegistryProxyError(httpx.ConnectError):
    """The configured system proxy cannot be initialized."""


class _OfflineRegistryTransport(httpx.BaseTransport):
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        raise RegistryProxyError(
            "Check the system proxy URL and install httpx[socks] for SOCKS support.",
            request=request,
        )


def registry_http_client(**kwargs: Any) -> httpx.Client:
    try:
        return httpx.Client(**kwargs)
    except (ImportError, ValueError, httpx.InvalidURL) as exc:
        if kwargs.get("transport") is not None:
            raise
        get_logger(__name__).warning(
            "Registry proxy initialization failed. Check the system proxy and SOCKS support.",
            extra={"event": "registry_proxy_init_failed", "error_type": type(exc).__name__},
        )
        # Keep the normal anonymous snapshot fallback without bypassing the proxy.
        return httpx.Client(**kwargs, trust_env=False, transport=_OfflineRegistryTransport())


class RegistryCatalogNotFoundError(RuntimeError):
    """The configured service does not expose the requested catalog endpoint."""


def _origin(url: str) -> tuple[str, str | None, int | None]:
    parsed = urlsplit(url)
    return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


def _valid_base(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        _origin(url)
        return bool(parsed.scheme in {"https", "http"} and parsed.hostname
                    and not parsed.username and not parsed.password
                    and not parsed.query and not parsed.fragment
                    and not any(part in {".", ".."} for part in parsed.path.split("/"))
                    and not any(char in url for char in ("%", "\\", "\r", "\n")))
    except ValueError:
        return False


def fallback_base(primary: str, family: str) -> str | None:
    """Resolve an explicit, distinct fallback. / 解析显式配置的独立备用地址。

    Args:
        primary: Primary registry URL. / 主库地址。
        family: MATERIAL or LUT. / 材料库或 LUT 库。

    Returns:
        Valid fallback URL, or None. / 有效备用地址或 None。
    """
    if is_static_catalog(primary):
        return None
    value = os.environ.get(f"LUMINA_{family}_REGISTRY_FALLBACK_URL")
    if value is None and family == "LUT":
        material_primary = material_registry_url()
        if primary.rstrip("/") == material_primary:
            value = os.environ.get("LUMINA_MATERIAL_REGISTRY_FALLBACK_URL")
    if value is None and primary.rstrip("/") == PUBLIC_REGISTRY_URL:
        value = PUBLIC_REGISTRY_FALLBACK_URL
    fallback = (value or "").strip().rstrip("/")
    # A public fallback must not downgrade an HTTPS primary to remote HTTP.
    # Local HTTP endpoints remain usable as development primaries, but a
    # remote backup is always required to use TLS.
    if (not _valid_base(primary) or not _valid_base(fallback)
            or urlsplit(fallback).scheme != "https"):
        return None
    if _origin(primary) == _origin(fallback):
        return None
    return fallback


def map_package_url(url: str, source: str, target: str) -> str:
    """Map only safe same-source package paths. / 仅映射安全的同源包路径。

    Args:
        url: Catalog package URL. / 目录包地址。
        source: Trusted source base. / 可信源地址。
        target: Configured target base. / 配置的目标地址。

    Returns:
        Equivalent package URL. / 对应包地址。

    Raises:
        ValueError: Unsafe or unrelated URL. / 地址不安全或不属于可信源。
    """
    if not isinstance(url, str) or not url:
        raise ValueError("Registry package URL must be a nonempty string")
    resolved = urljoin(source.rstrip("/") + "/", url)
    parsed = urlsplit(resolved)
    prefix = urlsplit(source).path.rstrip("/") + "/"
    if (not _valid_base(resolved) or _origin(resolved) != _origin(source)
            or not parsed.path.startswith(prefix)):
        raise ValueError("Registry package URL is outside the trusted package path")
    relative = parsed.path[len(prefix):]
    if not relative.startswith(("packages/", "luts/packages/")):
        raise ValueError("Registry package URL is outside the trusted package path")
    return target.rstrip("/") + "/" + relative


def _retryable(exc: BaseException) -> bool:
    # HTTPX also wraps permanent TLS failures in ConnectError. Prefer the
    # underlying TLS reason to the generic transport exception.
    interrupted = False
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, httpx.HTTPStatusError):
            return cause.response.status_code in {408, 429} or 500 <= cause.response.status_code <= 599
        if isinstance(cause, ssl.SSLError):
            return (isinstance(cause, (ssl.SSLEOFError, ssl.SSLZeroReturnError))
                    or getattr(cause, "reason", None) == "UNEXPECTED_EOF_WHILE_READING")
        if isinstance(cause, (TimeoutError, ConnectionResetError,
                              httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout,
                              httpx.ReadError, httpx.RemoteProtocolError)):
            interrupted = True
        cause = cause.__cause__
    return interrupted


def _public_client(client: Any, headers: dict[str, str], channels: Sequence[str]) -> bool:
    # Caller-supplied validators are origin-specific; do not forward or mutate them.
    sensitive = {
        "authorization", "cookie", "proxy-authorization",
        "if-none-match", "if-modified-since",
    }
    combined = {**dict(getattr(client, "headers", {})), **headers}
    return (bool(channels) and set(channels) <= {"official", "community", "public"}
            and not any(key.lower() in sensitive and value for key, value in combined.items())
            and not getattr(client, "auth", None) and not getattr(client, "cookies", None))


def read_with_fallback(*, client: Any, primary: str, fallback: str | None,
                       headers: dict[str, str], channels: Sequence[str],
                       action: Callable[[str], _Result],
                       retry_primary: bool = False) -> _Result:
    """Recover a transient read with at most one backup or same-origin retry.

    Args:
        client: HTTP client. / HTTP 客户端。
        primary: Primary base URL. / 主地址。
        fallback: Validated fallback base. / 已校验备用地址。
        headers: Request headers. / 请求头。
        channels: Requested channels. / 请求频道。
        action: Complete read operation, including stream consumption. / 包含流读取的完整操作。
        retry_primary: Allow one same-origin catalog retry when no public backup is usable.

    Returns:
        Successful read result. / 成功读取的结果。
    """
    def read(base: str) -> _Result:
        # Some socket/TLS transports expose these directly, including while
        # iterating a response body. Keep callers on the HTTPX error contract.
        try:
            return action(base)
        except TimeoutError as exc:
            raise httpx.ReadTimeout(str(exc)) from exc
        except (ssl.SSLError, ConnectionResetError) as exc:
            raise httpx.ReadError(str(exc)) from exc

    allowed = bool(fallback) and _public_client(client, headers, channels)
    try:
        return read(primary)
    except Exception as exc:
        if not _retryable(exc):
            raise
        if allowed and _public_client(client, headers, channels):
            return read(fallback)
        if not retry_primary:
            raise
        # A rate limit or explicit Retry-After belongs to the caller's next
        # refresh, not an immediate retry. Keep the total at two requests.
        if isinstance(exc, httpx.HTTPStatusError) and (
            exc.response.status_code == 429 or "retry-after" in exc.response.headers
        ):
            raise
        sleep(0.25)
        return read(primary)


def fetch_catalog(*, client: Any, primary: str, family: str, suffix: str,
                  channels: Sequence[str], headers: dict[str, str], params: Any,
                  etag: str | None = None, cache_dir: Path | None = None,
                  force_refresh: bool = False,
                  snapshot: CatalogSnapshot | None = None,
                  prepare_snapshot: Callable[[httpx.Response, CatalogSnapshot], httpx.Response | None] | None = None,
                  offline_fallback: Callable[[], httpx.Response | None] | None = None) -> Any:
    """Read a catalog with stable primary package URLs. / 读取目录并保留稳定的主库包地址。

    Args:
        client: HTTP client. / HTTP 客户端。
        primary: Primary base URL. / 主地址。
        family: MATERIAL or LUT. / 库类型。
        suffix: Catalog route. / 目录路径。
        channels: Requested channels. / 请求频道。
        headers: Request headers. / 请求头。
        params: Query parameters. / 查询参数。
        etag: Primary cache validator. / 主库缓存校验值。
        snapshot: Optional scoped snapshot for a paginated catalog or preview batch.
        prepare_snapshot: Prepare the representation to persist, independently of the live response.
        offline_fallback: Project the current listing when an exact query is unavailable or superseded.

    Returns:
        HTTP response with normalized fallback package URLs. / 包地址规范化后的响应。
    """
    if is_static_catalog(primary):
        from core.public_catalog import fetch_static_catalog
        if not _public_client(client, headers, channels):
            raise ValueError("Public snapshots require an anonymous connection")
        return fetch_static_catalog(client=client, primary=primary, family=family,
                                    channels=channels, params=params, cache_dir=cache_dir,
                                    refresh=force_refresh)
    if cache_dir is None or etag is not None or not _public_client(client, headers, channels):
        snapshot = None
    elif snapshot is None:
        snapshot = CatalogSnapshot(cache_dir, primary, suffix, params)
    effective_etag = etag if etag is not None else snapshot.etag if snapshot else None

    def request(base: str) -> Any:
        request_headers = dict(headers)
        if effective_etag is not None and base == primary:
            request_headers["If-None-Match"] = effective_etag
        response = client.get(base + suffix, headers=request_headers, params=params,
                              follow_redirects=False)
        if not 300 <= response.status_code < 400:
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if response.status_code == 404:
                    raise RegistryCatalogNotFoundError(
                        "Registry catalog endpoint was not found (HTTP 404)."
                    ) from exc
                raise
        if base != primary:
            if 300 <= response.status_code < 400:
                raise ValueError("Backup registry redirects and unsolicited 304 are not allowed")
            payload = response.json()
            groups = ([payload] if isinstance(payload, list) else
                      [payload.get(key, []) for key in ("materials", "packages", "items", "luts")]
                      if isinstance(payload, dict) else [])
            for entries in groups:
                if isinstance(entries, list):
                    for entry in entries:
                        if isinstance(entry, dict) and entry.get("package_url"):
                            entry["package_url"] = map_package_url(entry["package_url"], base, primary)
            # Source-specific validators must never validate another origin's catalog.
            clean_headers = {key: value for key, value in response.headers.items()
                             if key.lower() not in {"etag", "content-length", "content-encoding"}}
            return httpx.Response(200, json=payload, headers=clean_headers, request=response.request)
        return response
    try:
        response = read_with_fallback(client=client, primary=primary,
                                     fallback=fallback_base(primary, family), headers=headers,
                                     channels=channels, action=request, retry_primary=True)
    except httpx.HTTPError as exc:
        if not (snapshot and _retryable(exc) and _public_client(client, headers, channels)):
            raise
        cached = snapshot.response(offline=True)
        if cached is None and offline_fallback is not None:
            cached = offline_fallback()
        if cached is not None:
            return cached
        raise
    if snapshot and _public_client(client, headers, channels) and response.status_code in (200, 304):
        try:
            representation = response
            if response.status_code == 304:
                representation = snapshot.response(offline=False)
                if representation is None:
                    return response
                if snapshot.etag:
                    representation.headers["ETag"] = snapshot.etag
            elif prepare_snapshot is not None:
                prepared = prepare_snapshot(response, snapshot)
                if prepared is not None:
                    snapshot.store(prepared)
                return response
            snapshot.store(representation)
            return snapshot.response(offline=False) or representation
        except CatalogPageSuperseded:
            # Preserve parsing errors from the wire, even when a concurrent
            # refresh succeeded. Only a valid page can be replaced.
            if response.status_code == 304 and effective_etag is None:
                return response
            if response.status_code == 200:
                try:
                    if not isinstance(response.json(), (dict, list)):
                        return response
                except ValueError:
                    return response
            current = offline_fallback() if offline_fallback is not None else None
            if current is None:
                raise
            return current
    return response
