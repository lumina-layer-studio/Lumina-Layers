"""Extract physical wire centerlines independently of the optical recipe grid."""
import cv2
import numpy as np
import shapely
from scipy import ndimage
from shapely.geometry import LineString
from shapely.geometry.base import BaseGeometry

from core.errors import CloisonneBudgetError
from core.cloisonne_geometry import _edge_runs, _smooth_chain


def _macro_curve(line: LineString, step: float, width: float) -> LineString:
    """Smooth a physical contour along arclength with both junctions pinned."""
    if line.length < 2 * width:
        return line
    count = max(4, int(np.ceil(line.length / (.45*step))))
    distances = np.linspace(0, line.length, count, endpoint=not line.is_ring)
    points = shapely.get_coordinates(shapely.line_interpolate_point(line, distances))
    smooth = ndimage.gaussian_filter1d(points, .48*width*count/line.length, axis=0,
                                       mode="wrap" if line.is_ring else "nearest")
    if line.is_ring:
        smooth = np.vstack([smooth, smooth[0]])
    else:
        smooth[[0, -1]] = points[[0, -1]]
    curve = LineString(smooth).simplify(.06*width)
    return curve if curve.is_simple else _smooth_chain(line, step, width)


def structural_lines(rgb: np.ndarray, solid: np.ndarray, pitch: float, width: float) -> BaseGeometry:
    """Grow low-gradient basins across texture, retaining sustained chromatic edges."""
    height, cols = solid.shape
    step = max(pitch, width / 3.2)
    size = (max(1, round(cols * pitch / step)), max(1, round(height * pitch / step)))
    source = rgb
    if not np.all(solid):
        near = ndimage.distance_transform_edt(~solid, return_distances=False, return_indices=True)
        source = rgb[tuple(near)]
    image = cv2.resize(source, size, interpolation=cv2.INTER_AREA)
    inside = cv2.resize(solid.astype(np.uint8), size, interpolation=cv2.INTER_NEAREST).astype(bool)
    lab = cv2.cvtColor(image, cv2.COLOR_RGB2LAB)
    lab = cv2.bilateralFilter(lab, 11, 20, 4)
    lab = cv2.GaussianBlur(lab, (0, 0), 1.05).astype(np.float32)
    lab[:, :, 0] *= .48
    dx = cv2.Sobel(lab, -1, 1, 0) / 8
    dy = cv2.Sobel(lab, -1, 0, 1) / 8
    ridges = np.sum(dx * dx + dy * dy, axis=2) > 4.5**2
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    barrier = cv2.morphologyEx(ridges.astype(np.uint8), cv2.MORPH_CLOSE, kernel)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(
        ((barrier == 0) & inside).astype(np.uint8), connectivity=4)
    areas = stats[:, cv2.CC_STAT_AREA]
    # Work in both bead diameters and composition area. Small isolated basins
    # cannot support a macro contour, irrespective of their palette distance.
    keep = areas >= max(10, inside.sum() * .0025)
    keep[0] = False
    if keep.sum() < 2:
        return LineString()
    labels[~keep[labels]] = 0
    # Flood along the source gradient; a geometric Voronoi bisector alone
    # can shortcut a bent fringe or pull the outline across the eyelid.
    watershed = cv2.watershed(image.copy(), labels.copy())
    missing = watershed <= 0
    nearest = ndimage.distance_transform_edt(missing, return_distances=False, return_indices=True)
    regions = watershed[tuple(nearest)]
    regions[~inside] = 0
    lines = shapely.line_merge(_edge_runs(regions, 1., False))
    from shapely.affinity import scale
    sx, sy = cols*pitch/size[0], height*pitch/size[1]
    return shapely.union_all([
        _macro_curve(scale(line, sx, sy, origin=(0, 0)), step, width)
        for line in shapely.get_parts(lines) if line.length > 0
    ])


def _thin(bits: np.ndarray) -> np.ndarray:
    """Zhang–Suen thinning, preserving endpoints and eight-connected junctions."""
    p = (np.arange(256)[:, None] >> np.arange(8)) & 1
    transitions = ((p == 0) & (np.roll(p, -1, axis=1) == 1)).sum(axis=1)
    common = (transitions == 1) & (p.sum(axis=1) >= 2) & (p.sum(axis=1) <= 6)
    kernel = np.uint8([[128, 1, 2], [64, 0, 4], [32, 16, 8]])
    image = np.pad(bits.astype(np.uint8), 1)
    masks = [common & ~(p[:, a] * p[:, b] * (p[:, c] | p[:, d])).astype(bool)
             for a, b, c, d in [(2, 4, 0, 6), (0, 6, 2, 4)]]
    while True:
        before = np.count_nonzero(image)
        for remove in masks:
            neighbors = ndimage.correlate(image, kernel, mode="constant")
            image[remove[neighbors]] = 0
        if before == np.count_nonzero(image):
            return image[1:-1, 1:-1]


