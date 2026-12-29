"""Vectorizer domain API router.
Vectorizer 领域 API 路由模块。

Provides endpoints for image-to-SVG vectorization using
the neroued_vectorizer library.
提供基于 neroued_vectorizer 库的图像转 SVG 矢量化端点。
"""

from __future__ import annotations

import asyncio
import os
import uuid
import zlib
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from PIL import Image, UnidentifiedImageError
from pydantic import ValidationError

from api.dependencies import get_file_registry, get_worker_pool
from api.file_bridge import ensure_png_tempfile
from api.file_registry import FileRegistry
from api.schemas.vectorizer import (
    VectorizeDefaultsResponse,
    VectorizeMetadata,
    VectorizeRequest,
    VectorizeResponse,
)
from api.worker_pool import WorkerPoolManager
from api.workers.vectorizer_compat import UnsupportedVectorizerOptions
from api.workers.vectorizer_workers import PENDING_CLEANUP_PATHS, worker_vectorize
from api.structured_logging import get_logger

router = APIRouter(prefix="/api/vectorize", tags=["Vectorizer"])
VECTORIZER_OUTPUT_TTL_SECONDS = 1200
VECTORIZER_FAILURE_DETAIL = "Vectorization failed. Check server logs for details."
VECTORIZER_OUTPUT_FAILURE_DETAIL = (
    "Vectorization output could not be prepared. Check server logs for details."
)
VECTORIZER_PARAMS_JSON_DETAIL = (
    "Invalid vectorizer parameters JSON. Check the form value and try again."
)
VECTORIZER_IMAGE_DECODE_DETAIL = {
    "code": "vectorizer_image_decode_failed",
    "stage": "vectorizer",
    "recoverable": True,
    "message": (
        "无法读取图片。请从原图重新导出 PNG 后再试。 / "
        "The image could not be read. Please re-export the original as PNG and try again."
    ),
}
VECTORIZER_IMAGE_TOO_LARGE_DETAIL = {
    "code": "vectorizer_image_too_large",
    "stage": "vectorizer",
    "recoverable": True,
    "message": (
        "图片像素尺寸过大，无法安全处理。请缩小图片分辨率后重新上传。 / "
        "The image dimensions are too large to process safely. "
        "Reduce the image resolution and upload it again."
    ),
}
VECTORIZER_EMPTY_CONTENT_DETAIL = {
    "code": "vectorizer_empty_content",
    "stage": "vectorizer",
    "recoverable": True,
    "message": (
        "图片没有可矢量化的可见内容。请换一张非全透明、包含图形的图片，或调低滤斑等过滤参数后再试。 / "
        "The image has no visible content to vectorize. "
        "Upload a non-transparent image that contains artwork, or lower filter settings such as speckle removal and try again."
    ),
}
VECTORIZER_IMAGE_TOO_SMALL_DETAIL = {
    "code": "vectorizer_image_too_small",
    "stage": "vectorizer",
    "recoverable": True,
    "message": (
        "图片尺寸过小，无法矢量化。请上传宽高均大于 0 的图片。 / "
        "The image is too small to vectorize. Upload an image whose width and height are greater than 0."
    ),
}
_VECTORIZER_BOUNDARY_ERRORS: tuple[type[Exception], ...] = (
    ValueError,
    TypeError,
    KeyError,
    OSError,
    RuntimeError,
)
_DECODE_ERROR_MESSAGES = frozenset({
    "failed to decode image buffer",
    "failed to decode gif image buffer",
    "empty image buffer",
    "invalid encoded image size",
    "unsupported pixel format",
    "image samples must be uint8 or uint16",
    "image must be a 2d gray, bgr, or bgra image",
})
_TOO_LARGE_MARKERS = (
    "encoded image exceeds decoder size limit",
    "cv_io_max_image_pixels",
    "cv_io_max_image_width",
    "cv_io_max_image_height",
    "decompression bomb",
    "exceeds limit",
)
log = get_logger(__name__)


def _is_image_decode_error(exc: Exception) -> bool:
    """Only recognize decoder failures, never general worker or filesystem errors."""
    if isinstance(exc, UnidentifiedImageError):
        return True
    message = str(exc).strip().lower()
    if isinstance(exc, (ValueError, RuntimeError)):
        return (
            message in _DECODE_ERROR_MESSAGES
            or message.startswith("failed to read image:")
        )
    if isinstance(exc, zlib.error):
        return "while decompressing data" in message
    if isinstance(exc, SyntaxError):
        return message.startswith(("broken png file (bad header checksum", "broken png file (bad checksum"))
    return isinstance(exc, OSError) and exc.errno is None and (
        message in {
            "broken data stream when reading image file",
            "unrecognized data stream contents when reading image file",
            "buffer overrun when reading image file",
        }
        or message.startswith(("image file is truncated", "truncated file read"))
    )


