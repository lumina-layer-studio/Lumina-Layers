"""Slicer domain API router.
Slicer 领域 API 路由模块 — 切片软件检测、共享产物解析与安全隔离直发端点。
"""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from urllib.parse import urlparse

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from api.dependencies import get_file_registry, get_library_store
from api.file_paths import compute_file_sha256
from api.file_registry import FileIdentityMismatchError, FileRegistry, SourceFileUnreadableError
from api.local_origin_guard import require_local_app_origin
from api.schemas.slicer import (
    SlicerCustomPathRequest,
    SlicerCustomPathResponse,
    SlicerDetectResponse,
    SlicerInfo,
    SlicerLaunchRequest,
    SlicerLaunchResponse,
)
from api.structured_logging import get_logger
from config import OUTPUT_DIR, SLICER_WORKING_COPY_DIR, TEMP_DIR
from core.library.metadata import verify_3mf_archive
from core.library.store import (
    DeliveryRecordResult,
    LibraryBoundaryError,
    LibraryCorruptedError,
    LibraryDisabledError,
    LibraryObjectConflictError,
    LibrarySourceReplacedError,
    LibraryStore,
    LibraryVersionIncompatibleError,
    _sanitize_stem,
)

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
from core.slicer import (
    DetectedSlicer,
    detect_installed_slicers,
    launch_slicer,
    validate_custom_slicer_path,
)

router = APIRouter(
    prefix="/api/slicer",
    tags=["Slicer"],
    dependencies=[Depends(require_local_app_origin)],
)
log = get_logger(__name__)
_SLICER_LAUNCH_COPY_TTL_SECONDS = 60 * 60
_ALLOWED_SLICER_LAUNCH_SUFFIXES = frozenset({".3mf"})
SLICER_LAUNCH_COPY_FAILED_MESSAGE = "准备切片器打开文件失败，请重新生成 3MF 后再试。"
SLICER_LAUNCH_LIBRARY_SAVE_FAILED_MESSAGE = "作品库原件持久化保存失败（可能磁盘空间不足或目录不可写），已中止直发以防作品丢失。"
SLICER_LAUNCH_FAILED_MESSAGE = "启动切片器失败，请确认切片软件可用后再试。"
SLICER_LAUNCH_SAVED_RETRY_SUFFIX = " 原件已安全保存至本地作品库，您可稍后重试打开切片软件。"
SLICER_LAUNCH_SOURCE_MISSING_MESSAGE = "找不到要打开的 3MF 文件，请重新生成 3MF 后再试。"
_API_FILES_PREFIX = "/api/files/"


def _remove_launch_copy(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def extract_file_id_from_download_url(download_url: str | None) -> str | None:
    """Extract a validated single-segment file_id from a local `/api/files/<id>` URL."""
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
        or any(char.isspace() for char in file_id)
    ):
        return None
    return file_id


def resolve_output_artifact_path(
    file_path: str,
    *,
    allowed_suffixes: frozenset[str] = _ALLOWED_SLICER_LAUNCH_SUFFIXES,
    invalid_suffix_message: str = "仅支持打开 Lumina 生成的 3MF 文件",
    outside_output_message: str = "只能打开 Lumina 输出目录中的 3MF 文件",
    missing_message: str = SLICER_LAUNCH_SOURCE_MISSING_MESSAGE,
) -> tuple[str | None, str | None]:
    """Validate that *file_path* resolves to an existing file inside OUTPUT_DIR with allowed suffix."""
    real_source_path = os.path.realpath(file_path)
    real_output_dir = os.path.realpath(OUTPUT_DIR)
    suffix = os.path.splitext(real_source_path)[1].lower()
    if suffix not in allowed_suffixes:
        if suffix == ".zip" and allowed_suffixes == _ALLOWED_SLICER_LAUNCH_SUFFIXES:
            return None, "压缩包（ZIP）不能直接在切片软件中打开，请先下载解压后再打开其中的 3MF 文件"
        return None, invalid_suffix_message
    try:
        if os.path.commonpath([real_output_dir, real_source_path]) != real_output_dir:
            return None, outside_output_message
    except ValueError:
        return None, outside_output_message
    if not os.path.isfile(real_source_path):
        return None, missing_message
    return real_source_path, None


