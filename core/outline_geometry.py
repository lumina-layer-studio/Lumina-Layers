"""Grow the two sides of a silhouette without changing its original topology."""

from collections.abc import Mapping

from shapely.geometry.base import BaseGeometry
from shapely.ops import polygonize, unary_union


def outline_widths(params: Mapping) -> tuple[float, float]:
    """Resolve physical widths. Older clients used one width for both sides."""
    outer = float(params.get("outline_width", 2.0)) if params.get("enable_outline") else 0.0
    enabled = params.get("enable_inner_outline")
    if enabled is None:
        return outer, outer
    return outer, float(params.get("inner_outline_width", 2.0)) if enabled else 0.0


def expand_outline(body: BaseGeometry, outer: float, inner: float, **options: str | float) -> BaseGeometry:
    """Classify bounded background faces before buffering, including nested islands."""
    expanded = body.buffer(outer, **options) if outer else body
    if outer == inner or body.is_empty or (body.geom_type == "Polygon" and not body.interiors):
        return expanded
    # Node the edges at shared vertices before polygonizing. Four point-touching
    # polygons can bound a face even when none has its own interior ring.
    edges = unary_union(body.boundary)
    voids = unary_union(list(polygonize(edges))).difference(body)
    if voids.is_empty:
        return expanded
    exterior = expanded.difference(voids)
    if not inner:
        return exterior
    return exterior.union(body.buffer(inner, **options).intersection(voids))
