"""Closed, shared enamel cells in physical millimetres. Image Y points down."""
from dataclasses import dataclass

import cv2
import numpy as np
import shapely
from PIL import Image
from scipy import ndimage
from shapely.geometry import LineString, Polygon
from shapely.geometry.base import BaseGeometry


@dataclass
class EnamelCell:
    footprint: BaseGeometry
    recipe: tuple[int, ...]
    rgb: tuple[int, ...]


@dataclass
class CloisonneDesign:
    cells: list[EnamelCell]
    wire: BaseGeometry
    width: float
    nozzle: float

    def wire_mask(self, shape: tuple[int, int], pitch: float) -> np.ndarray:
        """Sample the vector at cell centers for legacy voxel-stage consumers."""
        h, w = shape
        x = (np.arange(w) + 0.5) * pitch
        y = (h - np.arange(h) - 0.5) * pitch
        shapely.prepare(self.wire)
        return shapely.intersects_xy(self.wire, x[None, :], y[:, None])


def printable_silhouette(mask: np.ndarray, pitch: float, nozzle: float) -> np.ndarray:
    """Drop detached alpha dust while retaining the shape of every printable island."""
    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        np.asarray(mask, dtype=np.uint8), connectivity=4,
    )
    if count <= 1:
        return mask
    sides = stats[1:, cv2.CC_STAT_WIDTH:cv2.CC_STAT_HEIGHT + 1].min(axis=1) * pitch
    areas = stats[1:, cv2.CC_STAT_AREA] * pitch**2
    keep = (sides >= nozzle) & (areas >= nozzle**2)
    if np.all(keep):
        return mask
    return np.r_[False, keep][labels]


def _print_palette(rgb: np.ndarray, solid: np.ndarray, colors: int, sigma_px: float) -> np.ndarray:
    """Combine near-identical matched tones before they turn into duplicate wires."""
    pixels = rgb[solid]
    sample = pixels[::max(1, len(pixels) // 120_000)]
    palette = Image.fromarray(sample[None]).quantize(colors=min(48, max(2, colors)))
    codes = np.asarray(Image.fromarray(rgb).quantize(palette=palette, dither=Image.Dither.NONE))
    swatches = np.array(palette.getpalette(), np.uint8).reshape(-1, 3)
    lab = cv2.cvtColor(swatches[None].astype(np.float32) / 255, cv2.COLOR_RGB2LAB)[0]
    frequency = np.bincount(codes[solid], minlength=len(swatches))
    representatives: list[int] = []
    aliases = np.zeros(256, dtype=np.uint8)
    for index in np.flatnonzero(frequency)[np.argsort(-frequency[frequency > 0], kind="stable")]:
        if representatives:
            distances = np.linalg.norm(lab[representatives] - lab[index], axis=1)
            closest = int(np.argmin(distances))
            if distances[closest] < 13:
                aliases[index] = representatives[closest]
                continue
        representatives.append(int(index))
        aliases[index] = index
    codes = aliases[codes]
    if len(representatives) == 1:
        return codes
    # A vote on categorical labels avoids inventing intermediate RGB recipes.
    best = np.zeros(solid.shape, np.float32)
    result = np.zeros_like(codes)
    for index in representatives:
        votes = cv2.GaussianBlur(((codes == index) & solid).astype(np.float32), (0, 0), sigma_px)
        take = votes > best
        result[take] = index
        best[take] = votes[take]
    return result


def _palette_regions(rgb: np.ndarray, solid: np.ndarray, pitch: float, width: float,
                     nozzle: float, colors: int) -> np.ndarray:
    """Grow printable cores into discarded slivers, independently on each solid island."""
    codes = _print_palette(rgb, solid, colors, min(0.675 * nozzle, 0.43 * width) / pitch)
    radius = max(0, int(np.floor(0.4 * (width + nozzle) / pitch)))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1,) * 2)
    seeds = np.zeros(solid.shape, dtype=np.int32)
    min_area = max(1, int(np.ceil(1.5 * width * nozzle / pitch**2)))
    last_id = 0
    for code in np.unique(codes[solid]):
        mask = ((codes == code) & solid).astype(np.uint8)
        _, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=4)
        opened = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, borderType=cv2.BORDER_CONSTANT)
        areas = stats[:, cv2.CC_STAT_AREA]
        spans = stats[:, [cv2.CC_STAT_WIDTH, cv2.CC_STAT_HEIGHT]].max(axis=1) * pitch
        has_core = np.bincount(labels[opened != 0], minlength=len(stats)) > 0
        # A long narrow ink stroke can survive as gold even if it cannot hold
        # enamel. Keep its full outline, not only its eroded printable core.
        significant_stroke = (spans >= 3.5 * width) & (areas * pitch**2 >= 2 * width * nozzle)
        keep = ((areas >= min_area) & has_core) | significant_stroke
        keep[0] = False
        selected = keep[labels]
        seeds[selected] = labels[selected] + last_id
        last_id += len(keep)
    # EDT treats the exterior as unknown. Restrict each search to its own solid
    # component so a detached petal cannot inherit a colour across an alpha hole.
    islands, _ = ndimage.label(solid)
    result = np.zeros_like(seeds)
    for index, box in enumerate(ndimage.find_objects(islands), 1):
        inside = islands[box] == index
        local = np.where(inside, seeds[box], 0)
        if not local.any():
            last_id += 1
            result[box][inside] = last_id
            continue
        indices = ndimage.distance_transform_edt(local == 0, return_distances=False, return_indices=True)
        result[box][inside] = local[tuple(indices)][inside]
    return result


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


