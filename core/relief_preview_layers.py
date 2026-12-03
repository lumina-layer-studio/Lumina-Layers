"""Physical filament colours for the side walls of a lightweight preview."""

from __future__ import annotations

import base64
from typing import Any
import zlib

import numpy as np

from config import PrinterConfig, get_source_kind
from core.errors import CoreValidationError
from core.pipeline.preview_color_utils import resolve_material_preview


# Match the heightmap surface's longest edge. A native contour can also
# address its exact display-colour recipe even when it is thinner than a cell.
_GRID_EDGE = 160
_EMPTY_CELL = 255


def _encode(array: np.ndarray) -> str:
    return base64.b64encode(zlib.compress(array.tobytes(), 1)).decode("ascii")


def _sample_cells(solid: np.ndarray, grid_h: int, grid_w: int) -> tuple[np.ndarray, np.ndarray]:
    """Prefer the centre, retaining thin artwork in a partially covered cell."""
    h, w = solid.shape
    rows, cols = np.ix_(((np.arange(grid_h) + 0.5) * h / grid_h).astype(int),
                        ((np.arange(grid_w) + 0.5) * w / grid_w).astype(int))
    if (h, w) == (grid_h, grid_w) or solid[rows, cols].all():
        return rows, cols
    # Pixel centres define disjoint bins, including when the scale is fractional.
    def edges(size: int, count: int) -> np.ndarray:
        return (2 * np.arange(count + 1) * size + count - 1) // (2 * count)

    y, x = edges(h, grid_h), edges(w, grid_w)
    occupied = np.logical_or.reduceat(np.logical_or.reduceat(solid, y[:-1], axis=0), x[:-1], axis=1)
    missed = np.nonzero(occupied & ~solid[rows, cols])
    if not len(missed[0]):
        return rows, cols
    rows, cols = (axis.copy() for axis in np.broadcast_arrays(rows, cols))
    for row, col in zip(*missed):
        dy, dx = np.nonzero(solid[y[row]:y[row + 1], x[col]:x[col + 1]])
        ys, xs = dy + y[row], dx + x[col]
        nearest = np.argmin((ys - rows[row, col]) ** 2 + (xs - cols[row, col]) ** 2)
        rows[row, col], cols[row, col] = ys[nearest], xs[nearest]
    return rows, cols


def _compact_recipes(
    matrix: np.ndarray, rgb: np.ndarray, solid: np.ndarray, samples: tuple[np.ndarray, ...],
) -> tuple[np.ndarray, dict] | None:
    """Use a display colour as a recipe key only after checking every solid pixel."""
    codes = (rgb[..., 0].astype(np.uint32) << 16) | (rgb[..., 1].astype(np.uint32) << 8) | rgb[..., 2]
    solid_pixels = None if solid.all() else np.flatnonzero(solid)
    flat_codes = codes.ravel()
    colors, first, inverse = np.unique(
        flat_codes if solid_pixels is None else flat_codes[solid_pixels], return_index=True, return_inverse=True,
    )
    if not 0 < len(colors) <= _EMPTY_CELL:
        return None
    flat_matrix = matrix.reshape(-1, matrix.shape[2])
    recipes = flat_matrix[first if solid_pixels is None else solid_pixels[first]]
    for layer in range(flat_matrix.shape[1]):
        physical = flat_matrix[:, layer] if solid_pixels is None else flat_matrix[solid_pixels, layer]
        if not np.array_equal(recipes[inverse, layer], physical):
            return None
    indices = np.where(solid[samples], np.searchsorted(colors, codes[samples]), _EMPTY_CELL)
    return recipes[None, ...], {
        "recipe_colors": [f"{code:06x}" for code in colors],
        "cell_indices": _encode(indices.astype(np.uint8)),
    }


def build_relief_wall_layers(
    cache: dict, *, session_layer_height: float | None = None, backing_slot: int | None = None,
) -> dict[str, Any]:
    """Encode outward-to-inward optical slices. Backing needs only one RGBA."""
    matrix = np.asarray(cache.get("material_matrix"))
    if matrix.ndim != 3 or min(matrix.shape) < 1 or matrix.dtype.kind not in "iu":
        raise CoreValidationError("Refresh the preview to load its material recipes.")
    h, w, depth = matrix.shape
    solid = np.asarray(cache.get("mask_solid"), dtype=bool)
    rgb = np.asarray(cache.get("matched_rgb"))
    if solid.shape != (h, w) or rgb.shape != (h, w, 3):
        raise CoreValidationError("The artwork and material recipe grids do not match.")

    metadata = cache.get("lut_metadata")

    def metadata_value(key: str) -> Any:
        return metadata.get(key) if isinstance(metadata, dict) else getattr(metadata, key, None)

    heights = (cache.get("layer_height_mm"), session_layer_height, metadata_value("layer_height_mm"))
    height = float(next((value for value in heights if value is not None), PrinterConfig.LAYER_HEIGHT))
    if not np.isfinite(height) or height <= 0:
        raise CoreValidationError("The committed material layer height must be positive.")
    if backing_slot is None or cache.get("material_source") == "lut":
        backing_slot = int(cache.get("backing_color_id", 0))
        base = metadata_value("base_channel_idx")
        if (cache.get("material_source") != "material_archive"
                and get_source_kind(metadata) != "legacy_lookup" and base is not None and int(base) >= 0):
            backing_slot = int(base)
    if backing_slot < 0:
        raise CoreValidationError("Select a backing filament to preview its side walls.")
    conf = cache.get("color_conf") or {}
    names = cache.get("slot_names") or conf.get("slots")

    def rgba(slot: int) -> tuple[int, int, int, int]:
        if slot == -1:
            return (0, 0, 0, 0)
        color = resolve_material_preview(
            material_id=slot, slot_names=names, preview_colors=cache.get("preview_colors"), color_conf=conf,
        ).rgba
        if color is None:
            raise CoreValidationError(f"Refresh the preview to load the filament colour for slot {slot}.")
        return color

    scale = min(1.0, _GRID_EDGE / max(h, w))
    # Match Math.round in the heightmap viewer, including half-pixel ties.
    grid_h, grid_w = max(1, int(h * scale + 0.5)), max(1, int(w * scale + 0.5))
    samples = _sample_cells(solid, grid_h, grid_w)
    compact = _compact_recipes(matrix, rgb, solid, samples)
    if compact is None:
        recipes = np.where(solid[samples][..., None], matrix[samples].astype(np.int32), -1)
        lookup = {}
    else:
        recipes, lookup = compact
    ids, inverse = np.unique(recipes, return_inverse=True)
    colors = np.asarray([rgba(int(slot)) for slot in ids], dtype=np.uint8)
    slices = colors[inverse].reshape(*recipes.shape, 4).transpose(2, 0, 1, 3)
    return {
        "encoding": "base64+zlib", "rgba": _encode(slices), **lookup,
        "atlas_width": recipes.shape[1], "atlas_height": recipes.shape[0],
        "grid_width": grid_w, "grid_height": grid_h, "layer_count": depth,
        "layer_height_mm": height, "optical_thickness_mm": height * depth,
        "backing_slot": backing_slot, "backing_rgba": rgba(backing_slot),
    }
