"""Async segmented-GLB build scheduling for the converter router.

Background / 背景:
    ``generate_segmented_glb`` dominates every replace-flow endpoint: on a
    2984×2000 image with ~64 unique colours it takes ~35 s — roughly 77 %
    of the total /region-replace latency. Running it inside the HTTP request
    blocks the UI for tens of seconds even when the 2D preview (PNG) is
    already known. This module lets a replace endpoint return the freshly
    rendered 2D PNG immediately while the GLB is rebuilt in a background
    thread; the frontend polls :func:`get_glb_status` to pick up the new
    GLB URL once it's ready.

Threading model / 线程模型:
    A module-level :class:`ThreadPoolExecutor` (``max_workers=2``) runs the
    per-session GLB builds without competing with FastAPI's request event
    loop. ``generate_segmented_glb`` spends most of its time inside Shapely,
    trimesh and NumPy C extensions that release the GIL, so a thread pool
    is a good fit here — and it avoids the pickle cost we'd pay to ship
    several-hundred-MB NumPy arrays through the ProcessPool boundary.

Job-token guard / 任务令牌保护:
    Each scheduling call writes a fresh ``job_token`` into the session's
    ``preview_cache`` and atomically claims its cache revision. When a newer
    edit arrives while an older GLB build is still running, the old worker
    discards its result if either the token or the captured cache revision
    changed. Late schedulers also claim the latest stored revision instead of
    restoring their caller's stale snapshot.
"""

from __future__ import annotations

import atexit
import math
import os
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal, NamedTuple, NoReturn, TypedDict

from fastapi import HTTPException

from api.errors import internal_processing_error, preview_session_expired, resource_error, to_http_exception
from api.file_registry import FileRegistry
from api.preview_mesh_cache import RecentPreviewMesh, mesh_input_digest
from api.preview_cache_artifacts import (
    PREVIEW_CACHE_REVISION_KEY,
    hydrate_preview_cache_for_worker,
    is_preview_cache_artifact_ref,
    merge_preview_cache_metadata,
)
from api.session_store import SessionStore, session_asset_lock
from api.schemas.converter import PreviewGlbRenderer
from api.structured_logging import get_logger
from config import OUTPUT_DIR, PrinterConfig
from core.errors import CoreError
from core.task_cancellation import TaskCancelled, check_task_cancelled, task_cancellation_scope
from core.naming import generate_segmented_glb_filename
from core.pipeline.s11_glb_preview import (
    extract_color_contours,
    _resolve_kernel_choice,
    generate_segmented_glb,
    preview_glb_input_signature,
)
from core.pipeline.vector_glb_preview import (
    build_vector_quick_preview_parts,
    coerce_preview_rgba,
    export_vector_quick_preview_glb,
    load_vector_quick_preview_source,
)

from .common import NON_FATAL_GLB_ERRORS

log = get_logger(__name__)
_RECENT_MESH = RecentPreviewMesh()
atexit.register(_RECENT_MESH.clear)
_GLB_BUILD_ERRORS = NON_FATAL_GLB_ERRORS + (CoreError, MemoryError)
_GLB_CACHE_UNAVAILABLE_MESSAGE = (
    "3D preview cache is unavailable. Re-run preview before updating the 3D preview."
)
_GLB_BUILD_FAILED_MESSAGE = (
    "3D preview could not be updated. Re-run preview and try again."
)
_GLB_SCHEDULE_CAS_ATTEMPTS = 8


class _GlbPreviewCacheUnavailableError(RuntimeError):
    """Public-safe GLB failure raised when preview-cache artifacts are stale."""


class _AnalyticPreviewUnavailable(Exception):
    """A bounded, public reason the analytic renderer declined this input."""


def _decline_analytic_preview(reason: str) -> NoReturn:
    raise _AnalyticPreviewUnavailable(reason)


class _GlbBuildResult(NamedTuple):
    path: str | None
    renderer: PreviewGlbRenderer
    fallback_reason: str | None = None


def _requested_renderer(cache: dict) -> PreviewGlbRenderer:
    mode = cache.get("modeling_mode")
    if getattr(mode, "value", mode) == "vector" and cache.get("enable_smooth_vector_preview", True):
        return "vector_analytic"
    return "segmented"


def _cache_state(cache: dict) -> dict:
    if is_preview_cache_artifact_ref(cache):
        metadata = cache.get("metadata")
        return metadata if isinstance(metadata, dict) else {}
    return cache


def _cache_value(cache: dict, key: str) -> object:
    return _cache_state(cache).get(key)


def _cache_publication_guard(cache: dict) -> tuple[tuple[str, ...], object]:
    revision = _cache_value(cache, PREVIEW_CACHE_REVISION_KEY)
    if isinstance(revision, str) and revision:
        path = (
            ("metadata", PREVIEW_CACHE_REVISION_KEY)
            if is_preview_cache_artifact_ref(cache)
            else (PREVIEW_CACHE_REVISION_KEY,)
        )
        return path, revision
    token_path = (
        ("metadata", "glb_job_token")
        if is_preview_cache_artifact_ref(cache)
        else ("glb_job_token",)
    )
    return token_path, _cache_value(cache, "glb_job_token")


def _with_cache_metadata(cache: dict, metadata: dict[str, object]) -> dict:
    if is_preview_cache_artifact_ref(cache):
        return merge_preview_cache_metadata(cache, metadata)
    updated = dict(cache)
    updated.update(metadata)
    updated[PREVIEW_CACHE_REVISION_KEY] = uuid.uuid4().hex
    return updated


