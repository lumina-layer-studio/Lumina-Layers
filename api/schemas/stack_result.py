"""HTTP schemas for the generic Workshop API 1.3.0 stack-result bridge.

通用 Workshop API 1.3.0 叠层快照 HTTP 模型。

The wire field names mirror the versioned Workshop RPC stack-result
contract so the trusted host frontend can forward values to the sandboxed
module with minimal translation. Binary RPC payloads (PNG preview and
Uint16 ownership map) travel as base64 strings across HTTP and are
re-materialized as ``ArrayBuffer`` by the host bridge. The request and
response carry no live editor hints; the host frontend assembles those
from its own converter and settings state.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

_HEX_PATTERN = r"^#[0-9A-F]{6}$"
_ENTRY_ID_PATTERN = r"^e_[0-9a-f]{16}$"
_SNAPSHOT_ID_PATTERN = r"^snap_[A-Za-z0-9_-]{16,64}$"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class StackSnapshotRequest(_StrictModel):
    """Request body for ``POST /api/convert/stack-snapshot``."""

    session_id: str = Field(alias="sessionId", min_length=1, max_length=200)
    expected_editor_content_revision: int | None = Field(
        default=None,
        alias="expectedEditorContentRevision",
        ge=0,
    )
    include_preview_png: bool = Field(default=True, alias="includePreviewPng")
    include_pixel_map: bool = Field(default=True, alias="includePixelMap")
    include_source_image: bool = Field(
        default=False, alias="includeSourceImage", strict=True
    )


class StackFilamentSlot(_StrictModel):
    slot_id: int = Field(alias="slotId", ge=0, le=63)
    role: Literal["color", "backing", "virtual"]
    display_name: str = Field(alias="displayName", min_length=1, max_length=160)
    brand: str | None = Field(default=None, max_length=120)
    hex: str = Field(pattern=_HEX_PATTERN)
    rgb: list[int] = Field(min_length=3, max_length=3)
    td_mm: float | None = Field(default=None, alias="tdMm", ge=0, le=100)
    is_virtual: bool = Field(alias="isVirtual")


class StackUniqueRecipeEntry(_StrictModel):
    entry_index: int = Field(alias="entryIndex", ge=0, le=65534)
    entry_id: str = Field(alias="entryId", pattern=_ENTRY_ID_PATTERN)
    matched_hex: str = Field(alias="matchedHex", pattern=_HEX_PATTERN)
    matched_rgb: list[int] = Field(alias="matchedRgb", min_length=3, max_length=3)
    cie_lab: list[float] = Field(alias="cieLab", min_length=3, max_length=3)
    cie_lch: list[float] = Field(alias="cieLch", min_length=3, max_length=3)
    layer_stack_top_to_bottom: list[int] = Field(
        alias="layerStackTopToBottom",
        min_length=1,
        max_length=32,
    )
    effective_layer_count: int = Field(alias="effectiveLayerCount", ge=1, le=32)
    top_filament_slot_id: int = Field(alias="topFilamentSlotId", ge=0, le=63)
    dominant_filament_slot_id: int = Field(
        alias="dominantFilamentSlotId", ge=0, le=63
    )
    has_region_override: bool = Field(alias="hasRegionOverride")
    has_virtual_material: bool = Field(alias="hasVirtualMaterial")
    pixel_count: int = Field(alias="pixelCount", ge=1)
    area_ratio: float = Field(alias="areaRatio", ge=0, le=1)
    bbox_px: list[int] = Field(alias="bboxPx", min_length=4, max_length=4)
    representative_pixel_px: list[int] = Field(
        alias="representativePixelPx", min_length=2, max_length=2
    )


class StackPixelOwnershipMap(_StrictModel):
    encoding: Literal["uint16-le-row-major"] = "uint16-le-row-major"
    width_px: int = Field(alias="widthPx", ge=1, le=16384)
    height_px: int = Field(alias="heightPx", ge=1, le=16384)
    transparent_sentinel: Literal[65535] = Field(
        default=65535, alias="transparentSentinel"
    )
    index_buffer_base64: str = Field(alias="indexBufferBase64", min_length=1)


class StackPreviewImage(_StrictModel):
    mime_type: Literal["image/png"] = Field(
        default="image/png", alias="mimeType"
    )
    width_px: int = Field(alias="widthPx", ge=1, le=16384)
    height_px: int = Field(alias="heightPx", ge=1, le=16384)
    png_base64: str = Field(alias="pngBase64", min_length=1)


class StackSnapshotDimensions(_StrictModel):
    image_width_px: int = Field(alias="imageWidthPx", ge=1, le=16384)
    image_height_px: int = Field(alias="imageHeightPx", ge=1, le=16384)
    solid_pixel_count: int = Field(alias="solidPixelCount", ge=1)
    physical_width_mm: float = Field(alias="physicalWidthMm", gt=0, le=2000)
    physical_height_mm: float = Field(alias="physicalHeightMm", gt=0, le=2000)


class StackResultSnapshot(_StrictModel):
    snapshot_id: str = Field(alias="snapshotId", pattern=_SNAPSHOT_ID_PATTERN)
    captured_at: str = Field(alias="capturedAt", min_length=10, max_length=64)
    expires_at: str = Field(alias="expiresAt", min_length=10, max_length=64)
    content_revision: int = Field(alias="contentRevision", ge=0)
    source_kind: Literal["raster", "svg"] = Field(alias="sourceKind")
    color_mode: str = Field(alias="colorMode", min_length=1, max_length=64)
    material_source: Literal["lut", "material_archive"] = Field(
        alias="materialSource"
    )
    layer_order: Literal["Top2Bottom"] = Field(
        default="Top2Bottom", alias="layerOrder"
    )
    max_layer_count: int = Field(alias="maxLayerCount", ge=1, le=32)
    dynamic_layer_count: bool = Field(alias="dynamicLayerCount")
    layer_height_mm: float = Field(alias="layerHeightMm", gt=0, le=2.0)
    spacer_thick_mm: float = Field(alias="spacerThickMm", ge=0, le=10.0)
    dimensions: StackSnapshotDimensions
    filaments: list[StackFilamentSlot] = Field(min_length=1, max_length=64)
    entries: list[StackUniqueRecipeEntry] = Field(min_length=1, max_length=65534)
    preview_image: StackPreviewImage | None = Field(
        default=None, alias="previewImage"
    )
    pixel_map: StackPixelOwnershipMap | None = Field(default=None, alias="pixelMap")
    source_image: StackPreviewImage | None = Field(
        default=None, alias="sourceImage"
    )

    @model_serializer(mode="wrap")
    def _omit_absent_source_image(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        payload = handler(self)
        if self.source_image is None:
            payload.pop("sourceImage", None)
            payload.pop("source_image", None)
        return payload


class StackSnapshotResponse(_StrictModel):
    """Response body for ``POST /api/convert/stack-snapshot``."""

    available: bool
    reason: Literal["no-active-session", "no-committed-preview"] | None = None
    snapshot: StackResultSnapshot | None = None

    @model_validator(mode="after")
    def availability_is_consistent(self) -> "StackSnapshotResponse":
        if self.available and self.snapshot is None:
            raise ValueError("available snapshots require a snapshot payload")
        if not self.available and self.reason is None:
            raise ValueError("unavailable snapshots require a reason")
        return self


__all__ = [
    "StackFilamentSlot",
    "StackPixelOwnershipMap",
    "StackPreviewImage",
    "StackResultSnapshot",
    "StackSnapshotDimensions",
    "StackSnapshotRequest",
    "StackSnapshotResponse",
    "StackUniqueRecipeEntry",
]
