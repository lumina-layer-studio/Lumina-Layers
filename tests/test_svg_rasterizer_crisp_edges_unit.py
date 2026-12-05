"""Regression tests for anti-alias-free SVG rasterization in color matching paths."""

from __future__ import annotations

import numpy as np
import pytest

from core.pipeline.processing_ops.svg_rasterizer import HAS_SVG, rasterize_svg

_DIAGONAL_TWO_COLOR_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
    '<rect x="0" y="0" width="100" height="100" fill="#ff0000"/>'
    '<polygon points="10,10 90,30 70,90 20,70" fill="#0000ff"/>'
    "</svg>"
)


@pytest.mark.skipif(not HAS_SVG, reason="resvg-py not installed")
@pytest.mark.parametrize("crop_to_content", [True, False])
def test_rasterize_svg_crisp_edges_produces_no_antialiased_boundary_colors(
    tmp_path, crop_to_content: bool
):
    svg_file = tmp_path / "diagonal_two_color.svg"
    svg_file.write_text(_DIAGONAL_TWO_COLOR_SVG, encoding="utf-8")

    aa_rgba = rasterize_svg(
        str(svg_file),
        target_width_mm=20.0,
        pixels_per_mm=10.0,
        crop_to_content=crop_to_content,
        anti_alias=True,
        _min_quality_px=1 if not crop_to_content else 800,
        _cache_result=False,
    )
    crisp_rgba = rasterize_svg(
        str(svg_file),
        target_width_mm=20.0,
        pixels_per_mm=10.0,
        crop_to_content=crop_to_content,
        anti_alias=False,
        _min_quality_px=1 if not crop_to_content else 800,
        _cache_result=False,
    )

    assert crisp_rgba.shape == (200, 200, 4)
    crisp_colors = {
        tuple(int(c) for c in row)
        for row in np.unique(crisp_rgba[:, :, :3].reshape(-1, 3), axis=0)
    }
    aa_colors = {
        tuple(int(c) for c in row)
        for row in np.unique(aa_rgba[:, :, :3].reshape(-1, 3), axis=0)
    }

    assert crisp_colors == {(255, 0, 0), (0, 0, 255)}
    assert len(aa_colors) > 2


def _write_svg(tmp_path, markup: str) -> str:
    svg = tmp_path / "art.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        f"{markup}</svg>",
        encoding="utf-8",
    )
    return str(svg)


@pytest.mark.skipif(not HAS_SVG, reason="resvg-py not installed")
def test_crisp_edges_keep_thin_line_and_curve_continuous(tmp_path):
    svg = _write_svg(
        tmp_path,
        '<path d="M10 15 L90 27" fill="none" stroke="#f00" stroke-width="0.8"/>'
        '<path d="M10 70 C30 30 70 95 90 60" fill="none" '
        'stroke="#00f" stroke-width="0.8"/>',
    )
    rgba = rasterize_svg(
        svg, 20.0, 10.0, crop_to_content=False, anti_alias=False, _min_quality_px=1,
    )
    assert set(np.unique(rgba[:, :, 3])) == {0, 255}
    for rgb in ((255, 0, 0), (0, 0, 255)):
        mask = (rgba[:, :, 3] == 255) & np.all(rgba[:, :, :3] == rgb, axis=2)
        assert mask[:, 21:179].any(axis=0).all()


@pytest.mark.skipif(not HAS_SVG, reason="resvg-py not installed")
def test_crisp_edges_do_not_drop_or_shift_svg_text(tmp_path):
    svg = _write_svg(
        tmp_path,
        '<text x="12" y="70" font-family="DejaVu Sans, Arial, sans-serif" '
        'font-size="42" fill="#162b4b">Ag</text>',
    )
    opts = dict(crop_to_content=False, _min_quality_px=1, _cache_result=False)
    aa = rasterize_svg(svg, 20.0, 10.0, anti_alias=True, **opts)
    crisp = rasterize_svg(svg, 20.0, 10.0, anti_alias=False, **opts)
    aa_ink = aa[:, :, 3] >= 128
    crisp_ink = crisp[:, :, 3] >= 128
    assert np.count_nonzero(aa_ink) > 100
    assert np.count_nonzero(aa_ink & crisp_ink) / np.count_nonzero(aa_ink | crisp_ink) > 0.9


@pytest.mark.skipif(not HAS_SVG, reason="resvg-py not installed")
def test_crisp_edges_keep_transparent_padding_and_crop_alignment(tmp_path):
    svg = _write_svg(
        tmp_path,
        '<rect x="20" y="25" width="60" height="50" fill="#fe0000"/>'
        '<path d="M30 35 L65 40 L45 60 Z" fill="#00f" fill-opacity="0.5"/>',
    )
    opts = dict(_min_quality_px=1, _cache_result=False)
    full = rasterize_svg(svg, 10.0, 10.0, crop_to_content=False, anti_alias=False, **opts)
    crop = rasterize_svg(svg, 10.0, 10.0, crop_to_content=True, anti_alias=False, **opts)
    default_crop = rasterize_svg(svg, 10.0, 10.0, crop_to_content=True, **opts)
    assert not full[:25, :, 3].any()
    assert not full[:, :20, 3].any()
    assert full[50, 50, 3] == 255
    np.testing.assert_array_equal(crop, full[23:77, 18:82])
    assert crop.shape == default_crop.shape


@pytest.mark.skipif(not HAS_SVG, reason="resvg-py not installed")
@pytest.mark.parametrize("first_mode", [True, False])
def test_raster_cache_isolates_antialias_modes(tmp_path, first_mode):
    svg = _write_svg(
        tmp_path,
        '<rect width="100" height="100" fill="#f00"/>'
        '<path d="M10 10 L90 29 L55 90 Z" fill="#00f"/>',
    )
    opts = dict(crop_to_content=False, _min_quality_px=1)
    first = rasterize_svg(svg, 10.0, 10.0, anti_alias=first_mode, **opts)
    second = rasterize_svg(svg, 10.0, 10.0, anti_alias=not first_mode, **opts)
    assert not np.array_equal(first, second)
    for mode, expected in ((first_mode, first), (not first_mode, second)):
        cached = rasterize_svg(svg, 10.0, 10.0, anti_alias=mode, **opts)
        uncached = rasterize_svg(svg, 10.0, 10.0, anti_alias=mode, _cache_result=False, **opts)
        np.testing.assert_array_equal(cached, expected)
        np.testing.assert_array_equal(cached, uncached)
