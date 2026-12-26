"""HTTP contracts for the shared material-pool core."""
from __future__ import annotations
from typing import Annotated, Literal
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator
from core.material_color_solver import DEFAULT_LAYER_COUNT, DEFAULT_LAYER_HEIGHT_MM
from core.material_pool_selector import MAX_OPTIONS, MAX_POOL_SIZE, MAX_SLOTS, validate_pool_selection
from core.single_stage.material_files import _normalize_relative_directory_name
DirectoryName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512), AfterValidator(_normalize_relative_directory_name)]
Weight = Annotated[float, Field(ge=0, strict=True)]
Channel = Annotated[float, Field(strict=True)]
class PoolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    k: int = Field(strict=True, ge=1, le=MAX_SLOTS)
    locked: tuple[DirectoryName, ...] = ()
    excluded: tuple[DirectoryName, ...] = ()
    brands: frozenset[str] = frozenset()
    series: frozenset[str] = frozenset()
    families: frozenset[str] = frozenset()
    allow_mixed_families: bool = False
    color_groups: frozenset[str] = frozenset()
    hue_buckets: frozenset[str] = frozenset()
    owned: tuple[DirectoryName, ...] = ()
    owned_only: bool = False
    must_include: tuple[DirectoryName, ...] = ()
class MaterialPoolRequest(BaseModel):
    """Compatibility mapping for the Issue #350 request shape."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    material_directory_names: list[DirectoryName] = Field(min_length=1, max_length=MAX_POOL_SIZE)
    target_count: int = Field(strict=True, ge=1, le=MAX_SLOTS)
    locked_materials: list[DirectoryName] | None = Field(default=None, max_length=MAX_SLOTS)
    excluded_materials: list[DirectoryName] | None = Field(default=None, max_length=MAX_POOL_SIZE)
    brands: frozenset[str] = frozenset()
    families: frozenset[str] = frozenset()
    allow_mixed_families: bool = False
    color_groups: frozenset[str] = frozenset()
    series: frozenset[str] = frozenset()
    hue_buckets: frozenset[str] = frozenset()
    owned_materials: list[DirectoryName] | None = Field(default=None, max_length=MAX_POOL_SIZE)
    owned_only: bool = False
    must_include_materials: list[DirectoryName] | None = Field(default=None, max_length=MAX_SLOTS)
    baseline_materials: list[DirectoryName] | None = Field(default=None, min_length=1, max_length=MAX_SLOTS)
    layer_count: int = Field(default=DEFAULT_LAYER_COUNT, strict=True)
    layer_height_mm: float = Field(default=DEFAULT_LAYER_HEIGHT_MM, strict=True)
    top_n: int = Field(default=3, ge=1, le=MAX_OPTIONS, strict=True)
    color_space: Literal["rgb", "lab"] = "rgb"
    mode: Literal["planar_multicolor", "layer_swap_relief", "volumetric_dual_wall"] = "planar_multicolor"
    target_colors: list[tuple[Channel, Channel, Channel]] | None = Field(default=None, min_length=1, max_length=65536)
    pixel_weights: list[Weight] | None = Field(default=None, min_length=1, max_length=65536)
    @property
    def pool_request(self) -> PoolRequest:
        return PoolRequest(
            k=self.target_count,
            locked=tuple(self.locked_materials or ()),
            excluded=tuple(self.excluded_materials or ()),
            brands=self.brands,
            series=self.series,
            families=self.families,
            allow_mixed_families=self.allow_mixed_families,
            color_groups=self.color_groups,
            hue_buckets=self.hue_buckets,
            owned=tuple(self.owned_materials or ()),
            owned_only=self.owned_only,
            must_include=tuple(self.must_include_materials or ()),
        )
    @model_validator(mode="after")
    def validate_selection(self) -> "MaterialPoolRequest":
        validate_pool_selection(self.material_directory_names, self.target_count, self.locked_materials, self.baseline_materials, self.layer_count, self.layer_height_mm, self.top_n)
        if self.target_colors is not None and self.pixel_weights is not None and len(self.target_colors) != len(self.pixel_weights): raise ValueError("pixel_weights must have one value per target color")
        if set(self.locked_materials or ()) & set(self.excluded_materials or ()): raise ValueError("locked_materials and excluded_materials conflict")
        if set(self.must_include_materials or ()) & set(self.excluded_materials or ()): raise ValueError("must_include_materials and excluded_materials conflict")
        return self
