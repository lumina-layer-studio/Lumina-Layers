"""Local work library bridge API router.

本地作品库桥接 API 路由模块：
- 提供显式「存入作品库」端点（将受限输出件以原子方式持久化到受管原件库）
- 提供桌面主进程受控私有端点，记录外部另存/下载/工程路径索引（无桌面令牌时关闭）
- 提供基于 asset_id 的安全切片器重开入口（仅允许已核验 ready 的 3MF 模型原件派生独立副本）
- 提供完整排序键游标分页查询、状态巡检与崩溃待办对账恢复端点
"""

from __future__ import annotations

import hmac
import os

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import JSONResponse

from api.dependencies import get_file_registry, get_library_store
from api.file_registry import FileIdentityMismatchError, FileRegistry, SourceFileUnreadableError
from api.local_origin_guard import require_local_app_origin
from api.routers.slicer import (
    _safe_update_dispatch_state,
    extract_file_id_from_download_url,
    install_library_preview,
    register_slicer_working_copy,
    resolve_available_slicers,
    resolve_output_artifact_source,
)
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
from config import SLICER_WORKING_COPY_DIR, TEMP_DIR

_DEFAULT_TEMP_DIR = TEMP_DIR
_DEFAULT_SLICER_WORKING_COPY_DIR = SLICER_WORKING_COPY_DIR


def _resolve_slicer_working_copy_dir() -> str:
    if SLICER_WORKING_COPY_DIR != _DEFAULT_SLICER_WORKING_COPY_DIR:
        target = SLICER_WORKING_COPY_DIR
    elif TEMP_DIR != _DEFAULT_TEMP_DIR:
        target = os.path.join(TEMP_DIR, "slicer_working_copies")
    else:
        target = SLICER_WORKING_COPY_DIR
    os.makedirs(target, exist_ok=True)
    return target
from core.library.paths import resolve_library_mode
from core.library.store import (
    LibraryBoundaryError,
    LibraryCorruptedError,
    LibraryDisabledError,
    LibraryError,
    LibraryObjectConflictError,
    LibrarySourceReplacedError,
    LibraryStore,
    LibraryVersionIncompatibleError,
)
from core.slicer import launch_slicer

router = APIRouter(
    prefix="/api/library",
    tags=["Library"],
    dependencies=[Depends(require_local_app_origin)],
)
log = get_logger(__name__)

_ALLOWED_ARCHIVE_SUFFIXES = frozenset(
    {".3mf", ".stl", ".svg", ".lum", ".zip", ".png", ".jpg", ".jpeg", ".webp", ".json"}
)


