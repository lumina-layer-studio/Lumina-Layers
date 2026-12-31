"""Capture the final optical image and geometry before the converter releases them."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
import io
import logging
from pathlib import Path
import tempfile
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image, ImageOps
import trimesh

from config import TEMP_DIR
from core.library.paths import is_library_disabled
from core.model_surface.types import SurfaceFootprint
from core.pipeline.preview_color_utils import resolve_material_preview

if TYPE_CHECKING:
    from core.vector_engine import VectorAnalysis

_log = logging.getLogger(__name__)


def optional_preview(build: Callable[[], bytes]) -> bytes | None:
    if is_library_disabled():
        return None
    try:
        return build()
    except Exception:
        _log.warning("Could not generate library preview", exc_info=True)
        return None


def save_preview(result: dict, data: bytes | None) -> None:
    if data is None:
        return
    path = None
    try:
        with tempfile.NamedTemporaryFile(dir=TEMP_DIR, suffix=".glb", delete=False) as out:
            path = Path(out.name)
            out.write(data)
        result["library_preview_path"] = out.name
    except Exception:
        _log.warning("Could not save temporary library preview", exc_info=True)
        if path is not None:
            with suppress(OSError):
                path.unlink(missing_ok=True)


def _artwork(ctx: dict, analysis: VectorAnalysis | None) -> Image.Image:
    if analysis is not None:
        from core.vector_engine import VectorProcessor

        span = max(analysis.bbox[2:4]) * analysis.scale_factor
        cache = VectorProcessor.build_preview_cache(analysis, pixels_per_mm=1600 / span)
        return Image.fromarray(cache["preview_rgba"])
    image = Image.fromarray(ctx["matched_rgb"])
    if not ctx["mask_solid"].all():
        image.putalpha(Image.fromarray(ctx["mask_solid"].astype(bool)).convert("L"))
    return image


def _plate(ctx: dict, scene: trimesh.Scene, analysis: VectorAnalysis | None, backing_id: int) -> bytes:
    from core.library.preview_glb import build_flat_preview_glb, build_heightfield_preview_glb

    if analysis is None:
        backing_id = ctx["backing_metadata"]["backing_color_id"]
        if backing_id < 0:
            backing_id = ctx["separate_backing_color_id"]
    style = resolve_material_preview(
        material_id=backing_id, slot_names=analysis.slot_names if analysis else ctx["slot_names"],
        preview_colors=analysis.preview_colors if analysis else ctx["preview_colors"],
        color_conf=ctx.get("color_conf"),
    )
    if not style.is_resolved:
        raise ValueError("Missing backing material")
    backing = "#%02x%02x%02x" % style.rgba[:3]
    # Before vector analysis is released this key only holds the matched, unpadded PNG.
    cached = ctx.get("svg_raster_preview_bytes") if analysis is not None else None
    image = Image.open(io.BytesIO(cached)) if cached else _artwork(ctx, analysis)
    if "A" in image.getbands() and image.getextrema()[-1] != (255, 255):
        cached = None
        base = Image.new("RGB", image.size, backing)
        base.paste(image, mask=image.getchannel("A"))
        image = base
    thickness = float(scene.extents[2])
    if analysis is not None:
        from shapely.affinity import affine_transform
        from core.vector_structure import resolve_structure_plan

        width, height = np.asarray(analysis.bbox[2:4]) * analysis.scale_factor
        plan = analysis.structure_plan or resolve_structure_plan(analysis)
        envelope = plan.in_units(plan.envelope, 1.)
        x0, y0, x1, y1 = envelope.bounds
        pad = max(0., -x0, -y0, x1 - width, y1 - height) if plan.outline_width_mm else 0.
        if pad:
            border = (round(pad * image.width / width), round(pad * image.height / height))
            image = ImageOps.expand(image.convert("RGB"), border=border, fill=backing)
        elif cached:
            image = cached
        shape = affine_transform(envelope, [1, 0, 0, -1, pad, height + pad])
        width, height = width + 2 * pad, height + 2 * pad
    else:
        from core.model_surface.slot_meshing import build_printable_footprint_from_voxels

        scale = ctx["pixel_scale"]
        volume = ctx["full_matrix"]
        width, height = volume.shape[2] * scale, volume.shape[1] * scale
        frame = ctx.get("raster_frame")
        if frame is not None:
            image = ImageOps.expand(image.convert("RGB"), border=frame.pad, fill=backing)
            width, height = image.width * scale, image.height * scale
        if ctx["backing_metadata"].get("is_relief"):
            from core.print_layers import resolve_layer_height_mm

            edges = ctx.get("voxel_z_edges")
            tops = range(1, len(volume) + 1) if edges is None else edges[1:]
            z = np.zeros(volume.shape[1:], dtype=np.float32)
            for plane, top in zip(volume, tops, strict=True):
                z[plane != -1] = top
            if frame is not None:
                z = np.pad(z, frame.pad)
                z[frame.ring] = frame.bands[-1].stop if frame.tops is None else frame.tops[frame.ring]
                box = Image.fromarray(z).getbbox()
                image = image.crop(box)
                z = z[box[1]:box[3], box[0]:box[2]]
                width, height = image.width * scale, image.height * scale
            z *= resolve_layer_height_mm(ctx)
            return build_heightfield_preview_glb(width, height, z, image, backing)
        if frame is not None:
            mask = np.pad(frame.body, frame.pad) | frame.ring
        else:
            mask = np.max(volume, axis=0) >= 0
            if ctx.get("separate_backing"):
                mask |= np.min(volume, axis=0) == -2
        shape = None if mask.all() else build_printable_footprint_from_voxels(
            full_matrix=mask[None].astype(np.int8) - 1, material_count=1,
            target_h=mask.shape[0], pixel_scale=scale)
    return build_flat_preview_glb(width, height, thickness, image, backing, shape)


def capture_plate(ctx: dict, scene: trimesh.Scene, analysis: VectorAnalysis | None = None, backing_id: int = 0) -> bytes | None:
    download = ctx.get("managed_download")
    if (download is None or ctx.get("export_only_3mf_path") or ctx.get("workshop_form_plan") is not None
            or ctx.get("enable_cloisonne") or ctx.get("add_loop") or ctx.get("backing_output") == "separate_project"):
        return None
    return optional_preview(lambda: _plate(ctx, scene, analysis, backing_id))


def surface_preview(ctx: dict, mesh: trimesh.Trimesh, footprint: SurfaceFootprint,
                    base_color: tuple[int, int, int], model_transform: dict | None) -> bytes:
    from core.library.preview_glb import build_surface_preview_glb
    from core.model_surface.assembly import _model_rotation_degrees, _rotation_matrix_about_anchor

    anchor = mesh.bounds.mean(0)
    anchor[2] = mesh.bounds[0, 2]
    rotation = _rotation_matrix_about_anchor(_model_rotation_degrees(model_transform), anchor)
    return build_surface_preview_glb(mesh, footprint, _artwork(ctx, ctx.get("vector_analysis")),
                                     "#%02x%02x%02x" % tuple(base_color), rotation)
