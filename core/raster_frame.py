"""Shared, padded XY footprint for the backing, frame and coating."""

from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image
import trimesh
from shapely.affinity import translate

from core.layered_meshing import build_labeled_surface_mesh
from core.mesh_generators import rasterize_boundary_geometry
from core.outline_backing_policy import FrameBand, plan_frame_layers
from core.outline_geometry import dilate_raster_outline, expand_outline, outline_pixels, outline_widths, raster_outline_holes


@dataclass(frozen=True)
class RasterFrame:
    body: np.ndarray
    ring: np.ndarray
    pad: int
    bands: tuple[FrameBand, ...]
    # Per-column top layer on the padded grid for relief frames; None is uniform.
    tops: np.ndarray | None = None

    def mesh(self, owner: str, transform: np.ndarray) -> trimesh.Trimesh | None:
        active = [b for b in self.bands if b.owner == owner]
        if not active or not self.ring.any():
            return None
        start = active[0].start
        bands = [b for b in self.bands if start <= b.start < active[-1].stop]
        if self.tops is None:
            planes = np.zeros((len(bands), *self.ring.shape), dtype=bool)
            for plane, band in zip(planes, bands):
                if band.owner == owner:
                    plane[:] = self.ring
            edges = np.array([0, *(b.stop - start for b in bands)])
        else:
            cuts = np.union1d([start, *(b.stop for b in bands)], np.unique(self.tops[self.ring]))
            cuts = cuts[(cuts >= start) & (cuts <= bands[-1].stop)]
            stops = np.array([b.stop for b in bands])
            planes = np.zeros((len(cuts) - 1, *self.ring.shape), dtype=bool)
            for plane, z in zip(planes, cuts):
                if bands[np.searchsorted(stops, z, side="right")].owner == owner:
                    plane[:] = self.tops > z
            edges = cuts - start
        mesh = build_labeled_surface_mesh(planes, material_id=True, height_px=self.ring.shape[0], z_edges=edges)
        if mesh is None:
            raise ValueError(f"Could not build {owner} frame")
        mesh.apply_translation((-self.pad, -self.pad, start))
        mesh.apply_transform(transform)
        return mesh


def outline_radius_px(outline_width_mm: float, pixel_scale_mm: float) -> int:
    """Resolve the integer frame radius on the active raster lattice."""
    return outline_pixels(outline_width_mm, pixel_scale_mm)


