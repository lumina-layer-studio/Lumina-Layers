"""Unit-height frame for the editor's existing artwork coordinate system."""

from dataclasses import asdict

import numpy as np
import trimesh

from core.outline_backing_policy import FrameBand, plan_frame_layers
from core.print_layers import backing_layers
from core.outline_geometry import dilate_raster_outline, outline_pixels, outline_widths
from core.raster_frame import RasterFrame, local_frame_tops, relief_frame_schedule


def _unit_frame(
    cache: dict, outer_width: float, inner_width: float, scale_x: float, scale_y: float,
    tops: np.ndarray | None = None, total: int = 1,
) -> trimesh.Trimesh:
    """Build the ring in [0, 1]; relief columns stop at their fraction of total."""
    mask = np.asarray(cache["mask_solid"], dtype=bool)
    if mask.ndim != 2 or not mask.any():
        raise ValueError("No artwork in the preview")
    if cache.get("backing_mask") is not None:
        mask = mask | cache["backing_mask"]
    pixel = float(cache.get("pixel_scale") or cache["target_width_mm"] / mask.shape[1])
    sx, sy = pixel * scale_x, pixel * scale_y
    rows, cols = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
    cx, cy = (cols[0] + cols[-1] + 1) * sx / 2, (rows[0] + rows[-1] + 1) * sy / 2
    if cache.get("keychain_vector_body") is not None:
        from shapely import from_wkb
        from shapely.affinity import scale
        from core.vector_structure import outline_envelope
        from core.vector_layer_geometry import build_vector_layered_volume

        unit = cache["keychain_vector_mm_per_unit"]
        body = scale(from_wkb(cache["keychain_vector_body"].tobytes()), unit * scale_x, unit * scale_y, origin=(0, 0))
        if cache.get("glb_renderer") != "segmented":
            x0, y0, x1, y1 = body.bounds
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        ring = outline_envelope(body, outer_width, inner_width=inner_width).difference(body)
        if ring.is_empty:
            return trimesh.Trimesh()
        slabs = [{"geometry": ring, "height": 1., "z_offset": 0.}]
        if tops is not None:
            from core.vector_engine import _frame_slabs, relief_frame_steps

            pad = int(np.ceil(max(outer_width, inner_width) / min(sx, sy))) + 3
            steps = relief_frame_steps(ring, np.pad(tops, pad), [sx, 0., 0., sy, -pad * sx, -pad * sy], total)
            if steps:
                slabs = _frame_slabs(ring, (FrameBand(0, total, "outline"),), "outline", 1. / total, steps)
        mesh = build_vector_layered_volume(slabs, scale_mm_per_svg_unit=1.)
        if mesh is None:
            raise ValueError("Empty vector outline")
        if len(slabs) > 1:
            # Keep caps and walls apart so stacked slabs shade without seams.
            mesh = trimesh.graph.smooth_shade(mesh, angle=np.pi / 4)
        mesh.apply_transform(np.diag([1., -1., 1., 1.]))
        mesh.apply_translation((-cx, cy, 0))
    else:
        exterior = outline_pixels(outer_width, sx)
        interior = outline_pixels(inner_width, sx)
        if max(exterior, interior) > max(1024, *mask.shape):
            raise ValueError("Outline is too wide for the preview grid")
        envelope, pad = dilate_raster_outline(mask, exterior, interior)
        ring = envelope & ~np.pad(mask, pad)
        local = None if tops is None else local_frame_tops(np.pad(tops, pad), ring, total)
        count = 1 if local is None else total
        frame = RasterFrame(mask, ring, pad, (FrameBand(0, count, "outline"),), local)
        mesh = frame.mesh("outline", np.diag([sx, sy, 1. / count, 1.]))
        if mesh is None:
            return trimesh.Trimesh()
        mesh.apply_translation((-cx, cy - mask.shape[0] * sy, 0))
    return mesh


