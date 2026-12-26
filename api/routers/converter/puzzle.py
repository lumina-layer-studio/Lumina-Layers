"""Converter puzzle routes.
图像转换拼图模式路由。

This module implements puzzle-layout overlay preview and puzzle piece export
for the converter workspace.
本模块实现图像转换工作区的拼图叠线预览与拼图导出。
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import pickle
import shutil
import tempfile
import uuid
from collections.abc import AsyncIterator
from concurrent.futures.process import BrokenProcessPool
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from PIL import Image
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from api.errors import internal_processing_error, preview_session_expired, to_http_exception
from api.project_export import revision_bytes
from api.dependencies import get_file_registry, get_session_store, get_worker_pool
from api.export_device_validation import validate_export_device_selection
from api.file_registry import FileRegistry
from api.preview_cache_artifacts import (
    get_preview_cache_metadata,
    hydrate_preview_cache,
    is_preview_cache_artifact_ref,
)
from api.schemas.converter import (
    ConvertGenerateRequest,
    ModelingMode,
    PuzzleGenerateRequest,
    PuzzleLayoutPreviewRequest,
)
from api.schemas.responses import PuzzleGenerateResponse, PuzzleLayoutPreviewResponse
from api.selection_state import unpack_applied_region_mask
from api.session_store import SessionStore
from api.structured_logging import get_logger
from api.worker_pool import WorkerPoolManager
from api.workers.converter_workers import (
    _batch_extract_slots_from_3mf,
    _submit_puzzle_worker,
)
from config import ModelingMode as CoreModelingMode
from config import LUTMetadata, MIN_PRINTABLE_ALPHA, TEMP_DIR, get_printer_profile, get_source_kind
from core.errors import CloisonneSolidError
from core.outline_geometry import outline_pixels, outline_widths
from core.preview_analysis_cache import REQUIRED_PREVIEW_ANALYSIS_REUSE
from core.projects.export import embed_project_in_generated_file
from .export_materials import require_material_selection
from core.puzzle import (
    PuzzleLayout,
    PuzzleLayoutConfig,
    PuzzlePiece,
    build_puzzle_layout,
    export_piece_boundary_geometry,
    puzzle_frame_mask,
    puzzle_source_outline,
    rasterize_piece_mask,
    render_assembly_overview,
    render_puzzle_overlay,
    resolve_puzzle_mask_geometry,
)
from core.puzzle_3mf import (
    PuzzlePiece3MFSource,
    assemble_puzzle_3mf,
)
from core.material_dynamic_solver import (
    DynamicMaterialCandidateError,
    DynamicMaterialSolverError,
)
from utils.puzzle_plates import MAX_NATIVE_PLATES, puzzle_plate_limit_error
from utils.bambu_3mf_writer import read_export_warnings
from utils.fatcat_metadata import select_metadata_target
from utils.merged_bambu_3mf_writer import MaterialSlot as WriterMaterialSlot, MergedWriteError
from .export_inputs import ExportInputs, await_input_consumer
from .wire_map_assets import pin_session_wire_map
from .generation_params import build_common_generation_params, validate_tiled_wire_source

from .common import (
    BATCH_DOWNLOAD_TTL_SECONDS,
    LUT_DATA_UNAVAILABLE_DETAIL,
    PREVIEW_CACHE_INVALID_DETAIL,
    PREVIEW_CACHE_UNAVAILABLE_DETAIL,
    RECIPE_OVERRIDE_APPLIED_MASKS_KEY,
    ROUTER_HANDLED_ERRORS,
    SOURCE_IMAGE_UNAVAILABLE_DETAIL,
    _apply_svg_preview_raster_mode,
    _handle_core_error,
    _require_session,
    _resolve_session_dynamic_material_settings,
    _resolve_material_backing_index,
    _validate_unique_dynamic_material_selection,
    _validate_material_archive_relief_minimum_height,
)
from .generate import (
    _EXPORT_INPUT_ERRORS,
    _assert_editor_snapshot_current,
    _can_reuse_preview_analysis,
    _capture_generation_snapshot,
    _preview_analysis_params_match,
    _resolve_effective_cached_layer_settings,
    _resolve_recipe_overrides,
    _serialize_recipe_override_for_worker,
)

router = APIRouter()
log = get_logger(__name__)
_PUZZLE_WORKER_PIXELS_PER_MM = 10.0
_PUZZLE_TOTAL_CUT_CLEARANCE_MM = 0.1
_PUZZLE_BOUNDARY_INSET_MM = _PUZZLE_TOTAL_CUT_CLEARANCE_MM / 2.0
_PUZZLE_ASSEMBLY_FAILED_DETAIL = (
    "Puzzle 3MF assembly failed. The generated pieces could not be "
    "combined into a downloadable file. Try generating the puzzle again."
)
_MATERIAL_PUZZLE_ANALYSIS_UNAVAILABLE_DETAIL = (
    "Material puzzle preview analysis is incomplete or inconsistent. "
    "Re-run preview before generating puzzle pieces."
)


@dataclass(frozen=True)
class PuzzlePieceWorkerAssets:
    """Raster inputs for one puzzle worker, kept in one typed container.
    单个拼图 worker 的栅格输入，统一放在强类型容器中。

    Material generation additionally carries the cropped authority
    arrays from the confirmed preview. Keeping these fields together avoids
    positional tuple mistakes that could pair a matrix with another piece.
    耗材生成还携带来自已确认预览的裁切权威数组。将这些字段放在一起可避免
    位置元组错配，例如把一个拼图块的矩阵配给另一个拼图块。
    """

    bbox_px: tuple[int, int, int, int]
    rgba: np.ndarray
    matched_rgb: np.ndarray
    boundary_payload: dict[str, Any]
    has_printable_cells: bool
    pixel_scale: float = 1.0 / _PUZZLE_WORKER_PIXELS_PER_MM
    boundary_cells: np.ndarray | None = None
    mask_solid: np.ndarray | None = None
    quantized_image: np.ndarray | None = None
    material_matrix: np.ndarray | None = None
    backing_mask: np.ndarray | None = None


class _PuzzleLayoutPreviewBody(BaseModel):
    """Wrapper combining session_id with puzzle preview parameters.
    将 ``session_id`` 与拼图预览参数组合在一起的请求模型。
    """

    session_id: str
    params: PuzzleLayoutPreviewRequest


class _PuzzleGenerateBody(BaseModel):
    """Wrapper combining session_id with puzzle generate parameters.
    将 ``session_id`` 与拼图生成参数组合在一起的请求模型。
    """

    session_id: str
    params: PuzzleGenerateRequest


@dataclass(frozen=True)
class _PuzzlePieceJob:
    """Detached inputs; constructing a job does not start a coroutine."""

    piece: PuzzlePiece
    image_path: str
    lut_path: str
    params: dict[str, Any]


def _require_puzzle_cache(
    session_data: dict[str, Any],
    *,
    fields: set[str],
) -> dict[str, Any]:
    """Load only the preview-cache fields needed by puzzle routes.

    只加载拼图路由实际需要的 preview-cache 字段。
    """
    cache = session_data.get("preview_cache")
    if cache is None:
        raise preview_session_expired(PREVIEW_CACHE_UNAVAILABLE_DETAIL)
    if not isinstance(cache, dict):
        raise preview_session_expired(PREVIEW_CACHE_INVALID_DETAIL)
    if not is_preview_cache_artifact_ref(cache):
        return cache

    loaded = get_preview_cache_metadata(cache)
    try:
        loaded.update(
            hydrate_preview_cache(
                cache,
                fields=fields,
                mmap_mode="r",
            )
        )
    except (OSError, ValueError, TypeError, KeyError, EOFError) as exc:
        raise preview_session_expired('Puzzle preview cache is unavailable. Re-run preview before using puzzle mode.') from exc
    return loaded


def _require_material_puzzle_analysis(
    cache: dict[str, Any],
    *,
    layer_count: int | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return validated preview recipes for fixed and dynamic material puzzles.
    返回已校验的固定层数及动态层数耗材拼图预览配方。

    Piece generation must not fall back to solving from RGB. The
    preview matrix can encode accepted manual recipes and virtual materials,
    so every source array has to be present, aligned, and at the preview's
    physical layer depth before any worker is scheduled.
    拼图生成不能退回为根据 RGB 重算。预览矩阵可能编码已确认的手工配方和
    虚拟耗材，因此在调度 worker 前，所有源数组必须存在、对齐，并且具有预览的
    物理层深。
    """

    matched_rgb = cache.get("matched_rgb")
    mask_solid = cache.get("mask_solid")
    quantized_image = cache.get("quantized_image")
    material_matrix = cache.get("material_matrix")
    if not all(
        isinstance(value, np.ndarray)
        for value in (matched_rgb, mask_solid, quantized_image, material_matrix)
    ):
        raise preview_session_expired(_MATERIAL_PUZZLE_ANALYSIS_UNAVAILABLE_DETAIL)
    if (
        matched_rgb.dtype != np.uint8
        or matched_rgb.ndim != 3
        or matched_rgb.shape[2] != 3
    ):
        raise preview_session_expired(_MATERIAL_PUZZLE_ANALYSIS_UNAVAILABLE_DETAIL)
    image_shape = matched_rgb.shape[:2]
    if (
        mask_solid.dtype != np.bool_
        or mask_solid.shape != image_shape
        or quantized_image.dtype != np.uint8
        or quantized_image.shape != matched_rgb.shape
        or not np.issubdtype(material_matrix.dtype, np.signedinteger)
        or material_matrix.ndim != 3
        or material_matrix.shape[:2] != image_shape
        or material_matrix.shape[2] <= 0
        or (layer_count is not None and material_matrix.shape[2] != layer_count)
    ):
        raise preview_session_expired(_MATERIAL_PUZZLE_ANALYSIS_UNAVAILABLE_DETAIL)
    return matched_rgb, mask_solid, quantized_image, material_matrix


