"""Lumina Studio - 3MF Cover Thumbnail Builder

中文标题：3MF 封面缩略图构建器

This module turns a cover image into five PNG byte payloads. Fat Cat describes
their package paths and relationships.

本模块生成三张封面缩略图与两张 512×512 盘内预览 PNG；包内路径与关系由 Fat Cat 描述。

设计要点：
- 5 张 PNG 共享同一份解码结果（``_decode_source`` 只跑一次）；
- letterbox 等比缩放 + 居中放置 + 不裁切，剩余区域填充不透明纯白；
- 任何解码 / 编码异常都被捕获为占位 bundle，调用方可以同步检查 ``warning``
  字段决定是否发出 WARNING；``cover_source is None`` 时静默占位。
"""

from __future__ import annotations

import io
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional, Tuple, Union

import numpy as np
from PIL import Image


__all__ = [
    "CoverSpec",
    "CoverPngBundle",
    "CoverThumbnailBuilder",
    "COVER_THUMBNAIL_SPECS",
    "COVER_PLATE_SPECS",
    "clear_cover_thumbnail_cache",
    "build_plate_small_preview",
    "build_empty_plate_preview",
    "build_preview_cover_image",
    "resolve_export_cover_source",
    "PlatePreviewRenderer",
]


class PlatePreviewRenderer:
    """Bounded NumPy depth rasterizer for native top and object-picking images.

    The orthographic camera covers the printable bed, with +Y upward. Picking
    stores model_instance.identify_id in little-endian RGB, with alpha 255;
    all volumes of an instance share that ID. No antialiasing may blend IDs.
    """

    size = 512

    def __init__(self, printable_area: list[list[float]]) -> None:
        area = np.asarray(printable_area, dtype=np.float64)
        if (area.ndim != 2 or area.shape[1] != 2 or len(area) < 3
                or not np.isfinite(area).all()):
            raise ValueError("Preview requires a finite XY printable area")
        lower, upper = area.min(axis=0), area.max(axis=0)
        extent = float(np.max(upper - lower))
        if np.any(upper <= lower):
            raise ValueError("Preview requires a non-empty printable area")
        self._center = (lower + upper) / 2
        self._scale = self.size / extent
        self._depth = np.full(self.size * self.size, -np.inf)
        self._top = np.zeros((self.size * self.size, 4), dtype=np.uint8)
        self._pick = np.zeros_like(self._top)

    def add_mesh(
        self, vertices: np.ndarray, faces: np.ndarray, color: tuple[int, int, int],
        identify_id: int, transform: list[float] | tuple[float, ...] | None = None,
    ) -> None:
        """Project actual triangles, preserving concavities, holes and occlusion."""
        points = np.asarray(vertices, dtype=np.float64)
        face_indices = np.asarray(faces)
        for name, values in (("vertices", points), ("faces", face_indices)):
            if values.size and (values.ndim != 2 or values.shape[1] != 3):
                raise ValueError(f"Preview {name} must have shape (N, 3)")
        if not points.size or not face_indices.size:
            return
        if not 0 <= identify_id <= 0xFFFFFF:
            raise ValueError("Native picking identify_id must fit in 24 bits")
        if transform is not None:
            matrix = np.asarray(transform, dtype=np.float64)
            points = points @ matrix[:9].reshape(3, 3) + matrix[9:]
        projected = points.copy()
        projected[:, 0] = (points[:, 0] - self._center[0]) * self._scale + self.size / 2
        projected[:, 1] = (self._center[1] - points[:, 1]) * self._scale + self.size / 2
        triangles = projected[face_indices]
        a, b, c = triangles[:, 0], triangles[:, 1], triangles[:, 2]
        denominator = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 1] - c[:, 1])
        lower = np.maximum(np.ceil(triangles[:, :, :2].min(axis=1) - .5), 0).astype(np.int64)
        upper = np.minimum(np.floor(triangles[:, :, :2].max(axis=1) - .5), self.size - 1).astype(np.int64)
        widths = np.maximum(upper - lower + 1, 0)
        counts = widths[:, 0] * widths[:, 1]
        active = (np.abs(denominator) > 1e-12) & (counts > 0)
        triangles, denominator, lower, widths, counts = (
            value[active] for value in (triangles, denominator, lower, widths, counts)
        )
        cumulative = np.cumsum(counts)
        pick_color = (identify_id & 255, (identify_id >> 8) & 255, (identify_id >> 16) & 255, 255)
        start = 0
        while start < len(triangles):
            # At most one canvas worth of fragments per vectorized batch.
            previous = int(cumulative[start - 1]) if start else 0
            end = max(start + 1, int(np.searchsorted(cumulative, previous + self.size ** 2, side="right")))
            n = counts[start:end]
            indices = np.repeat(np.arange(start, end), n)
            offsets = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
            x = lower[indices, 0] + offsets % widths[indices, 0]
            y = lower[indices, 1] + offsets // widths[indices, 0]
            a, b, c = triangles[indices, 0], triangles[indices, 1], triangles[indices, 2]
            px, py = x + .5 - c[:, 0], y + .5 - c[:, 1]
            wa = ((b[:, 1] - c[:, 1]) * px + (c[:, 0] - b[:, 0]) * py) / denominator[indices]
            wb = ((c[:, 1] - a[:, 1]) * px + (a[:, 0] - c[:, 0]) * py) / denominator[indices]
            inside = (wa >= -1e-9) & (wb >= -1e-9) & (wa + wb <= 1 + 1e-9)
            pixels = (y * self.size + x)[inside]
            z = (wa * a[:, 2] + wb * b[:, 2] + (1 - wa - wb) * c[:, 2])[inside]
            np.maximum.at(self._depth, pixels, z)
            visible = pixels[z >= self._depth[pixels]]
            self._top[visible] = (*color, 255)
            self._pick[visible] = pick_color
            start = end

    def images(self) -> tuple[Image.Image, Image.Image]:
        """Return aligned RGBA images without introducing picking edge colors."""
        return tuple(Image.fromarray(pixels.reshape(self.size, self.size, 4))
                     for pixels in (self._top, self._pick))

    def png_bytes(self) -> tuple[bytes, bytes]:
        """Encode with fast lossless compression; no expensive optimization pass."""
        payloads = []
        for image in self.images():
            buffer = io.BytesIO()
            image.save(buffer, format="PNG", compress_level=1)
            payloads.append(buffer.getvalue())
        return tuple(payloads)


