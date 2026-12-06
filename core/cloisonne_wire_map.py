"""Read a user-supplied wire guide without changing the artwork or its recipes."""
from __future__ import annotations

import math
import re
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
from PIL import Image, ImageOps

from core.cloisonne import _check_image_budget, _MAX_GUIDE_EDGE, _MAX_GUIDE_PIXELS
from core.cloisonne_svg_budget import check_recorded_curves, check_svg_source
from core.errors import CloisonneBudgetError, InvalidWireMapError, WireMapRequiredError
from core.pipeline.processing_ops.svg_rasterizer import SvgRasterBudgetError, _parse_svg_length_to_px, rasterize_svg

FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP", ".bmp": "BMP"}


def _svg_size(path: Path) -> tuple[int, int]:
    root = ElementTree.parse(path).getroot()
    if root.tag.rsplit("}", 1)[-1] != "svg":
        raise InvalidWireMapError()
    for node in root.iter():
        # Wire guides are self-contained vectors. External images can allocate an
        # independent raster outside the validated canvas.
        if node.tag.rsplit("}", 1)[-1] in {"image", "feImage", "foreignObject"}:
            raise InvalidWireMapError()
        if any(k.rsplit("}", 1)[-1] == "href" and not v.strip().startswith("#")
               for k, v in node.attrib.items()):
            raise InvalidWireMapError()
    width, height = (_parse_svg_length_to_px(root.get(k)) for k in ("width", "height"))
    view = re.split(r"[\s,]+", root.get("viewBox", "").strip())
    if len(view) == 4:
        vw, vh = map(float, view[2:])
        if not all(math.isfinite(v) and v > 0 for v in (vw, vh)):
            raise InvalidWireMapError()
        width = width or (height * vw / vh if height else vw)
        height = height or width * vh / vw
    if not width or not height:
        raise InvalidWireMapError()
    return max(1, math.ceil(width)), max(1, math.ceil(height))


def _read(path: Path, render_width: int | None = None) -> tuple[Image.Image, tuple[int, int]]:
    if not path.is_file() or path.is_symlink():
        raise InvalidWireMapError()
    try:
        if path.suffix.lower() == ".svg":
            from lumina_svg_core import record_paint_commands

            size = _svg_size(path)
            _check_image_budget(size)
            check_svg_source(str(path))
            width = render_width or size[0]
            _check_image_budget((width, max(1, math.ceil(width * size[1] / size[0]))))
            check_recorded_curves(record_paint_commands(str(path)), width, .25)
            rgba = rasterize_svg(str(path), width, 1, crop_to_content=False, _min_quality_px=1,
                                 _max_longest_px=_MAX_GUIDE_EDGE, _max_total_pixels=_MAX_GUIDE_PIXELS,
                                 _strict_target_budget=True, _cache_result=False)
            image = Image.fromarray(rgba)
        else:
            with Image.open(path) as src:
                if src.format != FORMATS.get(path.suffix.lower()):
                    raise InvalidWireMapError()
                _check_image_budget(src.size)
                image = ImageOps.exif_transpose(src).convert("RGBA")
                size = image.size
        if image.getchannel("A").getbbox() is None:
            raise InvalidWireMapError()
        return image, size
    except (Image.DecompressionBombError, SvgRasterBudgetError) as exc:
        raise CloisonneBudgetError("Reduce the wire map dimensions before uploading.") from exc
    except (OSError, ValueError, OverflowError, RuntimeError, ElementTree.ParseError) as exc:
        raise InvalidWireMapError() from exc


def wire_map_thumbnail(path: Path) -> tuple[Image.Image, tuple[int, int]]:
    image, size = _read(path)
    image.thumbnail((512, 512), Image.Resampling.LANCZOS)
    return image, size


def custom_wire_guide(ctx: dict, shape: tuple[int, int]) -> np.ndarray:
    path = ctx.get("cloisonne_wire_map_path")
    if not path:
        raise WireMapRequiredError()
    _check_image_budget(shape)
    h, w = shape
    left, top, right, bottom = ctx.get("cloisonne_wire_map_box") or (0., 0., 1., 1.)
    image, _ = _read(Path(path), max(1, round(w / (right - left))))
    invert = bool(ctx.get("cloisonne_wire_map_invert"))
    gray = Image.new("L", image.size, 0 if invert else 255)
    gray.paste(image.convert("L"), mask=image.getchannel("A"))
    if invert:
        gray = ImageOps.invert(gray)
    region = (left * gray.width, top * gray.height, right * gray.width, bottom * gray.height)
    return np.asarray(gray.resize((w, h), Image.Resampling.LANCZOS, box=region).convert("RGB"))