def _get_source_rgba(cache: dict[str, Any]) -> np.ndarray:
    """Return the canonical raster source for puzzle cropping.
    返回用于拼图裁切的标准栅格源图。

    Args:
        cache: Preview cache stored in session. (Session 中保存的预览缓存)

    Returns:
        np.ndarray: RGBA image in preview pixel space. (预览像素空间中的 RGBA 图像)

    Raises:
        ValueError: If required preview cache keys are missing. (缺少所需预览缓存键时抛出)
    """

    preview_rgba = cache.get("preview_rgba")
    if isinstance(preview_rgba, np.ndarray) and preview_rgba.ndim == 3 and preview_rgba.shape[2] == 4:
        return preview_rgba.astype(np.uint8, copy=False)

    matched_rgb = cache.get("matched_rgb")
    mask_solid = cache.get("mask_solid")
    if matched_rgb is None or mask_solid is None:
        raise ValueError("Preview cache missing matched_rgb or mask_solid for puzzle mode.")

    h_px, w_px = matched_rgb.shape[:2]
    source_rgba = np.zeros((h_px, w_px, 4), dtype=np.uint8)
    source_rgba[mask_solid, :3] = matched_rgb[mask_solid]
    source_rgba[mask_solid, 3] = 255
    return source_rgba


def _get_layout_dimensions(
    cache: dict[str, Any],
    request: PuzzleLayoutPreviewRequest,
) -> tuple[int, int, float, float]:
    """Resolve preview and physical dimensions for puzzle layout.
    解析拼图布局所需的预览尺寸与物理尺寸。
    """

    matched_rgb = cache.get("matched_rgb")
    if matched_rgb is None or matched_rgb.ndim != 3:
        raise ValueError("Preview cache missing matched_rgb for puzzle layout.")

    height_px, width_px = matched_rgb.shape[:2]
    if height_px <= 0 or width_px <= 0:
        raise ValueError("Preview cache dimensions are invalid for puzzle layout.")

    total_height_mm = float(request.target_height_mm)
    total_width_mm = total_height_mm * (width_px / max(height_px, 1))
    return width_px, height_px, total_width_mm, total_height_mm


def _get_mask_identity(mask_solid: np.ndarray | None) -> str | bytes:
    """Compare the exact packed solid mask.
    直接比较当前实体蒙版的完整压缩数据。
    """

    if mask_solid is None:
        return "none"
    solid_mask = np.asarray(mask_solid, dtype=bool)
    if solid_mask.size == 0 or np.all(solid_mask):
        return "full-rect"
    packed = np.packbits(solid_mask, axis=None)
    return packed.tobytes()


def _puzzle_footprint(cache: dict[str, Any]) -> np.ndarray | None:
    """The structural footprint can include backing where no color was deposited."""
    footprint = cache.get("backing_mask")
    if footprint is None:
        footprint = cache.get("mask_solid")
    return footprint


def _build_layout_cache_key(
    config: PuzzleLayoutConfig,
    boundary_key: tuple[Any, ...],
) -> tuple[Any, ...]:
    """Build a stable cache key for puzzle layout geometry.
    为拼图布局几何生成稳定缓存键。
    """

    return boundary_key + (
        round(config.total_width_mm, 6),
        round(config.total_height_mm, 6),
        config.style,
        config.sizing_mode,
        round(config.piece_width_mm, 6),
        round(config.piece_height_mm, 6),
        config.rows,
        config.cols,
        config.target_piece_count,
        config.seed,
        config.connector_style,
        round(config.irregularity_strength, 6),
        round(config.min_neck_width_mm, 6),
    )


def _build_overlay_cache_key(
    layout_cache_key: tuple[Any, ...],
    request: PuzzleLayoutPreviewRequest,
) -> tuple[Any, ...]:
    """Build a stable cache key for preview overlay images.
    为预览叠线图生成稳定缓存键。
    """

    return layout_cache_key + (bool(request.labels_enabled),)


def _build_layout_config(
    cache: dict[str, Any],
    request: PuzzleLayoutPreviewRequest,
) -> PuzzleLayoutConfig:
    """Build the authoritative core layout configuration.
    构建唯一权威的核心拼图布局配置。
    """

    width_px, height_px, total_width_mm, total_height_mm = _get_layout_dimensions(cache, request)
    footprint = _puzzle_footprint(cache)
    if footprint is not None and (
        not isinstance(footprint, np.ndarray) or footprint.shape != (height_px, width_px)
    ):
        raise ValueError("Puzzle footprint must match the preview dimensions.")

    return PuzzleLayoutConfig(
        width_px=width_px,
        height_px=height_px,
        total_width_mm=total_width_mm,
        total_height_mm=total_height_mm,
        style=request.puzzle_style.value,
        sizing_mode=request.sizing_mode.value,
        piece_width_mm=request.piece_width_mm,
        piece_height_mm=request.piece_height_mm,
        rows=request.rows,
        cols=request.cols,
        target_piece_count=request.target_piece_count,
        seed=request.seed,
        connector_style=request.connector_style.value,
        irregularity_strength=request.irregularity_strength,
        min_neck_width_mm=request.min_neck_width_mm,
        solid_mask=footprint,
    )


def _resolve_layout(
    *,
    session_data: dict[str, Any],
    cache: dict[str, Any],
    request: PuzzleLayoutPreviewRequest,
    store: SessionStore,
    session_id: str,
) -> tuple[PuzzleLayout, tuple[Any, ...]]:
    """Resolve and cache the authoritative puzzle layout.
    解析并缓存权威拼图布局。
    """

    config = _build_layout_config(cache, request)
    boundary_key = (config.width_px, config.height_px, _get_mask_identity(config.solid_mask))
    layout_cache_key = _build_layout_cache_key(config, boundary_key)
    cached_key = session_data.get("puzzle_layout_cache_key")
    cached_layout = session_data.get("puzzle_layout_cache")
    if cached_key == layout_cache_key and isinstance(cached_layout, PuzzleLayout):
        return cached_layout, layout_cache_key

    if session_data.get("puzzle_boundary_geometry_key") == boundary_key:
        geometry = session_data.get("puzzle_boundary_geometry")
    else:
        geometry = resolve_puzzle_mask_geometry(config)
        store.put(session_id, "puzzle_boundary_geometry_key", boundary_key)
        store.put(session_id, "puzzle_boundary_geometry", geometry)
    layout = build_puzzle_layout(replace(config, mask_geometry=geometry))
    store.put(session_id, "puzzle_layout_cache_key", layout_cache_key)
    store.put(session_id, "puzzle_layout_cache", layout)
    return layout, layout_cache_key


def _check_opaque_puzzle_plate_limit(
    layout: PuzzleLayout,
    source_rgba: np.ndarray,
    printer: str,
    *,
    pixel_scale: float = 1.0 / _PUZZLE_WORKER_PIXELS_PER_MM,
) -> None:
    if layout.actual_piece_count <= MAX_NATIVE_PLATES or not np.all(source_rgba[..., 3] == 255):
        return
    bed = get_printer_profile(printer)
    sx, sy = layout.total_width_mm / layout.width_px, layout.total_height_mm / layout.height_px
    # Keep only opaque interiors past the cutter clearance and a pixel
    # diagonal on both grids. Their sum is a lower bound on occupied area.
    inset = (_PUZZLE_BOUNDARY_INSET_MM + np.sqrt(2) * pixel_scale) / min(sx, sy) + np.sqrt(2)
    area = 0.
    for piece in layout.pieces:
        x0, y0, x1, y1 = piece.bbox_mm
        if x1 - x0 > bed.bed_width or y1 - y0 > bed.bed_depth:
            return  # The exact final footprint can report an oversized individual piece.
        interior = Polygon(piece.polygon_px, piece.holes_px).buffer(-inset)
        if interior.is_empty:
            return  # This piece might be skipped during printable-cell extraction.
        area += interior.area * sx * sy
    if area > bed.bed_width * bed.bed_depth:
        raise to_http_exception(puzzle_plate_limit_error(layout.actual_piece_count), "puzzle layout")


