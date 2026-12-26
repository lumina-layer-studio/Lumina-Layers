"""Perceptual colour-similarity helpers for the colour workspace.

颜色工作台使用的感知色差工具：按 CAM16-UCS 色差判断“相近颜色”，并为
目标颜色排序可打印的相似配方。模块不依赖 API 或会话。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

import numpy as np

from core.color_science import cam16_ucs_distance, srgb_to_cam16_ucs

RecipeSource = Literal["lut", "predictive", "image"]

_HEX_PATTERN = re.compile(r"^#?([0-9a-fA-F]{6})$")


@dataclass(frozen=True)
class SimilarRecipeCandidate:
    """One printable recipe ranked by distance to a reference colour.
    按与参考色距离排序的一条可打印配方。

    Attributes:
        rgb: Printed sRGB colour of the recipe. (配方打印后的 sRGB 颜色)
        recipe: Channel indices, ordered top (viewing face) to bottom.
            (通道索引序列，从观察面到底部)
        cam16_ucs_distance: CAM16-UCS distance to the reference colour. (与参考色的 CAM16-UCS 距离)
        source: ``"lut"`` for measured LUT entries, ``"predictive"`` for
            forward-model candidates, ``"image"`` for colours already printed
            in the image. (lut 为实测条目，predictive 为预测候选，image 为图中已有颜色)
    """

    rgb: tuple[int, int, int]
    recipe: tuple[int, ...]
    cam16_ucs_distance: float
    source: RecipeSource

    @property
    def hex(self) -> str:
        """Return the ``#rrggbb`` form of :attr:`rgb`. (返回 #rrggbb 形式)"""
        return rgb_to_hex(self.rgb)


def parse_hex_color(value: str) -> tuple[int, int, int]:
    """Parse ``#rrggbb`` / ``rrggbb`` into an RGB tuple.
    将 ``#rrggbb`` 或 ``rrggbb`` 解析为 RGB 三元组。

    Args:
        value: Hex colour string. (十六进制颜色字符串)

    Returns:
        tuple[int, int, int]: RGB channels in ``0..255``. (0..255 的 RGB 通道)

    Raises:
        ValueError: If ``value`` is not a 6-digit hex colour. (格式不是 6 位十六进制时抛出)
    """
    match = _HEX_PATTERN.match(str(value).strip())
    if match is None:
        raise ValueError(f"Invalid hex colour: {value!r}")
    digits = match.group(1)
    return (int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16))


def rgb_to_hex(rgb: tuple[int, int, int] | np.ndarray) -> str:
    """Format an RGB triple as lowercase ``#rrggbb``.
    将 RGB 三元组格式化为小写 ``#rrggbb``。
    """
    r, g, b = (int(np.clip(int(channel), 0, 255)) for channel in list(rgb)[:3])
    return f"#{r:02x}{g:02x}{b:02x}"


