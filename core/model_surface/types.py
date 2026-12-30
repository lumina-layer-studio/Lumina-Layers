from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from shapely.geometry import MultiPolygon, Polygon

MODEL_SURFACE_FATAL_ERRORS = (MemoryError,)
MODEL_SURFACE_ARTWORK_NO_OVERLAP = "model_surface_artwork_no_overlap"
MODEL_SURFACE_SELECTION_TOO_COMPLEX = "model_surface_selection_too_complex"

DEFAULT_SURFACE_ANGLE_TOLERANCE_DEG = 5.0
MIN_SURFACE_ANGLE_TOLERANCE_DEG = 0.5
MAX_SURFACE_ANGLE_TOLERANCE_DEG = 35.0
SURFACE_ANGLE_TOLERANCE_DECIMALS = 4
DEFAULT_SURFACE_PLANE_TOLERANCE_MM = 0.25
MIN_SURFACE_PLANE_TOLERANCE_MM = 0.02
MAX_SURFACE_PLANE_TOLERANCE_MM = 5.0
SURFACE_PLANE_TOLERANCE_DECIMALS = 4


@dataclass(frozen=True)
class SurfaceSelectionOptions:
    """User-configurable tolerance parameters for model-surface region growing.

    可由用户调节的模型覆面选区容差参数。
    """

    angle_tolerance_deg: float = DEFAULT_SURFACE_ANGLE_TOLERANCE_DEG
    plane_tolerance_mm: float = DEFAULT_SURFACE_PLANE_TOLERANCE_MM
    include_same_plane_disconnected: bool = False

    def clamped(self) -> SurfaceSelectionOptions:
        angle = round(
            max(
                MIN_SURFACE_ANGLE_TOLERANCE_DEG,
                min(MAX_SURFACE_ANGLE_TOLERANCE_DEG, float(self.angle_tolerance_deg)),
            ),
            SURFACE_ANGLE_TOLERANCE_DECIMALS,
        )
        plane = round(
            max(
                MIN_SURFACE_PLANE_TOLERANCE_MM,
                min(MAX_SURFACE_PLANE_TOLERANCE_MM, float(self.plane_tolerance_mm)),
            ),
            SURFACE_PLANE_TOLERANCE_DECIMALS,
        )
        return SurfaceSelectionOptions(
            angle_tolerance_deg=angle,
            plane_tolerance_mm=plane,
            include_same_plane_disconnected=bool(self.include_same_plane_disconnected),
        )


class ModelSurfaceError(ValueError):
    """Domain error for model-surface workflow.

    模型覆面流程的领域错误。
    """


class EdgeMode(str, Enum):
    """Artwork edge handling mode for selected model surfaces.

    选中模型表面的画面边缘处理模式。
    """

    EDGE_TO_EDGE = "edge_to_edge"
    INSET = "inset"


@dataclass(frozen=True)
class MeshSummary:
    """Public mesh quality summary in millimeters.

    面向接口和界面的毫米单位模型质量摘要。
    """

    vertex_count: int
    face_count: int
    bounds_min_mm: tuple[float, float, float]
    bounds_max_mm: tuple[float, float, float]
    extents_mm: tuple[float, float, float]
    is_watertight: bool
    is_winding_consistent: bool
    body_count: int
    unit_warning: str | None
    cleanup: dict[str, Any] | None = None

    def to_public_dict(self) -> dict[str, Any]:
        """Return a JSON-safe representation.

        返回适合 JSON 序列化的公开数据。
        """

        return asdict(self)


@dataclass(frozen=True)
class LoadedSurfaceMesh:
    """Loaded mesh plus immutable summary for model-surface operations.

    用于模型覆面操作的已加载网格和不可变摘要。
    """

    path: Path
    mesh: Any
    summary: MeshSummary
    original_to_cleaned_face_map: Any = None
    cleaned_to_original_face_map: Any = None

    def map_original_face_index(self, raw_face_index: int) -> int | None:
        """Map a raw file face index to the cleaned mesh face index.

        Returns ``None`` if the raw face was dropped as degenerate during cleanup.
        Raises ``IndexError`` if ``raw_face_index`` is out of bounds.
        """

        if self.original_to_cleaned_face_map is None:
            face_count = len(self.mesh.faces)
            if raw_face_index < 0 or raw_face_index >= face_count:
                raise IndexError(raw_face_index)
            return int(raw_face_index)
        if raw_face_index < 0 or raw_face_index >= len(self.original_to_cleaned_face_map):
            raise IndexError(raw_face_index)
        mapped = int(self.original_to_cleaned_face_map[raw_face_index])
        return None if mapped < 0 else mapped

    def map_cleaned_face_index(self, cleaned_face_index: int) -> int:
        """Map a cleaned mesh face index back to its original file face index."""

        if self.cleaned_to_original_face_map is None:
            return int(cleaned_face_index)
        if cleaned_face_index < 0 or cleaned_face_index >= len(self.cleaned_to_original_face_map):
            raise IndexError(cleaned_face_index)
        return int(self.cleaned_to_original_face_map[cleaned_face_index])


