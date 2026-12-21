"""Generic Workshop API 1.3.0 stack-result snapshot route.

通用 Workshop API 1.3.0 叠层快照路由。

``POST /api/convert/stack-snapshot`` hydrates the committed
``preview_cache`` under the canonical ``replacement_history_lock`` →
``selection_lock`` order, verifies ``editor_content_revision``, and returns
unique ``(matchedRgb, layerStackTopToBottom)`` entries together with the
compact Uint16 pixel ownership map and a lossless PNG preview.

All identifiers are host-minted opaque values; the route never exposes raw
session ids, ``/api/files`` URLs, or filesystem paths in the payloads that
the trusted frontend forwards to a sandboxed module.
"""

from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import io
import math
import os
import secrets
import stat
import threading
import time
from typing import Any

import numpy as np
from fastapi import APIRouter, Depends, HTTPException
from PIL import Image

from api.dependencies import get_session_store
from api.editor_commit import get_editor_content_revision
from api.errors import preview_session_expired
from api.preview_cache_artifacts import (
    get_preview_cache_metadata,
    hydrate_preview_cache,
    is_preview_cache_artifact_ref,
)
from api.replacement_history import replacement_history_lock
from api.schemas.stack_result import (
    StackFilamentSlot,
    StackPixelOwnershipMap,
    StackPreviewImage,
    StackResultSnapshot,
    StackSnapshotDimensions,
    StackSnapshotRequest,
    StackSnapshotResponse,
)
from api.selection_state import selection_lock
from api.session_store import SessionStore
from api.structured_logging import get_logger
from config import MIN_PRINTABLE_ALPHA
from core.recipe_virtual_materials import build_virtual_material_registry
from core.stack_result import (
    StackRecipeEntry,
    StackResultCapacityError,
    StackResultError,
    StackResultInputError,
    extract_unique_stack_entries,
)

from .common import _resolve_material_backing_index

router = APIRouter()
log = get_logger(__name__)

STACK_SNAPSHOT_TTL_SECONDS = 3600
MAX_SNAPSHOTS_PER_SESSION = 8
_DEFAULT_PHYSICAL_WIDTH_MM = 100.0
_DEFAULT_LAYER_HEIGHT_MM = 0.08
_DEFAULT_SPACER_THICK_MM = 0.48
_MAX_FILAMENT_SLOT_ID = 63

STACK_SNAPSHOT_BINARY_BUDGET_BYTES = 64 * 1024 * 1024
_SOURCE_IMAGE_MAX_PIXELS = 16_777_216
_SOURCE_IMAGE_MAX_INPUT_BYTES = 64 * 1024 * 1024
_SOURCE_IMAGE_MAX_DIMENSION_PX = 16384
_SOURCE_IMAGE_MODELING_MODES = frozenset({"pixel", "high-fidelity"})
_SOURCE_IMAGE_URL_PREFIXES = ("file:", "http:", "https:", "data:", "ftp:")
_SOURCE_IMAGE_SURFACE_KEYS = (
    "surface_overlay_enabled",
    "surface_model_file_id",
    "surface_model_path",
    "surface_artwork_path",
    "surface_source_image_path",
)
_SOURCE_IMAGE_BUSY_LOCK = threading.Lock()
_SOURCE_IMAGE_EXECUTOR = ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="stack-source-image"
)


# ---------------------------------------------------------------------------
# Host-minted opaque snapshot state (single process)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _SourceImageJob:
    session_id: str
    image_path: str
    normalized_path: str
    width_px: int
    height_px: int
    remaining_budget_bytes: int


@dataclass(frozen=True, slots=True)
class _SourceImageCandidate:
    png_bytes: bytes
    width_px: int
    height_px: int
    file_identity: tuple[int, int, int, int] | None


@dataclass(frozen=True, slots=True)
class _SessionSourceGuard:
    image_path: str | None
    normalized_path: str | None
    temp_paths: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _SnapshotRecord:
    snapshot_id: str
    session_id: str
    content_revision: int
    captured_at: float
    expires_at: float
    entries: tuple[StackRecipeEntry, ...]
    filaments: tuple[dict[str, object], ...]
    color_mode: str
    material_source: str
    source_kind: str
    layer_count: int
    dynamic_layer_count: bool
    layer_height_mm: float
    spacer_thick_mm: float
    physical_width_mm: float
    physical_height_mm: float
    solid_pixel_count: int


_SNAPSHOTS: dict[str, _SnapshotRecord] = {}
_STATE_LOCK = threading.Lock()


def _isoformat(epoch_seconds: float) -> str:
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).isoformat()


def _mint_snapshot_id() -> str:
    return f"snap_{secrets.token_urlsafe(24)}"


