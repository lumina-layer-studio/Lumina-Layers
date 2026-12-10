"""Generic Workshop API 1.3.0 stack-result snapshot and swatch-card routes.

通用 Workshop API 1.3.0 叠色快照与权威色卡导出路由。

Two host endpoints back the ``stack-result.read`` and ``swatch-card.export`` RPCs:

* ``POST /api/convert/stack-snapshot`` hydrates the committed
  ``preview_cache`` under the canonical ``replacement_history_lock`` →
  ``selection_lock`` order, verifies ``editor_content_revision``, and
  returns unique ``(matchedRgb, layerStackTopToBottom)`` entries together
  with the compact Uint16 pixel ownership map and a lossless PNG preview.
* ``POST /api/convert/swatch-card`` fills selected entries verbatim into a
  printable card raster and exports an authoritative 3MF (single card) or
  a ZIP of previously generated cards (bundle). Every artifact is
  registered with ``ttl_seconds=BATCH_DOWNLOAD_TTL_SECONDS`` so downloads
  survive source-session closure.

All identifiers are host-minted opaque values; the routes never expose raw
session ids, ``/api/files`` URLs, or filesystem paths in the payloads that
the trusted frontend forwards to a sandboxed module.
"""

from __future__ import annotations

import base64
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import io
import math
import os
import pickle
import re
import secrets
import tempfile
import threading
import time
import uuid
import zipfile

import numpy as np
from fastapi import APIRouter, Depends, HTTPException
from PIL import Image

from api.dependencies import get_file_registry, get_session_store, get_worker_pool
from api.editor_commit import get_editor_content_revision
from api.errors import preview_session_expired, to_http_exception
from api.export_device_validation import validate_export_device_selection
from api.file_registry import FileRegistry
from api.preview_cache_artifacts import (
    get_preview_cache_metadata,
    hydrate_preview_cache,
    is_preview_cache_artifact_ref,
)
from api.recipe_override_resolution import (
    _backfill_recipe_override_virtual_materials,
    _normalize_recipe_overrides,
)
from api.replacement_history import replacement_history_lock
from api.schemas.swatch_card import (
    StackFilamentSlot,
    StackPixelOwnershipMap,
    StackPreviewImage,
    StackResultSnapshot,
    StackSnapshotDimensions,
    StackSnapshotRequest,
    StackSnapshotResponse,
    SwatchCardArtifact,
    SwatchCardGenerateRequest,
    SwatchCardGenerateResponse,
    SwatchCardLayoutRequest,
)
from api.selection_state import selection_lock
from api.session_store import SessionStore
from api.structured_logging import get_logger
from api.worker_pool import WorkerPoolManager
from api.workers.converter_workers import worker_generate_model
from config import (
    DEFAULT_PRINTER_ID,
    DEFAULT_SLICER_ID,
    TEMP_DIR,
    ModelingMode as CoreModelingMode,
)
from core.print_layers import resolve_coating_height_mm
from core.recipe_virtual_materials import build_virtual_material_registry
from core.swatch_card import (
    SwatchCardCapacityError,
    SwatchCardEntryUnknownError,
    SwatchCardError,
    SwatchCardInputError,
    SwatchCardLayout,
    StackRecipeEntry,
    build_swatch_card_raster,
    extract_unique_stack_entries,
    select_entries,
)
from utils.bambu_3mf_writer import read_wipe_tower_placement_warnings

from .common import (
    BATCH_DOWNLOAD_TTL_SECONDS,
    LUT_DATA_UNAVAILABLE_DETAIL,
    ROUTER_HANDLED_ERRORS,
    _resolve_material_backing_index,
)

router = APIRouter()
log = get_logger(__name__)

STACK_SNAPSHOT_TTL_SECONDS = 3600
MAX_SNAPSHOTS_PER_SESSION = 8
MAX_SESSION_LOCKS = 256
_DEFAULT_PHYSICAL_WIDTH_MM = 100.0
_DEFAULT_LAYER_HEIGHT_MM = 0.08
_DEFAULT_SPACER_THICK_MM = 0.48
_DEFAULT_NOZZLE_SIZE = "0.4"
_MAX_FILAMENT_SLOT_ID = 63


