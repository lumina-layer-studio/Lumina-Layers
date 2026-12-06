"""Shared contour vectorization, frame clearance and physical wall measurements."""
import cv2
import numpy as np
import shapely
from shapely.geometry import LineString, Polygon
from shapely.geometry.base import BaseGeometry


def _edge_runs(labels: np.ndarray, pitch: float, exterior: bool) -> BaseGeometry:
    """Emit a single grid edge per change of label, coalescing straight runs."""
    height = labels.shape[0]
    segments = []
    for vertical, grid in enumerate((labels, labels.T)):
        extended = np.pad(grid, ((1, 1), (0, 0)))
        a, b = extended[:-1], extended[1:]
        changed = (a != b) & (((a == 0) | (b == 0)) == exterior)
        rows, cols = np.nonzero(np.diff(np.pad(changed, ((0, 0), (1, 1))), axis=1))
        coords = np.column_stack((rows, cols) if vertical else (cols, rows))
        coords[:, 1] = height - coords[:, 1]
        segments.extend(shapely.linestrings(coords.reshape(-1, 2, 2) * pitch))
    return shapely.union_all(segments)


def _smooth_chain(line: LineString, pitch: float, width: float) -> LineString:
    """Bounded quadratic corner fillets. All arcs meeting at a node keep that node."""
    pts = np.asarray(line.simplify(min(pitch * 0.94, width * 0.28)).coords)
    closed = line.is_ring
    if closed:
        pts = pts[:-1]
    if len(pts) < 3:
        return line
    mid = pts if closed else pts[1:-1]
    prev = np.roll(pts, 1, axis=0) if closed else pts[:-2]
    following = np.roll(pts, -1, axis=0) if closed else pts[2:]
    def tangent(side: np.ndarray) -> np.ndarray:
        delta = side - mid
        length = np.maximum(1e-12, np.linalg.norm(delta, axis=1, keepdims=True))
        return mid + delta * np.minimum(0.38, 0.65 * width / length)
    a, b = tangent(prev), tangent(following)
    ts = np.linspace(0., 1., 5)[None, :, None]
    points = ((1 - ts)**2 * a[:, None] + 2 * ts * (1 - ts) * mid[:, None] +
              ts**2 * b[:, None]).reshape(-1, 2)
    if closed:
        # A ring may also meet another arc at its coincident endpoints.
        # Preserve that point when the raw graph supplied it as a junction.
        points = np.vstack([pts[0], points[5:], pts[0]])
    else:
        points = np.vstack([pts[0], points, pts[-1]])
    candidate = LineString(points)
    return candidate if candidate.is_simple else line


def _shared_faces(labels: np.ndarray, pitch: float, width: float, tolerance: float = 0.) -> list[Polygon]:
    outer = _edge_runs(labels, pitch, exterior=True)
    inner = _edge_runs(labels, pitch, exterior=False)
    # Noding the two sets also cuts inner arcs that terminate at the silhouette.
    network = shapely.line_merge(shapely.union_all([outer, inner]))
    arcs = list(shapely.get_parts(network))
    # Distinguish arcs of the image/alpha boundary from colour boundaries. At a
    # degree-two vertex they cannot change sides without a third incident arc.
    curves = [
        arc if outer.covers(arc.interpolate(0.5, normalized=True)) else
        _smooth_chain(arc, pitch, width).simplify(tolerance)
        for arc in arcs
    ]
    # A smoothing displacement must never introduce a crossing. Reverting the
    # offending arcs converges to the already-noded pixel partition.
    while True:
        tree = shapely.STRtree(curves)
        conflicts = set()
        for predicate in ("crosses", "overlaps"):
            left, right = tree.query(curves, predicate=predicate)
            conflicts.update(left[left != right].tolist())
            conflicts.update(right[left != right].tolist())
        changed = [i for i in conflicts if curves[i] is not arcs[i]]
        if not changed:
            break
        for i in changed:
            curves[i] = arcs[i]
    return list(shapely.get_parts(shapely.polygonize(curves)))


