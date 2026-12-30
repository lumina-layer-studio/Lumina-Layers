"""Domain error types and HTTP mapping helpers."""

from __future__ import annotations

import errno
from subprocess import CalledProcessError
from urllib.error import HTTPError, URLError

from concurrent.futures.process import BrokenProcessPool
import httpx
from fastapi import HTTPException
from api.structured_logging import get_logger
from core.errors import (
    PuzzleLayoutError,
    CoreDependencyError,
    is_allocation_error,
    CachedPreviewAnalysisError,
    CoreValidationError,
    MaterialArchiveUnavailableError,
    MaterialSyncBusyError,
    MaterialRegistryNetworkError,
    MaterialRegistryTimeoutError,
    MaterialRegistryPackageError,
    MaterialRegistryNotFoundError,
    MaterialRegistryUnavailableError,
    NativeMaterialSelectionError,
    PreviewCacheStorageError,
    ExportStorageError,
    SourceImageTooLargeError,
    TemplateLayoutError,
    TemplateMaterialMappingError,
    TemplateSlotCapacityError,
)
from core.zip_budget import ZipBudgetError
from core.material_dynamic_solver import (
    DynamicMaterialCandidateError,
    DynamicMaterialSolverError,
)
from core.workshop.errors import WorkshopBackendError

# Creative Workshop module backends: stable ``{code, message}`` details.
# Unlisted codes are request problems the user can correct (422).
WORKSHOP_BACKEND_STATUS_BY_CODE: dict[str, int] = {
    "task-not-found": 404,
    "task-output-not-found": 404,
    "module-not-installed": 404,
    "module-version-unavailable": 404,
    "backend-not-declared": 404,
    "model-not-retained": 404,
    "backend-authorization-required": 409,
    "unreviewed-confirmation-required": 409,
    "module-disabled": 409,
    "module-version-blocked": 409,
    "backend-not-prepared": 409,
    "backend-identity-unknown": 409,
    "task-active": 409,
    "task-output-unavailable": 409,
    "backend-stopping": 409,
    "platform-unsupported": 409,
    "task-input-too-large": 413,
    "backend-tool-unavailable": 503,
    "backend-state-invalid": 503,
}


def processing_stage(path: str) -> str:
    """Resolve a stable public operation name without including request data."""
    parts = path.strip("/").split("/")
    namespace = parts[1] if len(parts) > 1 else ""
    route = parts[2] if len(parts) > 2 else ""
    if namespace == "convert":
        if route.startswith("model-surface"):
            return "model_surface"
        return {
            "generate": "export", "generate-large-format": "large_format",
            "generate-puzzle": "puzzle", "puzzle-layout-preview": "puzzle",
            "crop": "crop", "bed-preview": "bed_preview", "batch": "batch",
            "glb-status": "preview_3d", "layer-images": "layer_images",
            "export-materials": "preflight", "project-export-materials": "preflight",
            "color-card": "export",
        }.get(route, "preview")
    if namespace == "system":
        return "settings" if "settings" in route else "preview" if "preview" in route else "system"
    return {
        "material-sync": "material_sync", "preview-resources": "preview",
        "extractor": "extractor", "calibration": "calibration", "lut": "lut",
        "vectorize": "vectorizer", "vectorizer": "vectorizer", "workshop": "workshop",
        "five-color": "five_color", "slicer": "slicer", "feedback": "feedback", "projects": "project",
        "single-stage": "calibration",
    }.get(namespace, "api")


def preview_session_expired(message: str = "Preview data has expired. Run preview again.") -> HTTPException:
    return HTTPException(409, detail={
        "code": "preview_session_expired", "message": message,
        "recoverable": True, "action": "rerun_preview",
    })


def internal_processing_error(stage: str, message: str | None = None) -> HTTPException:
    return HTTPException(500, detail={
        "code": "internal_processing_error", "stage": stage,
        "message": message or "Processing failed. Use the request ID to locate the error.",
        "recoverable": False,
    })