def _hydrate_cache_for_glb_worker(cache: dict) -> dict:
    if not is_preview_cache_artifact_ref(cache):
        return cache
    try:
        return hydrate_preview_cache_for_worker(cache)
    except (OSError, ValueError, TypeError, KeyError, EOFError) as exc:
        if resource_error(exc, "preview_3d") is not None:
            raise
        raise _GlbPreviewCacheUnavailableError(
            _GLB_CACHE_UNAVAILABLE_MESSAGE
        ) from exc


def _glb_failure(exc: Exception, request_id: str | None = None) -> dict:
    mapped = (preview_session_expired(_GLB_CACHE_UNAVAILABLE_MESSAGE)
              if isinstance(exc, _GlbPreviewCacheUnavailableError) else to_http_exception(exc, "preview_3d"))
    legacy_message = _GLB_BUILD_FAILED_MESSAGE if mapped.status_code == 500 else mapped.detail["message"]
    return {"glb_error": legacy_message, "glb_failure": {
        "status": mapped.status_code, "detail": {**mapped.detail, "request_id": request_id or uuid.uuid4().hex},
    }}


def glb_status_exception(cache: dict, job_token: str | None) -> HTTPException:
    state = _cache_state(cache)
    failure = state.get("glb_failure")
    if isinstance(failure, dict):
        return HTTPException(failure["status"], detail={**failure["detail"], "job_token": job_token})
    # A URL in an error snapshot failed registry validation. Older sessions
    # can also carry the cache-unavailable message without a structured error.
    unavailable = state.get("glb_url") or state.get("glb_error") == _GLB_CACHE_UNAVAILABLE_MESSAGE
    mapped = preview_session_expired() if unavailable else internal_processing_error(
        "preview_3d", str(state.get("glb_error") or "3D preview job failed.")
    )
    return HTTPException(mapped.status_code, detail={**mapped.detail, "job_token": job_token})


def _cleanup_unregistered_glb(
    path: str | None,
    *,
    session_id: str,
    job_token: str,
    reason: str,
) -> None:
    """Best-effort cleanup for GLB files not adopted by FileRegistry."""

    if not path:
        return
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError as exc:
        log.warning(
            "Failed to clean unregistered GLB output",
            extra={
                "event": "converter_glb_unregistered_cleanup_failed",
                "session_id": session_id,
                "job_token": job_token,
                "path": path,
                "reason": reason,
                "error_type": type(exc).__name__,
                "error_message": str(exc),
            },
        )


def _session_owns_temp_path(
    store: SessionStore,
    session_id: str,
    path: object,
) -> bool:
    if not isinstance(path, str) or not path:
        return False
    try:
        candidate = os.path.realpath(path)
        owned_paths = {
            os.path.realpath(owned_path)
            for owned_path in store.get_temp_file_paths(session_id)
        }
    except (OSError, TypeError):
        return False
    return candidate in owned_paths and os.path.isfile(candidate)


def _vector_backing_rgba(cache: dict) -> tuple[int, int, int, int]:
    preview_colors = cache.get("preview_colors")
    if not isinstance(preview_colors, dict):
        preview_colors = {}
    try:
        backing_index = int(cache.get("backing_color_id", 0) or 0)
    except (TypeError, ValueError):
        backing_index = 0
    slot_names = cache.get("slot_names")
    slot_name = None
    if isinstance(slot_names, (list, tuple)) and 0 <= backing_index < len(slot_names):
        slot_name = slot_names[backing_index]
    for key in ("Board", backing_index, str(backing_index), slot_name):
        if key is None:
            continue
        rgba = coerce_preview_rgba(preview_colors.get(key))
        if rgba is not None:
            return rgba

    color_conf = cache.get("color_conf")
    color_preview = (
        color_conf.get("preview")
        if isinstance(color_conf, dict)
        else None
    )
    if isinstance(color_preview, dict):
        for key in (backing_index, str(backing_index), slot_name):
            rgba = coerce_preview_rgba(color_preview.get(key))
            if rgba is not None:
                return rgba
    return (255, 255, 255, 255)