def _paint_poly(shape: BaseGeometry, grid: np.ndarray, value: int, origin: tuple[float, float],
                step: float) -> None:
    """Scan-convert in local tiles so holes cannot overwrite another label."""
    for polygon in shapely.get_parts(shape):
        if not isinstance(polygon, Polygon) or polygon.is_empty:
            continue
        rings = []
        for ring in (polygon.exterior, *polygon.interiors):
            coords = np.asarray(ring.coords)
            xy = np.column_stack(((coords[:, 0] - origin[0]) / step - .5,
                                  (origin[1] - coords[:, 1]) / step - .5))
            rings.append(np.rint(xy * 256).astype(np.int32))
        corners = rings[0]
        x0, y0 = np.maximum(0, np.floor_divide(corners.min(axis=0), 256) - 1)
        x1, y1 = np.minimum(grid.shape[::-1], np.floor_divide(corners.max(axis=0), 256) + 3)
        if x0 >= x1 or y0 >= y1:
            continue
        tile = np.zeros((y1-y0, x1-x0), dtype=np.uint8)
        cv2.fillPoly(tile, rings, 1, shift=8, offset=(-int(x0)*256, -int(y0)*256))
        grid[y0:y1, x0:x1][tile != 0] = value


def _wire_measure(wire: BaseGeometry, width: float, nodes: np.ndarray) -> tuple[float, float]:
    """Measure the EDT of the final wall, including junctions, in bounded memory."""
    step = width / 24
    x0, y0, x1, y1 = wire.bounds
    cols, rows = np.ceil(np.array([x1 - x0, y1 - y0]) / step).astype(int) + 4
    left, top = x0 - 2 * step, y1 + 2 * step
    # The continuous inradius has already been certified below 1.1 widths.
    # Two widths of halo preserve the nearest background for all interior pixels.
    halo, tile_size = 48, 1536
    maximum = junction = 0.
    for y in range(0, rows, tile_size):
        for x in range(0, cols, tile_size):
            h, w = min(tile_size, rows - y), min(tile_size, cols - x)
            ox, oy = left + (x - halo) * step, top - (y - halo) * step
            tile = np.zeros((h + 2 * halo, w + 2 * halo), np.uint8)
            clipped = shapely.clip_by_rect(wire, ox, oy - tile.shape[0] * step,
                                           ox + tile.shape[1] * step, oy)
            _paint_poly(clipped, tile, 1, (ox, oy), step)
            diameter = cv2.distanceTransform(tile, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
            interior = diameter[halo:halo + h, halo:halo + w]
            maximum = max(maximum, float(interior.max()) * (2 * step))
            if nodes.size:
                centers = np.rint((nodes - [ox + halo * step, oy - halo * step]) /
                                  [step, -step] - .5).astype(int)
                radius = round(.7 * width / step)
                local = centers[((centers >= -radius) & (centers < [w + radius, h + radius])).all(axis=1)]
                if len(local):
                    mask = np.zeros((h, w), np.uint8)
                    for point in local:
                        cv2.circle(mask, tuple(point), radius, 1, -1)
                    junction = max(junction, float(interior.max(where=mask.astype(bool), initial=0)) * (2 * step))
    return maximum, junction


def _frame_interior(footprint: BaseGeometry, width: float, nozzle: float) -> BaseGeometry:
    """Keep a full exterior rim. Close cutouts share that rim when two walls cannot fit."""
    interiors = []
    for body in shapely.get_parts(footprint):
        inside = Polygon(body.exterior).buffer(-width, quad_segs=5)
        holes = [Polygon(ring) for ring in body.interiors]
        boundaries = [body.exterior, *(hole.exterior for hole in holes)]
        tree = shapely.STRtree(boundaries)
        for index, hole in enumerate(holes, 1):
            near = tree.query(hole.exterior, predicate="dwithin", distance=2 * width + nozzle)
            clearance = 0. if np.any(near != index) else width
            inside = inside.difference(hole.buffer(clearance, quad_segs=5))
        interiors.append(inside)
    return shapely.union_all(interiors)