def _require_desktop_library_token(
    x_lumina_library_token: str | None = Header(default=None),
) -> None:
    """Enforce private desktop session token; close endpoint when desktop session is absent."""
    expected = os.environ.get("LUMINA_LIBRARY_DESKTOP_TOKEN", "").strip()
    if not expected:
        raise HTTPException(
            status_code=403,
            detail="External library indexing is closed without an active desktop host session.",
        )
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
    mode = resolve_library_mode()
    if store is None:
        return LibraryStatusResponse(enabled=False, mode=mode)
    try:
        status = store.get_status()
    except LibraryVersionIncompatibleError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "status": "error",
                "code": "library_version_incompatible",
                "recoverable": True,
                "message": str(exc),
            },
        ) from exc
    except LibraryDisabledError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "status": "error",
                "code": "library_disabled",
                "recoverable": True,
                "message": str(exc),
            },
        ) from exc
    except LibraryBoundaryError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "status": "error",
                "code": "library_boundary_error",
                "recoverable": True,
                "message": str(exc),
            },
        ) from exc
    except LibraryCorruptedError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "status": "error",
                "code": "library_corrupted",
                "recoverable": True,
                "message": str(exc),
            },
        ) from exc
    return LibraryStatusResponse(enabled=True, mode=mode, **status)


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
            content={
                **LibraryDeliveryResponse(
                    status="error",
                    message="本地作品库当前未启用",
                ).model_dump(),
                "code": "library_disabled",
            },
        )

    file_id = extract_file_id_from_download_url(request.download_url) if request.download_url else None
    expected_key: str | None = None
    expected_sha256: str | None = None
    if file_id is not None:
        initial_entry = registry.get_entry(file_id)
        if initial_entry is not None:
            expected_key = initial_entry.get("_path_key") or initial_entry.get("physical_key")
            expected_sha256 = initial_entry.get("content_sha256")

    source_path, validation_error = resolve_output_artifact_source(
        download_url=request.download_url,
        file_path=request.file_path,
        registry=registry,
        allowed_suffixes=_ALLOWED_ARCHIVE_SUFFIXES,
        invalid_suffix_message="不支持归档该文件类型",
        outside_output_message="只能归档 Lumina 输出目录中的已生成产物",
        missing_message="找不到要存入作品库的文件，可能已被清理或尚未生成",
    )
    if validation_error is not None or source_path is None:
        return JSONResponse(
            status_code=400,
            content=LibraryDeliveryResponse(
                status="error",
                message=validation_error or "无效的文件来源",
            ).model_dump(),
        )

    # Derive verified format from actual source file suffix (do not blindly trust format_hint)
    actual_ext = os.path.splitext(source_path)[1].lstrip(".").lower()
    verified_format = "lumina" if actual_ext == "lum" else actual_ext

    try:
        with registry.read_lease(
            source_path,
            file_id=file_id,
            expected_key=expected_key,
            expected_sha256=expected_sha256,
        ) as lease:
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
                format_hint=verified_format,
                kind=request.kind,
                summary=request.summary,
                dispatch_state="saved",
                source_fd=lease.fd if lease is not None else None,
                expected_source_sha256=lease.content_sha256 if lease is not None else expected_sha256,
            )
            install_library_preview(registry, store, file_id, delivery)
    except (FileIdentityMismatchError, LibrarySourceReplacedError):
        return JSONResponse(
            status_code=409,
            content={
                **LibraryDeliveryResponse(
                    status="error",
                    message="源文件已被并发替换或缺少内容校验摘要，请刷新或重新生成后重试。",
                ).model_dump(),
                "code": "source_file_replaced",
            },
        )
    except SourceFileUnreadableError:
        return JSONResponse(
            status_code=409,
            content={
                **LibraryDeliveryResponse(
                    status="error",
                    message="源文件当前不可读或权限已变更，请刷新或重新生成后重试。",
                ).model_dump(),
                "code": "source_file_unreadable",
            },
        )
    except FileNotFoundError:
        return JSONResponse(
            status_code=410,
            content={
                **LibraryDeliveryResponse(
                    status="error",
                    message="找不到要存入作品库的文件，可能已被清理或尚未生成",
                ).model_dump(),
                "code": "source_file_unavailable",
            },
        )
    except LibraryVersionIncompatibleError as exc:
        return JSONResponse(
            status_code=409,
            content={
                **LibraryDeliveryResponse(status="error", message=str(exc)).model_dump(),
                "code": "library_version_incompatible",
            },
        )
    except LibraryObjectConflictError as exc:
        return JSONResponse(
            status_code=409,
            content={
                **LibraryDeliveryResponse(status="error", message=str(exc)).model_dump(),
                "code": "library_object_conflict",
            },
        )
    except LibraryBoundaryError as exc:
        return JSONResponse(
            status_code=400,
            content=LibraryDeliveryResponse(status="error", message=str(exc)).model_dump(),
        )
    except LibraryDisabledError as exc:
        return JSONResponse(
            status_code=503,
            content={
                **LibraryDeliveryResponse(status="error", message=str(exc)).model_dump(),
                "code": "library_disabled",
            },
        )
    except LibraryCorruptedError as exc:
        return JSONResponse(
            status_code=503,
            content={
                **LibraryDeliveryResponse(status="error", message=str(exc)).model_dump(),
                "code": "library_corrupted",
            },
        )
    except (LibraryError, OSError) as exc:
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
            content={
                **LibraryDeliveryResponse(
                    status="error",
                    message="本地作品库当前未启用",
                ).model_dump(),
                "code": "library_disabled",
            },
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
    except LibraryVersionIncompatibleError as exc:
        return JSONResponse(
            status_code=409,
            content={
                **LibraryDeliveryResponse(status="error", message=str(exc)).model_dump(),
                "code": "library_version_incompatible",
            },
        )
    except LibraryObjectConflictError as exc:
        return JSONResponse(
            status_code=409,
            content={
                **LibraryDeliveryResponse(status="error", message=str(exc)).model_dump(),
                "code": "library_object_conflict",
            },
        )
    except LibraryDisabledError as exc:
        return JSONResponse(
            status_code=503,
            content={
                **LibraryDeliveryResponse(status="error", message=str(exc)).model_dump(),
                "code": "library_disabled",
            },
        )
    except LibraryCorruptedError as exc:
        return JSONResponse(
            status_code=503,
            content={
                **LibraryDeliveryResponse(status="error", message=str(exc)).model_dump(),
                "code": "library_corrupted",
            },
        )
    except (LibraryError, OSError) as exc:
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
    cursor_pinned: int | None = Query(default=None, ge=0, le=1),
    cursor_updated_at: str | None = Query(default=None),
    cursor_id: str | None = Query(default=None),
    store: LibraryStore | None = Depends(get_library_store),
) -> LibraryWorksListResponse:
    """Cursor-paginated list of works in the local library."""
    if store is None:
        return LibraryWorksListResponse(items=[], has_more=False, next_cursor=None)
    try:
        page = store.list_works(
            limit=limit,
            cursor_pinned=cursor_pinned,
            cursor_updated_at=cursor_updated_at,
            cursor_id=cursor_id,
        )
    except LibraryVersionIncompatibleError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "status": "error",
                "code": "library_version_incompatible",
                "recoverable": True,
                "message": str(exc),
            },
        ) from exc
    except LibraryDisabledError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "status": "error",
                "code": "library_disabled",
                "recoverable": True,
                "message": str(exc),
            },
        ) from exc
    except LibraryCorruptedError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "status": "error",
                "code": "library_corrupted",
                "recoverable": True,
                "message": str(exc),
            },
        ) from exc
    return LibraryWorksListResponse(**page)