def _try_build_analytic_vector_glb(
    *,
    session_id: str,
    store: SessionStore,
    cache: dict,
    output_path: str,
) -> str | None:
    artifact_path = cache.get("vector_parse_clip_cache_path")
    provenance = cache.get("vector_parse_clip_cache_provenance")
    if not _session_owns_temp_path(store, session_id, artifact_path):
        _decline_analytic_preview("source_unavailable")
    if not isinstance(provenance, str):
        _decline_analytic_preview("source_unavailable")
    source = load_vector_quick_preview_source(
        artifact_path,
        expected_provenance=provenance,
        on_fallback=_decline_analytic_preview,
    )
    if source is None:
        return None
    # Both file ownership and provenance were checked above. Compare geometry
    # instead of upload paths so a new session can reuse an identical mesh.
    render_inputs = dict(
        matched_rgb=cache.get("matched_rgb"),
        height_identity_rgb=cache.get("height_identity_rgb"),
        mask_solid=cache.get("mask_solid"),
        backing_rgba=_vector_backing_rgba(cache),
        backing_thickness_mm=cache.get("spacer_thick", 1.6),
        max_color_groups=max(128, int(cache.get("glb_max_meshes") or 0)),
    )
    key = mesh_input_digest(
        "vector_analytic",
        tuple(item["geometry"] for item in source.clipped_shapes),
        source.silhouette, source.image_vectorizer_bounds, source.bbox, source.scale_factor,
        getattr(source.svg_coordinate_domain, "source_units_per_unit", 1.0),
        render_inputs, cache.get("target_width_mm"),
        PrinterConfig.NOZZLE_WIDTH, PrinterConfig.LAYER_HEIGHT,
        cache.get("workshop_form_plan"),
    )

    def build() -> str | None:
        check_task_cancelled()
        parts = build_vector_quick_preview_parts(
            source=source, on_fallback=_decline_analytic_preview, **render_inputs,
        )
        if not parts:
            return None
        check_task_cancelled()
        workshop_plan = cache.get("workshop_form_plan")

        def _assemble_before_quantize(scene: Any) -> None:
            from core.pipeline.workshop_form_assembly import assemble_workshop_form_scene

            slot_names = list(
                cache.get("slot_names")
                or cache.get("valid_slot_names")
                or ["White", "Red", "Yellow", "Blue"]
            )
            assemble_workshop_form_scene(
                scene,
                {"workshop_form_plan": workshop_plan},
                valid_slot_names=slot_names,
                preview_colors=cache.get("preview_colors"),
            )

        if workshop_plan is not None:
            path = export_vector_quick_preview_glb(
                parts,
                output_path=output_path,
                post_process_scene=_assemble_before_quantize,
            )
        else:
            path = export_vector_quick_preview_glb(
                parts,
                output_path=output_path,
            )
        if path:
            cache["color_contours"] = extract_color_contours(
                render_inputs["matched_rgb"], render_inputs["mask_solid"],
                cache.get("target_width_mm"),
            )
        return path

    return _RECENT_MESH.render(key, cache, output_path, build)


def _build_preview_glb(
    *,
    session_id: str,
    store: SessionStore,
    cache: dict,
    output_path: str,
) -> _GlbBuildResult:
    """Build the selected browser GLB, with safe analytic fallback."""

    cache.pop("_segmented_glb_timings", None)
    cache["_glb_reused"] = False
    fallback_reason = None
    if _requested_renderer(cache) == "vector_analytic":
        try:
            analytic_path = _try_build_analytic_vector_glb(
                session_id=session_id,
                store=store,
                cache=cache,
                output_path=output_path,
            )
            if analytic_path:
                return _GlbBuildResult(analytic_path, "vector_analytic")
            fallback_reason = "empty_geometry"
        except MemoryError:
            raise
        except _AnalyticPreviewUnavailable as exc:
            fallback_reason = str(exc)
        except _GLB_BUILD_ERRORS as exc:
            log.debug(
                "Analytic Vector GLB unavailable; using segmented fallback",
                extra={
                    "event": "converter_vector_glb_analytic_fallback",
                    "session_id": session_id,
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                },
            )
            fallback_reason = "analytic_build_failed"

    check_task_cancelled()
    height_identity = cache.get("height_identity_rgb")
    if height_identity is None:
        height_identity = cache.get("original_matched_rgb")
    material_inputs = None
    if cache.get("material_source") == "material_archive":
        color_conf = cache.get("color_conf")
        if not isinstance(color_conf, dict):
            color_conf = {}
        material_inputs = (
            cache.get("material_matrix"), cache.get("layer_height_mm"),
            cache.get("preview_colors"), cache.get("slot_names"),
            color_conf.get("slots"), color_conf.get("preview"),
        )
    key = mesh_input_digest(
        "segmented", cache.get("matched_rgb"), height_identity, cache.get("mask_solid"),
        cache.get("backing_mask"), cache.get("target_width_mm"), cache.get("glb_max_meshes"),
        material_inputs, PrinterConfig.NOZZLE_WIDTH, PrinterConfig.LAYER_HEIGHT,
        _resolve_kernel_choice(),
        cache.get("workshop_form_plan"),
    )
    def _build_segmented() -> str:
        built = generate_segmented_glb(cache, output_path=output_path)
        if built and cache.get("workshop_form_plan") is not None:
            _attach_workshop_form_to_glb(built, cache)
        return built

    path = _RECENT_MESH.render(
        key, cache, output_path, _build_segmented,
    )
    return _GlbBuildResult(path, "segmented", fallback_reason)