@dataclass(frozen=True)
class PlaneFrame:
    """Local 2D frame anchored on a selected 3D plane.

    锚定在选中三维平面上的局部二维坐标系。
    """

    origin: tuple[float, float, float]
    normal: tuple[float, float, float]
    u_axis: tuple[float, float, float]
    v_axis: tuple[float, float, float]


@dataclass(frozen=True)
class SurfaceSelection:
    """Connected planar face selection from a triangle mesh.

    从三角网格中选出的连通平面区域。
    """

    face_indices: tuple[int, ...]
    normal: tuple[float, float, float]
    plane_origin: tuple[float, float, float]
    area_mm2: float
    face_count: int
    seed_mode: str | None = None
    seed_face_index: int | None = None
    candidate_id: str | None = None
    angle_tolerance_deg: float | None = None
    plane_tolerance_mm: float | None = None
    include_same_plane_disconnected: bool = False


@dataclass(frozen=True)
class SurfaceCandidate:
    """Printable planar candidate surfaced for interactive selection.

    可在交互界面中选择的可打印平面候选区域。
    """

    id: str
    face_index: int
    face_indices: tuple[int, ...]
    normal: tuple[float, float, float]
    plane_origin: tuple[float, float, float]
    area_mm2: float
    face_count: int
    footprint: Any
    cleaned_face_index: int | None = None
    union_group: tuple[int, int] | None = None


@dataclass(frozen=True)
class SurfaceIsland:
    outer: tuple[tuple[float, float], ...]
    holes: tuple[tuple[tuple[float, float], ...], ...] = ()


@dataclass(frozen=True)
class SurfaceFootprint:
    """Projected 2D footprint of a selected model surface.

    选中模型表面投影后的二维轮廓。
    """

    frame: PlaneFrame
    outer: tuple[tuple[float, float], ...]
    holes: tuple[tuple[tuple[float, float], ...], ...]
    bounds_min: tuple[float, float]
    bounds_max: tuple[float, float]
    bounds_width_mm: float
    bounds_height_mm: float
    area_mm2: float
    hole_count: int
    # Mesh provenance anchors thickness rays to the selected surface, even
    # when its fitted plane crosses a shallow cavity.
    face_indices: tuple[int, ...] = ()
    extra_islands: tuple[SurfaceIsland, ...] = ()

    @property
    def islands(self) -> tuple[SurfaceIsland, ...]:
        return (SurfaceIsland(self.outer, self.holes), *self.extra_islands)

    def to_shapely(self) -> Polygon | MultiPolygon:
        from shapely.geometry import MultiPolygon, Polygon

        polygons = [Polygon(part.outer, part.holes) for part in self.islands]
        return polygons[0] if len(polygons) == 1 else MultiPolygon(polygons)


@dataclass(frozen=True)
class SurfaceThicknessProfile:
    """Fast pre-converter thickness profile sampled across the selected footprint.

    在调用颜色转换器前采样的选中表面厚度分布。
    """

    depth_min_mm: float
    depth_p10_mm: float
    depth_median_mm: float
    bulk_thickness_mm: float
    thin_area_ratio: float
    valid_sample_count: int = 0


@dataclass(frozen=True)
class EmbeddingReport:
    """Structured diagnostic summary of 3D solid-bounded embedding and adaptations.

    三维实体边界嵌入及自动适配的结构化诊断报告。
    """

    requested_layers: int
    effective_layers_min: int
    effective_layers_max: int
    trimmed_area_ratio: float
    coating_adjusted: bool
    back_skin_mm: float
    auto_flipped_up: bool
    depth_min_mm: float
    depth_p10_mm: float
    depth_median_mm: float
    adaptations: list[str] = field(default_factory=list)

    def to_public_dict(self) -> dict[str, Any]:
        """Return a JSON-safe representation."""

        return asdict(self)


@dataclass(frozen=True)
class SurfaceDecalSpec:
    """One surface artwork stack bound to a selected footprint.

    绑定到指定表面轮廓的单个覆面图案规格。
    """

    pattern_scene: Any
    footprint: SurfaceFootprint
    pocket_depth_mm: float
    back_skin_mm: float | None = None
    layer_height_mm: float | None = None
