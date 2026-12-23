"""Authoritative layer-stack extraction for the generic stack-result bridge.

权威叠层配方提取。

This module implements the generic, plugin-agnostic half of Workshop API
1.3.0 ``stackResult.read``:

* It de-duplicates committed converter ``preview_cache`` analysis into
  unique ``(matched_rgb, layerStackTopToBottom)`` entries without any
  re-quantization, KD-tree re-matching, or solver approximation.
* It keeps dynamic layer counts (``-1`` air slots) and virtual materials
  untouched and exposes only neutral colour-space conversions.

No plugin identifiers are referenced here; the host only exposes generic
data structures.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import math
from collections.abc import Iterable, Sequence

import numpy as np

from core.errors import CoreValidationError

# 0xFFFF is reserved for transparent pixels in the compact ownership map.
TRANSPARENT_PIXEL_INDEX: int = 0xFFFF
MAX_STACK_ENTRIES: int = 65534
ENTRY_ID_PREFIX = "e_"

# CIE D65 / 2 degree standard observer reference white.
_D65_WHITE = (0.95047, 1.0, 1.08883)


class StackResultError(CoreValidationError):
    """Base domain error for committed stack extraction."""

    default_error_type = "rpc-payload-invalid"

    def __init__(self, detail: str, error_type: str | None = None) -> None:
        super().__init__(detail)
        self.error_type = error_type or self.default_error_type


class StackResultInputError(StackResultError):
    """Caller supplied arrays are structurally invalid."""

    default_error_type = "rpc-payload-invalid"


class StackResultCapacityError(StackResultError):
    """The committed preview exceeds the contract entry capacity."""

    default_error_type = "stack-result-capacity-exceeded"


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))


def srgb_to_cie_lab(rgb: Sequence[int]) -> tuple[float, float, float]:
    """Convert one 8-bit sRGB triple to CIE 1976 L*a*b* under D65/2°.

    将一个 8 位 sRGB 三元组转换为 D65/2° 标准观察者下的 CIE 1976 L*a*b*。
    """

    if len(rgb) != 3:
        raise StackResultInputError(
            "RGB colour must contain exactly three channels"
        )
    channels = []
    for raw in rgb:
        value = _clamp(float(int(raw)), 0.0, 255.0) / 255.0
        channels.append(
            value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        )
    red, green, blue = channels
    x = red * 0.4124564 + green * 0.3575761 + blue * 0.1804375
    y = red * 0.2126729 + green * 0.7151522 + blue * 0.0721750
    z = red * 0.0193339 + green * 0.1191920 + blue * 0.9503041

    def _f(value: float) -> float:
        delta = 6.0 / 29.0
        if value > delta**3:
            return value ** (1.0 / 3.0)
        return value / (3.0 * delta**2) + 4.0 / 29.0

    xn, yn, zn = _D65_WHITE
    fx, fy, fz = _f(x / xn), _f(y / yn), _f(z / zn)
    lightness = 116.0 * fy - 16.0
    a_star = 500.0 * (fx - fy)
    b_star = 200.0 * (fy - fz)
    return (
        round(_clamp(lightness, 0.0, 100.0), 6),
        round(_clamp(a_star, -128.0, 128.0), 6),
        round(_clamp(b_star, -128.0, 128.0), 6),
    )


def cie_lab_to_lch(lab: Sequence[float]) -> tuple[float, float, float]:
    """Convert CIE L*a*b* to cylindrical L*C*h° with hue in ``[0, 360)``."""

    if len(lab) != 3:
        raise StackResultInputError(
            "Lab colour must contain exactly three channels"
        )
    lightness = _clamp(float(lab[0]), 0.0, 100.0)
    a_star = float(lab[1])
    b_star = float(lab[2])
    chroma = math.hypot(a_star, b_star)
    hue = math.degrees(math.atan2(b_star, a_star)) % 360.0
    if chroma <= 1e-12:
        hue = 0.0
    return (
        round(lightness, 6),
        round(_clamp(chroma, 0.0, 200.0), 6),
        round(_clamp(hue, 0.0, 359.999999), 6),
    )


def _rgb_tuple(value: Iterable[int]) -> tuple[int, int, int]:
    channels = tuple(int(channel) for channel in value)
    if len(channels) != 3:
        raise StackResultInputError(
            "RGB colour must contain exactly three channels"
        )
    return (
        int(_clamp(channels[0], 0, 255)),
        int(_clamp(channels[1], 0, 255)),
        int(_clamp(channels[2], 0, 255)),
    )


def rgb_to_hex(rgb: Sequence[int]) -> str:
    """Return an uppercase ``#RRGGBB`` string for an 8-bit RGB triple."""

    red, green, blue = _rgb_tuple(rgb)
    return f"#{red:02X}{green:02X}{blue:02X}"