def _load_glb_scene_mm(glb_path: str) -> Any:
    """Load a GLB into a trimesh.Scene in true millimeter space, decoding normalized integer POSITION accessors."""
    import json
    import struct
    import numpy as np
    import trimesh

    raw = Path(glb_path).read_bytes()
    if len(raw) < 20 or raw[:4] != b"glTF":
        loaded = trimesh.load(glb_path, file_type="glb")
        return loaded if isinstance(loaded, trimesh.Scene) else trimesh.Scene(loaded)

    json_len, json_type = struct.unpack_from("<II", raw, 12)
    if json_type != 0x4E4F534A:
        loaded = trimesh.load(glb_path, file_type="glb")
        return loaded if isinstance(loaded, trimesh.Scene) else trimesh.Scene(loaded)

    gltf = json.loads(raw[20 : 20 + json_len].decode("utf-8"))
    accessors = gltf.get("accessors") or []
    has_normalized_position = any(
        isinstance(acc, dict)
        and acc.get("normalized") is True
        and acc.get("type") == "VEC3"
        and acc.get("componentType") in (5120, 5121, 5122, 5123)
        for acc in accessors
    )
    if not has_normalized_position:
        loaded = trimesh.load(glb_path, file_type="glb")
        return loaded if isinstance(loaded, trimesh.Scene) else trimesh.Scene(loaded)

    bin_offset = 20 + json_len
    bin_len, bin_type = struct.unpack_from("<II", raw, bin_offset)
    bin_data = raw[bin_offset + 8 : bin_offset + 8 + bin_len] if bin_type == 0x004E4942 else b""
    buffer_views = gltf.get("bufferViews") or []

    comp_dtypes = {
        5120: (np.int8, 127.0),
        5121: (np.uint8, 255.0),
        5122: (np.int16, 32767.0),
        5123: (np.uint16, 65535.0),
        5125: (np.uint32, 1.0),
        5126: (np.float32, 1.0),
    }
    type_counts = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}

    def _read_accessor(idx: int) -> np.ndarray:
        acc = accessors[idx]
        bv = buffer_views[acc["bufferView"]]
        dtype, norm_div = comp_dtypes[acc["componentType"]]
        n_comp = type_counts[acc["type"]]
        count = int(acc["count"])
        offset = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
        stride = int(bv.get("byteStride") or (np.dtype(dtype).itemsize * n_comp))
        if stride == np.dtype(dtype).itemsize * n_comp:
            arr = np.frombuffer(bin_data, dtype=dtype, count=count * n_comp, offset=offset)
            arr = arr.reshape((count, n_comp)) if n_comp > 1 else arr.copy()
        else:
            out = np.empty((count, n_comp), dtype=dtype)
            item_bytes = np.dtype(dtype).itemsize * n_comp
            for i in range(count):
                row_off = offset + i * stride
                out[i] = np.frombuffer(bin_data[row_off : row_off + item_bytes], dtype=dtype, count=n_comp)
            arr = out if n_comp > 1 else out[:, 0]
        if acc.get("normalized") is True and norm_div != 1.0:
            arr = np.clip(arr.astype(np.float64) / norm_div, -1.0, 1.0)
        return arr

    def _node_matrix(node: dict) -> np.ndarray:
        if "matrix" in node:
            return np.asarray(node["matrix"], dtype=np.float64).reshape((4, 4)).T
        mat = np.eye(4, dtype=np.float64)
        if "scale" in node:
            sx, sy, sz = (float(v) for v in node["scale"])
            s = np.diag([sx, sy, sz, 1.0])
            mat = s @ mat
        if "rotation" in node:
            x, y, z, w = (float(v) for v in node["rotation"])
            rot = trimesh.transformations.quaternion_matrix([w, x, y, z])
            mat = rot @ mat
        if "translation" in node:
            tx, ty, tz = (float(v) for v in node["translation"])
            t = np.eye(4, dtype=np.float64)
            t[:3, 3] = [tx, ty, tz]
            mat = t @ mat
        return mat

    nodes = gltf.get("nodes") or []
    meshes = gltf.get("meshes") or []
    materials = gltf.get("materials") or []
    scene = trimesh.Scene()

    def _visit(node_idx: int, parent_mat: np.ndarray) -> None:
        node = nodes[node_idx]
        world_mat = parent_mat @ _node_matrix(node)
        mesh_idx = node.get("mesh")
        if mesh_idx is not None:
            mesh_def = meshes[mesh_idx]
            base_name = str(node.get("name") or mesh_def.get("name") or f"mesh_{mesh_idx}")
            for prim_idx, prim in enumerate(mesh_def.get("primitives") or []):
                attrs = prim.get("attributes") or {}
                if "POSITION" not in attrs:
                    continue
                verts = _read_accessor(attrs["POSITION"]).astype(np.float64)
                if "indices" in prim:
                    indices = _read_accessor(prim["indices"]).astype(np.int64).reshape((-1, 3))
                else:
                    indices = np.arange(len(verts), dtype=np.int64).reshape((-1, 3))
                m = trimesh.Trimesh(vertices=verts, faces=indices, process=False)
                if not np.allclose(world_mat, np.eye(4)):
                    m.apply_transform(world_mat)
                if "COLOR_0" in attrs:
                    vcols = _read_accessor(attrs["COLOR_0"])
                    if vcols.ndim == 2 and len(vcols) == len(verts):
                        if np.issubdtype(vcols.dtype, np.floating):
                            vcols_u8 = np.clip(np.round(vcols * 255.0), 0, 255).astype(np.uint8)
                        else:
                            vcols_u8 = np.clip(vcols, 0, 255).astype(np.uint8)
                        if vcols_u8.shape[1] == 3:
                            alpha = np.full((len(vcols_u8), 1), 255, dtype=np.uint8)
                            vcols_u8 = np.hstack([vcols_u8, alpha])
                        m.visual = trimesh.visual.ColorVisuals(mesh=m, vertex_colors=vcols_u8)
                else:
                    mat_idx = prim.get("material")
                    if mat_idx is not None and mat_idx < len(materials):
                        pbr = materials[mat_idx].get("pbrMetallicRoughness") or {}
                        bcf = pbr.get("baseColorFactor")
                        if isinstance(bcf, list) and len(bcf) == 4:
                            rgba = np.clip(np.round(np.asarray(bcf, dtype=np.float64) * 255.0), 0, 255).astype(np.uint8)
                            m.visual = trimesh.visual.ColorVisuals(
                                mesh=m,
                                face_colors=np.tile(rgba, (len(m.faces), 1)),
                            )
                gname = base_name if prim_idx == 0 else f"{base_name}_{prim_idx}"
                scene.add_geometry(m, node_name=gname, geom_name=gname)
        for child_idx in node.get("children") or []:
            _visit(child_idx, world_mat)

    scene_idx = int(gltf.get("scene", 0))
    scenes = gltf.get("scenes") or []
    root_nodes = (scenes[scene_idx].get("nodes") if scene_idx < len(scenes) else None) or list(range(len(nodes)))
    for root_idx in root_nodes:
        _visit(root_idx, np.eye(4, dtype=np.float64))
    return scene