@lru_cache(maxsize=1)
def build_empty_plate_preview() -> bytes:
    """Return an unpickable 512px PNG when bed coordinates are unavailable."""
    image = Image.new("RGBA", (PlatePreviewRenderer.size, PlatePreviewRenderer.size))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", compress_level=1)
    return buffer.getvalue()


def build_plate_small_preview(plate_main: bytes) -> bytes:
    """Build the native 128x128 plate preview.

    构建原生的 128x128 盘面预览。

    Args:
        plate_main: Encoded main plate image. 编码后的主盘面图片。

    Returns:
        Resized RGBA PNG bytes. 缩放后的 RGBA PNG 字节。
    """
    with Image.open(io.BytesIO(plate_main)) as image:
        resized = image.convert("RGBA").resize((128, 128), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        resized.save(buffer, format="PNG", optimize=True)
        return buffer.getvalue()


# ---------------------------------------------------------------------------
# Public dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CoverSpec:
    """Single cover or plate PNG specification.

    单档封面 / plate PNG 的规格。

    Attributes:
        logical_name: Debug/log name. Domain values are
            ``{"package", "middle", "small", "plate", "plate_no_light"}``.
            (调试与日志用的逻辑名)
        width: Target width in pixels. (目标宽度，像素)
        height: Target height in pixels. (目标高度，像素)
        zip_path: Fat Cat supplied package path. (Fat Cat 提供的包内路径)
        relationship_type: Fat Cat supplied relationship URI, if any.
            Fat Cat 提供的关系 URI；未声明时为空。
    """

    logical_name: str
    width: int
    height: int
    zip_path: str
    relationship_type: Optional[str]


def _cover_spec(logical_name: str, role: str, width: int, height: int) -> CoverSpec:
    from utils.fatcat_metadata import metadata_resource_specs

    resource = metadata_resource_specs("BambuStudio")[role]
    return CoverSpec(
        logical_name, width, height, resource["path"],
        resource.get("relationship", {}).get("type"),
    )


# Image dimensions for each resource role.
COVER_THUMBNAIL_SPECS: Tuple[CoverSpec, ...] = (
    _cover_spec("package", "thumbnail_package", 240, 180),
    _cover_spec("middle", "thumbnail_middle", 680, 510),
    _cover_spec("small", "thumbnail_small", 251, 188),
)


COVER_PLATE_SPECS: Tuple[CoverSpec, ...] = (
    _cover_spec("plate", "plate_main", 512, 512),
    _cover_spec("plate_no_light", "plate_no_light", 512, 512),
)

@dataclass(frozen=True)
class CoverPngBundle:
    """All cover + plate PNG bytes one 3MF export needs.

    单次 3MF 导出所需的全部 cover + plate PNG 字节集合。

    Attributes:
        thumbnail_3mf: 240×180 package cover PNG bytes.（包级封面 PNG）
        thumbnail_middle: 680×510 cover PNG bytes.（中尺寸封面 PNG）
        thumbnail_small: 251×188 cover PNG bytes.（小尺寸封面 PNG）
        plate_main: 512×512 plate preview PNG bytes.（盘内预览 PNG）
        plate_no_light: 512×512 unlit plate preview PNG bytes.（无光照盘内预览 PNG）
        is_placeholder: ``True`` iff all five fields come from the placeholder
            cache (i.e. were not derived from a usable ``cover_source``).
            (是否所有 PNG 均为占位字节)
        warning: When the build fell back to placeholder due to a real failure,
            this dict carries ``error_type`` / ``error_message`` /
            ``fallback_action``. ``None`` when the build succeeded **or** when
            ``cover_source is None`` (silent placeholder for calibration / kit
            paths). The ``path`` field is appended by the writer when emitting
            the WARNING log because only the writer knows ``output_path``.
            (失败回退路径下提供结构化日志字段；``cover_source is None`` 的静默占位
            场景为 ``None``)
    """

    thumbnail_3mf: bytes
    thumbnail_middle: bytes
    thumbnail_small: bytes
    plate_main: bytes
    plate_no_light: bytes
    is_placeholder: bool
    warning: Optional[dict]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


# Module-level cache: process-wide white-background placeholder PNG bytes,
# keyed by ``(width, height)``. Each size is encoded at most once per
# interpreter lifetime.
_PLACEHOLDER_PNG_CACHE: dict = {}
_COVER_PATH_BUNDLE_CACHE_SIZE = 64


_ALL_SPECS: Tuple[CoverSpec, ...] = COVER_THUMBNAIL_SPECS + COVER_PLATE_SPECS


# Acceptable cover_source types per design (str path, raw bytes, decoded
# Pillow image, or explicit None for silent placeholder).
_CoverSource = Union[str, bytes, "Image.Image", None]


def _truncate(value: str, limit: int) -> str:
    """Truncate ``value`` to at most ``limit`` characters, ``...`` suffix on cut.

    Mirrors the field-length contract from R6.3 (``error_message`` ≤ 2048,
    ``error_type`` ≤ 256, ``path`` ≤ 1024 chars).
    """

    if len(value) <= limit:
        return value
    if limit <= 3:
        return value[:limit]
    return value[: limit - 3] + "..."


def _make_warning(error_type: str, error_message: str) -> dict:
    """Build the ``error_type`` / ``error_message`` / ``fallback_action`` triple.

    ``path`` is intentionally left out — the writer fills it when emitting the
    structured WARNING (``bambu_3mf_cover_thumbnail_failed``) because only the
    writer knows the output 3MF path.
    """

    return {
        "error_type": _truncate(error_type, 256),
        "error_message": _truncate(error_message, 2048),
        "fallback_action": "placeholder_written",
    }


def _composite_to_white(image: "Image.Image") -> "Image.Image":
    """Alpha-composite ``image`` onto opaque white and return an RGB copy.

    支持 RGBA / LA / 含透明色的 P 等模式；对纯 RGB / L 则直接 ``convert("RGB")``。
    """

    has_alpha = image.mode in ("RGBA", "LA") or (
        image.mode == "P" and "transparency" in image.info
    )
    if has_alpha:
        rgba = image.convert("RGBA")
        white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        composited = Image.alpha_composite(white, rgba)
        return composited.convert("RGB")
    return image.convert("RGB")


def render_svg_cover(source: str, target_width_mm: float = 256.0) -> Image.Image:
    """Render the full transparent canvas within the largest plate preview size."""
    from core.pipeline.processing_ops.svg_rasterizer import rasterize_svg

    return Image.fromarray(rasterize_svg(
        source, target_width_mm, pixels_per_mm=2.0, crop_to_content=False,
        _min_quality_px=1, _max_longest_px=512, _cache_result=False,
    ))


def _decode_source(
    source: _CoverSource,
) -> Tuple[Optional["Image.Image"], Optional[dict]]:
    """Decode ``source`` into an opaque RGB Pillow image.

    Returns ``(image, None)`` on success, ``(None, None)`` for the silent
    ``source is None`` path, and ``(None, warning_dict)`` for any failure.

    错误分类映射（呼应 design Source Resolution Policy 表）：

    - ``source_unavailable``：``str`` 路径不存在
    - ``source_empty``：``str`` 路径文件 0 字节、或 ``bytes`` 长度为 0
    - ``source_decode_error``：Pillow 解码异常
    - ``source_zero_dimension``：解码后宽或高 < 1
    - ``source_unsupported_type``：``cover_source`` 既不是
      ``None`` / ``str`` / ``bytes`` / ``PIL.Image.Image``
    """

    if source is None:
        return None, None

    if isinstance(source, str):
        try:
            if not os.path.exists(source):
                return None, _make_warning(
                    "source_unavailable", f"no such file: {source}"
                )
            try:
                size = os.path.getsize(source)
            except OSError as exc:
                return None, _make_warning(
                    "source_unavailable", f"stat failed: {exc}"
                )
            if size == 0:
                return None, _make_warning(
                    "source_empty", f"zero-byte file: {source}"
                )
            if source.lower().endswith(".svg"):
                return _composite_to_white(render_svg_cover(source)), None
            with Image.open(source) as opened:
                opened.load()
                if opened.width < 1 or opened.height < 1:
                    return None, _make_warning(
                        "source_zero_dimension",
                        f"decoded size {opened.size} has zero dimension",
                    )
                # _composite_to_white internally calls convert(); make a real
                # in-memory copy first so we can release the file handle when
                # the ``with`` block exits.
                return _composite_to_white(opened), None
        except (OSError, ValueError, RuntimeError, ImportError, SyntaxError, Image.DecompressionBombError) as exc:
            return None, _make_warning("source_decode_error", str(exc))
        except MemoryError:
            raise
        except Exception as exc:  # noqa: BLE001 - defensive: any decode failure
            return None, _make_warning("source_decode_error", str(exc))

    if isinstance(source, (bytes, bytearray, memoryview)):
        raw = bytes(source)
        if len(raw) == 0:
            return None, _make_warning("source_empty", "empty bytes")
        try:
            with Image.open(io.BytesIO(raw)) as opened:
                opened.load()
                if opened.width < 1 or opened.height < 1:
                    return None, _make_warning(
                        "source_zero_dimension",
                        f"decoded size {opened.size} has zero dimension",
                    )
                return _composite_to_white(opened), None
        except (OSError, ValueError, RuntimeError, ImportError, SyntaxError, Image.DecompressionBombError) as exc:
            return None, _make_warning("source_decode_error", str(exc))
        except MemoryError:
            raise
        except Exception as exc:  # noqa: BLE001
            return None, _make_warning("source_decode_error", str(exc))

    if isinstance(source, Image.Image):
        try:
            if source.width < 1 or source.height < 1:
                return None, _make_warning(
                    "source_zero_dimension",
                    f"image size {source.size} has zero dimension",
                )
            return _composite_to_white(source), None
        except MemoryError:
            raise
        except Exception as exc:  # noqa: BLE001
            return None, _make_warning("source_decode_error", str(exc))

    return None, _make_warning(
        "source_unsupported_type",
        f"unsupported cover_source type: {type(source).__name__}",
    )


def _letterbox_fit(
    image: "Image.Image", target: Tuple[int, int]
) -> "Image.Image":
    """Scale ``image`` uniformly into ``target`` and center on opaque white.

    等比缩放 + 居中放置 + 不裁切；剩余区域填充不透明纯白 ``(255, 255, 255)``，
    返回 RGB 模式的目标尺寸图像。

    Args:
        image: Source Pillow image. ``_decode_source`` already converted to RGB
            with alpha composited to white, so the RGBA branch below is purely
            defensive against future link-up changes.
        target: ``(width, height)`` in pixels.

    Returns:
        A new ``Image.Image`` with mode ``"RGB"`` and size exactly ``target``.
    """

    target_w, target_h = target
    src_w, src_h = image.size

    if src_w < 1 or src_h < 1:
        return Image.new("RGB", target, (255, 255, 255))

    scale = min(target_w / src_w, target_h / src_h)
    new_w = max(1, int(round(src_w * scale)))
    new_h = max(1, int(round(src_h * scale)))

    scaled = image.resize((new_w, new_h), Image.Resampling.LANCZOS)

    canvas = Image.new("RGB", target, (255, 255, 255))
    offset = ((target_w - new_w) // 2, (target_h - new_h) // 2)

    if scaled.mode == "RGBA":
        # Defensive: _decode_source flattens alpha already. If a future caller
        # hands us RGBA we still composite onto white via paste's mask.
        canvas.paste(scaled, offset, mask=scaled.split()[-1])
    else:
        canvas.paste(scaled if scaled.mode == "RGB" else scaled.convert("RGB"), offset)

    return canvas


def _encode_png(image: "Image.Image") -> bytes:
    """PNG-encode ``image`` (mode ``RGB``) and verify the output round-trips.

    Raises:
        RuntimeError: If the encoded bytes fail ``Image.open(...).verify()``.
            ``CoverThumbnailBuilder.build`` catches this and downgrades the
            whole bundle to placeholder + ``cover_encode_error`` warning.
    """

    buffer = io.BytesIO()
    image.save(buffer, format="PNG", compress_level=3)
    payload = buffer.getvalue()

    try:
        Image.open(io.BytesIO(payload)).verify()
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001 - we re-raise as RuntimeError
        raise RuntimeError(f"PNG verify() failed: {exc}") from exc

    return payload


def _get_placeholder_png(width: int, height: int) -> bytes:
    """Return a cached opaque-white PNG of size ``(width, height)``.

    占位 PNG 是 RGB 模式纯白底，与 letterbox 算法剩余区域底色一致；进程生命周期内
    每个尺寸只编码一次。
    """

    key = (width, height)
    cached = _PLACEHOLDER_PNG_CACHE.get(key)
    if cached is not None:
        return cached

    canvas = Image.new("RGB", key, (255, 255, 255))
    payload = _encode_png(canvas)
    _PLACEHOLDER_PNG_CACHE[key] = payload
    return payload


def _build_placeholder_bundle(warning: Optional[dict]) -> CoverPngBundle:
    """Build a ``CoverPngBundle`` whose five fields all come from the cache."""

    return CoverPngBundle(
        thumbnail_3mf=_get_placeholder_png(
            COVER_THUMBNAIL_SPECS[0].width, COVER_THUMBNAIL_SPECS[0].height
        ),
        thumbnail_middle=_get_placeholder_png(
            COVER_THUMBNAIL_SPECS[1].width, COVER_THUMBNAIL_SPECS[1].height
        ),
        thumbnail_small=_get_placeholder_png(
            COVER_THUMBNAIL_SPECS[2].width, COVER_THUMBNAIL_SPECS[2].height
        ),
        plate_main=_get_placeholder_png(
            COVER_PLATE_SPECS[0].width, COVER_PLATE_SPECS[0].height
        ),
        plate_no_light=_get_placeholder_png(
            COVER_PLATE_SPECS[1].width, COVER_PLATE_SPECS[1].height
        ),
        is_placeholder=True,
        warning=warning,
    )


def _clone_cover_bundle(bundle: CoverPngBundle) -> CoverPngBundle:
    """Return a shallow-safe copy of a cached cover bundle."""

    return CoverPngBundle(
        thumbnail_3mf=bundle.thumbnail_3mf,
        thumbnail_middle=bundle.thumbnail_middle,
        thumbnail_small=bundle.thumbnail_small,
        plate_main=bundle.plate_main,
        plate_no_light=bundle.plate_no_light,
        is_placeholder=bundle.is_placeholder,
        warning=dict(bundle.warning) if bundle.warning is not None else None,
    )


def _cover_path_cache_key(
    source: _CoverSource,
) -> tuple[str, int, int] | None:
    """Return a stable cache key for unchanged filesystem cover sources."""

    if not isinstance(source, str):
        return None
    try:
        path_abs = os.path.abspath(source)
        stat = os.stat(path_abs)
    except (TypeError, OSError, ValueError):
        return None
    return (path_abs, int(stat.st_mtime_ns), int(stat.st_size))


@lru_cache(maxsize=_COVER_PATH_BUNDLE_CACHE_SIZE)
def _build_cover_path_bundle_cached(
    path_abs: str,
    _mtime_ns: int,
    _size_bytes: int,
) -> CoverPngBundle:
    """Build and cache cover PNG payloads for an unchanged image path."""

    return _build_cover_bundle_uncached(path_abs)


def clear_cover_thumbnail_cache() -> None:
    """Clear process-local cover thumbnail bundle caches."""

    _build_cover_path_bundle_cached.cache_clear()


def _build_cover_bundle_uncached(source: _CoverSource) -> CoverPngBundle:
    """Decode ``source`` and produce a full ``CoverPngBundle`` without caching."""

    image, decode_warning = _decode_source(source)
    if image is None:
        return _build_placeholder_bundle(decode_warning)

    try:
        by_size: dict[tuple[int, int], bytes] = {}

        def encoded(spec: CoverSpec) -> bytes:
            size = (spec.width, spec.height)
            if size not in by_size:
                by_size[size] = _encode_png(_letterbox_fit(image, size))
            return by_size[size]

        return CoverPngBundle(
            thumbnail_3mf=encoded(COVER_THUMBNAIL_SPECS[0]),
            thumbnail_middle=encoded(COVER_THUMBNAIL_SPECS[1]),
            thumbnail_small=encoded(COVER_THUMBNAIL_SPECS[2]),
            plate_main=encoded(COVER_PLATE_SPECS[0]),
            plate_no_light=encoded(COVER_PLATE_SPECS[1]),
            is_placeholder=False,
            warning=None,
        )
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001 - any encode failure → placeholder
        warning = {
            "error_type": _truncate("cover_encode_error", 256),
            "error_message": _truncate(str(exc), 2048),
            "fallback_action": "placeholder_written",
        }
        return _build_placeholder_bundle(warning)


# ---------------------------------------------------------------------------
# Public builder
# ---------------------------------------------------------------------------


def build_preview_cover_image(
    matched_rgb: object,
    mask_solid: object = None,
    *,
    max_edge: int = 1024,
) -> Optional[Image.Image]:
    """Build a bounded PIL cover image from Lumina's already-generated 2D preview arrays.

    从 Lumina 已生成的 2D 配色预览数组（``matched_rgb`` 与可选透明掩膜 ``mask_solid``）
    构造用于 3MF 封面的轻量化 PIL 图像，避免重复光栅化或落回未转换原图。
    """

    if matched_rgb is None:
        return None
    try:
        arr = np.asarray(matched_rgb)
    except Exception:
        return None
    if arr.ndim != 3 or arr.shape[0] < 1 or arr.shape[1] < 1 or arr.shape[2] not in (3, 4):
        return None
    if arr.dtype != np.uint8:
        arr = np.clip(np.rint(arr), 0, 255).astype(np.uint8)

    if arr.shape[2] == 4:
        img = Image.fromarray(np.ascontiguousarray(arr), mode="RGBA")
    else:
        rgba = None
        if mask_solid is not None:
            try:
                mask_arr = np.asarray(mask_solid)
                if mask_arr.ndim == 2 and mask_arr.shape == arr.shape[:2]:
                    alpha = np.where(mask_arr.astype(bool, copy=False), 255, 0).astype(np.uint8)
                    rgba = np.empty((arr.shape[0], arr.shape[1], 4), dtype=np.uint8)
                    rgba[:, :, :3] = arr
                    rgba[:, :, 3] = alpha
            except Exception:
                rgba = None
        if rgba is not None:
            img = Image.fromarray(rgba, mode="RGBA")
        else:
            img = Image.fromarray(np.ascontiguousarray(arr), mode="RGB")

    if max_edge > 0 and max(img.size) > max_edge:
        img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    return img


def resolve_export_cover_source(
    ctx: dict,
    *,
    piece_path: object = None,
) -> Union[str, bytes, Image.Image, None]:
    """Resolve the 3MF cover source, preferring Lumina's 2D color-matched preview.

    解析 3MF 封面图源：
    1. 拼图切片（``piece_path``）静默占位，返回 ``None``；
    2. 调用方显式传入且不同于原图路径的自定义 ``cover_source_path`` 保持优先；
    3. 优先直接复用管线中已生成的 2D 预览（``matched_rgb`` + ``mask_solid``）；
    4. 缺失时平滑回退到 ``cover_source_path`` 或 ``image_path``。
    """

    if piece_path:
        return None
    explicit_cover = ctx.get("cover_source_path")
    image_path = ctx.get("image_path")
    if explicit_cover and explicit_cover != image_path:
        return explicit_cover
    preview_cover = build_preview_cover_image(
        ctx.get("matched_rgb"),
        ctx.get("mask_solid"),
    )
    if preview_cover is not None:
        return preview_cover
    return explicit_cover or image_path


class CoverThumbnailBuilder:
    """Convert any cover source into a ``CoverPngBundle``.

    Pure-function builder — no mutable state across ``build()`` calls.
    单次 ``build()`` 内部仅调用一次 ``_decode_source`` + 一次 RGB 合成；之后对 5
    档目标尺寸独立执行 ``_letterbox_fit`` + ``_encode_png``，5 张 PNG 共享同一
    ``Image`` 对象（呼应 R8.4）。
    """

    def build(self, source: _CoverSource) -> CoverPngBundle:
        """Decode ``source`` and produce a full ``CoverPngBundle``.

        Args:
            source:
                ``None`` 表示无源（calibration / 色卡 / 单段 kit / recipe swatch
                等路径），返回全占位 bundle 且 ``warning is None``（静默占位）。
                ``str`` 视为文件路径。
                ``bytes`` 视为已编码图像字节流。
                ``PIL.Image.Image`` 视为已解码图像。
                其他类型映射到 ``source_unsupported_type``。

        Returns:
            CoverPngBundle: 任意解码 / 编码异常都被捕获并转换为
            ``is_placeholder=True`` 且 ``warning != None`` 的占位 bundle，
            异常不向上传播。
        """

        cache_key = _cover_path_cache_key(source)
        if cache_key is not None:
            return _clone_cover_bundle(_build_cover_path_bundle_cached(*cache_key))
        return _build_cover_bundle_uncached(source)
