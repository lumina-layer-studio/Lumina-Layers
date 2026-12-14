"""Thin, fail-closed adapter for the standalone native SVG geometry engine."""

from __future__ import annotations

from dataclasses import dataclass, field
import importlib
import hashlib
from functools import lru_cache
from mmap import ACCESS_READ, mmap
import os
from pathlib import Path
import re
import tempfile
import time
from types import ModuleType
from typing import Any
import xml.etree.ElementTree as ET
from xml.parsers import expat
from xml.sax.saxutils import escape as _xml_escape, quoteattr as _xml_quoteattr

import numpy as np
import shapely
from shapely import affinity as _shapely_affinity
from core.svg_coordinate_domain import SvgCoordinateDomain, _area_geometry

from core.errors import (
    NativeSvgInternalError,
    NativeSvgInvalidError,
)


NATIVE_RESULT_SCHEMA_VERSION = 4
_VISIBLE_OPACITY_THRESHOLD = 0.01
_SOURCE_KIND_FILL = 0
_SOURCE_KIND_STROKE = 1
_SOURCE_KIND_COMPOSITE = 3
_NON_RENDERING_AUTHORING_NAMESPACES = frozenset({
    "http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd",
    "http://www.inkscape.org/namespaces/inkscape",
    "http://ns.adobe.com/AdobeIllustrator/10.0/",
    "http://ns.adobe.com/Extensibility/1.0/",
    "http://ns.adobe.com/Variables/1.0/",
    "http://ns.adobe.com/SaveForWeb/1.0/",
    "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "http://creativecommons.org/ns#",
    "http://purl.org/dc/elements/1.1/",
})


_SVG_NS = "http://www.w3.org/2000/svg"
_XLINK_NS = "http://www.w3.org/1999/xlink"
_XML_NS = "http://www.w3.org/XML/1998/namespace"


class _DisallowedSvgXmlConstruct(Exception):
    """Raised when an SVG declares a DTD or XML entity."""


def _parse_svg_without_dtd(raw: bytes) -> ET.Element | None:
    """Parse SVG bytes while rejecting DOCTYPE/ENTITY at any offset or encoding."""
    def _reject(*_args: object) -> None:
        raise _DisallowedSvgXmlConstruct()

    checker = expat.ParserCreate()
    checker.StartDoctypeDeclHandler = _reject
    checker.EntityDeclHandler = _reject
    checker.UnparsedEntityDeclHandler = _reject
    checker.ExternalEntityRefHandler = _reject
    try:
        checker.Parse(raw, True)
        return ET.fromstring(raw)
    except (_DisallowedSvgXmlConstruct, expat.ExpatError, ET.ParseError):
        return None


def _serialize_svg_without_global_namespaces(root: ET.Element) -> bytes:
    """Serialize an SVG Element tree without mutating ElementTree._namespace_map."""
    prefixes: dict[str, str] = {_SVG_NS: "", _XLINK_NS: "xlink", _XML_NS: "xml"}
    attr_prefixes: dict[str, str] = {}
    used_namespaces: list[str] = []

    def _ensure_namespace(ns: str, *, is_attr: bool) -> str:
        if ns == _XML_NS:
            return "xml"
        if is_attr and ns == _SVG_NS:
            if ns not in attr_prefixes:
                attr_prefixes[ns] = f"ns{len(prefixes) + len(attr_prefixes)}"
            return attr_prefixes[ns]
        if ns not in prefixes:
            prefixes[ns] = f"ns{len(prefixes) + len(attr_prefixes)}"
        if ns not in used_namespaces:
            used_namespaces.append(ns)
        return prefixes[ns]

    def _qname(name: str, *, is_attr: bool) -> str:
        if not name.startswith("{"):
            return name
        ns, _, local = name[1:].partition("}")
        prefix = _ensure_namespace(ns, is_attr=is_attr)
        return f"{prefix}:{local}" if prefix else local

    for elem in root.iter():
        if isinstance(elem.tag, str) and elem.tag.startswith("{"):
            _ensure_namespace(elem.tag[1:].partition("}")[0], is_attr=False)
        for attr in elem.attrib:
            if attr.startswith("{"):
                _ensure_namespace(attr[1:].partition("}")[0], is_attr=True)

    parts: list[str] = ['<?xml version="1.0" encoding="utf-8"?>']

    def _emit(elem: ET.Element, is_root: bool = False) -> None:
        tag = _qname(elem.tag, is_attr=False)
        attrs: list[str] = []
        if is_root:
            for ns in used_namespaces:
                prefix = prefixes[ns]
                decl = "xmlns" if not prefix else f"xmlns:{prefix}"
                attrs.append(f"{decl}={_xml_quoteattr(ns)}")
            for ns, prefix in attr_prefixes.items():
                attrs.append(f"xmlns:{prefix}={_xml_quoteattr(ns)}")
        for key, value in elem.attrib.items():
            attrs.append(f"{_qname(key, is_attr=True)}={_xml_quoteattr(value)}")
        open_tag = f"<{tag} {' '.join(attrs)}" if attrs else f"<{tag}"
        if len(elem) == 0 and not elem.text:
            parts.append(f"{open_tag}/>")
        else:
            parts.append(f"{open_tag}>")
            if elem.text:
                parts.append(_xml_escape(elem.text))
            for child in elem:
                _emit(child)
            parts.append(f"</{tag}>")
        if elem.tail:
            parts.append(_xml_escape(elem.tail))

    _emit(root, is_root=True)
    return "".join(parts).encode("utf-8")


def _strip_non_rendering_authoring_elements(svg_path: str) -> bytes | None:
    """Return a copy of an SVG with known editor-only metadata elements removed.

    仅移除已知绘图软件的非渲染元信息命名空间节点（如 Inkscape ``sodipodi:namedview``、
    ``inkscape:path-effect`` 与 Illustrator ``i:pgf``），绝不修改原文件、不改动
    ``<!DOCTYPE>`` 或未知自定义命名空间，且不污染进程级全局命名空间表。
    """
    path = Path(svg_path)
    if not path.is_file():
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    root = _parse_svg_without_dtd(raw)
    if root is None:
        return None

    removed = 0

    def _prune(parent: ET.Element) -> None:
        nonlocal removed
        for child in list(parent):
            tag = child.tag
            if isinstance(tag, str) and tag.startswith("{"):
                namespace, _, _ = tag[1:].partition("}")
                if namespace in _NON_RENDERING_AUTHORING_NAMESPACES:
                    parent.remove(child)
                    removed += 1
                    continue
            _prune(child)

    _prune(root)
    if removed == 0:
        return None
    return _serialize_svg_without_global_namespaces(root)


@dataclass(frozen=True)
class NativeSvgFallback:
    """Request one whole-document execution of Lumina's legacy SVG path.

    请求 Lumina 对整份文档执行一次旧 SVG 链路。
    """

    reason_code: str
    native_version: str


