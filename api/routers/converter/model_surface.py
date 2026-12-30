from __future__ import annotations

from collections import OrderedDict
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import tempfile
from threading import Event, Lock, Semaphore
import time
import uuid

import anyio
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from api.dependencies import get_file_registry
from api.file_registry import FileRegistry
from api.routers.converter.common import public_model_surface_error_detail
from api.schemas.model_surface import (
    ModelSurfaceCandidatesRequest,
    ModelSurfaceCandidatesResponse,
    ModelSurfaceSelectRequest,
    ModelSurfaceSelectResponse,
    ModelSurfaceUploadResponse,
)
from api.structured_logging import get_logger
from config import TEMP_DIR
from core.model_surface.artwork import render_surface_artwork
from core.model_surface.cleanup import _mesh_geometry_fingerprint
from core.model_surface.footprint import build_surface_footprint, grouped_surface_candidate
from core.model_surface.loader import load_model_surface_mesh
from core.model_surface.selection import (
    MIN_SELECTABLE_SURFACE_AREA_MM2,
    face_index_from_surface_candidate_id,
    list_planar_surface_candidates,
    select_planar_component,
)
from core.model_surface.serialization import (
    surface_placement_from_payload,
)
from core.model_surface.types import (
    DEFAULT_SURFACE_ANGLE_TOLERANCE_DEG,
    DEFAULT_SURFACE_PLANE_TOLERANCE_MM,
    LoadedSurfaceMesh,
    ModelSurfaceError,
    SurfaceCandidate,
    SurfaceFootprint,
    SurfaceSelection,
    SurfaceSelectionOptions,
)
from core.model_surface.validation import (
    MODEL_SURFACE_AREA_TOO_SMALL,
    MODEL_SURFACE_INVALID_FACE_INDEX,
    MODEL_SURFACE_INVALID_FILE,
    MODEL_SURFACE_NO_PLANAR_REGION,
    MODEL_SURFACE_SELECTION_TOO_COMPLEX,
    validate_model_surface_mesh_for_boolean,
)

router = APIRouter(prefix="/model-surface")
log = get_logger(__name__)
_SUPPORTED_MODEL_EXTENSIONS = {".stl", ".obj"}
_MODEL_SURFACE_FILE_TTL_SECONDS = 3600
_MODEL_SURFACE_UPLOAD_LIMIT_BYTES = 256 * 1024 * 1024
_MODEL_SURFACE_UPLOAD_CHUNK_BYTES = 1024 * 1024
_MODEL_SURFACE_SOURCE_PURPOSE = "model_surface_source"

_SURFACE_CANDIDATE_CACHE_LIMIT = 128
_SURFACE_CANDIDATE_CACHE_MAX_BYTES = 32 * 1024 * 1024
_SURFACE_SELECTION_CACHE_LIMIT = 256
_SURFACE_SELECTION_CACHE_MAX_BYTES = 16 * 1024 * 1024
_MAX_CONCURRENT_SURFACE_ANALYSES = 4

_SURFACE_CANDIDATE_CACHE_LOCK = Lock()
_SURFACE_ANALYSIS_SEMAPHORE = Semaphore(_MAX_CONCURRENT_SURFACE_ANALYSES)

# Key -> (model_path, candidates, expires_at, approx_bytes)
_SURFACE_CANDIDATE_CACHE: OrderedDict[
    tuple[str, float, float],
    tuple[str, tuple[SurfaceCandidate, ...], float, int],
] = OrderedDict()
_SURFACE_CANDIDATE_CACHE_BYTES = 0

# Key -> (model_path, footprint, expires_at, approx_bytes)
_SURFACE_SELECTION_CACHE: OrderedDict[
    tuple[str, tuple[int, ...]],
    tuple[str, SurfaceFootprint, float, int],
] = OrderedDict()
_SURFACE_SELECTION_CACHE_BYTES = 0

# In-flight singleflight deduplication: cache_key -> (event, result_box)
_INFLIGHT_CANDIDATE_COMPUTATIONS: dict[
    tuple[str, float, float],
    tuple[Event, dict[str, object]],
] = {}
_INFLIGHT_FACE_SELECTIONS: dict[
    tuple[str, str, int, float, float, bool],
    tuple[Event, dict[str, object]],
] = {}


