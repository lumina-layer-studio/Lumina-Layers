"""Unit-height frame for the editor's existing artwork coordinate system."""

from dataclasses import asdict

import numpy as np
import trimesh

from core.outline_backing_policy import FrameBand, plan_frame_layers
from core.print_layers import backing_layers
from core.outline_geometry import dilate_raster_outline, outline_pixels, outline_widths
from core.raster_frame import RasterFrame, relief_frame_schedule


def _unit_frame(
    cache: dict, outer_width: float, inner_width: float, scale_x: float, scale_y: float,
) -> trimesh.Trimesh:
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
        mesh = build_vector_layered_volume(
            [{"geometry": ring, "height": 1., "z_offset": 0.}], scale_mm_per_svg_unit=1.,
        )
        if mesh is None:
            raise ValueError("Empty vector outline")
        mesh.apply_transform(np.diag([1., -1., 1., 1.]))
        mesh.apply_translation((-cx, cy, 0))
    else:
        exterior = outline_pixels(outer_width, sx)
        interior = outline_pixels(inner_width, sx)
        if max(exterior, interior) > max(1024, *mask.shape):
            raise ValueError("Outline is too wide for the preview grid")
        envelope, pad = dilate_raster_outline(mask, exterior, interior)
        frame = RasterFrame(mask, envelope & ~np.pad(mask, pad), pad, (FrameBand(0, 1, "outline"),))
        mesh = frame.mesh("outline", np.diag([sx, sy, 1., 1.]))
        if mesh is None:
            return trimesh.Trimesh()
        mesh.apply_translation((-cx, cy - mask.shape[0] * sy, 0))
    return mesh


def _native_relief_bands(
    cache: dict, gray: np.ndarray | None, heights: dict[str, float] | None,
    maximum: float | None, pitch: float, backing: float, width_mm: float,
) -> tuple[FrameBand, ...]:
    """Sample the current edited recipes at native representative points."""
    from shapely import points
    from core.vector_engine import VectorProcessor, relief_frame_bands

    xy = cache["vector_relief_points"]
    matrix = cache["material_matrix"]
    rows, cols, depth = matrix.shape
    colors = cache.get("height_identity_rgb", cache["matched_rgb"])
    indices = np.clip((xy * [cols, rows]).astype(int), 0, [cols - 1, rows - 1])
    records = (
        {"geometry": point, "recipe": matrix[y, x].tolist(), "height_identity_rgb": tuple(colors[y, x])}
        for point, (x, y) in zip(points(xy * [1., rows / cols]), indices)
        if cache["mask_solid"][y, x]
    )
    channels = len(cache["slot_names"])
    runs = VectorProcessor.prepare_relief_runs(
        records, num_layers=depth, num_channels=channels, layer_h=pitch, default_height_mm=backing,
        height_mode="heightmap" if gray is not None else "color", color_height_map=heights,
        heightmap_path=None, heightmap_gray=gray, heightmap_max_height=maximum,
        bbox=(0., 0., 1., rows / cols), scale_factor=width_mm,
    )
    return relief_frame_bands(runs, channels, through=False)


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
    mesh = _unit_frame(cache, outer, inner, scale_x, scale_y)
    base = backing_layers(backing, pitch)
    count = max(1, round(optical / pitch))
    if (heights or gray is not None) and cache.get("vector_relief_points") is not None:
        bands = _native_relief_bands(
            cache, gray, heights, heightmap_max, pitch, backing, cache["target_width_mm"] * scale_x,
        )
        if not bands:
            raise ValueError("No visible native relief recipes")
        total, face = bands[-1].stop, "up"
    elif schedule := relief_frame_schedule(
        cache, thickness=backing, pitch=pitch, heights=heights, grayscale=gray, maximum=heightmap_max,
    ):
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
    return {
        "positions": mesh.vertices.astype(np.float32).ravel().tolist(), "indices": mesh.faces.ravel().tolist(),
        "bands": [asdict(band) for band in bands], "face": face, "pitch": pitch,
        "total": total, "color_layers": count,
    }