@dataclass(frozen=True)
class NativeSvgPaintContributor:
    """One exact SVG paint contribution to a visible composite region.

    一个可见复合区域中来自 SVG paint op 的精确贡献。
    """

    native_draw_order: int
    native_source_index: int
    source_kind: str
    weight: float

    @property
    def native_paint_id(self) -> tuple[int, int]:
        """Return the stable source/draw identity for this paint operation.

        返回该 paint 操作稳定的 source/draw 身份。
        """

        return (self.native_source_index, self.native_draw_order)


@dataclass(frozen=True)
class NativeSvgUnprintableFragment:
    """One non-area SVG fragment excluded from polygon collections.

    一段因不具备二维面积而未进入 Polygon 集合的 SVG 片段。

    A composite-only diagnostic has no single paint owner and therefore uses
    ``native_paint_id=None``. 复合区域诊断没有单一 paint 归属，因此其
    ``native_paint_id`` 为 ``None``。
    """

    reason_code: str
    rgba: tuple[int, int, int, int]
    rgba_f64: tuple[float, float, float, float]
    source_kind: str
    native_draw_order: int
    native_source_index: int
    native_paint_id: tuple[int, int] | None
    subpath_index: int


@dataclass
class NativeSvgGeometry:
    """Lumina-compatible parse/clip payload built from immutable native arrays.

    从不可变原生数组构建、兼容 Lumina 的解析与裁剪结果。
    """

    shape_data: list[dict[str, Any]]
    clipped_shapes: list[dict[str, Any]]
    silhouette: Any
    scale_factor: float
    bbox: tuple[float, float, float, float]
    stage_timings: dict[str, Any]
    native_version: str
    native_schema_version: int
    unprintable_fragments: tuple[NativeSvgUnprintableFragment, ...] = field(
        default_factory=tuple
    )
    geometry_backend: str = field(default="native", init=False)
    image_vectorizer_bounds: Any | None = None
    svg_coordinate_domain: SvgCoordinateDomain | None = None

    def __setstate__(self, state: dict) -> None:
        """Restore the explicit native working grid after serialization.

        序列化往返后恢复显式原生计算格距。
        """
        self.__dict__.update(state)
        domain = state.get("svg_coordinate_domain")
        if isinstance(domain, SvgCoordinateDomain):
            self.shape_data = domain.restore_records(self.shape_data, "poly")
            self.clipped_shapes = domain.restore_records(self.clipped_shapes)
            self.silhouette = domain.restore_precision(self.silhouette)


def _load_native_module() -> ModuleType:
    return importlib.import_module("lumina_svg_core")


_RASTER_PAINT_TAG = re.compile(rb"<(?:[\w.-]+:)?(?:linearGradient|radialGradient|pattern|filter|mask)\b")
_RASTER_PAINT_HINT = re.compile(
    _RASTER_PAINT_TAG.pattern
    + rb"|url\s*\(|(?<![\w-])(?:filter|mix-blend-mode|isolation|stop-opacity)\s*[:=]",
    re.I,
)
_RASTER_PAINT_REASONS = frozenset({
    "unsupported_paint_server", "unsupported_partial_alpha",
    "unsupported_filter", "unsupported_mask", "unsupported_blend_mode",
})


def svg_vector_requires_raster_compositing(image_path: object, modeling_mode: object) -> bool:
    """Route paint effects the native recorder cannot composite through the SVG rasterizer."""
    if getattr(modeling_mode, "value", modeling_mode) != "vector":
        return False
    if not isinstance(image_path, (str, Path)) or Path(image_path).suffix.lower() != ".svg":
        return False
    decoded_utf8: bytes | None = None
    try:
        # Avoid recording the typical solid-color document twice, including large exports.
        with open(image_path, "rb") as stream, mmap(stream.fileno(), 0, access=ACCESS_READ) as source:
            if source[:2] in (b"\xff\xfe", b"\xfe\xff"):
                decoded_utf8 = bytes(source).decode("utf-16", errors="ignore").encode("utf-8")
                scan_target: bytes | mmap = decoded_utf8
            else:
                scan_target = source
            if not _RASTER_PAINT_HINT.search(scan_target):
                return False
            has_effect_element = bool(_RASTER_PAINT_TAG.search(scan_target))
    except (OSError, ValueError):
        return False

    try:
        module = _load_native_module()
    except (ImportError, OSError):
        return has_effect_element
    recorded = module.record_paint_commands(str(image_path))
    if decoded_utf8 is not None and recorded.status == "unsupported" and recorded.reason_code not in _RASTER_PAINT_REASONS and not has_effect_element:
        recorded = module.record_paint_commands_svg(decoded_utf8.decode("utf-8"))
    if recorded.status == "unsupported" and recorded.reason_code == "unsupported_namespace":
        sanitized = _strip_non_rendering_authoring_elements(str(image_path))
        if sanitized is not None:
            recorded = module.record_paint_commands_svg(sanitized.decode("utf-8"))
    # Some effect elements (for example filter primitives) have a generic
    # unsupported reason. The effect element still needs the raster renderer.
    return recorded.status == "unsupported" and (
        has_effect_element or recorded.reason_code in _RASTER_PAINT_REASONS
    )


def native_runtime_identity() -> tuple[str, str, int]:
    """Return the cache identity for the available native runtime.

    返回当前可用原生运行时的缓存身份；不可用时返回稳定的 legacy 身份。

    Returns:
        ``("native", version, schema)`` when import succeeds, otherwise a
        stable dependency-unavailable tuple used only to isolate cache keys.
        导入成功时返回原生版本身份，否则返回稳定的依赖缺失身份。
    """

    try:
        module = _load_native_module()
    except (ImportError, OSError):
        return ("legacy", "native_dependency_unavailable", 0)
    try:
        runtime_schema = int(getattr(module, "RESULT_SCHEMA_VERSION"))
    except (AttributeError, TypeError, ValueError, OverflowError):
        runtime_schema = 0
    return (
        "native",
        str(getattr(module, "__version__", "unknown")),
        runtime_schema,
    )


@lru_cache(maxsize=8)
def _extension_digest(path: str, size: int, modified_ns: int) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@lru_cache(maxsize=8)
def _loaded_extension_digest(extension: ModuleType) -> str:
    path = Path(extension.__file__).resolve()
    stat = path.stat()
    return _extension_digest(str(path), stat.st_size, stat.st_mtime_ns)


