import pickle
from pathlib import Path

import pytest

from core.svg_preview_budget import SvgPreviewBudgetError, check_svg_preview_budget


def test_multicolor_illustration_with_thousands_of_paths(tmp_path: Path) -> None:
    svg = tmp_path / "illustration.svg"
    contour = "M0 0" + "L1 2L3 4" * 80 + "Z"
    with svg.open("w") as stream:
        stream.write('<svg xmlns="http://www.w3.org/2000/svg">')
        for i in range(5000):
            stream.write(f'<path fill="#{i:06x}" d="{contour}"/>')
        stream.write("</svg>")
    assert svg.stat().st_size > 3_000_000
    assert check_svg_preview_budget(svg).endswith("svg")


@pytest.mark.parametrize(("variable", "limit", "metric", "expected"), [
    ("BYTES", 12, "file_bytes", None),
    ("SHAPES", 1, "shape_count", 2),
    ("PATH_CHARS", 4, "path_chars", 5),
])
def test_overridable_limits_and_worker_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str,
    limit: int, metric: str, expected: int | None,
) -> None:
    svg = tmp_path / "drawing.svg"
    svg.write_text('<svg><!-- <path/> --><rect/><path d="M0 0Z"/></svg>')
    monkeypatch.setenv(f"LUMINA_SVG_PREVIEW_MAX_{variable}", str(limit))
    with pytest.raises(SvgPreviewBudgetError) as raised:
        check_svg_preview_budget(svg)
    error = pickle.loads(pickle.dumps(raised.value))
    assert (error.metric, error.limit) == (metric, limit)
    assert error.measured[metric] == (expected or svg.stat().st_size)
    monkeypatch.setenv(f"LUMINA_SVG_PREVIEW_MAX_{variable}", str(error.measured[metric]))
    assert check_svg_preview_budget(svg) == "svg"