def _source_unavailable_error() -> HTTPException:
    return HTTPException(
        409,
        detail={
            "code": "model_surface_source_unavailable",
            "message": "Upload the surface model again and select a surface.",
            "stage": "model_surface",
            "recoverable": True,
        },
    )


def _resolve_model_surface_source(
    registry: FileRegistry,
    model_file_id: str,
) -> tuple[str, str]:
    """Resolve a registered model-surface source and enforce its purpose contract."""

    resolved = registry.resolve(model_file_id)
    if resolved is None:
        raise _source_unavailable_error()
    entry = registry.get_entry(model_file_id)
    if entry is None or entry.get("purpose") != _MODEL_SURFACE_SOURCE_PURPOSE:
        raise _source_unavailable_error()
    return resolved


def _candidate_cache_key(
    model_file_id: str,
    angle_tolerance_deg: float = DEFAULT_SURFACE_ANGLE_TOLERANCE_DEG,
    plane_tolerance_mm: float = DEFAULT_SURFACE_PLANE_TOLERANCE_MM,
) -> tuple[str, float, float]:
    options = SurfaceSelectionOptions(
        angle_tolerance_deg=angle_tolerance_deg,
        plane_tolerance_mm=plane_tolerance_mm,
    ).clamped()
    return (
        model_file_id,
        options.angle_tolerance_deg,
        options.plane_tolerance_mm,
    )


def _estimate_footprint_bytes(footprint: SurfaceFootprint) -> int:
    return 1024 + len(footprint.face_indices) * 40 + sum(
        len(part.holes) * 64 + (len(part.outer) + sum(map(len, part.holes))) * 120
        for part in footprint.islands
    )


def _estimate_candidates_bytes(candidates: tuple[SurfaceCandidate, ...]) -> int:
    total = 512
    for candidate in candidates:
        total += 512 + len(candidate.face_indices) * 40
        if isinstance(candidate.footprint, SurfaceFootprint):
            total += _estimate_footprint_bytes(candidate.footprint)
    return total


def _evict_expired_caches_locked(now: float) -> None:
    global _SURFACE_CANDIDATE_CACHE_BYTES, _SURFACE_SELECTION_CACHE_BYTES
    expired_candidates = [
        key
        for key, entry in _SURFACE_CANDIDATE_CACHE.items()
        if now >= entry[2]
    ]
    for key in expired_candidates:
        removed = _SURFACE_CANDIDATE_CACHE.pop(key, None)
        if removed is not None:
            _SURFACE_CANDIDATE_CACHE_BYTES = max(
                0, _SURFACE_CANDIDATE_CACHE_BYTES - removed[3]
            )

    expired_selections = [
        key
        for key, entry in _SURFACE_SELECTION_CACHE.items()
        if now >= entry[2]
    ]
    for key in expired_selections:
        removed = _SURFACE_SELECTION_CACHE.pop(key, None)
        if removed is not None:
            _SURFACE_SELECTION_CACHE_BYTES = max(
                0, _SURFACE_SELECTION_CACHE_BYTES - removed[3]
            )