def resource_error(exc: BaseException, stage: str) -> HTTPException | None:
    """Classify OS and transport failures using error types and platform error numbers."""
    if is_allocation_error(exc):
        return HTTPException(507, detail={
            "code": "processing_out_of_memory", "stage": stage, "recoverable": True,
            "message": "Reduce the target size or pixel density, or close other programs and retry. "
                       f"{str(exc).strip()}".strip(),
        })
    if stage == "material_sync":
        if isinstance(exc, (httpx.HTTPStatusError, HTTPError)):
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else exc.code
            if status in (408, 504):
                return to_http_exception(MaterialRegistryTimeoutError(), stage)
            if status == 404:
                return to_http_exception(MaterialRegistryNotFoundError(), stage)
            if 500 <= status < 600:
                return to_http_exception(MaterialRegistryUnavailableError(), stage)
        cause = exc.reason if isinstance(exc, URLError) else exc
        if isinstance(cause, (TimeoutError, httpx.TimeoutException)):
            return to_http_exception(MaterialRegistryTimeoutError(), stage)
        if isinstance(exc, (URLError, ConnectionError, httpx.RequestError)):
            return to_http_exception(MaterialRegistryNetworkError(), stage)
    if isinstance(exc, TimeoutError):
        return HTTPException(504, detail={
            "code": "processing_timeout", "stage": stage, "recoverable": True,
            "message": f"Processing timed out. Retry with a smaller input. {str(exc).strip()}".strip(),
        })
    if isinstance(exc, BrokenProcessPool):
        return HTTPException(503, detail={
            "code": "processing_worker_unavailable", "stage": stage, "recoverable": True,
            "message": f"The processing worker stopped. Retry the operation. {str(exc).strip()}".strip(),
        })
    if not isinstance(exc, OSError):
        return None
    winerror = getattr(exc, "winerror", None)
    if exc.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", -1)} or winerror in {39, 112}:
        status, code, message = 507, "insufficient_storage", "Free up space on the destination drive and retry."
    elif winerror in {32, 33} or exc.errno in {errno.EBUSY, getattr(errno, "ETXTBSY", -1)}:
        status, code, message = 409, "file_in_use", "Close the program using the file and retry."
    elif isinstance(exc, PermissionError) or exc.errno in {errno.EACCES, errno.EPERM, errno.EROFS} or winerror == 5:
        status, code, message = 403, "file_permission_denied", "Check write access to the destination folder."
    else:
        return None
    return HTTPException(status, detail={
        "code": code,
        "stage": stage,
        "message": f"{message} {str(exc).strip()}".strip(),
        "recoverable": True,
    })


def editor_project_error(exc: ValueError | OSError, *, exporting: bool = False) -> HTTPException:
    """Keep actionable storage errors when wrapping editor archive failures."""
    mapped = resource_error(exc, "project")
    if mapped is not None:
        return mapped
    return HTTPException(status_code=422, detail={
        "code": "editor_project_export_failed" if exporting else "editor_project_invalid",
        "message": str(exc), "recoverable": False, "stage": "project",
    })