def _attach_workshop_form_to_glb(glb_path: str, cache: dict) -> None:
    """Apply a frozen Workshop v3 creative form plan onto a preview GLB so preview matches 3MF."""
    from core.pipeline.workshop_form_assembly import (
        assemble_workshop_form_scene,
        export_workshop_form_preview_glb,
    )

    scene = _load_glb_scene_mm(glb_path)
    slot_names = list(cache.get("slot_names") or cache.get("valid_slot_names") or ["White", "Red", "Yellow", "Blue"])
    temp_ctx = {"workshop_form_plan": cache.get("workshop_form_plan")}
    assemble_workshop_form_scene(
        scene,
        temp_ctx,
        valid_slot_names=slot_names,
        preview_colors=cache.get("preview_colors"),
    )
    export_workshop_form_preview_glb(
        scene,
        glb_path,
        preview_colors=cache.get("preview_colors"),
        valid_slot_names=slot_names,
    )


# Module-level executor shared by every session. ``max_workers=2`` keeps the
# pool small so a single browser tab hammering replace endpoints can't
# starve genuinely concurrent sessions; values larger than the number of
# physical cores offer no extra parallelism because ``generate_segmented_glb``
# is CPU-bound inside Shapely/trimesh.
# 模块级线程池，两并发足以满足单浏览器多次触发的流水线需求；再大也无意义，
# generate_segmented_glb 是 CPU 密集，线程数 > 核数只会抢占。
_GLB_EXECUTOR: ThreadPoolExecutor = ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="glb-build"
)


class GlbStatus(TypedDict):
    """Lightweight snapshot of the async GLB build state for a session."""

    status: Literal["pending", "ready", "error", "idle"]
    glb_url: str | None
    job_token: str | None
    error: str | None
    requested_renderer: PreviewGlbRenderer | None
    renderer: PreviewGlbRenderer | None
    fallback_reason: str | None


_GLB_JOBS_LOCK = threading.RLock()
_GLB_JOBS: dict[tuple[int, str], Future] = {}


def _submit_glb_job(
    session_id: str,
    job_token: str,
    store: SessionStore,
    registry: FileRegistry,
    scheduled_perf_counter: float,
) -> None:
    key = (id(store), session_id)
    with _GLB_JOBS_LOCK:
        current = store.get(session_id)
        current_cache = current.get("preview_cache") if current else None
        if not current_cache or _cache_value(current_cache, "glb_job_token") != job_token:
            return
        previous = _GLB_JOBS.get(key)
        if previous is not None:
            previous.cancel()
        future = _GLB_EXECUTOR.submit(
            _run_glb_build_job, session_id, job_token, store, registry, scheduled_perf_counter,
        )
        _GLB_JOBS[key] = future
        def finished(done: Future) -> None:
            with _GLB_JOBS_LOCK:
                if _GLB_JOBS.get(key) is done:
                    _GLB_JOBS.pop(key, None)
        future.add_done_callback(finished)