def _purge_expired(now: float) -> None:
    for key, record in list(_SNAPSHOTS.items()):
        if record.expires_at <= now:
            _SNAPSHOTS.pop(key, None)


def _store_snapshot(record: _SnapshotRecord) -> None:
    """Store a snapshot, evicting the oldest ones beyond the per-session cap."""

    with _STATE_LOCK:
        _purge_expired(record.captured_at)
        same_session = [
            key
            for key, item in _SNAPSHOTS.items()
            if item.session_id == record.session_id
        ]
        overflow = len(same_session) + 1 - max(1, MAX_SNAPSHOTS_PER_SESSION)
        for key in same_session[: max(0, overflow)]:
            _SNAPSHOTS.pop(key, None)
        _SNAPSHOTS[record.snapshot_id] = record


def reset_stack_result_state_for_tests() -> None:
    """Clear process-local snapshot state (tests only)."""

    with _STATE_LOCK:
        _SNAPSHOTS.clear()


# ---------------------------------------------------------------------------
# Error + payload helpers
# ---------------------------------------------------------------------------


def _http_error(
    status_code: int,
    code: str,
    message: str,
    *,
    recoverable: bool,
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, "recoverable": recoverable},
    )


def _stale_snapshot_error() -> HTTPException:
    return _http_error(
        409,
        "stack-snapshot-stale",
        "The main workspace changed after this snapshot was captured; "
        "refresh the stack result and try again.",
        recoverable=True,
    )


def _rgb_tuple_from_value(value: object) -> tuple[int, int, int]:
    try:
        channels = [int(channel) for channel in list(value)]  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return (255, 255, 255)
    if len(channels) < 3:
        return (255, 255, 255)
    return tuple(max(0, min(255, channel)) for channel in channels[:3])  # type: ignore[return-value]


def _rgba_to_hex(value: object) -> str:
    red, green, blue = _rgb_tuple_from_value(value)
    return f"#{red:02X}{green:02X}{blue:02X}"


def _hex_to_rgb(value: object) -> tuple[int, int, int]:
    text = str(value or "").strip().lstrip("#")
    if len(text) != 6:
        return (255, 255, 255)
    try:
        return (
            int(text[0:2], 16),
            int(text[2:4], 16),
            int(text[4:6], 16),
        )
    except ValueError:
        return (255, 255, 255)


def _resolve_backing_index(
    session_data: dict,
    cache_meta: dict,
    material_source: str,
) -> int:
    if material_source == "material_archive":
        selected_materials = session_data.get("selected_materials") or []
        return _resolve_material_backing_index(
            selected_materials,
            session_data.get("material_backing_material_index"),
        )
    metadata = cache_meta.get("lut_metadata")
    if isinstance(metadata, dict):
        raw = metadata.get("base_channel_idx", 0)
    else:
        raw = getattr(metadata, "base_channel_idx", 0) if metadata is not None else 0
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def _resolve_slot_colors(
    slot_names: list[str],
    preview_colors: object,
) -> dict[int, tuple[int, int, int]]:
    colors: dict[int, tuple[int, int, int]] = {}
    if not isinstance(preview_colors, dict):
        return colors
    for index, name in enumerate(slot_names):
        value = preview_colors.get(name)
        if value is None:
            value = preview_colors.get(index)
        if value is None:
            value = preview_colors.get(str(index))
        if value is not None:
            colors[index] = _rgb_tuple_from_value(value)
    return colors


def _resolve_slot_names(session_data: dict, cache_meta: dict) -> list[str]:
    color_conf = cache_meta.get("color_conf")
    if not isinstance(color_conf, dict):
        color_conf = {}
    raw_slots = (
        cache_meta.get("slot_names")
        or color_conf.get("slots")
        or session_data.get("selected_materials")
        or []
    )
    return [str(item) for item in raw_slots if str(item).strip()]


def _lut_palette_length(cache_meta: dict) -> int:
    lut_metadata = cache_meta.get("lut_metadata")
    if isinstance(lut_metadata, dict):
        palette = lut_metadata.get("palette")
    else:
        palette = getattr(lut_metadata, "palette", None)
    if palette:
        return len(palette)
    return 0


def _declared_virtual_count(session_data: dict) -> int:
    overrides = session_data.get("recipe_overrides") or []
    if not isinstance(overrides, list) or not overrides:
        return 0
    registry, _ = build_virtual_material_registry(overrides, 0)
    return len(registry)