def to_http_exception(exc: Exception, context: str) -> HTTPException:
    """Map domain/unknown exceptions to stable HTTPException.

    将领域异常和未知异常映射为稳定的 HTTPException。

    Args:
        exc: Exception raised by the domain, core, or boundary layer. 领域层、
            核心层或边界层抛出的异常。
        context: Safe operation label used in the fallback error message.
            用于兜底错误消息的安全操作标签。

    Returns:
        HTTPException: Existing HTTP exception or a stable mapped response.
            原有 HTTP 异常，或映射后的稳定 HTTP 响应异常。
    """
    if isinstance(exc, HTTPException):
        return exc
    if context == "preview" and (
        isinstance(exc, BrokenProcessPool)
        or (isinstance(exc, CalledProcessError) and exc.returncode != 0)
    ):
        return HTTPException(503, detail={
            "code": "preview_worker_crashed", "stage": "preview", "recoverable": True,
            "message": "The preview process stopped unexpectedly. Complex paths or a large image "
                       "may have exhausted memory. Your image and settings are intact. Simplify the paths "
                       "or lower the image resolution and retry.",
        })
    if isinstance(exc, ZipBudgetError):
        return HTTPException(413, detail={
            "code": exc.error_type, "message": exc.detail, "recoverable": True,
        })
    if isinstance(exc, CachedPreviewAnalysisError):
        return preview_session_expired()
    if mapped := resource_error(exc, context):
        return mapped
    if isinstance(exc, ExportStorageError):
        status = {"export_insufficient_storage": 507, "export_permission_denied": 403,
                  "export_file_in_use": 409}.get(exc.error_type, 500)
        return HTTPException(status, detail={
            "code": exc.error_type, "message": exc.detail, "volume": exc.volume,
            "stage": exc.stage, "available_bytes": exc.available_bytes,
            "errno": exc.errno, "winerror": exc.winerror, "recoverable": status != 500,
        })
    if isinstance(exc, PreviewCacheStorageError):
        return HTTPException(status_code=507, detail={
            "code": exc.error_type,
            "message": exc.detail,
            "field": exc.field,
            "requested_bytes": exc.requested_bytes, "recoverable": True,
            "free_bytes": exc.free_bytes,
        })
    if isinstance(exc, TemplateLayoutError):
        return HTTPException(
            status_code=422,
            detail={"code": exc.error_type, "message": exc.detail, **exc.layout},
        )
    if isinstance(exc, TemplateSlotCapacityError):
        return HTTPException(
            status_code=422,
            detail={
                "code": exc.error_type,
                "message": exc.detail,
                "required_slots": exc.required_slots,
                "available_slots": exc.available_slots,
                "source_slots": exc.available_slots,
                "target_slots": exc.required_slots,
                "field": "filament_settings_id",
                **exc.source,
            },
        )
    if isinstance(exc, TemplateMaterialMappingError):
        return HTTPException(
            status_code=422,
            detail={
                "code": exc.error_type,
                "message": exc.detail,
                "field": exc.field,
                "material_count": exc.material_count,
                "value_count": exc.value_count,
                "mapping_mode": exc.mapping_mode,
                "source_slots": exc.material_count,
                **exc.projection,
            },
        )
    if isinstance(exc, NativeMaterialSelectionError):
        from core.export_material_selection import present_material_selection

        selection = exc.material_selection
        if not selection.get("device_profile_id"):
            selection = present_material_selection(selection)
        return HTTPException(
            status_code=422,
            detail={
                "error": exc.error_type,
                "message": exc.detail,
                "material_selection": selection,
            },
        )
    if isinstance(exc, DynamicMaterialCandidateError):
        no_candidate = exc.phase in {"exact_search", "fixed_max_baseline"}
        return HTTPException(
            status_code=409 if no_candidate else 503,
            detail={
                "code": (
                    "dynamic_material_no_candidate"
                    if no_candidate
                    else "dynamic_material_solver_unavailable"
                ),
                "message": (
                    "No exact dynamic material candidate is available for this target."
                    if no_candidate
                    else "The exact dynamic material solver is temporarily unavailable."
                ),
                "recoverable": True,
                "target_srgb": (
                    list(exc.target_srgb) if exc.target_srgb is not None else None
                ),
                "layer_count": exc.layer_count,
                "stage": exc.phase,
            },
        )
    if isinstance(exc, DynamicMaterialSolverError):
        return HTTPException(
            status_code=503,
            detail={
                "code": "dynamic_material_solver_unavailable",
                "message": (
                    "The exact dynamic material solver is temporarily unavailable."
                ),
                "target_srgb": None, "recoverable": True,
                "layer_count": None,
                "stage": "exact_search_engine",
            },
        )
    if isinstance(exc, WorkshopBackendError):
        return HTTPException(
            status_code=WORKSHOP_BACKEND_STATUS_BY_CODE.get(exc.code, 422),
            detail={"code": exc.code, "message": str(exc)},
        )
    if isinstance(exc, (MaterialSyncBusyError, MaterialRegistryNetworkError, MaterialRegistryPackageError,
                        MaterialRegistryNotFoundError, MaterialRegistryUnavailableError)):
        status = (409 if isinstance(exc, MaterialSyncBusyError) else
                  504 if isinstance(exc, MaterialRegistryTimeoutError) else
                  404 if isinstance(exc, MaterialRegistryNotFoundError) else
                  502 if isinstance(exc, (MaterialRegistryNetworkError, MaterialRegistryUnavailableError)) else 422)
        return HTTPException(status_code=status, detail={"code": exc.error_type, "message": exc.detail, "recoverable": True})
    if isinstance(exc, MaterialArchiveUnavailableError):
        return HTTPException(status_code=422, detail={"code": exc.error_type, "message": exc.detail})
    if isinstance(exc, PuzzleLayoutError):
        return HTTPException(422, detail={
            "code": exc.error_type, "reason": exc.reason, "message": exc.detail,
            "recoverable": True, **exc.measurements,
        })
    if isinstance(exc, SourceImageTooLargeError):
        return HTTPException(
            status_code=413,
            detail={
                "error": exc.error_type,
                "code": exc.error_type,
                "message": exc.detail,
            },
        )
    if isinstance(exc, CoreValidationError):
        guidance = {
            "cloisonne_no_printable_chamber": "请增大画幅、减小丝宽或选择含可见图形的原图。",
            "cloisonne_geometry_budget_exceeded": "请缩小画幅、降低采样密度或简化 SVG 路径。",
        }.get(exc.error_type)
        if guidance:
            return HTTPException(422, detail={"code": exc.error_type, "message": f"{guidance} / {exc.detail}", "recoverable": True})
        return HTTPException(422, detail={"code": exc.error_type, "message": exc.detail, "recoverable": True})
    if isinstance(exc, CoreDependencyError):
        get_logger(__name__).warning("Required processing component is unavailable", extra={
            "event": "core_dependency_unavailable", "stage": context,
            "error_type": type(exc).__name__, "error_message": exc.detail,
        })
        return HTTPException(502, detail={
            "code": exc.error_type, "recoverable": True,
            "message": "A required processing component is unavailable. Restart the application and retry, or repair the installation.",
        })
    return internal_processing_error(context, str(exc).strip() or None)
