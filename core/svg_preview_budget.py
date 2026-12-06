"""Streaming input budget for native 2D SVG previews."""

import os
from pathlib import Path
from xml.etree import ElementTree

from core.errors import CoreValidationError


class SvgPreviewBudgetError(CoreValidationError):
    def __init__(self, metric: str, limit: int, measured: dict[str, int]) -> None:
        super().__init__(
            "This SVG exceeds the safe size or complexity for a 2D vector preview. "
            "Use fewer colors or simplify the outlines, or convert the original bitmap in image mode."
        )
        self.error_type = "svg_preview_budget_exceeded"
        self.metric = metric
        self.limit = limit
        self.measured = measured

    def __reduce__(self) -> tuple:
        return type(self), (self.metric, self.limit, self.measured)


def _limit(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(f"LUMINA_SVG_PREVIEW_MAX_{name}", default))
    except ValueError:
        return default
    return value if value > 0 else default


_SVG_SHAPES = frozenset({"path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "use"})


class _SvgCounter:
    def __init__(self, file_bytes: int) -> None:
        self.root = ""
        self.shape_limit = _limit("SHAPES", 20_000)
        self.char_limit = _limit("PATH_CHARS", 24_000_000)
        self.measured = dict(file_bytes=file_bytes, shape_count=0, path_count=0, path_chars=0)

    def start(self, name: str, attrs: dict[str, str]) -> None:
        if not self.root:
            self.root = name
        tag = name.removeprefix("{http://www.w3.org/2000/svg}")
        if tag not in _SVG_SHAPES:
            return
        self.measured["shape_count"] += 1
        if tag == "path":
            self.measured["path_count"] += 1
            self.measured["path_chars"] += len(attrs.get("d", ""))
        if self.measured["shape_count"] > self.shape_limit:
            raise SvgPreviewBudgetError("shape_count", self.shape_limit, self.measured)
        if self.measured["path_chars"] > self.char_limit:
            raise SvgPreviewBudgetError("path_chars", self.char_limit, self.measured)


def check_svg_preview_budget(path: str | Path) -> str:
    """Return the root name, or raise with counts through the first over-budget shape."""
    with Path(path).open("rb") as stream:
        file_bytes = os.fstat(stream.fileno()).st_size
        byte_limit = _limit("BYTES", 64 * 1024 * 1024)
        if file_bytes > byte_limit:
            raise SvgPreviewBudgetError("file_bytes", byte_limit, {"file_bytes": file_bytes})

        counter = _SvgCounter(file_bytes)
        parser = ElementTree.XMLParser(target=counter)
        while chunk := stream.read(256 * 1024):
            parser.feed(chunk)
        parser.close()
    return counter.root