@router.post("/reconcile", response_model=LibraryReconcileResponse)
def reconcile_library(
    store: LibraryStore | None = Depends(get_library_store),
) -> LibraryReconcileResponse:
    """Run pending journal & staging crash recovery reconciliation."""
    if store is None:
        return LibraryReconcileResponse(status="disabled")
    try:
        stats = store.reconcile_pending()
    except LibraryVersionIncompatibleError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "status": "error",
                "code": "library_version_incompatible",
                "recoverable": True,
                "message": str(exc),
            },
        ) from exc
    except LibraryDisabledError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "status": "error",
                "code": "library_disabled",
                "recoverable": True,
                "message": str(exc),
            },
        ) from exc
    except LibraryCorruptedError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "status": "error",
                "code": "library_corrupted",
                "recoverable": True,
                "message": str(exc),
            },
        ) from exc
    return LibraryReconcileResponse(status="success", **stats)


@router.post("/slicer/reopen", response_model=SlicerLaunchResponse)
def reopen_library_asset_in_slicer(
    request: LibraryReopenSlicerRequest,
    registry: FileRegistry = Depends(get_file_registry),
    store: LibraryStore | None = Depends(get_library_store),
) -> SlicerLaunchResponse:
    """Reopen a verified ready managed 3MF asset in a slicer via a fresh isolated working copy."""
    if store is None:
        return JSONResponse(
            status_code=503,
            content={
                **SlicerLaunchResponse(
                    status="error",
                    message="本地作品库当前未启用",
                ).model_dump(),
                "code": "library_disabled",
            },
        )

    reopen_delivery = None
    delivery_payload = None
    if request.op_id:
        try:
            claim_outcome, reopen_delivery = store.claim_reopen_delivery(
                request.asset_id,
                op_id=request.op_id,
                slicer=request.slicer_id,
            )
            delivery_payload = reopen_delivery.to_dict()
        except FileNotFoundError:
            return JSONResponse(
                status_code=404,
                content=SlicerLaunchResponse(
                    status="error",
                    message="作品库中找不到该受管 3MF 原件",
                ).model_dump(),
            )
        except LibraryVersionIncompatibleError as exc:
            return JSONResponse(
                status_code=409,
                content={
                    **SlicerLaunchResponse(
                        status="error",
                        message=str(exc),
                    ).model_dump(),
                    "code": "library_version_incompatible",
                },
            )
        except LibraryObjectConflictError as exc:
            return JSONResponse(
                status_code=409,
                content={
                    **SlicerLaunchResponse(
                        status="error",
                        message=str(exc),
                    ).model_dump(),
                    "code": "library_object_conflict",
                },
            )
        except LibraryDisabledError as exc:
            return JSONResponse(
                status_code=503,
                content={
                    **SlicerLaunchResponse(
                        status="error",
                        message=str(exc),
                    ).model_dump(),
                    "code": "library_disabled",
                },
            )
        except LibraryCorruptedError as exc:
            return JSONResponse(
                status_code=503,
                content={
                    **SlicerLaunchResponse(
                        status="error",
                        message=str(exc),
                    ).model_dump(),
                    "code": "library_corrupted",
                },
            )
        if claim_outcome == "already_dispatched":
            return SlicerLaunchResponse(
                status="success",
                message="该重开请求已发送至切片软件，未重复启动。",
                library_delivery=delivery_payload,
            )
        if claim_outcome in {"in_progress", "dispatch_unknown"}:
            return JSONResponse(
                status_code=409,
                content={
                    **SlicerLaunchResponse(
                        status="error",
                        message="该重开请求正在执行或上次状态未知，已阻止重复启动。",
                        library_delivery=delivery_payload,
                    ).model_dump(),
                    "code": "library_object_conflict",
                },
            )

    slicers, slicer_available = resolve_available_slicers(request.slicer_id, request.slicer_path)
    if not slicer_available:
        delivery_payload = _safe_update_dispatch_state(store, reopen_delivery, "launch_failed", request.slicer_id)
        return JSONResponse(
            status_code=404,
            content=SlicerLaunchResponse(
                status="error",
                message=f"未找到切片软件: {request.slicer_id}",
                library_delivery=delivery_payload,
            ).model_dump(),
        )

    try:
        copy_path = str(
            store.create_isolated_slicer_copy(
                request.asset_id,
                target_dir=_resolve_slicer_working_copy_dir(),
                allowed_formats=("3mf",),
                allowed_kinds=("model",),
                verify_3mf_zip=True,
            )
        )
        register_slicer_working_copy(registry, copy_path, session_prefix="slicer-reopen")
    except FileNotFoundError:
        delivery_payload = _safe_update_dispatch_state(store, reopen_delivery, "launch_failed", request.slicer_id)
        return JSONResponse(
            status_code=404,
            content=SlicerLaunchResponse(
                status="error",
                message="作品库中找不到该受管 3MF 原件",
                library_delivery=delivery_payload,
            ).model_dump(),
        )
    except LibraryVersionIncompatibleError as exc:
        delivery_payload = _safe_update_dispatch_state(store, reopen_delivery, "launch_failed", request.slicer_id)
        return JSONResponse(
            status_code=409,
            content={
                **SlicerLaunchResponse(
                    status="error",
                    message=str(exc),
                    library_delivery=delivery_payload,
                ).model_dump(),
                "code": "library_version_incompatible",
            },
        )
    except LibraryDisabledError as exc:
        delivery_payload = _safe_update_dispatch_state(store, reopen_delivery, "launch_failed", request.slicer_id)
        return JSONResponse(
            status_code=503,
            content={
                **SlicerLaunchResponse(
                    status="error",
                    message=str(exc),
                    library_delivery=delivery_payload,
                ).model_dump(),
                "code": "library_disabled",
            },
        )
    except LibraryCorruptedError as exc:
        delivery_payload = _safe_update_dispatch_state(store, reopen_delivery, "launch_failed", request.slicer_id)
        return JSONResponse(
            status_code=503,
            content={
                **SlicerLaunchResponse(
                    status="error",
                    message=str(exc),
                    library_delivery=delivery_payload,
                ).model_dump(),
                "code": "library_corrupted",
            },
        )
    except LibraryBoundaryError as exc:
        delivery_payload = _safe_update_dispatch_state(store, reopen_delivery, "launch_failed", request.slicer_id)
        return JSONResponse(
            status_code=400,
            content=SlicerLaunchResponse(
                status="error",
                message=str(exc),
                library_delivery=delivery_payload,
            ).model_dump(),
        )
    except Exception as exc:
        delivery_payload = _safe_update_dispatch_state(store, reopen_delivery, "launch_failed", request.slicer_id)
        log.error("Library slicer reopen copy failed", extra={"event": "library_slicer_reopen_copy_failed", "error": str(exc)})
        return JSONResponse(
            status_code=500,
            content=SlicerLaunchResponse(
                status="error",
                message="准备切片器隔离副本失败",
                library_delivery=delivery_payload,
            ).model_dump(),
        )

    try:
        store.verify_slicer_working_copy(request.asset_id, copy_path)
    except LibraryVersionIncompatibleError as exc:
        delivery_payload = _safe_update_dispatch_state(store, reopen_delivery, "launch_failed", request.slicer_id)
        return JSONResponse(
            status_code=409,
            content={
                **SlicerLaunchResponse(
                    status="error",
                    message=str(exc),
                    library_delivery=delivery_payload,
                ).model_dump(),
                "code": "library_version_incompatible",
            },
        )
    except (LibraryObjectConflictError, FileNotFoundError, OSError, ValueError):
        delivery_payload = _safe_update_dispatch_state(store, reopen_delivery, "launch_failed", request.slicer_id)
        return JSONResponse(
            status_code=409,
            content={
                **SlicerLaunchResponse(
                    status="error",
                    message="切片器隔离副本在启动前发生变更，已中止启动。",
                    library_delivery=delivery_payload,
                ).model_dump(),
                "code": "library_object_conflict",
            },
        )

    try:
        success, message = launch_slicer(request.slicer_id, copy_path, slicers)
    except (OSError, RuntimeError, ValueError):
        delivery_payload = _safe_update_dispatch_state(store, reopen_delivery, "launch_failed", request.slicer_id)
        return JSONResponse(
            status_code=500,
            content=SlicerLaunchResponse(
                status="error",
                message="启动切片器失败，请确认切片软件可用后再试。",
                library_delivery=delivery_payload,
            ).model_dump(),
        )
    if not success:
        delivery_payload = _safe_update_dispatch_state(store, reopen_delivery, "launch_failed", request.slicer_id)
        status_code = 404 if "not found" in message.lower() else 500
        return JSONResponse(
            status_code=status_code,
            content=SlicerLaunchResponse(
                status="error",
                message=f"未找到切片软件: {request.slicer_id}" if status_code == 404 else "启动切片器失败，请确认切片软件可用后再试。",
                library_delivery=delivery_payload,
            ).model_dump(),
        )
    delivery_payload = _safe_update_dispatch_state(store, reopen_delivery, "dispatched", request.slicer_id)
    return SlicerLaunchResponse(status="success", message=message, library_delivery=delivery_payload)
