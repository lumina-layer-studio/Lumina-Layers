"""Local work library bridge API router.

本地作品库桥接 API 路由模块：
- 提供显式「存入作品库」端点（将受限输出件以原子方式持久化到受管原件库）
- 提供桌面主进程受控私有端点，记录外部另存/下载/工程路径索引（不重复复制大文件）
- 提供基于 asset_id 的安全切片器重开入口（独立可写副本，不放宽旧路径检查）
- 提供游标分页查询、状态巡检与崩溃待办对账恢复端点
"""

from __future__ import annotations

import hmac
import os
import uuid
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import JSONResponse

from api.dependencies import get_file_registry, get_library_store
from api.file_registry import FileRegistry
from api.local_origin_guard import require_local_app_origin
from api.schemas.library import (
    LibraryArchiveRequest,
    LibraryDeliveryResponse,
    LibraryIndexExternalRequest,
    LibraryReconcileResponse,
    LibraryReopenSlicerRequest,
    LibraryStatusResponse,
    LibraryWorksListResponse,
)
from api.schemas.slicer import SlicerLaunchResponse
from api.structured_logging import get_logger
from config import OUTPUT_DIR, TEMP_DIR
from core.library.store import (
    LibraryBoundaryError,
    LibraryError,
    LibraryObjectConflictError,
    LibraryStore,
    LibraryVersionIncompatibleError,
)
from core.slicer import detect_installed_slicers, launch_slicer, validate_custom_slicer_path

router = APIRouter(
    prefix="/api/library",
    tags=["Library"],
    dependencies=[Depends(require_local_app_origin)],
)
log = get_logger(__name__)

_API_FILES_PREFIX = "/api/files/"
_ALLOWED_ARCHIVE_SUFFIXES = {".3mf", ".stl", ".svg", ".lum", ".zip", ".png", ".jpg", ".jpeg", ".webp", ".json"}
_SLICER_REOPEN_COPY_TTL_SECONDS = 60 * 60


def _extract_file_id(download_url: str | None) -> str | None:
    if not isinstance(download_url, str) or not download_url.strip():
        return None
    parsed = urlparse(download_url.strip())
    if parsed.scheme or parsed.netloc:
        return None
    path = parsed.path
    if not path.startswith(_API_FILES_PREFIX):
        return None
    file_id = path[len(_API_FILES_PREFIX):].strip()
    if (
        not file_id
        or file_id in {".", ".."}
        or "/" in file_id
        or "\\" in file_id
        or any(ch.isspace() for ch in file_id)
    ):
        return None
    return file_id


def _validate_output_artifact_path(file_path: str) -> tuple[str | None, str | None]:
    real_source = os.path.realpath(file_path)
    real_output_dir = os.path.realpath(OUTPUT_DIR)
    suffix = os.path.splitext(real_source)[1].lower()
    if suffix not in _ALLOWED_ARCHIVE_SUFFIXES:
        return None, f"不支持归档该文件类型: {suffix or '(无扩展名)'}"
    try:
        if os.path.commonpath([real_output_dir, real_source]) != real_output_dir:
            return None, "只能归档 Lumina 输出目录中的已生成产物"
    except ValueError:
        return None, "只能归档 Lumina 输出目录中的已生成产物"
    if not os.path.isfile(real_source):
        return None, "找不到要存入作品库的文件，可能已被清理或尚未生成"
    return real_source, None


def _resolve_archive_source(
    request: LibraryArchiveRequest,
    registry: FileRegistry,
) -> tuple[str | None, str | None]:
    if request.download_url:
        file_id = _extract_file_id(request.download_url)
        if file_id is None:
            return None, "无效的文件下载地址"
        entry = registry.get_entry(file_id)
        if entry is None or entry.get("is_public") is False:
            return None, "找不到对应的生成产物，可能已过期"
        resolved = registry.resolve(file_id)
        if resolved is None:
            return None, "找不到对应的生成产物，可能已过期"
        source_path, _filename = resolved
        return _validate_output_artifact_path(source_path)
    if request.file_path:
        return _validate_output_artifact_path(request.file_path)
    return None, "缺少可归档的文件来源"