def lineart_lines(rgb: np.ndarray, solid: np.ndarray, pitch: float, width: float) -> BaseGeometry:
    """Trace dark ink once, even where an artist used a broad brush."""
    luma = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    bg = cv2.GaussianBlur(luma, (0, 0), max(2., 3 * width / pitch))
    cutoff, _ = cv2.threshold(luma[solid], 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    ink = solid & ((rgb.max(axis=2) <= min(105, max(22, cutoff))) |
                   ((luma < 115) & (luma.astype(float) < .60 * bg)))
    radius = max(1, round(.24 * width / pitch))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*radius+1, 2*radius+1))
    bits = _thin(cv2.morphologyEx(ink.astype(np.uint8), cv2.MORPH_CLOSE, kernel))
    padded = np.pad(bits, 1)
    h, w = bits.shape
    segments = []
    for dx, dy in [(1, 0), (0, 1), (1, 1), (-1, 1)]:
        active = bits & padded[1+dy:1+dy+h, 1+dx:1+dx+w]
        if dx and dy:
            # Avoid a triangular spur where two cardinal links already meet.
            active &= ~(padded[1:1+h, 1+dx:1+dx+w] | padded[1+dy:1+dy+h, 1:1+w])
        y, x = np.nonzero(active)
        ends = np.column_stack((x+.5, h-y-.5))
        segments.extend(shapely.linestrings(np.stack((ends, ends + [dx, -dy]), axis=1) * pitch))
    return shapely.union_all([_smooth_chain(line, pitch, width) for line in
                              shapely.get_parts(shapely.line_merge(shapely.multilinestrings(segments)))
                              if line.length >= .55 * width]) if segments else LineString()


def _stroke_path(command, factor: float, tolerance: float, remaining: int) -> tuple[BaseGeometry, int]:
    """Flatten recorded, transformed cubic segments within the physical tolerance."""
    if len(command.path_verbs) > remaining:
        raise CloisonneBudgetError("Simplify the SVG paths before generating metal wire.")
    used = len(command.path_verbs)
    a, b, c, d, tx, ty = command.matrix
    pts = np.array(command.path_points) @ np.array([[a, b], [c, d]]) + [tx, ty]
    points = iter(pts / factor)
    path = []
    chains = []
    for verb in command.path_verbs:
        if verb == "move_to":
            if len(path) > 1:
                chains.append(LineString(path))
            path = [next(points)]
        elif verb == "line_to":
            path.append(next(points))
        elif verb == "cubic_to":
            p0 = path[-1]
            p1, p2, p3 = next(points), next(points), next(points)
            curvature = max(np.linalg.norm(p2 - 2*p1 + p0), np.linalg.norm(p3 - 2*p2 + p1))
            segments = np.sqrt(.75 * curvature / tolerance)
            if not np.isfinite(segments) or used + np.ceil(segments) - 1 > remaining:
                raise CloisonneBudgetError("The flattened SVG exceeds the curve-segment budget. Simplify the paths.")
            count = max(1, int(np.ceil(segments)))
            used += count - 1
            t = (np.arange(1, count+1) / count)[:, None]
            path.extend((1-t)**3*p0 + 3*(1-t)**2*t*p1 + 3*(1-t)*t*t*p2 + t**3*p3)
        elif verb == "close":
            path.append(path[0])
        else:
            raise ValueError(f"Unsupported native SVG path verb: {verb}")
    if len(path) > 1:
        chains.append(LineString(path))
    return shapely.union_all(chains), used


def native_lines(path: str, size_mm: float, height_mm: float, width: float
                 ) -> tuple[BaseGeometry, BaseGeometry]:
    from shapely.affinity import affine_transform
    from core.native_svg_adapter import NativeSvgFallback, analyze_native_svg

    from lumina_svg_core import record_paint_commands
    from core.cloisonne_svg_budget import MAX_SEGMENTS, check_recorded_curves, check_svg_source

    tolerance = min(.025, width / 24)
    check_svg_source(path)
    recording = record_paint_commands(path)
    check_recorded_curves(recording, size_mm, tolerance)
    native = analyze_native_svg(path, size_mm, tolerance, expand_stroke_to_fill=True,
                                max_coordinates=MAX_SEGMENTS)
    if isinstance(native, NativeSvgFallback):
        raise ValueError(f"Native SVG wire geometry unavailable: {native.reason_code}")

    x0, y0, x1, y1 = native.silhouette.bounds
    sx, sy = size_mm / (x1-x0), height_mm / (y1-y0)
    transform = [sx, 0, 0, -sy, -x0*sx, y1*sy]
    domain = native.svg_coordinate_domain
    visible = {}
    for record in native.clipped_shapes:
        for contributor in record["native_paint_contributors"]:
            visible.setdefault(contributor.native_draw_order, []).append(record["geometry"])
    strokes = {i: cmd for i, cmd in enumerate(recording.commands)
               if cmd.kind == "stroke"}
    paths = []
    remaining = MAX_SEGMENTS
    for record in native.shape_data:
        index = record["native_draw_order"]
        if index not in visible:
            continue
        if record["source_kind"] == "stroke_only":
            center, used = _stroke_path(strokes[index], domain.source_units_per_unit, tolerance / max(sx, sy), remaining)
            remaining -= used
        else:
            remaining -= int(shapely.get_num_coordinates(record["poly"]))
            if remaining < 0:
                raise CloisonneBudgetError("Simplify the SVG boundaries before generating metal wire.")
            center = record["poly"].boundary
        paths.append(center.intersection(shapely.union_all(visible[index])))
    return (affine_transform(shapely.union_all(paths), transform),
            affine_transform(native.silhouette, transform))