@router.post("/upload", response_model=ModelSurfaceUploadResponse)
async def upload_model_surface(
    model: UploadFile = File(...),
    registry: FileRegistry = Depends(get_file_registry),
) -> ModelSurfaceUploadResponse:
    """Upload an STL/OBJ model for surface-overlay selection.

    上传用于覆面选区的 STL/OBJ 模型。
    """

    suffix = Path(model.filename or "").suffix.lower()
    if suffix not in _SUPPORTED_MODEL_EXTENSIONS:
        raise HTTPException(
            status_code=422,
            detail="Only STL and OBJ model files are supported.",
        )

    fd, temp_path = tempfile.mkstemp(suffix=suffix, dir=TEMP_DIR)
    os.close(fd)
    registered = False
    try:
        total_bytes = 0
        with open(temp_path, "wb") as handle:
            while True:
                chunk = await model.read(_MODEL_SURFACE_UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > _MODEL_SURFACE_UPLOAD_LIMIT_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="Model file exceeds the 256 MB upload limit.",
                    )
                handle.write(chunk)
        loaded, surface_candidates = await anyio.to_thread.run_sync(
            _analyze_uploaded_model_surface,
            temp_path,
        )
        file_id = registry.register_path(
            session_id=f"model-surface-{uuid.uuid4()}",
            path=temp_path,
            filename=model.filename or f"model{suffix}",
            ttl_seconds=_MODEL_SURFACE_FILE_TTL_SECONDS,
            is_public=False,
            purpose=_MODEL_SURFACE_SOURCE_PURPOSE,
        )
        _cache_surface_candidates(file_id, temp_path, surface_candidates)
        registered = True
    except ModelSurfaceError as exc:
        detail = public_model_surface_error_detail(exc)
        if detail is None:
            detail = public_model_surface_error_detail(MODEL_SURFACE_INVALID_FILE)
        raise HTTPException(
            status_code=422,
            detail=detail,
        ) from exc
    finally:
        if not registered:
            Path(temp_path).unlink(missing_ok=True)

    warnings = [loaded.summary.unit_warning] if loaded.summary.unit_warning else []
    log.info(
        "Model surface source uploaded",
        extra={
            "event": "model_surface_upload_done",
            "model_file_id": file_id,
            "upload_filename": model.filename or "",
            "vertex_count": loaded.summary.vertex_count,
            "face_count": loaded.summary.face_count,
            "surface_candidate_count": len(surface_candidates),
            "warning_count": len(warnings),
        },
    )
    return ModelSurfaceUploadResponse(
        status="ok",
        model_file_id=file_id,
        summary=loaded.summary.to_public_dict(),
        surface_candidates=[
            _surface_candidate_to_public_dict(candidate)
            for candidate in surface_candidates
        ],
        warnings=warnings,
    )


def _analyze_uploaded_model_surface(
    temp_path: str,
    *,
    angle_tolerance_deg: float = DEFAULT_SURFACE_ANGLE_TOLERANCE_DEG,
    plane_tolerance_mm: float = DEFAULT_SURFACE_PLANE_TOLERANCE_MM,
) -> tuple[LoadedSurfaceMesh, tuple[SurfaceCandidate, ...]]:
    options = SurfaceSelectionOptions(
        angle_tolerance_deg=angle_tolerance_deg,
        plane_tolerance_mm=plane_tolerance_mm,
    ).clamped()
    with _SURFACE_ANALYSIS_SEMAPHORE:
        loaded = load_model_surface_mesh(temp_path)
        fingerprint = _mesh_geometry_fingerprint(loaded.mesh)
        validate_model_surface_mesh_for_boolean(
            loaded.mesh,
            _fingerprint=fingerprint,
        )
        candidates = list_planar_surface_candidates(
            loaded.mesh,
            angle_tolerance_deg=options.angle_tolerance_deg,
            plane_tolerance_mm=options.plane_tolerance_mm,
            cleaned_to_original_face_map=loaded.cleaned_to_original_face_map,
            _fingerprint=fingerprint,
        )
    return loaded, candidates