def _require_desktop_library_token(
    x_lumina_library_token: str | None = Header(default=None),
) -> None:
    """Enforce private desktop session token when configured by Electron main process."""
    expected = os.environ.get("LUMINA_LIBRARY_DESKTOP_TOKEN", "").strip()
    if not expected:
        return
    if not x_lumina_library_token or not hmac.compare_digest(x_lumina_library_token, expected):
        raise HTTPException(
            status_code=403,
            detail="External library indexing requires the desktop host session token.",
        )


@router.get("/status", response_model=LibraryStatusResponse)
def get_library_status(
    store: LibraryStore | None = Depends(get_library_store),
) -> LibraryStatusResponse:
    """Return local library bridge status and aggregate counts."""
    if store is None:
        return LibraryStatusResponse(enabled=False)
    status = store.get_status()
    return LibraryStatusResponse(enabled=True, **status)


@router.post("/deliveries/archive", response_model=LibraryDeliveryResponse)
def archive_to_library(
    request: LibraryArchiveRequest,
    registry: FileRegistry = Depends(get_file_registry),
    store: LibraryStore | None = Depends(get_library_store),
) -> LibraryDeliveryResponse:
    """Explicit 'Save to Library' endpoint for Studio frontend deliverables."""
    if store is None:
        return JSONResponse(
            status_code=503,
            content=LibraryDeliveryResponse(
                status="error",
                message="本地作品库当前未启用",
            ).model_dump(),
        )

    source_path, validation_error = _resolve_archive_source(request, registry)
    if validation_error is not None or source_path is None:
        return JSONResponse(
            status_code=400,
            content=LibraryDeliveryResponse(
                status="error",
                message=validation_error or "无效的文件来源",
            ).model_dump(),
        )

    try:
        with registry.read_lease(source_path):
            delivery = store.record_managed_delivery(
                source_path,
                via="manual_archive",
                op_id=request.op_id,
                title=request.title,
                mode=request.mode,
                work_id=request.work_id,
                task_id=request.task_id,
                project_id=request.project_id,
                revision_id=request.revision_id,
                base_revision_id=request.base_revision_id,
                dirty_draft=request.dirty_draft,
                format_hint=request.format_hint,
                kind=request.kind,
                summary=request.summary,
                dispatch_state="saved",
            )
    except LibraryVersionIncompatibleError as exc:
        return JSONResponse(
            status_code=409,
            content=LibraryDeliveryResponse(status="error", message=str(exc)).model_dump(),
        )
    except (LibraryBoundaryError, LibraryObjectConflictError, LibraryError, OSError) as exc:
        log.error("Library archive failed", extra={"event": "library_archive_failed", "error": str(exc)})
        return JSONResponse(
            status_code=500,
            content=LibraryDeliveryResponse(
                status="error",
                message="存入作品库失败，请检查磁盘空间或目录权限。",
            ).model_dump(),
        )

    return LibraryDeliveryResponse(
        status="success",
        message="已保存到本地作品库",
        delivery=delivery.to_dict(),
    )


@router.post("/deliveries/index-external", response_model=LibraryDeliveryResponse)
def index_external_delivery(
    request: LibraryIndexExternalRequest,
    _: None = Depends(_require_desktop_library_token),
    store: LibraryStore | None = Depends(get_library_store),
) -> LibraryDeliveryResponse:
    """Trusted host endpoint: index a user-saved external file without duplicating bytes."""
    if store is None:
        return JSONResponse(
            status_code=503,
            content=LibraryDeliveryResponse(
                status="error",
                message="本地作品库当前未启用",
            ).model_dump(),
        )

    try:
        delivery = store.record_external_delivery(
            request.external_path,
            via=request.via,
            op_id=request.op_id,
            title=request.title,
            mode=request.mode,
            work_id=request.work_id,
            task_id=request.task_id,
            project_id=request.project_id,
            revision_id=request.revision_id,
            base_revision_id=request.base_revision_id,
            dirty_draft=request.dirty_draft,
            expected_sha256=request.expected_sha256,
            format_hint=request.format_hint,
            kind=request.kind,
            summary=request.summary,
        )
    except FileNotFoundError:
        return JSONResponse(
            status_code=404,
            content=LibraryDeliveryResponse(
                status="error",
                message="目标文件不存在，无法建立作品库索引",
            ).model_dump(),
        )
    except LibraryBoundaryError as exc:
        return JSONResponse(
            status_code=400,
            content=LibraryDeliveryResponse(status="error", message=str(exc)).model_dump(),
        )
    except (LibraryVersionIncompatibleError, LibraryError, OSError) as exc:
        log.error("External delivery index failed", extra={"event": "library_index_external_failed", "error": str(exc)})
        return JSONResponse(
            status_code=500,
            content=LibraryDeliveryResponse(
                status="error",
                message="记录外部保存文件索引失败",
            ).model_dump(),
        )

    return LibraryDeliveryResponse(
        status="success",
        message="已登记到作品库索引",
        delivery=delivery.to_dict(),
    )