def schedule_glb_build(
    session_id: str,
    store: SessionStore,
    registry: FileRegistry,
    cache: dict,
    *,
    metadata_updates: dict[str, object] | None = None,
) -> str:
    """Start a background segmented-GLB rebuild for *session_id*.

    Atomically claims the latest stored cache with a fresh ``glb_job_token``
    (and clears any prior ``glb_url`` / ``glb_error``), so a late scheduler
    can never restore an older edit snapshot. Submits the claimed revision to
    :data:`_GLB_EXECUTOR` and returns its job token for observability.
    为指定 session 触发后台 GLB 重建：原子领取 store 中最新的
    cache revision，写入新 ``glb_job_token`` 并清空旧结果，再提交给
    线程池。晚到的调度请求不会把旧缓存快照写回 session。

    Args:
        session_id (str): SessionStore 中的 session id。
        store (SessionStore): 会话存储，用于 worker 重新读取最新 cache。
        registry (FileRegistry): 文件注册表，用于把生成的 GLB 路径映射为
            ``/api/files/<id>`` URL。
        cache (dict): 调用方刚提交的 preview_cache 快照；若它已过期，
            调度器会改为原子领取 store 中的最新版本。
        metadata_updates: Optional small metadata that must be applied to
            whichever cache revision wins the claim. 需要应用到最终领取
            版本上的可选小型元数据。

    Returns:
        str: 已原子写入最新 session cache 的 job_token。
    """

    candidate_cache = cache
    claimed_metadata = dict(metadata_updates or {})
    job_token: str | None = None
    publication_revision_path: tuple[str, ...] | None = None
    expected_publication_revision: object = None
    for _attempt in range(_GLB_SCHEDULE_CAS_ATTEMPTS):
        revision_path, expected_revision = _cache_publication_guard(
            candidate_cache
        )
        candidate_token = uuid.uuid4().hex
        pending_cache = _with_cache_metadata(
            candidate_cache,
            {
                **claimed_metadata,
                "glb_job_token": candidate_token,
                # The viewer keeps displaying the last publication during a rebuild.
                # Only cleanup may use it, never status or generation.
                "previous_glb_url": (
                    _cache_value(candidate_cache, "glb_url")
                    or _cache_value(candidate_cache, "previous_glb_url")
                ),
                # Clear any previous outcome so the status endpoint reports
                # "pending" until this new job completes.
                # 清空旧结果让状态查询立即返回 pending。
                "glb_url": None,
                "glb_error": None,
                "glb_failure": None,
                "glb_renderer": None,
                "glb_fallback_reason": None,
                "glb_started_at": time.time(),
            },
        )
        claimed = store.compare_and_set(
            session_id,
            "preview_cache",
            pending_cache,
            revision_path=revision_path,
            expected_revision=expected_revision,
        )
        if claimed:
            job_token = candidate_token
            publication_revision_path, expected_publication_revision = (
                _cache_publication_guard(pending_cache)
            )
            break
        session_data = store.get(session_id)
        latest_cache = session_data.get("preview_cache") if session_data else None
        if not isinstance(latest_cache, dict):
            raise _GlbPreviewCacheUnavailableError(
                _GLB_CACHE_UNAVAILABLE_MESSAGE
            )
        candidate_cache = latest_cache
    if job_token is None:
        raise RuntimeError(
            "Preview cache changed repeatedly while scheduling the 3D preview."
        )

    scheduled_perf_counter = time.perf_counter()
    submit_succeeded = True
    try:
        _submit_glb_job(session_id, job_token, store, registry, scheduled_perf_counter)
    except Exception as exc:
        submit_succeeded = False
        # The 2D content transaction is already committed at this point. A
        # scheduler/executor failure is therefore a derived-preview failure,
        # not a reason to make the edit look uncommitted or ask the frontend
        # to roll its mapping back. Publish an error through the same token /
        # revision CAS so a newer edit cannot be overwritten.
        # 这里 2D 内容事务已经提交；调度器/线程池失败只影响派生预览，不能
        # 伪装成编辑未提交，也不能让前端回滚映射。沿用 token/revision CAS
        # 发布错误，避免覆盖更新的编辑。
        log.warning(
            "GLB build could not be scheduled",
            extra={
                "event": "converter_glb_schedule_failed",
                "session_id": session_id,
                "job_token": job_token,
                "error_type": type(exc).__name__,
                "error_message": str(exc),
            },
        )
        latest_session = store.get(session_id)
        latest_cache = (
            latest_session.get("preview_cache")
            if latest_session is not None
            else None
        )
        if (
            isinstance(latest_cache, dict)
            and _cache_value(latest_cache, "glb_job_token") == job_token
            and _cache_publication_guard(latest_cache)
            == (publication_revision_path, expected_publication_revision)
        ):
            failed_cache = _with_cache_metadata(
                latest_cache,
                {
                    "glb_url": None,
                    **_glb_failure(exc),
                    "glb_completed_at": time.time(),
                },
            )
            store.compare_and_set(
                session_id,
                "preview_cache",
                failed_cache,
                revision_path=publication_revision_path,
                expected_revision=expected_publication_revision,
            )
    if submit_succeeded:
        log.debug(
            "GLB build scheduled",
            extra={
                "event": "converter_glb_scheduled",
                "session_id": session_id,
                "job_token": job_token,
            },
        )
    return job_token


