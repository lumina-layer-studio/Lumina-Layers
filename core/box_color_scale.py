"""The colorimetric white scale for reflected Lumina Box readings."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

BOX_FIRMWARE_WHITE_PERCENT = 98.
PHYSICAL_COLOR_SCALE_ID = "box_device_white_recalibration/v1"


def box_relative_xyz(device_percent_xyz: np.ndarray, anchors: Mapping[str, Sequence[float]]) -> np.ndarray:
    """Express fitted device readings on a shared relative XYZ scale.

    A bright printed white becomes the virtual hardware white reference.
    For an ordinary reference, preserve the original instrument calibration.
    The mapping never treats port coordinates as absolute or caps highlights.
    """
    white = np.asarray(anchors["W"])
    if white.max() <= BOX_FIRMWARE_WHITE_PERCENT:
        return device_percent_xyz / 100.
    black = np.asarray(anchors["K"])
    return (BOX_FIRMWARE_WHITE_PERCENT / 100.) * np.maximum(device_percent_xyz - black, 0.) / (white - black)