@router.get("/works", response_model=LibraryWorksListResponse)
def list_library_works(
    limit: int = Query(default=24, ge=1, le=100),
    cursor_updated_at: str | None = Query(default=None),
    cursor_id: str | None = Query(default=None),
    store: LibraryStore | None = Depends(get_library_store),
) -> LibraryWorksListResponse:
    """Cursor-paginated list of works in the local library."""
    if store is None:
        return LibraryWorksListResponse(items=[], has_more=False, next_cursor=None)
    page = store.list_works(
        limit=limit,
        cursor_updated_at=cursor_updated_at,
        cursor_id=cursor_id,
    )
    return LibraryWorksListResponse(**page)


@router.post("/reconcile", response_model=LibraryReconcileResponse)
def reconcile_library(
    store: LibraryStore | None = Depends(get_library_store),
) -> LibraryReconcileResponse:
    """Run pending journal & staging crash recovery reconciliation."""
    if store is None:
        return LibraryReconcileResponse(status="disabled")
    stats = store.reconcile_pending()
    return LibraryReconcileResponse(status="success", **stats)


@router.post("/slicer/reopen", response_model=SlicerLaunchResponse)
def reopen_library_asset_in_slicer(
    request: LibraryReopenSlicerRequest,
    registry: FileRegistry = Depends(get_file_registry),
    store: LibraryStore | None = Depends(get_library_store),
) -> SlicerLaunchResponse:
    """Reopen a managed library 3MF asset in a slicer via a fresh isolated working copy."""
    if store is None:
        return JSONResponse(
            status_code=503,
            content=SlicerLaunchResponse(
                status="error",
                message="本地作品库当前未启用",
            ).model_dump(),
        )

    slicers = detect_installed_slicers()
    if request.slicer_path:
        custom_slicer = validate_custom_slicer_path(request.slicer_path)
        if custom_slicer is not None and custom_slicer.id == request.slicer_id:
            slicers = [custom_slicer] + [s for s in slicers if s.id != custom_slicer.id]
    if not any(s.id == request.slicer_id for s in slicers):
        return JSONResponse(
            status_code=404,
            content=SlicerLaunchResponse(
                status="error",
                message=f"未找到切片软件: {request.slicer_id}",
            ).model_dump(),
        )

    try:
        copy_path = str(store.create_isolated_slicer_copy(request.asset_id, target_dir=TEMP_DIR))
        registry.register_path(
            session_id=f"slicer-reopen:{uuid.uuid4().hex}",
            path=copy_path,
            filename=os.path.basename(copy_path),
            ttl_seconds=_SLICER_REOPEN_COPY_TTL_SECONDS,
        )
    except FileNotFoundError:
        return JSONResponse(
            status_code=404,
            content=SlicerLaunchResponse(
                status="error",
                message="作品库中找不到该受管模型原件",
            ).model_dump(),
        )
    except Exception as exc:
        log.error("Library slicer reopen copy failed", extra={"event": "library_slicer_reopen_copy_failed", "error": str(exc)})
        return JSONResponse(
            status_code=500,
            content=SlicerLaunchResponse(
                status="error",
                message="准备切片器隔离副本失败",
            ).model_dump(),
        )

    try:
        success, message = launch_slicer(request.slicer_id, copy_path, slicers)
    except (OSError, RuntimeError, ValueError):
        return JSONResponse(
            status_code=500,
            content=SlicerLaunchResponse(
                status="error",
                message="启动切片器失败，请确认切片软件可用后再试。",
            ).model_dump(),
        )
    if not success:
        status_code = 404 if "not found" in message.lower() else 500
        return JSONResponse(
            status_code=status_code,
            content=SlicerLaunchResponse(
                status="error",
                message=f"未找到切片软件: {request.slicer_id}" if status_code == 404 else "启动切片器失败，请确认切片软件可用后再试。",
            ).model_dump(),
        )
    return SlicerLaunchResponse(status="success", message=message)
