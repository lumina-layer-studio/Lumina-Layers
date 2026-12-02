"""Read-only material layers for the current committed preview."""

from copy import deepcopy
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from api.dependencies import get_session_store
from api.editor_commit import get_editor_content_revision
from api.errors import to_http_exception
from api.preview_cache_artifacts import hydrate_preview_cache, is_preview_cache_artifact_ref
from api.replacement_history import replacement_history_lock
from api.session_store import SessionStore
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