def _crop_piece_arrays(
    source_rgba: np.ndarray,
    matched_rgb: np.ndarray,
    bbox_px: tuple[int, int, int, int],
    local_mask: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Preserve the source alpha and clear artwork outside the piece."""
    x0, y0, x1, y1 = bbox_px
    rgba = source_rgba[y0:y1, x0:x1].copy()
    colors = matched_rgb[y0:y1, x0:x1].copy()
    outside = local_mask == 0
    rgba[outside] = 0
    colors[outside] = 0
    return rgba, colors


def _resolve_piece_worker_raster_size(
    piece: PuzzlePiece,
    modeling_mode: CoreModelingMode = CoreModelingMode.HIGH_FIDELITY,
    *,
    material_source: str | None = None,
) -> tuple[int, int, float]:
    """Resolve the exact raster size and pixel spacing the worker will rebuild for one piece.
    解析 worker 最终会为单个拼图块重建的精确光栅尺寸与像素间距。
    """
    from core.puzzle import resolve_puzzle_piece_raster_grid

    return resolve_puzzle_piece_raster_grid(
        piece,
        modeling_mode,
        material_source=material_source,
    )


def _resize_piece_array_nearest(array: np.ndarray, target_size: tuple[int, int]) -> np.ndarray:
    """Use one Pillow nearest-neighbor grid for RGB, masks, and recipe stacks."""

    target_w, target_h = (max(1, int(target_size[0])), max(1, int(target_size[1])))
    if array.ndim not in {2, 3}:
        raise ValueError("Puzzle worker asset must be a 2D or 3D array.")
    if array.shape[1] == target_w and array.shape[0] == target_h:
        return np.array(array, copy=True)

    # Resize coordinate indices instead of values: Pillow cannot represent
    # every recipe dtype, and all layers must use exactly the RGB sampling grid.
    x_indices = np.asarray(Image.fromarray(
        np.arange(array.shape[1], dtype=np.int32)[None, :],
    ).resize((target_w, 1), Image.Resampling.NEAREST))[0]
    y_indices = np.asarray(Image.fromarray(
        np.arange(array.shape[0], dtype=np.int32)[:, None],
    ).resize((1, target_h), Image.Resampling.NEAREST))[:, 0]
    return array[y_indices[:, None], x_indices[None, :]]


def _prepare_piece_worker_assets(
    source_rgba: np.ndarray,
    matched_rgb: np.ndarray,
    piece: PuzzlePiece,
    *,
    modeling_mode: CoreModelingMode = CoreModelingMode.HIGH_FIDELITY,
    material_source: str | None = None,
    backing_mask: np.ndarray | None = None,
    mask_solid: np.ndarray | None = None,
    quantized_image: np.ndarray | None = None,
    material_matrix: np.ndarray | None = None,
) -> PuzzlePieceWorkerAssets:
    """Prepare raster and boundary assets aligned to the worker grid.
    准备与 worker 栅格严格对齐的拼图块图像与边界资产。
    """

    bbox_px, local_mask = rasterize_piece_mask(piece)
    piece_rgba, piece_matched = _crop_piece_arrays(source_rgba, matched_rgb, bbox_px, local_mask)
    x0, y0, x1, y1 = bbox_px
    crop = np.s_[y0:y1, x0:x1]
    inside = local_mask.astype(bool, copy=False)
    target_w, target_h, pixel_scale = _resolve_piece_worker_raster_size(
        piece,
        modeling_mode,
        material_source=material_source,
    )
    target_size = (target_w, target_h)
    analysis_assets = (mask_solid, quantized_image, material_matrix)
    if any(asset is not None for asset in analysis_assets) and not all(
        asset is not None for asset in analysis_assets
    ):
        raise ValueError("Material puzzle assets must be supplied together.")

    piece_mask: np.ndarray | None = None
    piece_quantized: np.ndarray | None = None
    piece_matrix: np.ndarray | None = None
    if all(asset is not None for asset in analysis_assets):
        piece_mask = mask_solid[crop] & inside
        piece_quantized = quantized_image[crop].copy()
        piece_matrix = material_matrix[crop].copy()
        piece_quantized[~piece_mask] = 0
        piece_matrix[~piece_mask] = -1
        piece_matched[~piece_mask] = 0

    piece_rgba = _resize_piece_array_nearest(piece_rgba, target_size)
    if piece_mask is not None:
        piece_mask = _resize_piece_array_nearest(piece_mask, target_size)
    piece_backing = (
        _resize_piece_array_nearest(backing_mask[crop].astype(bool, copy=False) & inside, target_size)
        if backing_mask is not None else None
    )
    footprint = piece_mask if piece_mask is not None else piece_rgba[..., 3] >= MIN_PRINTABLE_ALPHA
    if piece_backing is not None:
        footprint = footprint | piece_backing
    boundary_payload, has_printable_cells, boundary_cells = _resolve_piece_worker_boundary(
        piece, target_size, footprint, modeling_mode, pixel_scale=pixel_scale,
    )
    return PuzzlePieceWorkerAssets(
        bbox_px=bbox_px,
        rgba=piece_rgba,
        matched_rgb=_resize_piece_array_nearest(piece_matched, target_size),
        boundary_payload=boundary_payload,
        has_printable_cells=has_printable_cells,
        pixel_scale=pixel_scale,
        boundary_cells=boundary_cells,
        backing_mask=piece_backing,
        mask_solid=piece_mask,
        quantized_image=(
            _resize_piece_array_nearest(piece_quantized, target_size)
            if piece_quantized is not None
            else None
        ),
        material_matrix=(
            _resize_piece_array_nearest(piece_matrix, target_size)
            if piece_matrix is not None
            else None
        ),
    )


def _lut_piece_analysis(
    assets: PuzzlePieceWorkerAssets,
    matrix: np.ndarray,
    keys: np.ndarray,
    recipes: np.ndarray,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Reuse a crop only if every printable pixel maps to its cached recipe."""
    from core.pipeline.processing_ops.color_histogram import RGB_LOOKUP_BLOCK_PIXELS, pack_rgb24

    solid = assets.rgba[..., 3] >= MIN_PRINTABLE_ALPHA
    x0, y0, x1, y1 = assets.bbox_px
    h, w = solid.shape
    stacks = _resize_piece_array_nearest(matrix[y0:y1, x0:x1], (w, h))
    stacks[~solid] = -1
    block_height = max(1, RGB_LOOKUP_BLOCK_PIXELS // w)
    for y in range(0, h, block_height):
        rows = slice(y, y + block_height)
        visible = solid[rows]
        pixels = pack_rgb24(assets.matched_rgb[rows][visible])
        indices = np.searchsorted(keys, pixels)
        if np.any(indices == len(keys)) or not np.array_equal(keys[indices], pixels):
            return None
        if not np.array_equal(recipes[indices], stacks[rows][visible]):
            return None
    return solid, stacks


def _piece_frame_schedule(
    assets: PuzzlePieceWorkerAssets, cache: dict, request: ConvertGenerateRequest,
    grayscale: np.ndarray | None, params: dict,
) -> tuple[int, list[tuple[int, int]]] | None:
    """Measure only columns retained by the worker's final cut, including its inset fallback."""
    from core.mesh_generators import rasterize_boundary_geometry
    from core.print_layers import resolve_layer_height_mm
    from .relief import tiled_frame_schedule

    h, w = assets.rgba.shape[:2]
    cells = assets.boundary_cells
    if cells is None:
        boundary = assets.boundary_payload
        cells = rasterize_boundary_geometry(
            Polygon(boundary["polygon_px"], boundary["holes_px"]), width_px=w, height_px=h,
        )
    matrix = assets.material_matrix
    solid = assets.mask_solid
    if matrix is None:
        if cache.get("material_matrix") is None:
            raise preview_session_expired("Puzzle recipes are missing. Re-run preview before generating.")
        x0, y0, x1, y1 = assets.bbox_px
        matrix = _resize_piece_array_nearest(cache["material_matrix"][y0:y1, x0:x1], (w, h))
        solid = assets.rgba[..., 3] >= MIN_PRINTABLE_ALPHA
    grid = {
        "material_matrix": matrix, "matched_rgb": assets.matched_rgb,
        "mask_solid": solid & cells, "material_source": params.get("material_source"),
        "backing_mask": None if assets.backing_mask is None else assets.backing_mask & cells,
    }
    return tiled_frame_schedule(
        grid, request, grayscale, resolve_layer_height_mm(params),
        global_max_height=params.get("relief_global_max_height"),
    )


def _resolve_piece_worker_boundary(
    piece: PuzzlePiece,
    raster_size: tuple[int, int],
    footprint: np.ndarray,
    modeling_mode: CoreModelingMode,
    *,
    pixel_scale: float = 1.0 / _PUZZLE_WORKER_PIXELS_PER_MM,
) -> tuple[dict[str, Any], bool, np.ndarray | None]:
    """Keep the cut clearance unless it removes every occupied mesh cell."""
    # On discrete voxel grids coarser than the 0.1 mm high-fidelity lattice
    # (such as 0.42 mm pixel mode), reserve half a cell diagonal along shared
    # cuts so adjacent square voxel cells never intrude across the seam.
    inset_px = max(
        _PUZZLE_BOUNDARY_INSET_MM / pixel_scale,
        float(np.hypot(0.5, 0.5)) if modeling_mode == CoreModelingMode.PIXEL else 0.0,
    )
    boundary = export_piece_boundary_geometry(
        piece,
        raster_size=raster_size,
        inset_px=inset_px,
    )
    has_footprint = bool(footprint.any())
    if not has_footprint:
        return boundary, False, None

    def rasterize(payload: dict[str, Any]) -> np.ndarray:
        from core.mesh_generators import rasterize_boundary_geometry

        geometry = Polygon(payload["polygon_px"], payload["holes_px"])
        return rasterize_boundary_geometry(
            geometry, width_px=raster_size[0], height_px=raster_size[1],
        )

    cells = rasterize(boundary)
    if (footprint & cells).any():
        return boundary, True, cells
    original = export_piece_boundary_geometry(piece, raster_size=raster_size)
    cells = rasterize(original)
    return original, bool((footprint & cells).any()), cells


def _prepare_piece_recipe_override_masks(
    *,
    region_masks: object,
    recipe_overrides: list[dict[str, object]] | None,
    piece: PuzzlePiece,
    source_shape: tuple[int, int],
    target_size: tuple[int, int],
    piece_solid_mask: np.ndarray,
) -> dict[str, np.ndarray]:
    """Crop persisted override masks onto one dynamic puzzle worker grid.
    将持久化的配方覆盖掩码裁切到一个动态拼图 worker 栅格。

    The copied material matrix is authoritative for the selected stacks, but
    S03 still needs these masks to rebuild the matching virtual-material
    palette in the isolated worker process. Every declared override therefore
    needs a source-sized mask; silently omitting one can leave an out-of-range
    material index in the matrix without its colour definition.
    已复制的材料矩阵是所选堆栈的权威数据，但隔离 worker 内的 S03 仍需这些
    掩码来重建对应的虚拟耗材调色板。因此每个已声明覆盖都必须有与源图同尺寸的
    掩码；静默漏掉一个会让矩阵出现没有颜色定义的越界材料索引。
    """
    if not recipe_overrides:
        return {}
    if not isinstance(region_masks, dict):
        raise ValueError("material puzzle recipe override masks are unavailable")

    bbox_px, local_piece_mask = rasterize_piece_mask(piece)
    x0, y0, x1, y1 = bbox_px
    cropped_masks: dict[str, np.ndarray] = {}
    for item in recipe_overrides:
        region_id = str(item.get("region_id") or "").strip()
        if not region_id:
            raise ValueError("material puzzle recipe override is missing region_id")
        raw_mask = region_masks.get(region_id)
        if raw_mask is None:
            raise ValueError(
                f"material puzzle recipe override mask is missing for {region_id}"
            )
        mask = np.asarray(raw_mask, dtype=bool)
        if mask.shape != source_shape:
            raise ValueError(
                f"material puzzle recipe override mask for {region_id} has "
                f"shape {mask.shape}, expected {source_shape}"
            )
        piece_mask = np.array(mask[y0:y1, x0:x1], copy=True)
        piece_mask &= local_piece_mask.astype(bool, copy=False)
        piece_mask = _resize_piece_array_nearest(piece_mask, target_size)
        if piece_mask.shape != piece_solid_mask.shape:
            raise ValueError("dynamic puzzle override mask does not match worker grid")
        piece_mask &= np.asarray(piece_solid_mask, dtype=bool)
        if np.any(piece_mask):
            cropped_masks[region_id] = piece_mask
    return cropped_masks


def _save_png_array(path: Path, array: np.ndarray) -> str:
    Image.fromarray(array).save(path)
    return str(path)


def _save_npy_array(path: Path, array: np.ndarray) -> str:
    np.save(path, array, allow_pickle=False)
    return str(path)


def _snapshot_puzzle_lut(
    lut_path: str, work_dir: Path, session_paths: list[str],
    lut_metadata: LUTMetadata | dict | None,
) -> str:
    """Detach editable lookup files and project-owned dependencies from the session."""
    return ExportInputs(work_dir, session_paths).pin(
        lut_path, lut=True, editable=get_source_kind(lut_metadata) == "legacy_lookup",
    )


def _remove_temp_path(path: str | None) -> None:
    """Best-effort removal for route-local temp files not owned by a session."""

    if not path:
        return
    try:
        os.remove(path)
    except (FileNotFoundError, OSError):
        return


def _resolve_free_color_set(session_data: dict[str, Any], request: ConvertGenerateRequest) -> set[str] | None:
    free_color_set = session_data.get("free_color_set") or None
    if request.free_color_set is not None:
        free_color_set = set(request.free_color_set)
    return free_color_set


def _resolve_relief_global_max_height(
    session_data: dict[str, Any],
    request: ConvertGenerateRequest,
) -> float | None:
    if not request.enable_relief:
        return None

    height_mode = request.height_mode or "color"
    if height_mode == "color" and request.color_height_map:
        return max(request.color_height_map.values())

    if height_mode == "heightmap":
        heightmap_grayscale = session_data.get("heightmap_grayscale")
        if heightmap_grayscale is None:
            raise HTTPException(status_code=409, detail="Heightmap missing. Upload heightmap before puzzle generation.")
        return float(request.heightmap_max_height or 5.0)

    return None


async def _iter_puzzle_piece_results(
    jobs: list[_PuzzlePieceJob],
    *,
    pool: WorkerPoolManager,
) -> AsyncIterator[tuple[PuzzlePiece, dict[str, Any] | BaseException]]:
    """Run bounded batches and wait for their file writes before teardown."""

    batch_size = max(1, int(pool.max_workers))
    for start in range(0, len(jobs), batch_size):
        batch_jobs = jobs[start : start + batch_size]

        async def run_batch() -> list[dict[str, Any] | BaseException]:
            return await asyncio.gather(
                *(pool.submit(_submit_puzzle_worker, job.image_path, job.lut_path, job.params) for job in batch_jobs),
                return_exceptions=True,
            )

        results = await await_input_consumer(run_batch())

        # gather keeps input order even when workers finish out of order.
        for job, result in zip(batch_jobs, results):
            yield job.piece, result


@router.post("/puzzle-layout-preview", response_model=PuzzleLayoutPreviewResponse)
async def puzzle_layout_preview(
    body: _PuzzleLayoutPreviewBody,
    store: SessionStore = Depends(get_session_store),
    registry: FileRegistry = Depends(get_file_registry),
) -> PuzzleLayoutPreviewResponse:
    """Generate a transparent puzzle overlay aligned to the current preview.
    生成与当前预览对齐的透明拼图叠线。

    Args:
        body: Wrapper containing session ID and puzzle parameters.
            (包含 Session ID 与拼图参数的请求体)
        store: Session store dependency. (SessionStore 依赖)
        registry: File registry dependency. (FileRegistry 依赖)

    Returns:
        PuzzleLayoutPreviewResponse: Overlay resource and resolved layout summary.
            (包含叠线资源和解析结果摘要的响应)
    """

    session_data = _require_session(store, body.session_id)
    cache = _require_puzzle_cache(
        session_data,
        fields={"matched_rgb", "mask_solid", "backing_mask"},
    )

    try:
        layout, layout_cache_key = _resolve_layout(
            session_data=session_data,
            cache=cache,
            request=body.params,
            store=store,
            session_id=body.session_id,
        )
        overlay_cache_key = _build_overlay_cache_key(layout_cache_key, body.params)
        cached_overlay_key = session_data.get("puzzle_overlay_cache_key")
        cached_overlay_id = session_data.get("puzzle_overlay_file_id")
        overlay_id: str
        if (
            cached_overlay_key == overlay_cache_key
            and isinstance(cached_overlay_id, str)
            and registry.resolve(cached_overlay_id) is not None
        ):
            overlay_id = cached_overlay_id
        else:
            overlay = render_puzzle_overlay(
                layout,
                labels_enabled=body.params.labels_enabled,
                visibility_mask=_puzzle_footprint(cache),
            )
            overlay_buffer = io.BytesIO()
            overlay.save(overlay_buffer, format="PNG")
            overlay_id = registry.register_bytes(body.session_id, overlay_buffer.getvalue(), "puzzle_overlay.png")
            store.put(body.session_id, "puzzle_overlay_cache_key", overlay_cache_key)
            store.put(body.session_id, "puzzle_overlay_file_id", overlay_id)
    except _EXPORT_INPUT_ERRORS as exc:
        raise to_http_exception(exc, "Puzzle layout preview") from exc
    except ROUTER_HANDLED_ERRORS as exc:
        _handle_core_error(exc, "Puzzle layout preview")

    warnings = list(layout.warnings)
    log.info(
        "Puzzle layout preview generated",
        extra={
            "event": "converter_puzzle_layout_preview_done",
            "session_id": body.session_id,
            "piece_count": layout.actual_piece_count,
            "grid_cols": layout.cols,
            "grid_rows": layout.rows,
            "derived_piece_width_mm": layout.derived_piece_width_mm,
            "derived_piece_height_mm": layout.derived_piece_height_mm,
            "warning_count": len(warnings),
            "labels_enabled": body.params.labels_enabled,
        },
    )
    return PuzzleLayoutPreviewResponse(
        status="ok",
        message="Puzzle layout preview generated",
        overlay_url=f"/api/files/{overlay_id}",
        piece_count=layout.actual_piece_count,
        grid_cols=layout.cols,
        grid_rows=layout.rows,
        derived_piece_width_mm=layout.derived_piece_width_mm,
        derived_piece_height_mm=layout.derived_piece_height_mm,
        warnings=warnings,
    )


@router.post("/generate-puzzle", response_model=PuzzleGenerateResponse)
async def generate_puzzle(
    body: _PuzzleGenerateBody,
    store: SessionStore = Depends(get_session_store),
    registry: FileRegistry = Depends(get_file_registry),
    pool: WorkerPoolManager = Depends(get_worker_pool),
) -> PuzzleGenerateResponse:
    """Generate per-piece puzzle models and assemble them into one 3MF.
    逐块生成拼图模型，并组装为一个 3MF 文件。

    Args:
        body: Wrapper containing session ID and puzzle generate params.
            (包含 Session ID 与拼图生成参数的请求体)
        store: Session store dependency. (SessionStore 依赖)
        registry: File registry dependency. (FileRegistry 依赖)
        pool: Worker-pool dependency. (WorkerPoolManager 依赖)

    Returns:
        PuzzleGenerateResponse: Download URL and resolved grid summary.
            (包含下载地址与网格摘要的响应)
    """

    with tempfile.TemporaryDirectory(prefix="puzzle_pieces_", dir=TEMP_DIR) as work_dir:
        return await _generate_puzzle_in_workspace(
            body, store=store, registry=registry, pool=pool, work_dir=Path(work_dir),
        )


async def _generate_puzzle_in_workspace(
    body: _PuzzleGenerateBody,
    *,
    store: SessionStore,
    registry: FileRegistry,
    pool: WorkerPoolManager,
    work_dir: Path,
) -> PuzzleGenerateResponse:
    request = body.params
    generate_params = request.params
    validate_tiled_wire_source(generate_params)
    project_revision = revision_bytes(generate_params.project_revision_file_id, registry)
    (
        session_data,
        committed_content_revision,
        committed_selection_revision,
    ) = _capture_generation_snapshot(
        store,
        body.session_id,
        requested_revision=generate_params.editor_content_revision,
        requested_selection_revision=generate_params.selection_revision,
        revision_mismatch_detail=(
            "Visible content changed before puzzle generation started "
            "(editor content revision mismatch); "
            "refresh the editor state and try again."
        ),
    )
    custom_wire_params = pin_session_wire_map(generate_params, store, body.session_id, directory=work_dir)
    preview_cache_ref = session_data.get("preview_cache")
    material_selection = require_material_selection(generate_params, session_data)
    validate_export_device_selection(
        printer_id=generate_params.printer_id,
        slicer=generate_params.slicer,
        nozzle_size=generate_params.nozzle_size,
        device_profile_id=generate_params.device_profile_id,
        build_plate_id=generate_params.build_plate_id,
        custom_3mf_template_id=generate_params.custom_3mf_template_id,
    )
    metadata_target = select_metadata_target(
        slicer=generate_params.slicer,
        printer_id=generate_params.printer_id,
        nozzle_size=generate_params.nozzle_size,
        device_profile_id=generate_params.device_profile_id,
        build_plate_id=generate_params.build_plate_id,
    )
    if generate_params.enable_fridge_magnet:
        raise HTTPException(status_code=422, detail="Puzzle mode does not support fridge magnet cavities.")
    if generate_params.add_loop:
        raise HTTPException(status_code=422, detail="Puzzle mode does not support keychain loop generation.")
    if request.engrave_back_labels:
        raise HTTPException(
            status_code=422,
            detail="Puzzle back-label engraving is not implemented yet. Disable it before generating puzzle pieces.",
        )

    session_material_source = session_data.get("material_source", "lut")
    dynamic_material_settings = _resolve_session_dynamic_material_settings(
        session_data=session_data,
        request=generate_params,
        material_source=str(session_material_source or "lut"),
        # Puzzle vector requests are deliberately rasterized to high fidelity.
        native_svg_vector=False,
    )
    if (
        session_material_source == "material_archive"
        and dynamic_material_settings[0]
    ):
        _validate_unique_dynamic_material_selection(
            session_data.get("selected_materials") or []
        )

    widths = outline_widths(generate_params.model_dump())
    cache_fields = {"matched_rgb", "mask_solid", "backing_mask", "preview_rgba"}
    plan_relief_frame = (
        any(widths) and generate_params.enable_relief
        and (generate_params.height_mode == "heightmap" or bool(generate_params.color_height_map))
    )
    if plan_relief_frame:
        cache_fields.add("material_matrix")
    if session_material_source == "material_archive":
        cache_fields.update({"quantized_image", "material_matrix"})
    cache = _require_puzzle_cache(session_data, fields=cache_fields)
    generate_params = _apply_svg_preview_raster_mode(generate_params, session_data, cache)
    height_mode = generate_params.height_mode or "color"
    _validate_material_archive_relief_minimum_height(
        enable_relief=generate_params.enable_relief,
        material_source=str(session_material_source or "lut"),
        height_mode=height_mode,
        color_height_map=generate_params.color_height_map,
        heightmap_max_height=generate_params.heightmap_max_height,
        layer_height_mm=generate_params.layer_height_mm,
        session_data=session_data,
        cache=cache,
        cache_ref=preview_cache_ref if isinstance(preview_cache_ref, dict) else None,
    )
    compensation_active = bool(
        generate_params.svg_hole_compensation_enabled
        or cache.get("svg_hole_compensation_enabled", False)
    )
    if session_material_source == "material_archive" or compensation_active:
        matches, _ = _preview_analysis_params_match(
            cache=cache,
            request=generate_params,
            core_modeling_mode=CoreModelingMode(generate_params.modeling_mode.value),
            session_material_source=str(session_material_source or "lut"),
            target_width_mm=generate_params.target_width_mm,
            # Recipe edits update the committed cache without rewriting the
            # original preview request kept on the session.
            preview_color_layers=cache.get("color_layers"),
            preview_layer_height_mm=cache.get("layer_height_mm"),
            compare_target_width=compensation_active,
        )
        if not matches:
            raise preview_session_expired('SVG hole compensation settings changed. Re-run preview before generating the puzzle.' if compensation_active else 'Puzzle image-analysis settings changed. Re-run preview before generating the puzzle.')
    material_puzzle_analysis: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None
    material_recipe_overrides: list[dict[str, object]] | None = None
    if session_material_source == "material_archive":
        preview_layer_count = (
            dynamic_material_settings[2]
            if dynamic_material_settings[0]
            else None
        )
        material_puzzle_analysis = _require_material_puzzle_analysis(
            cache,
            layer_count=preview_layer_count,
        )
        material_recipe_overrides = _resolve_recipe_overrides(
            session_data,
            generate_params,
        )

    image_path: str | None = session_data.get("image_path")
    lut_path: str | None = session_data.get("lut_path")
    if not image_path or not os.path.exists(image_path):
        raise preview_session_expired(SOURCE_IMAGE_UNAVAILABLE_DETAIL)
    if session_material_source == "material_archive":
        lut_path = "__material_archive__"
    elif not lut_path or not os.path.exists(lut_path):
        raise preview_session_expired(LUT_DATA_UNAVAILABLE_DETAIL)

    try:
        layout, _layout_cache_key = _resolve_layout(
            session_data=session_data,
            cache=cache,
            request=request,
            store=store,
            session_id=body.session_id,
        )
        source_rgba = _get_source_rgba(cache)
        matched_rgb = cache.get("matched_rgb")
        if matched_rgb is None:
            raise ValueError("Preview cache missing matched_rgb for puzzle generation.")
    except _EXPORT_INPUT_ERRORS as exc:
        raise to_http_exception(exc, "Puzzle generation setup") from exc
    except ROUTER_HANDLED_ERRORS as exc:
        _handle_core_error(exc, "Puzzle generation setup")

    if (
        material_puzzle_analysis is not None
        and source_rgba.shape[:2] != material_puzzle_analysis[0].shape[:2]
    ):
        raise preview_session_expired(_MATERIAL_PUZZLE_ANALYSIS_UNAVAILABLE_DETAIL)

    core_modeling_mode = (
        CoreModelingMode.HIGH_FIDELITY
        if generate_params.modeling_mode == ModelingMode.VECTOR
        else CoreModelingMode(generate_params.modeling_mode.value)
    )
    if custom_wire_params and material_puzzle_analysis is None and metadata_target.slicer_id in {"BambuStudio", "OrcaSlicer"}:
        from core.puzzle import puzzle_piece_pixel_scale

        _check_opaque_puzzle_plate_limit(
            layout,
            source_rgba,
            generate_params.printer_id,
            pixel_scale=puzzle_piece_pixel_scale(
                core_modeling_mode,
                material_source=str(session_material_source or "lut"),
            ),
        )

    free_color_set = _resolve_free_color_set(session_data, generate_params)
    relief_global_max_height = _resolve_relief_global_max_height(session_data, generate_params)
    common_worker_params = build_common_generation_params(generate_params)
    source_frames: dict[tuple[int, int, float], BaseGeometry] = {}
    if material_puzzle_analysis is None:
        color_layers, layer_height_mm = _resolve_effective_cached_layer_settings(
            cache=cache,
            request=generate_params,
            preview_color_layers=cache.get("color_layers"),
            preview_layer_height_mm=cache.get("layer_height_mm"),
        )
        common_worker_params.update(color_layers=color_layers, layer_height_mm=layer_height_mm)

    heightmap_grayscale = session_data.get("heightmap_grayscale")
    frame_top = 0
    frame_faces: set[tuple[int, int]] = set()

    warnings = list(layout.warnings)

    sid = body.session_id
    base_name = os.path.splitext(os.path.basename(image_path))[0] or "puzzle"
    selected_materials = (
        list(session_data.get("selected_materials") or [])
        if session_material_source == "material_archive"
        else []
    )
    # All piece inputs below come from the detached session/cache snapshot.
    # Reject a generation that became stale while layout and asset inputs were
    # being assembled, before the first worker is submitted.
    _assert_editor_snapshot_current(
        store,
        body.session_id,
        committed_content_revision,
        expected_selection_revision=committed_selection_revision,
    )
    materials_dir = session_data.get("project_materials_dir")
    try:
        if material_puzzle_analysis is None:
            lut_path = _snapshot_puzzle_lut(
                lut_path, work_dir, store.get_temp_file_paths(sid), cache.get("lut_metadata"),
            )
        elif materials_dir is not None:
            materials_dir = str(shutil.copytree(materials_dir, work_dir / "materials"))
    except (OSError, ValueError) as exc:
        log.warning(
            "Puzzle input snapshot failed",
            extra={
                "event": "converter_puzzle_snapshot_failed",
                "session_id": sid,
                "error_type": type(exc).__name__,
                "error_message": str(exc),
            },
        )
        raise preview_session_expired("Puzzle color resources are unavailable. Re-run preview before generating.") from exc

    lut_analysis = None
    can_reuse, _ = _can_reuse_preview_analysis(
        cache=cache,
        cache_ref=preview_cache_ref if is_preview_cache_artifact_ref(preview_cache_ref) else None,
        request=generate_params,
        core_modeling_mode=core_modeling_mode,
        session_material_source=session_material_source,
        replacement_regions=generate_params.replacement_regions or session_data.get("replacement_regions"),
        recipe_overrides=generate_params.recipe_overrides or session_data.get("recipe_overrides"),
        free_color_set=free_color_set,
        preview_color_layers=cache.get("color_layers"),
        preview_layer_height_mm=cache.get("layer_height_mm"),
    )
    if can_reuse and not (generate_params.model_enable or generate_params.model_only):
        from core.pipeline.processing_ops.color_histogram import pack_rgb24
        from core.pipeline.processing_ops.lut_loader import load_lut

        matrix = _require_puzzle_cache(session_data, fields={"material_matrix"})["material_matrix"]
        if (
            isinstance(matrix, np.ndarray) and matrix.ndim == 3
            and np.issubdtype(matrix.dtype, np.signedinteger)
            and matrix.shape[:2] == matched_rgb.shape[:2] == source_rgba.shape[:2]
            and np.array_equal(cache["mask_solid"], source_rgba[..., 3] >= MIN_PRINTABLE_ALPHA)
        ):
            lut = load_lut(
                lut_path, generate_params.color_mode.value,
                color_layers=color_layers, layer_height_mm=layer_height_mm,
            )
            # S02 breaks CAM16-UCS ties by RGB and row order, S03 uses the raw
            # KDTree result. Exclude ambiguous colours before cropping tiles.
            _, first, counts = np.unique(lut["lut_ucs"], axis=0, return_index=True, return_counts=True)
            unique_rows = first[counts == 1]
            keys = pack_rgb24(lut["lut_rgb"][unique_rows])
            order = np.argsort(keys)
            lut_analysis = matrix, keys[order], lut["ref_stacks"][unique_rows[order]]

    piece_jobs: list[_PuzzlePieceJob] = []
    skipped_transparent_count = 0
    skipped_cells_count = 0

    log.info(
        "Puzzle generation started",
        extra={
            "event": "converter_puzzle_generate_init",
            "session_id": sid,
            "piece_count": layout.actual_piece_count,
            "grid_cols": layout.cols,
            "grid_rows": layout.rows,
            "max_workers": int(pool.max_workers),
            "material_source": session_material_source,
        },
    )

    for piece in layout.pieces:
        analysis_asset_kwargs: dict[str, np.ndarray] = {}
        if material_puzzle_analysis is not None:
            (
                _preview_matched_rgb,
                preview_mask_solid,
                preview_quantized_image,
                preview_material_matrix,
            ) = material_puzzle_analysis
            analysis_asset_kwargs = {
                "mask_solid": preview_mask_solid,
                "quantized_image": preview_quantized_image,
                "material_matrix": preview_material_matrix,
            }
        assets = _prepare_piece_worker_assets(
            source_rgba,
            matched_rgb,
            piece,
            modeling_mode=core_modeling_mode,
            material_source=str(session_material_source or "lut"),
            backing_mask=cache.get("backing_mask"),
            **analysis_asset_kwargs,
        )
        if not assets.has_printable_cells:
            has_backing = assets.backing_mask is not None and assets.backing_mask.any()
            if has_backing or np.any(assets.rgba[..., 3] >= MIN_PRINTABLE_ALPHA):
                skipped_cells_count += 1
            else:
                skipped_transparent_count += 1
            continue

        piece_prefix = f"puzzle_{piece.label}_"
        piece_image_path = _save_png_array(work_dir / f"{piece_prefix}source.png", assets.rgba)
        piece_matched_path = _save_npy_array(work_dir / f"{piece_prefix}colors.npy", assets.matched_rgb)
        piece_boundary_path = work_dir / f"{piece_prefix}boundary.json"
        piece_boundary_path.write_text(
            json.dumps(assets.boundary_payload), encoding="utf-8",
        )

        worker_params: dict[str, Any] = {
            **common_worker_params,
            # Apply printhead assignment and tower placement to the assembled plate.
            "external_spool_material": None,
            "enable_wipe_tower_auto_placement": False,
            "export_only_3mf_path": str(work_dir / f"piece-{piece.label}.3mf"),
            "target_width_mm": piece.bbox_mm[2] - piece.bbox_mm[0],
            "add_loop": False,
            "loop_pos": None,
            "loop_angle": 0.0,
            "loop_offset_x": 0.0,
            "loop_offset_y": 0.0,
            "loop_position_preset": None,
            "modeling_mode": core_modeling_mode,
            # Piece PNGs already contain the confirmed SVG compensation.
            "svg_hole_compensation_enabled": False,
            "replacement_regions": None,
            "height_mode": height_mode,
            "free_color_set": free_color_set,
            "matched_rgb_path": piece_matched_path,
            "piece_boundary_geometry_path": str(piece_boundary_path),
            "disable_material_dilation": True,
            "center_on_bed": False,
            "relief_global_max_height": relief_global_max_height,
            "material_dynamic_layer_count_enabled": dynamic_material_settings[0],
            "material_min_layer_count": dynamic_material_settings[1],
            "material_max_layer_count": dynamic_material_settings[2],
            "material_cam16_ucs_tolerance": dynamic_material_settings[3],
        }
        if any(widths):
            h, w = assets.rgba.shape[:2]
            outer, inner = (outline_pixels(width, assets.pixel_scale) for width in widths)
            key = (outer, inner, assets.pixel_scale)
            if key not in source_frames:
                source_frames[key] = puzzle_source_outline(
                    layout, outer * assets.pixel_scale, inner * assets.pixel_scale,
                )
            ring = puzzle_frame_mask(
                layout, piece, (w, h), max(outer, inner), source_outline=source_frames[key],
            )
            worker_params["frame_crop"] = {
                "label": piece.label,
                "path": _save_npy_array(work_dir / f"{piece_prefix}frame.npy", ring),
            }
        if assets.backing_mask is not None:
            worker_params["backing_mask_path"] = _save_npy_array(
                work_dir / f"{piece_prefix}backing.npy", assets.backing_mask,
            )
        if lut_analysis is not None:
            analysis = _lut_piece_analysis(assets, *lut_analysis)
            if analysis is not None:
                solid, stacks = analysis
                worker_params.update(
                    mask_solid_path=_save_npy_array(work_dir / f"{piece_prefix}solid.npy", solid),
                    material_matrix_path=_save_npy_array(work_dir / f"{piece_prefix}materials.npy", stacks),
                    reuse_preview_analysis=REQUIRED_PREVIEW_ANALYSIS_REUSE,
                    cached_raster_pixel_scale=assets.pixel_scale,
                )
        if material_puzzle_analysis is not None:
            if (
                assets.mask_solid is None
                or assets.quantized_image is None
                or assets.material_matrix is None
            ):
                raise RuntimeError("Material puzzle worker assets were not prepared.")
            worker_params.update(
                {
                    "mask_solid_path": _save_npy_array(
                        work_dir / f"{piece_prefix}solid.npy", assets.mask_solid,
                    ),
                    "quantized_image_path": _save_npy_array(
                        work_dir / f"{piece_prefix}quantized.npy", assets.quantized_image,
                    ),
                    "material_matrix_path": _save_npy_array(
                        work_dir / f"{piece_prefix}materials.npy", assets.material_matrix,
                    ),
                    "reuse_preview_analysis": REQUIRED_PREVIEW_ANALYSIS_REUSE,
                    "cached_raster_pixel_scale": assets.pixel_scale,
                }
            )
            if material_recipe_overrides:
                try:
                    # Committed overrides resolve ONLY to their applied-time
                    # snapshot when the session carries snapshot capability;
                    # a missing/invalid entry is an integrity failure and
                    # must not silently re-resolve from mutable live state.
                    # Live masks serve only legacy sessions without the
                    # snapshot key. _prepare_piece_recipe_override_masks keeps
                    # validating shape/source-grid compatibility per entry.
                    # 会话具备快照能力时，已提交覆盖只解析为 apply 时的快照；
                    # 缺失或校验失败属于完整性失败，绝不能从可变的实时选区
                    # 静默重解析。实时掩码仅服务没有快照键的旧会话。每个条目
                    # 的形状/栅格兼容性仍由
                    # _prepare_piece_recipe_override_masks 校验。
                    live_region_masks = session_data.get("selected_region_masks")
                    live_region_dict = (
                        dict(live_region_masks)
                        if isinstance(live_region_masks, dict)
                        else {}
                    )
                    applied_mask_snapshot = session_data.get(
                        RECIPE_OVERRIDE_APPLIED_MASKS_KEY
                    )
                    applied_snapshot_dict = (
                        applied_mask_snapshot
                        if isinstance(applied_mask_snapshot, dict)
                        else {}
                    )
                    has_snapshot_capability = (
                        RECIPE_OVERRIDE_APPLIED_MASKS_KEY in session_data
                    )
                    merged_region_masks: dict[str, np.ndarray] = {}
                    for override_item in material_recipe_overrides:
                        override_region_id = str(
                            override_item.get("region_id") or ""
                        ).strip()
                        if not override_region_id:
                            raise ValueError(
                                "material puzzle recipe override is missing region_id"
                            )
                        if override_region_id in merged_region_masks:
                            continue
                        if has_snapshot_capability:
                            snapshot_entry = unpack_applied_region_mask(
                                applied_snapshot_dict.get(override_region_id)
                            )
                            if snapshot_entry is None:
                                raise ValueError(
                                    f"material puzzle committed recipe override "
                                    f"mask is missing or invalid: {override_region_id}"
                                )
                            merged_region_masks[override_region_id] = snapshot_entry
                        elif isinstance(
                            live_region_dict.get(override_region_id), np.ndarray
                        ):
                            merged_region_masks[override_region_id] = live_region_dict[
                                override_region_id
                            ]
                    piece_override_masks = _prepare_piece_recipe_override_masks(
                        region_masks=merged_region_masks,
                        recipe_overrides=material_recipe_overrides,
                        piece=piece,
                        source_shape=material_puzzle_analysis[1].shape,
                        target_size=(assets.mask_solid.shape[1], assets.mask_solid.shape[0]),
                        piece_solid_mask=assets.mask_solid,
                    )
                except (TypeError, ValueError) as exc:
                    raise preview_session_expired("Material puzzle recipe-override analysis is incomplete. "
                            "Re-run preview before generating puzzle pieces.") from exc
                worker_params["recipe_overrides"] = [
                    _serialize_recipe_override_for_worker(item)
                    for item in material_recipe_overrides
                ]
                if piece_override_masks:
                    masks_path = work_dir / f"{piece_prefix}override_masks.pkl"
                    with masks_path.open("wb") as handle:
                        pickle.dump(piece_override_masks, handle, protocol=pickle.HIGHEST_PROTOCOL)
                    worker_params["recipe_override_masks_path"] = str(masks_path)
                elif np.any(
                    assets.material_matrix[np.asarray(assets.mask_solid, dtype=bool)]
                    >= len(selected_materials)
                ):
                    raise preview_session_expired("Material puzzle virtual-material metadata is incomplete. "
                            "Re-run preview before generating puzzle pieces.")
            elif np.any(
                assets.material_matrix[np.asarray(assets.mask_solid, dtype=bool)]
                >= len(selected_materials)
            ):
                raise preview_session_expired("Material puzzle virtual-material metadata is unavailable. "
                        "Re-run preview before generating puzzle pieces.")
        if session_material_source == "material_archive":
            worker_params["materials_dir"] = materials_dir
            worker_params["material_source"] = "material_archive"
            worker_params["selected_materials"] = selected_materials
            # A committed manual recipe can extend the matrix beyond the
            # original preview request's fixed layer count.
            worker_params["material_layer_count"] = assets.material_matrix.shape[2]
            worker_params["material_layer_height_mm"] = cache.get("layer_height_mm")
            worker_params["material_grid_resolution"] = session_data.get(
                "material_grid_resolution"
            )
            requested_backing_index = (
                generate_params.material_backing_material_index
                if generate_params.material_backing_material_index is not None
                else session_data.get("material_backing_material_index")
            )
            worker_params["material_backing_material_index"] = _resolve_material_backing_index(
                selected_materials,
                requested_backing_index,
            )
        log.debug(
            "Puzzle hybrid boundary enabled",
            extra={
                "event": "converter_puzzle_hybrid_boundary_enabled",
                "session_id": sid,
                "piece_label": piece.label,
            },
        )

        if custom_wire_params:
            x0, y0, x1, y1 = assets.bbox_px
            h, w = source_rgba.shape[:2]
            worker_params.update(custom_wire_params, cloisonne_tiled_export=True, cloisonne_wire_map_box=(x0/w, y0/h, x1/w, y1/h))

        piece_heightmap = None
        if generate_params.enable_relief and height_mode == "heightmap":
            if heightmap_grayscale is None:
                raise HTTPException(status_code=409, detail="Heightmap missing. Upload heightmap before puzzle generation.")
            x0, y0, x1, y1 = assets.bbox_px
            piece_heightmap = np.array(heightmap_grayscale[y0:y1, x0:x1], copy=True)
            piece_heightmap = _resize_piece_array_nearest(
                piece_heightmap,
                (assets.rgba.shape[1], assets.rgba.shape[0]),
            )
            worker_params["heightmap_path"] = _save_png_array(
                work_dir / f"{piece_prefix}heightmap.png", piece_heightmap,
            )

        if plan_relief_frame:
            schedule = _piece_frame_schedule(assets, cache, generate_params, piece_heightmap, worker_params)
            if schedule is not None:
                top, intervals = schedule
                frame_top = max(frame_top, top)
                frame_faces.update(intervals)

        # All worker arguments are paths, scalars, and per-piece dicts. Copy
        # the dict before enqueueing so a later session edit cannot mutate an
        # already-bound puzzle piece request.
        piece_jobs.append(
            _PuzzlePieceJob(
                piece=piece,
                image_path=piece_image_path,
                lut_path=lut_path,
                params=deepcopy(worker_params),
            )
        )

    if frame_top:
        # Every exported piece shares the same bands, even if the peak lies on a neighbour.
        schedule = (frame_top, sorted(frame_faces))
        for job in piece_jobs:
            job.params["frame_crop"]["schedule"] = schedule

    if skipped_transparent_count:
        warnings.append(
            f"Skipped {skipped_transparent_count} fully transparent puzzle pieces."
        )
    if skipped_cells_count:
        warnings.append(
            f"Skipped {skipped_cells_count} puzzle pieces without printable cells."
        )

    successful_entries: list[tuple[PuzzlePiece, str, bool, float]] = []
    errors: list[str] = []
    async for piece, result in _iter_puzzle_piece_results(piece_jobs, pool=pool):
        try:
            if isinstance(result, BaseException):
                raise result
            threemf_path = result.get("threemf_path")
            if threemf_path and os.path.exists(threemf_path):
                x_mirrored = result.get("x_mirrored")
                mirror_span_mm = result.get("mirror_span_mm")
                if (
                    not isinstance(x_mirrored, bool)
                    or not isinstance(mirror_span_mm, (int, float))
                    or not np.isfinite(float(mirror_span_mm))
                    or float(mirror_span_mm) <= 0.0
                ):
                    errors.append(
                        f"{piece.label}: export transform metadata unavailable"
                    )
                else:
                    successful_entries.append(
                        (
                            piece,
                            threemf_path,
                            x_mirrored,
                            float(mirror_span_mm),
                        )
                    )
            else:
                status_msg = result.get("status_msg", "unknown")
                errors.append(f"{piece.label}: {status_msg}")
        except asyncio.TimeoutError as exc:
            errors.append(f"{piece.label}: {exc or type(exc).__name__}")
        except (DynamicMaterialCandidateError, DynamicMaterialSolverError) as exc:
            _handle_core_error(exc, "puzzle piece generation")
        except CloisonneSolidError as exc:
            error = to_http_exception(exc, "puzzle piece geometry")
            error.detail.update(piece=piece.label, message=f"拼块 / Piece {piece.label} · {exc.detail}")
            raise error from exc
        except _EXPORT_INPUT_ERRORS as exc:
            raise to_http_exception(exc, "puzzle piece layout") from exc
        except BrokenProcessPool as exc:
            log.exception(
                "Puzzle worker process failed",
                extra={
                    "event": "converter_puzzle_generate_failed",
                    "session_id": sid,
                    "stage": "generate_piece",
                    "piece_label": piece.label,
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                },
            )
            raise to_http_exception(exc, "puzzle") from exc
        except ROUTER_HANDLED_ERRORS as exc:
            errors.append(f"{piece.label}: {exc}")

    if errors:
        log.error(
            "Puzzle piece generation failed",
            extra={
                "event": "converter_puzzle_generate_failed",
                "session_id": sid,
                "stage": "generate_piece",
                "error_type": "puzzle_piece_generation_failed",
                "error_message": "; ".join(errors[:5]),
            },
        )
        raise internal_processing_error("puzzle", "; ".join(errors[:5]))

    if not successful_entries:
        raise HTTPException(
            status_code=422,
            detail="Puzzle generation produced no printable pieces.",
        )

    _assert_editor_snapshot_current(
        store,
        body.session_id,
        committed_content_revision,
        expected_selection_revision=committed_selection_revision,
        allow_missing_session=True,
    )

    piece_sources = [
        PuzzlePiece3MFSource(
            label=piece.label,
            threemf_path=threemf_path,
            offset_x_mm=(
                layout.total_width_mm - piece.bbox_mm[0] - mirror_span_mm
                if x_mirrored
                else piece.bbox_mm[0]
            ),
            offset_y_mm=layout.total_height_mm - piece.bbox_mm[3],
        )
        for piece, threemf_path, x_mirrored, mirror_span_mm in successful_entries
    ]

    preview_colors = cache.get("preview_colors")
    slot_names = cache.get("slot_names")
    color_conf = cache.get("color_conf") or {}
    if preview_colors is None or slot_names is None:
        preview_colors = color_conf.get("preview")
        slot_names = color_conf.get("slots")
    slot_index_by_name = color_conf.get("map") or {
        name: index for index, name in enumerate(slot_names or [])
    }

    overview_buffer = io.BytesIO()
    render_assembly_overview(
        source_rgba,
        layout,
        labels_enabled=request.labels_enabled,
        visibility_mask=cache.get("backing_mask"),
    ).save(overview_buffer, format="PNG")
    overview_png_bytes = overview_buffer.getvalue()

    combined_3mf_path = str(work_dir / "combined.3mf")
    download_path: str | None = None
    combined_registered = False
    try:
        piece_slots = [
            tuple(
                WriterMaterialSlot(**slot)
                for slot in _batch_extract_slots_from_3mf(
                    piece_source.threemf_path,
                    target=metadata_target,
                )
            )
            for piece_source in piece_sources
        ]
        assemble_puzzle_3mf(
            piece_sources=piece_sources,
            piece_slots=piece_slots,
            output_path=combined_3mf_path,
            slot_names=slot_names,
            preview_colors=preview_colors,
            slot_index_by_name=slot_index_by_name,
            printer_id=generate_params.printer_id,
            nozzle_size=generate_params.nozzle_size,
            device_profile_id=generate_params.device_profile_id,
            build_plate_id=generate_params.build_plate_id,
            overview_png_bytes=overview_png_bytes,
            metadata_target=metadata_target,
            material_types={material["name"]: material["material_type"]
                            for material in material_selection["materials"]},
            **({"separate_print_positions": True} if custom_wire_params else {}),
            external_spool_material=generate_params.external_spool_material,
            native_filament_profiles={material["name"]: material["selected_profile_name"]
                                      for material in material_selection["materials"]
                                      if material["selected_profile_name"]},
            enable_wipe_tower_auto_placement=(
                generate_params.enable_wipe_tower_auto_placement
            ),
        )
        _assert_editor_snapshot_current(
            store,
            body.session_id,
            committed_content_revision,
            expected_selection_revision=committed_selection_revision,
            allow_missing_session=True,
        )
        for warning_code in read_export_warnings(
            combined_3mf_path
        ):
            if warning_code not in warnings:
                warnings.append(warning_code)
        if project_revision is not None:
            embed_project_in_generated_file(combined_3mf_path, project_revision)
        fd, download_path = tempfile.mkstemp(prefix="puzzle_", suffix=".3mf", dir=TEMP_DIR)
        os.close(fd)
        os.replace(combined_3mf_path, download_path)
        download_id = registry.register_path(
            str(uuid.uuid4()),
            download_path,
            filename=f"{base_name}_puzzle.3mf",
            ttl_seconds=BATCH_DOWNLOAD_TTL_SECONDS,
        )
        combined_registered = True
    except _EXPORT_INPUT_ERRORS as exc:
        raise to_http_exception(exc, "puzzle 3MF layout") from exc
    except (*ROUTER_HANDLED_ERRORS, MergedWriteError) as exc:
        log.error(
            "Puzzle 3MF assembly failed",
            exc_info=True,
            extra={
                "event": "converter_puzzle_assembly_failed",
                "session_id": sid,
                "stage": "assemble",
                "error_type": type(exc).__name__,
                "error_message": _PUZZLE_ASSEMBLY_FAILED_DETAIL,
            },
        )
        raise internal_processing_error("puzzle", str(exc).strip() or None) from exc
    finally:
        if not combined_registered:
            _remove_temp_path(download_path)

    log.info(
        "Puzzle 3MF generated",
        extra={
            "event": "converter_puzzle_generate_done",
            "session_id": sid,
            "piece_count": len(successful_entries),
            "grid_cols": layout.cols,
            "grid_rows": layout.rows,
            "warning_count": len(warnings),
            "skipped_transparent_count": skipped_transparent_count,
            "download_id": download_id,
        },
    )
    return PuzzleGenerateResponse(
        status="ok",
        message=f"Generated {len(successful_entries)} puzzle pieces into a single 3MF",
        download_url=f"/api/files/{download_id}",
        threemf_disk_path=download_path,
        piece_count=len(successful_entries),
        grid_cols=layout.cols,
        grid_rows=layout.rows,
        warnings=warnings,
        editor_content_revision=committed_content_revision,
        selection_revision=committed_selection_revision,
    )