def _is_image_too_large_error(exc: Exception) -> bool:
    if isinstance(exc, Image.DecompressionBombError):
        return True
    message = str(exc).strip().lower()
    return any(marker in message for marker in _TOO_LARGE_MARKERS)


def _is_image_too_small_error(exc: Exception) -> bool:
    return str(exc).strip().lower() == "image width and height must be positive"


def _vectorizer_input_http_error(exc: Exception) -> HTTPException | None:
    """Map user-recoverable input failures to 422; leave unknown faults unclassified."""
    if _is_image_decode_error(exc):
        return HTTPException(status_code=422, detail=VECTORIZER_IMAGE_DECODE_DETAIL)
    if _is_image_too_large_error(exc):
        return HTTPException(status_code=422, detail=VECTORIZER_IMAGE_TOO_LARGE_DETAIL)
    if _is_image_too_small_error(exc):
        return HTTPException(status_code=422, detail=VECTORIZER_IMAGE_TOO_SMALL_DETAIL)
    return None


def _sanitize_vectorizer_validation_errors(
    exc: ValidationError,
) -> list[dict[str, Any]]:
    sanitized: list[dict[str, Any]] = []
    for error in exc.errors():
        detail: dict[str, Any] = {}
        loc = error.get("loc")
        if isinstance(loc, (list, tuple)):
            detail["loc"] = list(loc)
        message = error.get("msg")
        if isinstance(message, str):
            detail["msg"] = message
        error_type = error.get("type")
        if isinstance(error_type, str):
            detail["type"] = error_type
        if detail:
            sanitized.append(detail)
    return sanitized or [
        {
            "msg": "Vectorizer parameters are invalid.",
            "type": "value_error",
        }
    ]


def _cleanup_vectorize_temp_paths(*paths: str | None) -> None:
    """Best-effort cleanup for vectorize files without registry ownership."""

    seen: set[str] = set()
    for path in paths:
        if not path or path in seen:
            continue
        seen.add(path)
        try:
            if os.path.exists(path):
                os.unlink(path)
        except OSError as exc:
            log.warning(
                "Failed to clean vectorize temp file",
                extra={
                    "event": "vectorize_temp_cleanup_failed",
                    "temp_path": path,
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                },
            )


def _take_pending_cleanup_paths(payload: object) -> tuple[str, ...]:
    if isinstance(payload, dict):
        paths = payload.pop(PENDING_CLEANUP_PATHS, ())
    else:
        paths = getattr(payload, PENDING_CLEANUP_PATHS, ())
    if not isinstance(paths, (list, tuple)):
        return ()
    return tuple(path for path in paths if isinstance(path, str))


def _cleanup_abandoned_vectorization(
    submission: asyncio.Future[dict[str, Any]], image_path: str,
) -> None:
    """Reclaim files when a submitted worker no longer has a caller."""
    svg_path = None
    pending: tuple[str, ...] = ()
    try:
        if not submission.cancelled():
            failure = submission.exception()
            if failure is None:
                result = submission.result()
                pending = _take_pending_cleanup_paths(result)
                svg_path_value = result.get("svg_path") if isinstance(result, dict) else None
                if isinstance(svg_path_value, str):
                    svg_path = svg_path_value
            else:
                pending = _take_pending_cleanup_paths(failure)
    finally:
        _cleanup_vectorize_temp_paths(image_path, svg_path, *pending)


def _palette_for_response(palette: object) -> list[str]:
    """Normalize worker palette entries to response hex strings."""

    if not isinstance(palette, list):
        return []
    normalized: list[str] = []
    for entry in palette:
        if isinstance(entry, str):
            normalized.append(entry)
            continue
        try:
            r, g, b = entry
            normalized.append(f"#{int(r):02x}{int(g):02x}{int(b):02x}")
        except (TypeError, ValueError):
            normalized.append(str(entry))
    return normalized


def _log_vectorize_failure(stage: str, exc: Exception) -> None:
    log.exception(
        "Vectorization failed",
        extra={
            "event": "vectorize_image_failed",
            "stage": stage,
            "error_type": type(exc).__name__,
            "error_message": str(exc),
        },
    )


@router.get("/defaults")
def vectorize_defaults() -> VectorizeDefaultsResponse:
    """Return default vectorization parameters.
    返回默认矢量化参数。
    """
    return VectorizeDefaultsResponse()


