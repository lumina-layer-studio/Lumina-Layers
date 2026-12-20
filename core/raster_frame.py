"""Shared, padded XY footprint for the backing, frame and coating."""

from dataclasses import dataclass

import cv2
import numpy as np
import trimesh
from shapely.affinity import translate

from core.layered_meshing import build_labeled_surface_mesh
from core.mesh_generators import rasterize_boundary_geometry
from core.outline_backing_policy import FrameBand, plan_frame_layers


@dataclass(frozen=True)
class RasterFrame:
    body: np.ndarray
    ring: np.ndarray
    pad: int
    bands: tuple[FrameBand, ...]

    def mesh(self, owner: str, transform: np.ndarray) -> trimesh.Trimesh | None:
        active = [b for b in self.bands if b.owner == owner]
        if not active or not self.ring.any():
            return None
        start = active[0].start
        bands = [b for b in self.bands if start <= b.start < active[-1].stop]
        planes = np.zeros((len(bands), *self.ring.shape), dtype=bool)
        for plane, band in zip(planes, bands):
            if band.owner == owner:
                plane[:] = self.ring
        edges = np.array([0, *(b.stop - start for b in bands)])
        mesh = build_labeled_surface_mesh(planes, material_id=True, height_px=self.ring.shape[0], z_edges=edges)
        if mesh is None:
            raise ValueError(f"Could not build {owner} frame")
        mesh.apply_translation((-self.pad, -self.pad, start))
        mesh.apply_transform(transform)
        return mesh


def outline_radius_px(outline_width_mm: float, pixel_scale_mm: float) -> int:
    """Resolve the integer frame radius on the active raster lattice."""
    return max(1, round(float(outline_width_mm) / float(pixel_scale_mm)))


def expanded_mask(mask: np.ndarray, radius: int) -> tuple[np.ndarray, np.ndarray]:
    pad = radius + 1
    padded = np.pad(mask, pad)
    envelope = cv2.dilate(padded.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=radius)
    return padded, envelope.astype(bool)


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


def prepare_raster_frame(ctx: dict, boundary_mask: np.ndarray | None = None) -> RasterFrame:
    body = ctx["mask_solid"]
    if ctx.get("backing_mask") is not None:
        body = body | ctx["backing_mask"]
    radius = outline_radius_px(ctx.get("outline_width", 2.), ctx["pixel_scale"])
    pad = radius + 1
    boundary = ctx.get("boundary_geometry")
    crop = ctx.get("frame_crop")
    if crop:
        source = np.load(crop["path"], mmap_mode="r", allow_pickle=False)
        if "bounds" in crop:
            ring = tile_frame_mask(body, radius, source, crop["bounds"], crop["exterior"])
        else:
            if boundary_mask is not None:
                body = body & boundary_mask
            ring = np.asarray(source, dtype=bool)
            if ring.shape != (body.shape[0] + 2 * pad, body.shape[1] + 2 * pad):
                raise ValueError(f"Frame grid mismatch for {crop['label']}")
            ring = ring & ~np.pad(body, pad)
    elif boundary is not None:
        h, w = body.shape
        if boundary_mask is None:
            boundary_mask = rasterize_boundary_geometry(boundary, height_px=h, width_px=w)
        body = body & boundary_mask
        envelope = rasterize_boundary_geometry(
            translate(boundary.buffer(radius), xoff=pad, yoff=pad),
            height_px=h + 2 * pad, width_px=w + 2 * pad,
        )
        ring = envelope & ~np.pad(boundary_mask, pad)
    elif "outline_ring" in ctx:
        ring = ctx.pop("outline_ring")
    else:
        padded, envelope = expanded_mask(body, radius)
        ring = envelope & ~padded
    return RasterFrame(body, ring, pad, raster_frame_bands(ctx, body))


def tile_frame_mask(
    body: np.ndarray, radius: int, source: np.ndarray,
    bounds: tuple[float, float, float, float], exterior: tuple[bool, bool, bool, bool],
) -> np.ndarray:
    """Dilate with global neighbours, retaining overflow only at the canvas perimeter."""
    height, width = body.shape
    x0, y0, x1, y1 = bounds
    pad = radius + 1
    xs = np.floor((x0 + (np.arange(-pad, width + pad) + .5) * (x1 - x0) / width) * source.shape[1]).astype(int)
    ys = np.floor((y0 + (np.arange(-pad, height + pad) + .5) * (y1 - y0) / height) * source.shape[0]).astype(int)
    halo = source[np.ix_(ys.clip(0, source.shape[0] - 1), xs.clip(0, source.shape[1] - 1))].astype(bool)
    halo[:, (xs < 0) | (xs >= source.shape[1])] = False
    halo[(ys < 0) | (ys >= source.shape[0])] = False
    halo[pad:-pad, pad:-pad] = body
    ring = cv2.dilate(halo.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=radius).astype(bool) & ~halo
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
    global_max_height: float | None = None,
) -> tuple[int, list[tuple[int, int]]] | None:
    """Return global optical intervals from the committed grid without stacking voxels."""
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
    for i in range(matrix.shape[2]):
        valid = mask & (matrix[:, :, -(i + 1)] >= 0)
        occupied.update(int(k) + i for k in np.unique(start[valid]))
    total = max(int(base_top.max(initial=-1)), max(occupied, default=-1)) + 1
    return total, [(k, k + 1) for k in sorted(occupied)]