def _native_palette_length(session_data: dict, cache_meta: dict) -> int:
    """Return the native channel count before any virtual materials.

    ``apply-recipe-override`` appends virtual channels to ``slot_names`` /
    ``preview_colors``, so ``len(slot_names)`` is not a reliable native count.
    Follow the host-wide convention: ``lut_metadata.palette`` for LUT sessions
    and ``selected_materials`` for material archives. Only when neither is
    available (legacy or synthetic sessions) fall back to the preview slot
    names with the declared virtual materials subtracted.

    复用宿主既有口径：LUT 取 ``lut_metadata.palette``，耗材档案取
    ``selected_materials``；两者都缺失时才回退到 ``slot_names`` 扣除虚拟项。
    """

    native = _lut_palette_length(cache_meta)
    if native > 0:
        return native
    if str(session_data.get("material_source") or "lut") == "material_archive":
        selected = session_data.get("selected_materials") or []
        if isinstance(selected, (list, tuple)) and selected:
            return len(selected)
    slot_names = _resolve_slot_names(session_data, cache_meta)
    if not slot_names:
        return 0
    return max(0, len(slot_names) - _declared_virtual_count(session_data))


def _virtual_slot_ids(session_data: dict, native_palette_length: int) -> set[int]:
    overrides = session_data.get("recipe_overrides") or []
    if not isinstance(overrides, list) or not overrides:
        return set()
    registry, _ = build_virtual_material_registry(overrides, native_palette_length)
    return {native_palette_length + index for index in range(len(registry))}


def _build_filaments(
    *,
    session_data: dict,
    cache_meta: dict,
    entries: tuple[StackRecipeEntry, ...],
    backing_index: int,
) -> tuple[dict[str, object], ...]:
    color_conf = cache_meta.get("color_conf")
    if not isinstance(color_conf, dict):
        color_conf = {}
    slot_names = _resolve_slot_names(session_data, cache_meta)
    preview_colors = cache_meta.get("preview_colors")
    if preview_colors is None:
        preview_colors = color_conf.get("preview")
    slot_colors = _resolve_slot_colors(slot_names, preview_colors)

    native_palette_length = _native_palette_length(session_data, cache_meta)
    overrides = session_data.get("recipe_overrides") or []
    virtual_registry: list[dict[str, str]] = []
    if isinstance(overrides, list) and overrides:
        virtual_registry, _ = build_virtual_material_registry(
            overrides, native_palette_length
        )
    virtual_slots = {
        native_palette_length + index: virtual
        for index, virtual in enumerate(virtual_registry)
    }

    referenced_slots = {
        int(value)
        for entry in entries
        for value in entry.layer_stack_top_to_bottom
        if int(value) >= 0
    }
    if referenced_slots and max(referenced_slots) > _MAX_FILAMENT_SLOT_ID:
        raise _http_error(
            422,
            "stack-result-capacity-exceeded",
            "The committed stack references a material slot beyond the "
            "Workshop contract limit of 64 filaments.",
            recoverable=False,
        )
    max_slot = max(referenced_slots, default=0)
    slot_count = max(
        len(slot_names),
        native_palette_length + len(virtual_registry),
        max_slot + 1,
        backing_index + 1,
    )
    if slot_count > _MAX_FILAMENT_SLOT_ID + 1:
        raise _http_error(
            422,
            "stack-result-capacity-exceeded",
            "The committed stack references more than 64 filaments.",
            recoverable=False,
        )

    filaments: list[dict[str, object]] = []
    for slot_id in range(slot_count):
        virtual = virtual_slots.get(slot_id)
        if virtual is not None:
            rgb = _hex_to_rgb(virtual.get("hex"))
            display_name = str(virtual.get("name") or f"Virtual {slot_id + 1}")
            hex_value = _rgba_to_hex(rgb)
            role = "virtual"
            is_virtual = True
        else:
            rgb = slot_colors.get(slot_id, (255, 255, 255))
            display_name = (
                slot_names[slot_id]
                if slot_id < len(slot_names) and slot_names[slot_id].strip()
                else f"Slot {slot_id + 1}"
            )
            hex_value = _rgba_to_hex(rgb)
            role = "backing" if slot_id == backing_index else "color"
            is_virtual = False
        filaments.append(
            {
                "slotId": slot_id,
                "role": role,
                "displayName": display_name[:160],
                "brand": None,
                "hex": hex_value,
                "rgb": list(rgb),
                "tdMm": None,
                "isVirtual": is_virtual,
            }
        )
    return tuple(filaments)


def _resolve_layer_height_mm(session_data: dict, cache_meta: dict) -> float:
    for source in (cache_meta, session_data):
        for key in ("layer_height_mm", "material_layer_height_mm"):
            raw = source.get(key)
            if raw is None:
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value) and 0 < value <= 2.0:
                return value
    return _DEFAULT_LAYER_HEIGHT_MM


def _resolve_spacer_thick_mm(session_data: dict, cache_meta: dict) -> float:
    for source in (cache_meta, session_data):
        raw = source.get("spacer_thick")
        if raw is None:
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and 0.0 <= value <= 10.0:
            return value
    return _DEFAULT_SPACER_THICK_MM