def native_build_identity() -> str:
    """Identify the loaded native binary, independently of package version.

    根据实际加载扩展的内容识别构建，避免相同版本号污染几何缓存。
    """
    try:
        module = _load_native_module()
    except (ImportError, OSError):
        return "native_dependency_unavailable"
    extension = getattr(module, "_lumina_svg_core", None)
    filename = getattr(extension, "__file__", None)
    if not filename:
        return "unidentified_native_build"
    if isinstance(extension, ModuleType):
        return _loaded_extension_digest(extension)
    path = Path(filename).resolve()
    stat = path.stat()
    return _extension_digest(str(path), stat.st_size, stat.st_mtime_ns)


def _native_array(
    value: Any,
    *,
    dtype: np.dtype[Any],
    ndim: int,
    reason_code: str,
) -> np.ndarray:
    """Validate one immutable C-contiguous native ABI array.

    验证一个只读、C 连续的原生 ABI 数组。
    """

    if (
        not isinstance(value, np.ndarray)
        or value.dtype != dtype
        or value.ndim != ndim
        or not value.flags.c_contiguous
        or value.flags.writeable
    ):
        raise NativeSvgInternalError(
            "The native SVG result returned an incompatible NumPy array.",
            reason_code=reason_code,
        )
    return value


def _collection_geometries(collection: Any, grid_to_source_unit: float):
    integer_coordinates = _native_array(
        collection.coordinates,
        dtype=np.dtype(np.int64),
        ndim=2,
        reason_code="invalid_coordinate_schema",
    )
    if integer_coordinates.shape[1:] != (2,):
        raise NativeSvgInternalError(
            "The native SVG result returned an invalid coordinate array.",
            reason_code="invalid_coordinate_schema",
        )
    if np.any(integer_coordinates < -(2**53)) or np.any(integer_coordinates > 2**53):
        raise NativeSvgInternalError(
            "Native SVG coordinates cannot be represented exactly by the working domain.",
            reason_code="inexact_coordinate_range",
        )
    coordinates = np.multiply(
        integer_coordinates,
        grid_to_source_unit,
        dtype=np.float64,
    )
    offsets = (
        _native_array(
            collection.ring_offsets,
            dtype=np.dtype(np.uint64),
            ndim=1,
            reason_code="invalid_offset_schema",
        ),
        _native_array(
            collection.polygon_offsets,
            dtype=np.dtype(np.uint64),
            ndim=1,
            reason_code="invalid_offset_schema",
        ),
        _native_array(
            collection.geometry_offsets,
            dtype=np.dtype(np.uint64),
            ndim=1,
            reason_code="invalid_offset_schema",
        ),
    )
    expected_endpoints = (
        len(coordinates),
        max(0, len(offsets[0]) - 1),
        max(0, len(offsets[1]) - 1),
    )
    for offset, expected_endpoint in zip(
        offsets, expected_endpoints, strict=True
    ):
        if (
            offset.ndim != 1
            or len(offset) == 0
            or int(offset[0]) != 0
            or int(offset[-1]) != expected_endpoint
            or np.any(offset[1:] < offset[:-1])
        ):
            raise NativeSvgInternalError(
                "The native SVG result returned invalid ragged offsets.",
                reason_code="invalid_offset_schema",
            )
    ring_count = len(offsets[0]) - 1
    geometry_count = len(offsets[2]) - 1
    if int(collection.geometry_count) != geometry_count:
        raise NativeSvgInternalError(
            "The native SVG result returned an inconsistent geometry count.",
            reason_code="invalid_offset_schema",
        )
    hole_parent = _native_array(
        collection.hole_parent,
        dtype=np.dtype(np.int64),
        ndim=1,
        reason_code="invalid_hole_schema",
    )
    if hole_parent.shape != (ring_count,):
        raise NativeSvgInternalError(
            "The native SVG result returned invalid hole metadata.",
            reason_code="invalid_hole_schema",
        )
    ring_starts = offsets[0][:-1]
    ring_ends = offsets[0][1:]
    ring_starts_index = ring_starts.astype(np.intp, copy=False)
    ring_ends_index = ring_ends.astype(np.intp, copy=False)
    if ring_count and (
        np.any(ring_ends - ring_starts < 4)
        or not np.array_equal(
            integer_coordinates[ring_starts_index],
            integer_coordinates[ring_ends_index - 1],
        )
    ):
        raise NativeSvgInternalError(
            "The native SVG result returned an invalid closed ring.",
            reason_code="invalid_ring_schema",
        )
    if ring_count and np.any(
        (hole_parent < -1)
        | (hole_parent >= np.arange(ring_count, dtype=np.int64))
    ):
        raise NativeSvgInternalError(
            "The native SVG result returned invalid hole metadata.",
            reason_code="invalid_hole_schema",
        )
    polygon_starts = offsets[1][:-1]
    polygon_ends = offsets[1][1:]
    if len(polygon_starts):
        if np.any(polygon_starts >= polygon_ends):
            raise NativeSvgInternalError(
                "The native SVG result returned invalid component hierarchy.",
                reason_code="invalid_hole_schema",
            )
        expected_parents = np.repeat(
            polygon_starts.astype(np.int64, copy=False),
            (polygon_ends - polygon_starts).astype(np.intp, copy=False),
        )
        expected_parents[polygon_starts.astype(np.intp, copy=False)] = -1
        if not np.array_equal(hole_parent, expected_parents):
            raise NativeSvgInternalError(
                "The native SVG result returned invalid component hierarchy.",
                reason_code="invalid_hole_schema",
            )
    return shapely.from_ragged_array(
        shapely.GeometryType.MULTIPOLYGON,
        coordinates,
        offsets,
    )


@dataclass(frozen=True)
class _CollectionPaintMetadata:
    rgba: np.ndarray
    rgba_f64: np.ndarray
    draw_indices: np.ndarray
    source_indices: np.ndarray
    source_kinds: np.ndarray
    contributor_offsets: np.ndarray
    contributor_draw_indices: np.ndarray
    contributor_source_indices: np.ndarray
    contributor_source_kinds: np.ndarray
    contributor_weights: np.ndarray