def resolve_output_artifact_source(
    *,
    download_url: str | None,
    file_path: str | None,
    registry: FileRegistry,
    allowed_suffixes: frozenset[str] = _ALLOWED_SLICER_LAUNCH_SUFFIXES,
    invalid_suffix_message: str = "仅支持打开 Lumina 生成的 3MF 文件",
    outside_output_message: str = "只能打开 Lumina 输出目录中的 3MF 文件",
    missing_message: str = SLICER_LAUNCH_SOURCE_MISSING_MESSAGE,
) -> tuple[str | None, str | None]:
    """Shared artifact resolver for both direct slicer launch and explicit library archive."""
    if download_url:
        file_id = extract_file_id_from_download_url(download_url)
        if file_id is None:
            return None, missing_message
        entry = registry.get_entry(file_id)
        if entry is None or entry.get("is_public") is False:
            return None, missing_message
        resolved = registry.resolve(file_id)
        if resolved is None:
            return None, missing_message
        source_path, _filename = resolved
        return resolve_output_artifact_path(
            source_path,
            allowed_suffixes=allowed_suffixes,
            invalid_suffix_message=invalid_suffix_message,
            outside_output_message=outside_output_message,
            missing_message=missing_message,
        )
    if file_path:
        return resolve_output_artifact_path(
            file_path,
            allowed_suffixes=allowed_suffixes,
            invalid_suffix_message=invalid_suffix_message,
            outside_output_message=outside_output_message,
            missing_message=missing_message,
        )
    return None, missing_message


def resolve_available_slicers(
    slicer_id: str,
    slicer_path: str | None = None,
) -> tuple[list[DetectedSlicer], bool]:
    """Return `(known_slicers, target_available)` including validated custom slicer path."""
    slicers = detect_installed_slicers()
    if slicer_path:
        custom_slicer = validate_custom_slicer_path(slicer_path)
        if custom_slicer is not None and custom_slicer.id == slicer_id:
            slicers = [custom_slicer] + [s for s in slicers if s.id != custom_slicer.id]
    return slicers, any(s.id == slicer_id for s in slicers)


def register_slicer_working_copy(
    registry: FileRegistry,
    copy_path: str,
    *,
    session_prefix: str = "slicer-launch",
) -> None:
    """Register an isolated slicer working copy retained until explicit cleanup (unknown external slicer state)."""
    registry.register_path(
        session_id=f"{session_prefix}:{uuid.uuid4().hex}",
        path=copy_path,
        filename=os.path.basename(copy_path),
        ttl_seconds=None,
        purpose="slicer_working_copy",
    )