# ---------------------------------------------------------------------------
# Host-minted opaque snapshot and download-token state (single process)
# ---------------------------------------------------------------------------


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


@dataclass(frozen=True, slots=True)
class _DownloadRecord:
    token: str
    file_id: str
    session_id: str
    snapshot_id: str
    kind: str
    file_name: str
    expires_at: float


_SNAPSHOTS: dict[str, _SnapshotRecord] = {}
_DOWNLOAD_TOKENS: dict[str, _DownloadRecord] = {}
_STATE_LOCK = threading.Lock()
_SESSION_LOCKS: dict[str, threading.Lock] = {}


def _isoformat(epoch_seconds: float) -> str:
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).isoformat()


def _mint_snapshot_id() -> str:
    return f"snap_{secrets.token_urlsafe(24)}"


def _mint_download_token() -> str:
    return f"dl_{secrets.token_urlsafe(24)}"


def _purge_expired(now: float) -> None:
    for key, record in list(_SNAPSHOTS.items()):
        if record.expires_at <= now:
            _SNAPSHOTS.pop(key, None)
    for key, record in list(_DOWNLOAD_TOKENS.items()):
        if record.expires_at <= now:
            _DOWNLOAD_TOKENS.pop(key, None)


def _session_lock(session_id: str) -> threading.Lock:
    with _STATE_LOCK:
        lock = _SESSION_LOCKS.get(session_id)
        if lock is None:
            if len(_SESSION_LOCKS) >= MAX_SESSION_LOCKS:
                for key, candidate in list(_SESSION_LOCKS.items()):
                    if not candidate.locked():
                        _SESSION_LOCKS.pop(key, None)
                        break
            lock = threading.Lock()
            _SESSION_LOCKS[session_id] = lock
        return lock


def _purge_session_lock(session_id: str) -> None:
    """Drop an idle per-session export lock once its session is closed."""

    with _STATE_LOCK:
        lock = _SESSION_LOCKS.get(session_id)
        if lock is not None and not lock.locked():
            _SESSION_LOCKS.pop(session_id, None)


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


def reset_swatch_card_state_for_tests() -> None:
    """Clear process-local snapshot and token state (tests only)."""

    with _STATE_LOCK:
        _SNAPSHOTS.clear()
        _DOWNLOAD_TOKENS.clear()
        _SESSION_LOCKS.clear()


def _register_download(
    *,
    file_id: str,
    session_id: str,
    snapshot_id: str,
    kind: str,
    file_name: str,
    ttl_seconds: int,
) -> _DownloadRecord:
    token = _mint_download_token()
    record = _DownloadRecord(
        token=token,
        file_id=file_id,
        session_id=session_id,
        snapshot_id=snapshot_id,
        kind=kind,
        file_name=file_name,
        expires_at=time.time() + ttl_seconds,
    )
    with _STATE_LOCK:
        _DOWNLOAD_TOKENS[token] = record
    return record


def _resolve_download(token: str, session_id: str) -> _DownloadRecord:
    now = time.time()
    with _STATE_LOCK:
        _purge_expired(now)
        record = _DOWNLOAD_TOKENS.get(token)
    if record is None or record.session_id != session_id:
        raise _http_error(
            409,
            "swatch-card-download-expired",
            "The requested swatch-card download has expired; generate the card again.",
            recoverable=True,
        )
    return record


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


def _snapshot_expired_error() -> HTTPException:
    return _http_error(
        409,
        "stack-snapshot-expired",
        "The stack snapshot expired; refresh the stack result and try again.",
        recoverable=True,
    )


