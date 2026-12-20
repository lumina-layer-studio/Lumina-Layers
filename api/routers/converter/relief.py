"""Read-only material layers for the current committed preview."""

from copy import deepcopy
from typing import Annotated

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query, Response

from api.dependencies import get_session_store
from api.editor_commit import get_editor_content_revision
from api.errors import to_http_exception
from api.preview_cache_artifacts import hydrate_preview_cache, is_preview_cache_artifact_ref
from api.replacement_history import replacement_history_lock
from api.session_store import SessionStore
from api.schemas.converter import ConvertGenerateRequest, OutlineFrameRequest
from core.errors import CoreValidationError
from core.relief_preview_layers import build_relief_wall_layers

router = APIRouter()
_ARRAYS = {"material_matrix", "mask_solid", "matched_rgb"}
_METADATA = {"layer_height_mm", "slot_names", "preview_colors", "color_conf", "lut_metadata", "backing_color_id", "material_source"}


@router.get("/relief-sidewall-layers/{session_id}")
def get_relief_sidewall_layers(
    session_id: str, editor_content_revision: Annotated[int, Query(ge=0)], response: Response,
    backing_slot: Annotated[int | None, Query(ge=0)] = None,
    store: SessionStore = Depends(get_session_store),
) -> dict:
    def current_session() -> dict:
        session = store.get(session_id)
        if session is None:
            raise HTTPException(404, "Preview session not found.")
        if get_editor_content_revision(session) != editor_content_revision:
            raise HTTPException(422, "The material recipes changed. Request the current editor revision.")
        return session

    # Sync FastAPI endpoints run off the event loop. Snapshot just these fields
    # under the same lock as colour replacement, then release it before encoding.
    with replacement_history_lock(session_id):
        session = current_session()
        cache = session.get("preview_cache")
        if not isinstance(cache, dict):
            raise HTTPException(422, "Run preview to load material recipes.")
        artifact = is_preview_cache_artifact_ref(cache)
        if not artifact:
            cache = deepcopy({key: cache[key] for key in _ARRAYS | _METADATA if key in cache})
        backing = session.get("material_backing_material_index")
        layer_height = session.get("material_layer_height_mm")
        if layer_height is None:
            layer_height = session.get("layer_height_mm")
    try:
        if artifact:
            cache = hydrate_preview_cache(cache, fields=_ARRAYS, mmap_mode="r")
        # Static archive previews also accept a live backing selection at generation time.
        if backing_slot is not None and cache.get("material_source") == "material_archive":
            backing = backing_slot
        layers = build_relief_wall_layers(cache, session_layer_height=layer_height, backing_slot=backing)
    except CoreValidationError as exc:
        raise to_http_exception(exc, "Sidewall preview") from exc
    except (OSError, EOFError, ValueError, TypeError) as exc:
        raise HTTPException(422, "Refresh the preview to reload its material recipes.") from exc
    with replacement_history_lock(session_id):
        current_session()
    response.headers["Cache-Control"] = "no-store"
    return {"session_id": session_id, "editor_content_revision": editor_content_revision, **layers}


def tiled_frame_schedule(
    cache: dict, request: ConvertGenerateRequest, grayscale: np.ndarray | None, pitch: float,
    *, global_max_height: float | None = None,
) -> tuple[int, list[tuple[int, int]]] | None:
    if not ((request.enable_outline or request.enable_inner_outline) and request.enable_relief):
        return None
    from core.raster_frame import relief_frame_schedule

    if is_preview_cache_artifact_ref(cache):
        cache = hydrate_preview_cache(cache, fields=_ARRAYS | {"height_identity_rgb", "backing_mask"}, mmap_mode="r")
    if cache.get("material_matrix") is None:
        return None
    return relief_frame_schedule(
        cache, thickness=request.spacer_thick, pitch=pitch,
        heights=request.color_height_map, grayscale=grayscale if request.height_mode == "heightmap" else None,
        maximum=request.heightmap_max_height, global_max_height=global_max_height,
    )


@router.post("/outline-frame/{session_id}")
def preview_outline_frame(
    session_id: str, request: OutlineFrameRequest, response: Response,
    store: SessionStore = Depends(get_session_store),
) -> dict:
    """One unit-height ring and a print-space plan, reusable for either ownership."""
    from core.outline_preview import build_outline_preview

    def current() -> dict:
        session = store.get(session_id)
        if session is None:
            raise HTTPException(404, "Preview session not found.")
        if get_editor_content_revision(session) != request.editor_content_revision:
            raise HTTPException(422, "Refresh the outline for the current editor revision.")
        return session

    fields = {"mask_solid", "backing_mask", "keychain_vector_body"}
    if request.heights or request.heightmap_max:
        fields.update(_ARRAYS | {"height_identity_rgb", "vector_relief_points"})
    with replacement_history_lock(session_id):
        session = current()
        cache = session.get("preview_cache")
        if not isinstance(cache, dict):
            raise HTTPException(422, "Run preview to load the outline.")
        gray = session.get("heightmap_grayscale") if request.heightmap_max else None
        if request.heightmap_max and gray is None:
            raise HTTPException(422, "Reload the heightmap.")
        if not is_preview_cache_artifact_ref(cache):
            cache = deepcopy({key: value for key, value in cache.items() if key in fields | {
                "keychain_vector_mm_per_unit", "slot_names", "material_source", "pixel_scale", "target_width_mm", "glb_renderer",
            }})
    try:
        if is_preview_cache_artifact_ref(cache):
            cache = hydrate_preview_cache(cache, fields=fields, mmap_mode="r")
        result = build_outline_preview(cache, gray, **request.model_dump(exclude={"editor_content_revision"}))
    except (OSError, EOFError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(422, "Rebuild the preview to refresh the outline.") from exc
    with replacement_history_lock(session_id):
        current()
    response.headers["Cache-Control"] = "no-store"
    return {"session_id": session_id, "editor_content_revision": request.editor_content_revision, **result}