def _collection_paint_metadata(
    collection: Any,
    *,
    allow_composite: bool,
) -> _CollectionPaintMetadata:
    """Validate and return the native per-paint metadata arrays.

    验证并返回原生结果中逐 paint 的元数据数组。
    """

    rgba = _native_array(
        collection.rgba,
        dtype=np.dtype(np.uint8),
        ndim=2,
        reason_code="invalid_material_schema",
    )
    rgba_f64 = _native_array(
        collection.rgba_f64,
        dtype=np.dtype(np.float64),
        ndim=2,
        reason_code="invalid_material_schema",
    )
    draw_indices = _native_array(
        collection.draw_indices,
        dtype=np.dtype(np.int32),
        ndim=1,
        reason_code="invalid_draw_schema",
    )
    source_indices = _native_array(
        collection.source_indices,
        dtype=np.dtype(np.int32),
        ndim=1,
        reason_code="invalid_draw_schema",
    )
    source_kinds = _native_array(
        collection.source_kinds,
        dtype=np.dtype(np.int32),
        ndim=1,
        reason_code="invalid_source_schema",
    )
    contributor_offsets = _native_array(
        collection.contributor_offsets,
        dtype=np.dtype(np.uint64),
        ndim=1,
        reason_code="invalid_provenance_schema",
    )
    contributor_draw_indices = _native_array(
        collection.contributor_draw_indices,
        dtype=np.dtype(np.int32),
        ndim=1,
        reason_code="invalid_provenance_schema",
    )
    contributor_source_indices = _native_array(
        collection.contributor_source_indices,
        dtype=np.dtype(np.int32),
        ndim=1,
        reason_code="invalid_provenance_schema",
    )
    contributor_source_kinds = _native_array(
        collection.contributor_source_kinds,
        dtype=np.dtype(np.int32),
        ndim=1,
        reason_code="invalid_provenance_schema",
    )
    contributor_weights = _native_array(
        collection.contributor_weights,
        dtype=np.dtype(np.float64),
        ndim=1,
        reason_code="invalid_provenance_schema",
    )
    geometry_count = int(collection.geometry_count)
    geometry_shape = (geometry_count,)
    if (
        rgba.ndim != 2
        or rgba.shape != (geometry_count, 4)
        or rgba_f64.shape != (geometry_count, 4)
        or not np.all(np.isfinite(rgba_f64))
        or np.any((rgba_f64 < 0.0) | (rgba_f64 > 1.0))
    ):
        raise NativeSvgInternalError(
            "The native SVG result returned invalid material metadata.",
            reason_code="invalid_material_schema",
        )
    if (
        draw_indices.shape != geometry_shape
        or source_indices.shape != geometry_shape
    ):
        raise NativeSvgInternalError(
            "The native SVG result returned invalid draw-order metadata.",
            reason_code="invalid_draw_schema",
        )
    allowed_source_kind = (
        (source_kinds == _SOURCE_KIND_FILL)
        | (source_kinds == _SOURCE_KIND_STROKE)
    )
    if allow_composite:
        allowed_source_kind |= source_kinds == _SOURCE_KIND_COMPOSITE
    if source_kinds.shape != geometry_shape or np.any(~allowed_source_kind):
        raise NativeSvgInternalError(
            "The native SVG result returned invalid source metadata.",
            reason_code="invalid_source_schema",
        )
    expected_rgba = np.floor(rgba_f64 * 255.0 + 0.5).astype(np.uint8)
    if not np.array_equal(rgba, expected_rgba):
        raise NativeSvgInternalError(
            "The native SVG result returned inconsistent color metadata.",
            reason_code="invalid_material_schema",
        )

    contributor_count = len(contributor_draw_indices)
    if (
        contributor_offsets.shape != (geometry_count + 1,)
        or len(contributor_offsets) == 0
        or int(contributor_offsets[0]) != 0
        or int(contributor_offsets[-1]) != contributor_count
        or np.any(contributor_offsets[1:] <= contributor_offsets[:-1])
        or contributor_source_indices.shape != (contributor_count,)
        or contributor_source_kinds.shape != (contributor_count,)
        or contributor_weights.shape != (contributor_count,)
        or np.any(contributor_draw_indices < 0)
        or np.any(contributor_source_indices < 0)
        or np.any(
            (contributor_source_kinds != _SOURCE_KIND_FILL)
            & (contributor_source_kinds != _SOURCE_KIND_STROKE)
        )
        or not np.all(np.isfinite(contributor_weights))
        or np.any((contributor_weights <= 0.0) | (contributor_weights > 1.0))
    ):
        raise NativeSvgInternalError(
            "The native SVG result returned invalid paint provenance.",
            reason_code="invalid_provenance_schema",
        )
    for geometry_index in range(geometry_count):
        start = int(contributor_offsets[geometry_index])
        end = int(contributor_offsets[geometry_index + 1])
        kind = int(source_kinds[geometry_index])
        draw_index = int(draw_indices[geometry_index])
        source_index = int(source_indices[geometry_index])
        contributor_draws = contributor_draw_indices[start:end]
        if len(contributor_draws) > 1 and np.any(
            contributor_draws[1:] <= contributor_draws[:-1]
        ):
            raise NativeSvgInternalError(
                "The native SVG result returned unordered paint provenance.",
                reason_code="invalid_provenance_schema",
            )
        if kind == _SOURCE_KIND_COMPOSITE:
            identity_is_valid = (
                allow_composite
                and draw_index == -1
                and source_index == -1
                and end - start >= 2
            )
        else:
            identity_is_valid = (
                end - start == 1
                and draw_index == int(contributor_draw_indices[start])
                and source_index == int(contributor_source_indices[start])
                and kind == int(contributor_source_kinds[start])
            )
        weight_sum = float(np.sum(contributor_weights[start:end]))
        weight_tolerance = 1e-12 * max(1, end - start)
        if not identity_is_valid or not np.isclose(
            weight_sum,
            float(rgba_f64[geometry_index, 3]),
            rtol=0.0,
            atol=weight_tolerance,
        ):
            raise NativeSvgInternalError(
                "The native SVG result returned inconsistent paint provenance.",
                reason_code="invalid_provenance_schema",
            )
    return _CollectionPaintMetadata(
        rgba=rgba,
        rgba_f64=rgba_f64,
        draw_indices=draw_indices,
        source_indices=source_indices,
        source_kinds=source_kinds,
        contributor_offsets=contributor_offsets,
        contributor_draw_indices=contributor_draw_indices,
        contributor_source_indices=contributor_source_indices,
        contributor_source_kinds=contributor_source_kinds,
        contributor_weights=contributor_weights,
    )


def _paint_metadata_at(
    metadata: _CollectionPaintMetadata,
    geometry_index: int,
) -> dict[str, Any]:
    """Return one stable exact-paint identity record.

    返回一条稳定、精确的 paint 身份记录。
    """

    rgba = tuple(int(value) for value in metadata.rgba[geometry_index])
    rgba_f64 = tuple(
        float(value) for value in metadata.rgba_f64[geometry_index]
    )
    native_paint_index = int(metadata.draw_indices[geometry_index])
    native_source_index = int(metadata.source_indices[geometry_index])
    source_kind_index = int(metadata.source_kinds[geometry_index])
    contributor_start = int(metadata.contributor_offsets[geometry_index])
    contributor_end = int(metadata.contributor_offsets[geometry_index + 1])
    contributors = tuple(
        NativeSvgPaintContributor(
            native_draw_order=int(metadata.contributor_draw_indices[index]),
            native_source_index=int(
                metadata.contributor_source_indices[index]
            ),
            source_kind=(
                "stroke_only"
                if int(metadata.contributor_source_kinds[index])
                == _SOURCE_KIND_STROKE
                else "fill"
            ),
            weight=float(metadata.contributor_weights[index]),
        )
        for index in range(contributor_start, contributor_end)
    )
    source_kind = (
        "composite"
        if source_kind_index == _SOURCE_KIND_COMPOSITE
        else (
            "stroke_only"
            if source_kind_index == _SOURCE_KIND_STROKE
            else "fill"
        )
    )
    return {
        "color": rgba[:3],
        "rgba": rgba,
        "rgba_f64": rgba_f64,
        "source_kind": source_kind,
        "native_draw_order": native_paint_index,
        "native_paint_index": native_paint_index,
        "native_source_index": native_source_index,
        "native_paint_id": (
            None
            if source_kind_index == _SOURCE_KIND_COMPOSITE
            else (native_source_index, native_paint_index)
        ),
        "native_paint_contributors": contributors,
    }


