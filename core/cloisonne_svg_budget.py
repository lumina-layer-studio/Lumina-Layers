"""Admit bounded SVG wire geometry before native recording and polygon conversion."""
import math
import re
from functools import lru_cache
from typing import Any
from xml.etree import ElementTree

import numpy as np
from svgelements import SVGLexicalParser

from core.errors import CloisonneBudgetError

MAX_SEGMENTS = 250_000
_NUMBER = r"[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[eE][-+]?\d+)?"
_POINT_NUMBER = re.compile(_NUMBER)
_LOCAL_URL = re.compile(r"url\(\s*['\"]?#([^\s)\"']+)")


def check_segments(count: int) -> None:
    if count > MAX_SEGMENTS:
        raise CloisonneBudgetError("Simplify SVG paths or repeated shapes before generating wire.")


class _PathCounter:
    """Streaming sink for SVG path syntax, including implicit segments and compact arc flags."""
    current_point = None

    def start(self) -> None:
        self.count = 0

    def end(self) -> None:
        pass

    def segment(self, *args, **kwargs) -> None:
        self.count += 1
        check_segments(self.count)

    move = line = horizontal = vertical = closed = cubic = smooth_cubic = quad = smooth_quad = segment

    def arc(self, *args, **kwargs) -> None:
        # A complete elliptical arc can lower to four cubics.
        self.count += 4
        check_segments(self.count)


def check_svg_source(path: str) -> None:
    root = ElementTree.parse(path).getroot()
    ids = {node.get("id"): node for node in root.iter() if node.get("id")}
    visiting: set[ElementTree.Element] = set()
    stylesheet_refs = {
        match[1] for node in root.iter() if node.tag.rsplit("}", 1)[-1] == "style"
        for match in _LOCAL_URL.finditer(node.text or "") if match[1] in ids
    }

    @lru_cache(maxsize=None)
    def expanded_cost(node: ElementTree.Element) -> int:
        if node in visiting:
            raise CloisonneBudgetError("Remove circular SVG references before generating wire.")
        visiting.add(node)
        tag = node.tag.rsplit("}", 1)[-1]
        if tag == "path":
            counter = _PathCounter()
            SVGLexicalParser().parse(counter, node.get("d", ""))
            cost = counter.count
        elif tag in ("polyline", "polygon"):
            cost = 0
            for _ in _POINT_NUMBER.finditer(node.get("points", "")):
                cost += 1
                check_segments((cost + 1) // 2)
            cost = cost // 2 + int(tag == "polygon")
        else:
            cost = {"rect": 10, "circle": 6, "ellipse": 6, "line": 2}.get(tag, 0)
        # Fill and stroke can both record the path, including inherited CSS paint.
        cost *= 2
        if cost and stylesheet_refs:
            for ref in stylesheet_refs:
                if ids[ref] not in visiting:
                    cost += expanded_cost(ids[ref])
                    check_segments(cost)
        if tag == "use":
            href = node.get("href") or node.get("{http://www.w3.org/1999/xlink}href", "")
            if href.startswith("#") and href[1:] in ids:
                cost += expanded_cost(ids[href[1:]])
        for attr in ("clip-path", "mask", "style"):
            for ref in _LOCAL_URL.finditer(node.get(attr, "")):
                if ref[1] in ids:
                    cost += expanded_cost(ids[ref[1]])
                    check_segments(cost)
        for child in node:
            if child.tag.rsplit("}", 1)[-1] != "defs":
                cost += expanded_cost(child)
                check_segments(cost)
        visiting.remove(node)
        check_segments(cost)
        return cost

    try:
        # Paint recording can also reference definitions through stylesheets.
        total = expanded_cost(root)
        for node in root.iter():
            if node.tag.rsplit("}", 1)[-1] == "defs":
                for child in node:
                    total += expanded_cost(child)
                    check_segments(total)
    except RecursionError as exc:
        raise CloisonneBudgetError("Reduce SVG nesting before generating wire.") from exc
    finally:
        expanded_cost.cache_clear()


def check_recorded_curves(recording: Any, target_width: float, tolerance: float) -> None:
    """Charge transformed cubics in physical units before the native polygon pass."""
    if recording.status != "supported" or recording.bounds[2] <= 0:
        return
    scale = target_width / recording.bounds[2]
    used = 0
    for cmd in recording.commands:
        verbs = cmd.path_verbs
        used += len(verbs)
        check_segments(used)
        if "cubic_to" not in verbs:
            continue
        a, b, c, d, _, _ = cmd.matrix
        points = iter(np.asarray(cmd.path_points) @ (np.array([[a, b], [c, d]]) * scale))
        for verb in verbs:
            if verb == "move_to":
                start = current = next(points)
            elif verb == "line_to":
                current = next(points)
            elif verb == "close":
                current = start
            elif verb == "cubic_to":
                p1, p2, end = next(points), next(points), next(points)
                curvature = max(np.linalg.norm(p2 - 2*p1 + current), np.linalg.norm(end - 2*p2 + p1))
                subdivisions = math.sqrt(0.75 * curvature / (0.4 * tolerance))
                if not math.isfinite(subdivisions):
                    raise CloisonneBudgetError("Reduce the SVG curve coordinates before generating wire.")
                # Adaptive bisection rounds subdivision counts up to powers of two.
                used += (1 << (max(1, math.ceil(subdivisions)) - 1).bit_length()) - 1
                check_segments(used)
                current = end