def _unique_image_colors(
    rgb: np.ndarray,
    mask: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(colors (N, 3) uint8, first_flat_pixel_index (N,))`` of an image."""
    pixels = np.asarray(rgb)[..., :3].reshape(-1, 3)
    flat = np.arange(pixels.shape[0]) if mask is None else np.flatnonzero(np.asarray(mask, dtype=bool))
    channels = pixels[flat].astype(np.uint32)
    packed = (channels[:, 0] << 16) | (channels[:, 1] << 8) | channels[:, 2]
    codes, first = np.unique(packed, return_index=True)
    colors = np.stack([(codes >> 16) & 0xFF, (codes >> 8) & 0xFF, codes & 0xFF], axis=1)
    return colors.astype(np.uint8), flat[first]


def unique_color_hexes(rgb: np.ndarray, mask: np.ndarray | None = None) -> set[str]:
    """Return the distinct ``#rrggbb`` colours of an image, optionally masked.
    返回图像（可选仅掩码内像素）中出现的全部 ``#rrggbb`` 颜色。

    Args:
        rgb: ``(H, W, 3+)`` uint8-compatible image. ((H, W, 3+) 图像)
        mask: Optional ``(H, W)`` boolean mask of pixels to consider. (可选的像素掩码)

    Returns:
        set[str]: Lowercase hex colours. (小写十六进制颜色集合)
    """
    colors, _first = _unique_image_colors(rgb, mask)
    return {rgb_to_hex(color) for color in colors}


def rank_image_colors(
    reference_rgb: tuple[int, int, int],
    rgb: np.ndarray,
    mask: np.ndarray | None,
    stacks: np.ndarray | None,
    *,
    limit: int,
) -> list[SimilarRecipeCandidate]:
    """Rank colours already printed in the image by CAM16-UCS to a reference.
    按与参考色的 CAM16-UCS 距离 排序图中已有的颜色。

    Each colour carries the layer stack of its first pixel in ``stacks``
    (negative padding entries removed), so the suggestion shows how that
    colour is printed today. Used where only existing colours are suggested,
    such as material-archive sources.
    每个颜色附带其首个像素在 ``stacks`` 中的叠层（去掉负值填充），用于展示
    该颜色当前的打印方式；适用于只推荐已有颜色的场景（如耗材档案来源）。

    Args:
        reference_rgb: Colour to match. (要匹配的颜色)
        rgb: ``(H, W, 3+)`` image colours. (图像颜色)
        mask: Optional ``(H, W)`` mask of printed pixels. (可选的实体像素掩码)
        stacks: Optional ``(H, W, L)`` per-pixel layer stacks, top to bottom.
            (可选的逐像素叠层，自上而下)
        limit: Maximum number of results, ``>= 1``. (最大返回条数)

    Returns:
        list[SimilarRecipeCandidate]: Candidates sorted by ascending CAM16-UCS.
            按 CAM16-UCS 升序排列的候选。

    Raises:
        ValueError: If ``limit`` is below 1. (limit 小于 1 时抛出)
    """
    if int(limit) < 1:
        raise ValueError("limit must be at least 1.")
    colors, first_pixel = _unique_image_colors(rgb, mask)
    distances = cam16_ucs_distance_to_reference(reference_rgb, colors)
    flat_stacks = None
    if stacks is not None:
        stack_array = np.asarray(stacks)
        flat_stacks = stack_array.reshape(-1, stack_array.shape[-1])
    candidates: list[SimilarRecipeCandidate] = []
    for idx in np.argsort(distances, kind="stable")[: int(limit)]:
        stack = () if flat_stacks is None else flat_stacks[first_pixel[idx]]
        candidates.append(
            SimilarRecipeCandidate(
                rgb=tuple(int(channel) for channel in colors[idx]),
                recipe=tuple(int(channel) for channel in stack if int(channel) >= 0),
                cam16_ucs_distance=float(distances[idx]),
                source="image",
            )
        )
    return candidates


def cam16_ucs_distance_to_reference(
    reference_rgb: tuple[int, int, int],
    candidate_rgb: np.ndarray,
) -> np.ndarray:
    """Return CAM16-UCS (D65/10°) distances from one reference colour to many candidates.
    计算一个参考色到多个候选色的 CAM16-UCS (D65/10°) 感知色差。

    Args:
        reference_rgb: Reference sRGB colour. (参考 sRGB 颜色)
        candidate_rgb: ``(N, 3)`` uint8-compatible sRGB colours. ((N, 3) 候选 sRGB)

    Returns:
        np.ndarray: ``(N,)`` float64 CAM16-UCS distances. ((N,) 的 CAM16-UCS 色差数组)
    """
    candidates = np.asarray(candidate_rgb).reshape(-1, 3)
    if candidates.shape[0] == 0:
        return np.zeros((0,), dtype=np.float64)
    reference_ucs = srgb_to_cam16_ucs(np.asarray([reference_rgb], dtype=np.uint8))
    candidate_ucs = srgb_to_cam16_ucs(np.clip(candidates, 0, 255).astype(np.uint8))
    return np.asarray(
        cam16_ucs_distance(reference_ucs, candidate_ucs),
        dtype=np.float64,
    )


def colors_within_cam16_ucs(
    reference_rgb: tuple[int, int, int],
    candidate_rgb: np.ndarray,
    max_cam16_ucs_distance: float,
) -> np.ndarray:
    """Return a boolean mask of candidates within ``max_cam16_ucs_distance`` of the reference.
    返回与参考色 CAM16-UCS 不超过阈值的候选掩码。

    The reference colour itself always matches, so a zero tolerance behaves
    exactly like strict same-colour selection.
    参考色本身总会命中，因此容差为 0 时等价于严格同色选择。

    Args:
        reference_rgb: Reference sRGB colour. (参考 sRGB 颜色)
        candidate_rgb: ``(N, 3)`` sRGB colours. ((N, 3) 候选 sRGB)
        max_cam16_ucs_distance: Inclusive CAM16-UCS tolerance, must be ``>= 0``.
            (包含边界的 CAM16-UCS 容差，必须 >= 0)

    Returns:
        np.ndarray: ``(N,)`` boolean mask. ((N,) 布尔掩码)

    Raises:
        ValueError: If the tolerance is negative or not finite. (容差为负或非有限值时抛出)
    """
    tolerance = float(max_cam16_ucs_distance)
    if not np.isfinite(tolerance) or tolerance < 0:
        raise ValueError(f"Colour tolerance must be a non-negative number, got {max_cam16_ucs_distance!r}.")
    candidates = np.asarray(candidate_rgb).reshape(-1, 3)
    exact = np.all(candidates.astype(np.int32) == np.asarray(reference_rgb, dtype=np.int32), axis=1)
    return exact | (cam16_ucs_distance_to_reference(reference_rgb, candidates) <= tolerance)


def _rank_source(
    reference_rgb: tuple[int, int, int],
    rgb: np.ndarray,
    stacks: np.ndarray,
    source: RecipeSource,
    limit: int,
    *,
    ucs: np.ndarray | None = None,
) -> list[SimilarRecipeCandidate]:
    """Rank one recipe source in CAM16-UCS; all-Air placeholder rows are skipped.

    When float ``ucs`` coordinates are provided (for example from a predictive
    runtime), distances are computed directly in float CAM16-UCS without 8-bit
    RGB quantization loss, and for duplicate display RGBs the closest float
    prediction is retained.
    """
    rgb_rows = np.clip(np.asarray(rgb).reshape(-1, 3), 0, 255).astype(np.uint8)
    stack_rows = np.asarray(stacks, dtype=np.int64)
    if stack_rows.ndim != 2 or stack_rows.shape[0] != rgb_rows.shape[0]:
        raise ValueError(f"{source} colours and recipes must have the same length.")
    ucs_rows: np.ndarray | None = None
    if ucs is not None:
        ucs_rows = np.asarray(ucs, dtype=np.float64).reshape(-1, 3)
        if ucs_rows.shape[0] != rgb_rows.shape[0]:
            raise ValueError(f"{source} UCS coordinates and recipes must have the same length.")
    real = np.any(stack_rows >= 0, axis=1)
    rgb_rows, stack_rows = rgb_rows[real], stack_rows[real]
    if rgb_rows.shape[0] == 0:
        return []
    if ucs_rows is not None:
        ucs_rows = ucs_rows[real]
        ref_ucs = srgb_to_cam16_ucs(np.asarray([reference_rgb], dtype=np.uint8))
        distances = np.asarray(
            cam16_ucs_distance(ref_ucs, ucs_rows),
            dtype=np.float64,
        )
        # Rank by exact float UCS distance first, then keep the best recipe per
        # unique display RGB without 8-bit quantization loss.
        order = np.argsort(distances, kind="stable")
        seen_rgb: set[tuple[int, int, int]] = set()
        results: list[SimilarRecipeCandidate] = []
        for idx in order:
            rgb_tuple = (
                int(rgb_rows[idx, 0]),
                int(rgb_rows[idx, 1]),
                int(rgb_rows[idx, 2]),
            )
            if rgb_tuple in seen_rgb:
                continue
            seen_rgb.add(rgb_tuple)
            results.append(
                SimilarRecipeCandidate(
                    rgb=rgb_tuple,
                    recipe=tuple(int(channel) for channel in stack_rows[idx] if channel >= 0),
                    cam16_ucs_distance=float(distances[idx]),
                    source=source,
                )
            )
            if len(results) >= limit:
                break
        return results

    first_index = np.sort(np.unique(rgb_rows, axis=0, return_index=True)[1])
    rgb_rows, stack_rows = rgb_rows[first_index], stack_rows[first_index]
    distances = cam16_ucs_distance_to_reference(reference_rgb, rgb_rows)
    return [
        SimilarRecipeCandidate(
            rgb=tuple(int(channel) for channel in rgb_rows[idx]),
            recipe=tuple(int(channel) for channel in stack_rows[idx] if channel >= 0),
            cam16_ucs_distance=float(distances[idx]),
            source=source,
        )
        for idx in np.argsort(distances, kind="stable")[:limit]
    ]


def rank_similar_recipes(
    reference_rgb: tuple[int, int, int],
    lut_rgb: np.ndarray,
    lut_stacks: np.ndarray,
    *,
    limit: int,
    predictive_rgb: np.ndarray | None = None,
    predictive_recipes: np.ndarray | None = None,
    lut_ucs: np.ndarray | None = None,
    predictive_ucs: np.ndarray | None = None,
) -> list[SimilarRecipeCandidate]:
    """Rank printable recipes by CAM16-UCS distance to a reference colour.
    按与参考色的 CAM16-UCS 感知色差排序可打印配方。
    """
    if int(limit) < 1:
        raise ValueError("limit must be at least 1.")
    candidates = _rank_source(
        reference_rgb, lut_rgb, lut_stacks, "lut", int(limit), ucs=lut_ucs
    )
    if predictive_rgb is not None and predictive_recipes is not None:
        printable = np.any(np.asarray(lut_stacks) >= 0, axis=1)
        measured = {
            tuple(int(v) for v in row)
            for row in np.asarray(lut_rgb).reshape(-1, 3)[printable]
        }
        predicted = _rank_source(
            reference_rgb,
            predictive_rgb,
            predictive_recipes,
            "predictive",
            int(limit),
            ucs=predictive_ucs,
        )
        candidates.extend(item for item in predicted if item.rgb not in measured)
    candidates.sort(key=lambda item: (item.cam16_ucs_distance, item.source != "lut"))
    return candidates[: int(limit)]