def _validate_visible_provenance(
    raw: _CollectionPaintMetadata,
    visible: _CollectionPaintMetadata,
) -> None:
    """Confirm visible contributions exactly reference raw SVG paints.

    确认可见复合区域精确引用原始 SVG paint，并重建其预乘 RGB。
    """

    if len(visible.draw_indices) == 0:
        return
    if len(raw.draw_indices) == 0 or np.any(
        raw.draw_indices[1:] <= raw.draw_indices[:-1]
    ):
        raise NativeSvgInternalError(
            "The native SVG result returned inconsistent paint provenance.",
            reason_code="invalid_provenance_schema",
        )

    positions = np.searchsorted(
        raw.draw_indices, visible.contributor_draw_indices
    )
    if np.any(positions >= len(raw.draw_indices)):
        raise NativeSvgInternalError(
            "The native SVG result referenced a missing source paint.",
            reason_code="invalid_provenance_schema",
        )
    if (
        not np.array_equal(
            raw.draw_indices[positions],
            visible.contributor_draw_indices,
        )
        or not np.array_equal(
            raw.source_indices[positions],
            visible.contributor_source_indices,
        )
        or not np.array_equal(
            raw.source_kinds[positions],
            visible.contributor_source_kinds,
        )
    ):
        raise NativeSvgInternalError(
            "The native SVG result referenced a mismatched source paint.",
            reason_code="invalid_provenance_schema",
        )

    weighted_rgb = (
        raw.rgba_f64[positions, :3]
        * visible.contributor_weights[:, np.newaxis]
    )
    geometry_starts = visible.contributor_offsets[:-1].astype(
        np.intp, copy=False
    )
    reconstructed_rgb = np.add.reduceat(weighted_rgb, geometry_starts, axis=0)
    expected_rgb = (
        visible.rgba_f64[:, :3] * visible.rgba_f64[:, 3, np.newaxis]
    )
    contributor_counts = np.diff(visible.contributor_offsets).astype(
        np.float64, copy=False
    )
    tolerance = 1e-12 * np.maximum(1.0, contributor_counts)
    if not np.all(
        np.isclose(
            reconstructed_rgb,
            expected_rgb,
            rtol=0.0,
            atol=tolerance[:, np.newaxis],
        )
    ):
        raise NativeSvgInternalError(
            "The native SVG result returned inconsistent composite color.",
            reason_code="invalid_provenance_schema",
        )


def _unprintable_fragments(
    collection: Any,
) -> tuple[NativeSvgUnprintableFragment, ...]:
    """Validate and convert non-area fragment diagnostics.

    验证并转换不具备二维面积的片段诊断。
    """

    count = int(collection.count)
    if count < 0:
        raise NativeSvgInternalError(
            "The native SVG result returned an invalid fragment count.",
            reason_code="invalid_fragment_schema",
        )
    reason_codes = tuple(str(value) for value in collection.reason_codes)
    reason_ids = _native_array(
        collection.reason_ids,
        dtype=np.dtype(np.int32),
        ndim=1,
        reason_code="invalid_fragment_schema",
    )
    rgba = _native_array(
        collection.rgba,
        dtype=np.dtype(np.uint8),
        ndim=2,
        reason_code="invalid_fragment_schema",
    )
    rgba_f64 = _native_array(
        collection.rgba_f64,
        dtype=np.dtype(np.float64),
        ndim=2,
        reason_code="invalid_fragment_schema",
    )
    draw_indices = _native_array(
        collection.draw_indices,
        dtype=np.dtype(np.int32),
        ndim=1,
        reason_code="invalid_fragment_schema",
    )
    source_indices = _native_array(
        collection.source_indices,
        dtype=np.dtype(np.int32),
        ndim=1,
        reason_code="invalid_fragment_schema",
    )
    source_kinds = _native_array(
        collection.source_kinds,
        dtype=np.dtype(np.int32),
        ndim=1,
        reason_code="invalid_fragment_schema",
    )
    subpath_indices = _native_array(
        collection.subpath_indices,
        dtype=np.dtype(np.int32),
        ndim=1,
        reason_code="invalid_fragment_schema",
    )
    if (
        len(reason_codes) != count
        or reason_ids.shape != (count,)
        or rgba.shape != (count, 4)
        or rgba_f64.shape != (count, 4)
        or not np.all(np.isfinite(rgba_f64))
        or np.any((rgba_f64 < 0.0) | (rgba_f64 > 1.0))
        or draw_indices.shape != (count,)
        or source_indices.shape != (count,)
        or source_kinds.shape != (count,)
        or subpath_indices.shape != (count,)
        or np.any(
            (source_kinds != _SOURCE_KIND_FILL)
            & (source_kinds != _SOURCE_KIND_STROKE)
            & (source_kinds != _SOURCE_KIND_COMPOSITE)
        )
    ):
        raise NativeSvgInternalError(
            "The native SVG result returned invalid fragment metadata.",
            reason_code="invalid_fragment_schema",
        )
    allowed_reasons = {
        "empty_path",
        "point_only",
        "line_only",
        "area_collapse",
        "fill_rule_cancelled",
        "clipped_out",
        "stroke_collapse",
    }
    if any(reason not in allowed_reasons for reason in reason_codes):
        raise NativeSvgInternalError(
            "The native SVG result returned an unknown fragment reason.",
            reason_code="invalid_fragment_schema",
        )
    expected_rgba = np.floor(rgba_f64 * 255.0 + 0.5).astype(np.uint8)
    if not np.array_equal(rgba, expected_rgba):
        raise NativeSvgInternalError(
            "The native SVG result returned inconsistent fragment colors.",
            reason_code="invalid_fragment_schema",
        )

    fragments: list[NativeSvgUnprintableFragment] = []
    for index, reason_code in enumerate(reason_codes):
        exact_rgba = tuple(int(value) for value in rgba[index])
        exact_rgba_f64 = tuple(float(value) for value in rgba_f64[index])
        draw_index = int(draw_indices[index])
        source_index = int(source_indices[index])
        source_kind_index = int(source_kinds[index])
        is_composite = source_kind_index == _SOURCE_KIND_COMPOSITE
        fragments.append(
            NativeSvgUnprintableFragment(
                reason_code=reason_code,
                rgba=exact_rgba,
                rgba_f64=exact_rgba_f64,
                source_kind=(
                    "composite"
                    if is_composite
                    else (
                        "stroke_only"
                        if source_kind_index == _SOURCE_KIND_STROKE
                        else "fill"
                    )
                ),
                native_draw_order=draw_index,
                native_source_index=source_index,
                native_paint_id=(
                    None
                    if is_composite
                    else (source_index, draw_index)
                ),
                subpath_index=int(subpath_indices[index]),
            )
        )
    return tuple(fragments)