def _run_glb_build_job(
    session_id: str,
    job_token: str,
    store: SessionStore,
    registry: FileRegistry,
    scheduled_perf_counter: float | None = None,
) -> None:
    """Worker body: regenerate the segmented GLB and write it back to cache.

    Re-reads the claimed ``preview_cache`` on entry and captures both its
    token and immutable cache revision before hydration/build. Any edit,
    reschedule, close, or restore changes that revision, so stale results are
    discarded before registration or by the final atomic publication.
    Worker 主体：入口同时捕获 job token 与不可复用的 cache revision。
    编辑、重调度、关闭或历史恢复任一发生后，旧结果都无法注册或写回。
    """

    t_start = time.perf_counter()
    queue_wait_ms = (
        max(0.0, (t_start - scheduled_perf_counter) * 1000.0)
        if scheduled_perf_counter is not None
        else 0.0
    )
    target_path: str | None = None
    glb_path: str | None = None
    registered_glb_id: str | None = None
    registered_glb_adopted = False
    publication_revision_path: tuple[str, ...] | None = None
    expected_publication_revision: object = None
    try:
        session_data = store.get(session_id)
        if session_data is None:
            log.debug(
                "GLB build aborted: session vanished",
                extra={
                    "event": "converter_glb_aborted_no_session",
                    "session_id": session_id,
                    "job_token": job_token,
                },
            )
            return
        latest_cache = session_data.get("preview_cache")
        if latest_cache is None:
            log.debug(
                "GLB build aborted: preview cache cleared",
                extra={
                    "event": "converter_glb_aborted_no_cache",
                    "session_id": session_id,
                    "job_token": job_token,
                },
            )
            return
        if _cache_value(latest_cache, "glb_job_token") != job_token:
            log.debug(
                "GLB build aborted: superseded by newer job",
                extra={
                    "event": "converter_glb_aborted_superseded",
                    "session_id": session_id,
                    "job_token": job_token,
                    "current_job_token": _cache_value(latest_cache, "glb_job_token"),
                },
            )
            return
        (
            publication_revision_path,
            expected_publication_revision,
        ) = _cache_publication_guard(latest_cache)

        target_path = os.path.join(
            OUTPUT_DIR,
            generate_segmented_glb_filename(session_id),
        )
        def is_current() -> bool:
            current = store.get(session_id)
            owned = current.get("preview_cache") if current else None
            return bool(owned is not None
                        and _cache_value(owned, "glb_job_token") == job_token
                        and _cache_publication_guard(owned)
                        == (publication_revision_path, expected_publication_revision))

        with task_cancellation_scope(is_current):
            build_cache = _hydrate_cache_for_glb_worker(latest_cache)
            check_task_cancelled()
            result = _build_preview_glb(
                session_id=session_id, store=store, cache=build_cache, output_path=target_path,
            )
            glb_path = result.path
            check_task_cancelled()

        # Re-check the token post-build: another replace might have landed
        # while the heavy Shapely/trimesh work was running. Honour the
        # newer job by leaving its cleared ``glb_url = None`` untouched.
        # 任务完成后再次确认 token，若期间被新任务覆盖则放弃写回，以免把
        # 陈旧 GLB 错误地当成"最新"推送给前端。
        session_data = store.get(session_id)
        latest_cache = session_data.get("preview_cache") if session_data else None
        if latest_cache is None:
            return
        if (
            _cache_value(latest_cache, "glb_job_token") != job_token
            or _cache_publication_guard(latest_cache)
            != (publication_revision_path, expected_publication_revision)
        ):
            log.debug(
                "GLB build result discarded: superseded after completion",
                extra={
                    "event": "converter_glb_discarded_after_build",
                    "session_id": session_id,
                    "job_token": job_token,
                    "current_job_token": _cache_value(latest_cache, "glb_job_token"),
                },
            )
            return

        # Cleanup must see either no registration or the published cache URL.
        with session_asset_lock(session_id):
            cache_updates: dict[str, object] = {}
            if glb_path and os.path.exists(glb_path):
                registered_glb_id = registry.register_path(session_id, glb_path)
                registered_session = store.get(session_id)
                registered_cache = (
                    registered_session.get("preview_cache")
                    if registered_session is not None
                    else None
                )
                current_token = (
                    _cache_value(registered_cache, "glb_job_token")
                    if isinstance(registered_cache, dict)
                    else None
                )
                if (
                    registered_cache is None
                    or current_token != job_token
                    or _cache_publication_guard(registered_cache)
                    != (publication_revision_path, expected_publication_revision)
                ):
                    log.debug(
                        "GLB registration discarded after ownership changed",
                        extra={
                            "event": "converter_glb_discarded_after_registration",
                            "session_id": session_id,
                            "job_token": job_token,
                            "current_job_token": current_token,
                            "reason": (
                                "session_missing"
                                if registered_cache is None
                                else "superseded"
                            ),
                        },
                    )
                    return
                latest_cache = registered_cache
                cache_updates["glb_url"] = f"/api/files/{registered_glb_id}"
                cache_updates["previous_glb_url"] = None
                cache_updates["glb_error"] = None
                cache_updates["glb_failure"] = None
                cache_updates["glb_renderer"] = result.renderer
                cache_updates["glb_fallback_reason"] = result.fallback_reason
                cache_updates["preview_glb_signature"] = preview_glb_input_signature(build_cache)
                # color_contours is populated as a side effect of
                # generate_segmented_glb; re-expose it here so follow-up calls
                # can pick up contour highlights without another round-trip.
                # generate_segmented_glb 会在 cache["color_contours"] 写入轮廓；
                # 这里无需额外动作即可被后续流程读取。
                if "color_contours" in build_cache:
                    cache_updates["color_contours"] = build_cache["color_contours"]
            else:
                cache_updates["glb_url"] = None
                cache_updates.update(_glb_failure(RuntimeError(_GLB_BUILD_FAILED_MESSAGE)))
                log.warning(
                    "GLB build produced no output path",
                    extra={
                        "event": "converter_glb_no_output",
                        "session_id": session_id,
                        "job_token": job_token,
                        "error_type": "missing_output",
                        "error_message": "generate_segmented_glb returned no path",
                    },
                )

            cache_updates["glb_completed_at"] = time.time()
            completed_cache = _with_cache_metadata(latest_cache, cache_updates)
            if publication_revision_path is None:
                return
            published = store.compare_and_set(
                session_id,
                "preview_cache",
                completed_cache,
                revision_path=publication_revision_path,
                expected_revision=expected_publication_revision,
            )
            if not published:
                log.debug(
                    "GLB result discarded during atomic publication",
                    extra={
                        "event": "converter_glb_discarded_during_publish",
                        "session_id": session_id,
                        "job_token": job_token,
                        "reason": "session_or_revision_changed",
                    },
                )
                return
            registered_glb_adopted = True
        completed_at = time.perf_counter()
        execution_ms = max(0.0, (completed_at - t_start) * 1000.0)
        segmented_glb_timings = {}
        raw_segmented_timings = build_cache.get("_segmented_glb_timings")
        if isinstance(raw_segmented_timings, dict):
            for timing_name in (
                "downsample_s",
                "unique_s",
                "merge_s",
                "mask_build_s",
                "mesh_loop_s",
                "backing_s",
                "canvas_bounds_s",
                "export_s",
                "total_s",
            ):
                try:
                    timing_value = float(raw_segmented_timings.get(timing_name))
                except (TypeError, ValueError):
                    continue
                if math.isfinite(timing_value) and timing_value >= 0.0:
                    segmented_glb_timings[timing_name] = round(timing_value, 6)
        log.info(
            "GLB build completed",
            extra={
                "event": "converter_glb_completed",
                "session_id": session_id,
                "job_token": job_token,
                "duration_ms": round(execution_ms, 1),
                "queue_wait_ms": round(queue_wait_ms, 3),
                "execution_ms": round(execution_ms, 3),
                "segmented_glb_timings": segmented_glb_timings,
                "renderer": cache_updates.get("glb_renderer"),
                "fallback_reason": result.fallback_reason,
                "mesh_reused": build_cache.get("_glb_reused", False),
                "glb_url_set": cache_updates.get("glb_url") is not None,
            },
        )
    except TaskCancelled:
        log.debug("Superseded GLB build stopped", extra={
            "event": "converter_glb_cancelled", "session_id": session_id, "job_token": job_token,
        })
    except Exception as exc:
        # Record the error so the status endpoint can surface it and the
        # frontend can stop polling. Do NOT re-raise — this is a detached
        # worker thread; propagation would only log at the ThreadPoolExecutor.
        # 记录到 cache 让前端 polling 得到 error 态并停止轮询；不重抛以免
        # 线程池打印无法关联的 Traceback。
        failure = _glb_failure(exc)
        log.warning(
            "GLB build failed",
            extra={
                "event": "converter_glb_build_failed",
                "session_id": session_id,
                "job_token": job_token,
                "request_id": failure["glb_failure"]["detail"]["request_id"],
                "error_type": type(exc).__name__,
                "error_message": str(exc),
            },
        )
        session_data = store.get(session_id)
        latest_cache = session_data.get("preview_cache") if session_data else None
        if latest_cache is None:
            return
        if (
            publication_revision_path is None
            or _cache_value(latest_cache, "glb_job_token") != job_token
            or _cache_publication_guard(latest_cache)
            != (publication_revision_path, expected_publication_revision)
        ):
            return
        failed_cache = _with_cache_metadata(
            latest_cache,
            {
                "glb_url": None,
                **failure,
                "glb_completed_at": time.time(),
            },
        )
        store.compare_and_set(
            session_id,
            "preview_cache",
            failed_cache,
            revision_path=publication_revision_path,
            expected_revision=expected_publication_revision,
        )
    finally:
        if registered_glb_id is not None and not registered_glb_adopted:
            registry.cleanup_file(registered_glb_id)
        elif (glb_path is not None or target_path is not None) and not registered_glb_adopted:
            _cleanup_unregistered_glb(
                glb_path or target_path,
                session_id=session_id,
                job_token=job_token,
                reason="preview_not_published",
            )