def _native_relief_bands(
    cache: dict, gray: np.ndarray | None, heights: dict[str, float] | None,
    maximum: float | None, pitch: float, backing: float, width_mm: float,
) -> tuple[tuple[FrameBand, ...], np.ndarray]:
    """Sample the current edited recipes at native representative points."""
    from scipy.spatial import cKDTree
    from shapely import points
    from core.vector_engine import VectorProcessor, relief_frame_bands, relief_record_top

    xy = cache["vector_relief_points"]
    matrix = cache["material_matrix"]
    rows, cols, depth = matrix.shape
    colors = cache.get("height_identity_rgb", cache["matched_rgb"])
    indices = np.clip((xy * [cols, rows]).astype(int), 0, [cols - 1, rows - 1])
    solid = np.asarray(cache["mask_solid"], dtype=bool)
    visible = solid[indices[:, 1], indices[:, 0]]
    xy, indices = xy[visible], indices[visible]
    records = (
        {"geometry": point, "recipe": matrix[y, x].tolist(), "height_identity_rgb": tuple(colors[y, x])}
        for point, (x, y) in zip(points(xy * [1., rows / cols]), indices)
    )
    channels = len(cache["slot_names"])
    runs = VectorProcessor.prepare_relief_runs(
        records, num_layers=depth, num_channels=channels, layer_h=pitch, default_height_mm=backing,
        height_mode="heightmap" if gray is not None else "color", color_height_map=heights,
        heightmap_path=None, heightmap_gray=gray, heightmap_max_height=maximum,
        bbox=(0., 0., 1., rows / cols), scale_factor=width_mm,
    )
    tops = np.zeros((rows, cols), dtype=np.int32)
    if runs:
        # Spread each sampled height over the pixels sharing its colour and recipe.
        keys = np.zeros(np.count_nonzero(solid), dtype=np.int64)
        for layer in (*np.moveaxis(np.asarray(colors)[solid], 1, 0), *np.moveaxis(np.asarray(matrix)[solid], 1, 0)):
            keys = keys * 1000003 + layer.astype(np.int64)
        groups = np.unique(keys, return_inverse=True)[1].ravel()
        group_map = np.full((rows, cols), -1)
        group_map[solid] = groups
        cells = np.argwhere(solid)
        seeds = indices[:, ::-1]
        seed_groups = group_map[seeds[:, 0], seeds[:, 1]]
        heights_at = np.array([relief_record_top(run, channels) for run in runs])
        order, seed_order = np.argsort(groups, kind="stable"), np.argsort(seed_groups, kind="stable")
        spread = np.zeros(len(cells), dtype=np.int32)
        for group in np.unique(seed_groups):
            members = order[slice(*np.searchsorted(groups[order], [group, group + 1]))]
            own = seed_order[slice(*np.searchsorted(seed_groups[seed_order], [group, group + 1]))]
            nearest = cKDTree(seeds[own]).query(cells[members])[1] if len(own) > 1 else 0
            spread[members] = heights_at[own][nearest]
        tops[solid] = spread
    return relief_frame_bands(runs, channels, through=False), tops


def build_outline_preview(
    cache: dict, gray: np.ndarray | None, *, width: float, scale_x: float, scale_y: float,
    pitch: float, backing: float, optical: float, face: str, heights: dict[str, float] | None = None,
    heightmap_max: float | None = None, wire: float | None = None,
    enable_outline: bool = True, enable_inner_outline: bool | None = None,
    inner_outline_width: float = 2.0,
) -> dict:
    outer, inner = outline_widths({
        "enable_outline": enable_outline, "outline_width": width,
        "enable_inner_outline": enable_inner_outline, "inner_outline_width": inner_outline_width,
    })
    tops = None
    base = backing_layers(backing, pitch)
    count = max(1, round(optical / pitch))
    if heights or gray is not None:
        tops = np.zeros(np.shape(cache["mask_solid"]), dtype=np.int32)
    if tops is not None and cache.get("vector_relief_points") is not None and gray is None:
        bands, tops = _native_relief_bands(
            cache, gray, heights, heightmap_max, pitch, backing, cache["target_width_mm"] * scale_x,
        )
        if not bands:
            raise ValueError("No visible native relief recipes")
        total, face = bands[-1].stop, "up"
    elif tops is not None and (schedule := relief_frame_schedule(
        cache, thickness=backing, pitch=pitch, heights=heights, grayscale=gray, maximum=heightmap_max, tops=tops,
    )):
        total, faces = schedule
        face = "up"
        bands = plan_frame_layers(total, faces, through=False)
    else:
        if wire:
            count += max(1, round(wire / pitch))
            face = "up"
        total = base + count * (2 if face == "double" else 1)
        start = base if face == "up" else 0
        faces = [(start, start + count)]
        if face == "double":
            faces.append((total - count, total))
        bands = plan_frame_layers(total, faces, through=False)
    mesh = _unit_frame(cache, outer, inner, scale_x, scale_y, tops, total)
    z = mesh.vertices[:, 2] if len(mesh.vertices) else np.zeros(0)
    return {
        "positions": mesh.vertices.astype(np.float32).ravel().tolist(), "indices": mesh.faces.ravel().tolist(),
        "bands": [asdict(band) for band in bands], "face": face, "pitch": pitch,
        "total": total, "color_layers": count,
        **({"stepped": True} if np.any((z > 1e-6) & (z < 1 - 1e-6)) else {}),
    }