def _source_kind(session_data: dict, cache_meta: dict) -> str:
    image_path = str(session_data.get("image_path") or "")
    if image_path.lower().endswith(".svg"):
        return "svg"
    declared = str(
        cache_meta.get("source_kind")
        or session_data.get("source_kind")
        or ""
    ).lower()
    if "svg" in declared or declared == "native_bundle":
        return "svg"
    return "raster"


def _override_masks(session_data: dict) -> list[np.ndarray]:
    overrides = session_data.get("recipe_overrides")
    region_masks = session_data.get("selected_region_masks")
    if not isinstance(overrides, list) or not isinstance(region_masks, dict):
        return []
    masks: list[np.ndarray] = []
    for item in overrides:
        if not isinstance(item, dict):
            continue
        region_id = item.get("region_id")
        mask = region_masks.get(region_id)
        if isinstance(mask, np.ndarray) and mask.dtype == np.bool_:
            masks.append(mask)
    return masks


def _physical_dimensions(
    *,
    width_px: int,
    height_px: int,
    cache_meta: dict,
    session_data: dict,
) -> tuple[float, float]:
    for source in (cache_meta, session_data):
        raw = source.get("target_width_mm")
        if raw is None:
            continue
        try:
            width_mm = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(width_mm) and width_mm > 0:
            scale = width_mm / float(width_px)
            return round(width_mm, 6), round(height_px * scale, 6)
    scale = _DEFAULT_PHYSICAL_WIDTH_MM / float(max(1, width_px))
    return round(width_px * scale, 6), round(height_px * scale, 6)


def _preview_png_bytes(rgb: np.ndarray, mask_solid: np.ndarray) -> bytes:
    rgba = np.zeros((*mask_solid.shape, 4), dtype=np.uint8)
    rgba[..., :3] = np.asarray(rgb, dtype=np.uint8)
    rgba[..., 3] = np.where(mask_solid, 255, 0).astype(np.uint8)
    buffer = io.BytesIO()
    Image.fromarray(rgba, mode="RGBA").save(buffer, format="PNG")
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Optional aligned pre-quantization source image
# ---------------------------------------------------------------------------


def _normalized_local_path(value: object) -> str | None:
    """Return a normalized absolute local path, or None for unsafe input."""

    if not isinstance(value, str) or not value or chr(0) in value:
        return None
    lowered = value.lower()
    if "://" in value or lowered.startswith(_SOURCE_IMAGE_URL_PREFIXES):
        return None
    if value.startswith((os.sep * 2, "//")):
        return None
    if not os.path.isabs(value):
        return None
    return os.path.normcase(os.path.abspath(value))


def _path_is_registered_temp_file(
    registered_paths: tuple[str, ...] | list[str],
    normalized_path: str,
) -> bool:
    for raw in registered_paths:
        if not isinstance(raw, str) or not raw:
            continue
        if os.path.normcase(os.path.abspath(raw)) == normalized_path:
            return True
    return False


def _source_path_is_owned(
    store: SessionStore,
    session_id: str,
    normalized_path: str,
) -> bool:
    try:
        registered = store.get_temp_file_paths(session_id)
    except Exception:
        return False
    return _path_is_registered_temp_file(registered, normalized_path)


def _modeling_mode_value(session_data: dict[str, Any]) -> str:
    raw = session_data.get("modeling_mode")
    value = getattr(raw, "value", raw)
    return str(value or "").strip().lower()


def _select_source_image_path(
    session_data: dict[str, Any],
    cache_meta: dict[str, Any],
    *,
    width_px: int,
    height_px: int,
) -> tuple[str | None, str]:
    """Return the session source path when provenance is provable."""

    if width_px < 1 or height_px < 1:
        return None, "geometry_invalid"
    if (
        width_px > _SOURCE_IMAGE_MAX_DIMENSION_PX
        or height_px > _SOURCE_IMAGE_MAX_DIMENSION_PX
    ):
        return None, "geometry_out_of_range"
    if width_px * height_px > _SOURCE_IMAGE_MAX_PIXELS:
        return None, "output_pixel_limit_exceeded"
    if _source_kind(session_data, cache_meta) != "raster":
        return None, "unsupported_source_kind"
    if _modeling_mode_value(session_data) not in _SOURCE_IMAGE_MODELING_MODES:
        return None, "unsupported_modeling_mode"
    if any(bool(session_data.get(key)) for key in _SOURCE_IMAGE_SURFACE_KEYS):
        return None, "surface_overlay"
    if any(
        bool(source.get(key))
        for source in (session_data, cache_meta)
        for key in ("color_card_source_palette", "color_card_palette")
    ):
        return None, "composite_grid"
    for key, expected in (("target_w", width_px), ("target_h", height_px)):
        raw_dimension = cache_meta.get(key)
        if raw_dimension is None:
            continue
        if isinstance(raw_dimension, bool):
            return None, "cache_dimension_mismatch"
        try:
            actual_dimension = int(raw_dimension)
        except (TypeError, ValueError):
            return None, "cache_dimension_mismatch"
        if actual_dimension != expected:
            return None, "cache_dimension_mismatch"
    raw_path = session_data.get("image_path")
    if not isinstance(raw_path, str):
        return None, "source_path_invalid"
    normalized_path = _normalized_local_path(raw_path)
    if normalized_path is None:
        return None, "source_path_invalid"
    if raw_path.lower().split("?", 1)[0].split("#", 1)[0].endswith((".svg", ".svgz")):
        return None, "svg_source"
    return os.path.abspath(raw_path), "ok"