class _RegisteredGlb(NamedTuple):
    file_id: str
    url: str
    path: str


def resolve_registered_preview_glb(
    *,
    cache: dict,
    sid: str,
    registry: FileRegistry,
    include_previous: bool = False,
) -> _RegisteredGlb | None:
    """Return the current session-owned preview GLB URL and disk path."""

    glb_url = _cache_value(cache, "glb_url")
    if include_previous and not glb_url:
        glb_url = _cache_value(cache, "previous_glb_url")
    if not isinstance(glb_url, str) or not glb_url.strip():
        return None
    url_path = glb_url.split("?", 1)[0].rstrip("/")
    file_id = url_path.rsplit("/", 1)[-1] if "/api/files/" in url_path else ""
    if not file_id:
        return None

    entry = registry.get_entry(file_id)
    if entry is None or entry.get("session_id") != sid or entry.get("is_public") is False:
        return None

    resolved = registry.resolve(file_id)
    if resolved is None:
        return None
    preview_glb_path, _filename = resolved
    if not os.path.isfile(preview_glb_path):
        return None
    return _RegisteredGlb(file_id, glb_url, preview_glb_path)


def get_glb_status(cache: dict, sid: str, registry: FileRegistry) -> GlbStatus:
    """Translate a session's cache into the public GLB build status.

    Precedence / 状态优先级:
        - ``ready``   : ``cache['glb_url']`` resolves to a session-owned file.
        - ``error``   : ``cache['glb_error']`` is set or the publication is unavailable.
        - ``pending`` : a ``glb_job_token`` exists but no URL/error yet.
        - ``idle``    : no job has ever been scheduled for this cache.
    """

    state = _cache_state(cache)
    token = state.get("glb_job_token")
    url = state.get("glb_url")
    err = state.get("glb_error")
    if isinstance(url, str) and url:
        if resolve_registered_preview_glb(cache=cache, sid=sid, registry=registry):
            status = "ready"
        else:
            status = "error"
            err = _GLB_CACHE_UNAVAILABLE_MESSAGE
    elif isinstance(err, str) and err:
        status = "error"
    elif isinstance(token, str) and token:
        status = "pending"
    else:
        status = "idle"
    return {
        "status": status,
        "glb_url": url if status == "ready" else None,
        "job_token": token or None,
        "error": err if status == "error" else None,
        "requested_renderer": _requested_renderer(state) if status != "idle" else None,
        "renderer": state.get("glb_renderer") if status == "ready" else None,
        "fallback_reason": state.get("glb_fallback_reason") if status == "ready" else None,
    }