def _create_launch_copy(
    file_path: str,
    registry: FileRegistry,
    *,
    display_name: str | None = None,
    library_store: LibraryStore | None = None,
    asset_id: str | None = None,
    source_fd: int | None = None,
    expected_sha256: str | None = None,
) -> str:
    """Create a byte-verified, isolated `.3mf` working copy for an external slicer.

    When *library_store* and *asset_id* are provided, delegates directly to
    ``LibraryStore.create_isolated_slicer_copy(..., verify_3mf_zip=True)`` so direct launch
    and library reopen share one unified verification and copy path.
    When the local library is explicitly disabled, copies from *file_path* while forcing
    the verified `.3mf` extension (never taking the extension from *display_name*).
    """
    working_copy_dir = _resolve_slicer_working_copy_dir()
    if library_store is not None and asset_id is not None:
        launch_copy_path = str(
            library_store.create_isolated_slicer_copy(
                asset_id,
                target_dir=working_copy_dir,
                display_name=display_name,
                allowed_formats=("3mf",),
                allowed_kinds=("model",),
                verify_3mf_zip=True,
            )
        )
    else:
        src_ext = os.path.splitext(os.path.basename(file_path))[1].lower()
        forced_ext = src_ext if src_ext in _ALLOWED_SLICER_LAUNCH_SUFFIXES else ".3mf"
        raw_prefix = (display_name or "").strip() or os.path.splitext(os.path.basename(file_path))[0]
        stem = _sanitize_stem(raw_prefix)
        fd, launch_copy_path = tempfile.mkstemp(
            prefix=f"{stem}_launch_",
            suffix=forced_ext,
            dir=working_copy_dir,
        )
        os.close(fd)
        try:
            pre_source_id: tuple[int, int] | None = None
            if source_fd is not None:
                pre_st = os.fstat(source_fd)
                pre_source_id = (pre_st.st_dev, pre_st.st_ino)
                dup_fd: int | None = os.dup(source_fd)
                try:
                    os.lseek(dup_fd, 0, os.SEEK_SET)
                    src_fh = os.fdopen(dup_fd, "rb", closefd=True)
                    dup_fd = None
                    with src_fh, open(launch_copy_path, "wb") as dst_fh:
                        shutil.copyfileobj(src_fh, dst_fh)
                finally:
                    if dup_fd is not None:
                        try:
                            os.close(dup_fd)
                        except OSError:
                            pass
            else:
                shutil.copyfile(file_path, launch_copy_path)
            if expected_sha256 is not None:
                copied_sha256 = compute_file_sha256(launch_copy_path)
                if copied_sha256 != expected_sha256:
                    raise FileIdentityMismatchError(
                        f"Source file at {file_path} content changed during launch copy"
                    )
                if source_fd is not None and pre_source_id is not None:
                    post_st = os.fstat(source_fd)
                    if (post_st.st_dev, post_st.st_ino) != pre_source_id:
                        raise FileIdentityMismatchError(
                            f"Source file at {file_path} physical identity changed during launch copy"
                        )
            if not verify_3mf_archive(launch_copy_path):
                raise LibraryBoundaryError("3MF file failed archive integrity verification")
            os.chmod(launch_copy_path, 0o644)
        except Exception:
            _remove_launch_copy(launch_copy_path)
            raise

    try:
        register_slicer_working_copy(registry, launch_copy_path, session_prefix="slicer-launch")
    except Exception:
        _remove_launch_copy(launch_copy_path)
        raise
    return launch_copy_path


def _slicer_launch_failure_extra(
    *,
    request: SlicerLaunchRequest,
    status_code: int,
    original_file_path: str,
    safe_message: str,
    error: BaseException | None = None,
    error_type: str | None = None,
    error_message: str | None = None,
    launch_copy_path: str | None = None,
) -> dict[str, object]:
    """Build actionable launch-failure fields while responses stay safe."""
    resolved_error_type = error_type or (
        type(error).__name__ if error is not None else "SlicerLaunchFailed"
    )
    resolved_error_message = (
        str(error)
        if error is not None
        else error_message
        if error_message is not None
        else safe_message
    )
    extra: dict[str, object] = {
        "status_code": status_code,
        "slicer_id": request.slicer_id,
        "original_file_path": original_file_path,
        "safe_message": safe_message,
        "error_type": resolved_error_type,
        "error_message": resolved_error_message,
    }
    if launch_copy_path is not None:
        extra["launch_copy_path"] = launch_copy_path
        extra["launch_copy_filename"] = os.path.basename(launch_copy_path)
    return extra


def _log_slicer_launch_copy_failed(
    *,
    request: SlicerLaunchRequest,
    status_code: int,
    original_file_path: str,
    safe_message: str,
    error: BaseException,
) -> None:
    """Log launch-copy preparation failures."""
    log.error(
        "Slicer launch failed",
        extra={
            "event": "slicer_launch_copy_failed",
            **_slicer_launch_failure_extra(
                request=request,
                status_code=status_code,
                original_file_path=original_file_path,
                safe_message=safe_message,
                error=error,
            ),
        },
    )