def expanded_mask(
    mask: np.ndarray, radius: int, inner_radius: int | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    envelope, pad = dilate_raster_outline(mask, radius, inner_radius)
    return np.pad(mask, pad), envelope


def raster_frame_bands(ctx: dict, body: np.ndarray) -> tuple[FrameBand, ...]:
    meta = ctx["backing_metadata"]
    total = ctx["total_layers"]
    through = not ctx.get("separate_backing") or ctx.get("outline_through_backing", False)
    schedule = (ctx.get("frame_crop") or {}).get("schedule")
    if schedule is not None:
        total, faces = schedule
    elif meta.get("is_relief") and ctx.get("separate_backing"):
        volume = ctx["full_matrix"]
        edges = ctx.get("voxel_z_edges")
        if edges is None:
            edges = range(len(volume) + 1)
        total = 0
        faces = []
        for i, plane in enumerate(volume):
            if np.any((plane != -1) & body):
                total = int(edges[i + 1])
                if np.any((plane >= 0) & body):
                    faces.append((int(edges[i]), total))
    else:
        first, last = meta.get("backing_z_range", (0, -1))
        faces = [(a, b) for a, b in ((0, first), (last + 1, total)) if a < b]
    return plan_frame_layers(total, faces, through=through)


def propagate_relief_tops(tops: np.ndarray) -> np.ndarray:
    """Give every empty column the top layer of its nearest occupied column."""
    from scipy.ndimage import distance_transform_edt

    nearest = distance_transform_edt(tops <= 0, return_distances=False, return_indices=True)
    return tops[tuple(nearest)]


def local_frame_tops(tops: np.ndarray, ring: np.ndarray, total: int) -> np.ndarray | None:
    """Resolve relief frame heights, or None when the uniform frame already fits."""
    if not ring.any() or not (tops > 0).any():
        return None
    local = np.where(ring, np.clip(propagate_relief_tops(tops), 1, total), 0).astype(np.int32)
    return None if (local[ring] == total).all() else local


def prepare_raster_frame(ctx: dict, boundary_mask: np.ndarray | None = None) -> RasterFrame:
    body = ctx["mask_solid"]
    if ctx.get("backing_mask") is not None:
        body = body | ctx["backing_mask"]
    outer_width, inner_width = outline_widths(ctx)
    outer, inner = (outline_radius_px(width, ctx["pixel_scale"]) for width in (outer_width, inner_width))
    pad = max(outer, inner) + 1
    boundary = ctx.get("boundary_geometry")
    crop = ctx.get("frame_crop")
    if boundary is not None and boundary_mask is None:
        boundary_mask = rasterize_boundary_geometry(boundary, height_px=body.shape[0], width_px=body.shape[1])
    if boundary_mask is not None:
        body = body & boundary_mask
    if crop:
        source = np.load(crop["path"], mmap_mode="r", allow_pickle=False)
        if "bounds" in crop:
            holes = None
            if outer != inner:
                holes_path = crop.get("holes_path")
                holes = (
                    np.load(holes_path, mmap_mode="r", allow_pickle=False)
                    if holes_path else raster_outline_holes(source)
                )
                if holes.shape != source.shape:
                    raise ValueError(f"Frame topology grid mismatch for {crop['label']}")
            ring = tile_frame_mask(
                body, outer, source, crop["bounds"], crop["exterior"],
                inner_radius=inner, holes=holes, pixel_bounds=crop.get("pixel_bounds"),
            )
        else:
            ring = np.asarray(source, dtype=bool)
            if ring.shape != (body.shape[0] + 2 * pad, body.shape[1] + 2 * pad):
                raise ValueError(f"Frame grid mismatch for {crop['label']}")
            ring = ring & ~np.pad(body, pad)
    elif boundary is not None:
        assert boundary_mask is not None
        h, w = body.shape
        envelope = rasterize_boundary_geometry(
            translate(expand_outline(boundary, outer, inner), xoff=pad, yoff=pad),
            height_px=h + 2 * pad, width_px=w + 2 * pad,
        )
        ring = envelope & ~np.pad(boundary_mask, pad)
    elif "outline_ring" in ctx:
        ring = ctx.pop("outline_ring")
    else:
        padded, envelope = expanded_mask(body, outer, inner)
        ring = envelope & ~padded
    bands = raster_frame_bands(ctx, body)
    tops = None
    if bands and ctx["backing_metadata"].get("is_relief"):
        volume = ctx["full_matrix"]
        edges = ctx.get("voxel_z_edges")
        if edges is None:
            edges = range(len(volume) + 1)
        roof = np.zeros(body.shape, dtype=np.int32)
        for top, plane in zip(edges[1:], volume):
            np.copyto(roof, top, where=(plane != -1) & body)
        tops = local_frame_tops(np.pad(roof, pad), ring, bands[-1].stop)
        if tops is not None:
            peak = int(tops.max())
            bands = tuple(FrameBand(b.start, min(b.stop, peak), b.owner) for b in bands if b.start < peak)
    return RasterFrame(body, ring, pad, bands, tops)


def _cropped_axis_samples(start: int, stop: int, size: int, pad: int) -> np.ndarray:
    """Map the halo and use the worker's exact nearest-neighbour map inside."""
    span = stop - start
    samples = start + ((2 * np.arange(-pad, size + pad, dtype=np.int64) + 1) * span) // (2 * size)
    if span != size:
        # The image worker resizes cropped RGBA with Pillow, including its
        # half-pixel tie behavior. Use the same operation on source indices.
        indexes = Image.fromarray(np.arange(start, stop, dtype=np.int32)[None, :])
        samples[pad:-pad] = np.asarray(indexes.resize((size, 1), Image.Resampling.NEAREST))[0]
    return samples


def tile_frame_mask(
    body: np.ndarray, radius: int, source: np.ndarray,
    bounds: tuple[float, float, float, float], exterior: tuple[bool, bool, bool, bool],
    *, inner_radius: int | None = None, holes: np.ndarray | None = None,
    pixel_bounds: tuple[int, int, int, int] | None = None,
) -> np.ndarray:
    """Dilate with global neighbours while preserving closed source holes and cuts."""
    height, width = body.shape
    x0, y0, x1, y1 = bounds
    inner_radius = radius if inner_radius is None else inner_radius
    pad = max(radius, inner_radius) + 1
    if pixel_bounds is None:
        xs = np.floor((x0 + (np.arange(-pad, width + pad) + .5) * (x1 - x0) / width) * source.shape[1]).astype(int)
        ys = np.floor((y0 + (np.arange(-pad, height + pad) + .5) * (y1 - y0) / height) * source.shape[0]).astype(int)
    else:
        px0, py0, px1, py1 = pixel_bounds
        xs = _cropped_axis_samples(px0, px1, width, pad)
        ys = _cropped_axis_samples(py0, py1, height, pad)
    grid = np.ix_(ys.clip(0, source.shape[0] - 1), xs.clip(0, source.shape[1] - 1))
    valid = ((ys >= 0) & (ys < source.shape[0]))[:, None] & ((xs >= 0) & (xs < source.shape[1]))[None, :]
    halo = source[grid].astype(bool) & valid
    halo[pad:-pad, pad:-pad] = body
    solid = halo.astype(np.uint8)
    kernel = np.ones((3, 3), np.uint8)
    grown = cv2.dilate(solid, kernel, iterations=radius)
    if holes is not None and radius != inner_radius:
        enclosed = holes[grid] & valid
        if enclosed.any():
            grown[enclosed] = cv2.dilate(solid, kernel, iterations=inner_radius)[enclosed]
    ring = grown.astype(bool) & ~halo
    left, top, right, bottom = exterior
    if not left:
        ring[:, :pad] = False
    if not top:
        ring[:pad] = False
    if not right:
        ring[:, -pad:] = False
    if not bottom:
        ring[-pad:] = False
    return ring


def relief_frame_schedule(
    cache: dict, *, thickness: float, pitch: float, heights: dict[str, float] | None,
    grayscale: np.ndarray | None = None, maximum: float | None = None,
    global_max_height: float | None = None, tops: np.ndarray | None = None,
) -> tuple[int, list[tuple[int, int]]] | None:
    """Return global optical intervals from the committed grid without stacking voxels.

    When given, the tops array receives each column's highest occupied layer.
    """
    from core.pipeline.s06_voxel_building import relief_columns
    from core.heightmap_loader import HeightmapLoader

    if not heights and grayscale is None:
        return None
    matrix = cache["material_matrix"]
    mask = cache["mask_solid"].astype(bool, copy=False)
    height_matrix = None
    if grayscale is not None:
        gray = grayscale if grayscale.shape == mask.shape else cv2.resize(
            grayscale, mask.shape[::-1], interpolation=cv2.INTER_LINEAR,
        )
        ceiling = maximum if maximum is not None else 5.0
        height_matrix = HeightmapLoader._map_grayscale_to_height(gray, max(thickness, ceiling), thickness)
    start, _, base_top, _, _ = relief_columns(
        cache["matched_rgb"], matrix, mask, heights or {}, thickness, pitch,
        height_identity_rgb=cache.get("height_identity_rgb"), height_matrix=height_matrix,
        minimum_backing_layers=int(cache.get("material_source") == "material_archive"),
        backing_mask=cache.get("backing_mask"), global_max_height=global_max_height,
    )
    occupied = set()
    if tops is not None:
        tops[:] = base_top + 1
    for i in range(matrix.shape[2]):
        valid = mask & (matrix[:, :, -(i + 1)] >= 0)
        occupied.update(int(k) + i for k in np.unique(start[valid]))
        if tops is not None:
            np.copyto(tops, start + i + 1, where=valid)
    total = max(int(base_top.max(initial=-1)), max(occupied, default=-1)) + 1
    return total, [(k, k + 1) for k in sorted(occupied)]