def entry_fingerprint(rgb: Sequence[int], layer_stack: Sequence[int]) -> str:
    """Return the deterministic ``e_<sha256-prefix>`` entry identity."""

    payload = json.dumps(
        {
            "matchedRgb": list(_rgb_tuple(rgb)),
            "layerStackTopToBottom": [int(value) for value in layer_stack],
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return f"{ENTRY_ID_PREFIX}{digest}"


@dataclass(frozen=True, slots=True)
class StackRecipeEntry:
    """One unique ``(matchedRgb, layerStackTopToBottom)`` pair."""

    entry_index: int
    entry_id: str
    matched_rgb: tuple[int, int, int]
    matched_hex: str
    cie_lab: tuple[float, float, float]
    cie_lch: tuple[float, float, float]
    layer_stack_top_to_bottom: tuple[int, ...]
    effective_layer_count: int
    top_filament_slot_id: int
    dominant_filament_slot_id: int
    has_region_override: bool
    has_virtual_material: bool
    pixel_count: int
    area_ratio: float
    bbox_px: tuple[int, int, int, int]
    representative_pixel_px: tuple[int, int]

    def as_dict(self) -> dict[str, object]:
        """Return a JSON-serializable projection matching the RPC contract."""

        return {
            "entryIndex": self.entry_index,
            "entryId": self.entry_id,
            "matchedHex": self.matched_hex,
            "matchedRgb": list(self.matched_rgb),
            "cieLab": list(self.cie_lab),
            "cieLch": list(self.cie_lch),
            "layerStackTopToBottom": list(self.layer_stack_top_to_bottom),
            "effectiveLayerCount": self.effective_layer_count,
            "topFilamentSlotId": self.top_filament_slot_id,
            "dominantFilamentSlotId": self.dominant_filament_slot_id,
            "hasRegionOverride": self.has_region_override,
            "hasVirtualMaterial": self.has_virtual_material,
            "pixelCount": self.pixel_count,
            "areaRatio": self.area_ratio,
            "bboxPx": list(self.bbox_px),
            "representativePixelPx": list(self.representative_pixel_px),
        }


@dataclass(frozen=True, slots=True)
class StackEntryExtraction:
    """Unique entries plus the compact pixel ownership map."""

    entries: tuple[StackRecipeEntry, ...]
    pixel_index_map: np.ndarray
    width_px: int
    height_px: int
    solid_pixel_count: int


def _top_and_dominant_slots(
    layer_stack: Sequence[int],
) -> tuple[int, int]:
    usable = [int(value) for value in layer_stack if int(value) >= 0]
    if not usable:
        return 0, 0
    top_slot = usable[0]
    counts = Counter(usable)
    best_count = max(counts.values())
    dominant = min(slot for slot, count in counts.items() if count == best_count)
    return top_slot, dominant


def extract_unique_stack_entries(
    matched_rgb: np.ndarray,
    mask_solid: np.ndarray,
    material_matrix: np.ndarray,
    *,
    virtual_slot_ids: Iterable[int] = (),
    native_palette_length: int | None = None,
    override_masks: Iterable[np.ndarray] = (),
) -> StackEntryExtraction:
    """Extract unique stack recipes verbatim from preview analysis arrays.

    从预览分析数组中逐字提取唯一叠层配方；不做任何重匹配或重新量化。

    Args:
        matched_rgb: ``(H, W, 3)`` uint8 committed preview colour.
        mask_solid: ``(H, W)`` boolean solid-pixel mask.
        material_matrix: ``(H, W, N)`` integer Top2Bottom material matrix.
        virtual_slot_ids: Material indices that reference virtual filaments.
        native_palette_length: Optional palette length used to classify any
            slot index at or above it as virtual.
        override_masks: Optional ``(H, W)`` boolean masks of applied recipe
            overrides used to populate ``hasRegionOverride``.

    Raises:
        StackResultInputError: Arrays are missing, empty, or structurally
            incompatible.
        StackResultCapacityError: More unique entries than the contract
            allows.
    """

    if not isinstance(matched_rgb, np.ndarray) or not isinstance(
        mask_solid, np.ndarray
    ) or not isinstance(material_matrix, np.ndarray):
        raise StackResultInputError(
            "Committed preview analysis arrays are required"
        )
    if matched_rgb.ndim != 3 or matched_rgb.shape[2] != 3:
        raise StackResultInputError("matched_rgb must have shape (H, W, 3)")
    if mask_solid.ndim != 2:
        raise StackResultInputError("mask_solid must have shape (H, W)")
    if material_matrix.ndim != 3 or material_matrix.shape[2] <= 0:
        raise StackResultInputError("material_matrix must have shape (H, W, N)")
    if matched_rgb.shape[:2] != mask_solid.shape:
        raise StackResultInputError(
            "matched_rgb and mask_solid spatial shapes differ"
        )
    if material_matrix.shape[:2] != mask_solid.shape:
        raise StackResultInputError(
            "material_matrix and mask_solid spatial shapes differ"
        )
    if not np.issubdtype(material_matrix.dtype, np.integer):
        raise StackResultInputError("material_matrix must use an integer dtype")

    solid = np.asarray(mask_solid, dtype=bool)
    if not solid.any():
        raise StackResultInputError("Committed preview has no solid pixels")

    height_px, width_px = solid.shape
    layer_count = int(material_matrix.shape[2])
    rgb_array = np.asarray(matched_rgb, dtype=np.uint8)
    matrix_array = np.asarray(material_matrix, dtype=np.int32)
    if rgb_array.shape[:2] != solid.shape:
        raise StackResultInputError("matched_rgb array shape is inconsistent")

    combined = np.concatenate(
        [
            rgb_array.reshape(-1, 3).astype(np.int32, copy=False),
            matrix_array.reshape(-1, layer_count),
        ],
        axis=1,
    )
    solid_flat = solid.reshape(-1)
    combined_solid = combined[solid_flat]
    unique_rows, inverse, counts = np.unique(
        combined_solid,
        axis=0,
        return_inverse=True,
        return_counts=True,
    )
    inverse = np.asarray(inverse, dtype=np.int64).reshape(-1)
    counts = np.asarray(counts, dtype=np.int64).reshape(-1)
    entry_count = int(unique_rows.shape[0])
    if entry_count <= 0:
        raise StackResultInputError("Committed preview has no usable entries")
    if entry_count > MAX_STACK_ENTRIES:
        raise StackResultCapacityError(
            f"Committed preview has {entry_count} unique entries; the "
            f"Workshop contract allows at most {MAX_STACK_ENTRIES}"
        )

    ys, xs = np.nonzero(solid)
    if ys.shape[0] != inverse.shape[0]:
        raise StackResultInputError("Pixel ownership map is inconsistent")

    # First occurrence per entry, in stable row-major order.
    order = np.argsort(inverse, kind="stable")
    sorted_inverse = inverse[order]
    boundaries = np.searchsorted(sorted_inverse, np.arange(entry_count))
    first_positions = order[boundaries]
    representative_x = xs[first_positions]
    representative_y = ys[first_positions]

    min_x = np.full(entry_count, width_px, dtype=np.int64)
    min_y = np.full(entry_count, height_px, dtype=np.int64)
    max_x = np.zeros(entry_count, dtype=np.int64)
    max_y = np.zeros(entry_count, dtype=np.int64)
    np.minimum.at(min_x, inverse, xs)
    np.minimum.at(min_y, inverse, ys)
    np.maximum.at(max_x, inverse, xs)
    np.maximum.at(max_y, inverse, ys)

    override_any = np.zeros(entry_count, dtype=bool)
    for mask in override_masks:
        mask_array = np.asarray(mask, dtype=bool)
        if mask_array.shape != solid.shape:
            raise StackResultInputError(
                "Recipe override mask spatial shape does not match preview"
            )
        selected = mask_array.reshape(-1)[solid_flat]
        if selected.any():
            np.logical_or.at(override_any, inverse[selected], True)

    virtual_ids = {int(value) for value in virtual_slot_ids}

    total_solid = int(inverse.shape[0])
    entries: list[StackRecipeEntry] = []
    for index in range(entry_count):
        row = unique_rows[index]
        matched = _rgb_tuple(row[:3])
        layer_stack = tuple(int(value) for value in row[3:])
        top_slot, dominant_slot = _top_and_dominant_slots(layer_stack)
        if native_palette_length is not None:
            has_virtual = any(
                value >= int(native_palette_length) for value in layer_stack
            )
        else:
            has_virtual = any(value in virtual_ids for value in layer_stack)
        effective_layers = max(
            1, sum(1 for value in layer_stack if value != -1)
        )
        lab = srgb_to_cie_lab(matched)
        entries.append(
            StackRecipeEntry(
                entry_index=index,
                entry_id=entry_fingerprint(matched, layer_stack),
                matched_rgb=matched,
                matched_hex=rgb_to_hex(matched),
                cie_lab=lab,
                cie_lch=cie_lab_to_lch(lab),
                layer_stack_top_to_bottom=layer_stack,
                effective_layer_count=effective_layers,
                top_filament_slot_id=top_slot,
                dominant_filament_slot_id=dominant_slot,
                has_region_override=bool(override_any[index]),
                has_virtual_material=bool(has_virtual),
                pixel_count=int(counts[index]),
                area_ratio=round(float(counts[index]) / float(total_solid), 8),
                bbox_px=(
                    int(min_x[index]),
                    int(min_y[index]),
                    int(max_x[index]),
                    int(max_y[index]),
                ),
                representative_pixel_px=(
                    int(representative_x[index]),
                    int(representative_y[index]),
                ),
            )
        )

    pixel_index_map = np.full(solid.shape, TRANSPARENT_PIXEL_INDEX, dtype=np.uint16)
    pixel_index_map[solid] = inverse.astype(np.uint16, copy=False)

    if len({entry.entry_id for entry in entries}) != entry_count:
        raise StackResultInputError(
            "Entry identity collision detected; refresh the preview and try again"
        )

    return StackEntryExtraction(
        entries=tuple(entries),
        pixel_index_map=pixel_index_map,
        width_px=width_px,
        height_px=height_px,
        solid_pixel_count=total_solid,
    )