def _regular_file_identity(
    st: os.stat_result,
) -> tuple[int, int, int, int] | None:
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if reparse_flag and getattr(st, "st_file_attributes", 0) & reparse_flag:
        return None
    return (
        int(st.st_dev),
        int(st.st_ino),
        int(st.st_size),
        int(st.st_mtime_ns),
    )


def _build_source_image(
    job: _SourceImageJob,
    mask_solid: np.ndarray,
    store: SessionStore,
) -> tuple[_SourceImageCandidate | None, str]:
    """Reconstruct a masked, metadata-free RGBA PNG from a live session file."""

    if not _source_path_is_owned(store, job.session_id, job.normalized_path):
        return None, "source_ownership_lost"
    try:
        path_stat = os.lstat(job.image_path)
    except OSError:
        return None, "source_file_unavailable"
    path_identity = _regular_file_identity(path_stat)
    if path_identity is None:
        return None, "source_file_untrusted"
    if (
        path_identity[2] <= 0
        or path_identity[2] > _SOURCE_IMAGE_MAX_INPUT_BYTES
    ):
        return None, "source_file_size_unsupported"
    try:
        with open(job.image_path, "rb") as handle:
            fd = handle.fileno()
            before_identity = _regular_file_identity(os.fstat(fd))
            if before_identity is None:
                return None, "source_file_untrusted"
            if before_identity != path_identity:
                return None, "source_file_changed"
            if (
                before_identity[2] <= 0
                or before_identity[2] > _SOURCE_IMAGE_MAX_INPUT_BYTES
            ):
                return None, "source_file_size_unsupported"
            chunks: list[bytes] = []
            total_bytes = 0
            while True:
                chunk = handle.read(1 << 20)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > _SOURCE_IMAGE_MAX_INPUT_BYTES:
                    return None, "source_file_size_unsupported"
                chunks.append(chunk)
            after_identity = _regular_file_identity(os.fstat(fd))
    except OSError:
        return None, "source_file_unavailable"
    data = b"".join(chunks)
    if (
        after_identity is None
        or after_identity != before_identity
        or len(data) != before_identity[2]
    ):
        return None, "source_file_changed"
    try:
        final_path_stat = os.lstat(job.image_path)
    except OSError:
        return None, "source_file_unavailable"
    if _regular_file_identity(final_path_stat) != before_identity:
        return None, "source_file_changed"
    try:
        with Image.open(io.BytesIO(data)) as image:
            if not image.format:
                return None, "source_decode_failed"
            source_width = int(image.width)
            source_height = int(image.height)
            if source_width < 1 or source_height < 1:
                return None, "source_geometry_mismatch"
            if source_width * source_height > _SOURCE_IMAGE_MAX_PIXELS:
                return None, "source_pixel_limit_exceeded"
            if (
                int(getattr(image, "n_frames", 1)) != 1
                or bool(getattr(image, "is_animated", False))
            ):
                return None, "source_multiframe"
            expected_height = max(
                1, int(job.width_px * source_height / source_width)
            )
            if expected_height != job.height_px:
                return None, "source_aspect_mismatch"
            image.load()
            resized = image.convert("RGBA").resize(
                (job.width_px, job.height_px),
                Image.Resampling.NEAREST,
            )
            rgba = np.asarray(resized, dtype=np.uint8)
    except (
        OSError,
        EOFError,
        ValueError,
        TypeError,
        SyntaxError,
        Image.DecompressionBombError,
    ):
        return None, "source_decode_failed"
    mask = np.asarray(mask_solid, dtype=bool)
    if (
        mask.shape != (job.height_px, job.width_px)
        or rgba.shape != (job.height_px, job.width_px, 4)
    ):
        return None, "mask_shape_mismatch"
    if not mask.any():
        return None, "mask_shape_mismatch"
    if np.any(rgba[..., 3][mask] < MIN_PRINTABLE_ALPHA):
        return None, "source_alpha_conflict"
    output = np.zeros_like(rgba)
    output[mask] = rgba[mask]
    try:
        buffer = io.BytesIO()
        Image.fromarray(output, mode="RGBA").save(buffer, format="PNG")
        png_bytes = buffer.getvalue()
    except (OSError, ValueError):
        return None, "source_encode_failed"
    if len(png_bytes) > job.remaining_budget_bytes:
        return None, "budget_exceeded"
    return (
        _SourceImageCandidate(
            png_bytes=png_bytes,
            width_px=job.width_px,
            height_px=job.height_px,
            file_identity=before_identity,
        ),
        "ok",
    )