def _compute_or_get_surface_candidates(
    *,
    model_file_id: str,
    model_path: str,
    angle_tolerance_deg: float,
    plane_tolerance_mm: float,
) -> tuple[SurfaceCandidate, ...]:
    """Return cached candidates or compute once per in-flight key (singleflight)."""

    options = SurfaceSelectionOptions(
        angle_tolerance_deg=angle_tolerance_deg,
        plane_tolerance_mm=plane_tolerance_mm,
    ).clamped()
    cache_key = _candidate_cache_key(
        model_file_id,
        angle_tolerance_deg=options.angle_tolerance_deg,
        plane_tolerance_mm=options.plane_tolerance_mm,
    )

    is_owner = False
    now = time.monotonic()
    with _SURFACE_CANDIDATE_CACHE_LOCK:
        _evict_expired_caches_locked(now)
        cached = _SURFACE_CANDIDATE_CACHE.get(cache_key)
        if cached is not None and cached[0] == str(model_path):
            _SURFACE_CANDIDATE_CACHE.move_to_end(cache_key)
            return cached[1]
        existing = _INFLIGHT_CANDIDATE_COMPUTATIONS.get(cache_key)
        if existing is None:
            event = Event()
            result_box: dict[str, object] = {}
            _INFLIGHT_CANDIDATE_COMPUTATIONS[cache_key] = (event, result_box)
            is_owner = True
        else:
            event, result_box = existing

    if not is_owner:
        event.wait()
        error = result_box.get("error")
        if isinstance(error, BaseException):
            raise error
        result = result_box.get("candidates")
        if isinstance(result, tuple):
            return result
        raise ModelSurfaceError("Could not analyze model surfaces.")

    try:
        _loaded, surface_candidates = _analyze_uploaded_model_surface(
            model_path,
            angle_tolerance_deg=options.angle_tolerance_deg,
            plane_tolerance_mm=options.plane_tolerance_mm,
        )
        _cache_surface_candidates(
            model_file_id,
            model_path,
            surface_candidates,
            angle_tolerance_deg=options.angle_tolerance_deg,
            plane_tolerance_mm=options.plane_tolerance_mm,
        )
        result_box["candidates"] = surface_candidates
        return surface_candidates
    except BaseException as exc:
        result_box["error"] = exc
        raise
    finally:
        with _SURFACE_CANDIDATE_CACHE_LOCK:
            _INFLIGHT_CANDIDATE_COMPUTATIONS.pop(cache_key, None)
        event.set()


def _compute_direct_face_selection(
    *,
    model_file_id: str,
    model_path: str,
    raw_face_index: int,
    angle_tolerance_deg: float,
    plane_tolerance_mm: float,
    include_same_plane_disconnected: bool = False,
) -> tuple[SurfaceSelection, SurfaceFootprint]:
    """Coalesce concurrent direct face_index /select calls via singleflight."""

    options = SurfaceSelectionOptions(
        angle_tolerance_deg=angle_tolerance_deg,
        plane_tolerance_mm=plane_tolerance_mm,
    ).clamped()
    inflight_key = (
        model_file_id,
        str(model_path),
        int(raw_face_index),
        options.angle_tolerance_deg,
        options.plane_tolerance_mm,
        include_same_plane_disconnected,
    )

    is_owner = False
    with _SURFACE_CANDIDATE_CACHE_LOCK:
        existing = _INFLIGHT_FACE_SELECTIONS.get(inflight_key)
        if existing is None:
            event = Event()
            result_box: dict[str, object] = {}
            _INFLIGHT_FACE_SELECTIONS[inflight_key] = (event, result_box)
            is_owner = True
        else:
            event, result_box = existing

    if not is_owner:
        event.wait()
        error = result_box.get("error")
        if isinstance(error, BaseException):
            raise error
        selection = result_box.get("selection")
        footprint = result_box.get("footprint")
        if isinstance(selection, SurfaceSelection) and isinstance(
            footprint, SurfaceFootprint
        ):
            return selection, footprint
        raise ModelSurfaceError("Select a valid model surface.")

    try:
        with _SURFACE_ANALYSIS_SEMAPHORE:
            loaded = load_model_surface_mesh(model_path)
            validate_model_surface_mesh_for_boolean(loaded.mesh)
            try:
                mapped_face_index = loaded.map_original_face_index(int(raw_face_index))
            except IndexError as exc:
                raise ModelSurfaceError(MODEL_SURFACE_INVALID_FACE_INDEX) from exc
            if mapped_face_index is None:
                raise ModelSurfaceError(MODEL_SURFACE_NO_PLANAR_REGION)
            selection = select_planar_component(
                loaded.mesh,
                mapped_face_index,
                angle_tolerance_deg=options.angle_tolerance_deg,
                plane_tolerance_mm=options.plane_tolerance_mm,
                include_same_plane_disconnected=include_same_plane_disconnected,
                min_area_mm2=MIN_SELECTABLE_SURFACE_AREA_MM2,
            )
            footprint = build_surface_footprint(loaded.mesh, selection.face_indices)
            if footprint.area_mm2 < MIN_SELECTABLE_SURFACE_AREA_MM2:
                raise ModelSurfaceError(MODEL_SURFACE_AREA_TOO_SMALL)
            if footprint.area_mm2 < selection.area_mm2 - 1e-3 or any(
                abs(a - b) > 1e-3
                for a, b in zip(footprint.frame.origin, selection.plane_origin)
            ):
                selection = replace(
                    selection,
                    area_mm2=footprint.area_mm2,
                    plane_origin=footprint.frame.origin,
                )
        result_box["selection"] = selection
        result_box["footprint"] = footprint
        return selection, footprint
    except BaseException as exc:
        result_box["error"] = exc
        raise
    finally:
        with _SURFACE_CANDIDATE_CACHE_LOCK:
            _INFLIGHT_FACE_SELECTIONS.pop(inflight_key, None)
        event.set()


