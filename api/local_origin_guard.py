"""Request origin guards for local-only API endpoints."""

from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

LOCAL_APP_ONLY_DETAIL = (
    "This endpoint is only available from the local Lumina Studio app."
)
_TRUSTED_TEST_CLIENT_HOSTS = {"testclient"}
_TRUSTED_TEST_HOST_HEADERS = {"testserver"}


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    normalized = host.strip().strip("[]").lower()
    if normalized == "localhost" or normalized in _TRUSTED_TEST_CLIENT_HOSTS:
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _is_local_browser_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"}:
            return False
        _ = parsed.port
        return _is_loopback_host(parsed.hostname)
    except ValueError:
        return False


def _is_local_host_header(value: str, *, client_host: str | None) -> bool:
    try:
        parsed = urlsplit(f"//{value.strip()}")
        _ = parsed.port
    except ValueError:
        return False
    hostname = parsed.hostname
    if _is_loopback_host(hostname):
        return True
    if (
        client_host in _TRUSTED_TEST_CLIENT_HOSTS
        and hostname
        and hostname.lower() in _TRUSTED_TEST_HOST_HEADERS
    ):
        return True
    return False


def parse_allowed_local_ports(default_ports: set[int] | frozenset[int], env_name: str) -> set[int]:
    ports = set(default_ports)
    for raw_port in os.environ.get(env_name, "").split(","):
        try:
            port = int(raw_port.strip())
        except ValueError:
            continue
        if 1 <= port <= 65535:
            ports.add(port)
    return ports


def parse_allowed_origin_keys(env_name: str) -> set[str]:
    allowed: set[str] = set()
    for raw_origin in os.environ.get(env_name, "").split(","):
        parsed = parse_origin(raw_origin)
        if parsed is not None:
            allowed.add(parsed[2])
    return allowed


def parse_host_header(value: str | None) -> tuple[str, int | None] | None:
    if value is None or not value.strip():
        return None
    try:
        parsed = urlsplit(f"//{value.strip()}")
        port = parsed.port
    except ValueError:
        return None
    hostname = parsed.hostname
    if not hostname:
        return None
    return hostname.strip("[]").rstrip(".").lower(), port


def parse_origin(value: str | None) -> tuple[str, int, str] | None:
    if value is None or not value.strip():
        return None
    try:
        parsed = urlsplit(value.strip())
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    hostname = parsed.hostname
    if scheme not in {"http", "https"} or not hostname:
        return None
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        return None
    hostname = hostname.strip("[]").rstrip(".").lower()
    resolved_port = port if port is not None else (443 if scheme == "https" else 80)
    origin_host = f"[{hostname}]" if ":" in hostname else hostname
    default_port = 443 if scheme == "https" else 80
    key = f"{scheme}://{origin_host}" if resolved_port == default_port else f"{scheme}://{origin_host}:{resolved_port}"
    return hostname, resolved_port, key


def _request_client_host(request: Request) -> str | None:
    if request.client and request.client.host:
        return request.client.host
    return None


def require_local_app_origin(request: Request) -> None:
    """Reject browser or remote-client requests outside the local app.
    拒绝不是由本地 Lumina Studio 应用发起的浏览器或远程客户端请求。
    """
    client_host = _request_client_host(request)
    if not _is_loopback_host(client_host):
        raise HTTPException(status_code=403, detail=LOCAL_APP_ONLY_DETAIL)

    host = request.headers.get("host")
    if host is not None and not _is_local_host_header(
        host,
        client_host=client_host,
    ):
        raise HTTPException(status_code=403, detail=LOCAL_APP_ONLY_DETAIL)

    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site and fetch_site.lower().strip() == "cross-site":
        raise HTTPException(status_code=403, detail=LOCAL_APP_ONLY_DETAIL)

    origin = request.headers.get("origin")
    referer = request.headers.get("referer")
    if origin is not None and not _is_local_browser_url(origin):
        raise HTTPException(status_code=403, detail=LOCAL_APP_ONLY_DETAIL)
    if referer is not None and not _is_local_browser_url(referer):
        raise HTTPException(status_code=403, detail=LOCAL_APP_ONLY_DETAIL)
