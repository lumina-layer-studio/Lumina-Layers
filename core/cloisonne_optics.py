"""Optical recipe footprints on the confirmed image grid, clipped to the enamel."""
from typing import TYPE_CHECKING

import manifold3d as m3d
import numpy as np
import shapely
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from core.manifold_compat import cross_section_positive


if TYPE_CHECKING:
    from core.cloisonne import EnamelCell


def _polygons(section: m3d.CrossSection) -> BaseGeometry:
    if section.is_empty():
        return Polygon()
    polygons = []
    for piece in section.decompose():
        outer, *holes = piece.to_polygons()
        polygons.append(Polygon(outer, holes))
    return shapely.multipolygons(polygons)


def _separate_ring_contacts(shape: BaseGeometry, grid: float) -> BaseGeometry:
    """Trim only tangent ring vertices introduced by clipping a run to the wire."""
    rings = shapely.get_rings(shapely.get_parts(shape))
    coords, indices = shapely.get_coordinates(rings, return_index=True)
    # Omit the repeated closure point of each ring.
    points, counts = np.unique(coords[:-1][indices[:-1] == indices[1:]], axis=0, return_counts=True)
    touching = points[counts > 1]
    if touching.size:
        x, y = touching.T
        radius = 4 * grid
        relief = shapely.union_all(shapely.box(x-radius, y-radius, x+radius, y+radius))
        shape = shape.difference(relief)
    if shape.geom_type not in {"Polygon", "MultiPolygon"}:
        from core.vector_layer_geometry import _printable_polygon_parts
        return shapely.multipolygons(_printable_polygon_parts(shape))
    return shape


def pixel_fills(rgb: np.ndarray, stacks: np.ndarray, solid: np.ndarray, pitch: float,
                enamel: BaseGeometry) -> list["EnamelCell"]:
    from core.cloisonne import EnamelCell
    from core.cloisonne_mesh import _section

    # Equal visible colours may encode different stacks or manual materials.
    keys = np.column_stack((stacks[solid], rgb[solid]))
    unique, ids = np.unique(keys, axis=0, return_inverse=True)
    labels = np.full(solid.shape, -1, np.int32)
    labels[solid] = ids.ravel()
    labels = np.pad(labels, ((0, 0), (1, 1)), constant_values=-2)
    row, col = np.nonzero(labels[:, 1:] != labels[:, :-1])
    same_row = row[1:] == row[:-1]
    y = row[:-1][same_row]
    x0, x1 = col[:-1][same_row], col[1:][same_row]
    codes = labels[y, x0+1]
    bottom, top = (solid.shape[0]-y-1)*pitch, (solid.shape[0]-y)*pitch
    left, right = x0*pitch, x1*pitch
    corners = np.stack([
        np.column_stack((left, bottom)), np.column_stack((right, bottom)),
        np.column_stack((right, top)), np.column_stack((left, top)),
    ], axis=1)
    window = _section(enamel)
    fills = []
    for index, key in enumerate(unique):
        runs = cross_section_positive(m3d, corners[codes == index])
        # Independent stacks may share a filament in just one optical layer.
        # Separate their shells by a writer-scale allowance so diagonal and
        # tip contacts survive float32 export without changing any grid sample.
        clearance = min(.0004, .01*pitch)
        isolated = runs.offset(-clearance, m3d.JoinType.Miter)
        grid = 1 / 16384
        shape = _separate_ring_contacts(shapely.set_precision(_polygons(isolated ^ window), grid), grid)
        if not shape.is_empty:
            fills.append(EnamelCell(shape, tuple(map(int, key[:-3])), tuple(map(int, key[-3:]))))
    return fills