@router.post("/candidates", response_model=ModelSurfaceCandidatesResponse)
async def recompute_model_surface_candidates(
    request: ModelSurfaceCandidatesRequest,
    registry: FileRegistry = Depends(get_file_registry),
) -> ModelSurfaceCandidatesResponse:
    """Recompute selectable planar/micro-curved candidates with custom tolerances.

    按用户自定义角度与平整度容差重新计算可选覆面候选区域。
    """

    model_path, _filename = _resolve_model_surface_source(
        registry, request.model_file_id
    )
    options = SurfaceSelectionOptions(
        angle_tolerance_deg=request.angle_tolerance_deg,
        plane_tolerance_mm=request.plane_tolerance_mm,
    ).clamped()

    try:
        surface_candidates = await anyio.to_thread.run_sync(
            lambda: _compute_or_get_surface_candidates(
                model_file_id=request.model_file_id,
                model_path=model_path,
                angle_tolerance_deg=options.angle_tolerance_deg,
                plane_tolerance_mm=options.plane_tolerance_mm,
            )
        )
    except ModelSurfaceError as exc:
        raise HTTPException(
            422,
            detail=public_model_surface_error_detail(exc) or {
                "code": "model_surface_selection_invalid",
                "message": "Could not analyze model surfaces.",
                "recoverable": True,
            },
        ) from exc

    return ModelSurfaceCandidatesResponse(
        status="ok",
        model_file_id=request.model_file_id,
        angle_tolerance_deg=options.angle_tolerance_deg,
        plane_tolerance_mm=options.plane_tolerance_mm,
        surface_candidates=[
            _surface_candidate_to_public_dict(candidate)
            for candidate in surface_candidates
        ],
    )


@router.post("/select", response_model=ModelSurfaceSelectResponse)
def select_model_surface(
    request: ModelSurfaceSelectRequest,
    registry: FileRegistry = Depends(get_file_registry),
) -> ModelSurfaceSelectResponse:
    """Select a connected planar face area on an uploaded model.

    在已上传模型上选择连通平面区域。
    """

    model_path, _filename = _resolve_model_surface_source(
        registry, request.model_file_id
    )
    options = SurfaceSelectionOptions(
        angle_tolerance_deg=request.angle_tolerance_deg,
        plane_tolerance_mm=request.plane_tolerance_mm,
        include_same_plane_disconnected=request.include_same_plane_disconnected,
    ).clamped()

    try:
        candidate = None
        if request.hit.candidate_id:
            face_index_from_surface_candidate_id(request.hit.candidate_id)
            candidates = _compute_or_get_surface_candidates(
                model_file_id=request.model_file_id,
                model_path=model_path,
                angle_tolerance_deg=options.angle_tolerance_deg,
                plane_tolerance_mm=options.plane_tolerance_mm,
            )
            candidate = next(
                (item for item in candidates if item.id == request.hit.candidate_id),
                None,
            )
            if candidate is None and request.hit.face_index is None:
                raise ModelSurfaceError("Selected surface candidate is unavailable.")
        if candidate is not None and not options.include_same_plane_disconnected:
            candidate = grouped_surface_candidate(candidate, candidates)
            selection = _selection_from_candidate(candidate)
            footprint = candidate.footprint
        else:
            raw_face_index = candidate.face_index if candidate else request.hit.face_index
            if raw_face_index is None:
                raise ModelSurfaceError("A face_index is required for model-surface selection.")
            selection, footprint = _compute_direct_face_selection(
                model_file_id=request.model_file_id,
                model_path=model_path,
                raw_face_index=int(raw_face_index),
                angle_tolerance_deg=options.angle_tolerance_deg,
                plane_tolerance_mm=options.plane_tolerance_mm,
                include_same_plane_disconnected=options.include_same_plane_disconnected,
            )
        selection = replace(
            selection,
            seed_mode="candidate" if candidate else "face",
            seed_face_index=candidate.face_index if candidate else request.hit.face_index,
            candidate_id=candidate.id if candidate else None,
            include_same_plane_disconnected=options.include_same_plane_disconnected,
            angle_tolerance_deg=options.angle_tolerance_deg,
            plane_tolerance_mm=options.plane_tolerance_mm,
        )

        _cache_surface_selection(
            model_file_id=request.model_file_id,
            model_path=model_path,
            face_indices=selection.face_indices,
            footprint=footprint,
        )
    except ModelSurfaceError as exc:
        raise HTTPException(
            422,
            detail=public_model_surface_error_detail(exc) or {
                "code": "model_surface_selection_invalid",
                "message": "Select a valid model surface.",
                "recoverable": True,
            },
        ) from exc

    selection_id = str(uuid.uuid4())
    log.info(
        "Model surface selected",
        extra={
            "event": "model_surface_select_done",
            "model_file_id": request.model_file_id,
            "selection_id": selection_id,
            "face_count": selection.face_count,
            "area_mm2": round(float(selection.area_mm2), 6),
            "footprint_hole_count": footprint.hole_count,
        },
    )
    return ModelSurfaceSelectResponse(
        status="ok",
        selection_id=selection_id,
        selection=asdict(selection),
        footprint=asdict(footprint),
        warnings=[],
    )


