"""HTTP schemas for the generic Workshop API 1.3.0 stack-result bridge.

通用 Workshop API 1.3.0 叠色快照与色卡导出 HTTP 模型。

The wire field names mirror the public Workshop API 1.3.0 ``stack-result.read`` and
``swatch-card.export`` payload schemas verbatim
so the trusted host frontend can forward values to the sandboxed module with
minimal translation. Binary RPC payloads (PNG preview and Uint16 ownership
map) travel as base64 strings across HTTP and are re-materialized as
``ArrayBuffer`` by the host bridge.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

_HEX_PATTERN = r"^#[0-9A-F]{6}$"
_ENTRY_ID_PATTERN = r"^e_[0-9a-f]{16}$"
_SNAPSHOT_ID_PATTERN = r"^snap_[A-Za-z0-9_-]{16,64}$"
_DOWNLOAD_TOKEN_PATTERN = r"^dl_[A-Za-z0-9_-]{16,64}$"
_FILE_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.(3mf|zip)$"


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


class SwatchCardLayoutRequest(_StrictModel):
    columns: int = Field(default=8, ge=1, le=16)
    swatch_width_mm: float = Field(alias="swatchWidthMm", ge=4.0, le=40.0)
    swatch_height_mm: float = Field(alias="swatchHeightMm", ge=4.0, le=40.0)
    gap_mm: float = Field(alias="gapMm", ge=0.4, le=10.0)
    margin_mm: float = Field(alias="marginMm", ge=1.0, le=15.0)
    spacer_thick_mm: float | None = Field(
        default=None, alias="spacerThickMm", ge=0.2, le=5.0
    )
    include_orientation_notch: bool = Field(
        default=True, alias="includeOrientationNotch"
    )
    separate_backing: bool = Field(default=False, alias="separateBacking")
    enable_coating: bool = Field(default=False, alias="enableCoating")
    coating_height_mm: float = Field(
        default=0.08, alias="coatingHeightMm", ge=0.04, le=0.12
    )


class SwatchCardGenerateRequest(_StrictModel):
    """Request body for ``POST /api/convert/swatch-card``.

    ``mode="card"`` mirrors ``SwatchCardGenerateSingleRequest`` and accepts the
    optional active converter target (``printerId`` / ``slicer`` /
    ``nozzleSize``). ``mode="bundle"`` mirrors
    ``SwatchCardGenerateBundleRequest`` and accepts ``bundleTitle`` plus
    ``cardDownloadTokens``. ``fileId`` on the artifact is an HTTP transport
    extension consumed by the trusted host bridge; it is never forwarded to a
    sandboxed module.
    """

    session_id: str = Field(alias="sessionId", min_length=1, max_length=200)
    snapshot_id: str = Field(alias="snapshotId", pattern=_SNAPSHOT_ID_PATTERN)
    mode: Literal["card", "bundle"] = "card"
    card_index: int = Field(
        default=1,
        alias="cardIndex",
        ge=1,
        le=256,
        description="Transport parity only; it names the exported card.",
    )
    total_cards: int = Field(
        default=1,
        alias="totalCards",
        ge=1,
        le=256,
        description="Transport parity only; it does not affect the artifact.",
    )
    card_title: str = Field(
        default="Swatch Card",
        alias="cardTitle",
        min_length=1,
        max_length=120,
        description="Transport parity only; it does not affect the artifact.",
    )
    entry_ids: list[str] | None = Field(default=None, alias="entryIds")
    layout: SwatchCardLayoutRequest | None = None
    bundle_title: str | None = Field(
        default=None, alias="bundleTitle", min_length=1, max_length=120
    )
    card_download_tokens: list[
        Annotated[str, Field(pattern=_DOWNLOAD_TOKEN_PATTERN)]
    ] | None = Field(default=None, alias="cardDownloadTokens")
    use_active_converter_target: bool = Field(
        default=True, alias="useActiveConverterTarget"
    )
    # None means "not supplied by the caller"; the route falls back to the
    # host default device target so the transport field stays optional.
    printer_id: str | None = Field(default=None, alias="printerId")
    slicer: str | None = Field(default=None)
    custom_3mf_template_id: str | None = Field(
        default=None, alias="custom3mfTemplateId"
    )
    nozzle_size: str | None = Field(default=None, alias="nozzleSize")
    device_profile_id: str | None = Field(default=None, alias="deviceProfileId")
    build_plate_id: str | None = Field(default=None, alias="buildPlateId")
    enable_wipe_tower_auto_placement: bool = Field(
        default=True, alias="enableWipeTowerAutoPlacement"
    )

    @model_validator(mode="after")
    def mode_payload_is_consistent(self) -> "SwatchCardGenerateRequest":
        if self.mode == "card":
            if not self.entry_ids:
                raise ValueError("card mode requires entryIds")
            if self.layout is None:
                raise ValueError("card mode requires layout")
            if len(set(self.entry_ids)) != len(self.entry_ids):
                raise ValueError("entryIds must be unique")
            if len(self.entry_ids) > 256:
                raise ValueError("entryIds must contain at most 256 entries")
        else:
            tokens = self.card_download_tokens or []
            if len(tokens) < 2:
                raise ValueError("bundle mode requires at least two cardDownloadTokens")
            if len(set(tokens)) != len(tokens):
                raise ValueError("cardDownloadTokens must be unique")
            if len(tokens) > 256:
                raise ValueError("cardDownloadTokens must contain at most 256 tokens")
        return self


class SwatchCardArtifact(_StrictModel):
    download_token: str = Field(alias="downloadToken", pattern=_DOWNLOAD_TOKEN_PATTERN)
    file_id: str = Field(alias="fileId", min_length=1)
    file_name: str = Field(alias="fileName", pattern=_FILE_NAME_PATTERN)
    mime_type: Literal["model/3mf", "application/zip"] = Field(alias="mimeType")
    size_bytes: int = Field(alias="sizeBytes", ge=1)
    card_index: int | None = Field(default=None, alias="cardIndex", ge=1, le=256)
    entry_count: int = Field(alias="entryCount", ge=1, le=65534)
    plate_width_mm: float | None = Field(
        default=None, alias="plateWidthMm", gt=0
    )
    plate_height_mm: float | None = Field(
        default=None, alias="plateHeightMm", gt=0
    )
    total_thickness_mm: float | None = Field(
        default=None, alias="totalThicknessMm", gt=0
    )
    expires_at: str = Field(alias="expiresAt", min_length=10, max_length=64)
    warnings: list[str] = Field(default_factory=list, max_length=16)


class SwatchCardGenerateResponse(_StrictModel):
    kind: Literal["card", "bundle"]
    artifact: SwatchCardArtifact


__all__ = [
    "StackFilamentSlot",
    "StackPixelOwnershipMap",
    "StackPreviewImage",
    "StackResultSnapshot",
    "StackSnapshotDimensions",
    "StackSnapshotRequest",
    "StackSnapshotResponse",
    "StackUniqueRecipeEntry",
    "SwatchCardArtifact",
    "SwatchCardGenerateRequest",
    "SwatchCardGenerateResponse",
    "SwatchCardLayoutRequest",
]
