"""Installable Creative Workshop host routes.
可安装式创意工坊宿主接口。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import os
import re
import threading
import time
from pathlib import Path
from typing import Annotated, NoReturn
from urllib.parse import quote
from uuid import UUID

import httpx
from fastapi import APIRouter, File, Header, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import ValidationError

from api.file_bridge import UploadTooLargeError, upload_to_tempfile
from api.schemas.workshop import (
    GithubInstallRequest,
    InstalledWorkshopModuleResponse,
    InstalledWorkshopVersionResponse,
    LocalizedTextResponse,
    ModuleActivateRequest,
    ModuleEnabledRequest,
    ModuleUninstallRequest,
    RegistryInstallRequest,
    WorkshopBackendCapabilityResponse,
    WorkshopBackendSummaryResponse,
    WorkshopBackendVariantSummary,
    WorkshopCatalogModuleResponse,
    WorkshopCatalogResponse,
    WorkshopCatalogVersionResponse,
    WorkshopModuleDetailsResponse,
    WorkshopModuleMutationResponse,
    WorkshopModulesResponse,
    WorkshopPermissionResponse,
    WorkshopRevocationResponse,
    WorkshopUninstallReportResponse,
)
from api.structured_logging import get_logger
from api.routers.workshop_backend import raise_backend_error
from api.workshop_install_progress import TrackArchiveInstall, get_archive_progress
from api.workshop_runtime_service import (
    create_workshop_installer,
    existing_workshop_backend_runtime,
    get_workshop_backend_runtime,
)
from api.workshop_seed import restore_official_workshop_seed
from config import get_asset_path, get_workshop_data_dir
from core.single_stage import measurement_store
from core.workshop.policy import evaluate_workshop_version_policy
from core.workshop.serial_hello import DEVICE_MODEL_PATTERN, PLUGIN_ID_HINT_PATTERN
from core.workshop.v3_models import (
    HOST_NATIVE_API_VERSION,
    WORKSHOP_V3_MANIFEST_VERSION,
    RegistryV3Module,
    RegistryV3Version,
    WorkshopManifestV3,
    check_v3_capabilities_supported,
)
from core.workshop.v3_registry import (
    InstalledV3Snapshot,
    V3RegistryLoadResult,
    WorkshopV3RegistryStore,
    match_hardware_candidates,
    merge_index_with_revocations,
)
from core.workshop import (
    InstalledModuleState,
    RegistryClient,
    WorkshopInstallError,
    WorkshopInstaller,
    WorkshopPackageError,
    WorkshopRegistryError,
    WorkshopReleaseError,
    download_registry_package,
    is_browser_trusted_workshop_module,
    load_registry_keys,
    resolve_github_release_package,
)
from core.workshop.constants import (
    MAX_GALLERY_FILES,
    MAX_MANIFEST_BYTES,
    MAX_PACKAGE_BYTES,
    MAX_TEXT_DOCUMENT_BYTES,
    WORKSHOP_API_VERSION,
)
from core.workshop.errors import WorkshopBackendError
from core.workshop.install_progress import ArchiveInstallProgress, ArchiveInstallTracker
from core.workshop.models import (
    RegistryIndex,
    RegistryModule,
    RegistryRefreshResult,
    RegistryVersion,
    WorkshopManifestV2,
    compare_semver,
    parse_workshop_manifest,
    parse_workshop_manifest_json,
    semver_sort_key,
)
from core.workshop.registry_client import select_install_candidate


router = APIRouter(prefix="/api/workshop/v1", tags=["Creative Workshop"])
log = get_logger(__name__)

LUMINA_VERSION = "2.0.1"
_CATALOG_UNAVAILABLE = "Unable to load the Workshop catalog. Check your network and try again."
_REGISTRY_DOWNLOAD_UNAVAILABLE = "The plugin package is temporarily unavailable. Check your network and try again."
_REGISTRY_DOWNLOAD_TIMED_OUT = "The connection timed out. Check your network and try again."
_PUBLIC_ASSET_EXTENSIONS = frozenset(
    {".png", ".jpg", ".jpeg", ".webp"}
)
_RUNTIME_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src data: blob:; "
    "font-src data:; "
    "media-src data: blob:; "
    "worker-src data: blob:; "
    "connect-src 'none'; "
    "object-src 'none'; "
    "frame-src 'none'; "
    "base-uri 'none'; "
    "form-action 'none'"
)
_RUNTIME_HEADERS = {
    "Content-Security-Policy": _RUNTIME_CSP,
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": (
        "camera=(), microphone=(), geolocation=(), payment=(), "
        "usb=(), serial=(), bluetooth=(), "
        "clipboard-read=(), clipboard-write=()"
    ),
}
_PUBLIC_ASSET_HEADERS = {
    "Cache-Control": "public, max-age=31536000, immutable",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def get_workshop_installer() -> WorkshopInstaller:
    """Build a filesystem-scoped Workshop installer.

    创建限定在创意工坊数据目录内的安装器；其钩子会绑定后端包身份，并保留仍被
    后端任务使用的版本。
    """

    return create_workshop_installer(get_workshop_data_dir())


def get_workshop_registry_client() -> RegistryClient:
    """Build the signed Registry client from app-owned trust roots.

    使用应用内置的信任根创建签名 Registry 客户端。
    """

    data_dir = Path(get_workshop_data_dir())
    return RegistryClient(
        keys=load_registry_keys(
            get_asset_path("workshop-registry/keys.json")
        ),
        cache_dir=data_dir / "cache",
        snapshot_path=get_asset_path(
            "workshop-registry/registry-v1.json"
        ),
    )


def _raise_workshop_http_error(
    *,
    event: str,
    exc: Exception,
    status_code: int,
    detail: str | dict[str, object],
    module_id: str | None = None,
    version: str | None = None,
    log_error_message: str | None = None,
) -> NoReturn:
    log.warning(
        "Creative Workshop request failed",
        extra={
            "event": event,
            "status_code": status_code,
            "error_type": type(exc).__name__,
            "error_message": log_error_message or str(exc),
            "module_id": module_id,
            "version": version,
        },
    )
    raise HTTPException(status_code=status_code, detail=detail) from exc


def _install_error_status(exc: WorkshopInstallError) -> int:
    message = str(exc).casefold()
    if (
        "not installed" in message
        or "is not installed" in message
        or "module is not installed" in message
    ):
        return 404
    if (
        "already installed" in message
        or "cannot change" in message
        or "no rollback version" in message
    ):
        return 409
    return 422


def _module_version_for_assets(
    state: InstalledModuleState,
) -> str | None:
    if state.active_version is not None:
        return state.active_version
    if state.candidate_version is not None:
        return state.candidate_version
    if state.previous_version is not None:
        return state.previous_version
    if state.versions:
        return state.versions[-1]
    return None


def _read_bounded_utf8(
    root: Path,
    relative_path: str,
    *,
    maximum_bytes: int,
) -> str:
    """Read one expected regular UTF-8 file without following symlinks."""

    if maximum_bytes < 1:
        raise ValueError("maximum_bytes must be positive")
    if root.is_symlink() or not root.is_dir():
        raise OSError("Workshop version root is unavailable")
    path = root / relative_path
    current = root
    for part in Path(relative_path).parts:
        if part in {"", ".", ".."}:
            raise OSError("Workshop document path is invalid")
        current = current / part
        if current.is_symlink():
            raise OSError("Workshop document cannot be a symlink")
    if not path.is_file():
        raise OSError("Workshop document is unavailable")
    stat = path.stat()
    if stat.st_size > maximum_bytes:
        raise OSError("Workshop document exceeds its size limit")
    content = path.read_bytes()
    if len(content) > maximum_bytes:
        raise OSError("Workshop document exceeds its size limit")
    return content.decode("utf-8")


def _installed_version_response(
    installer: WorkshopInstaller,
    state: InstalledModuleState,
    version: str,
) -> InstalledWorkshopVersionResponse | None:
    root = installer.version_path(state.module_id, version)
    try:
        manifest_text = _read_bounded_utf8(
            root,
            "manifest.json",
            maximum_bytes=MAX_MANIFEST_BYTES,
        )
        manifest = parse_workshop_manifest_json(manifest_text)
        if manifest.id != state.module_id or manifest.version != version:
            raise ValueError("installed manifest identity mismatch")
    except (OSError, UnicodeError, ValueError, ValidationError) as exc:
        log.warning(
            "Installed Workshop manifest could not be read",
            extra={
                "event": "workshop_module_manifest_read_failed",
                "error_type": type(exc).__name__,
                "error_message": str(exc),
                "module_id": state.module_id,
                "version": version,
            },
        )
        return None

    module_id = quote(state.module_id, safe="")
    encoded_version = quote(version, safe="")
    version_base = (
        f"/api/workshop/v1/modules/{module_id}/{encoded_version}"
    )
    asset_base_url = f"{version_base}/assets"
    backend = None
    if isinstance(manifest, WorkshopManifestV2):
        declaration = manifest.backend
        backend = WorkshopBackendSummaryResponse(
            python=declaration.python,
            platforms=declaration.platforms,
            capabilities=tuple(
                WorkshopBackendCapabilityResponse(
                    name=item.name, reason=item.reason,
                    reason_i18n=_localized_response(item.reason_i18n) if item.reason_i18n else None,
                )
                for item in declaration.capabilities
            ),
            model_count=len(declaration.models),
            variants=tuple(
                WorkshopBackendVariantSummary(
                    id=variant.id,
                    name=_localized_response(variant.name),
                    description=_localized_response(variant.description),
                    platforms=variant.platforms,
                )
                for variant in declaration.variants
            ),
        )
    return InstalledWorkshopVersionResponse(
        manifest_version=manifest.manifest_version,
        backend=backend,
        version=version,
        name=_localized_response(manifest.name),
        description=_localized_response(manifest.description),
        publisher=manifest.publisher,
        workshop_api_min=manifest.workshop_api.minimum,
        workshop_api_max_exclusive=(
            manifest.workshop_api.max_exclusive
        ),
        lumina_version_min=manifest.lumina_version.minimum,
        permissions=tuple(
            WorkshopPermissionResponse(
                name=permission.name,
                reason=permission.reason,
                reason_i18n=_localized_response(permission.reason_i18n) if permission.reason_i18n else None,
            )
            for permission in manifest.permissions
        ),
        runtime_url=f"{version_base}/runtime",
        details_url=f"{version_base}/details",
        icon_url=f"{asset_base_url}/icon.png",
        asset_base_url=asset_base_url,
        project_snapshot_protocol=manifest.project_snapshots.protocol if manifest.project_snapshots else None,
        project_snapshot_schemas=manifest.project_snapshots.schemas if manifest.project_snapshots else (),
        integrity_verified=installer.verify_version_integrity(
            state.module_id,
            version,
        ),
    )


def _state_response(
    state: InstalledModuleState,
    installer: WorkshopInstaller | None = None,
) -> InstalledWorkshopModuleResponse:
    installer = installer or get_workshop_installer()
    module_id = quote(state.module_id, safe="")
    asset_version = _module_version_for_assets(state)
    asset_base_url = None
    icon_url = None
    if asset_version is not None:
        encoded_version = quote(asset_version, safe="")
        asset_base_url = (
            f"/api/workshop/v1/modules/{module_id}/"
            f"{encoded_version}/assets"
        )
        icon_url = f"{asset_base_url}/icon.png"

    runtime_url = None
    if state.enabled and state.active_version is not None:
        runtime_url = (
            f"/api/workshop/v1/modules/{module_id}/"
            f"{quote(state.active_version, safe='')}/runtime"
        )
    version_details = tuple(
        detail
        for version in state.versions
        if (
            detail := _installed_version_response(
                installer,
                state,
                version,
            )
        )
        is not None
    )
    integrity_by_version = {
        detail.version: detail.integrity_verified
        for detail in version_details
    }
    target_version = state.active_version or state.candidate_version
    if target_version is None:
        integrity_verified = False
    elif target_version in integrity_by_version:
        integrity_verified = integrity_by_version[target_version]
    else:
        integrity_verified = installer.verify_version_integrity(
            state.module_id,
            target_version,
        )
    return InstalledWorkshopModuleResponse(
        module_id=state.module_id,
        source=state.source,
        source_repository=state.source_repository,
        official=state.official,
        enabled=state.enabled,
        active_version=state.active_version,
        previous_version=state.previous_version,
        candidate_version=state.candidate_version,
        versions=state.versions,
        official_uninstalled=state.official_uninstalled,
        consecutive_start_failures=state.consecutive_start_failures,
        runtime_url=runtime_url,
        icon_url=icon_url,
        asset_base_url=asset_base_url,
        integrity_verified=integrity_verified,
        version_details=version_details,
    )


def _localized_response(value: object) -> LocalizedTextResponse:
    return LocalizedTextResponse(
        zh_cn=str(getattr(value, "zh_cn")),
        en_us=str(getattr(value, "en_us")),
    )


def _catalog_module_response(
    module: RegistryModule,
) -> WorkshopCatalogModuleResponse:
    versions: list[WorkshopCatalogVersionResponse] = []
    for version in module.versions:
        revocation = None
        if version.revocation is not None:
            revocation = WorkshopRevocationResponse(
                reason_code=version.revocation.reason_code,
                severity=version.revocation.severity,
                message=_localized_response(
                    version.revocation.message
                ),
            )
        versions.append(
            WorkshopCatalogVersionResponse(
                version=version.version,
                workshop_api_min=version.workshop_api.minimum,
                state=version.state,
                permissions=tuple(
                    WorkshopPermissionResponse(
                        name=permission.name,
                        reason=permission.reason,
                    )
                    for permission in version.permissions
                ),
                revocation=revocation,
            )
        )
    return WorkshopCatalogModuleResponse(
        module_id=module.module_id,
        repository=module.repository,
        official=module.official,
        publisher=module.publisher,
        name=_localized_response(module.name),
        description=_localized_response(module.description),
        versions=tuple(versions),
    )


def _catalog_response(
    result: RegistryRefreshResult,
) -> WorkshopCatalogResponse:
    return WorkshopCatalogResponse(
        source=result.source,
        verified=result.verified,
        generated_at=result.index.generated_at,
        modules=tuple(
            _catalog_module_response(module)
            for module in result.index.modules
        ),
    )


def _find_registry_module(
    index: RegistryIndex,
    module_id: str,
) -> RegistryModule | None:
    return next(
        (
            module
            for module in index.modules
            if module.module_id == module_id
        ),
        None,
    )


def _remove_temporary_package(path: str | Path | None) -> None:
    if path is None:
        return
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as exc:
        log.warning(
            "Temporary Workshop package cleanup failed",
            extra={
                "event": "workshop_temp_package_cleanup_failed",
                "error_type": type(exc).__name__,
                "error_message": str(exc),
                "path": "<temporary-workshop-package>",
            },
        )


@router.get("/catalog", response_model=WorkshopCatalogResponse)
def workshop_catalog() -> WorkshopCatalogResponse:
    """Return public metadata from a trusted Registry source.

    返回可信 Registry 中的公开模块元数据。
    """

    try:
        result = get_workshop_registry_client().refresh()
    except (WorkshopRegistryError, OSError) as exc:
        _raise_workshop_http_error(
            event="workshop_catalog_refresh_failed",
            exc=exc,
            status_code=503,
            detail=_CATALOG_UNAVAILABLE,
        )
    log.info(
        "Creative Workshop catalog refreshed",
        extra={
            "event": "workshop_catalog_refresh_done",
            "catalog_source": result.source,
            "verified": result.verified,
            "module_count": len(result.index.modules),
        },
    )
    return _catalog_response(result)


@router.get("/modules", response_model=WorkshopModulesResponse)
def workshop_modules() -> WorkshopModulesResponse:
    """Return installed module state without private filesystem paths.

    返回不含私有文件系统路径的已安装模块状态。
    """

    try:
        installer = get_workshop_installer()
        return WorkshopModulesResponse(
            modules=tuple(
                _state_response(state, installer)
                for state in installer.list()
            )
        )
    except OSError as exc:
        _raise_workshop_http_error(
            event="workshop_modules_list_failed",
            exc=exc,
            status_code=503,
            # A dict detail keeps this storage guidance; a string detail would be
            # replaced by the generic mapping for the wrapped OSError.
            detail={
                "code": "workshop-storage-unavailable",
                "stage": "workshop",
                "message": (
                    "Creative Workshop storage is unavailable. "
                    "Check the app data folder permissions and available disk space, then retry."
                ),
                "recoverable": True,
            },
        )


@router.post(
    "/install/local",
    response_model=WorkshopModuleMutationResponse,
)
async def workshop_install_local(
    archive: Annotated[UploadFile, File()],
    progress: TrackArchiveInstall = None,
) -> WorkshopModuleMutationResponse:
    """Install a validated local package as an inactive candidate.

    将本地安装包校验后安装为未激活候选版本。
    """

    filename = archive.filename or ""
    if not filename.lower().endswith(".lumina-workshop"):
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=WorkshopPackageError(
                "local package must use .lumina-workshop"
            ),
            status_code=422,
            detail="Select a .lumina-workshop package.",
        )
    archive_path: str | None = None
    try:
        archive_path = await upload_to_tempfile(
            archive,
            suffix=".lumina-workshop",
            max_bytes=MAX_PACKAGE_BYTES,
        )
        if progress is not None:
            progress.stage("installing")
        state = await run_in_threadpool(
            get_workshop_installer().install_candidate,
            archive_path,
            source="local",
            source_repository="local",
            official=False,
        )
    except UploadTooLargeError as exc:
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=413,
            detail="The Creative Workshop package is too large.",
        )
    except WorkshopPackageError as exc:
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=422,
            detail="The Creative Workshop package is invalid.",
        )
    except WorkshopInstallError as exc:
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=_install_error_status(exc),
            detail=str(exc),
        )
    except OSError as exc:
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=503,
            detail="Creative Workshop storage is unavailable.",
        )
    finally:
        _remove_temporary_package(archive_path)
    log.info(
        "Creative Workshop module installed",
        extra={
            "event": "workshop_module_install_done",
            "module_id": state.module_id,
            "version": state.candidate_version,
            "install_source": "local",
            "official": False,
        },
    )
    return WorkshopModuleMutationResponse(module=_state_response(state))


_REGISTRY_DOWNLOAD_MAX_ATTEMPTS = 2
_REGISTRY_DOWNLOAD_RETRY_DELAY_SECONDS = 0.25


@router.get("/install/progress/{progress_id}")
def workshop_archive_install_progress(progress_id: UUID, response: Response) -> ArchiveInstallProgress | None:
    response.headers["Cache-Control"] = "no-store"
    return get_archive_progress(progress_id)


def _download_registry_package_with_retry(
    candidate: RegistryVersion,
    *,
    module_id: str,
    progress: ArchiveInstallTracker | None = None,
) -> Path:
    """Retry one idempotent download after a timeout or remote disconnect."""

    for attempt in range(1, _REGISTRY_DOWNLOAD_MAX_ATTEMPTS + 1):
        try:
            if progress is not None:
                return download_registry_package(candidate, progress=progress)
            return download_registry_package(candidate)
        except (
            httpx.ConnectTimeout,
            httpx.ReadTimeout,
            httpx.ReadError,
            httpx.RemoteProtocolError,
        ) as exc:
            if attempt >= _REGISTRY_DOWNLOAD_MAX_ATTEMPTS:
                raise
            log.warning(
                "Creative Workshop Registry download interrupted; retrying",
                extra={
                    "event": "workshop_registry_download_retry",
                    "error_type": type(exc).__name__,
                    "error_message": "Registry package download interrupted",
                    "module_id": module_id,
                    "version": candidate.version,
                    "attempt": attempt,
                    "max_attempts": _REGISTRY_DOWNLOAD_MAX_ATTEMPTS,
                    "delay_ms": int(
                        _REGISTRY_DOWNLOAD_RETRY_DELAY_SECONDS * 1000
                    ),
                },
            )
            time.sleep(_REGISTRY_DOWNLOAD_RETRY_DELAY_SECONDS)

    raise RuntimeError("Registry download retry loop exhausted")


def _select_v3_install_candidate(
    v3_mod: RegistryV3Module,
    *,
    ledger_is_revoked: object,
    requested_version: str | None = None,
) -> RegistryV3Version | None:
    def _eligible(ver: RegistryV3Version) -> bool:
        if callable(ledger_is_revoked) and ledger_is_revoked(v3_mod.module_id, ver.version) is not None:
            return False
        if not ver.native_api.supports(HOST_NATIVE_API_VERSION):
            return False
        if compare_semver(LUMINA_VERSION, ver.lumina_version.minimum) < 0:
            return False
        if check_v3_capabilities_supported(ver.required_capabilities):
            return False
        decision = evaluate_workshop_version_policy(
            state=ver.state,
            revocation_reason_code=(ver.revocation.reason_code if ver.revocation else None),
            revocation_severity=(ver.revocation.severity if ver.revocation else None),
            operation="new_install",
            installed_intact=True,
        )
        return decision.allowed

    if requested_version is not None:
        exact = next((v for v in v3_mod.versions if v.version == requested_version), None)
        if exact is None or not _eligible(exact):
            return None
        return exact

    eligible = [v for v in v3_mod.versions if _eligible(v)]
    if not eligible:
        return None
    return max(eligible, key=lambda v: semver_sort_key(v.version))


@router.post(
    "/install/registry",
    response_model=WorkshopModuleMutationResponse,
)
def workshop_install_registry(
    payload: RegistryInstallRequest,
    progress: TrackArchiveInstall = None,
) -> WorkshopModuleMutationResponse:
    """Install one exact candidate selected from a trusted Registry (v3 verified index or v1 fallback).

    安装从可信 Registry 中选出的精确候选版本。
    """

    archive_path: Path | None = None
    try:
        v3_store = _get_v3_registry_store()
        v3_cached = _load_or_bootstrap_v3_catalog(v3_store)
        v3_module = (
            next((m for m in v3_cached.index.modules if m.module_id == payload.module_id), None)
            if v3_cached is not None
            else None
        )
        if v3_module is not None:
            v3_candidate = _select_v3_install_candidate(
                v3_module,
                ledger_is_revoked=v3_store.ledger.is_revoked,
                requested_version=payload.version,
            )
            if v3_candidate is None:
                raise WorkshopInstallError(
                    "No compatible unrevoked Workshop v3 version is available"
                )
            archive_path = _download_registry_package_with_retry(
                v3_candidate,  # type: ignore[arg-type]
                module_id=payload.module_id,
                progress=progress,
            )
            if progress is not None:
                progress.stage("installing")
            state = get_workshop_installer().install_candidate(
                archive_path,
                source="registry",
                source_repository=v3_module.repository,
                official=v3_module.official,
            )
        else:
            result = get_workshop_registry_client().refresh()
            module = _find_registry_module(
                result.index,
                payload.module_id,
            )
            if module is None:
                raise WorkshopInstallError(
                    "Workshop module is not present in the Registry"
                )
            candidate = select_install_candidate(
                result.index,
                payload.module_id,
                lumina_version=LUMINA_VERSION,
                workshop_api_version=WORKSHOP_API_VERSION,
                requested_version=payload.version,
            )
            if candidate is None:
                raise WorkshopInstallError(
                    "No compatible installable Workshop version is available"
                )
            archive_path = _download_registry_package_with_retry(
                candidate,
                module_id=payload.module_id,
                progress=progress,
            )
            if progress is not None:
                progress.stage("installing")
            state = get_workshop_installer().install_candidate(
                archive_path,
                source="registry",
                source_repository=module.repository,
                official=module.official,
            )
    except WorkshopRegistryError as exc:
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=503,
            detail={"code": "registry-catalog-unavailable", "message": _CATALOG_UNAVAILABLE},
            module_id=payload.module_id,
            version=payload.version,
        )
    except WorkshopReleaseError as exc:
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=502,
            detail={"code": "registry-download-failed", "message": _REGISTRY_DOWNLOAD_UNAVAILABLE},
            module_id=payload.module_id,
            version=payload.version,
        )
    except WorkshopPackageError as exc:
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=502,
            detail="The Registry package is invalid.",
            module_id=payload.module_id,
            version=payload.version,
        )
    except WorkshopInstallError as exc:
        status_code = (
            404
            if "not present" in str(exc).casefold()
            else _install_error_status(exc)
        )
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=status_code,
            detail=str(exc),
            module_id=payload.module_id,
            version=payload.version,
        )
    except (
        httpx.TimeoutException,
        httpx.NetworkError,
        httpx.RemoteProtocolError,
        httpx.ProxyError,
    ) as exc:
        timed_out = isinstance(exc, httpx.TimeoutException)
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=504 if timed_out else 502,
            detail={
                "code": "registry-download-network-error",
                "message": _REGISTRY_DOWNLOAD_TIMED_OUT if timed_out else _REGISTRY_DOWNLOAD_UNAVAILABLE,
            },
            module_id=payload.module_id,
            version=payload.version,
            log_error_message=(
                "Registry package download timed out"
                if timed_out
                else "Registry package download interrupted"
            ),
        )
    except (httpx.HTTPError, OSError) as exc:
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=502,
            detail={"code": "registry-download-failed", "message": _REGISTRY_DOWNLOAD_UNAVAILABLE},
            module_id=payload.module_id,
            version=payload.version,
        )
    finally:
        _remove_temporary_package(archive_path)
    log.info(
        "Creative Workshop module installed",
        extra={
            "event": "workshop_module_install_done",
            "module_id": state.module_id,
            "version": state.candidate_version,
            "install_source": "registry",
            "official": state.official,
        },
    )
    return WorkshopModuleMutationResponse(module=_state_response(state))


@router.post(
    "/install/github",
    response_model=WorkshopModuleMutationResponse,
)
def workshop_install_github(
    payload: GithubInstallRequest,
    progress: TrackArchiveInstall = None,
) -> WorkshopModuleMutationResponse:
    """Install a standard package from one exact GitHub Release.

    从精确指定的 GitHub Release 安装标准模块包。
    """

    archive_path: Path | None = None
    try:
        if progress is not None:
            archive_path = resolve_github_release_package(payload.repository_url, payload.version, progress=progress)
            progress.stage("installing")
        else:
            archive_path = resolve_github_release_package(payload.repository_url, payload.version)
        state = get_workshop_installer().install_candidate(
            archive_path,
            source="github",
            source_repository=payload.repository_url,
            official=False,
        )
    except WorkshopReleaseError as exc:
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=502,
            detail="The GitHub Release could not be downloaded safely.",
            version=payload.version,
        )
    except WorkshopPackageError as exc:
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=502,
            detail="The GitHub Release package is invalid.",
            version=payload.version,
        )
    except WorkshopInstallError as exc:
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=_install_error_status(exc),
            detail=str(exc),
            version=payload.version,
        )
    except (httpx.HTTPError, OSError) as exc:
        _raise_workshop_http_error(
            event="workshop_module_install_failed",
            exc=exc,
            status_code=502,
            detail="The GitHub Release could not be downloaded.",
            version=payload.version,
        )
    finally:
        _remove_temporary_package(archive_path)
    log.info(
        "Creative Workshop module installed",
        extra={
            "event": "workshop_module_install_done",
            "module_id": state.module_id,
            "version": state.candidate_version,
            "install_source": "github",
            "official": False,
        },
    )
    return WorkshopModuleMutationResponse(module=_state_response(state))


def _run_install_mutation(
    *,
    event: str,
    module_id: str,
    version: str | None,
    operation: object,
) -> InstalledModuleState:
    try:
        if not callable(operation):
            raise TypeError("Workshop mutation is not callable")
        state = operation()
    except WorkshopInstallError as exc:
        _raise_workshop_http_error(
            event=event,
            exc=exc,
            status_code=_install_error_status(exc),
            detail=str(exc),
            module_id=module_id,
            version=version,
        )
    except OSError as exc:
        _raise_workshop_http_error(
            event=event,
            exc=exc,
            status_code=503,
            detail="Creative Workshop storage is unavailable.",
            module_id=module_id,
            version=version,
        )
    if not isinstance(state, InstalledModuleState):
        raise RuntimeError("Workshop mutation returned invalid state")
    return state


@router.post(
    "/modules/{module_id}/activate",
    response_model=WorkshopModuleMutationResponse,
)
def workshop_activate_module(
    module_id: str,
    payload: ModuleActivateRequest,
) -> WorkshopModuleMutationResponse:
    installer = get_workshop_installer()
    if _version_declares_backend(installer, module_id, payload.version):
        try:
            # A backend version becomes active only after its preparation
            # transaction (environment, models, self-check) succeeded.
            get_workshop_backend_runtime(installer.data_dir).require_activatable(
                module_id,
                payload.version,
            )
        except WorkshopBackendError as exc:
            raise_backend_error(
                exc,
                event="workshop_module_activate_failed",
                module_id=module_id,
                version=payload.version,
            )
    state = _run_install_mutation(
        event="workshop_module_activate_failed",
        module_id=module_id,
        version=payload.version,
        operation=lambda: installer.activate(module_id, payload.version),
    )
    log.info(
        "Creative Workshop module activated",
        extra={
            "event": "workshop_module_activate_done",
            "module_id": module_id,
            "version": payload.version,
        },
    )
    return WorkshopModuleMutationResponse(module=_state_response(state))


@router.post(
    "/modules/{module_id}/rollback",
    response_model=WorkshopModuleMutationResponse,
)
def workshop_rollback_module(
    module_id: str,
) -> WorkshopModuleMutationResponse:
    installer = get_workshop_installer()
    existing = installer.get(module_id)
    if existing is not None and existing.previous_version is not None:
        target_version = existing.previous_version
        target_root = installer.version_path(module_id, target_version)
        is_v3_target = _load_installed_v3_manifest(target_root) is not None
        if is_v3_target:
            _verify_v3_runtime_status(
                existing,
                module_id=module_id,
                version=target_version,
                installer=installer,
                operation="rollback_reinstall",
            )
        else:
            _verify_registry_runtime_status(
                existing,
                module_id=module_id,
                version=target_version,
                installer=installer,
                operation="rollback_reinstall",
            )
    state = _run_install_mutation(
        event="workshop_module_rollback_failed",
        module_id=module_id,
        version=None,
        operation=lambda: installer.rollback(module_id),
    )
    log.info(
        "Creative Workshop module rolled back",
        extra={
            "event": "workshop_module_rollback_done",
            "module_id": module_id,
            "version": state.active_version,
        },
    )
    return WorkshopModuleMutationResponse(module=_state_response(state))


@router.patch(
    "/modules/{module_id}/enabled",
    response_model=WorkshopModuleMutationResponse,
)
def workshop_set_module_enabled(
    module_id: str,
    payload: ModuleEnabledRequest,
) -> WorkshopModuleMutationResponse:
    installer = get_workshop_installer()
    state = _run_install_mutation(
        event="workshop_module_enabled_failed",
        module_id=module_id,
        version=None,
        operation=lambda: installer.set_enabled(
            module_id,
            payload.enabled,
        ),
    )
    if not state.enabled:
        runtime = existing_workshop_backend_runtime(installer.data_dir)
        if runtime is not None:
            # Disabling stops this module's tasks and process tree only.
            runtime.module_disabled(module_id)
    log.info(
        "Creative Workshop module enabled state changed",
        extra={
            "event": "workshop_module_enabled_done",
            "module_id": module_id,
            "version": state.active_version,
            "enabled": state.enabled,
        },
    )
    return WorkshopModuleMutationResponse(module=_state_response(state))


@router.delete(
    "/modules/{module_id}",
    response_model=WorkshopModuleMutationResponse,
)
def workshop_uninstall_module(
    module_id: str,
    payload: ModuleUninstallRequest,
) -> WorkshopModuleMutationResponse:
    installer = get_workshop_installer()
    report: WorkshopUninstallReportResponse | None = None
    try:
        if _uses_backend_runtime(installer, module_id):
            # Stop tasks and processes, remove code, release references,
            # reclaim unused programs, then report what happened.
            state, runtime_report = get_workshop_backend_runtime(
                installer.data_dir
            ).uninstall_module(
                module_id,
                delete_projects=payload.delete_projects,
                delete_task_data=payload.delete_task_data,
                retain_models=payload.retain_models,
            )
            report = WorkshopUninstallReportResponse(**runtime_report.as_json())
        else:
            state = installer.uninstall(
                module_id,
                delete_projects=payload.delete_projects,
            )
    except WorkshopInstallError as exc:
        _raise_workshop_http_error(
            event="workshop_module_uninstall_failed",
            exc=exc,
            status_code=_install_error_status(exc),
            detail=str(exc),
            module_id=module_id,
        )
    except WorkshopBackendError as exc:
        raise_backend_error(
            exc,
            event="workshop_module_uninstall_failed",
            module_id=module_id,
        )
    except OSError as exc:
        _raise_workshop_http_error(
            event="workshop_module_uninstall_failed",
            exc=exc,
            status_code=503,
            detail="Creative Workshop storage is unavailable.",
            module_id=module_id,
        )
    log.info(
        "Creative Workshop module uninstalled",
        extra={
            "event": "workshop_module_uninstall_done",
            "module_id": module_id,
            "delete_projects": payload.delete_projects,
            "delete_task_data": payload.delete_task_data,
            "retain_models": payload.retain_models,
            "tombstone_retained": state is not None,
        },
    )
    return WorkshopModuleMutationResponse(
        module=(
            _state_response(state, installer)
            if state is not None
            else None
        ),
        uninstall_report=report,
    )


def _version_declares_backend(
    installer: WorkshopInstaller,
    module_id: str,
    version: str,
) -> bool:
    try:
        root = installer.version_path(module_id, version)
        manifest = parse_workshop_manifest_json(
            _read_bounded_utf8(
                root,
                "manifest.json",
                maximum_bytes=MAX_MANIFEST_BYTES,
            )
        )
    except (WorkshopInstallError, OSError, UnicodeError, ValueError):
        return False
    return isinstance(manifest, WorkshopManifestV2)


def _uses_backend_runtime(
    installer: WorkshopInstaller,
    module_id: str,
) -> bool:
    """Whether uninstall must release backend runtime resources."""

    if existing_workshop_backend_runtime(installer.data_dir) is not None:
        return True
    if (installer.data_dir / "runtime").is_dir():
        return True
    state = installer.get(module_id)
    return state is not None and any(
        _version_declares_backend(installer, module_id, version)
        for version in state.versions
    )


@router.post(
    "/modules/{module_id}/restore-seed",
    response_model=WorkshopModuleMutationResponse,
)
def workshop_restore_official_seed(
    module_id: str,
) -> WorkshopModuleMutationResponse:
    """Restore a user-uninstalled official module from bundled bytes.

    使用应用内置且已校验的安装包恢复被用户卸载的官方模块。
    """

    installer = get_workshop_installer()
    try:
        result = restore_official_workshop_seed(
            module_id,
            installer=installer,
        )
    except FileNotFoundError as exc:
        _raise_workshop_http_error(
            event="workshop_module_seed_restore_failed",
            exc=exc,
            status_code=503,
            detail="The bundled official Workshop module is unavailable.",
            module_id=module_id,
            log_error_message=(
                "bundled official Workshop seed is not configured"
            ),
        )
    except (WorkshopPackageError, ValueError) as exc:
        _raise_workshop_http_error(
            event="workshop_module_seed_restore_failed",
            exc=exc,
            status_code=503,
            detail="The bundled official Workshop module failed validation.",
            module_id=module_id,
            log_error_message=(
                "bundled official Workshop seed failed validation"
            ),
        )
    except WorkshopInstallError as exc:
        _raise_workshop_http_error(
            event="workshop_module_seed_restore_failed",
            exc=exc,
            status_code=409,
            detail=str(exc),
            module_id=module_id,
        )
    except OSError as exc:
        _raise_workshop_http_error(
            event="workshop_module_seed_restore_failed",
            exc=exc,
            status_code=503,
            detail="Creative Workshop storage is unavailable.",
            module_id=module_id,
            log_error_message=(
                "Workshop seed restore storage transaction failed"
            ),
        )

    state = result.state
    if state is None:
        raise RuntimeError("Workshop seed restore returned invalid state")
    log.info(
        "Creative Workshop official seed restored",
        extra={
            "event": "workshop_module_seed_restore_done",
            "module_id": result.module_id,
            "version": result.version,
            "install_source": "seed",
            "official": True,
        },
    )
    return WorkshopModuleMutationResponse(
        module=_state_response(state, installer)
    )


def _require_runtime_state(
    installer: WorkshopInstaller,
    module_id: str,
    version: str,
    *,
    require_enabled: bool = True,
) -> InstalledModuleState:
    try:
        state = installer.get(module_id)
        version_path = installer.version_path(module_id, version)
    except WorkshopInstallError as exc:
        _raise_workshop_http_error(
            event="workshop_module_runtime_failed",
            exc=exc,
            status_code=422,
            detail="The Workshop module identity is invalid.",
            module_id=module_id,
            version=version,
        )
    if (
        state is None
        or version not in state.versions
        or not version_path.is_dir()
    ):
        _raise_workshop_http_error(
            event="workshop_module_runtime_failed",
            exc=WorkshopInstallError(
                "Workshop module version is not installed"
            ),
            status_code=404,
            detail="The Workshop module version is not installed.",
            module_id=module_id,
            version=version,
        )
    if require_enabled and not state.enabled:
        _raise_workshop_http_error(
            event="workshop_module_runtime_failed",
            exc=WorkshopInstallError("Workshop module is disabled"),
            status_code=409,
            detail="The Workshop module is disabled.",
            module_id=module_id,
            version=version,
        )
    return state


def _verify_runtime_token(
    state: InstalledModuleState,
    supplied_token: str | None,
    *,
    module_id: str,
    version: str,
) -> None:
    if is_browser_trusted_workshop_module(
        state.source,
        state.official,
    ):
        return
    expected = os.environ.get(
        "LUMINA_WORKSHOP_DESKTOP_TOKEN",
        "",
    )
    if not expected:
        _raise_workshop_http_error(
            event="workshop_module_runtime_failed",
            exc=WorkshopInstallError(
                "desktop Workshop runtime token is unavailable"
            ),
            status_code=503,
            detail=(
                "Community Workshop modules require the Lumina desktop "
                "sandbox."
            ),
            module_id=module_id,
            version=version,
        )
    if supplied_token is None or not hmac.compare_digest(
        supplied_token,
        expected,
    ):
        _raise_workshop_http_error(
            event="workshop_module_runtime_failed",
            exc=PermissionError("Workshop desktop token mismatch"),
            status_code=403,
            detail="Workshop runtime access was denied.",
            module_id=module_id,
            version=version,
        )


def _find_trusted_local_archive(asset_name: str, module_id: str, version: str) -> Path | None:
    archive_dir_raw = os.getenv("LUMINA_WORKSHOP_TRUSTED_ARCHIVES_DIR", "").strip()
    if not archive_dir_raw:
        return None
    archive_dir = Path(archive_dir_raw)
    if not archive_dir.is_dir():
        return None
    for name in (asset_name, f"{module_id}-{version}.lumina-workshop"):
        candidate = archive_dir / name
        if candidate.is_file() and not candidate.is_symlink():
            return candidate
    return None


def _try_reconcile_legacy_integrity(
    active_installer: WorkshopInstaller,
    state: InstalledModuleState,
    *,
    module_id: str,
    version: str,
    registry_version: RegistryVersion | None,
) -> bool:
    """Reconcile a pre-v3 installed directory against a trusted archive without trusting disk files."""

    if state.source == "registry":
        if registry_version is None:
            return False
        manifest_path = active_installer.version_path(module_id, version) / "manifest.json"
        if not manifest_path.is_file() or manifest_path.is_symlink():
            return False
        try:
            manifest_digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        except OSError:
            return False
        if manifest_digest != registry_version.manifest_sha256:
            return False

        local_archive = _find_trusted_local_archive(
            registry_version.asset_name,
            module_id,
            version,
        )
        if local_archive is not None:
            return active_installer.reconcile_legacy_integrity_from_archive(
                module_id,
                version,
                local_archive,
                expected_package_sha256=registry_version.sha256,
                expected_manifest_sha256=registry_version.manifest_sha256,
            )

        downloaded_path: Path | None = None
        try:
            downloaded_path = download_registry_package(registry_version)
            return active_installer.reconcile_legacy_integrity_from_archive(
                module_id,
                version,
                downloaded_path,
                expected_package_sha256=registry_version.sha256,
                expected_manifest_sha256=registry_version.manifest_sha256,
            )
        except (WorkshopReleaseError, WorkshopPackageError, httpx.HTTPError, OSError):
            return False
        finally:
            if downloaded_path is not None:
                downloaded_path.unlink(missing_ok=True)

    if state.source == "seed":
        try:
            seed_dir = get_asset_path("workshop-seeds")
        except FileNotFoundError:
            return False
        seed_archive = seed_dir / f"{module_id}-{version}.lumina-workshop"
        if seed_archive.is_file() and not seed_archive.is_symlink():
            return active_installer.reconcile_legacy_integrity_from_archive(
                module_id,
                version,
                seed_archive,
            )
    return False


def _verify_registry_runtime_status(
    state: InstalledModuleState,
    *,
    module_id: str,
    version: str,
    installer: WorkshopInstaller | None = None,
    operation: str = "run_existing",
) -> None:
    active_installer = installer or get_workshop_installer()
    registry_result: RegistryRefreshResult | None = None
    registry_version: RegistryVersion | None = None

    if state.source == "registry":
        try:
            registry_result = get_workshop_registry_client().refresh()
            if not registry_result.verified:
                raise WorkshopRegistryError(
                    "Workshop Registry result is not verified"
                )
        except (WorkshopRegistryError, OSError) as exc:
            _raise_workshop_http_error(
                event="workshop_module_runtime_failed",
                exc=exc,
                status_code=503,
                detail="No trusted Creative Workshop catalog is available.",
                module_id=module_id,
                version=version,
            )
        module = _find_registry_module(registry_result.index, module_id)
        registry_version = (
            next(
                (
                    candidate
                    for candidate in module.versions
                    if candidate.version == version
                ),
                None,
            )
            if module is not None
            else None
        )

    if active_installer.get_version_integrity_record(module_id, version) is None:
        _try_reconcile_legacy_integrity(
            active_installer,
            state,
            module_id=module_id,
            version=version,
            registry_version=registry_version,
        )

    installed_intact = active_installer.verify_version_integrity(module_id, version)
    if not installed_intact:
        _raise_workshop_http_error(
            event="workshop_module_runtime_failed",
            exc=WorkshopInstallError(
                "Workshop module files failed integrity verification"
            ),
            status_code=409,
            detail="The Workshop module files failed integrity verification.",
            module_id=module_id,
            version=version,
        )
    if state.source != "registry":
        return
    if registry_version is not None:
        decision = evaluate_workshop_version_policy(
            state=registry_version.state,
            revocation_reason_code=(
                registry_version.revocation.reason_code
                if registry_version.revocation is not None
                else None
            ),
            revocation_severity=(
                registry_version.revocation.severity
                if registry_version.revocation is not None
                else None
            ),
            operation=operation,
            installed_intact=installed_intact,
        )
        if not decision.allowed:
            _raise_workshop_http_error(
                event="workshop_module_runtime_failed",
                exc=WorkshopInstallError(
                    "Workshop module version is blocked"
                ),
                status_code=409,
                detail="The Workshop module version is blocked.",
                module_id=module_id,
                version=version,
            )


@router.post(
    "/modules/{module_id}/runtime-success",
    response_model=WorkshopModuleMutationResponse,
)
def workshop_record_runtime_success(
    module_id: str,
) -> WorkshopModuleMutationResponse:
    """Persist a successful sandbox start for one installed module."""

    installer = get_workshop_installer()
    state = _run_install_mutation(
        event="workshop_module_runtime_health_failed",
        module_id=module_id,
        version=None,
        operation=lambda: installer.record_start_success(module_id),
    )
    log.info(
        "Creative Workshop runtime health changed",
        extra={
            "event": "workshop_module_runtime_health_done",
            "module_id": module_id,
            "version": state.active_version,
            "runtime_outcome": "success",
            "consecutive_start_failures": (
                state.consecutive_start_failures
            ),
        },
    )
    return WorkshopModuleMutationResponse(
        module=_state_response(state, installer)
    )


@router.post(
    "/modules/{module_id}/runtime-failure",
    response_model=WorkshopModuleMutationResponse,
)
def workshop_record_runtime_failure(
    module_id: str,
) -> WorkshopModuleMutationResponse:
    """Persist a failed sandbox start and apply the rollback policy."""

    installer = get_workshop_installer()
    state = _run_install_mutation(
        event="workshop_module_runtime_health_failed",
        module_id=module_id,
        version=None,
        operation=lambda: installer.record_start_failure(module_id),
    )
    log.info(
        "Creative Workshop runtime health changed",
        extra={
            "event": "workshop_module_runtime_health_done",
            "module_id": module_id,
            "version": state.active_version,
            "runtime_outcome": "failure",
            "consecutive_start_failures": (
                state.consecutive_start_failures
            ),
        },
    )
    return WorkshopModuleMutationResponse(
        module=_state_response(state, installer)
    )


@router.get(
    "/modules/{module_id}/{version}/details",
    response_model=WorkshopModuleDetailsResponse,
)
def workshop_module_details(
    module_id: str,
    version: str,
) -> WorkshopModuleDetailsResponse:
    """Return bounded public documentation for an installed version."""

    installer = get_workshop_installer()
    _require_runtime_state(
        installer,
        module_id,
        version,
        require_enabled=False,
    )
    try:
        root = installer.version_path(module_id, version)
        readme_markdown = _read_bounded_utf8(
            root,
            "README.md",
            maximum_bytes=MAX_TEXT_DOCUMENT_BYTES,
        )
        license_text = _read_bounded_utf8(
            root,
            "LICENSE",
            maximum_bytes=MAX_TEXT_DOCUMENT_BYTES,
        )
        gallery_root = root / "assets" / "gallery"
        gallery_assets: list[str] = []
        if gallery_root.is_dir() and not gallery_root.is_symlink():
            for path in sorted(gallery_root.rglob("*")):
                if not path.is_file():
                    continue
                relative = path.relative_to(root / "assets").as_posix()
                if (
                    _resolve_public_asset(
                        installer,
                        module_id,
                        version,
                        relative,
                    )
                    is None
                ):
                    continue
                gallery_assets.append(relative)
                if len(gallery_assets) > MAX_GALLERY_FILES:
                    raise OSError(
                        "Workshop gallery exceeds its file limit"
                    )
    except (WorkshopInstallError, OSError, UnicodeError) as exc:
        _raise_workshop_http_error(
            event="workshop_module_details_failed",
            exc=exc,
            status_code=503,
            detail="The Workshop module details are unavailable.",
            module_id=module_id,
            version=version,
        )

    module_url = quote(module_id, safe="")
    version_url = quote(version, safe="")
    asset_base = (
        f"/api/workshop/v1/modules/{module_url}/"
        f"{version_url}/assets"
    )
    return WorkshopModuleDetailsResponse(
        module_id=module_id,
        version=version,
        readme_markdown=readme_markdown,
        license_text=license_text,
        gallery_urls=tuple(
            f"{asset_base}/"
            + "/".join(
                quote(part, safe="")
                for part in relative.split("/")
            )
            for relative in gallery_assets
        ),
    )


def _inject_runtime_csp(html: str) -> str:
    meta = (
        '<meta http-equiv="Content-Security-Policy" '
        f'content="{_RUNTIME_CSP}">'
    )
    head = re.search(r"<head\b[^>]*>", html, flags=re.IGNORECASE)
    if head is None:
        return f"{meta}{html}"
    return f"{html[:head.end()]}{meta}{html[head.end():]}"


@router.get("/modules/{module_id}/{version}/runtime")
def workshop_module_runtime(
    module_id: str,
    version: str,
    desktop_token: Annotated[
        str | None,
        Header(alias="X-Lumina-Workshop-Desktop-Token"),
    ] = None,
) -> Response:
    """Serve one module entrypoint under fixed sandbox headers.

    在固定沙箱响应头下提供模块入口页面。
    """

    installer = get_workshop_installer()
    state = _require_runtime_state(
        installer,
        module_id,
        version,
    )
    _verify_runtime_token(
        state,
        desktop_token,
        module_id=module_id,
        version=version,
    )
    _verify_registry_runtime_status(
        state,
        module_id=module_id,
        version=version,
    )
    runtime_path = installer.version_path(
        module_id,
        version,
    ) / "ui" / "index.html"
    try:
        html = runtime_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        _raise_workshop_http_error(
            event="workshop_module_runtime_failed",
            exc=exc,
            status_code=503,
            detail="The Workshop module runtime is unavailable.",
            module_id=module_id,
            version=version,
        )
    return Response(
        content=_inject_runtime_csp(html),
        media_type="text/html",
        headers=_RUNTIME_HEADERS,
    )


def _resolve_public_asset(
    installer: WorkshopInstaller,
    module_id: str,
    version: str,
    asset_path: str,
) -> Path | None:
    root = (
        installer.version_path(module_id, version) / "assets"
    ).resolve()
    candidate = (root / asset_path).resolve()
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        return None
    parts = relative.parts
    if (
        not parts
        or any(part in {"", ".", ".."} for part in parts)
        or candidate.suffix.lower() not in _PUBLIC_ASSET_EXTENSIONS
        or not (
            parts == ("icon.png",)
            or (parts[0] == "gallery" and len(parts) >= 2)
        )
        or not candidate.is_file()
        or candidate.is_symlink()
    ):
        return None
    return candidate


@router.get(
    "/modules/{module_id}/{version}/assets/{asset_path:path}"
)
def workshop_module_public_asset(
    module_id: str,
    version: str,
    asset_path: str,
) -> Response:
    """Serve only immutable public icon and gallery assets.

    仅提供不可变的公开图标与图库资源。
    """

    installer = get_workshop_installer()
    _require_runtime_state(
        installer,
        module_id,
        version,
        require_enabled=False,
    )
    try:
        requested = _resolve_public_asset(
            installer,
            module_id,
            version,
            asset_path,
        )
    except WorkshopInstallError as exc:
        _raise_workshop_http_error(
            event="workshop_module_asset_failed",
            exc=exc,
            status_code=422,
            detail="The Workshop asset identity is invalid.",
            module_id=module_id,
            version=version,
        )
    if requested is None:
        _raise_workshop_http_error(
            event="workshop_module_asset_failed",
            exc=FileNotFoundError("Workshop public asset not found"),
            status_code=404,
            detail="Workshop public asset not found.",
            module_id=module_id,
            version=version,
        )
    try:
        content = requested.read_bytes()
    except OSError as exc:
        _raise_workshop_http_error(
            event="workshop_module_asset_failed",
            exc=exc,
            status_code=503,
            detail="The Workshop public asset is unavailable.",
            module_id=module_id,
            version=version,
        )
    media_type = (
        mimetypes.guess_type(requested.name)[0]
        or "application/octet-stream"
    )
    return Response(
        content=content,
        media_type=media_type,
        headers=_PUBLIC_ASSET_HEADERS,
    )


_V3_MIME_OVERRIDES: dict[str, str] = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".wasm": "application/wasm",
    ".glb": "model/gltf-binary",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".webp": "image/webp",
}

_LOCAL_DEV_DIRS: dict[str, Path] = {}


def register_v3_local_dev_dir(dev_id: str, directory: Path) -> None:
    """Register a local development folder for Workshop v3 hot-reload (dev mode only)."""

    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,63}", dev_id):
        raise ValueError("Invalid local dev id")
    resolved = Path(directory).resolve()
    if not resolved.is_dir():
        raise ValueError("Local dev path must be an existing directory")
    _LOCAL_DEV_DIRS[dev_id] = resolved


def _resolve_safe_subpath(root: Path, rel_path: str) -> Path | None:
    if not rel_path or rel_path.startswith("/") or "\\" in rel_path:
        return None
    parts = [p for p in rel_path.split("/") if p]
    if not parts or any(p in {".", ".."} for p in parts):
        return None
    resolved_root = root.resolve()
    candidate = (resolved_root / Path(*parts)).resolve()
    try:
        candidate.relative_to(resolved_root)
    except ValueError:
        return None
    if not candidate.is_file() or candidate.is_symlink():
        return None
    return candidate


def _v3_media_type(path: Path) -> str:
    return _V3_MIME_OVERRIDES.get(
        path.suffix.lower(),
        mimetypes.guess_type(path.name)[0] or "application/octet-stream",
    )


def _get_v3_registry_store() -> WorkshopV3RegistryStore:
    cache_dir = Path(get_workshop_data_dir()) / "v3-registry"
    client = get_workshop_registry_client()
    keys = getattr(client, "_keys", None)
    if keys is None:
        keys = load_registry_keys(get_asset_path("workshop-registry/keys.json"))
    return WorkshopV3RegistryStore(keys=keys, cache_dir=cache_dir)


def _load_or_bootstrap_v3_catalog(
    store: WorkshopV3RegistryStore,
) -> V3RegistryLoadResult | None:
    """Load verified cached v3 catalog, ingesting newer configured/bundled signed snapshots when present."""

    cached = store.load_cached()

    seed_candidates: list[tuple[Path, Path]] = []
    env_snapshot = os.getenv("LUMINA_WORKSHOP_V3_SNAPSHOT_PATH", "").strip()
    if env_snapshot:
        idx_path = Path(env_snapshot)
        sig_env = os.getenv("LUMINA_WORKSHOP_V3_SIGNATURE_PATH", "").strip()
        sig_path = Path(sig_env) if sig_env else idx_path.with_suffix(".sig")
        seed_candidates.append((idx_path, sig_path))

    try:
        bundled_idx = Path(get_asset_path("workshop-registry/registry-v3.json"))
        bundled_sig = Path(get_asset_path("workshop-registry/registry-v3.sig"))
        seed_candidates.append((bundled_idx, bundled_sig))
    except FileNotFoundError:
        pass

    for idx_path, sig_path in seed_candidates:
        if not (idx_path.is_file() and sig_path.is_file()):
            continue
        raw_bytes = idx_path.read_bytes()
        if cached is not None:
            try:
                parsed = json.loads(raw_bytes.decode("utf-8"))
                cand_seq = int(parsed.get("sequence", -1)) if isinstance(parsed, dict) else -1
            except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
                cand_seq = -1
            if cand_seq <= cached.index.sequence:
                continue
        return store.ingest_signed_snapshot(
            index_bytes=raw_bytes,
            signature_bytes=sig_path.read_bytes(),
            source="bundled",
        )
    return cached


def _inspect_installed_v3_manifest(module_root: Path) -> tuple[WorkshopManifestV3 | None, bool]:
    """Load an installed v3 manifest.

    Returns ``(manifest, is_non_v3_valid)`` so callers can distinguish a valid
    legacy v1/v2 module (skip) from a corrupted/truncated v3 manifest (MUST keep
    the installer's recorded version floor with ``intact=False``).
    """

    manifest_path = module_root / "manifest.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        return None, False
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, False
    if not isinstance(raw, dict):
        return None, False
    if raw.get("manifestVersion") != WORKSHOP_V3_MANIFEST_VERSION:
        # Only skip when the manifest actually passes legacy v1/v2 model validation;
        # empty `{}` or malformed/field-missing JSON objects MUST be treated as corrupted.
        try:
            parse_workshop_manifest(raw)
        except (ValidationError, ValueError):
            return None, False
        return None, True
    try:
        return WorkshopManifestV3.model_validate(raw), False
    except ValidationError:
        return None, False


def _load_installed_v3_manifest(module_root: Path) -> WorkshopManifestV3 | None:
    manifest, _ = _inspect_installed_v3_manifest(module_root)
    return manifest


def _collect_installed_v3_snapshots(
    installer: WorkshopInstaller,
) -> dict[str, InstalledV3Snapshot]:
    snapshots: dict[str, InstalledV3Snapshot] = {}
    for state in installer.list():
        version = state.active_version
        if not version:
            continue
        module_root = installer.version_path(state.module_id, version)
        manifest, is_non_v3_valid = _inspect_installed_v3_manifest(module_root)
        if is_non_v3_valid:
            continue
        record = installer.get_version_integrity_record(state.module_id, version)
        if manifest is None:
            # Corrupted/truncated/missing manifest.json: preserve installer's
            # recorded version floor with intact=False to block downgrade offers.
            snapshots[state.module_id] = InstalledV3Snapshot(
                module_id=state.module_id,
                version=version,
                source=state.source,
                enabled=state.enabled,
                intact=False,
                package_sha256=str(record.get("packageSha256", "")) if record else "",
                manifest_sha256=str(record.get("manifestSha256", "")) if record else "",
                hardware_models=(),
                last_verified_at=None,
            )
            continue
        intact = installer.verify_version_integrity(state.module_id, version)
        hw_models = (
            manifest.hardware_match.device_models
            if manifest.hardware_match is not None
            else ()
        )
        snapshots[state.module_id] = InstalledV3Snapshot(
            module_id=state.module_id,
            version=version,
            source=state.source,
            enabled=state.enabled,
            intact=intact,
            package_sha256=str(record.get("packageSha256", "")) if record else "",
            manifest_sha256=str(record.get("manifestSha256", "")) if record else "",
            hardware_models=hw_models,
            required_capabilities=manifest.required_capabilities,
            entry=manifest.entry,
            last_verified_at=None,
        )
    return snapshots


def _verify_v3_runtime_status(
    state: InstalledModuleState,
    *,
    module_id: str,
    version: str,
    installer: WorkshopInstaller,
    operation: str = "run_existing",
) -> dict[str, object]:
    record = installer.get_version_integrity_record(module_id, version)
    intact = installer.verify_version_integrity(module_id, version)
    if not intact or record is None:
        raise HTTPException(
            status_code=409,
            detail="Workshop v3 module failed file integrity verification.",
        )

    store = _get_v3_registry_store()
    try:
        cached = _load_or_bootstrap_v3_catalog(store)
    except WorkshopRegistryError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    try:
        rev = store.ledger.is_revoked(module_id, version)
    except WorkshopRegistryError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    if rev is not None:
        decision = evaluate_workshop_version_policy(
            state="blocked",
            revocation_reason_code=str(rev.get("reasonCode") or ""),
            revocation_severity=str(rev.get("severity") or ""),
            operation=operation,
            installed_intact=intact,
        )
        if not decision.allowed:
            raise HTTPException(
                status_code=409,
                detail="Workshop v3 module version is revoked.",
            )

    local_dev_enabled = os.getenv("LUMINA_WORKSHOP_LOCAL_DEV", "").strip() == "1"
    if state.source != "registry":
        if not local_dev_enabled:
            raise HTTPException(
                status_code=403,
                detail="Unsigned local Workshop v3 packages are blocked in production mode.",
            )
        return record

    if cached is None:
        raise HTTPException(
            status_code=403,
            detail="No verified Workshop v3 catalog is available to authorize same-origin execution.",
        )
    mod = next((m for m in cached.index.modules if m.module_id == module_id), None)
    reg_ver = (
        next((v for v in mod.versions if v.version == version), None)
        if mod is not None
        else None
    )
    if reg_ver is None:
        raise HTTPException(
            status_code=403,
            detail="Workshop v3 module version is not authorized by the verified catalog.",
        )
    if (
        reg_ver.sha256 != record.get("packageSha256")
        or reg_ver.manifest_sha256 != record.get("manifestSha256")
    ):
        raise HTTPException(
            status_code=409,
            detail="Workshop v3 module package digest does not match verified catalog.",
        )
    # Cross-check on-disk manifest.json and cached trusted archive directly against signed catalog digests.
    if not installer.verify_version_integrity(
        module_id,
        version,
        expected_manifest_sha256=reg_ver.manifest_sha256,
        expected_package_sha256=reg_ver.sha256,
    ):
        raise HTTPException(
            status_code=409,
            detail="Workshop v3 module files do not match signed catalog digests.",
        )
    decision = evaluate_workshop_version_policy(
        state=reg_ver.state,
        revocation_reason_code=(
            reg_ver.revocation.reason_code if reg_ver.revocation else None
        ),
        revocation_severity=(
            reg_ver.revocation.severity if reg_ver.revocation else None
        ),
        operation=operation,
        installed_intact=intact,
    )
    if not decision.allowed:
        raise HTTPException(
            status_code=409,
            detail="Workshop v3 module version is blocked.",
        )
    return record


@router.get("/v3/modules/{module_id}/{version}/assets/{asset_path:path}")
def workshop_v3_module_asset(
    module_id: str,
    version: str,
    asset_path: str,
) -> Response:
    """Serve multi-file Workshop v3 same-origin ES module & static assets (strictly v3 manifest only)."""

    installer = get_workshop_installer()
    state = _require_runtime_state(
        installer,
        module_id,
        version,
        require_enabled=True,
    )
    module_root = installer.version_path(module_id, version)
    manifest = _load_installed_v3_manifest(module_root)
    if manifest is None:
        raise HTTPException(
            status_code=403,
            detail="Legacy v1/v2 sandbox packages cannot be served from Workshop v3 asset routes.",
        )

    record = _verify_v3_runtime_status(
        state,
        module_id=module_id,
        version=version,
        installer=installer,
    )
    candidate = _resolve_safe_subpath(module_root, asset_path)
    if candidate is None:
        raise HTTPException(status_code=404, detail="Workshop v3 asset not found.")

    rel_posix = candidate.relative_to(module_root.resolve()).as_posix()
    verified_files = record.get("files")
    if not isinstance(verified_files, dict) or rel_posix not in verified_files:
        raise HTTPException(
            status_code=404,
            detail="Workshop v3 asset is not part of the verified package manifest.",
        )

    asset_bytes = candidate.read_bytes()
    if hashlib.sha256(asset_bytes).hexdigest() != verified_files[rel_posix]:
        raise HTTPException(
            status_code=409,
            detail="Workshop v3 asset digest failed verification before serving.",
        )

    return Response(
        content=asset_bytes,
        media_type=_v3_media_type(candidate),
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


def _compute_local_dev_fingerprint(root: Path) -> str:
    hasher = hashlib.sha256()
    resolved = root.resolve()
    for path in sorted(resolved.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(resolved).as_posix()
        stat_res = path.stat()
        hasher.update(f"{rel}:{stat_res.st_size}:{stat_res.st_mtime_ns}\n".encode("utf-8"))
    return hasher.hexdigest()


@router.post("/v3/local-dev/register")
def workshop_v3_local_dev_register(payload: dict[str, object]) -> dict[str, object]:
    """Explicitly register a local development plugin directory when LUMINA_WORKSHOP_LOCAL_DEV=1."""

    if os.getenv("LUMINA_WORKSHOP_LOCAL_DEV", "").strip() != "1":
        raise HTTPException(
            status_code=403,
            detail="Workshop local development mode is disabled.",
        )
    dev_id = payload.get("dev_id")
    directory = payload.get("directory")
    if not isinstance(dev_id, str) or not isinstance(directory, str):
        raise HTTPException(status_code=422, detail="dev_id and directory are required.")
    try:
        register_v3_local_dev_dir(dev_id, Path(directory))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    root = _LOCAL_DEV_DIRS[dev_id]
    return {
        "dev_id": dev_id,
        "fingerprint": _compute_local_dev_fingerprint(root),
        "entry_url": f"/api/workshop/v1/v3/local-dev/{quote(dev_id, safe='')}/assets/index.js",
    }


@router.get("/v3/local-dev/{dev_id}/version")
def workshop_v3_local_dev_version(dev_id: str) -> dict[str, object]:
    """Return a real file-change fingerprint for local-dev hot reload polling."""

    if os.getenv("LUMINA_WORKSHOP_LOCAL_DEV", "").strip() != "1":
        raise HTTPException(
            status_code=403,
            detail="Workshop local development mode is disabled.",
        )
    root = _LOCAL_DEV_DIRS.get(dev_id)
    if root is None:
        raise HTTPException(status_code=404, detail="Local dev module not registered.")
    return {
        "dev_id": dev_id,
        "fingerprint": _compute_local_dev_fingerprint(root),
    }


@router.get("/v3/local-dev/{dev_id}/assets/{asset_path:path}")
def workshop_v3_local_dev_asset(
    dev_id: str,
    asset_path: str,
) -> Response:
    """Serve arbitrary local development plugin folder assets ONLY when local dev mode is enabled."""

    if os.getenv("LUMINA_WORKSHOP_LOCAL_DEV", "").strip() != "1":
        raise HTTPException(
            status_code=403,
            detail="Workshop local development mode is disabled.",
        )
    root = _LOCAL_DEV_DIRS.get(dev_id)
    if root is None:
        raise HTTPException(status_code=404, detail="Local dev module not registered.")
    candidate = _resolve_safe_subpath(root, asset_path)
    if candidate is None:
        raise HTTPException(status_code=404, detail="Local dev asset not found.")
    return Response(
        content=candidate.read_bytes(),
        media_type=_v3_media_type(candidate),
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/v3/catalog/ingest")
def workshop_v3_catalog_ingest(payload: dict[str, object]) -> dict[str, object]:
    """Verify and ingest a signed Workshop v3 catalog snapshot into the monotonic store."""

    index_json = payload.get("index_json")
    signature_json = payload.get("signature_json")
    if not isinstance(index_json, str) or not isinstance(signature_json, str):
        raise HTTPException(
            status_code=422,
            detail="index_json and signature_json strings are required.",
        )
    store = _get_v3_registry_store()
    try:
        result = store.ingest_signed_snapshot(
            index_bytes=index_json.encode("utf-8"),
            signature_bytes=signature_json.encode("utf-8"),
            source="remote",
        )
    except WorkshopRegistryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "verified": result.verified,
        "sequence": result.index.sequence,
        "last_verified_at": result.last_verified_at,
        "source": result.source,
    }


@router.get("/v3/catalog")
def workshop_v3_catalog() -> dict[str, object]:
    """Return the verified signed v3 catalog (merged with effective ledger revocations) & local installed snapshots.

    Web clients MUST download this generic catalog and perform exact ``device_model``
    matching locally so hardware identifiers never leave the device.
    """

    installer = get_workshop_installer()
    store = _get_v3_registry_store()
    try:
        cached = _load_or_bootstrap_v3_catalog(store)
        effective_revocations = store.ledger.list_revocations()
        merged_index = (
            merge_index_with_revocations(cached.index, store.ledger)
            if cached is not None
            else None
        )
    except WorkshopRegistryError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    installed_map = _collect_installed_v3_snapshots(installer)
    return {
        "verified": cached.verified if cached else False,
        "last_verified_at": cached.last_verified_at if cached else None,
        "host_native_api": HOST_NATIVE_API_VERSION,
        "host_lumina_version": LUMINA_VERSION,
        "index": merged_index,
        "effective_revocations": effective_revocations,
        "installed": {
            mod_id: {
                "module_id": snap.module_id,
                "version": snap.version,
                "source": snap.source,
                "enabled": snap.enabled,
                "intact": snap.intact,
                "package_sha256": snap.package_sha256,
                "manifest_sha256": snap.manifest_sha256,
                "hardware_models": list(snap.hardware_models),
                "required_capabilities": list(snap.required_capabilities),
                "entry": snap.entry,
                "last_verified_at": snap.last_verified_at,
            }
            for mod_id, snap in installed_map.items()
        },
    }


@router.post("/v3/hardware-match")
def workshop_v3_hardware_match(payload: dict[str, object]) -> dict[str, object]:
    """Return neutral, deterministically sorted v3 plugin candidates for an identified device_model."""

    device_model = payload.get("device_model")
    if (
        not isinstance(device_model, str)
        or len(device_model) > 64
        or DEVICE_MODEL_PATTERN.fullmatch(device_model) is None
    ):
        raise HTTPException(status_code=422, detail="Invalid device_model identifier.")

    plugin_id_hint_raw = payload.get("plugin_id_hint")
    plugin_id_hint: str | None = None
    if plugin_id_hint_raw is not None:
        if (
            not isinstance(plugin_id_hint_raw, str)
            or len(plugin_id_hint_raw) > 96
            or PLUGIN_ID_HINT_PATTERN.fullmatch(plugin_id_hint_raw) is None
        ):
            raise HTTPException(status_code=422, detail="Invalid plugin_id_hint.")
        plugin_id_hint = plugin_id_hint_raw

    platform = payload.get("platform")
    platform_str = platform if isinstance(platform, str) and platform in {"darwin", "win32", "linux", "web"} else "darwin"
    online = bool(payload.get("online", True))

    installer = get_workshop_installer()
    store = _get_v3_registry_store()
    try:
        cached = _load_or_bootstrap_v3_catalog(store)
    except WorkshopRegistryError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    installed_map = _collect_installed_v3_snapshots(installer)
    try:
        candidates = match_hardware_candidates(
            device_model=device_model,
            plugin_id_hint=plugin_id_hint,
            index=cached.index if cached else None,
            installed=installed_map,
            ledger=store.ledger,
            platform=platform_str,
            host_native_api=HOST_NATIVE_API_VERSION,
            host_lumina_version=LUMINA_VERSION,
            online=online,
            last_verified_at=cached.last_verified_at if cached else None,
        )
    except WorkshopRegistryError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "device_model": device_model,
        "last_verified_at": cached.last_verified_at if cached else None,
        "candidates": [
            {
                "module_id": c.module_id,
                "publisher": c.publisher,
                "name": {"zh-CN": c.name_zh, "en-US": c.name_en},
                "summary": {"zh-CN": c.summary_zh, "en-US": c.summary_en},
                "version": c.version,
                "installed": c.installed,
                "installed_version": c.installed_version,
                "enabled": c.enabled,
                "update_required": c.update_required,
                "same_context_code_warning": c.same_context_code_warning,
                "required_capabilities": list(c.required_capabilities),
                "device_hint_match": c.device_hint_match,
                "action": c.action,
                "last_verified_at": c.last_verified_at,
            }
            for c in candidates
        ],
    }


_V3_STORAGE_LOCKS_GUARD = threading.Lock()
_V3_STORAGE_LOCKS: dict[str, threading.Lock] = {}


def _v3_storage_lock(module_id: str) -> threading.Lock:
    with _V3_STORAGE_LOCKS_GUARD:
        lock = _V3_STORAGE_LOCKS.get(module_id)
        if lock is None:
            lock = threading.Lock()
            _V3_STORAGE_LOCKS[module_id] = lock
        return lock


def _v3_storage_file(module_id: str) -> Path:
    installer = get_workshop_installer()
    root = installer.project_data_path(module_id)
    root.mkdir(parents=True, exist_ok=True)
    return root / "v3-storage.json"


def _read_v3_storage_map(module_id: str) -> dict[str, object]:
    path = _v3_storage_file(module_id)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=500,
            detail="Workshop module storage file is corrupted; original file preserved.",
        ) from exc
    if not isinstance(raw, dict):
        raise HTTPException(
            status_code=500,
            detail="Workshop module storage file has invalid root type; original file preserved.",
        )
    return raw


def _write_v3_storage_map(module_id: str, data: dict[str, object]) -> None:
    path = _v3_storage_file(module_id)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    try:
        with tmp.open("wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


@router.get("/v3/storage/{module_id}/{key}")
def workshop_v3_storage_get(module_id: str, key: str) -> dict[str, object]:
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", key):
        raise HTTPException(status_code=422, detail="Invalid storage key.")
    try:
        with _v3_storage_lock(module_id):
            data = _read_v3_storage_map(module_id)
    except WorkshopInstallError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"key": key, "value": data.get(key)}


@router.put("/v3/storage/{module_id}/{key}")
def workshop_v3_storage_set(
    module_id: str,
    key: str,
    payload: dict[str, object],
) -> dict[str, object]:
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", key):
        raise HTTPException(status_code=422, detail="Invalid storage key.")
    try:
        with _v3_storage_lock(module_id):
            data = _read_v3_storage_map(module_id)
            data[key] = payload.get("value")
            _write_v3_storage_map(module_id, data)
    except WorkshopInstallError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"key": key, "saved": True}


@router.delete("/v3/storage/{module_id}/{key}")
def workshop_v3_storage_delete(module_id: str, key: str) -> dict[str, object]:
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", key):
        raise HTTPException(status_code=422, detail="Invalid storage key.")
    try:
        with _v3_storage_lock(module_id):
            data = _read_v3_storage_map(module_id)
            data.pop(key, None)
            _write_v3_storage_map(module_id, data)
    except WorkshopInstallError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"key": key, "deleted": True}


@router.post("/v3/measurements")
def workshop_v3_submit_measurement(payload: dict[str, object], response: Response) -> dict[str, object]:
    """Only stored and duplicate_stored acknowledge the original record_id/revision.

    A conflict (409) supplies conflict_id for inspection. On storage_error (503),
    keep the queued payload and replay the same source_scope and op_id.
    """
    try:
        receipt = measurement_store.submit_measurement(payload)
    except ValidationError as exc:
        raise HTTPException(422, detail=exc.errors(include_input=False, include_context=False)) from exc
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    response.status_code = {"conflict": 409, "storage_error": 503}.get(receipt["status"], 200)
    return receipt


@router.get("/v3/backings")
def workshop_v3_backings() -> dict[str, object]:
    return {"backings": measurement_store.list_backings()}


@router.get("/v3/measurements/inbox")
def workshop_v3_measurement_inbox(source_scope_prefix: str | None = None) -> dict[str, object]:
    return {"records": measurement_store.list_measurements("inbox", source_scope_prefix=source_scope_prefix)}


@router.get("/v3/recipe-validations")
def workshop_v3_recipe_validations(source_scope_prefix: str | None = None) -> dict[str, object]:
    return {"records": measurement_store.list_measurements("recipe_validation", source_scope_prefix=source_scope_prefix)}


@router.get("/v3/measurements/conflicts")
def workshop_v3_measurement_conflicts(source_scope_prefix: str | None = None) -> dict[str, object]:
    return {"records": measurement_store.list_measurements("conflicts", source_scope_prefix=source_scope_prefix)}


def _v3_materials_root() -> Path:
    root = Path(get_workshop_data_dir()) / "v3-materials"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _validate_v3_material_id(material_id: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,96}", material_id):
        raise HTTPException(status_code=422, detail="Invalid materialId.")
    return material_id


@router.get("/v3/materials")
def workshop_v3_materials_list() -> dict[str, object]:
    root = _v3_materials_root()
    items: list[dict[str, object]] = []
    for path in sorted(root.glob("*.json")):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                items.append(raw)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
    return {"materials": items}


@router.post("/v3/materials/{material_id}")
def workshop_v3_materials_save(
    material_id: str,
    payload: dict[str, object],
) -> dict[str, object]:
    safe_id = _validate_v3_material_id(material_id)
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(status_code=422, detail="Material payload requires a non-empty name.")
    reflectance = payload.get("reflectance")
    if reflectance is not None:
        if not isinstance(reflectance, list) or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0
            for v in reflectance
        ):
            raise HTTPException(
                status_code=422,
                detail="Material reflectance entries must be finite non-negative numbers.",
            )

    root = _v3_materials_root()
    target = root / f"{safe_id}.json"
    backup_key: str | None = None
    if target.is_file():
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"-{time.time_ns() % 1_000_000:06d}"
        hist_dir = root / ".history" / safe_id
        hist_dir.mkdir(parents=True, exist_ok=True)
        hist_file = hist_dir / f"{stamp}.json"
        prior_bytes = target.read_bytes()
        tmp_hist = hist_file.with_suffix(".tmp")
        with tmp_hist.open("wb") as handle:
            handle.write(prior_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_hist, hist_file)
        backup_key = f".history/{safe_id}/{stamp}.json"

    record = dict(payload)
    record["id"] = safe_id
    encoded = json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    tmp = target.with_suffix(".tmp")
    with tmp.open("wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, target)
    return {"materialId": safe_id, "backupKey": backup_key}


@router.get("/v3/materials/{material_id}/backups")
def workshop_v3_materials_backups(material_id: str) -> dict[str, object]:
    safe_id = _validate_v3_material_id(material_id)
    hist_dir = _v3_materials_root() / ".history" / safe_id
    backups: list[dict[str, object]] = []
    if hist_dir.is_dir():
        for path in sorted(hist_dir.glob("*.json")):
            if not path.is_file() or path.is_symlink():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    backups.append(
                        {
                            "materialId": safe_id,
                            "backupKey": f".history/{safe_id}/{path.name}",
                            "savedAt": path.stem,
                            "data": data,
                        }
                    )
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
    return {"backups": backups}


def _srgb_to_linear_channel(val: float) -> float:
    c = max(0.0, min(1.0, val / 255.0))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb_channel(val: float) -> float:
    c = max(0.0, min(1.0, val))
    srgb = 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055
    return round(srgb * 255.0, 4)


@router.post("/v3/optical/predict")
def workshop_v3_optical_predict(payload: dict[str, object]) -> dict[str, object]:
    """Two-flux Kubelka-Munk optical reflectance prediction for sRGB/linear reflectance samples."""

    inputs = payload.get("inputs")
    if not isinstance(inputs, list) or len(inputs) > 4096:
        raise HTTPException(status_code=422, detail="inputs must be a bounded list of color samples.")

    thickness_mm = payload.get("thicknessMm", 0.4)
    if isinstance(thickness_mm, bool) or not isinstance(thickness_mm, (int, float)) or thickness_mm <= 0:
        raise HTTPException(status_code=422, detail="thicknessMm must be a positive number.")
    thickness = float(thickness_mm)

    results: list[dict[str, float]] = []
    for sample in inputs:
        if not isinstance(sample, dict):
            raise HTTPException(status_code=422, detail="Each optical sample must be an object.")
        out_channels: dict[str, float] = {}
        for ch in ("r", "g", "b"):
            raw = sample.get(ch)
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise HTTPException(status_code=422, detail=f"Sample channel {ch} must be numeric.")
            r_inf = max(1e-4, min(0.9999, _srgb_to_linear_channel(float(raw))))
            # Kubelka-Munk K/S = (1 - R_inf)^2 / (2 * R_inf), finite-thickness reflectance over white backing (R_g = 0.92)
            ks = ((1.0 - r_inf) ** 2) / (2.0 * r_inf)
            s_coeff = 1.6  # nominal scattering per mm for translucent PLA
            a = 1.0 + ks
            b = (a * a - 1.0) ** 0.5
            r_g = 0.92
            exp_term = (2.0 * b * s_coeff * thickness)
            # Bounded sinh/cosh for numerical stability
            import math
            sinh_bs = math.sinh(min(exp_term * 0.5, 20.0))
            cosh_bs = math.cosh(min(exp_term * 0.5, 20.0))
            denom = a * sinh_bs + b * cosh_bs - r_g * sinh_bs
            r_pred = (r_g * (b * cosh_bs - a * sinh_bs) + sinh_bs) / max(denom, 1e-9)
            out_channels[ch] = _linear_to_srgb_channel(r_pred)
        results.append(out_channels)

    return {
        "modelVersion": "kubelka-munk-two-flux-v1",
        "thicknessMm": thickness,
        "predictions": results,
    }