def _surface_candidate_to_public_dict(candidate: SurfaceCandidate) -> dict:
    fp = candidate.footprint
    footprint_payload: dict | None = None
    if isinstance(fp, SurfaceFootprint):
        footprint_payload = {
            "frame": {
                "origin": fp.frame.origin,
                "normal": fp.frame.normal,
                "u_axis": fp.frame.u_axis,
                "v_axis": fp.frame.v_axis,
            },
            "outer": fp.outer,
            "holes": fp.holes,
            "extra_islands": [{"outer": part.outer, "holes": part.holes} for part in fp.extra_islands],
            "bounds_min": fp.bounds_min,
            "bounds_max": fp.bounds_max,
            "bounds_width_mm": fp.bounds_width_mm,
            "bounds_height_mm": fp.bounds_height_mm,
            "area_mm2": fp.area_mm2,
            "hole_count": fp.hole_count,
        }
    return {
        "id": candidate.id,
        "face_index": candidate.face_index,
        "normal": candidate.normal,
        "plane_origin": candidate.plane_origin,
        "area_mm2": candidate.area_mm2,
        "face_count": candidate.face_count,
        "footprint": footprint_payload,
    }


def _cache_surface_candidates(
    model_file_id: str,
    model_path: str,
    candidates: tuple[SurfaceCandidate, ...],
    *,
    angle_tolerance_deg: float = DEFAULT_SURFACE_ANGLE_TOLERANCE_DEG,
    plane_tolerance_mm: float = DEFAULT_SURFACE_PLANE_TOLERANCE_MM,
) -> bool:
    global _SURFACE_CANDIDATE_CACHE_BYTES
    cache_key = _candidate_cache_key(
        model_file_id,
        angle_tolerance_deg=angle_tolerance_deg,
        plane_tolerance_mm=plane_tolerance_mm,
    )
    now = time.monotonic()
    expires_at = now + _MODEL_SURFACE_FILE_TTL_SECONDS
    entry_bytes = _estimate_candidates_bytes(candidates)
    with _SURFACE_CANDIDATE_CACHE_LOCK:
        _evict_expired_caches_locked(now)
        previous = _SURFACE_CANDIDATE_CACHE.pop(cache_key, None)
        if previous is not None:
            _SURFACE_CANDIDATE_CACHE_BYTES = max(
                0, _SURFACE_CANDIDATE_CACHE_BYTES - previous[3]
            )
        if entry_bytes > _SURFACE_CANDIDATE_CACHE_MAX_BYTES:
            return False
        _SURFACE_CANDIDATE_CACHE[cache_key] = (
            str(model_path),
            candidates,
            expires_at,
            entry_bytes,
        )
        _SURFACE_CANDIDATE_CACHE_BYTES += entry_bytes
        while (
            len(_SURFACE_CANDIDATE_CACHE) > _SURFACE_CANDIDATE_CACHE_LIMIT
            or _SURFACE_CANDIDATE_CACHE_BYTES > _SURFACE_CANDIDATE_CACHE_MAX_BYTES
        ):
            _oldest_key, oldest_entry = _SURFACE_CANDIDATE_CACHE.popitem(last=False)
            _SURFACE_CANDIDATE_CACHE_BYTES = max(
                0, _SURFACE_CANDIDATE_CACHE_BYTES - oldest_entry[3]
            )
    return True


