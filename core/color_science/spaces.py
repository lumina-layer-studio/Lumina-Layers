"""sRGB, linear RGB, XYZ (Yw=1) and standard Lab. CAM16 uses Yw=100."""

import numpy as np


WHITE_D50_2DEG = np.array([0.96422, 1.0, 0.82521], dtype=np.float64)
WHITE_D65_2DEG = np.array([0.95047, 1.0, 1.08883], dtype=np.float64)

RGB_TO_XYZ_D65_2DEG = np.array(
    [
        [0.4124564, 0.3575761, 0.1804375],
        [0.2126729, 0.7151522, 0.0721750],
        [0.0193339, 0.1191920, 0.9503041],
    ],
    dtype=np.float64,
)
XYZ_D65_TO_RGB_2DEG = np.array(
    [
        [3.2404542, -1.5371385, -0.4985314],
        [-0.9692660, 1.8760108, 0.0415560],
        [0.0556434, -0.2040259, 1.0572252],
    ],
    dtype=np.float64,
)

_BRADFORD = np.array(
    [
        [0.8951, 0.2664, -0.1614],
        [-0.7502, 1.7135, 0.0367],
        [0.0389, -0.0685, 1.0296],
    ],
    dtype=np.float64,
)
_BRADFORD_INV = np.linalg.inv(_BRADFORD)
_LAB_DELTA = 6.0 / 29.0
_LAB_DELTA_CUBED = _LAB_DELTA**3
_LAB_SCALE = 1.0 / (3.0 * _LAB_DELTA * _LAB_DELTA)


def unit_srgb_to_linear(rgb: np.ndarray) -> np.ndarray:
    arr = np.asarray(rgb, dtype=np.float64)
    return np.where(
        arr <= 0.04045,
        arr / 12.92,
        ((np.maximum(arr, 0.0) + 0.055) / 1.055) ** 2.4,
    )


def linear_to_srgb(rgb: np.ndarray) -> np.ndarray:
    arr = np.asarray(rgb, dtype=np.float64)
    return np.where(
        arr <= 0.0031308,
        arr * 12.92,
        1.055 * np.power(np.maximum(arr, 0.0), 1.0 / 2.4) - 0.055,
    )


def _white_point(name: str) -> np.ndarray:
    normalized = name.lower().replace("_", "")
    if normalized == "d50":
        return WHITE_D50_2DEG
    if normalized == "d65":
        return WHITE_D65_2DEG
    raise ValueError("white point must be D50 or D65")


def adapt_xyz_white_2deg(
    xyz: np.ndarray, source_white: str, target_white: str
) -> np.ndarray:
    source = _white_point(source_white)
    target = _white_point(target_white)
    arr = np.asarray(xyz, dtype=np.float64)
    if np.allclose(source, target):
        return arr.copy()
    source_cone = _BRADFORD @ source
    target_cone = _BRADFORD @ target
    diagonal = np.diag(target_cone / source_cone)
    matrix = _BRADFORD_INV @ diagonal @ _BRADFORD
    return arr @ matrix.T


def xyz_to_lab_2deg(xyz: np.ndarray, white: str = "D65") -> np.ndarray:
    return _xyz_to_lab(xyz, _white_point(white))


def _xyz_to_lab(xyz: np.ndarray, white_arr: np.ndarray) -> np.ndarray:
    arr = np.asarray(xyz, dtype=np.float64)
    return _relative_to_lab(arr / white_arr)


def _relative_to_lab(xyz_n: np.ndarray) -> np.ndarray:
    f = np.where(
        xyz_n > _LAB_DELTA_CUBED,
        np.cbrt(np.maximum(xyz_n, 0.0)),
        xyz_n * _LAB_SCALE + 4.0 / 29.0,
    )
    L = 116.0 * f[..., 1] - 16.0
    a = 500.0 * (f[..., 0] - f[..., 1])
    b = 200.0 * (f[..., 1] - f[..., 2])
    return np.stack([L, a, b], axis=-1)


def lab_to_xyz_2deg(lab: np.ndarray, white: str = "D65") -> np.ndarray:
    return _lab_to_xyz(lab, _white_point(white))


def _lab_to_xyz(lab: np.ndarray, white_arr: np.ndarray) -> np.ndarray:
    arr = np.asarray(lab, dtype=np.float64)
    L = arr[..., 0]
    a = arr[..., 1]
    b = arr[..., 2]
    fy = (L + 16.0) / 116.0
    fx = fy + a / 500.0
    fz = fy - b / 200.0
    f = np.stack([fx, fy, fz], axis=-1)
    xyz_n = np.where(
        f > _LAB_DELTA,
        f**3,
        (f - 4.0 / 29.0) / _LAB_SCALE,
    )
    return xyz_n * white_arr


def linear_srgb_to_xyz_2deg(rgb: np.ndarray) -> np.ndarray:
    arr = np.asarray(rgb, dtype=np.float64)
    return arr @ RGB_TO_XYZ_D65_2DEG.T


def xyz_to_linear_srgb_2deg(xyz: np.ndarray) -> np.ndarray:
    arr = np.asarray(xyz, dtype=np.float64)
    return arr @ XYZ_D65_TO_RGB_2DEG.T


def linear_srgb_to_lab_2deg(rgb: np.ndarray, white: str = "D65") -> np.ndarray:
    xyz_d65 = linear_srgb_to_xyz_2deg(
        np.clip(np.asarray(rgb, dtype=np.float64), 0.0, None)
    )
    if white.lower() == "d50":
        xyz = adapt_xyz_white_2deg(xyz_d65, "D65", "D50")
        return xyz_to_lab_2deg(xyz, "D50")
    return xyz_to_lab_2deg(xyz_d65, "D65")