def _log_slicer_launch_failed(
    *,
    request: SlicerLaunchRequest,
    status_code: int,
    original_file_path: str,
    safe_message: str,
    launch_copy_path: str,
    error: BaseException | None = None,
    error_type: str | None = None,
    error_message: str | None = None,
) -> None:
    """Log slicer process launch failures."""
    log.error(
        "Slicer launch failed",
        extra={
            "event": "slicer_launch_failed",
            **_slicer_launch_failure_extra(
                request=request,
                status_code=status_code,
                original_file_path=original_file_path,
                safe_message=safe_message,
                error=error,
                error_type=error_type,
                error_message=error_message,
                launch_copy_path=launch_copy_path,
            ),
        },
    )


def _to_slicer_info(slicer: DetectedSlicer) -> SlicerInfo:
    """Build slicer metadata for the local desktop client."""
    return SlicerInfo(
        id=slicer.id,
        display_name=slicer.display_name,
        exe_path=slicer.exe_path,
        source=slicer.source,
    )


def install_library_preview(
    registry: FileRegistry, store: LibraryStore, file_id: str | None, delivery: DeliveryRecordResult,
) -> None:
    """Best effort only, after committing the independently verified print artifact."""
    if not file_id:
        return
    try:
        entry = registry.get_entry(file_id)
        if not entry or entry["content_sha256"] != delivery.sha256 or not entry.get("library_preview"):
            return
        path, key, digest = entry["library_preview"]
        with registry.read_lease(path, expected_key=key, expected_sha256=digest) as preview:
            store.install_preview(delivery, preview.fd, digest)
    except Exception:
        log.warning("Could not install library preview for %s", delivery.asset_id, exc_info=True)
        try:
            store.mark_preview_failed(delivery)
        except Exception:
            log.warning("Could not persist preview status for %s", delivery.asset_id, exc_info=True)


def _safe_update_dispatch_state(
    library_store: LibraryStore | None,
    delivery: DeliveryRecordResult | None,
    state: str,
    slicer_id: str,
) -> dict[str, object] | None:
    if delivery is None:
        return None
    if library_store is None:
        return {**delivery.to_dict(), "dispatch_state": state}
    try:
        library_store.update_delivery_dispatch_state(delivery.op_id, state, slicer=slicer_id)
        return {**delivery.to_dict(), "dispatch_state": state}
    except Exception as exc:
        log.warning(
            "Failed to update library delivery dispatch state",
            extra={
                "event": "library_dispatch_state_update_failed",
                "op_id": delivery.op_id,
                "target_state": state,
                "error_message": str(exc),
            },
        )
        return {**delivery.to_dict(), "dispatch_state": "dispatch_unknown" if state == "dispatched" else delivery.dispatch_state}


@router.get("/detect")
def detect_slicers() -> SlicerDetectResponse:
    """扫描系统已安装的切片软件。"""
    slicers = detect_installed_slicers()
    return SlicerDetectResponse(slicers=[_to_slicer_info(s) for s in slicers])


@router.post("/custom-path/validate")
def validate_custom_slicer_path_endpoint(
    request: SlicerCustomPathRequest,
) -> SlicerCustomPathResponse:
    """校验用户手动提供的切片软件路径。"""
    slicer = validate_custom_slicer_path(request.path)
    if slicer is None:
        return JSONResponse(
            status_code=400,
            content=SlicerCustomPathResponse(
                status="error",
                message="未识别到受支持的切片软件，请确认路径指向 .app 应用包。",
                slicer=None,
            ).model_dump(),
        )
    return SlicerCustomPathResponse(
        status="success",
        message=f"已识别 {slicer.display_name}",
        slicer=_to_slicer_info(slicer),
    )