def _cache_surface_selection(
    *,
    model_file_id: str,
    model_path: str,
    face_indices: tuple[int, ...],
    footprint: SurfaceFootprint,
) -> None:
    global _SURFACE_SELECTION_CACHE_BYTES
    cache_key = (model_file_id, face_indices)
    now = time.monotonic()
    expires_at = now + _MODEL_SURFACE_FILE_TTL_SECONDS
    entry_bytes = _estimate_footprint_bytes(footprint)
    with _SURFACE_CANDIDATE_CACHE_LOCK:
        _evict_expired_caches_locked(now)
        previous = _SURFACE_SELECTION_CACHE.pop(cache_key, None)
        if previous is not None:
            _SURFACE_SELECTION_CACHE_BYTES = max(
                0, _SURFACE_SELECTION_CACHE_BYTES - previous[3]
            )
        if entry_bytes > _SURFACE_SELECTION_CACHE_MAX_BYTES:
            raise ModelSurfaceError(
                f"{MODEL_SURFACE_SELECTION_TOO_COMPLEX}: "
                f"entry_bytes={entry_bytes}, budget={_SURFACE_SELECTION_CACHE_MAX_BYTES}"
            )
        _SURFACE_SELECTION_CACHE[cache_key] = (
            str(model_path),
            footprint,
            expires_at,
            entry_bytes,
        )
        _SURFACE_SELECTION_CACHE_BYTES += entry_bytes
        while (
            len(_SURFACE_SELECTION_CACHE) > _SURFACE_SELECTION_CACHE_LIMIT
            or _SURFACE_SELECTION_CACHE_BYTES > _SURFACE_SELECTION_CACHE_MAX_BYTES
        ):
            _oldest_key, oldest_entry = _SURFACE_SELECTION_CACHE.popitem(last=False)
            _SURFACE_SELECTION_CACHE_BYTES = max(
                0, _SURFACE_SELECTION_CACHE_BYTES - oldest_entry[3]
            )


def _get_cached_surface_candidates(
    model_file_id: str,
    model_path: str,
    *,
    angle_tolerance_deg: float = DEFAULT_SURFACE_ANGLE_TOLERANCE_DEG,
    plane_tolerance_mm: float = DEFAULT_SURFACE_PLANE_TOLERANCE_MM,
) -> tuple[SurfaceCandidate, ...] | None:
    cache_key = _candidate_cache_key(
        model_file_id,
        angle_tolerance_deg=angle_tolerance_deg,
        plane_tolerance_mm=plane_tolerance_mm,
    )
    now = time.monotonic()
    with _SURFACE_CANDIDATE_CACHE_LOCK:
        _evict_expired_caches_locked(now)
        cached = _SURFACE_CANDIDATE_CACHE.get(cache_key)
        if cached is not None:
            _SURFACE_CANDIDATE_CACHE.move_to_end(cache_key)
    if cached is None:
        return None
    cached_path, candidates, _expires_at, _size = cached
    if cached_path != str(model_path):
        return None
    return candidates


def _selection_from_candidate(candidate: SurfaceCandidate) -> SurfaceSelection:
    return SurfaceSelection(
        face_indices=candidate.face_indices,
        normal=candidate.normal,
        plane_origin=candidate.plane_origin,
        area_mm2=candidate.area_mm2,
        face_count=candidate.face_count,
    )


