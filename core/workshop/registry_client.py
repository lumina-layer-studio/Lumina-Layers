"""Creative Workshop Registry JSON client with local cache and bundled snapshot fallback."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from .errors import WorkshopRegistryError
from .mirror import WorkshopMirror, WorkshopMirrorUnavailable
from .models import (
    RegistryIndex,
    RegistryRefreshResult,
    RegistryVersion,
    compare_semver,
    validate_semver,
)


DEFAULT_REGISTRY_INDEX_URL = (
    "https://lumina-layer-studio.github.io/"
    "Lumina-Workshop-Registry/registry.json"
)
LEGACY_REGISTRY_V1_FILENAME = "registry-v1.json"
MAX_REGISTRY_BYTES = 5 * 1024 * 1024
MAX_ETAG_BYTES = 1024
CONNECT_TIMEOUT_SECONDS = 15.0
INACTIVITY_TIMEOUT_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class RegistryFetchResponse:
    """One bounded HTTP-like response supplied to the Registry client."""

    status_code: int
    body: bytes
    etag: str | None


RegistryFetcher = Callable[[str, str | None], RegistryFetchResponse]


@dataclass(frozen=True, slots=True)
class _CachedRegistry:
    index: RegistryIndex
    etag: str | None


def _parse_json_object(value: bytes, *, label: str) -> dict[str, Any]:
    try:
        text = value.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise WorkshopRegistryError(f"{label} must be valid UTF-8") from exc
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise WorkshopRegistryError(f"{label} is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise WorkshopRegistryError(f"{label} root must be an object")
    return parsed


def parse_registry_index(payload: bytes) -> RegistryIndex:
    """Parse one bounded Registry index JSON (silently ignoring unknown/legacy fields)."""

    if len(payload) > MAX_REGISTRY_BYTES:
        raise WorkshopRegistryError("Registry index exceeds size limit")
    raw = _parse_json_object(payload, label="Registry index")
    try:
        return RegistryIndex.model_validate(raw)
    except ValidationError as exc:
        raise WorkshopRegistryError(
            f"Registry index failed validation: {exc}"
        ) from exc


def _validate_registry_url(url: str) -> str:
    parsed = urlsplit(url)
    is_loopback = parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"}
    if (
        (parsed.scheme != "https" and not is_loopback)
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise WorkshopRegistryError(
            "Registry endpoints must be credential-free HTTPS URLs"
        )
    return url


def _read_registry_response(response: httpx.Response, maximum: int) -> bytes:
    content_length = response.headers.get("Content-Length")
    if content_length:
        try:
            declared_length = int(content_length)
        except ValueError as exc:
            raise WorkshopRegistryError("Registry response has invalid Content-Length") from exc
        if declared_length < 0 or declared_length > maximum:
            raise WorkshopRegistryError("Registry response exceeds size limit")
    chunks: list[bytes] = []
    received = 0
    for chunk in response.iter_bytes():
        received += len(chunk)
        if received > maximum:
            raise WorkshopRegistryError("Registry response exceeds size limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _default_fetch_bytes(
    url: str,
    etag: str | None,
) -> RegistryFetchResponse:
    headers = {
        "Accept": "application/json",
        "User-Agent": "Lumina-Studio-Workshop/1",
    }
    if etag:
        headers["If-None-Match"] = etag
    timeout = httpx.Timeout(
        connect=CONNECT_TIMEOUT_SECONDS,
        read=INACTIVITY_TIMEOUT_SECONDS,
        write=INACTIVITY_TIMEOUT_SECONDS,
        pool=CONNECT_TIMEOUT_SECONDS,
    )
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        with client.stream("GET", url, headers=headers) as response:
            if response.status_code == 304:
                return RegistryFetchResponse(
                    status_code=304,
                    body=b"",
                    etag=response.headers.get("ETag") or etag,
                )
            if response.status_code != 200:
                raise WorkshopRegistryError(
                    f"Registry request failed with status {response.status_code}"
                )
            return RegistryFetchResponse(
                status_code=200,
                body=_read_registry_response(response, MAX_REGISTRY_BYTES),
                etag=response.headers.get("ETag"),
            )


def _fetch_mirror_bytes(
    mirror: WorkshopMirror, asset_name: str, _etag: str | None,
) -> RegistryFetchResponse:
    with mirror.stream(asset_name, accept="application/json") as response:
        body = _read_registry_response(response, MAX_REGISTRY_BYTES)
    return RegistryFetchResponse(status_code=200, body=body, etag=None)


def _clean_etag(value: str | None) -> str | None:
    if not value:
        return None
    if len(value.encode("utf-8", errors="ignore")) > MAX_ETAG_BYTES or any(
        ch in value for ch in ("\r", "\n", "\x00")
    ):
        return None
    return value


def _read_bounded(path: Path, maximum: int, *, label: str) -> bytes:
    try:
        if path.stat().st_size > maximum:
            raise WorkshopRegistryError(f"{label} exceeds size limit")
        return path.read_bytes()
    except WorkshopRegistryError:
        raise
    except OSError as exc:
        raise WorkshopRegistryError(f"{label} is not readable") from exc


def _atomic_write(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(file_descriptor, "wb") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass


class RegistryClient:
    """Fetch and cache the official Workshop Registry JSON with offline fallback."""

    def __init__(
        self,
        *,
        cache_dir: str | Path,
        snapshot_path: str | Path,
        fetch_bytes: RegistryFetcher | None = None,
        index_url: str = DEFAULT_REGISTRY_INDEX_URL,
    ) -> None:
        self._cache_dir = Path(cache_dir)
        self._snapshot_path = Path(snapshot_path)
        self._fetch_bytes = fetch_bytes or _default_fetch_bytes
        self._mirror = WorkshopMirror.from_environment() if fetch_bytes is None else None
        self._index_url = _validate_registry_url(index_url)
        self.last_error: str | None = None

    @property
    def _index_cache_path(self) -> Path:
        return self._cache_dir / "registry.json"

    @property
    def _etag_cache_path(self) -> Path:
        return self._cache_dir / "registry.etag"

    @property
    def _legacy_index_cache_path(self) -> Path:
        return self._cache_dir / LEGACY_REGISTRY_V1_FILENAME

    @property
    def _legacy_etag_cache_path(self) -> Path:
        return self._cache_dir / "registry-v1.etag"

    def _load_cache_from(self, index_path: Path, etag_path: Path) -> _CachedRegistry | None:
        try:
            payload = _read_bounded(
                index_path,
                MAX_REGISTRY_BYTES,
                label="Registry cache",
            )
            index = parse_registry_index(payload)
            etag: str | None = None
            if etag_path.is_file():
                etag = _clean_etag(etag_path.read_text(encoding="utf-8", errors="ignore"))
            return _CachedRegistry(index=index, etag=etag)
        except (WorkshopRegistryError, OSError):
            return None

    def _load_cache(self) -> _CachedRegistry | None:
        cached = self._load_cache_from(self._index_cache_path, self._etag_cache_path)
        if cached is not None:
            return cached
        return self._load_cache_from(self._legacy_index_cache_path, self._legacy_etag_cache_path)

    def _write_cache(self, *, payload: bytes, etag: str | None) -> None:
        _atomic_write(self._index_cache_path, payload)
        _atomic_write(self._etag_cache_path, (_clean_etag(etag) or "").encode("utf-8"))

    def _load_snapshot(self) -> RegistryIndex:
        payload = _read_bounded(
            self._snapshot_path,
            MAX_REGISTRY_BYTES,
            label="bundled Registry snapshot",
        )
        return parse_registry_index(payload)

    def _refresh_from(
        self,
        fetch_bytes: RegistryFetcher,
        index_url: str,
        cache: _CachedRegistry | None,
    ) -> RegistryRefreshResult:
        response = fetch_bytes(index_url, cache.etag if cache is not None else None)
        if not isinstance(response, RegistryFetchResponse):
            raise WorkshopRegistryError("Registry fetcher returned an invalid response")
        if response.status_code == 304:
            if cache is None:
                raise WorkshopRegistryError("Registry returned 304 without a local cache")
            return RegistryRefreshResult(source="cache", verified=True, index=cache.index)
        if response.status_code != 200:
            raise WorkshopRegistryError(
                f"Registry index request returned status {response.status_code}"
            )
        index = parse_registry_index(response.body)
        self._write_cache(payload=response.body, etag=response.etag)
        return RegistryRefreshResult(source="remote", verified=True, index=index)

    def load_cached_or_snapshot(self) -> RegistryRefreshResult:
        """Return cached or bundled catalog without blocking on the network."""

        cache = self._load_cache()
        if cache is not None:
            return RegistryRefreshResult(source="cache", verified=True, index=cache.index)
        try:
            snapshot = self._load_snapshot()
        except WorkshopRegistryError as snapshot_error:
            raise WorkshopRegistryError(
                "no Workshop Registry catalog is available"
            ) from snapshot_error
        return RegistryRefreshResult(source="snapshot", verified=True, index=snapshot)

    def _legacy_v1_url(self) -> str | None:
        if self._index_url.endswith("/registry.json"):
            return f"{self._index_url[:-len('/registry.json')]}/{LEGACY_REGISTRY_V1_FILENAME}"
        return None

    def _try_mirror_asset(self, asset_name: str) -> RegistryRefreshResult | None:
        if self._mirror is None:
            return None
        try:
            return self._refresh_from(
                partial(_fetch_mirror_bytes, self._mirror),
                asset_name,
                None,
            )
        except (WorkshopMirrorUnavailable, WorkshopRegistryError):
            return None

    def refresh(self) -> RegistryRefreshResult:
        """Fetch, cache, and return the Registry catalog with v1 and cache/snapshot fallback."""

        cache = self._load_cache()
        self.last_error = None
        try:
            mirrored = self._try_mirror_asset("registry.json")
            if mirrored is not None:
                return mirrored
            try:
                return self._refresh_from(self._fetch_bytes, self._index_url, cache)
            except Exception as primary_exc:
                legacy_url = self._legacy_v1_url()
                if legacy_url is None:
                    raise primary_exc
                mirrored_legacy = self._try_mirror_asset(LEGACY_REGISTRY_V1_FILENAME)
                if mirrored_legacy is not None:
                    return mirrored_legacy
                return self._refresh_from(self._fetch_bytes, legacy_url, cache)
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:500]
            if cache is not None:
                return RegistryRefreshResult(source="cache", verified=True, index=cache.index)
            try:
                snapshot = self._load_snapshot()
            except WorkshopRegistryError as snapshot_error:
                raise WorkshopRegistryError(
                    "no Workshop Registry catalog is available"
                ) from snapshot_error
            return RegistryRefreshResult(source="snapshot", verified=True, index=snapshot)


def _is_compatible(
    version: RegistryVersion,
    *,
    lumina_version: str,
    workshop_api_version: str,
    host_native_api: str = "1.0.0",
    platform: str | None = None,
) -> bool:
    if (
        version.lumina_version is not None
        and compare_semver(lumina_version, version.lumina_version.minimum) < 0
    ):
        return False
    if version.manifest_version == 3:
        if version.native_api is None:
            return False
        if not (
            compare_semver(host_native_api, version.native_api.minimum) >= 0
            and compare_semver(host_native_api, version.native_api.max_exclusive) < 0
        ):
            return False
        if platform is not None and platform not in version.platforms:
            return False
        return True
    if version.workshop_api is None:
        return False
    return (
        compare_semver(workshop_api_version, version.workshop_api.minimum) >= 0
        and compare_semver(workshop_api_version, version.workshop_api.max_exclusive) < 0
    )


def select_install_candidate(
    index: RegistryIndex,
    module_id: str,
    *,
    lumina_version: str,
    workshop_api_version: str,
    requested_version: str | None = None,
    host_native_api: str = "1.0.0",
    platform: str | None = None,
) -> RegistryVersion | None:
    """Select one compatible version from the Registry index."""

    validate_semver(lumina_version)
    validate_semver(workshop_api_version)
    if requested_version is not None:
        validate_semver(requested_version)

    module = next(
        (candidate for candidate in index.modules if candidate.module_id == module_id),
        None,
    )
    if module is None:
        return None
    for version in reversed(module.versions):
        if requested_version is not None and version.version != requested_version:
            continue
        if requested_version is None and version.state != "active":
            continue
        if _is_compatible(
            version,
            lumina_version=lumina_version,
            workshop_api_version=workshop_api_version,
            host_native_api=host_native_api,
            platform=platform,
        ):
            return version
    return None