@router.post("/launch")
def launch_slicer_endpoint(
    request: SlicerLaunchRequest,
    registry: FileRegistry = Depends(get_file_registry),
    library_store: LibraryStore | None = Depends(get_library_store),
) -> SlicerLaunchResponse:
    """启动切片软件打开指定 3MF 文件。

    直发前先将 3MF 原件以原子方式持久化落地至受管作品库，再从已核验的 ready 原件
    派生独立可写工作副本交予外部切片器（与重开共用实现），确保发送内容与落库回执字节完全一致。
    """
    file_id = extract_file_id_from_download_url(request.download_url) if request.download_url else None
    expected_key: str | None = None
    expected_sha256: str | None = None
    if file_id is not None:
        initial_entry = registry.get_entry(file_id)
        if initial_entry is not None:
            expected_key = initial_entry.get("_path_key") or initial_entry.get("physical_key")
            expected_sha256 = initial_entry.get("content_sha256")

    source_file_path, validation_error = resolve_output_artifact_source(
        download_url=request.download_url,
        file_path=request.file_path,
        registry=registry,
    )
    if validation_error is not None:
        return JSONResponse(
            status_code=400,
            content=SlicerLaunchResponse(
                status="error",
                message=validation_error,
            ).model_dump(),
        )
    assert source_file_path is not None

    delivery: DeliveryRecordResult | None = None
    delivery_payload: dict[str, object] | None = None

    try:
        lease_cm = registry.read_lease(
            source_file_path,
            file_id=file_id,
            expected_key=expected_key,
            expected_sha256=expected_sha256,
        )
        lease = lease_cm.__enter__()
    except FileIdentityMismatchError:
        return JSONResponse(
            status_code=409,
            content={
                **SlicerLaunchResponse(
                    status="error",
                    message="源 3MF 文件已被并发替换或缺少内容校验摘要，请刷新或重新生成后重试。",
                ).model_dump(),
                "code": "source_file_replaced",
            },
        )
    except SourceFileUnreadableError:
        return JSONResponse(
            status_code=409,
            content={
                **SlicerLaunchResponse(
                    status="error",
                    message="源 3MF 文件当前不可读或权限已变更，请刷新或重新生成后重试。",
                ).model_dump(),
                "code": "source_file_unreadable",
            },
        )
    except FileNotFoundError:
        return JSONResponse(
            status_code=410,
            content={
                **SlicerLaunchResponse(
                    status="error",
                    message=SLICER_LAUNCH_SOURCE_MISSING_MESSAGE,
                ).model_dump(),
                "code": "source_file_unavailable",
            },
        )

    try:
        if library_store is not None:
            try:
                delivery = library_store.record_managed_delivery(
                    source_file_path,
                    via="slicer_direct",
                    op_id=request.op_id,
                    title=request.title,
                    mode=request.mode,
                    work_id=request.work_id,
                    task_id=request.task_id,
                    project_id=request.project_id,
                    revision_id=request.revision_id,
                    base_revision_id=request.base_revision_id,
                    dirty_draft=request.dirty_draft,
                    slicer=request.slicer_id,
                    format_hint="3mf",
                    kind="model",
                    summary=request.summary,
                    dispatch_state="saved",
                    source_fd=lease.fd if lease is not None else None,
                    expected_source_sha256=lease.content_sha256 if lease is not None else expected_sha256,
                )
                install_library_preview(registry, library_store, file_id, delivery)
                delivery_payload = delivery.to_dict()
            except LibrarySourceReplacedError:
                return JSONResponse(
                    status_code=409,
                    content={
                        **SlicerLaunchResponse(
                            status="error",
                            message="源 3MF 文件已被并发替换，请刷新后重试。",
                        ).model_dump(),
                        "code": "source_file_replaced",
                    },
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
            except Exception as exc:
                _log_slicer_launch_copy_failed(
                    request=request,
                    status_code=500,
                    original_file_path=source_file_path,
                    safe_message=SLICER_LAUNCH_LIBRARY_SAVE_FAILED_MESSAGE,
                    error=exc,
                )
                return JSONResponse(
                    status_code=500,
                    content=SlicerLaunchResponse(
                        status="error",
                        message=f"{SLICER_LAUNCH_LIBRARY_SAVE_FAILED_MESSAGE} {exc}",
                    ).model_dump(),
                )

            # P1-2: Atomically claim launch rights BEFORE probing/copying/launching to prevent double-launch
            claim_outcome, claimed_delivery = library_store.try_claim_delivery_dispatch(
                delivery.op_id,
                slicer=request.slicer_id,
            )
            if claimed_delivery is not None:
                delivery = claimed_delivery
                delivery_payload = delivery.to_dict()
            if claim_outcome == "already_dispatched":
                return SlicerLaunchResponse(
                    status="success",
                    message="该交付已发送至切片软件，未重复启动。",
                    library_delivery=delivery_payload,
                )
            if claim_outcome == "in_progress":
                return JSONResponse(
                    status_code=409,
                    content={
                        **SlicerLaunchResponse(
                            status="error",
                            message="该交付正在启动切片软件，请勿重复提交。",
                            library_delivery=delivery_payload,
                        ).model_dump(),
                        "code": "library_object_conflict",
                    },
                )
            if claim_outcome == "dispatch_unknown":
                return JSONResponse(
                    status_code=409,
                    content={
                        **SlicerLaunchResponse(
                            status="error",
                            message="上次启动切片软件的结果未知，已阻止自动重复启动。",
                            library_delivery=delivery_payload,
                        ).model_dump(),
                        "code": "library_object_conflict",
                    },
                )

        # Get fresh slicer list (even if slicer is missing, canonical original is already saved!)
        slicers, slicer_available = resolve_available_slicers(request.slicer_id, request.slicer_path)
        if not slicer_available:
            delivery_payload = _safe_update_dispatch_state(
                library_store, delivery, "launch_failed", request.slicer_id
            )
            return JSONResponse(
                status_code=404,
                content=SlicerLaunchResponse(
                    status="error",
                    message=f"未找到切片软件: {request.slicer_id}",
                    library_delivery=delivery_payload,
                ).model_dump(),
            )

        # Derive byte-verified isolated working copy via unified LibraryStore path (same as reopen!)
        try:
            copy_source_path = (
                str(library_store.root / delivery.managed_relpath)
                if library_store is not None and delivery is not None and delivery.managed_relpath
                else source_file_path
            )
            launch_file_path = _create_launch_copy(
                copy_source_path,
                registry,
                display_name=request.title,
                library_store=library_store,
                asset_id=delivery.asset_id if delivery is not None else None,
                source_fd=(lease.fd if (lease is not None and delivery is None) else None),
                expected_sha256=(
                    lease.content_sha256
                    if (lease is not None and delivery is None)
                    else None
                ),
            )
        except FileIdentityMismatchError:
            delivery_payload = _safe_update_dispatch_state(
                library_store, delivery, "launch_failed", request.slicer_id
            )
            return JSONResponse(
                status_code=409,
                content={
                    **SlicerLaunchResponse(
                        status="error",
                        message="源 3MF 文件已被并发替换，请刷新后重试。",
                        library_delivery=delivery_payload,
                    ).model_dump(),
                    "code": "source_file_replaced",
                },
            )
        except LibraryBoundaryError as exc:
            delivery_payload = _safe_update_dispatch_state(
                library_store, delivery, "launch_failed", request.slicer_id
            )
            return JSONResponse(
                status_code=400,
                content=SlicerLaunchResponse(
                    status="error",
                    message=str(exc),
                    library_delivery=delivery_payload,
                ).model_dump(),
            )
        except Exception as exc:
            delivery_payload = _safe_update_dispatch_state(
                library_store, delivery, "launch_failed", request.slicer_id
            )
            _log_slicer_launch_copy_failed(
                request=request,
                status_code=500,
                original_file_path=source_file_path,
                safe_message=SLICER_LAUNCH_COPY_FAILED_MESSAGE,
                error=exc,
            )
            return JSONResponse(
                status_code=500,
                content=SlicerLaunchResponse(
                    status="error",
                    message=f"{SLICER_LAUNCH_COPY_FAILED_MESSAGE} {exc}",
                    library_delivery=delivery_payload,
                ).model_dump(),
            )
    finally:
        lease_cm.__exit__(None, None, None)

    # P1-2: Re-verify isolated working copy bytes/digest right before invoking external slicer
    if library_store is not None and delivery is not None:
        try:
            library_store.verify_slicer_working_copy(delivery.asset_id, launch_file_path)
        except (LibraryObjectConflictError, FileNotFoundError, OSError, ValueError) as exc:
            delivery_payload = _safe_update_dispatch_state(
                library_store, delivery, "launch_failed", request.slicer_id
            )
            _log_slicer_launch_copy_failed(
                request=request,
                status_code=409,
                original_file_path=source_file_path,
                safe_message=SLICER_LAUNCH_COPY_FAILED_MESSAGE,
                error=exc,
            )
            return JSONResponse(
                status_code=409,
                content={
                    **SlicerLaunchResponse(
                        status="error",
                        message=f"{SLICER_LAUNCH_COPY_FAILED_MESSAGE} {exc}",
                        library_delivery=delivery_payload,
                    ).model_dump(),
                    "code": "library_object_conflict",
                },
            )

    # Attempt external slicer launch (decoupled from subsequent DB status update)
    try:
        success, message = launch_slicer(request.slicer_id, launch_file_path, slicers)
    except (OSError, RuntimeError, ValueError) as exc:
        delivery_payload = _safe_update_dispatch_state(
            library_store, delivery, "launch_failed", request.slicer_id
        )
        _log_slicer_launch_failed(
            request=request,
            status_code=500,
            original_file_path=source_file_path,
            safe_message=SLICER_LAUNCH_FAILED_MESSAGE,
            error=exc,
            launch_copy_path=launch_file_path,
        )
        return JSONResponse(
            status_code=500,
            content=SlicerLaunchResponse(
                status="error",
                message=f"{SLICER_LAUNCH_FAILED_MESSAGE} {exc}",
                library_delivery=delivery_payload,
            ).model_dump(),
        )

    if not success:
        delivery_payload = _safe_update_dispatch_state(
            library_store, delivery, "launch_failed", request.slicer_id
        )
        if "not found" in message.lower():
            return JSONResponse(
                status_code=404,
                content=SlicerLaunchResponse(
                    status="error",
                    message=f"未找到切片软件: {request.slicer_id}",
                    library_delivery=delivery_payload,
                ).model_dump(),
            )
        _log_slicer_launch_failed(
            request=request,
            status_code=500,
            original_file_path=source_file_path,
            safe_message=SLICER_LAUNCH_FAILED_MESSAGE,
            error_type="SlicerLaunchFailed",
            error_message=message,
            launch_copy_path=launch_file_path,
        )
        return JSONResponse(
            status_code=500,
            content=SlicerLaunchResponse(
                status="error",
                message=f"{SLICER_LAUNCH_FAILED_MESSAGE} {message}",
                library_delivery=delivery_payload,
            ).model_dump(),
        )

    # Slicer launch ALREADY SUCCEEDED: DB state update failure must never report launch failure!
    delivery_payload = _safe_update_dispatch_state(
        library_store, delivery, "dispatched", request.slicer_id
    )

    log.info(
        "Slicer launched",
        extra={
            "event": "slicer_launch_done",
            "slicer_id": request.slicer_id,
            "original_file_path": request.file_path,
            "launch_copy_path": launch_file_path,
            "launch_copy_filename": os.path.basename(launch_file_path),
            "launch_message_length": len(message or ""),
            "library_op_id": delivery.op_id if delivery else None,
        },
    )
    return SlicerLaunchResponse(
        status="success",
        message=message,
        library_delivery=delivery_payload,
    )