def _execute_source_image_job(
    job: _SourceImageJob,
    mask_solid: np.ndarray,
    store: SessionStore,
) -> tuple[_SourceImageCandidate | None, str]:
    try:
        return _build_source_image(job, mask_solid, store)
    except Exception:
        return None, "source_image_failed"
    finally:
        _SOURCE_IMAGE_BUSY_LOCK.release()


def _assert_stack_snapshot_session_current(
    store: SessionStore,
    session_id: str,
    expected_revision: int,
) -> _SessionSourceGuard:
    with replacement_history_lock(session_id):
        with selection_lock(session_id):
            latest_session = store.get(session_id)
            if latest_session is None:
                raise preview_session_expired("Session not found")
            if get_editor_content_revision(latest_session) != expected_revision:
                raise _stale_snapshot_error()
            raw_path = latest_session.get("image_path")
            temp_paths = tuple(
                path
                for path in store.get_temp_file_paths(session_id)
                if isinstance(path, str)
            )
            return _SessionSourceGuard(
                image_path=raw_path if isinstance(raw_path, str) else None,
                normalized_path=_normalized_local_path(raw_path),
                temp_paths=temp_paths,
            )


def _source_guard_accepts(
    guard: _SessionSourceGuard,
    normalized_path: str,
    image_path: str,
    candidate: _SourceImageCandidate | None,
) -> bool:
    if guard.normalized_path != normalized_path:
        return False
    if not _path_is_registered_temp_file(guard.temp_paths, normalized_path):
        return False
    if candidate is None:
        return True
    try:
        path_stat = os.lstat(image_path)
    except OSError:
        return False
    return _regular_file_identity(path_stat) == candidate.file_identity


def _log_source_image_omitted(
    reason: str,
    width_px: int,
    height_px: int,
) -> None:
    log.debug(
        "Stack snapshot source image omitted",
        extra={
            "event": "stack_snapshot_source_image_omitted",
            "reason": str(reason),
            "width_px": int(width_px),
            "height_px": int(height_px),
        },
    )


def _log_source_image_included(
    *,
    width_px: int,
    height_px: int,
    png_bytes: int,
) -> None:
    log.debug(
        "Stack snapshot source image included",
        extra={
            "event": "stack_snapshot_source_image_included",
            "width_px": int(width_px),
            "height_px": int(height_px),
            "png_bytes": int(png_bytes),
        },
    )


async def _resolve_source_image(
    *,
    store: SessionStore,
    session_id: str,
    session_snapshot: dict[str, Any],
    cache_meta: dict[str, Any],
    mask_solid: np.ndarray,
    width_px: int,
    height_px: int,
    remaining_budget_bytes: int,
    content_revision: int,
) -> StackPreviewImage | None:
    source_path, reason = _select_source_image_path(
        session_snapshot,
        cache_meta,
        width_px=width_px,
        height_px=height_px,
    )
    candidate: _SourceImageCandidate | None = None
    normalized_path: str | None = None
    if source_path is not None:
        normalized_path = os.path.normcase(os.path.abspath(source_path))
        if not _source_path_is_owned(store, session_id, normalized_path):
            reason = "source_not_owned"
        elif remaining_budget_bytes < 1:
            reason = "budget_exceeded"
        elif not _SOURCE_IMAGE_BUSY_LOCK.acquire(blocking=False):
            reason = "busy"
        else:
            job = _SourceImageJob(
                session_id=session_id,
                image_path=source_path,
                normalized_path=normalized_path,
                width_px=width_px,
                height_px=height_px,
                remaining_budget_bytes=remaining_budget_bytes,
            )
            loop = asyncio.get_running_loop()
            try:
                future = loop.run_in_executor(
                    _SOURCE_IMAGE_EXECUTOR,
                    _execute_source_image_job,
                    job,
                    mask_solid,
                    store,
                )
            except Exception:
                _SOURCE_IMAGE_BUSY_LOCK.release()
                candidate, reason = None, "source_image_failed"
            else:
                try:
                    candidate, reason = await future
                except asyncio.CancelledError:
                    raise
                except Exception:
                    candidate, reason = None, "source_image_failed"
    guard = _assert_stack_snapshot_session_current(
        store,
        session_id,
        content_revision,
    )
    if (
        candidate is not None
        and normalized_path is not None
        and source_path is not None
        and not _source_guard_accepts(
            guard,
            normalized_path,
            source_path,
            candidate,
        )
    ):
        candidate = None
        reason = "source_guard_rejected"
    if candidate is None:
        _log_source_image_omitted(reason, width_px, height_px)
        return None
    _log_source_image_included(
        width_px=candidate.width_px,
        height_px=candidate.height_px,
        png_bytes=len(candidate.png_bytes),
    )
    return StackPreviewImage(
        widthPx=candidate.width_px,
        heightPx=candidate.height_px,
        pngBase64=base64.b64encode(candidate.png_bytes).decode("ascii"),
    )



