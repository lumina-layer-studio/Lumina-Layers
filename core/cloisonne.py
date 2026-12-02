"""Closed, shared enamel cells in physical millimetres. Image Y points down."""
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
from math import ceil
from pathlib import Path

import cv2
import numpy as np
import shapely
from PIL import Image
from scipy import ndimage
from shapely.geometry import Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.affinity import translate

from core.errors import CloisonneBudgetError, CloisonneChamberError
from config import cloisonne_wire_width_limits
from core.cloisonne_geometry import _frame_interior, _paint_poly, _shared_faces, _wire_measure
from core.colorchecker.color_metrics import delta_e_2000


@dataclass
class EnamelCell:
    footprint: BaseGeometry
    recipe: tuple[int, ...]
    rgb: tuple[int, ...]
    source_tone: tuple[int, ...] | None = None

    @property
    def tone(self) -> tuple[int, ...]:
        return self.source_tone or self.rgb


@dataclass
class CloisonneDesign:
    cells: list[EnamelCell]
    wire: BaseGeometry
    width: float
    nozzle: float
    max_wire_thickness_mm: float
    max_junction_diameter_mm: float
    fills: list[EnamelCell]
    pixel_recipes: bool = False
    vector_backing: BaseGeometry | None = None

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


_MAX_GUIDE_EDGE = 8192
_MAX_GUIDE_PIXELS = 8_000_000
_MAX_PARTITION_BYTES = 256 * 1024**2


def _check_image_budget(shape: tuple[int, int]) -> None:
    if max(shape) > _MAX_GUIDE_EDGE or int(shape[0]) * int(shape[1]) > _MAX_GUIDE_PIXELS:
        raise CloisonneBudgetError("Reduce the artwork dimensions or sampling density before generating cloisonné.")


def rasterize_cloisonne_svg(path: str, width_mm: float, pixels_per_mm: float) -> np.ndarray:
    from core.pipeline.processing_ops.svg_rasterizer import SvgRasterBudgetError, rasterize_svg

    try:
        return rasterize_svg(path, width_mm, pixels_per_mm, _cache_result=False,
                             _max_longest_px=_MAX_GUIDE_EDGE, _max_total_pixels=_MAX_GUIDE_PIXELS,
                             _strict_target_budget=True)
    except SvgRasterBudgetError as exc:
        raise CloisonneBudgetError(f"Check the SVG viewBox and reduce its dimensions or sampling density. {exc}") from exc