def lab_to_linear_srgb_2deg(lab: np.ndarray, white: str = "D65") -> np.ndarray:
    xyz = lab_to_xyz_2deg(lab, white)
    if white.lower() == "d50":
        xyz = adapt_xyz_white_2deg(xyz, "D50", "D65")
    return xyz_to_linear_srgb_2deg(xyz)


D65_10_WHITE_XYZ = np.array([0.94811, 1.0, 1.07304])
D65_2_WHITE_XYZ = WHITE_D65_2DEG
WHITE_D65 = D65_10_WHITE_XYZ
# Scale each standard sRGB XYZ channel by the D65 10°/2° white ratio.
# This approximates the observer change without spectral re-integration.
RGB_TO_XYZ_D65 = (WHITE_D65 / WHITE_D65_2DEG)[:, None] * RGB_TO_XYZ_D65_2DEG
XYZ_D65_TO_RGB = np.linalg.inv(RGB_TO_XYZ_D65)
SRGB_U8_TO_LINEAR = unit_srgb_to_linear(np.arange(256) / 255.0)
for _constant in (
    WHITE_D50_2DEG,
    WHITE_D65_2DEG,
    D65_10_WHITE_XYZ,
    RGB_TO_XYZ_D65_2DEG,
    XYZ_D65_TO_RGB_2DEG,
    RGB_TO_XYZ_D65,
    XYZ_D65_TO_RGB,
    SRGB_U8_TO_LINEAR,
):
    _constant.setflags(write=False)


def srgb_to_linear(rgb: np.ndarray) -> np.ndarray:
    """Decode byte sRGB or floating point sRGB in [0, 1]."""
    arr = np.asarray(rgb)
    if arr.dtype == np.uint8:
        return SRGB_U8_TO_LINEAR[arr]
    if not np.issubdtype(arr.dtype, np.floating):
        raise TypeError("sRGB must be uint8 or floating point in [0, 1]")
    return unit_srgb_to_linear(arr)


def linear_srgb_to_xyz(rgb: np.ndarray) -> np.ndarray:
    """Effective D65/10 XYZ (Yw=1)."""
    # Keep each RGB row bitwise stable for incremental dynamic-match caches.
    # BLAS selects different reduction orders for one row versus a batch.
    return np.einsum("...j,ij->...i", np.asarray(rgb, dtype=np.float64), RGB_TO_XYZ_D65)


def xyz_to_linear_srgb(xyz: np.ndarray) -> np.ndarray:
    return np.asarray(xyz, dtype=np.float64) @ XYZ_D65_TO_RGB.T


def xyz_to_lab(xyz: np.ndarray, *, yw: float | None = None) -> np.ndarray:
    """Assume unit D65/10 XYZ within display range. Specify yw for CAM16 or HDR."""
    values = np.asarray(xyz, dtype=np.float64)
    if yw is None:
        # Allow the rounded sRGB white (Y=1.0000001) and float32 rounding.
        if np.any(values[..., 1] > 1.000001):
            raise ValueError(
                "Y exceeds unit white. Specify yw=100 for CAM16 XYZ or yw=1 for HDR"
            )
        yw = 1.0
    if yw not in (1.0, 100.0):
        raise ValueError("XYZ reference luminance yw must be 1 or 100")
    # Preserve the exact neutral axis despite the rounded sRGB Y row.
    relative = values / (WHITE_D65 * yw)
    x, y, z = np.moveaxis(relative, -1, 0)
    gray = (np.abs(x - z) < 1e-14) & (np.abs(y - x * RGB_TO_XYZ_D65[1].sum()) < 1e-14)
    relative[gray] = relative[gray, :1]
    return _relative_to_lab(relative)


def lab_to_xyz(lab: np.ndarray) -> np.ndarray:
    return _lab_to_xyz(lab, WHITE_D65)


def linear_srgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    return xyz_to_lab(linear_srgb_to_xyz(rgb), yw=1)


def lab_to_linear_srgb(lab: np.ndarray) -> np.ndarray:
    return xyz_to_linear_srgb(lab_to_xyz(lab))


def rgb_to_lab(rgb_u8: np.ndarray) -> np.ndarray:
    """Convert byte sRGB to standard Lab under effective D65/10."""
    if np.asarray(rgb_u8).dtype != np.uint8:
        raise TypeError("rgb_u8 must be uint8")
    return linear_srgb_to_lab(SRGB_U8_TO_LINEAR[rgb_u8])


def relative_xyz_to_xyz_d65_10deg(
    relative_xyz: np.ndarray, *, yw: float = 100.0
) -> np.ndarray:
    """Scale white-relative XYZ for CAM16 (Yw=100) or unit XYZ/Lab (pass yw=1)."""
    if yw not in (1.0, 100.0):
        raise ValueError("XYZ reference luminance yw must be 1 or 100")
    return np.asarray(relative_xyz, dtype=np.float64) * (WHITE_D65 * yw)


def decode_opencv_lab_to_std_lab(lab: np.ndarray) -> np.ndarray:
    """Decode byte-scale Lab, including legacy tables persisted as floats."""
    arr = np.asarray(lab)
    if arr.dtype != np.uint8 and not np.issubdtype(arr.dtype, np.floating):
        raise TypeError("OpenCV Lab must be uint8 or floating point")
    from core.native_reference import detect_opencv_lab_encoding

    if arr.size and detect_opencv_lab_encoding(arr) == "uint8":
        return arr * np.array([100 / 255, 1, 1]) - [0, 128, 128]
    return arr.astype(np.float64, copy=False)
