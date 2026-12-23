"""Shared structural coverage and material partition for vector models.

矢量模型共用的结构覆盖范围与材料分区；不依赖配色或磁铁挖孔网格。
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
import math
from typing import Any

from api.structured_logging import get_logger
from core import geos_buffer_fast
from core.outline_geometry import expand_outline
from core.svg_coordinate_domain import SvgCoordinateDomain

from shapely import affinity, difference, get_precision, set_precision, union_all
import shapely
from shapely.errors import GEOSException, ShapelyError
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.validation import make_valid

try:
    from shapely import disjoint_subset_union_all
except ImportError:  # pragma: no cover
    disjoint_subset_union_all = None

_log = get_logger(__name__)
_GEOS_UNION_FALLBACK_GRID_STEPS: tuple[float, ...] = (1e-7, 1e-6, 1e-5, 1e-4, 1e-3)


def _extract_polygonal_only(geom: BaseGeometry | None) -> BaseGeometry:
    """Keep only positive-area polygonal components, dropping 0D/1D remnants."""
    if geom is None or geom.is_empty:
        return GeometryCollection()
    if geom.geom_type == "Polygon":
        return geom if float(geom.area) > 0.0 else GeometryCollection()
    polygons: list[Polygon] = []

    def _collect(candidate: BaseGeometry | None) -> None:
        if candidate is None or candidate.is_empty:
            return
        if candidate.geom_type == "Polygon":
            if float(candidate.area) > 0.0:
                polygons.append(candidate)
        elif candidate.geom_type in {"MultiPolygon", "GeometryCollection"}:
            for child in candidate.geoms:
                _collect(child)

    _collect(geom)
    if not polygons:
        return GeometryCollection()
    if len(polygons) == 1:
        return polygons[0]
    return MultiPolygon(polygons)


def _fallback_grid_steps(uniform_precision: float) -> tuple[float, ...]:
    """Return escalating snap-grid steps, including coarsening above integer grids."""
    if uniform_precision <= 0.0:
        return _GEOS_UNION_FALLBACK_GRID_STEPS
    steps: list[float] = [uniform_precision]
    steps.extend(
        step for step in _GEOS_UNION_FALLBACK_GRID_STEPS if step > uniform_precision
    )
    if uniform_precision >= _GEOS_UNION_FALLBACK_GRID_STEPS[-1]:
        steps.extend(
            (
                uniform_precision * 2.0,
                uniform_precision * 4.0,
                uniform_precision * 10.0,
            )
        )
    return tuple(dict.fromkeys(steps))


def safe_union_geometries(
    geometries: Iterable[BaseGeometry | None],
    *,
    context: str,
    allow_disjoint_fast_path: bool = False,
    respect_uniform_precision: bool = False,
    polygonal_only: bool = False,
    disjoint_union_fn: Callable[..., Any] | None = ...,
    unary_union_fn: Callable[..., Any] | None = None,
    union_all_fn: Callable[..., Any] | None = None,
) -> BaseGeometry:
    """Union geometries with zero-loss fast path and deterministic GEOS recovery.

    合并一组几何体：正常合法几何保持零精度损失的快速路径；仅在 GEOS 抛出
    ``GEOSException``（如自交或非节点相交）时，依次回退到 ``make_valid`` 修复、
    递进固定网格 ``set_precision`` + ``union_all`` 与 ``buffer(0)`` 清理，绝不吞掉
    非拓扑错误。当 ``polygonal_only=True`` 时剔除退化的 0D/1D 残片。

    Args:
        geometries: Iterable of Shapely geometries to union. 待合并的几何序列。
        context: Short caller label recorded in fallback logs. 触发回退日志的调用上下文。
        allow_disjoint_fast_path: Whether to try ``disjoint_subset_union_all`` first.
            是否优先尝试稀疏不相交快速合并路径。
        respect_uniform_precision: Whether to preserve a shared positive precision grid.
            是否保留统一的既定正网格精度。
        polygonal_only: Whether to strip 0D/1D remnants from the union output.
            是否仅保留正面积多边形并剔除 0D/1D 退化残片。

    Returns:
        Combined Shapely geometry. 合并后的 Shapely 几何体。
    """
    def _finalize(result: BaseGeometry) -> BaseGeometry:
        return _extract_polygonal_only(result) if polygonal_only else result

    items = tuple(geom for geom in geometries if geom is not None and not geom.is_empty)
    if not items:
        return GeometryCollection()

    disjoint_fn = disjoint_subset_union_all if disjoint_union_fn is ... else disjoint_union_fn
    unary_fn = unary_union if unary_union_fn is None else unary_union_fn
    grid_union_fn = union_all if union_all_fn is None else union_all_fn

    uniform_precision = 0.0
    if respect_uniform_precision:
        precisions = {float(get_precision(geom)) for geom in items}
        if len(precisions) == 1:
            candidate = next(iter(precisions), 0.0)
            if math.isfinite(candidate) and candidate > 0.0:
                uniform_precision = candidate

    try:
        if uniform_precision > 0.0:
            return _finalize(grid_union_fn(items, grid_size=uniform_precision))
        if allow_disjoint_fast_path and disjoint_fn is not None:
            try:
                return _finalize(disjoint_fn(items))
            except (ShapelyError, ValueError, TypeError, RuntimeError):
                pass
        return _finalize(unary_fn(items))
    except GEOSException as exc:
        first_error = exc

    _log.warning(
        "Geometry union hit GEOS topology error; falling back to repair and fixed-grid union",
        extra={
            "event": "vector_geometry_union_geos_fallback",
            "context": context,
            "geometry_count": len(items),
            "uniform_precision": uniform_precision,
            "error_type": type(first_error).__name__,
            "error_message": str(first_error),
        },
    )

    repaired: list[BaseGeometry] = []
    for geom in items:
        fixed = geom if geom.is_valid else make_valid(geom)
        if fixed is not None and not fixed.is_empty:
            repaired.append(fixed)
    if not repaired:
        return GeometryCollection()

    last_error: GEOSException = first_error
    try:
        if uniform_precision > 0.0:
            return _finalize(grid_union_fn(repaired, grid_size=uniform_precision))
        return _finalize(unary_fn(repaired))
    except GEOSException as exc:
        last_error = exc

    grid_steps = _fallback_grid_steps(uniform_precision)
    for step in grid_steps:
        try:
            snapped = [
                set_precision(geom, step, mode="valid_output")
                for geom in repaired
            ]
            snapped = [geom for geom in snapped if geom is not None and not geom.is_empty]
            if not snapped:
                return GeometryCollection()
            return _finalize(grid_union_fn(snapped, grid_size=step))
        except GEOSException as exc:
            last_error = exc

    buffered: list[BaseGeometry] = []
    for geom in repaired:
        try:
            cleaned = geom.buffer(0)
        except GEOSException:
            cleaned = geom
        if cleaned is not None and not cleaned.is_empty:
            buffered.append(cleaned)
    if buffered:
        try:
            if uniform_precision > 0.0:
                return _finalize(grid_union_fn(buffered, grid_size=uniform_precision))
            return _finalize(unary_fn(buffered))
        except GEOSException as exc:
            last_error = exc
        for step in grid_steps:
            try:
                snapped = [
                    set_precision(geom, step, mode="valid_output")
                    for geom in buffered
                ]
                snapped = [geom for geom in snapped if geom is not None and not geom.is_empty]
                if not snapped:
                    return GeometryCollection()
                return _finalize(grid_union_fn(snapped, grid_size=step))
            except GEOSException as exc:
                last_error = exc

    raise last_error


def _finish_normalized_contour(geom, inflated, deflated):
    """Apply scalar _normalize_contours post-buffer fallback semantics."""

    if inflated is None or inflated.is_empty:
        return geom
    if deflated is None or deflated.is_empty:
        return geom
    if deflated.is_valid and deflated.geom_type in ("Polygon", "MultiPolygon"):
        result = deflated
    else:
        result = make_valid(deflated)
        if result is not None and result.geom_type == "GeometryCollection":
            polys = [
                part
                for part in result.geoms
                if part.geom_type in ("Polygon", "MultiPolygon")
            ]
            if polys:
                result = MultiPolygon(polys) if len(polys) > 1 else polys[0]
            else:
                result = deflated

    # A morphological close is extensive by definition: it may bridge a
    # narrow gap, but it must not remove valid source area. GEOS can violate
    # that invariant for a valid MultiPolygon whose components nearly touch,
    # returning only one component after the inward buffer. Compare source
    # coverage, not net area: area added elsewhere must never compensate for
    # a deleted printable component.
    if (
        geom.is_valid
        and geom.geom_type in ("Polygon", "MultiPolygon")
        and result is not None
        and not result.is_empty
        and result.geom_type in ("Polygon", "MultiPolygon")
    ):
        # DE-9IM cell ``IE`` asks whether any source interior lies in the
        # result exterior.  Unlike ``covers()``, this deliberately ignores
        # harmless boundary-only round-off, and unlike ``difference()`` it
        # does not allocate another full overlay geometry on this hot path.
        relate_pattern = getattr(geom, "relate_pattern", None)
        if callable(relate_pattern) and not relate_pattern(
            result,
            "**F******",
        ):
            source_parts = (
                tuple(geom.geoms)
                if isinstance(geom, MultiPolygon)
                else (geom,)
            )
            uncovered_parts = [
                part
                for part in source_parts
                if not part.relate_pattern(result, "**F******")
            ]
            if uncovered_parts:
                restored = unary_union([result, *uncovered_parts])
                if (
                    restored is not None
                    and not restored.is_empty
                    and restored.is_valid
                    and restored.geom_type in ("Polygon", "MultiPolygon")
                    # GEOS may report a spurious interior/exterior DE-9IM
                    # contact immediately after union even when the exact
                    # source difference is empty.  This overlay runs only on
                    # the rare local-recovery branch, never on the normal hot
                    # path.
                    and geom.difference(restored).is_empty
                ):
                    return restored
            return geom
    return result


def _is_dense_normalization_geometry(geom, close_delta_mm):
    """Return whether one geometry qualifies for the proven dense path."""

    return (
        float(close_delta_mm) == 0.03
        and isinstance(geom, MultiPolygon)
        and len(geom.geoms) >= geos_buffer_fast.MIN_DENSE_COMPONENTS
    )


def _normalize_contours(
    geom: BaseGeometry | None, close_delta_mm: float = 0.03,
) -> BaseGeometry | None:
    if geom is None or geom.is_empty:
        return geom
    try:
        positive_settings = geos_buffer_fast.BufferSettings(
            distance=close_delta_mm
        )
        inflated = None
        inflated_already_validated = False
        if _is_dense_normalization_geometry(geom, close_delta_mm):
            inflated = geos_buffer_fast.try_dense_positive_buffer(
                geom,
                positive_settings,
            )
            inflated_already_validated = inflated is not None
        if inflated is None:
            inflated = geom.buffer(
                close_delta_mm,
                quad_segs=1,
                join_style="mitre",
                mitre_limit=2.0,
            )

        negative_settings = geos_buffer_fast.BufferSettings(
            distance=-close_delta_mm
        )
        deflated = None
        if _is_dense_normalization_geometry(inflated, close_delta_mm):
            deflated = geos_buffer_fast.try_disconnected_inward_buffer(
                inflated,
                negative_settings,
                _input_already_validated=inflated_already_validated,
            )
        if deflated is None:
            deflated = inflated.buffer(
                -close_delta_mm,
                quad_segs=1,
                join_style="mitre",
                mitre_limit=2.0,
            )
        return _finish_normalized_contour(geom, inflated, deflated)
    except (ShapelyError, ValueError, TypeError):
        return geom


def _filter_backing_holes(
    geom: BaseGeometry | None, min_hole_area_mm2: float = 1.0,
) -> BaseGeometry | None:
    if geom is None or geom.is_empty:
        return geom
    if isinstance(geom, Polygon):
        holes = [hole for hole in geom.interiors if Polygon(hole).area >= min_hole_area_mm2]
        return Polygon(geom.exterior, holes)
    if isinstance(geom, MultiPolygon):
        return MultiPolygon([_filter_backing_holes(part, min_hole_area_mm2) for part in geom.geoms])
    return geom


def _prepare_footprint_base(
    source: BaseGeometry, source_units_per_unit: float = 1.0,
) -> BaseGeometry:
    # Preserve the established structural cleanup in SVG units. Converting
    # these legacy constants directly to mm would silently change the model.
    prepared = _normalize_contours(source, 0.4 / source_units_per_unit)
    prepared = _filter_backing_holes(prepared, 0.3 / source_units_per_unit**2)
    try:
        prepared = prepared.buffer(0.15 / source_units_per_unit, join_style="mitre", mitre_limit=2.0)
    except (ShapelyError, ValueError):
        pass
    return prepared


def _prepare_footprint(
    source: BaseGeometry, scale: float, source_units_per_unit: float = 1.0,
    *, return_working: bool = False,
) -> BaseGeometry:
    prepared = _prepare_footprint_base(source, source_units_per_unit)
    if return_working:
        grid = float(shapely.get_precision(source))
        return shapely.set_precision(prepared, grid) if grid > 0 else prepared
    return affinity.scale(prepared, xfact=scale, yfact=scale, origin=(0, 0))


@dataclass(frozen=True)
class VectorStructurePlan:
    """Structural footprints with an explicit physical coordinate scale.

    主体、描边与镀层轮廓；显式比例描述每个计算单位对应的毫米数。
    """

    body: BaseGeometry
    envelope: BaseGeometry
    outline: BaseGeometry
    outline_width_mm: float
    mm_per_unit: float = 1.0
    precision_grid: float = 0.0
    inner_outline_width_mm: float | None = None

    def in_units(self, geometry: BaseGeometry, mm_per_unit: float) -> BaseGeometry:
        """Reuse matching working coordinates, or project a legacy mm view.

        计算坐标相同时直接复用；旧毫米轮廓按目标单位投影。
        """
        if self.mm_per_unit == mm_per_unit:
            return geometry
        factor = self.mm_per_unit / mm_per_unit
        return affinity.scale(geometry, xfact=factor, yfact=factor, origin=(0, 0))

    def __setstate__(self, state: dict) -> None:
        """Restore the structural grid across cache copies. 恢复结构缓存的精度模型。"""
        grid = float(state.get("precision_grid", 0.0))
        for key, value in state.items():
            if grid > 0 and key in {"body", "envelope", "outline"}:
                value = shapely.set_precision(value, grid, mode="pointwise")
            object.__setattr__(self, key, value)


def outline_envelope(
    body: BaseGeometry, width: float, grid: float = 0.0, *, inner_width: float | None = None,
) -> BaseGeometry:
    """Bound acute miter tips by the requested expansion on both axes."""
    if body.is_empty:
        return body
    inner = width if inner_width is None else inner_width
    envelope = expand_outline(body, width, inner, join_style="mitre", mitre_limit=2.0)
    if width <= 0:
        return envelope
    x0, y0, x1, y1 = body.bounds
    return shapely.intersection(
        envelope,
        box(x0 - width, y0 - width, x1 + width, y1 + width), grid_size=grid,
    )


def resolve_structure_plan(
    analysis: object, outline_width_mm: float = 0.0,
    inner_outline_width_mm: float | None = None,
) -> VectorStructurePlan:
    """Resolve structure independently of color partition and mesh mutations.

    独立于色块分割和网格挖孔计算结构；分块后的计划直接复用。

    Args:
        analysis: SVG analysis with a source silhouette. SVG 解析结果。
        outline_width_mm: Exterior expansion in mm. 外轮廓宽度，单位毫米。
        inner_outline_width_mm: Hole expansion in mm, or match exterior if omitted.

    Returns:
        Shared structural footprints in mm. 共用的毫米结构范围。
    """
    from core.vector_layer_geometry import resolve_vector_writer_grid_mm

    inner = outline_width_mm if inner_outline_width_mm is None else inner_outline_width_mm
    if not math.isfinite(inner) or inner < 0:
        raise ValueError("Inner outline width must be non-negative and finite.")
    existing = getattr(analysis, "structure_plan", None)
    if isinstance(existing, VectorStructurePlan):
        existing_inner = existing.inner_outline_width_mm
        if existing_inner is None:
            existing_inner = existing.outline_width_mm
        if existing.outline_width_mm == outline_width_mm and existing_inner == inner:
            return existing
        if outline_width_mm == 0 and inner == 0:
            return VectorStructurePlan(
                existing.body, existing.body, GeometryCollection(), 0.0,
                existing.mm_per_unit, existing.precision_grid,
            )
        raise ValueError("Rebuild the global vector structure before changing a tiled outline width.")
    source = None
    for name in ("silhouette",):
        candidate = getattr(analysis, name, None)
        if isinstance(candidate, BaseGeometry) and not candidate.is_empty:
            source = candidate
            break
    if source is None:
        # Older cached analyses may have no silhouette. Prefer pre-match
        # geometry; never derive structural coverage from modified meshes.
        records = getattr(analysis, "clipped_shapes", None)
        if not isinstance(records, (list, tuple)) or not records:
            records = getattr(analysis, "matched_shapes", [])
        geometries = [
            item["geometry"] for item in records or []
            if isinstance(item, dict)
            and isinstance(item.get("geometry"), BaseGeometry)
        ]
        source = safe_union_geometries(
            geometries,
            context="structure_plan",
            polygonal_only=True,
        )
    scale = float(getattr(analysis, "scale_factor", 1.0))
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError("Vector structural scale must be positive and finite.")
    if not math.isfinite(outline_width_mm) or outline_width_mm < 0:
        raise ValueError("Vector outline width must be non-negative and finite.")
    svg_domain = getattr(analysis, "svg_coordinate_domain", None)
    if not isinstance(svg_domain, SvgCoordinateDomain):
        svg_domain = None
    plan_scale = scale if svg_domain is not None else 1.0
    width = outline_width_mm / plan_scale
    su = float(svg_domain.source_units_per_unit) if svg_domain is not None else 1.0
    domain_key = (
        (float(svg_domain.grid_size), float(svg_domain.mm_per_unit), su)
        if svg_domain is not None
        else None
    )

    structure_cache = getattr(analysis, "structure_cache", None)
    cache_source = getattr(analysis, "structure_cache_source", None)
    cache_active = (
        isinstance(structure_cache, dict)
        and isinstance(cache_source, tuple)
        and len(cache_source) == 2
        and source is cache_source[0]
    )
    silhouette_variant = cache_source[1] if cache_active else None
    body_key = ("body", silhouette_variant, float(scale), domain_key)
    prepared_key = ("prepared", silhouette_variant, su)
    outline_key = ("outline", body_key, float(outline_width_mm), float(inner))

    if cache_active and outline_key in structure_cache:
        cached_body, cached_envelope, cached_outline = structure_cache[outline_key]
        return VectorStructurePlan(
            cached_body, cached_envelope, cached_outline, outline_width_mm, plan_scale,
            svg_domain.grid_size if svg_domain is not None else 0.0,
            inner_outline_width_mm=inner,
        )

    if cache_active and body_key in structure_cache:
        body = structure_cache[body_key]
    else:
        if cache_active and prepared_key in structure_cache:
            prepared = structure_cache[prepared_key]
        else:
            prepared = _prepare_footprint_base(source, su)
            if cache_active:
                if len(structure_cache) >= 16:
                    structure_cache.pop(next(iter(structure_cache)))
                structure_cache[prepared_key] = prepared
        if svg_domain is not None:
            grid = float(shapely.get_precision(source))
            body = shapely.set_precision(prepared, grid) if grid > 0 else prepared
        else:
            body = affinity.scale(prepared, xfact=scale, yfact=scale, origin=(0, 0))
        if cache_active:
            if len(structure_cache) >= 16:
                structure_cache.pop(next(iter(structure_cache)))
            structure_cache[body_key] = body

    envelope = outline_envelope(
        body, width, svg_domain.grid_size if svg_domain is not None else 0.0,
        inner_width=inner / plan_scale,
    )
    outline = GeometryCollection()
    if (outline_width_mm > 0 or inner > 0) and not envelope.is_empty:
        writer_grid_mm = resolve_vector_writer_grid_mm(
            max(abs(value) for value in envelope.bounds) * plan_scale
        )
        if svg_domain is None:
            # Legacy millimetre analyses must put all three footprints on
            # the same grid. Snapping only the subtraction leaves fine seams.
            body = shapely.set_precision(body, writer_grid_mm)
            envelope = shapely.set_precision(envelope, writer_grid_mm)
        outline = difference(
            envelope, body,
            grid_size=svg_domain.grid_size if svg_domain is not None else writer_grid_mm,
        )
    if cache_active:
        if len(structure_cache) >= 16:
            structure_cache.pop(next(iter(structure_cache)))
        structure_cache[outline_key] = (body, envelope, outline)
    return VectorStructurePlan(
        body, envelope, outline, outline_width_mm, plan_scale,
        svg_domain.grid_size if svg_domain is not None else 0.0,
        inner_outline_width_mm=inner,
    )