def source_guide(ctx: dict, shape: tuple[int, int]) -> np.ndarray | None:
    """Register the original artwork to the confirmed grid, including cached generation."""
    if ctx.get("cloisonne_wire_source") == "custom":
        from core.cloisonne_wire_map import custom_wire_guide
        return custom_wire_guide(ctx, shape)
    path = ctx.get("image_path")
    if not path or not Path(path).is_file():
        return None
    _check_image_budget(shape)
    size = (shape[1], shape[0])
    if Path(path).suffix.lower() == ".svg":
        from config import ModelingMode, SVG_PIXELS_PER_MM_DEFAULT, normalize_svg_pixels_per_mm

        mode = ctx.get("modeling_mode")
        density = (normalize_svg_pixels_per_mm(ctx.get("svg_pixels_per_mm"))
                   if getattr(mode, "value", mode) == ModelingMode.HIGH_FIDELITY.value
                   else SVG_PIXELS_PER_MM_DEFAULT)
        rgba = rasterize_cloisonne_svg(str(path), ctx["target_width_mm"], density)
        img = Image.fromarray(rgba)
    else:
        with Image.open(path) as original:
            img = original.convert("RGBA")
    return np.asarray(img.resize(size, Image.Resampling.NEAREST))[:, :, :3]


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
            distances = delta_e_2000(lab[representatives], lab[index])
            closest = int(np.argmin(distances))
            if distances[closest] < 4:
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
    """Label every four-connected tone. Geometry decides which cells survive."""
    sample = rgb[solid][::max(1, int(solid.sum())//60000)].astype(np.int32) >> 3
    buckets = sample[:, 0]*1024 + sample[:, 1]*32 + sample[:, 2]
    dominant = np.bincount(buckets).max() / len(buckets)
    soft_detail = float(np.clip((.84-dominant)/.5, 0, 1))
    sigma = min((.25 + .75*soft_detail)*nozzle, .7*width)
    return _connected_regions(_print_palette(rgb, solid, colors, sigma / pitch), solid)


def _connected_regions(codes: np.ndarray, solid: np.ndarray) -> np.ndarray:
    regions = np.zeros(solid.shape, dtype=np.int32)
    last = 0
    for code in np.unique(codes[solid]):
        mask = solid & (codes == code)
        count, labels = cv2.connectedComponents(mask.astype(np.uint8), connectivity=4)
        regions[mask] = labels[mask] + last
        last += count - 1
    return regions


def _printable_panes(inset: BaseGeometry, width: float, nozzle: float, pitch: float) -> list[Polygon]:
    """Keep a full printable septum when opening a pinched face splits it."""
    radius = nozzle / 2
    tolerance = min(nozzle / 40, pitch / 8)
    # Fine nozzles can resolve detail the source grid cannot. Allow some
    # sampling margin, capped at 1.3 beads so coarse pixel art stays usable.
    min_area = max(1.2 * nozzle, min(1.3 * nozzle, 2.5 * pitch))**2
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
                 recipe_mask: np.ndarray | None = None,
                 source_rgb: np.ndarray | None = None,
                 printed_fill: bool = True, *, wire_source: str = "palette",
                 enamel_mode: str = "auto", svg_path: str | None = None,
                 sampled_backing: bool = False) -> CloisonneDesign:
    """Build the wire from the image and the flush enamel from actual print recipes."""
    if not np.isfinite([pitch, requested_width, nozzle]).all() or min(pitch, requested_width, nozzle) <= 0:
        raise ValueError("Cloisonné requires positive pixel scale, nozzle and wire width")
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError("Cloisonné rgb must be an H × W × 3 colour image")
    if solid.shape != rgb.shape[:2]:
        raise ValueError("Cloisonné solid mask must match the rgb image size")
    if stacks.ndim != 3 or stacks.shape[:2] != solid.shape or stacks.shape[2] == 0:
        raise ValueError("Cloisonné stacks must give at least one material layer per pixel")
    if source_rgb is not None and source_rgb.shape != rgb.shape:
        raise ValueError("Cloisonné source_rgb must match the rgb image shape")
    if recipe_mask is not None and recipe_mask.shape != solid.shape:
        raise ValueError("Cloisonné recipe_mask must match the solid mask")
    _check_image_budget(solid.shape)
    solid = np.asarray(solid, dtype=bool)
    if recipe_mask is not None:
        recipe_mask = np.asarray(recipe_mask, dtype=bool)
    if not np.any(solid):
        raise CloisonneChamberError("Cloisonné needs solid pixels to form a backing and rim. Enlarge the printable artwork or reduce the wire width.")
    width, diameter_limit = cloisonne_wire_width_limits(requested_width, nozzle)
    # Hidden RGB must not consume palette entries during marker growth.
    if not np.all(solid):
        rgb = rgb.copy()
        rgb[~solid] = rgb.reshape(-1, 3)[solid.argmax()]
    if wire_source not in {"palette", "lineart", "svg", "structural", "custom"}:
        raise ValueError("Unsupported cloisonné wire source")
    if enamel_mode not in {"auto", "optical", "flat"}:
        raise ValueError("Unsupported cloisonné enamel mode")
    if wire_source == "palette":
        labels = _palette_regions(rgb if source_rgb is None else source_rgb, solid, pitch, width, nozzle, colors)
        faces, protected = _source_faces(labels, rgb, solid, stacks, pitch, width, clip, recipe_mask,
                                         guide=source_rgb)
        design = _make_partition(faces, width, nozzle, pitch, protected, rgb, diameter_limit)
    else:
        from core.cloisonne_structure import lineart_lines, native_lines, structural_lines
        if wire_source == "custom" and source_rgb is None:
            from core.errors import WireMapRequiredError
            raise WireMapRequiredError()
        guide = source_rgb if source_rgb is not None else rgb
        if wire_source == "svg":
            if not svg_path or Path(svg_path).suffix.lower() != ".svg":
                raise ValueError("Native SVG wire source requires an SVG input")
            lines, body = native_lines(svg_path, solid.shape[1]*pitch, solid.shape[0]*pitch, width)
        else:
            extract = lineart_lines if wire_source in {"lineart", "custom"} else structural_lines
            lines = extract(guide, solid, pitch, width)
            body = None
        design = _direct_design(lines, body, solid, rgb, stacks, pitch, width, nozzle,
                                diameter_limit, clip, sampled_backing, wire_source == "structural")
    if printed_fill and (enamel_mode == "optical" or (enamel_mode == "auto" and wire_source != "palette")):
        from core.cloisonne_optics import pixel_fills
        design.fills = pixel_fills(rgb, stacks, solid, pitch, shapely.union_all([c.footprint for c in design.cells]))
        design.pixel_recipes = True
    elif printed_fill and enamel_mode == "auto" and source_rgb is not None:
        codes = _print_palette(rgb, solid, colors, .25 * nozzle / pitch)
        ink_labels = _connected_regions(codes, solid)
        pigments, protected = _source_faces(ink_labels, rgb, solid, stacks, pitch, width, clip,
                                            recipe_mask, min(.2 * pitch, .05 * nozzle))
        design.fills = _flush_fills(design.cells, pigments, width, nozzle, pitch, protected)
    return design


def _direct_design(lines: BaseGeometry, body: BaseGeometry | None, solid: np.ndarray,
                   rgb: np.ndarray, stacks: np.ndarray, pitch: float, width: float,
                   nozzle: float, limit: float, clip: BaseGeometry | None,
                   sampled_backing: bool, closed_partition: bool) -> CloisonneDesign:
    """Buffer the artwork once. A single pane may contain open wires and many recipes."""
    faces, _ = _source_faces(solid.astype(np.int32), rgb, solid, stacks, pitch, width, clip, None)
    support = shapely.union_all([face.footprint for face in faces])
    footprint = support
    if body is not None:
        # Alpha quantization has up to a pixel of edge uncertainty. Keep the
        # native Bézier silhouette and holes on an ordinary vector floor.
        # Custom backing masks and carved cavities retain their exact support.
        bound = support if sampled_backing else support.buffer(pitch)
        footprint = body.intersection(bound)
        if clip is not None:
            footprint = footprint.intersection(clip)
    inner = _frame_interior(footprint, width, nozzle)
    # Remove the source's external path; the physical rim already owns it.
    if body is not None:
        lines = lines.difference(body.boundary.buffer(.001))
    paths = shapely.node(lines.intersection(footprint))
    if closed_partition:
        # A watershed ridge must separate two basins. Removing dangling arcs
        # before buffering prevents short disconnected metal spurs in Arachne.
        graph = shapely.union_all([paths, footprint.boundary])
        faces = shapely.get_parts(shapely.polygonize(shapely.get_parts(graph)))
        paths = shapely.node(shapely.union_all(shapely.boundary(faces)).difference(footprint.boundary))
    walls = paths.buffer(width / 2, quad_segs=8)
    vertices = [point for path in shapely.get_parts(paths) if path.geom_type == "LineString" and not path.is_empty
                for point in (path.coords[0], path.coords[-1])]
    nodes, counts = np.unique(np.asarray(vertices).reshape(-1, 2), axis=0, return_counts=True)
    junctions = nodes[counts >= 3]
    if len(junctions) and width < 1.3 * nozzle:
        landing = shapely.union_all(shapely.points(junctions)).buffer(width)
        walls = walls.union(paths.intersection(landing).buffer(.85 * nozzle))
    def sample(pane: BaseGeometry) -> EnamelCell:
        point = pane.representative_point()
        col = np.clip(int(point.x / pitch), 0, solid.shape[1]-1)
        row = np.clip(int(solid.shape[0] - point.y/pitch), 0, solid.shape[0]-1)
        return EnamelCell(pane, tuple(map(int, stacks[row, col])), tuple(map(int, rgb[row, col])))

    cells = [sample(pane) for part in shapely.get_parts(inner.difference(walls))
             for pane in _printable_panes(part, width, nozzle, pitch)]
    if not cells:
        raise CloisonneChamberError("Cloisonné silhouette is too narrow for a printable chamber. Enlarge the printable artwork or reduce the wire width.")
    wire, peak, junction = _bounded_wire(footprint, cells, width, nozzle, pitch, junctions, None, limit)
    if closed_partition:
        # Peak-diameter repair can leave a thin metal tip in a re-entrant
        # corner. Reconstruct printable wall cores and give the cutback to
        # the surrounding chamber. Keep the exterior exactly as designed.
        radius = min(.42*width, .60*nozzle)
        cores = [core for core in shapely.get_parts(wire.buffer(-radius, quad_segs=8))
                 if core.area > nozzle**2 / 4]
        opened = shapely.union_all(cores).buffer(radius, quad_segs=8)
        rim = footprint.difference(inner)
        wire = shapely.set_precision(wire.intersection(opened.union(rim)), .0001)
        wire = shapely.union_all([part for part in shapely.get_parts(wire)
                                  if isinstance(part, Polygon) and
                                  (part.interiors or part.intersects(footprint.boundary))])
        cells = [sample(pane) for pane in shapely.get_parts(footprint.difference(wire))
                 if pane.geom_type == "Polygon" and pane.area > 1e-7]
        peak, junction = _wire_measure(wire, width, junctions)
    return CloisonneDesign(cells, wire, width, nozzle, peak, junction, cells,
                           vector_backing=footprint if body is not None and not sampled_backing else None)


def _source_faces(labels: np.ndarray, rgb: np.ndarray, solid: np.ndarray, stacks: np.ndarray,
                  pitch: float, width: float, clip: BaseGeometry | None,
                  recipe_mask: np.ndarray | None, tolerance: float = 0.,
                  guide: np.ndarray | None = None) -> tuple[list[EnamelCell], set]:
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
    tones = {}
    for group in np.split(order, split):
        stacks_in_group = np.ascontiguousarray(stacks.reshape(-1, stacks.shape[-1])[group])
        packed = stacks_in_group.view(np.dtype((np.void, stacks_in_group.dtype.itemsize * stacks.shape[-1]))).ravel()
        _, indices, counts = np.unique(packed, return_index=True, return_counts=True)
        chosen = group[indices[np.argmax(counts)]]
        recipes[labels.flat[chosen]] = (tuple(map(int, stacks.reshape(-1, stacks.shape[-1])[chosen])),
                                        tuple(map(int, rgb.reshape(-1, 3)[chosen])))
        if guide is not None:
            sample = group[::max(1, len(group) // 512)]
            tones[labels.flat[chosen]] = tuple(np.median(guide.reshape(-1, 3)[sample], axis=0).astype(int))
    faces = []
    protected_keys = set()
    for polygon in _shared_faces(labels, pitch, width, tolerance):
        point = polygon.representative_point()
        row = min(labels.shape[0]-1, max(0, int(labels.shape[0] - point.y / pitch)))
        col = min(labels.shape[1]-1, max(0, int(point.x / pitch)))
        label = int(labels[row, col])
        if not label:
            continue
        if recipe_mask is not None and recipe_mask[row, col]:
            protected_keys.add(recipes[label])
        region = polygon if clip is None else polygon.intersection(clip)
        for part in shapely.get_parts(region):
            if isinstance(part, Polygon) and part.area > 0:
                faces.append(EnamelCell(part, *recipes[label], tones.get(label)))
    return faces, protected_keys


@lru_cache(maxsize=512)
def _lab(rgb: tuple[int, ...]) -> np.ndarray:
    swatch = np.asarray(rgb, np.float32).reshape(1, 1, 3) / 255
    return cv2.cvtColor(swatch, cv2.COLOR_RGB2Lab)[0, 0]


@lru_cache(maxsize=8192)
def _difference(a: tuple[int, ...], b: tuple[int, ...]) -> float:
    return float(delta_e_2000(_lab(a), _lab(b)))


def _shared_lengths(polygons: list[BaseGeometry]) -> list[dict[int, float]]:
    graph = [{} for _ in polygons]
    tree = shapely.STRtree(polygons)
    left, right = tree.query(polygons, predicate="intersects")
    pairs = left < right
    left, right = left[pairs], right[pairs]
    shapes = np.asarray(polygons, dtype=object)
    lengths = shapely.length(shapely.intersection(shapes[left], shapes[right]))
    for a, b, length in zip(left, right, lengths):
        if length > 1e-7:
            graph[a][b] = graph[b][a] = float(length)
    return graph


def _merge_faces(faces: list[EnamelCell], interior: BaseGeometry, width: float, nozzle: float,
                 pitch: float, protected: set, shade_threshold: float, flush: bool = False) -> list[EnamelCell]:
    """Merge over shared edges; only faces with an actual printable interior survive."""
    shapes = [cell.footprint for cell in faces]
    graph = _shared_lengths(shapes)
    live = set(range(len(faces)))

    def absorb(source: int, target: int) -> None:
        shapes[target] = shapes[target].union(shapes[source])
        for neighbor, shared in graph[source].items():
            graph[neighbor].pop(source)
            if neighbor != target:
                length = graph[target].get(neighbor, 0) + shared
                graph[target][neighbor] = graph[neighbor][target] = length
        graph[source].clear()
        live.remove(source)

    if shade_threshold:
        # The surviving colour is always an original region representative.
        # Recheck adjacency after every merge to prevent transitive hue drift.
        for index in sorted(live, key=lambda k: (shapes[k].area, k)):
            if index not in live or (faces[index].recipe, faces[index].rgb) in protected:
                continue
            choices = [n for n in graph[index] if shapes[n].area >= shapes[index].area
                       and (faces[n].recipe, faces[n].rgb) not in protected]
            if choices:
                target = min(choices, key=lambda n: (_difference(faces[index].tone, faces[n].tone),
                                                     -graph[index][n], n))
                contrast = _difference(faces[index].tone, faces[target].tone)
                # A small enclosed mark (pupil or highlight) has a local surround.
                # Its contrast matters even when the wider picture is continuous-tone.
                shape = shapes[index]
                enclosed_mark = (len(graph[index]) == 1 and shape.area <= (4 * (width + nozzle))**2
                                 and graph[index][target] >= .98 * shape.length)
                threshold = min(shade_threshold, 12.) if enclosed_mark else shade_threshold
                if contrast < threshold:
                    absorb(index, target)

    def panes_for(index: int) -> list[Polygon]:
        if flush:
            shape = shapes[index]
            if shape.area >= nozzle**2 and not shape.buffer(-.45 * nozzle, quad_segs=4).is_empty:
                return [shape]
            return []
        inset = shapes[index].buffer(-width / 2, quad_segs=5).intersection(interior)
        return _printable_panes(inset, width, nozzle, pitch)

    panes = {i: panes_for(i) for i in live}
    invalid = {i for i in live if not panes[i]}
    dirty = set()
    while invalid:
        index = min(invalid, key=lambda i: (not any(n not in invalid for n in graph[i]), shapes[i].area, i))
        invalid.remove(index)
        if not graph[index]:
            # A solitary pigment below nozzle resolution belongs to its enamel.
            # An isolated silhouette with no printable interior is rejected below.
            continue
        neighbors = graph[index]
        target = min(neighbors, key=lambda n: (n in invalid, _difference(faces[index].tone, faces[n].tone),
                                                -neighbors[n], n))
        absorb(index, target)
        dirty.add(target)
        if target in invalid and panes_for(target):
            invalid.remove(target)
    result = []
    for i in sorted(live):
        for pane in (panes_for(i) if i in dirty else panes[i]):
            result.append(EnamelCell(pane, faces[i].recipe, faces[i].rgb, faces[i].source_tone))
    return result


def _flush_fills(cells: list[EnamelCell], pigments: list[EnamelCell], width: float,
                 nozzle: float, pitch: float, protected: set) -> list[EnamelCell]:
    """Keep broad changes of recipe within a chamber without outlining them in metal."""
    tree = shapely.STRtree([p.footprint for p in pigments])
    fills = []
    for cell in cells:
        pane = cell.footprint
        groups = {}
        for i in tree.query(pane, predicate="intersects"):
            pigment = pigments[i]
            key = (pigment.recipe, pigment.rgb)
            if key != (cell.recipe, cell.rgb):
                groups.setdefault(key, []).append(pigment.footprint)
        if not groups:
            fills.append(cell)
            continue
        patches = []
        for key, shapes in groups.items():
            clipped = shapely.intersection(pane, shapely.union_all(shapes, grid_size=.0001), grid_size=.0001)
            for part in shapely.get_parts(clipped):
                if isinstance(part, Polygon) and part.area > 1e-9:
                    patches.append(EnamelCell(part, *key))
        remainder = shapely.difference(pane, shapely.union_all([p.footprint for p in patches]), grid_size=.0001)
        patches.extend(EnamelCell(part, cell.recipe, cell.rgb) for part in shapely.get_parts(remainder)
                       if isinstance(part, Polygon) and part.area > 1e-9)
        painted = _merge_faces(patches, pane, width, nozzle, pitch, protected, 0., flush=True)
        fills.extend(_inlay_fills(cell, painted, nozzle, pitch))
    return fills


def _inlay_fills(cell: EnamelCell, patches: list[EnamelCell], nozzle: float,
                 pitch: float) -> list[EnamelCell]:
    """Seat flush colour inlays in a continuous ground of the chamber's own recipe."""
    # Point contacts between independent pigments become self-touching shells
    # when two optical recipes share a filament. A subpixel allowance, occupied
    # by the ground recipe, gives each inlay a single closed material interface.
    margin = min(pitch / 10, nozzle / 40)
    inlays = []
    for patch in patches:
        if (patch.recipe, patch.rgb) == (cell.recipe, cell.rgb):
            continue
        ink = patch.footprint.buffer(-margin, quad_segs=3).simplify(margin / 4)
        for shape in shapely.get_parts(shapely.set_precision(ink, .0001)):
            if shape.area >= nozzle**2 and not shape.buffer(-.45 * nozzle, quad_segs=4).is_empty:
                inlays.append(EnamelCell(shape, patch.recipe, patch.rgb))
    if not inlays:
        return [cell]
    ground = shapely.difference(cell.footprint, shapely.union_all([p.footprint for p in inlays]),
                                grid_size=.0001)
    inlays.extend(EnamelCell(part, cell.recipe, cell.rgb) for part in shapely.get_parts(ground)
                  if isinstance(part, Polygon) and not part.is_empty)
    return inlays


def _repartition(body: Polygon, seeds: list[EnamelCell], width: float, nozzle: float,
                 pitch: float, rgb: np.ndarray, attraction: float) -> tuple[list[EnamelCell], np.ndarray]:
    """Grow surviving enamel markers into unclaimed limbs before placing any wire."""
    x0, y0, x1, y1 = body.bounds
    step = min(pitch, width / 8)
    cols, rows = max(1, ceil((x1-x0) / step)), max(1, ceil((y1-y0) / step))
    # Concurrent EDT distances, two index planes, votes, labels and temporary buffers.
    if rows * cols * 64 > _MAX_PARTITION_BYTES:
        raise CloisonneBudgetError("The enamel partition exceeds its working-memory budget. Reduce the size or widen the wire.")
    origin = (x0, y0 + rows*step)
    grid = np.zeros((rows, cols), np.int32)
    for i, seed in enumerate(seeds, 1):
        _paint_poly(seed.footprint, grid, i, origin, step)
    # A bounded preference for source colour restores corners of flat motifs
    # without allowing unprintable high-contrast streaks to grow without limit.
    swatch = Image.fromarray(rgb).quantize(colors=64, dither=Image.Dither.NONE)
    palette = np.array(swatch.getpalette(), np.uint8).reshape(1, -1, 3)
    lab = cv2.cvtColor(palette.astype(np.float32) / 255, cv2.COLOR_RGB2Lab)[0]
    source_y = np.clip(((rgb.shape[0]*pitch-origin[1]+(np.arange(rows)+.5)*step)/pitch).astype(int),0,rgb.shape[0]-1)
    source_x = np.clip(((origin[0]+(np.arange(cols)+.5)*step)/pitch).astype(int),0,rgb.shape[1]-1)
    source = np.asarray(swatch)[np.ix_(source_y, source_x)]
    best = np.full(grid.shape, np.inf, np.float32)
    owner = np.zeros_like(grid)
    for color in dict.fromkeys(c.rgb for c in seeds):
        members = [i for i,c in enumerate(seeds,1) if c.rgb == color]
        mask = np.isin(grid, members)
        if not np.any(mask):
            continue
        dist, coords = ndimage.distance_transform_edt(~mask, return_indices=True)
        bias = np.minimum(1., delta_e_2000(lab, _lab(color)) / 22.) * attraction
        cost = dist*step + bias[source]
        take = cost < best
        owner[take] = grid[coords[0][take], coords[1][take]]
        best[take] = cost[take]
    grid = owner
    # A junction needs three distinct incident regions in the actual partition.
    inside = np.zeros(grid.shape, np.uint8)
    _paint_poly(body, inside, 1, origin, step)
    padded = np.pad(np.where(inside, grid, 0), 1)
    corners = (padded[:-1, :-1], padded[1:, :-1], padded[:-1, 1:], padded[1:, 1:])
    junction = np.zeros(corners[0].shape, bool)
    for a, b, c in combinations(corners, 3):
        junction |= (a != b) & (b != c) & (a != c)
    yy, xx = np.nonzero(junction)
    nodes = np.column_stack((x0 + xx*step, origin[1] - yy*step))
    regions = []
    for poly in _shared_faces(grid, step, width):
        point = poly.representative_point()
        row = np.clip(int(rows - point.y / step), 0, rows-1)
        col = np.clip(int(point.x / step), 0, cols-1)
        seed = seeds[grid[row, col]-1]
        shape = translate(poly, xoff=x0, yoff=y0).intersection(body)
        for part in shapely.get_parts(shape):
            if isinstance(part, Polygon) and part.area > 0:
                regions.append(EnamelCell(part, seed.recipe, seed.rgb, seed.source_tone))
    return regions, nodes


def _bounded_wire(footprint: BaseGeometry, cells: list[EnamelCell], width: float, nozzle: float,
                  pitch: float, nodes: np.ndarray, rgb: np.ndarray | None,
                  diameter_limit: float) -> tuple[BaseGeometry, float, float]:
    """Return unused space to adjacent enamel while keeping a full wall between panes."""
    interior = _frame_interior(footprint, width, nozzle)
    tolerance = width / 80
    shapes = [cell.footprint for cell in cells]
    # An actual circle in the vector geometry catches peaks between sample centres.
    # Aim below the public 2.2 limit, leaving room for 3MF and raster rounding.
    def remainder() -> BaseGeometry:
        return shapely.set_precision(footprint.difference(shapely.union_all(shapes)), .0001)

    wire = remainder()
    # A single chamber may wrap a many-pointed motif. Each acute corner can
    # need a separate repair even though they all belong to the same chamber.
    repair_budget = max(16, 2 * len(shapes), int(np.ceil(wire.length / (8 * width))))
    for _ in range(repair_budget):
        circle = shapely.maximum_inscribed_circle(wire, tolerance=tolerance)
        if 2*(circle.length+tolerance) <= diameter_limit * (2.03 / 2.2):
            maximum, junction = _wire_measure(wire, width, nodes)
            if maximum <= diameter_limit:
                return wire, maximum, junction
        center = Point(circle.coords[0])
        tree = shapely.STRtree(shapes)
        local = tree.query(center.buffer(circle.length + .85*width), predicate="intersects")
        if rgb is None:
            local = sorted(local, key=lambda i: (center.distance(shapes[i]), i))
        else:
            x, y = center.coords[0]
            col = np.clip(int(x/pitch), 0, rgb.shape[1]-1)
            row = np.clip(int(rgb.shape[0]-y/pitch), 0, rgb.shape[0]-1)
            color = tuple(map(int, rgb[row,col]))
            local = sorted(local, key=lambda i: (_difference(color, cells[i].rgb), center.distance(shapes[i]), i))
        grown = False
        for i in local:
            pane = shapes[i]
            patch = center.buffer(circle.length + 1.7*width, quad_segs=10).intersection(interior)
            near = tree.query(patch.buffer(width + .02*nozzle), predicate="intersects")
            guards = [shapes[n] for n in near if n != i]
            if guards:
                blocked = shapely.union_all(guards).buffer(width + .015*nozzle, quad_segs=10)
                patch = patch.difference(blocked)
            # Grow only an existing connected colour. Check nozzle clearance
            # before rejoining its new edge to the unchanged part of the pane.
            local_pane = pane.intersection(center.buffer(circle.length + 3.5*width))
            offered = local_pane.union(patch.intersection(pane.buffer(circle.length)))
            radius = nozzle / 2
            opened = offered.buffer(-radius, quad_segs=6).buffer(radius, quad_segs=6)
            connected = [part for part in shapely.get_parts(opened) if part.intersects(local_pane)]
            addition = shapely.union_all(connected).intersection(patch)
            revised = shapely.set_precision(pane.union(addition), .0001)
            if (not isinstance(revised, Polygon) or
                    center.distance(revised) >= center.distance(pane) - .04*width):
                continue
            shapes[i] = cells[i].footprint = revised
            grown = True
            break
        if not grown:
            if 2 * (circle.length + tolerance) <= diameter_limit:
                maximum, junction = _wire_measure(wire, width, nodes)
                if maximum <= diameter_limit:
                    return wire, maximum, junction
            raise CloisonneChamberError("Cloisonné cannot fit a printable enamel cell at this feature. Enlarge the printable artwork or reduce the wire width.")
        wire = remainder()
    raise CloisonneChamberError("Cloisonné wire thickness exceeded the 2.2-width print limit. Enlarge the printable artwork or reduce the wire width.")


def _make_partition(faces: list[EnamelCell], width: float, nozzle: float, pitch: float,
                    protected: set, rgb: np.ndarray, diameter_limit: float) -> CloisonneDesign:
    if not faces:
        raise CloisonneChamberError("Cloisonné needs a printable area inside the supplied outline. Enlarge the printable artwork or reduce the wire width.")
    footprint = shapely.union_all([c.footprint for c in faces])
    inner = _frame_interior(footprint, width, nozzle)
    areas = {}
    for face in faces:
        areas[face.rgb] = areas.get(face.rgb, 0.) + face.footprint.area
    complexity = np.clip((.84 - max(areas.values()) / footprint.area) / .5, 0., 1.)
    seeds = _merge_faces(faces, inner, width, nozzle, pitch, protected, 4. + 16.*complexity)
    tree = shapely.STRtree([s.footprint for s in seeds])
    cells = []
    vertices = []
    for body in shapely.get_parts(footprint):
        group = [seeds[i] for i in sorted(tree.query(body, predicate="covers"))]
        if not group:
            raise CloisonneChamberError("Cloisonné silhouette is too narrow for a wire frame and an enamel cell. Enlarge the printable artwork or reduce the wire width.")
        if len(group) == 1:
            cells.extend(group)
            continue
        regions, nodes = _repartition(body, group, width, nozzle, pitch, rgb, width * (.85 - .40*complexity))
        room = inner
        if nodes.size and width < 1.3 * nozzle:
            # Give the single-bead branches a printable landing at a junction.
            # Arachne can terminate a narrow branch short of its trunk.
            junctions = shapely.union_all(shapely.points(nodes)).buffer(width)
            branches = shapely.union_all([r.footprint.boundary.intersection(junctions) for r in regions])
            room = inner.difference(branches.buffer(.85 * nozzle))
        cells.extend(_merge_faces(regions, room, width, nozzle, pitch, protected, 0.))
        vertices.extend(nodes)
    wire, maximum, max_node = _bounded_wire(footprint, cells, width, nozzle, pitch, np.asarray(vertices),
                                            rgb, diameter_limit)
    return CloisonneDesign(cells, wire, width, nozzle, maximum, max_node, cells)