def resolve_surface_preview_config(
    *,
    registry: FileRegistry,
    model_file_id: str | None,
    selection_json: str | None,
    footprint_json: str | None,
    placement_json: str | None,
    source_path: str,
    transform_json: str | None = None,
) -> dict | None:
    """Resolve and render optional model-surface preview config.

    解析并渲染可选的模型覆面预览配置。
    """

    required_supplied = [model_file_id, selection_json, footprint_json, placement_json]
    supplied = [*required_supplied, transform_json]
    if not any(supplied):
        return None
    if not all(required_supplied):
        raise HTTPException(
            status_code=422,
            detail="Model surface preview requires model, selection, footprint, and placement.",
        )

    assert model_file_id is not None
    model_path, _filename = _resolve_model_surface_source(registry, model_file_id)

    try:
        selection_payload = _loads_object(selection_json)
        _loads_object(footprint_json)
        placement_payload = _loads_object(placement_json)
        transform_payload = (
            _surface_model_transform_from_payload(_loads_object(transform_json))
            if transform_json
            else _default_surface_model_transform()
        )
        footprint = _canonical_surface_footprint(
            model_file_id=model_file_id,
            model_path=model_path,
            selection_payload=selection_payload,
        )
        placement = surface_placement_from_payload(placement_payload)
        rendered = render_surface_artwork(
            source_path=source_path,
            footprint=footprint,
            placement=placement,
            output_dir=TEMP_DIR,
        )
    except (json.JSONDecodeError, KeyError, TypeError, ValueError, ModelSurfaceError) as exc:
        raise HTTPException(
            status_code=422,
            detail=public_model_surface_error_detail(exc)
            or {"code": "model_surface_selection_invalid", "message": "Select a valid model surface.", "recoverable": True},
        ) from exc

    placement_public = asdict(placement)
    placement_public["mode"] = placement.mode.value
    return {
        "surface_model_file_id": model_file_id,
        "surface_model_path": model_path,
        "surface_selection": selection_payload,
        "surface_footprint": asdict(footprint),
        "surface_placement": placement_public,
        "surface_model_transform": transform_payload,
        "surface_artwork_path": str(rendered.output_path),
        "target_width_mm": rendered.target_width_mm,
        "target_height_mm": rendered.target_height_mm,
    }


def _canonical_surface_footprint(
    *,
    model_file_id: str,
    model_path: str,
    selection_payload: dict,
) -> SurfaceFootprint:
    raw_face_indices = selection_payload.get("face_indices")
    if not isinstance(raw_face_indices, list | tuple) or not raw_face_indices:
        raise ModelSurfaceError("Surface selection must contain face_indices.")
    if any(
        not isinstance(index, int) or isinstance(index, bool)
        for index in raw_face_indices
    ):
        raise ModelSurfaceError("Surface selection face_indices must be integers.")
    face_indices = tuple(raw_face_indices)
    if any(index < 0 for index in face_indices):
        raise ModelSurfaceError("Surface selection face_indices must be non-negative.")

    now = time.monotonic()
    with _SURFACE_CANDIDATE_CACHE_LOCK:
        _evict_expired_caches_locked(now)
        cached = _SURFACE_SELECTION_CACHE.get((model_file_id, face_indices))
        if cached is not None:
            _SURFACE_SELECTION_CACHE.move_to_end((model_file_id, face_indices))
    if cached is None or cached[0] != str(model_path):
        raise ModelSurfaceError(
            "Surface selection does not belong to the uploaded model or has expired."
        )
    return cached[1]


def _loads_object(raw: str | None) -> dict:
    if raw is None:
        raise ValueError("missing JSON payload")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    return payload


def _default_surface_model_transform() -> dict:
    return {"rotation_deg": {"x": 0.0, "y": 0.0, "z": 0.0}}


def _surface_model_transform_from_payload(payload: dict) -> dict:
    rotation = payload.get("rotation_deg", {})
    if not isinstance(rotation, dict):
        raise ValueError("rotation_deg must be a JSON object")
    normalized: dict[str, float] = {}
    for axis in ("x", "y", "z"):
        raw_value = rotation.get(axis, 0.0)
        try:
            normalized[axis] = float(raw_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"rotation_deg.{axis} must be a number") from exc
    return {"rotation_deg": normalized}
