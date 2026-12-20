"""Read session-owned geometry and solve an artwork-space preview anchor."""

import numpy as np
import shapely
from shapely.affinity import scale

from core.vector_structure import outline_envelope
from core.keychain_attachment import LoopProfile, solve_raster_loop, solve_vector_loop


def _raster_mask_artwork_center(
    mask_path: str | None,
    backing_path: str | None,
    pixel_scale: float,
) -> tuple[float, float] | None:
    """Return the segmented-GLB visible footprint centre in vector artwork mm."""
    mask = None
    if mask_path is not None:
        mask = np.asarray(np.load(mask_path, allow_pickle=False), dtype=bool)
    if backing_path is not None:
        backing = np.asarray(np.load(backing_path, allow_pickle=False), dtype=bool)
        if mask is None:
            mask = backing
        elif backing.shape == mask.shape:
            mask = mask | backing
    if mask is None or mask.ndim != 2 or pixel_scale <= 0:
        return None
    rows = np.flatnonzero(mask.any(axis=1))
    cols = np.flatnonzero(mask.any(axis=0))
    if not len(rows) or not len(cols):
        return None
    cx = float(cols[0] + cols[-1] + 1) * pixel_scale / 2.0
    cy = -float(rows[0] + rows[-1] + 1) * pixel_scale / 2.0
    return cx, cy


def worker_keychain_anchor(
    path: str, backing_path: str | None, pixel_scale: float,
    vector_mm_per_unit: float | None,
    profile: LoopProfile, preset: str,
    preview_mask_path: str | None = None,
    use_raster_preview_center: bool = False,
    outline_width: float = 0.,
) -> tuple[float, float]:
    source = np.load(path, mmap_mode="r", allow_pickle=False)
    if vector_mm_per_unit is None:
        mask = source if backing_path is None else (
            source | np.load(backing_path, mmap_mode="r", allow_pickle=False)
        )
        (x, y), (cx, cy) = solve_raster_loop(mask, pixel_scale, pixel_scale, profile, preset, outline_width=outline_width)
    else:
        body = scale(shapely.from_wkb(source.tobytes()), vector_mm_per_unit, -vector_mm_per_unit, origin=(0, 0))
        envelope = outline_envelope(body, outline_width)
        x, y = solve_vector_loop(envelope, profile, preset)
        preview_center = (
            _raster_mask_artwork_center(preview_mask_path, backing_path, pixel_scale)
            if use_raster_preview_center
            else None
        )
        if preview_center is not None:
            cx, cy = preview_center
        else:
            x0, y0, x1, y1 = body.bounds
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return x - cx, y - cy
