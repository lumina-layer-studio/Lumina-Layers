"""Authoritative layer-stack extraction and swatch-card raster synthesis.

权威叠层配方提取与色卡栅格合成。

This module implements the generic, plugin-agnostic half of Workshop API
1.3.0:

* It de-duplicates committed converter ``preview_cache`` analysis into
  unique ``(matched_rgb, layerStackTopToBottom)`` entries without any
  re-quantization, KD-tree re-matching, or solver approximation.
* It fills a single printable swatch card with the original
  ``matched_rgb`` values and the exact Top2Bottom ``material_matrix``
  slices so the exported 3MF stays a 1-to-1 mapping of the main workspace.
* It keeps dynamic layer counts (``-1`` air slots) and virtual materials
  untouched, and chamfers the top-left plate corner as an A1 orientation
  notch.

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
from core.print_layers import resolve_coating_height_mm

# 0xFFFF is reserved for transparent pixels in the compact ownership map.
TRANSPARENT_PIXEL_INDEX: int = 0xFFFF
MAX_SWATCH_ENTRIES: int = 65534
MAX_CARD_COLUMNS: int = 16
MAX_CARD_COUNT: int = 256
MAX_CARD_SWATCHES: int = 256
SWATCH_CARD_PIXELS_PER_MM: float = 4.0
DEFAULT_SWATCH_SPACER_THICK_MM: float = 0.48
ENTRY_ID_PREFIX = "e_"

# CIE D65 / 2 degree standard observer reference white.
_D65_WHITE = (0.95047, 1.0, 1.08883)


class SwatchCardError(CoreValidationError):
    """Base domain error for stack extraction and swatch-card synthesis."""

    default_error_type = "rpc-payload-invalid"

    def __init__(self, detail: str, error_type: str | None = None) -> None:
        super().__init__(detail)
        self.error_type = error_type or self.default_error_type


class SwatchCardInputError(SwatchCardError):
    """Caller supplied arrays or layout are structurally invalid."""

    default_error_type = "rpc-payload-invalid"


class SwatchCardCapacityError(SwatchCardError):
    """The requested card exceeds the contract entry or slot capacity."""

    default_error_type = "swatch-card-capacity-exceeded"


class SwatchCardEntryUnknownError(SwatchCardError):
    """A requested entry id is not part of the selected snapshot."""

    default_error_type = "swatch-card-entry-unknown"


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))


def srgb_to_cie_lab(rgb: Sequence[int]) -> tuple[float, float, float]:
    """Convert one 8-bit sRGB triple to CIE 1976 L*a*b* under D65/2°.

    将一个 8 位 sRGB 三元组转换为 D65/2° 标准观察者下的 CIE 1976 L*a*b*。
    """

    if len(rgb) != 3:
        raise SwatchCardInputError("RGB colour must contain exactly three channels")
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
        raise SwatchCardInputError("Lab colour must contain exactly three channels")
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
        raise SwatchCardInputError("RGB colour must contain exactly three channels")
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
        SwatchCardInputError: Arrays are missing, empty, or structurally
            incompatible.
        SwatchCardCapacityError: More unique entries than the contract allows.
    """

    if not isinstance(matched_rgb, np.ndarray) or not isinstance(
        mask_solid, np.ndarray
    ) or not isinstance(material_matrix, np.ndarray):
        raise SwatchCardInputError(
            "Committed preview analysis arrays are required"
        )
    if matched_rgb.ndim != 3 or matched_rgb.shape[2] != 3:
        raise SwatchCardInputError("matched_rgb must have shape (H, W, 3)")
    if mask_solid.ndim != 2:
        raise SwatchCardInputError("mask_solid must have shape (H, W)")
    if material_matrix.ndim != 3 or material_matrix.shape[2] <= 0:
        raise SwatchCardInputError("material_matrix must have shape (H, W, N)")
    if matched_rgb.shape[:2] != mask_solid.shape:
        raise SwatchCardInputError(
            "matched_rgb and mask_solid spatial shapes differ"
        )
    if material_matrix.shape[:2] != mask_solid.shape:
        raise SwatchCardInputError(
            "material_matrix and mask_solid spatial shapes differ"
        )
    if not np.issubdtype(material_matrix.dtype, np.integer):
        raise SwatchCardInputError("material_matrix must use an integer dtype")

    solid = np.asarray(mask_solid, dtype=bool)
    if not solid.any():
        raise SwatchCardInputError("Committed preview has no solid pixels")

    height_px, width_px = solid.shape
    layer_count = int(material_matrix.shape[2])
    rgb_array = np.asarray(matched_rgb, dtype=np.uint8)
    matrix_array = np.asarray(material_matrix, dtype=np.int32)
    if rgb_array.shape[:2] != solid.shape:
        raise SwatchCardInputError("matched_rgb array shape is inconsistent")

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
        raise SwatchCardInputError("Committed preview has no usable entries")
    if entry_count > MAX_SWATCH_ENTRIES:
        raise SwatchCardCapacityError(
            f"Committed preview has {entry_count} unique entries; the "
            f"Workshop contract allows at most {MAX_SWATCH_ENTRIES}"
        )

    ys, xs = np.nonzero(solid)
    if ys.shape[0] != inverse.shape[0]:
        raise SwatchCardInputError("Pixel ownership map is inconsistent")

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
            raise SwatchCardInputError(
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
        raise SwatchCardInputError(
            "Entry identity collision detected; refresh the preview and try again"
        )

    return StackEntryExtraction(
        entries=tuple(entries),
        pixel_index_map=pixel_index_map,
        width_px=width_px,
        height_px=height_px,
        solid_pixel_count=total_solid,
    )


@dataclass(frozen=True, slots=True)
class SwatchCardLayout:
    """Physical single-card layout configuration."""

    columns: int
    swatch_width_mm: float
    swatch_height_mm: float
    gap_mm: float
    margin_mm: float
    spacer_thick_mm: float | None = None
    include_orientation_notch: bool = True
    separate_backing: bool = False
    enable_coating: bool = False
    coating_height_mm: float = 0.08

    def validate(self) -> None:
        if not 1 <= int(self.columns) <= MAX_CARD_COLUMNS:
            raise SwatchCardInputError(
                f"columns must be within 1..{MAX_CARD_COLUMNS}"
            )
        for name, value, lower, upper in (
            ("swatch_width_mm", self.swatch_width_mm, 4.0, 40.0),
            ("swatch_height_mm", self.swatch_height_mm, 4.0, 40.0),
            ("gap_mm", self.gap_mm, 0.4, 10.0),
            ("margin_mm", self.margin_mm, 1.0, 15.0),
        ):
            number = float(value)
            if not math.isfinite(number) or number < lower or number > upper:
                raise SwatchCardInputError(
                    f"{name} must be within {lower}..{upper}"
                )
        if self.spacer_thick_mm is not None:
            spacer = float(self.spacer_thick_mm)
            if not math.isfinite(spacer) or spacer < 0.2 or spacer > 5.0:
                raise SwatchCardInputError("spacer_thick_mm must be within 0.2..5.0")
        coating = float(self.coating_height_mm)
        if not math.isfinite(coating) or coating < 0.04 or coating > 0.12:
            raise SwatchCardInputError("coating_height_mm must be within 0.04..0.12")


@dataclass(frozen=True, slots=True)
class SwatchCardSlot:
    """Resolved pixel bounds of one swatch cell on the card raster."""

    entry_id: str
    grid_row: int
    grid_col: int
    x0: int
    y0: int
    x1: int
    y1: int


@dataclass(frozen=True, slots=True)
class SwatchCardRaster:
    """Complete zero-requantization swatch-card raster."""

    rgb: np.ndarray
    mask_solid: np.ndarray
    material_matrix: np.ndarray
    width_mm: float
    height_mm: float
    total_thickness_mm: float | None
    rows: int
    columns: int
    slots: tuple[SwatchCardSlot, ...]


def build_swatch_card_raster(
    entries: Sequence[StackRecipeEntry],
    layout: SwatchCardLayout,
    *,
    backing_rgb: Sequence[int] = (255, 255, 255),
    backing_recipe: Sequence[int],
    layer_height_mm: float | None = None,
    pixels_per_mm: float = SWATCH_CARD_PIXELS_PER_MM,
) -> SwatchCardRaster:
    """Fill a swatch card with verbatim entry colours and Top2Bottom slices.

    将选中条目的原始 matched_rgb 与 Top2Bottom 材质矩阵切片原样填入色卡。

    Every swatch cell is assigned the entry's exact ``matched_rgb`` and
    ``layer_stack_top_to_bottom``; gaps and margins are filled with the
    backing recipe. No colour is re-matched or re-quantized.
    """

    layout.validate()
    if not entries:
        raise SwatchCardInputError("At least one swatch entry is required")
    if len(entries) > MAX_CARD_SWATCHES:
        raise SwatchCardCapacityError(
            f"A single card may hold at most {MAX_CARD_SWATCHES} swatches"
        )
    pixels_per_mm_value = float(pixels_per_mm)
    if not math.isfinite(pixels_per_mm_value) or pixels_per_mm_value <= 0:
        raise SwatchCardInputError("pixels_per_mm must be positive")

    columns = int(layout.columns)
    rows = math.ceil(len(entries) / columns)

    def _to_px(value_mm: float) -> int:
        return max(1, int(round(float(value_mm) * pixels_per_mm_value)))

    swatch_width_px = _to_px(layout.swatch_width_mm)
    swatch_height_px = _to_px(layout.swatch_height_mm)
    gap_px = _to_px(layout.gap_mm)
    margin_px = _to_px(layout.margin_mm)

    card_width_px = (
        2 * margin_px + columns * swatch_width_px + (columns - 1) * gap_px
    )
    card_height_px = (
        2 * margin_px + rows * swatch_height_px + (rows - 1) * gap_px
    )

    recipe = tuple(int(value) for value in backing_recipe)
    if not recipe:
        raise SwatchCardInputError("backing_recipe must contain at least one layer")
    layer_count = len(recipe)
    for entry in entries:
        if len(entry.layer_stack_top_to_bottom) != layer_count:
            raise SwatchCardInputError(
                "Entry layer count does not match the backing recipe depth"
            )

    background = _rgb_tuple(backing_rgb)
    rgb = np.empty((card_height_px, card_width_px, 3), dtype=np.uint8)
    rgb[...] = np.asarray(background, dtype=np.uint8)
    mask_solid = np.ones((card_height_px, card_width_px), dtype=bool)
    material_matrix = np.empty(
        (card_height_px, card_width_px, layer_count), dtype=np.int32
    )
    material_matrix[...] = np.asarray(recipe, dtype=np.int32)

    slots: list[SwatchCardSlot] = []
    for index, entry in enumerate(entries):
        grid_row, grid_col = divmod(index, columns)
        x0 = margin_px + grid_col * (swatch_width_px + gap_px)
        y0 = margin_px + grid_row * (swatch_height_px + gap_px)
        x1 = x0 + swatch_width_px
        y1 = y0 + swatch_height_px
        rgb[y0:y1, x0:x1] = np.asarray(entry.matched_rgb, dtype=np.uint8)
        material_matrix[y0:y1, x0:x1] = np.asarray(
            entry.layer_stack_top_to_bottom, dtype=np.int32
        )
        slots.append(
            SwatchCardSlot(
                entry_id=entry.entry_id,
                grid_row=grid_row,
                grid_col=grid_col,
                x0=x0,
                y0=y0,
                x1=x1,
                y1=y1,
            )
        )

    if layout.include_orientation_notch:
        notch_px = max(
            1,
            int(
                round(
                    min(layout.swatch_width_mm, layout.swatch_height_mm)
                    * 0.5
                    * pixels_per_mm_value
                )
            ),
        )
        # The A1 swatch cell starts at ``(margin_px, margin_px)``. A triangle
        # ``x + y < notch_px`` anchored at the card origin can only stay inside
        # the margin/backing area when ``notch_px <= 2 * margin_px``; anything
        # larger erodes A1 and breaks the exact 1-to-1 colour mapping.
        # 缺角必须限制在边距/底板内，确保绝不侵入任何色块。
        notch_px = min(notch_px, max(1, 2 * margin_px))
        yy, xx = np.ogrid[:notch_px, :notch_px]
        corner = (xx + yy) < notch_px
        region = mask_solid[:notch_px, :notch_px]
        region[corner] = False

    material_matrix[~mask_solid] = -1
    rgb[~mask_solid] = 0

    width_mm = card_width_px / pixels_per_mm_value
    height_mm = card_height_px / pixels_per_mm_value
    spacer = (
        float(layout.spacer_thick_mm)
        if layout.spacer_thick_mm is not None
        else DEFAULT_SWATCH_SPACER_THICK_MM
    )
    total_thickness_mm = None
    if layer_height_mm is not None:
        # With dynamic layer counts (``-1`` air slots) this is an upper bound:
        # the physical stack can be thinner than ``layer_count`` layers.
        # The optional coating film is snapped to the 0.02 mm host grid before
        # being folded into the physical stack, per the API 1.3.0 layout contract.
        coating = (
            resolve_coating_height_mm(layout.coating_height_mm)
            if layout.enable_coating
            else 0.0
        )
        total_thickness_mm = round(
            max(0.0, float(layer_height_mm)) * layer_count + spacer + coating, 6
        )

    return SwatchCardRaster(
        rgb=rgb,
        mask_solid=mask_solid,
        material_matrix=material_matrix,
        width_mm=width_mm,
        height_mm=height_mm,
        total_thickness_mm=total_thickness_mm,
        rows=rows,
        columns=columns,
        slots=tuple(slots),
    )


def select_entries(
    entries: Sequence[StackRecipeEntry],
    entry_ids: Sequence[str],
) -> list[StackRecipeEntry]:
    """Return entries in requested order, rejecting unknown identifiers."""

    if not entry_ids:
        raise SwatchCardInputError("entryIds must contain at least one entry id")
    if len(set(entry_ids)) != len(entry_ids):
        raise SwatchCardInputError("entryIds must be unique")
    lookup = {entry.entry_id: entry for entry in entries}
    selected: list[StackRecipeEntry] = []
    for entry_id in entry_ids:
        entry = lookup.get(str(entry_id))
        if entry is None:
            raise SwatchCardEntryUnknownError(
                f"Unknown swatch entry id: {entry_id}"
            )
        selected.append(entry)
    if len(selected) > MAX_CARD_SWATCHES:
        raise SwatchCardCapacityError(
            f"A single card may hold at most {MAX_CARD_SWATCHES} swatches"
        )
    return selected