def _busy_error() -> HTTPException:
    return _http_error(
        409,
        "swatch-card-busy",
        "A swatch card is already being generated for this session.",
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
            "swatch-card-capacity-exceeded",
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
            "swatch-card-capacity-exceeded",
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


def _card_png_bytes(rgb: np.ndarray, mask_solid: np.ndarray) -> bytes:
    return _preview_png_bytes(rgb, mask_solid)


async def _submit_worker(
    pool: WorkerPoolManager,
    image_path: str,
    lut_path: str,
    params: dict,
) -> dict:
    try:
        return await pool.submit(worker_generate_model, image_path, lut_path, params)
    except ROUTER_HANDLED_ERRORS as exc:
        raise to_http_exception(exc, "export") from exc


def _write_temp_array(array: np.ndarray, suffix: str = ".npy") -> str:
    fd, path = tempfile.mkstemp(suffix=suffix, dir=TEMP_DIR)
    os.close(fd)
    if suffix == ".npy":
        np.save(path, array, allow_pickle=False)
    return path


def _remove_temp_paths(paths: list[str]) -> None:
    for path in paths:
        try:
            os.unlink(path)
        except OSError:
            pass


def _normalized_recipe_overrides(
    session_data: dict,
) -> list[dict[str, object]] | None:
    """Normalize and virtual-backfill the session recipe overrides for a worker.

    The swatch-card raster already contains the authoritative material matrix,
    so the worker only needs the override declarations to rebuild the virtual
    material registry and extend its palette. Recipes are never re-applied
    because every region mask synthesized below is entirely ``False``.
    """

    normalized = _normalize_recipe_overrides(
        session_data.get("recipe_overrides") or None
    )
    if not normalized:
        return None
    return _backfill_recipe_override_virtual_materials(session_data, normalized)


def _write_recipe_override_masks(
    overrides: list[dict[str, object]] | None,
    *,
    height_px: int,
    width_px: int,
) -> str | None:
    """Write all-``False`` region masks matching the swatch-card raster grid.

    ``s03_color_replacement`` only builds and extends the virtual palette when
    both ``recipe_overrides`` and a masks path are present. All-``False`` masks
    guarantee the palette is extended without rewriting the authoritative
    matrix.
    """

    if not overrides:
        return None
    region_ids = {
        str(item.get("region_id") or "").strip()
        for item in overrides
        if isinstance(item, dict)
    }
    region_ids.discard("")
    if not region_ids:
        return None
    masks = {
        region_id: np.zeros((height_px, width_px), dtype=bool)
        for region_id in sorted(region_ids)
    }
    fd, path = tempfile.mkstemp(suffix=".pkl", dir=TEMP_DIR)
    try:
        with os.fdopen(fd, "wb") as handle:
            pickle.dump(masks, handle)
    except BaseException:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return path


def _resolve_device_target(
    body: SwatchCardGenerateRequest,
) -> tuple[str, str, str]:
    """Resolve the effective printer/slicer/nozzle for a card export.

    Supplied device parameters win while ``useActiveConverterTarget`` is true;
    otherwise (or when omitted) the host default target is used.
    """

    if not body.use_active_converter_target:
        return DEFAULT_PRINTER_ID, DEFAULT_SLICER_ID, _DEFAULT_NOZZLE_SIZE
    return (
        body.printer_id or DEFAULT_PRINTER_ID,
        body.slicer or DEFAULT_SLICER_ID,
        body.nozzle_size or _DEFAULT_NOZZLE_SIZE,
    )


def _export_failed_error(exc: OSError) -> HTTPException:
    log.warning(
        "Swatch-card artifact write failed",
        extra={
            "event": "swatch_card_export_io_failed",
            "error_type": type(exc).__name__,
        },
    )
    # 503 keeps the contract code intact: ``api.app`` rewrites generic 500
    # details to ``internal_processing_error``.
    return _http_error(
        503,
        "swatch-card-export-failed",
        "Swatch-card export failed while writing the artifact. Retry, or "
        "inspect the server log.",
        recoverable=True,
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
            "swatch-card-capacity-exceeded",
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
    except SwatchCardEntryUnknownError as exc:
        raise _http_error(
            422, exc.error_type, str(exc), recoverable=True
        ) from exc
    except SwatchCardCapacityError as exc:
        raise _http_error(
            422, exc.error_type, str(exc), recoverable=False
        ) from exc
    except SwatchCardError as exc:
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
    _store_snapshot(record)

    preview_image = None
    if body.include_preview_png:
        png_bytes = _preview_png_bytes(matched_rgb, mask_solid)
        preview_image = StackPreviewImage(
            widthPx=extraction.width_px,
            heightPx=extraction.height_px,
            pngBase64=base64.b64encode(png_bytes).decode("ascii"),
        )

    pixel_map = None
    if body.include_pixel_map:
        index_buffer = np.ascontiguousarray(
            extraction.pixel_index_map, dtype="<u2"
        ).tobytes()
        pixel_map = StackPixelOwnershipMap(
            widthPx=extraction.width_px,
            heightPx=extraction.height_px,
            indexBufferBase64=base64.b64encode(index_buffer).decode("ascii"),
        )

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
    )
    return StackSnapshotResponse(available=True, snapshot=snapshot)


# ---------------------------------------------------------------------------
# Swatch-card generation route
# ---------------------------------------------------------------------------


def _resolve_live_snapshot(
    body: SwatchCardGenerateRequest,
    store: SessionStore,
) -> tuple[_SnapshotRecord, dict]:
    now = time.time()
    with _STATE_LOCK:
        _purge_expired(now)
        record = _SNAPSHOTS.get(body.snapshot_id)
    if record is None:
        raise _snapshot_expired_error()
    if record.session_id != body.session_id:
        raise _http_error(
            403,
            "permission-denied",
            "The stack snapshot does not belong to this session.",
            recoverable=False,
        )
    live_session = store.get(body.session_id)
    if live_session is None:
        raise _http_error(
            409,
            "stack-result-unavailable",
            "The converter session is no longer active; open a preview session "
            "and refresh the stack result before generating swatch cards.",
            recoverable=True,
        )
    if get_editor_content_revision(live_session) != record.content_revision:
        raise _stale_snapshot_error()
    return record, live_session


def _card_worker_params(
    *,
    record: _SnapshotRecord,
    live_session: dict,
    layout: SwatchCardLayout,
    raster_width_mm: float,
    spacer_thick_mm: float,
    entry_count: int,
    matched_rgb_path: str,
    mask_solid_path: str,
    material_matrix_path: str,
    printer_id: str,
    slicer: str,
    nozzle_size: str,
    recipe_overrides: list[dict[str, object]] | None,
    recipe_override_masks_path: str | None,
    request: SwatchCardGenerateRequest,
) -> dict:
    params: dict = {
        "target_width_mm": raster_width_mm,
        "spacer_thick": spacer_thick_mm,
        "structure_mode": "Single-sided",
        "color_mode": record.color_mode,
        "color_layers": record.layer_count,
        "layer_height_mm": record.layer_height_mm,
        "model_enable": False,
        "model_only": False,
        "model_threshold": None,
        "model_margin": None,
        "add_loop": False,
        "loop_width": 0,
        "loop_length": 0,
        "loop_hole": 0,
        "loop_pos": None,
        "loop_angle": 0,
        "loop_offset_x": 0,
        "loop_offset_y": 0,
        "loop_position_preset": None,
        "enable_fridge_magnet": False,
        "fridge_magnets": [],
        "modeling_mode": CoreModelingMode.PIXEL,
        "quantize_colors": max(1, int(entry_count)),
        "replacement_regions": None,
        "recipe_overrides": recipe_overrides,
        "recipe_override_masks_path": recipe_override_masks_path,
        "separate_backing": bool(layout.separate_backing),
        # The independent Backing part always stays inside the same
        # single-plate .3mf assembly; never split into separate projects.
        "backing_output": "same_project",
        "enable_relief": False,
        "height_mode": "color",
        "heightmap_path": None,
        "color_height_map": None,
        "heightmap_max_height": None,
        "enable_cleanup": False,
        "enable_outline": False,
        "outline_width": None,
        "enable_cloisonne": False,
        "wire_width_mm": None,
        "wire_height_mm": None,
        "free_color_set": None,
        "enable_coating": bool(layout.enable_coating),
        "coating_height_mm": (
            resolve_coating_height_mm(layout.coating_height_mm)
            if layout.enable_coating
            else 0.08
        ),
        "hue_weight": 0.0,
        "chroma_gate": 0,
        "use_lut_constrained": False,
        "auto_dynamic_range": False,
        "matched_rgb_path": matched_rgb_path,
        "mask_solid_path": mask_solid_path,
        "material_matrix_path": material_matrix_path,
        "reuse_preview_analysis": "required",
        "final_material_matrix_is_authoritative": True,
        "printer_id": printer_id,
        "slicer": slicer,
        "nozzle_size": nozzle_size,
        "device_profile_id": request.device_profile_id,
        "build_plate_id": request.build_plate_id,
        "custom_3mf_template_id": request.custom_3mf_template_id,
        "enable_base_layer_height_modifier": False,
        "enable_wipe_tower_auto_placement": (
            request.enable_wipe_tower_auto_placement
        ),
        "material_source": record.material_source,
        "material_dynamic_layer_count_enabled": record.dynamic_layer_count,
        "material_min_layer_count": int(
            live_session.get("material_min_layer_count", 5)
        ),
        "material_max_layer_count": int(
            live_session.get("material_max_layer_count", record.layer_count)
        ),
        "material_delta_e00_tolerance": float(
            live_session.get("material_delta_e00_tolerance", 0.5)
        ),
    }
    if record.material_source == "material_archive":
        selected_materials = live_session.get("selected_materials") or []
        params["selected_materials"] = selected_materials
        params["material_layer_count"] = live_session.get("material_layer_count")
        params["material_layer_height_mm"] = live_session.get(
            "material_layer_height_mm"
        )
        params["material_grid_resolution"] = live_session.get(
            "material_grid_resolution"
        )
        params["material_backing_material_index"] = _resolve_material_backing_index(
            selected_materials,
            live_session.get("material_backing_material_index"),
        )
    return params


def _worker_lut_path(live_session: dict, material_source: str) -> str:
    if material_source == "material_archive":
        return "__material_archive__"
    lut_path = live_session.get("lut_path")
    if not isinstance(lut_path, str) or not lut_path or not os.path.exists(lut_path):
        raise preview_session_expired(LUT_DATA_UNAVAILABLE_DETAIL)
    return lut_path


@router.post("/swatch-card", response_model=SwatchCardGenerateResponse)
async def generate_swatch_card(
    body: SwatchCardGenerateRequest,
    store: SessionStore = Depends(get_session_store),
    registry: FileRegistry = Depends(get_file_registry),
    pool: WorkerPoolManager = Depends(get_worker_pool),
) -> SwatchCardGenerateResponse:
    """Export one authoritative swatch-card 3MF or a multi-card ZIP bundle."""

    printer_id, slicer, nozzle_size = _resolve_device_target(body)
    validate_export_device_selection(
        printer_id=printer_id,
        slicer=slicer,
        nozzle_size=nozzle_size,
        device_profile_id=body.device_profile_id,
        build_plate_id=body.build_plate_id,
        custom_3mf_template_id=body.custom_3mf_template_id,
        supports_custom_template=True,
    )

    session_lock = _session_lock(body.session_id)
    if not session_lock.acquire(blocking=False):
        raise _busy_error()
    try:
        record, live_session = _resolve_live_snapshot(body, store)
        if body.mode == "bundle":
            return _generate_bundle(
                body=body,
                record=record,
                registry=registry,
            )
        return await _generate_single_card(
            body=body,
            record=record,
            live_session=live_session,
            registry=registry,
            pool=pool,
            printer_id=printer_id,
            slicer=slicer,
            nozzle_size=nozzle_size,
        )
    finally:
        session_lock.release()
        if store.get(body.session_id) is None:
            _purge_session_lock(body.session_id)


async def _generate_single_card(
    *,
    body: SwatchCardGenerateRequest,
    record: _SnapshotRecord,
    live_session: dict,
    registry: FileRegistry,
    pool: WorkerPoolManager,
    printer_id: str,
    slicer: str,
    nozzle_size: str,
) -> SwatchCardGenerateResponse:
    assert body.layout is not None
    try:
        selected = select_entries(record.entries, body.entry_ids or [])
    except SwatchCardEntryUnknownError as exc:
        raise _http_error(422, exc.error_type, str(exc), recoverable=True) from exc
    except SwatchCardCapacityError as exc:
        raise _http_error(422, exc.error_type, str(exc), recoverable=False) from exc
    except SwatchCardInputError as exc:
        raise _http_error(422, exc.error_type, str(exc), recoverable=True) from exc

    layout_request: SwatchCardLayoutRequest = body.layout
    layout = SwatchCardLayout(
        columns=layout_request.columns,
        swatch_width_mm=layout_request.swatch_width_mm,
        swatch_height_mm=layout_request.swatch_height_mm,
        gap_mm=layout_request.gap_mm,
        margin_mm=layout_request.margin_mm,
        spacer_thick_mm=layout_request.spacer_thick_mm,
        include_orientation_notch=layout_request.include_orientation_notch,
        separate_backing=layout_request.separate_backing,
        enable_coating=layout_request.enable_coating,
        coating_height_mm=layout_request.coating_height_mm,
    )
    backing_index = _resolve_backing_index(
        live_session,
        get_preview_cache_metadata(live_session.get("preview_cache") or {})
        if is_preview_cache_artifact_ref(live_session.get("preview_cache"))
        else (live_session.get("preview_cache") or {}),
        record.material_source,
    )
    spacer_thick_mm = (
        float(layout.spacer_thick_mm)
        if layout.spacer_thick_mm is not None
        else record.spacer_thick_mm
    )
    backing_recipe = [int(backing_index)] * record.layer_count
    backing_rgb = _resolve_backing_rgb(live_session, backing_index)

    try:
        raster = build_swatch_card_raster(
            selected,
            layout,
            backing_rgb=backing_rgb,
            backing_recipe=backing_recipe,
            layer_height_mm=record.layer_height_mm,
        )
    except SwatchCardCapacityError as exc:
        raise _http_error(422, exc.error_type, str(exc), recoverable=False) from exc
    except SwatchCardError as exc:
        raise _http_error(422, exc.error_type, str(exc), recoverable=True) from exc

    recipe_overrides = _normalized_recipe_overrides(live_session)
    lut_path = _worker_lut_path(live_session, record.material_source)
    started = time.perf_counter()
    temp_paths: list[str] = []
    threemf_path: str | None = None
    registered = False
    try:
        masks_path = _write_recipe_override_masks(
            recipe_overrides,
            height_px=int(raster.material_matrix.shape[0]),
            width_px=int(raster.material_matrix.shape[1]),
        )
        if masks_path is not None:
            temp_paths.append(masks_path)
        rgb_path = _write_temp_array(raster.rgb)
        temp_paths.append(rgb_path)
        mask_path = _write_temp_array(raster.mask_solid)
        temp_paths.append(mask_path)
        matrix_path = _write_temp_array(raster.material_matrix)
        temp_paths.append(matrix_path)
        image_path = _write_temp_card_png(raster.rgb, raster.mask_solid)
        temp_paths.append(image_path)

        log.info(
            "Swatch card generation started",
            extra={
                "event": "swatch_card_init",
                "snapshot_id": record.snapshot_id,
                "session_id": body.session_id,
                "entry_count": len(selected),
                "card_index": body.card_index,
            },
        )
        params = _card_worker_params(
            record=record,
            live_session=live_session,
            layout=layout,
            raster_width_mm=raster.width_mm,
            spacer_thick_mm=spacer_thick_mm,
            entry_count=len(selected),
            matched_rgb_path=rgb_path,
            mask_solid_path=mask_path,
            material_matrix_path=matrix_path,
            printer_id=printer_id,
            slicer=slicer,
            nozzle_size=nozzle_size,
            recipe_overrides=recipe_overrides,
            recipe_override_masks_path=masks_path,
            request=body,
        )
        result = await _submit_worker(pool, image_path, lut_path, params)
        raw_threemf_path = result.get("threemf_path")
        threemf_path = str(raw_threemf_path) if raw_threemf_path else None
        status_msg = str(result.get("status_msg") or "")
        if threemf_path is None or not os.path.exists(threemf_path):
            log.error(
                "Swatch card generation failed",
                extra={
                    "event": "swatch_card_failed",
                    "snapshot_id": record.snapshot_id,
                    "session_id": body.session_id,
                    "status_message": status_msg[:300],
                },
            )
            raise _http_error(
                503,
                "swatch-card-export-failed",
                "Swatch-card export failed. Retry, or inspect the server log.",
                recoverable=True,
            )
        file_name = f"swatch-card-CARD-{body.card_index:02d}.3mf"
        size_bytes = os.path.getsize(threemf_path)
        try:
            file_id = registry.register_path(
                str(uuid.uuid4()),
                threemf_path,
                filename=file_name,
                ttl_seconds=BATCH_DOWNLOAD_TTL_SECONDS,
                purpose="swatch_card",
            )
            registered = True
        except ROUTER_HANDLED_ERRORS as exc:
            raise to_http_exception(exc, "export") from exc
        warnings = read_wipe_tower_placement_warnings(threemf_path)
    except OSError as exc:
        raise _export_failed_error(exc) from exc
    finally:
        _remove_temp_paths(temp_paths)
        if threemf_path is not None and not registered and os.path.exists(threemf_path):
            _remove_temp_paths([threemf_path])

    download = _register_download(
        file_id=file_id,
        session_id=body.session_id,
        snapshot_id=record.snapshot_id,
        kind="card",
        file_name=file_name,
        ttl_seconds=BATCH_DOWNLOAD_TTL_SECONDS,
    )
    log.info(
        "Swatch card generation complete",
        extra={
            "event": "swatch_card_done",
            "snapshot_id": record.snapshot_id,
            "session_id": body.session_id,
            "entry_count": len(selected),
            "duration_ms": round((time.perf_counter() - started) * 1000, 3),
        },
    )
    return SwatchCardGenerateResponse(
        kind="card",
        artifact=SwatchCardArtifact(
            downloadToken=download.token,
            fileId=file_id,
            fileName=file_name,
            mimeType="model/3mf",
            sizeBytes=size_bytes,
            cardIndex=body.card_index,
            entryCount=len(selected),
            plateWidthMm=round(raster.width_mm, 6),
            plateHeightMm=round(raster.height_mm, 6),
            totalThicknessMm=raster.total_thickness_mm,
            expiresAt=_isoformat(download.expires_at),
            warnings=warnings[:16],
        ),
    )


def _resolve_backing_rgb(live_session: dict, backing_index: int) -> tuple[int, int, int]:
    cache_value = live_session.get("preview_cache")
    if is_preview_cache_artifact_ref(cache_value):
        cache_meta = get_preview_cache_metadata(cache_value)
    elif isinstance(cache_value, dict):
        cache_meta = cache_value
    else:
        cache_meta = {}
    color_conf = cache_meta.get("color_conf")
    if not isinstance(color_conf, dict):
        color_conf = {}
    raw_slots = cache_meta.get("slot_names") or color_conf.get("slots") or []
    slot_names = [str(item) for item in raw_slots if str(item).strip()]
    preview_colors = cache_meta.get("preview_colors")
    if preview_colors is None:
        preview_colors = color_conf.get("preview")
    colors = _resolve_slot_colors(slot_names, preview_colors)
    if backing_index in colors:
        return colors[backing_index]
    return (255, 255, 255)


def _write_temp_card_png(rgb: np.ndarray, mask_solid: np.ndarray) -> str:
    fd, path = tempfile.mkstemp(suffix=".png", dir=TEMP_DIR)
    with os.fdopen(fd, "wb") as handle:
        handle.write(_card_png_bytes(rgb, mask_solid))
    return path


def _bundle_file_name(body: SwatchCardGenerateRequest) -> str:
    """Derive a contract-safe ``.zip`` name from the optional bundle title."""

    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", body.bundle_title or "").strip(".-_")
    if not stem:
        stem = "swatch-cards-bundle"
    return f"{stem[:80]}-{secrets.token_hex(4)}.zip"


def _generate_bundle(
    *,
    body: SwatchCardGenerateRequest,
    record: _SnapshotRecord,
    registry: FileRegistry,
) -> SwatchCardGenerateResponse:
    tokens = list(body.card_download_tokens or [])
    resolved: list[tuple[_DownloadRecord, str]] = []
    for token in tokens:
        download = _resolve_download(token, body.session_id)
        if download.kind != "card" or download.snapshot_id != body.snapshot_id:
            raise _http_error(
                422,
                "rpc-payload-invalid",
                "cardDownloadTokens must reference single-card artifacts of "
                "the same snapshot.",
                recoverable=False,
            )
        resolved_file = registry.resolve(download.file_id)
        if resolved_file is None:
            raise _http_error(
                409,
                "swatch-card-download-expired",
                "One of the swatch cards in this bundle has expired; generate it again.",
                recoverable=True,
            )
        resolved.append((download, resolved_file[0]))

    bundle_path: str | None = None
    registered = False
    try:
        fd, bundle_path = tempfile.mkstemp(suffix=".zip", dir=TEMP_DIR)
        os.close(fd)
        with zipfile.ZipFile(
            bundle_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            used_arcnames: set[str] = set()
            for download, source_path in resolved:
                arcname = download.file_name
                if arcname in used_arcnames:
                    stem, extension = os.path.splitext(arcname)
                    counter = 2
                    while f"{stem}-{counter}{extension}" in used_arcnames:
                        counter += 1
                    arcname = f"{stem}-{counter}{extension}"
                used_arcnames.add(arcname)
                archive.write(source_path, arcname=arcname)
        file_name = _bundle_file_name(body)
        size_bytes = os.path.getsize(bundle_path)
        try:
            file_id = registry.register_path(
                str(uuid.uuid4()),
                bundle_path,
                filename=file_name,
                ttl_seconds=BATCH_DOWNLOAD_TTL_SECONDS,
                purpose="swatch_card_bundle",
            )
            registered = True
        except ROUTER_HANDLED_ERRORS as exc:
            raise to_http_exception(exc, "export") from exc
    except OSError as exc:
        raise _export_failed_error(exc) from exc
    finally:
        if bundle_path is not None and not registered:
            try:
                os.unlink(bundle_path)
            except OSError:
                pass

    download = _register_download(
        file_id=file_id,
        session_id=body.session_id,
        snapshot_id=record.snapshot_id,
        kind="bundle",
        file_name=file_name,
        ttl_seconds=BATCH_DOWNLOAD_TTL_SECONDS,
    )
    log.info(
        "Swatch card bundle generated",
        extra={
            "event": "swatch_card_bundle_done",
            "snapshot_id": record.snapshot_id,
            "session_id": body.session_id,
            "card_count": len(resolved),
        },
    )
    return SwatchCardGenerateResponse(
        kind="bundle",
        artifact=SwatchCardArtifact(
            downloadToken=download.token,
            fileId=file_id,
            fileName=file_name,
            mimeType="application/zip",
            sizeBytes=size_bytes,
            entryCount=max(1, len(resolved)),
            expiresAt=_isoformat(download.expires_at),
            warnings=[],
        ),
    )