def _shared_faces(labels: np.ndarray, pitch: float, width: float) -> list[Polygon]:
    outer = _edge_runs(labels, pitch, exterior=True)
    inner = _edge_runs(labels, pitch, exterior=False)
    # Noding the two sets also cuts inner arcs that terminate at the silhouette.
    network = shapely.line_merge(shapely.union_all([outer, inner]))
    arcs = list(shapely.get_parts(network))
    # Distinguish arcs of the image/alpha boundary from colour boundaries. At a
    # degree-two vertex they cannot change sides without a third incident arc.
    curves = [
        arc if outer.covers(arc.interpolate(0.5, normalized=True)) else _smooth_chain(arc, pitch, width)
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


def _printable_panes(inset: BaseGeometry, width: float, nozzle: float, pitch: float) -> list[Polygon]:
    """Keep a full printable septum when opening a pinched face splits it."""
    radius = nozzle / 2
    tolerance = min(nozzle / 40, pitch / 8)
    # Fine nozzles can resolve detail the source grid cannot. Allow some
    # sampling margin, capped at 1.3 beads so coarse pixel art stays usable.
    min_area = max(nozzle, min(1.3 * nozzle, 2.5 * pitch))**2
    cores = list(shapely.get_parts(inset.buffer(-radius, quad_segs=4)))
    pending = sorted(cores, key=lambda part: part.area)
    panes = []
    guards = []
    while pending:
        core = pending.pop()
        for guard in guards:
            if core.intersects(guard):
                core = core.difference(guard)
        pieces = sorted((p for p in shapely.get_parts(core) if p.area > 0), key=lambda p: p.area)
        if not pieces:
            continue
        pending.extend(pieces[:-1])
        # Offsetting siblings independently stops touching rounded beads from
        # closing a narrow neck and leaving a sub-nozzle gold partition.
        shape = pieces[-1].buffer(radius, quad_segs=4).simplify(tolerance)
        for pane in shapely.get_parts(shapely.set_precision(shape, 0.0001)):
            if pane.area <= min_area:
                continue
            panes.append(pane)
            if pending:
                # Round buffer polygons approximate a circle from its inside.
                guards.append(pane.buffer((width + radius + tolerance) / np.cos(np.pi / 32),
                                          quad_segs=8))
    return panes


def build_design(rgb: np.ndarray, solid: np.ndarray, stacks: np.ndarray, pitch: float,
                 requested_width: float, nozzle: float, colors: int = 24,
                 clip: BaseGeometry | None = None,
                 recipe_mask: np.ndarray | None = None) -> CloisonneDesign:
    """Partition matched colours; every pane receives an actual source recipe."""
    if not np.isfinite([pitch, requested_width, nozzle]).all() or min(pitch, requested_width, nozzle) <= 0:
        raise ValueError("Cloisonné requires positive pixel scale, nozzle and wire width")
    if not np.any(solid):
        raise ValueError("Cloisonné needs solid pixels to form a backing and rim")
    width = max(float(requested_width), 1.125 * nozzle)
    labels = _palette_regions(rgb, solid, pitch, width, nozzle, colors)
    if recipe_mask is not None:
        protected = solid & recipe_mask
        if np.any(protected):
            # Manual paint and free materials own their exact stack and observed RGB,
            # including different recipes that happen to match the same visible tone.
            keys = np.column_stack((stacks[protected], rgb[protected]))
            _, identities = np.unique(keys, axis=0, return_inverse=True)
            labels[protected] = int(labels.max()) + 1 + identities
    # Select the modal *whole stack*, never independently vote on layer colors.
    # Row-major tie-breaking is deterministic and preserves material/air IDs.
    active = np.flatnonzero(solid)
    order = active[np.argsort(labels.flat[active], kind="stable")]
    split = np.flatnonzero(np.diff(labels.flat[order])) + 1
    recipes = {}
    for group in np.split(order, split):
        stacks_in_group = np.ascontiguousarray(stacks.reshape(-1, stacks.shape[-1])[group])
        packed = stacks_in_group.view(np.dtype((np.void, stacks_in_group.dtype.itemsize * stacks.shape[-1]))).ravel()
        _, indices, counts = np.unique(packed, return_index=True, return_counts=True)
        chosen = group[indices[np.argmax(counts)]]
        recipes[labels.flat[chosen]] = (tuple(map(int, stacks.reshape(-1, stacks.shape[-1])[chosen])),
                                        tuple(map(int, rgb.reshape(-1, 3)[chosen])))
    faces = []
    for polygon in _shared_faces(labels, pitch, width):
        point = polygon.representative_point()
        row = min(labels.shape[0]-1, max(0, int(labels.shape[0] - point.y / pitch)))
        col = min(labels.shape[1]-1, max(0, int(point.x / pitch)))
        label = int(labels[row, col])
        if label:
            faces.append((polygon, label))
    footprint = shapely.union_all([face for face, _ in faces])
    if clip is not None:
        footprint = footprint.intersection(clip)
    # The frame has a full printable width even where there is no adjacent cell.
    interior = footprint.buffer(-width, quad_segs=5)
    cells = []
    for face, label in faces:
        enamel = face.buffer(-width / 2, quad_segs=5).intersection(interior)
        for pane in _printable_panes(enamel, width, nozzle, pitch):
            cells.append(EnamelCell(pane, *recipes[label]))
    wire = shapely.set_precision(footprint.difference(shapely.union_all([c.footprint for c in cells])), 0.0001)
    return CloisonneDesign(cells, wire, width, nozzle)
