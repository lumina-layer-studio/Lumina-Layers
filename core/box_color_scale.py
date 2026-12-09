"""The colorimetric scale for hardware-calibrated Lumina Box readings."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

BOX_FIRMWARE_WHITE_PERCENT = 98.
PHYSICAL_COLOR_SCALE_ID = "box_hardware_reflectance/v2"
DISPLAY_WHITE_ROLLOFF_KNEE = 0.98
DISPLAY_WHITE_ROLLOFF_CEILING = 1.0


def box_relative_xyz(device_percent_xyz: np.ndarray, anchors: Mapping[str, Sequence[float]]) -> np.ndarray:
    """Express fitted device readings on the hardware-calibrated relative XYZ scale.

    The Lumina Box hardware white/black calibration (Wcal/Bcal) already sets
    the 0–98% reflectance scale for every measured spool. The gradient card's
    printed white backing spool (`anchors["W"]`) is an independent material
    substrate whose reflectance may legitimately exceed 1.0 (e.g., fluorescent
    or super-bright cold white). Never divide all colored spools by the printed
    white backing or hard-clip reflectance to [0, 1].
    """
    _ = anchors
    return np.asarray(device_percent_xyz, dtype=float) / 100.


def soft_display_white_xyz(
    relative_xyz: np.ndarray,
    *,
    knee: float = DISPLAY_WHITE_ROLLOFF_KNEE,
    ceiling: float = DISPLAY_WHITE_ROLLOFF_CEILING,
) -> np.ndarray:
    """Smoothly roll off super-white reflectance (> knee) into (knee, ceiling).

    Used only when projecting unbounded physical relative XYZ into a bounded
    display-white matching space (sRGB / L* <= 100). All reflectance values
    <= knee (every normal colored filament and <= 98% white) are preserved
    bit-for-bit unchanged.
    """
    values = np.asarray(relative_xyz, dtype=float)
    span = float(ceiling - knee)
    if span <= 0.0:
        return np.minimum(values, ceiling)
    excess = np.maximum(values - knee, 0.0)
    return np.where(values <= knee, values, knee + span * np.tanh(excess / span))