@router.post("", response_model_exclude_none=True)
async def vectorize_image(
    image: UploadFile = File(...),
    params: str = Form("{}"),
    pool: WorkerPoolManager = Depends(get_worker_pool),
    registry: FileRegistry = Depends(get_file_registry),
) -> VectorizeResponse:
    """Vectorize an uploaded image to SVG.
    将上传的图像矢量化为 SVG。

    Accepts a multipart form with an image file and a JSON string
    of vectorization parameters. Runs the CPU-intensive vectorization
    in a worker process and returns the SVG download URL with statistics.
    接受包含图像文件和矢量化参数 JSON 字符串的 multipart 表单。
    在工作进程中运行 CPU 密集型矢量化，返回 SVG 下载 URL 和统计信息。

    Args:
        image: Uploaded image file. (上传的图像文件)
        params: JSON-encoded VectorizeRequest. (JSON 编码的矢量化参数)
        pool: Worker pool dependency. (工作进程池)
        registry: File registry dependency. (文件注册表)

    Returns:
        VectorizeResponse with SVG URL and statistics. (包含 SVG URL 和统计信息的响应)
    """
    import json

    try:
        params_dict = json.loads(params)
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=422, detail=VECTORIZER_PARAMS_JSON_DETAIL) from e
    if not isinstance(params_dict, dict):
        raise HTTPException(status_code=422, detail="params must be a JSON object")

    try:
        validated = VectorizeRequest(**params_dict)
    except ValidationError as e:
        raise HTTPException(
            status_code=422,
            detail=_sanitize_vectorizer_validation_errors(e),
        ) from e
    params_clean = validated.model_dump(exclude_none=True)

    content_type = (image.content_type or "").partition(";")[0].strip().lower()
    if (image.filename or "").lower().endswith(".svg") or content_type == "image/svg+xml":
        raise HTTPException(status_code=422, detail={
            "code": "vectorizer_svg_input",
            "message": (
                "SVG 已经是矢量图，请在「图像转换」中直接上传。 / "
                "SVG is already a vector format. Upload this file directly in Converter."
            ),
        })

    image_path: str | None = None
    svg_path: str | None = None
    svg_registered = False
    pending: tuple[str, ...] = ()
    try:
        image_path = await ensure_png_tempfile(image)

        try:
            submission = asyncio.ensure_future(pool.submit(
                worker_vectorize, image_path, params_clean, macos_runtime="neroued_vectorizer",
            ))
            try:
                result = await asyncio.shield(submission)
            except asyncio.CancelledError:
                # Keep receiving the result and retain the upload until the
                # worker has finished using it.
                submission.add_done_callback(
                    lambda done, upload_path=image_path: _cleanup_abandoned_vectorization(done, upload_path)
                )
                image_path = None
                raise
        except Exception as e:
            pending = _take_pending_cleanup_paths(e)
            if isinstance(e, UnsupportedVectorizerOptions):
                raise HTTPException(status_code=422, detail=str(e)) from e
            input_error = _vectorizer_input_http_error(e)
            if input_error is not None:
                raise input_error from e
            if not isinstance(e, _VECTORIZER_BOUNDARY_ERRORS):
                raise
            _log_vectorize_failure("worker", e)
            raise HTTPException(
                status_code=500,
                detail=VECTORIZER_FAILURE_DETAIL,
            ) from e

        pending = _take_pending_cleanup_paths(result)
        try:
            svg_path_value = result["svg_path"]
            if not isinstance(svg_path_value, str) or not svg_path_value:
                raise ValueError("worker result missing svg_path")
            svg_path = svg_path_value
            num_shapes = int(result["num_shapes"])
            num_colors = int(result["num_colors"])
            width = int(result["width"])
            height = int(result["height"])
            palette = result["palette"]
            metadata = result.get("metadata")
            if metadata is not None:
                metadata = VectorizeMetadata.model_validate(metadata)
            if num_shapes <= 0:
                raise HTTPException(status_code=422, detail=VECTORIZER_EMPTY_CONTENT_DETAIL)
        except HTTPException:
            raise
        except _VECTORIZER_BOUNDARY_ERRORS as exc:
            _log_vectorize_failure("worker_result", exc)
            raise HTTPException(
                status_code=500,
                detail=VECTORIZER_FAILURE_DETAIL,
            ) from exc

        try:
            svg_file_id = registry.register_path(
                str(uuid.uuid4()),
                svg_path,
                "output.svg",
                ttl_seconds=VECTORIZER_OUTPUT_TTL_SECONDS,
            )
        except _VECTORIZER_BOUNDARY_ERRORS as exc:
            _log_vectorize_failure("register_output", exc)
            raise HTTPException(
                status_code=500,
                detail=VECTORIZER_OUTPUT_FAILURE_DETAIL,
            ) from exc
        svg_registered = True
        palette_size = len(palette) if isinstance(palette, list) else 0

        log.info(
            "Image vectorized",
            extra={
                "event": "vectorize_image_done",
                "svg_file_id": svg_file_id,
                "num_shapes": num_shapes,
                "num_colors": num_colors,
                "width": width,
                "height": height,
                "palette_size": palette_size,
            },
        )

        return VectorizeResponse(
            status="ok",
            message=f"Vectorized: {num_shapes} shapes, {num_colors} colors",
            svg_url=f"/api/files/{svg_file_id}",
            width=width,
            height=height,
            num_shapes=num_shapes,
            num_colors=num_colors,
            palette=_palette_for_response(palette),
            metadata=metadata,
        )
    finally:
        _cleanup_vectorize_temp_paths(
            image_path,
            None if svg_registered else svg_path,
            *pending,
        )
