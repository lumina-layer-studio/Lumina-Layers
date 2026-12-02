"""Compatibility mask for callers that still request a raster wire overlay."""

import numpy as np


def extract_wireframe_mask(rgb_arr: np.ndarray, pixel_scale: float,
                           wire_width_mm: float = 0.6) -> np.ndarray:
    """Sample the same closed cells and physical rim used by the exporter."""
    from core.cloisonne import build_design
    from core.errors import CloisonneChamberError

    rgb_arr = np.asarray(rgb_arr, dtype=np.uint8)
    h, w = rgb_arr.shape[:2]
    try:
        design = build_design(rgb_arr, np.ones((h, w), dtype=bool),
                              np.zeros((h, w, 1), dtype=np.int8), pixel_scale,
                              wire_width_mm, min(0.4, wire_width_mm / 1.125))
    except CloisonneChamberError:
        return np.zeros((h, w), dtype=bool)
    return design.wire_mask((h, w), pixel_scale)
