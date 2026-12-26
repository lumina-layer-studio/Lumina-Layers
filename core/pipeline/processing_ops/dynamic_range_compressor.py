"""Cineon tone mapping on continuous CAM16-UCS J′ under D65/10°.

Preserve a′ and b′ through the tone curve. The shared inverse reduces chroma
at fixed hue and lightness only where needed for display gamut.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np

from core.color_science import cam16_ucs_to_srgb, srgb_to_cam16_ucs

if TYPE_CHECKING:
    from core.material_color_solver import MaterialParams


# Cineon 形状常数 k：方程 k·e^k = 2·(e^k − 1) 的数值解，
# 保证指数 toe/shoulder 在内边界处斜率 = 1（C1 连续）。
# Cineon shape constant k: numerical solution of k·e^k = 2·(e^k − 1),
# ensuring the exponential toe/shoulder has slope = 1 at the inner boundary (C1).
_CINEON_K = 1.593624260040
_CINEON_E = math.exp(_CINEON_K) - 1  # ≈ 3.9215

# 触发压缩所需的最小宽度（J′ 单位），避免对接近常量的图像做无意义映射。
# Minimum source J′ span (J′ units) before compression kicks in.
_MIN_SOURCE_SPAN = 1.0


def compute_target_l_range(lut_ucs: np.ndarray | None) -> tuple[float, float] | None:
    """Return usable J′ bounds. Retain historical L names for callers."""
    if lut_ucs is None:
        return None
    arr = np.asarray(lut_ucs)
    if arr.size == 0 or arr.ndim != 2 or arr.shape[1] != 3:
        return None
    lightness = arr[:, 0]
    valid = lightness[np.isfinite(lightness)]
    if not valid.size:
        return None
    low = max(0.0, float(valid.min()))
    high = min(100.0, float(valid.max()))
    return (low, high) if low < high else None


def compute_material_j_range(
    materials: list[MaterialParams], layer_count: int, layer_height_mm: float, substrate: str
) -> tuple[float, float] | None:
    """Predict each material at full physical depth, independent of solver caches."""
    from core.material_color_solver import predict_material_recipe_srgb

    if not materials or layer_count <= 0:
        return None
    colors = np.stack([
        predict_material_recipe_srgb(
            np.full(layer_count, index, dtype=np.int32), materials, layer_height_mm, substrate
        )
        for index in range(len(materials))
    ])
    return compute_target_l_range(srgb_to_cam16_ucs(colors))


def _remap_l_channel(
    j_prime: np.ndarray,
    *,
    src_lo_hard: float,
    src_hi_hard: float,
    tgt_lo: float,
    tgt_hi: float,
) -> np.ndarray:
    r"""Cineon exponential J′ remap: toe + identity middle + shoulder.
    Cineon 指数三段 J′ 重映射：阴影 toe + 恒等中段 + 高光 shoulder。

    轻度压缩（W_s + W_h ≤ src_span）时中段严格恒等（斜率 1），
    两端用指数曲线柔化；重度压缩时两段指数直接相接。
    曲线在所有接合点 C1 连续，端点精确映射。

    Under light compression (W_s + W_h ≤ src_span) the middle is strict
    identity (slope 1) with exponential toes at both ends; under heavy
    compression the two exponentials meet directly. The curve is C1
    continuous everywhere and endpoints map exactly.

    Args:
        j_prime: Input J′ array (true J′ units, [0, 100]).
        src_lo_hard: Source hard minimum J′.
        src_hi_hard: Source hard maximum J′.
        tgt_lo: Target minimum J′.
        tgt_hi: Target maximum J′.

    Returns:
        Remapped J′ array clipped to [tgt_lo, tgt_hi].
    """
    src_lo_hard = float(src_lo_hard)
    src_hi_hard = float(src_hi_hard)
    tgt_lo = float(tgt_lo)
    tgt_hi = float(tgt_hi)

    src_span = src_hi_hard - src_lo_hard
    tgt_span = tgt_hi - tgt_lo

    if src_span <= 1e-6:
        return np.full_like(j_prime, 0.5 * (tgt_lo + tgt_hi), dtype=np.float64)

    shadow_amt = max(0.0, tgt_lo - src_lo_hard)
    highlight_amt = max(0.0, src_hi_hard - tgt_hi)
    W_s = 2.0 * shadow_amt
    W_h = 2.0 * highlight_amt

    out = np.empty_like(j_prime, dtype=np.float64)

    if W_s + W_h <= src_span:
        x_toe_end = src_lo_hard + W_s
        x_shoulder_start = src_hi_hard - W_h

        has_toe = W_s > 1e-9
        has_shoulder = W_h > 1e-9
        toe_mask = (j_prime <= x_toe_end) if has_toe else np.zeros_like(j_prime, dtype=bool)
        shoulder_mask = (
            (j_prime >= x_shoulder_start)
            if has_shoulder
            else np.zeros_like(j_prime, dtype=bool)
        )
        mid_mask = ~(toe_mask | shoulder_mask)

        if toe_mask.any():
            u = (j_prime[toe_mask] - src_lo_hard) / W_s
            out[toe_mask] = tgt_lo + shadow_amt * (np.exp(_CINEON_K * u) - 1.0) / _CINEON_E

        if mid_mask.any():
            out[mid_mask] = j_prime[mid_mask]

        if shoulder_mask.any():
            u = (src_hi_hard - j_prime[shoulder_mask]) / W_h
            out[shoulder_mask] = tgt_hi - highlight_amt * (np.exp(_CINEON_K * u) - 1.0) / _CINEON_E
    else:
        total_amt = shadow_amt + highlight_amt
        if total_amt <= 1e-6:
            return np.full_like(j_prime, 0.5 * (tgt_lo + tgt_hi), dtype=np.float64)

        ratio_s = shadow_amt / total_amt
        ratio_h = 1.0 - ratio_s
        if ratio_s <= 1e-9:
            u = (src_hi_hard - j_prime) / src_span
            out = tgt_hi - tgt_span * (np.exp(_CINEON_K * u) - 1.0) / _CINEON_E
            return np.clip(out, tgt_lo, tgt_hi)
        if ratio_h <= 1e-9:
            u = (j_prime - src_lo_hard) / src_span
            out = tgt_lo + tgt_span * (np.exp(_CINEON_K * u) - 1.0) / _CINEON_E
            return np.clip(out, tgt_lo, tgt_hi)
        x_meet = src_lo_hard + src_span * ratio_s

        toe_mask = j_prime <= x_meet
        shoulder_mask = j_prime > x_meet

        if toe_mask.any():
            u = (j_prime[toe_mask] - src_lo_hard) / (src_span * ratio_s)
            out[toe_mask] = tgt_lo + (tgt_span * ratio_s) * (np.exp(_CINEON_K * u) - 1.0) / _CINEON_E

        if shoulder_mask.any():
            u = (src_hi_hard - j_prime[shoulder_mask]) / (src_span * ratio_h)
            out[shoulder_mask] = tgt_hi - (tgt_span * ratio_h) * (np.exp(_CINEON_K * u) - 1.0) / _CINEON_E

    return np.clip(out, tgt_lo, tgt_hi)


def apply_auto_dynamic_range(
    rgb: np.ndarray,
    target_l_min: float,
    target_l_max: float,
    *,
    mask: np.ndarray | None = None,
) -> tuple[np.ndarray, dict]:
    r"""Compress source RGB image to fit the target J′ range.
    将输入 RGB 图像的 J′ 范围压缩到目标 J′ 区间。

    Args:
        rgb: (H, W, 3) uint8 RGB image.
        mask: Optional (H, W) visible selection. Other pixels are unchanged.
        target_l_min: Target minimum J′ (in [0, 100]).
        target_l_max: Target maximum J′ (in [0, 100]).

    Returns:
        ``(rgb_out, info)`` where ``rgb_out`` is the same shape/dtype as
        ``rgb`` and ``info`` reports whether compression was applied along
        with the source/target J′ spans (true J′ units).
    """
    info: dict = {
        "applied": False,
        "reason": None,
        "src_l_range": None,
        "tgt_l_range": (float(target_l_min), float(target_l_max)),
    }

    if rgb is None:
        info["reason"] = "no_image"
        return rgb, info
    if rgb.size == 0:
        info["reason"] = "empty_image"
        return rgb, info
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        info["reason"] = "invalid_shape"
        return rgb, info
    if not np.isfinite(target_l_min) or not np.isfinite(target_l_max):
        info["reason"] = "invalid_target"
        return rgb, info
    if not 0 <= target_l_min < target_l_max <= 100:
        info["reason"] = "invalid_target"
        return rgb, info

    rgb_u8 = rgb if rgb.dtype == np.uint8 else np.clip(rgb, 0, 255).astype(np.uint8)
    if mask is not None:
        mask = np.asarray(mask, dtype=bool)
        if mask.shape != rgb.shape[:2]:
            raise ValueError("Visibility mask must match the image dimensions")
        if not mask.any():
            info["reason"] = "empty_image"
            return rgb_u8, info
        if mask.all():
            mask = None
    ucs = srgb_to_cam16_ucs(rgb_u8 if mask is None else rgb_u8[mask])
    j_prime = ucs[..., 0]
    low, high = float(j_prime.min()), float(j_prime.max())
    info["src_l_range"] = (low, high)
    span = high - low
    if span < _MIN_SOURCE_SPAN:
        info["reason"] = "source_span_too_small"
        return rgb_u8, info
    if low >= target_l_min - 1e-8 and high <= target_l_max + 1e-8:
        info["reason"] = "target_not_narrower"
        return rgb_u8, info

    # Translate only as far as necessary to nest the shorter interval
    # inside the longer one. This also handles disjoint and equal spans.
    offsets = (target_l_min - low, target_l_max - high)
    shift = float(np.clip(0.0, min(offsets), max(offsets)))
    j_prime += shift
    if target_l_max - target_l_min < span - 1e-8:
        ucs[..., 0] = _remap_l_channel(
            j_prime, src_lo_hard=low + shift, src_hi_hard=high + shift,
            tgt_lo=target_l_min, tgt_hi=target_l_max,
        )
    mapped = cam16_ucs_to_srgb(ucs)
    if mask is None:
        rgb_out = mapped
    else:
        rgb_out = rgb_u8.copy()
        rgb_out[mask] = mapped

    info["applied"] = True
    info["reason"] = "compressed"
    return rgb_out, info


def apply_auto_dynamic_range_to_colors(
    colors: list[tuple[int, int, int]],
    target_l_min: float,
    target_l_max: float,
) -> tuple[list[tuple[int, int, int]], dict]:
    r"""Compress a list of discrete RGB colors to fit the target J′ range.
    将一组离散 RGB 颜色的 J′ 范围压缩到目标 J′ 区间。

    Internally stacks the colors into a ``(1, N, 3)`` uint8 image and
    delegates to :func:`apply_auto_dynamic_range`, then extracts the
    compressed per-color results.

    Args:
        colors: List of ``(R, G, B)`` tuples (each 0–255).
        target_l_min: Target minimum J′ (in [0, 100]).
        target_l_max: Target maximum J′ (in [0, 100]).

    Returns:
        ``(compressed_colors, info)`` where *compressed_colors* is a list
        of ``(R, G, B)`` tuples and *info* is the same dict returned by
        :func:`apply_auto_dynamic_range`.
    """
    if not colors:
        return list(colors), {"applied": False, "reason": "no_colors"}
    n = len(colors)
    img = np.array([list(colors)], dtype=np.uint8)
    compressed, info = apply_auto_dynamic_range(img, target_l_min, target_l_max)
    if info.get("applied"):
        return [tuple(int(c) for c in compressed[0, i]) for i in range(n)], info
    return list(colors), info
