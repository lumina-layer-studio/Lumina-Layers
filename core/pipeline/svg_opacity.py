"""SVG opacity detection helpers for vector/raster routing.
SVG 透明度检测辅助函数，用于矢量/光栅路径选择。
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from core.color_modes import is_five_color_extended_mode


_OPACITY_PROPERTIES = frozenset({"opacity", "fill-opacity", "stroke-opacity"})
_COLOR_PROPERTIES = frozenset({"fill", "stroke"})
_STYLE_DECL_RE = re.compile(r"([A-Za-z-]+)\s*:\s*([^;{}]+)")
_STYLE_RULE_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_FUNCTION_ALPHA_RE = re.compile(r"(?i)\b(?:rgba|hsla)\s*\(([^)]*)\)")


def _local_name(name: str) -> str:
    if "}" in name:
        return name.rsplit("}", 1)[1]
    return name


def _parse_alpha_value(value: object) -> float | None:
    text = str(value).strip().lower()
    if not text:
        return None
    if "!important" in text:
        text = text.replace("!important", "").strip()
    if text.endswith("%"):
        try:
            return float(text[:-1].strip()) / 100.0
        except ValueError:
            return None
    try:
        return float(text)
    except ValueError:
        return None


def _is_partial_alpha(value: object) -> bool:
    alpha = _parse_alpha_value(value)
    return alpha is not None and 0.0 < alpha < 1.0


def _color_has_partial_alpha(value: object) -> bool:
    text = str(value).strip()
    if not text:
        return False

    lowered = text.lower()
    if lowered.startswith("#"):
        hex_digits = lowered[1:]
        if len(hex_digits) == 4:
            try:
                return 0 < int(hex_digits[3], 16) < 15
            except ValueError:
                return False
        if len(hex_digits) == 8:
            try:
                return 0 < int(hex_digits[6:8], 16) < 255
            except ValueError:
                return False

    match = _FUNCTION_ALPHA_RE.search(text)
    if match is None:
        return False

    args = match.group(1).strip()
    if "/" in args:
        alpha_text = args.rsplit("/", 1)[1].strip()
    elif "," in args:
        alpha_text = args.rsplit(",", 1)[1].strip()
    else:
        return False
    return _is_partial_alpha(alpha_text)


def _style_uses_partial_opacity(style: object) -> bool:
    text = str(style or "")
    for name, value in _STYLE_DECL_RE.findall(text):
        key = name.strip().lower()
        if key in _OPACITY_PROPERTIES and _is_partial_alpha(value):
            return True
        if key in _COLOR_PROPERTIES and _color_has_partial_alpha(value):
            return True
    return False


def _class_tokens(element: ET.Element) -> set[str]:
    return {token for token in element.attrib.get("class", "").split() if token}


def _simple_selector_matches(element: ET.Element, selector: str) -> bool:
    selector = selector.strip()
    if not selector or selector == "*":
        return bool(selector)
    if any(token in selector for token in " >+~:["):
        return False

    tag_name = ""
    element_id = ""
    class_names: list[str] = []
    cursor = 0
    while cursor < len(selector):
        marker = selector[cursor]
        if marker in ".#":
            cursor += 1
            start = cursor
            while cursor < len(selector) and selector[cursor] not in ".#":
                cursor += 1
            token = selector[start:cursor]
            if not token:
                return False
            if marker == ".":
                class_names.append(token)
            else:
                if element_id:
                    return False
                element_id = token
            continue

        if tag_name:
            return False
        start = cursor
        while cursor < len(selector) and selector[cursor] not in ".#":
            cursor += 1
        tag_name = selector[start:cursor]

    if tag_name and _local_name(str(element.tag)).lower() != tag_name.lower():
        return False
    if element_id and element.attrib.get("id") != element_id:
        return False

    element_classes = _class_tokens(element)
    return all(class_name in element_classes for class_name in class_names)


def _selector_matches_any_element(root: ET.Element, selector: str) -> bool:
    return any(_simple_selector_matches(element, selector) for element in root.iter())


def _element_uses_partial_opacity(element: ET.Element) -> bool:
    for raw_name, value in element.attrib.items():
        name = _local_name(raw_name).lower()
        if name in _OPACITY_PROPERTIES and _is_partial_alpha(value):
            return True
        if name in _COLOR_PROPERTIES and _color_has_partial_alpha(value):
            return True
        if name == "style" and _style_uses_partial_opacity(value):
            return True
    return False


def _stylesheet_uses_partial_opacity(root: ET.Element) -> bool:
    for element in root.iter():
        if _local_name(str(element.tag)).lower() != "style":
            continue
        for selectors_text, declarations in _STYLE_RULE_RE.findall(element.text or ""):
            if not _style_uses_partial_opacity(declarations):
                continue
            selectors = [selector.strip() for selector in selectors_text.split(",")]
            if any(_selector_matches_any_element(root, selector) for selector in selectors):
                return True
    return False


def svg_uses_partial_opacity(svg_path: str) -> bool:
    """Return whether an SVG declares partial opacity that native vector cannot compose.
    判断 SVG 是否声明了原生矢量路径无法正确合成的半透明信息。

    Args:
        svg_path: Path to the SVG file. (SVG 文件路径)

    Returns:
        bool: ``True`` when element/style opacity is between 0 and 1.
            (当元素或样式透明度位于 0 和 1 之间时返回 ``True``)
    """
    try:
        root = ET.parse(svg_path).getroot()
    except (ET.ParseError, OSError, TypeError, ValueError):
        return False

    if _stylesheet_uses_partial_opacity(root):
        return True
    return any(_element_uses_partial_opacity(element) for element in root.iter())


def should_use_opacity_safe_svg_raster_fallback(
    *,
    image_path: object,
    color_mode: object,
    modeling_mode: object,
    material_source: object = "lut",
) -> bool:
    """Preserve partial opacity for material archives and extended five-color LUTs.
    """
    mode_value = str(getattr(modeling_mode, "value", modeling_mode) or "")
    if mode_value != "vector":
        return False
    if not isinstance(image_path, str) or not image_path.lower().endswith(".svg"):
        return False
    if material_source != "material_archive" and not is_five_color_extended_mode(color_mode):
        return False
    return svg_uses_partial_opacity(str(Path(image_path)))
