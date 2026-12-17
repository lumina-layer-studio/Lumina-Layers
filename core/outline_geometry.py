"""Grow the two sides of a silhouette without changing its original topology."""

from collections.abc import Mapping
import math

import cv2
import numpy as np

from shapely.geometry.base import BaseGeometry
from shapely.ops import polygonize, unary_union


def outline_widths(params: Mapping) -> tuple[float, float]:
    """Resolve physical widths. Older clients used one width for both sides."""
    outer = float(params.get("outline_width", 2.0)) if params.get("enable_outline") else 0.0
    enabled = params.get("enable_inner_outline")
    if enabled is None:
        return outer, outer
    return outer, float(params.get("inner_outline_width", 2.0)) if enabled else 0.0


def expand_outline(body: BaseGeometry, outer: float, inner: float, **options: str | float) -> BaseGeometry:
    """Classify bounded background faces before buffering, including nested islands."""
    expanded = body.buffer(outer, **options) if outer else body
    if outer == inner or body.is_empty or (body.geom_type == "Polygon" and not body.interiors):
        return expanded
    # Node the edges at shared vertices before polygonizing. Four point-touching
    # polygons can bound a face even when none has its own interior ring.
    edges = unary_union(body.boundary)
    voids = unary_union(list(polygonize(edges))).difference(body)
    if voids.is_empty:
        return expanded
    exterior = expanded.difference(voids)
    if not inner:
        return exterior
    return exterior.union(body.buffer(inner, **options).intersection(voids))


def dilate_raster_outline(
    mask_solid: np.ndarray,
    outline_width_px: int,
    inner_width_px: int | None = None,
) -> tuple[np.ndarray, int]:
    """Dilate a mask without clipping expansion at image boundaries.
    对掩码加边后膨胀，避免图像边界裁掉外扩区域。
    """
    pad = outline_width_px + 1
    mask_uint8 = mask_solid.astype(np.uint8) * 255
    padded_mask = cv2.copyMakeBorder(
        mask_uint8,
        pad,
        pad,
        pad,
        pad,
        cv2.BORDER_CONSTANT,
        value=0,
    )
    kernel = np.ones((3, 3), np.uint8)
    dilated_mask = cv2.dilate(
        padded_mask,
        kernel,
        iterations=outline_width_px,
    )
    if inner_width_px is None or inner_width_px == outline_width_px:
        return dilated_mask > 0, pad
    # Four-connected background matches diagonal contact between solid pixels.
    # Classify before growing so a narrow open notch stays exterior.
    exterior = padded_mask.copy()
    cv2.floodFill(exterior, None, (0, 0), 1, flags=4)
    holes = exterior == 0
    if holes.any():
        inner = cv2.dilate(padded_mask, kernel, iterations=inner_width_px) if inner_width_px else padded_mask
        dilated_mask[holes] = inner[holes]
    return dilated_mask > 0, pad


def outline_pixels(width: float, pixel_scale: float) -> int:
    return max(1, math.floor(width / pixel_scale + 0.5)) if width > 0 else 0


def raster_outline_holes(solid: np.ndarray) -> np.ndarray:
    """Classify the full source on its original grid, without resampling the canvas."""
    exterior = np.pad(solid.astype(np.uint8) * 255, 1)
    cv2.floodFill(exterior, None, (0, 0), 1, flags=4)
    return exterior[1:-1, 1:-1] == 0


def plan_raster_tile_outline(
    solid: np.ndarray,
    holes: np.ndarray | None,
    source_box: tuple[int, int, int, int],
    target_shape: tuple[int, int],
    outer_px: int,
    inner_px: int,
) -> tuple[np.ndarray, int]:
    """Use global topology with a local working-resolution dilation halo."""
    pad = max(outer_px, inner_px) + 1
    x0, y0, x1, y1 = source_box
    height, width = solid.shape
    target_h, target_w = target_shape

    def sample_axis(start: int, end: int, target: int, extent: int) -> tuple[np.ndarray, np.ndarray]:
        positions = start + (np.arange(-pad, target + pad) + 0.5) * (end - start) / target
        indices = np.floor(positions).astype(np.intp)
        return np.clip(indices, 0, extent - 1), (indices >= 0) & (indices < extent)

    ys, valid_y = sample_axis(y0, y1, target_h, height)
    xs, valid_x = sample_axis(x0, x1, target_w, width)
    valid = valid_y[:, None] & valid_x[None, :]
    grid = np.ix_(ys, xs)
    body = (solid[grid] & valid).astype(np.uint8)
    kernel = np.ones((3, 3), dtype=np.uint8)
    grown = cv2.dilate(body, kernel, iterations=outer_px)
    if holes is not None:
        hole_pixels = holes[grid] & valid
        grown[hole_pixels] = cv2.dilate(body, kernel, iterations=inner_px)[hole_pixels]
    ring = (grown != 0) & (body == 0)
    # The halo contributes neighbors but never adds material across a cut.
    if x0 > 0:
        ring[:, :pad] = False
    if x1 < width:
        ring[:, -pad:] = False
    if y0 > 0:
        ring[:pad, :] = False
    if y1 < height:
        ring[-pad:, :] = False
    return ring, pad
