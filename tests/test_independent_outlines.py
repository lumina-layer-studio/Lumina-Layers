"""Topology and physical dimensions of exterior and enclosed outline regions."""

from types import SimpleNamespace

import numpy as np
import pytest
from shapely.geometry import box
from shapely.ops import unary_union

from core.outline_backing_policy import FrameBand
from core.outline_geometry import dilate_raster_outline, expand_outline, outline_pixels, outline_widths
from core.outline_preview import build_outline_preview
from core.raster_frame import RasterFrame
from core.vector_structure import resolve_structure_plan


def test_legacy_callers_keep_both_borders() -> None:
    options = dict(enable_outline=True, outline_width=1.3)
    assert outline_widths(options) == (1.3, 1.3)
    assert outline_widths(dict(options, enable_inner_outline=False)) == (1.3, 0)
    assert outline_widths(dict(enable_inner_outline=True, inner_outline_width=0.8)) == (0, 0.8)


def test_original_holes_islands_and_open_notch() -> None:
    solid = np.ones((15, 15), dtype=bool)
    solid[3:12, 3:12] = False
    solid[7, 7] = True
    solid[:2, 7] = False
    expanded, pad = dilate_raster_outline(solid, 2, 0)
    view = expanded[pad:-pad, pad:-pad]
    assert np.array_equal(view[3:12, 3:12], solid[3:12, 3:12])
    assert view[1, 7] and expanded[pad - 2, pad]
    expanded, pad = dilate_raster_outline(solid, 0, 1)
    assert not expanded[pad - 1, pad]
    assert expanded[pad + 7, pad + 6] and not expanded[pad + 7, pad + 5]


def test_diagonal_contact_closes_a_hole_in_both_representations() -> None:
    solid = np.array([[0, 1, 0], [1, 0, 1], [0, 1, 0]], dtype=bool)
    expanded, pad = dilate_raster_outline(solid, 1, 0)
    assert not expanded[pad + 1, pad + 1] and expanded[pad, pad]
    body = unary_union([box(x, y, x + 1, y + 1) for y, x in np.argwhere(solid)])
    assert expand_outline(body, 1, 0).intersection(box(1, 1, 2, 2)).area == 0


@pytest.mark.parametrize(("outer", "inner"), [(0.8, 0), (0, 1.2), (0.8, 1.2)])
def test_pixel_mesh_width_and_volume(outer, inner) -> None:
    solid = np.ones((36, 36), dtype=bool)
    solid[12:24, 12:24] = False
    envelope, pad = dilate_raster_outline(solid, outline_pixels(outer, .4), outline_pixels(inner, .4))
    frame = RasterFrame(solid, envelope & ~np.pad(solid, pad), pad, (FrameBand(0, 10, "outline"),))
    mesh = frame.mesh("outline", np.diag([.4, .4, .2, 1.0]))
    assert mesh.is_volume
    span = 14.4 + 2 * outer if outer else 4.8
    assert mesh.extents == pytest.approx([span, span, 2])
    area = (14.4 + 2 * outer)**2 - 14.4**2 + 4.8**2 - (4.8 - 2 * inner)**2
    assert mesh.volume == pytest.approx(area * 2)


def test_vector_island_and_cached_widths() -> None:
    hole = box(3, 3, 17, 17)
    body = box(0, 0, 20, 20).difference(hole).union(box(9, 9, 11, 11))
    analysis = SimpleNamespace(silhouette=body, scale_factor=1.0)
    plan = resolve_structure_plan(analysis, 0.8, 0)
    assert plan.outline.intersection(hole).area == pytest.approx(0)
    # The export plan snaps both regions to the same writer grid.
    assert plan.envelope.intersection(hole).equals(plan.body.intersection(hole))
    both = resolve_structure_plan(analysis, 0.8, 1.2)
    assert both.envelope.bounds == pytest.approx(plan.envelope.bounds)
    assert both.outline.intersection(hole).area > 0
    assert both.envelope.equals(resolve_structure_plan(analysis, 0, 1.2).envelope.union(plan.envelope))
    analysis.structure_plan = both
    assert resolve_structure_plan(analysis, 0.8, 1.2) is both
    with pytest.raises(ValueError, match="Rebuild"):
        resolve_structure_plan(analysis, 0.8, 0)


def test_raster_half_cell_rounds_up_like_the_frontend() -> None:
    assert outline_pixels(1.0, 0.4) == 3
    assert outline_pixels(0.5, 0.2) == 3
    assert outline_pixels(0, 0.2) == 0


@pytest.mark.parametrize("vector", [False, True])
def test_outline_preview_renders_inner_only_without_enlarging_exterior(vector) -> None:
    solid = np.ones((36, 36), dtype=bool)
    solid[12:24, 12:24] = False
    cache = {"mask_solid": solid, "pixel_scale": .4, "target_width_mm": 14.4}
    if vector:
        from shapely import to_wkb

        body = box(0, 0, 14.4, 14.4).difference(box(4.8, 4.8, 9.6, 9.6))
        cache["keychain_vector_body"] = np.frombuffer(to_wkb(body), dtype=np.uint8)
        cache["keychain_vector_mm_per_unit"] = 1.0
    result = build_outline_preview(
        cache, None, width=2.0, scale_x=1.0, scale_y=1.0, pitch=.08,
        backing=.8, optical=.4, face="down",
        enable_outline=False, enable_inner_outline=True, inner_outline_width=1.2,
    )
    xyz = np.asarray(result["positions"]).reshape(-1, 3)
    assert np.ptp(xyz[:, :2], axis=0) == pytest.approx([4.8, 4.8], abs=1e-4)
    assert result["indices"]
    assert result["bands"][0]["owner"] == "outline"