def _shape_data(
    metadata: _CollectionPaintMetadata,
    geometries: np.ndarray,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for geometry_index, geometry in enumerate(geometries):
        if geometry is None or geometry.is_empty:
            continue
        item = _paint_metadata_at(metadata, geometry_index)
        item.update(
            {
                "poly": geometry,
                "geometry_normalized": True,
            }
        )
        items.append(item)
    return items


def _visible_shapes(
    metadata: _CollectionPaintMetadata,
    geometries: np.ndarray,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for geometry_index, geometry in enumerate(geometries):
        if geometry is None or geometry.is_empty:
            continue
        components = (
            geometry.geoms
            if geometry.geom_type == "MultiPolygon"
            else (geometry,)
        )
        paint_metadata = _paint_metadata_at(metadata, geometry_index)
        for component_index, component in enumerate(components):
            if component.is_empty:
                continue
            item = dict(paint_metadata)
            item.update(
                {
                    "geometry": component,
                    "draw_order": len(items),
                    "native_component_index": component_index,
                    "geometry_normalized": True,
                }
            )
            items.append(item)
    return items


def _translate_on_grid(
    geometry: Any,
    dx_work: float,
    dy_work: float,
    grid_size: float,
) -> Any:
    if dx_work == 0.0 and dy_work == 0.0:
        return geometry
    shifted = _shapely_affinity.translate(geometry, xoff=-dx_work, yoff=-dy_work)
    return shapely.set_precision(shifted, grid_size, mode="pointwise")


def _filter_near_transparent_native_geometry(
    *,
    shape_data: list[dict[str, Any]],
    clipped_shapes: list[dict[str, Any]],
    silhouette: Any,
    svg_domain: SvgCoordinateDomain,
    target_width_mm: float,
    raw_visible_geometry_count: int,
    visible_rgba_f64: np.ndarray,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Any, SvgCoordinateDomain, int]:
    """Drop < 0.01 effective-opacity native regions and rebuild silhouette/bounds."""
    if visible_rgba_f64.size == 0 or not np.any(
        visible_rgba_f64[:, 3] < _VISIBLE_OPACITY_THRESHOLD
    ):
        return (
            shape_data,
            clipped_shapes,
            silhouette,
            svg_domain,
            raw_visible_geometry_count,
        )

    kept_visible_paint_count = int(
        np.count_nonzero(visible_rgba_f64[:, 3] >= _VISIBLE_OPACITY_THRESHOLD)
    )
    kept_clipped: list[dict[str, Any]] = []
    for item in clipped_shapes:
        rgba_f64 = item.get("rgba_f64")
        alpha = float(rgba_f64[3]) if rgba_f64 is not None else 1.0
        if alpha < _VISIBLE_OPACITY_THRESHOLD:
            continue
        updated = dict(item)
        updated["draw_order"] = len(kept_clipped)
        kept_clipped.append(updated)

    if not kept_clipped:
        _invalid_result("empty_geometry")

    referenced_draws = {
        contributor.native_draw_order
        for item in kept_clipped
        for contributor in (item.get("native_paint_contributors") or ())
    }
    kept_raw: list[dict[str, Any]] = []
    for item in shape_data:
        rgba_f64 = item.get("rgba_f64")
        alpha = float(rgba_f64[3]) if rgba_f64 is not None else 1.0
        if (
            alpha < _VISIBLE_OPACITY_THRESHOLD
            and item.get("native_draw_order") not in referenced_draws
        ):
            continue
        kept_raw.append(dict(item))
    if not kept_raw:
        _invalid_result("empty_geometry")

    grid_size = svg_domain.grid_size
    rebuilt_silhouette = _area_geometry(
        shapely.union_all(
            [item["geometry"] for item in kept_clipped],
            grid_size=grid_size,
        )
    )
    rebuilt_silhouette = shapely.set_precision(
        rebuilt_silhouette, grid_size, mode="pointwise"
    )
    if rebuilt_silhouette is None or rebuilt_silhouette.is_empty:
        _invalid_result("empty_geometry")

    factor = svg_domain.source_units_per_unit
    sil_x0, sil_y0, sil_x1, sil_y1 = rebuilt_silhouette.bounds
    kx0, ky0, kx1, ky1 = (
        sil_x0 * factor,
        sil_y0 * factor,
        sil_x1 * factor,
        sil_y1 * factor,
    )
    source_viewport = svg_domain.source_viewport_bounds
    has_viewport = (
        source_viewport is not None
        and len(source_viewport) == 4
        and all(np.isfinite(source_viewport))
        and source_viewport[2] > 0.0
        and source_viewport[3] > 0.0
    )
    if has_viewport and source_viewport is not None:
        vx0, vy0, vw, vh = source_viewport
        new_gx0 = min(kx0, vx0)
        new_gy0 = min(ky0, vy0)
        new_gx1 = max(kx1, vx0 + vw)
        new_gy1 = max(ky1, vy0 + vh)
    else:
        new_gx0, new_gy0, new_gx1, new_gy1 = kx0, ky0, kx1, ky1

    new_w = new_gx1 - new_gx0
    new_h = new_gy1 - new_gy0
    if not np.isfinite(new_w) or not np.isfinite(new_h) or new_w <= 0.0 or new_h <= 0.0:
        _invalid_result("empty_geometry")

    src_x0, src_y0, src_w, src_h = svg_domain.source_bbox
    tol = 1e-9 * max(1.0, src_w, src_h)
    bounds_changed = (
        abs(new_gx0) > tol
        or abs(new_gy0) > tol
        or abs(new_w - src_w) > tol
        or abs(new_h - src_h) > tol
    )
    if not bounds_changed:
        return (
            kept_raw,
            kept_clipped,
            rebuilt_silhouette,
            svg_domain,
            kept_visible_paint_count,
        )

    dx_work = round((new_gx0 / factor) / grid_size) * grid_size
    dy_work = round((new_gy0 / factor) / grid_size) * grid_size
    if dx_work != 0.0 or dy_work != 0.0:
        for item in kept_raw:
            item["poly"] = _translate_on_grid(item["poly"], dx_work, dy_work, grid_size)
        for item in kept_clipped:
            item["geometry"] = _translate_on_grid(
                item["geometry"], dx_work, dy_work, grid_size
            )
        rebuilt_silhouette = _translate_on_grid(
            rebuilt_silhouette, dx_work, dy_work, grid_size
        )

    dx_source = dx_work * factor
    dy_source = dy_work * factor
    new_source_bbox = (src_x0 + dx_source, src_y0 + dy_source, new_w, new_h)
    new_source_scale = float(target_width_mm) / new_w
    new_source_viewport = (
        (
            source_viewport[0] - dx_source,
            source_viewport[1] - dy_source,
            source_viewport[2],
            source_viewport[3],
        )
        if has_viewport and source_viewport is not None
        else None
    )
    updated_domain = SvgCoordinateDomain(
        svg_domain.source_grid_size,
        new_source_scale,
        new_source_bbox,
        source_viewport_bounds=new_source_viewport,
    )
    return (
        kept_raw,
        kept_clipped,
        rebuilt_silhouette,
        updated_domain,
        kept_visible_paint_count,
    )


def _invalid_result(reason_code: str) -> None:
    if reason_code == "empty_geometry":
        # Preserve VectorProcessor's established public error contract even
        # when the native fill-only policy removes every recorded stroke.
        raise ValueError("No valid shapes found in SVG")
    if reason_code == "invalid_svg":
        raise ValueError("Invalid SVG document.")
    if reason_code in {"invalid_physical_parameters", "numeric_range_error"}:
        detail = (
            "Native SVG geometry exceeds the supported numeric range."
            if reason_code == "numeric_range_error"
            else "Native SVG physical parameters must be positive and finite."
        )
        raise NativeSvgInvalidError(detail, reason_code=reason_code)
    raise NativeSvgInternalError(
        f"The native SVG engine failed ({reason_code or 'unknown_error'}).",
        reason_code=reason_code or "unknown_error",
    )


def analyze_native_svg(
    svg_path: str,
    target_width_mm: float,
    tolerance_mm: float,
    *,
    expand_stroke_to_fill: bool = False,
    max_coordinates: int | None = None,
) -> NativeSvgGeometry | NativeSvgFallback:
    """Analyze one SVG with the native engine or request whole-file fallback.

    使用原生引擎分析一份 SVG；遇到不支持的明确语义时，请求整份文档回退。

    Args:
        svg_path: SVG filesystem path. SVG 文件系统路径。
        target_width_mm: Requested physical model width. 目标模型物理宽度。
        tolerance_mm: One total physical error budget. 统一物理误差预算。
        expand_stroke_to_fill: Preserve Lumina's existing stroke policy. If
            false, stroke paint operations are ignored just as in the legacy
            fill-only path; if true, unsupported stroke semantics fail closed.
            是否沿用 Lumina 的描边展开策略；关闭时与旧填充链一致忽略描边，
            开启时遇到不支持的描边语义会整份文档回退。

    Returns:
        Native-compatible geometry on success, or a whole-document fallback
        request for explicitly unsupported semantics. 成功时返回原生几何，
        明确不支持时返回整份文档回退请求。

    Raises:
        ValueError: The SVG is invalid or has no printable fill geometry.
        NativeSvgInvalidError: Physical input exceeds the numeric contract.
        NativeSvgInternalError: ABI/schema/native processing failed.
    """

    try:
        module = _load_native_module()
    except (ImportError, OSError):
        return NativeSvgFallback(
            reason_code="native_dependency_unavailable",
            native_version="unavailable",
        )
    native_version = str(getattr(module, "__version__", "unknown"))
    call_started = time.perf_counter()
    result = module.analyze_svg(
        svg_path,
        target_width_mm,
        tolerance_mm,
        bool(expand_stroke_to_fill),
    )
    if (
        result.status == "unsupported"
        and str(result.reason_code or "") == "unsupported_namespace"
    ):
        sanitized = _strip_non_rendering_authoring_elements(svg_path)
        if sanitized is not None:
            with tempfile.TemporaryDirectory(prefix="lumina-native-svg-") as tmp_dir:
                sanitized_path = Path(tmp_dir) / "sanitized.svg"
                sanitized_path.write_bytes(sanitized)
                retry_result = module.analyze_svg(
                    str(sanitized_path),
                    target_width_mm,
                    tolerance_mm,
                    bool(expand_stroke_to_fill),
                )
                if retry_result.status == "supported" or (
                    retry_result.status == "unsupported"
                    and str(retry_result.reason_code or "") not in {"", "unsupported_namespace"}
                ):
                    result = retry_result
    native_call_seconds = time.perf_counter() - call_started

    if result.status == "unsupported":
        reason_code = str(
            result.reason_code or "unsupported_svg_semantics"
        )
        return NativeSvgFallback(
            reason_code=reason_code,
            native_version=native_version,
        )
    if result.status != "supported":
        reason_code = str(result.reason_code or "unknown_error")
        _invalid_result(reason_code)
    if int(result.schema_version) != NATIVE_RESULT_SCHEMA_VERSION:
        raise NativeSvgInternalError(
            "The native SVG result schema is incompatible with Lumina.",
            reason_code="native_schema_mismatch",
        )

    adapter_started = time.perf_counter()
    grid_to_source_unit = float(result.grid_to_source_unit)
    scale_factor = float(result.scale_factor)
    bbox = tuple(float(value) for value in result.bbox)
    if (
        not np.isfinite(grid_to_source_unit)
        or grid_to_source_unit <= 0.0
        or not np.isfinite(scale_factor)
        or scale_factor <= 0.0
        or len(bbox) != 4
        or not np.all(np.isfinite(bbox))
        or bbox[2] <= 0.0
        or bbox[3] <= 0.0
    ):
        raise NativeSvgInternalError(
            "The native SVG result returned an invalid coordinate domain.",
            reason_code="invalid_coordinate_domain",
        )
    source_viewport = tuple(float(value) for value in getattr(result, "viewport_bounds", ()))
    svg_domain = SvgCoordinateDomain(
        grid_to_source_unit, scale_factor, bbox,
        source_viewport_bounds=(
            source_viewport if len(source_viewport) == 4 and np.isfinite(source_viewport).all() else None
        ),
    )
    if max_coordinates is not None:
        count = sum(len(collection.coordinates) for collection in (result.raw, result.visible, result.silhouette))
        if count > max_coordinates:
            from core.errors import CloisonneBudgetError
            raise CloisonneBudgetError("Simplify the clipped SVG boundaries before generating wire.")
    raw_geometries = _collection_geometries(result.raw, svg_domain.grid_size)
    visible_geometries = _collection_geometries(
        result.visible, svg_domain.grid_size
    )
    silhouette_geometries = _collection_geometries(
        result.silhouette, svg_domain.grid_size
    )
    raw_geometries = shapely.set_precision(
        raw_geometries, svg_domain.grid_size, mode="pointwise"
    )
    visible_geometries = shapely.set_precision(
        visible_geometries, svg_domain.grid_size, mode="pointwise"
    )
    silhouette_geometries = shapely.set_precision(
        silhouette_geometries, svg_domain.grid_size, mode="pointwise"
    )
    input_paint_count = int(result.input_paint_count)
    if (
        input_paint_count < 0
        or input_paint_count < int(result.raw.geometry_count)
    ):
        raise NativeSvgInternalError(
            "The native SVG result returned an invalid paint count.",
            reason_code="invalid_fragment_schema",
        )
    unprintable_fragments = _unprintable_fragments(
        result.unprintable_fragments
    )
    unprintable_reason_counts: dict[str, int] = {}
    for fragment in unprintable_fragments:
        unprintable_reason_counts[fragment.reason_code] = (
            unprintable_reason_counts.get(fragment.reason_code, 0) + 1
        )
    if (
        int(result.raw.geometry_count) == 0
        and int(result.visible.geometry_count) == 0
        and int(result.silhouette.geometry_count) == 0
    ):
        # The native parser successfully classified the document, but Lumina's
        # product pipeline still has no area-bearing shape to analyze.
        _invalid_result("empty_geometry")
    if len(silhouette_geometries) != 1 or silhouette_geometries[0].is_empty:
        raise NativeSvgInternalError(
            "The native SVG result returned an invalid silhouette.",
            reason_code="invalid_silhouette_schema",
        )
    raw_metadata = _collection_paint_metadata(
        result.raw, allow_composite=False
    )
    visible_metadata = _collection_paint_metadata(
        result.visible, allow_composite=True
    )
    _validate_visible_provenance(raw_metadata, visible_metadata)
    shape_data = _shape_data(raw_metadata, raw_geometries)
    clipped_shapes = _visible_shapes(visible_metadata, visible_geometries)
    if not shape_data or not clipped_shapes:
        _invalid_result("empty_geometry")
    (
        shape_data,
        clipped_shapes,
        silhouette,
        svg_domain,
        kept_visible_paint_count,
    ) = _filter_near_transparent_native_geometry(
        shape_data=shape_data,
        clipped_shapes=clipped_shapes,
        silhouette=silhouette_geometries[0],
        svg_domain=svg_domain,
        target_width_mm=target_width_mm,
        raw_visible_geometry_count=int(result.visible.geometry_count),
        visible_rgba_f64=visible_metadata.rgba_f64,
    )
    adapter_seconds = time.perf_counter() - adapter_started

    image_vectorizer_bounds = None
    if bool(getattr(result, "image_vectorizer_origin", False)):
        viewport_bounds = (
            svg_domain.source_viewport_bounds
            if svg_domain.source_viewport_bounds is not None
            else tuple(float(value) for value in result.viewport_bounds)
        )
        viewport_x, viewport_y, viewport_width, viewport_height = (
            viewport_bounds
        )
        if (
            np.all(np.isfinite(viewport_bounds))
            and viewport_width > 0
            and viewport_height > 0
        ):
            factor = svg_domain.source_units_per_unit
            image_vectorizer_bounds = shapely.box(
                viewport_x / factor,
                viewport_y / factor,
                (viewport_x + viewport_width) / factor,
                (viewport_y + viewport_height) / factor,
            )

    native_result_conversion_seconds = float(
        getattr(result, "result_conversion_seconds", 0.0)
    )
    return NativeSvgGeometry(
        shape_data=shape_data,
        clipped_shapes=clipped_shapes,
        silhouette=silhouette,
        scale_factor=svg_domain.mm_per_unit,
        bbox=svg_domain.bbox,
        svg_coordinate_domain=svg_domain,
        stage_timings={
            "native_svg_s": native_call_seconds,
            "native_recorder_s": float(
                getattr(result, "recorder_seconds", 0.0)
            ),
            "native_kernel_s": float(
                getattr(result, "kernel_seconds", 0.0)
            ),
            "native_bounds_s": float(
                getattr(result, "bounds_seconds", 0.0)
            ),
            "native_replay_s": float(
                getattr(result, "replay_seconds", 0.0)
            ),
            "native_replay_worker_count": int(
                getattr(result, "replay_worker_count", 1)
            ),
            "native_topology_s": float(
                getattr(result, "topology_seconds", 0.0)
            ),
            "native_normalize_raw_s": float(
                getattr(result, "normalization_raw_seconds", 0.0)
            ),
            "native_composite_s": float(
                getattr(result, "composite_seconds", 0.0)
            ),
            "native_normalize_visible_s": float(
                getattr(result, "normalization_visible_seconds", 0.0)
            ),
            "native_export_s": float(
                getattr(result, "export_seconds", 0.0)
            ),
            "native_result_conversion_s": (
                native_result_conversion_seconds + adapter_seconds
            ),
            "native_binding_conversion_s": native_result_conversion_seconds,
            "native_adapter_s": adapter_seconds,
            "geometry_backend": "native",
            "native_version": native_version,
            "native_schema_version": int(result.schema_version),
            "native_build_identity": native_build_identity(),
            "native_extension_path": str(getattr(
                getattr(module, "_lumina_svg_core", None), "__file__", "unknown"
            )),
            "svg_coordinate_contract_version": svg_domain.version,
            "svg_work_grid_size": svg_domain.grid_size,
            "svg_source_grid_size": svg_domain.source_grid_size,
            "svg_mm_per_work_unit": svg_domain.mm_per_unit,
            "shapely_version": str(shapely.__version__),
            "geos_version": str(shapely.geos_version_string),
            "native_fallback_reason": "",
            "native_input_paint_count": input_paint_count,
            "native_raw_paint_count": len(shape_data),
            "native_output_paint_count": kept_visible_paint_count,
            "native_component_count": len(clipped_shapes),
            "native_hole_count": int(result.visible.hole_count),
            "native_unprintable_fragment_count": len(
                unprintable_fragments
            ),
            "native_unprintable_reasons": unprintable_reason_counts,
        },
        native_version=native_version,
        native_schema_version=int(result.schema_version),
        unprintable_fragments=unprintable_fragments,
        image_vectorizer_bounds=image_vectorizer_bounds,
    )


__all__ = [
    "NativeSvgFallback",
    "NativeSvgGeometry",
    "NativeSvgPaintContributor",
    "NativeSvgUnprintableFragment",
    "analyze_native_svg",
    "native_runtime_identity",
    "native_build_identity",
]