# ---------------------------------------------------------------------------
# Snapshot route
# ---------------------------------------------------------------------------


@router.post("/stack-snapshot", response_model=StackSnapshotResponse)
async def stack_snapshot(
    body: StackSnapshotRequest,
    store: SessionStore = Depends(get_session_store),
) -> StackSnapshotResponse:
    """Return the committed unique stack snapshot for one converter session."""

    session_id = body.session_id
    with replacement_history_lock(session_id):
        with selection_lock(session_id):
            live_session = store.get(session_id)
            if live_session is None:
                return StackSnapshotResponse(
                    available=False, reason="no-active-session"
                )
            cache_value = live_session.get("preview_cache")
            if cache_value is None:
                return StackSnapshotResponse(
                    available=False, reason="no-committed-preview"
                )
            content_revision = get_editor_content_revision(live_session)
            if (
                body.expected_editor_content_revision is not None
                and int(body.expected_editor_content_revision) != content_revision
            ):
                raise _stale_snapshot_error()
            try:
                session_snapshot = deepcopy(live_session)
            except (OSError, TypeError, ValueError, RuntimeError) as exc:
                raise preview_session_expired(
                    "Committed preview could not be snapshotted safely; "
                    "refresh preview and try again."
                ) from exc

    cache_snapshot = session_snapshot.get("preview_cache")
    if is_preview_cache_artifact_ref(cache_snapshot):
        cache_meta = get_preview_cache_metadata(cache_snapshot)
        try:
            cache_view = hydrate_preview_cache(
                cache_snapshot,
                fields={"matched_rgb", "mask_solid", "material_matrix"},
            )
        except (OSError, EOFError) as exc:
            log.warning(
                "Stack snapshot preview artifacts are unavailable",
                extra={
                    "event": "stack_snapshot_artifact_unavailable",
                    "error_type": type(exc).__name__,
                },
            )
            raise _stale_snapshot_error() from exc
        except (ValueError, TypeError, KeyError) as exc:
            log.warning(
                "Stack snapshot preview artifacts are structurally invalid",
                extra={
                    "event": "stack_snapshot_artifact_invalid",
                    "error_type": type(exc).__name__,
                },
            )
            return StackSnapshotResponse(
                available=False, reason="no-committed-preview"
            )
    else:
        cache_meta = cache_snapshot if isinstance(cache_snapshot, dict) else {}
        cache_view = cache_snapshot

    if not isinstance(cache_view, dict):
        return StackSnapshotResponse(
            available=False, reason="no-committed-preview"
        )
    matched_rgb = cache_view.get("matched_rgb")
    mask_solid = cache_view.get("mask_solid")
    material_matrix = cache_view.get("material_matrix")
    if (
        not isinstance(matched_rgb, np.ndarray)
        or not isinstance(mask_solid, np.ndarray)
        or not isinstance(material_matrix, np.ndarray)
    ):
        return StackSnapshotResponse(
            available=False, reason="no-committed-preview"
        )
    if not 1 <= int(material_matrix.shape[2]) <= 32:
        raise _http_error(
            422,
            "stack-result-capacity-exceeded",
            "The committed stack depth exceeds the Workshop contract limit of "
            "32 layers.",
            recoverable=False,
        )

    material_source = str(session_snapshot.get("material_source") or "lut")
    if material_source not in {"lut", "material_archive"}:
        material_source = "lut"
    dynamic_layer_count = bool(
        session_snapshot.get("material_dynamic_layer_count_enabled", False)
    )

    native_palette_length = _native_palette_length(session_snapshot, cache_meta)
    virtual_slot_ids = _virtual_slot_ids(session_snapshot, native_palette_length)
    try:
        extraction = extract_unique_stack_entries(
            matched_rgb,
            mask_solid,
            material_matrix,
            virtual_slot_ids=virtual_slot_ids,
            native_palette_length=(
                native_palette_length if native_palette_length > 0 else None
            ),
            override_masks=_override_masks(session_snapshot),
        )
        backing_index = _resolve_backing_index(
            session_snapshot, cache_meta, material_source
        )
        filaments = _build_filaments(
            session_data=session_snapshot,
            cache_meta=cache_meta,
            entries=extraction.entries,
            backing_index=backing_index,
        )
    except StackResultCapacityError as exc:
        raise _http_error(
            422, exc.error_type, str(exc), recoverable=False
        ) from exc
    except StackResultInputError as exc:
        raise _http_error(
            422, exc.error_type, str(exc), recoverable=True
        ) from exc
    except StackResultError as exc:
        raise _http_error(
            422, exc.error_type, str(exc), recoverable=True
        ) from exc

    layer_count = int(material_matrix.shape[2])
    layer_height_mm = _resolve_layer_height_mm(session_snapshot, cache_meta)
    spacer_thick_mm = _resolve_spacer_thick_mm(session_snapshot, cache_meta)
    physical_width_mm, physical_height_mm = _physical_dimensions(
        width_px=extraction.width_px,
        height_px=extraction.height_px,
        cache_meta=cache_meta,
        session_data=session_snapshot,
    )

    now = time.time()
    snapshot_id = _mint_snapshot_id()
    expires_at = now + STACK_SNAPSHOT_TTL_SECONDS
    record = _SnapshotRecord(
        snapshot_id=snapshot_id,
        session_id=session_id,
        content_revision=content_revision,
        captured_at=now,
        expires_at=expires_at,
        entries=extraction.entries,
        filaments=filaments,
        color_mode=str(
            cache_meta.get("color_mode")
            or session_snapshot.get("color_mode")
            or "4-Color CMYW"
        )[:64],
        material_source=material_source,
        source_kind=_source_kind(session_snapshot, cache_meta),
        layer_count=layer_count,
        dynamic_layer_count=dynamic_layer_count,
        layer_height_mm=layer_height_mm,
        spacer_thick_mm=spacer_thick_mm,
        physical_width_mm=physical_width_mm,
        physical_height_mm=physical_height_mm,
        solid_pixel_count=extraction.solid_pixel_count,
    )
    preview_image = None
    preview_png_byte_length = 0
    if body.include_preview_png:
        png_bytes = _preview_png_bytes(matched_rgb, mask_solid)
        preview_png_byte_length = len(png_bytes)
        preview_image = StackPreviewImage(
            widthPx=extraction.width_px,
            heightPx=extraction.height_px,
            pngBase64=base64.b64encode(png_bytes).decode("ascii"),
        )

    pixel_map = None
    pixel_map_byte_length = 0
    if body.include_pixel_map:
        index_buffer = np.ascontiguousarray(
            extraction.pixel_index_map, dtype="<u2"
        ).tobytes()
        pixel_map_byte_length = len(index_buffer)
        pixel_map = StackPixelOwnershipMap(
            widthPx=extraction.width_px,
            heightPx=extraction.height_px,
            indexBufferBase64=base64.b64encode(index_buffer).decode("ascii"),
        )

    source_image: StackPreviewImage | None = None
    if body.include_source_image:
        source_image = await _resolve_source_image(
            store=store,
            session_id=session_id,
            session_snapshot=session_snapshot,
            cache_meta=cache_meta,
            mask_solid=mask_solid,
            width_px=extraction.width_px,
            height_px=extraction.height_px,
            remaining_budget_bytes=(
                STACK_SNAPSHOT_BINARY_BUDGET_BYTES
                - preview_png_byte_length
                - pixel_map_byte_length
            ),
            content_revision=content_revision,
        )
    _store_snapshot(record)

    snapshot = StackResultSnapshot(
        snapshotId=snapshot_id,
        capturedAt=_isoformat(now),
        expiresAt=_isoformat(expires_at),
        contentRevision=content_revision,
        sourceKind=record.source_kind,
        colorMode=record.color_mode,
        materialSource=record.material_source,
        maxLayerCount=layer_count,
        dynamicLayerCount=dynamic_layer_count,
        layerHeightMm=layer_height_mm,
        spacerThickMm=spacer_thick_mm,
        dimensions=StackSnapshotDimensions(
            imageWidthPx=extraction.width_px,
            imageHeightPx=extraction.height_px,
            solidPixelCount=extraction.solid_pixel_count,
            physicalWidthMm=physical_width_mm,
            physicalHeightMm=physical_height_mm,
        ),
        filaments=[
            StackFilamentSlot(
                slotId=item["slotId"],
                role=item["role"],
                displayName=item["displayName"],
                brand=item["brand"],
                hex=item["hex"],
                rgb=item["rgb"],
                tdMm=item["tdMm"],
                isVirtual=item["isVirtual"],
            )
            for item in filaments
        ],
        entries=[entry.as_dict() for entry in extraction.entries],
        previewImage=preview_image,
        pixelMap=pixel_map,
        sourceImage=source_image,
    )
    return StackSnapshotResponse(available=True, snapshot=snapshot)
