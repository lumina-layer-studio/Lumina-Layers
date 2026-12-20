import random

import pytest

from core.outline_backing_policy import FrameBand, plan_frame_layers


def test_outline_ownership_is_complete_and_disjoint():
    rng = random.Random(420)
    for height in range(40):
        runs = [sorted(rng.sample(range(height + 1), 2)) for _ in range(height // 3)]
        for through in (True, False):
            plan = plan_frame_layers(height, runs, through=through)
            assert all(a.stop == b.start and a.owner != b.owner for a, b in zip(plan, plan[1:]))
            assert [(z, b.owner) for b in plan for z in range(b.start, b.stop)] == [
                (z, "outline" if through or any(a <= z < b for a, b in runs) else "backing")
                for z in range(height)
            ]
    assert plan_frame_layers(7, [], through=False) == (FrameBand(0, 7, "backing"),)


@pytest.mark.parametrize("bounds", [(-1, 2), (1, 1), (2, 1), (0, 4), (0.5, 1)])
def test_outline_invalid_runs_rejected_even_when_through(bounds):
    with pytest.raises(ValueError):
        plan_frame_layers(3, [bounds], through=True)


def test_tile_halos_partition_global_outline_without_cut_walls():
    import numpy as np
    from core.raster_frame import expanded_mask, tile_frame_mask

    mask = np.ones((32, 80), bool)
    mask[5:25, 33:51] = False
    radius = 4
    pad = radius + 1
    body, envelope = expanded_mask(mask, radius)
    assembled = np.zeros_like(body, dtype=int)
    for column, part in enumerate(np.hsplit(mask, 2)):
        ring = tile_frame_mask(part, radius, mask, (column / 2, 0, (column + 1) / 2, 1),
                               (column == 0, True, column == 1, True))
        start = column * 40
        assembled[:, start:start + 40 + 2 * pad] += ring
    np.testing.assert_array_equal(assembled, envelope & ~body)


def test_assembled_tab_clearance_is_preserved_by_frame():
    import numpy as np
    from shapely import contains_xy
    from shapely.geometry import Polygon, box
    from shapely.affinity import translate
    from shapely.ops import unary_union
    from core.puzzle import PuzzleLayoutConfig, build_puzzle_layout, export_piece_boundary_geometry, puzzle_frame_mask

    layout = build_puzzle_layout(PuzzleLayoutConfig(
        width_px=200, height_px=100, total_width_mm=100, total_height_mm=50,
        sizing_mode="grid", rows=1, cols=2,
    ))
    bodies, framed = [], []
    for piece in layout.pieces:
        a, b, u, v = piece.bbox_px
        raw = export_piece_boundary_geometry(piece, inset_px=.5)
        body = translate(Polygon(raw["polygon_px"], raw["holes_px"]), a, b)
        bodies.append(body)
        ring = puzzle_frame_mask(layout, piece, (u-a, v-b), 5)
        y, x = np.nonzero(ring)
        x, y = x + a - 6, y + b - 6
        assert not contains_xy(box(0, 0, 200, 100), x + .5, y + .5).any()
        framed.append(unary_union([body, *(box(i, j, i+1, j+1) for i, j in zip(x, y))]))
    assert bodies[0].distance(bodies[1]) >= .5
    assert framed[0].distance(framed[1]) == pytest.approx(bodies[0].distance(bodies[1]), abs=.01)
    assert sum(shape.area for shape in framed) > 22000


def test_split_zip_rejects_through_request_with_actionable_422():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.routers.converter.generate import _GenerateBody

    app = FastAPI()

    @app.post("/generate")
    def generate(body: _GenerateBody):
        return body.params.outline_through_backing

    client = TestClient(app)
    params = dict(lut_name="sample", structure_mode="Single-sided", enable_outline=True,
                  separate_backing=True, backing_output="separate_project")
    payload = {"session_id": "outline", "params": params}
    assert client.post("/generate", json=payload).json() is False
    params["outline_through_backing"] = True
    response = client.post("/generate", json=payload)
    assert response.status_code == 422
    assert "disable Extend Outline Through Backing" in response.text


@pytest.mark.parametrize(
    ("mode", "width_mm", "height_mm", "outline_width", "expected_scale", "expected_radius"),
    [
        ("pixel", 40.0, 20.0, 1.0, 0.42, 2),
        ("high-fidelity", 40.3, 20.15, 1.25, 0.10, 13),
    ],
)
def test_shared_puzzle_grid_and_radius_preserve_seam_clearance(
    mode: str,
    width_mm: float,
    height_mm: float,
    outline_width: float,
    expected_scale: float,
    expected_radius: int,
):
    import numpy as np
    from shapely import contains_xy
    from shapely.geometry import box
    from core.puzzle import (
        PuzzleLayoutConfig,
        build_puzzle_layout,
        puzzle_frame_mask,
        resolve_puzzle_piece_raster_grid,
    )
    from core.raster_frame import outline_radius_px

    preview_w = max(1, int(width_mm / expected_scale))
    preview_h = max(1, int(round(preview_w * (height_mm / width_mm))))
    layout = build_puzzle_layout(
        PuzzleLayoutConfig(
            width_px=preview_w,
            height_px=preview_h,
            total_width_mm=width_mm,
            total_height_mm=height_mm,
            sizing_mode="grid",
            rows=1,
            cols=2,
            seed=0,
        )
    )
    for piece in layout.pieces:
        w, h, scale = resolve_puzzle_piece_raster_grid(piece, mode)
        assert scale == pytest.approx(expected_scale)
        radius = outline_radius_px(outline_width, scale)
        assert radius == expected_radius
        pad = radius + 1
        ring = puzzle_frame_mask(layout, piece, (w, h), radius)
        assert ring.shape == (h + 2 * pad, w + 2 * pad)
        assert ring.any()
        # No outline cell may enter the puzzle interior canvas.
        x0, y0, x1, y1 = piece.bbox_px
        sx, sy = w / (x1 - x0), h / (y1 - y0)
        ry, rx = np.nonzero(ring)
        px = (rx - pad + 0.5) / sx + x0
        py = (ry - pad + 0.5) / sy + y0
        assert not contains_xy(box(0, 0, preview_w, preview_h), px, py).any()


def test_nonempty_planned_outline_cannot_silently_disappear(monkeypatch):
    import numpy as np
    from core import raster_frame
    from core.outline_backing_policy import plan_frame_layers

    frame = raster_frame.RasterFrame(
        np.array([[True]]),
        np.array([[True, True, True], [True, False, True], [True, True, True]]),
        1,
        plan_frame_layers(2, [(1, 2)], through=False),
    )
    monkeypatch.setattr(raster_frame, "build_labeled_surface_mesh", lambda *args, **kwargs: None)

    with pytest.raises(ValueError, match="Could not build outline frame"):
        frame.mesh("outline", np.eye(4))


@pytest.mark.parametrize("reuse_envelope", [False, True])
def test_inner_only_frame_padding_preserves_physical_hole_location(reuse_envelope):
    import numpy as np
    from core.raster_frame import expanded_mask, prepare_raster_frame

    body = np.ones((9, 11), dtype=bool)
    body[2:8, 3:9] = False
    ctx = {
        "mask_solid": body, "pixel_scale": 1.0,
        "enable_outline": False, "enable_inner_outline": True, "inner_outline_width": 2.0,
        "total_layers": 2, "backing_metadata": {},
    }
    if reuse_envelope:
        padded, envelope = expanded_mask(body, 0, 2)
        ctx["outline_ring"] = envelope & ~padded
    frame = prepare_raster_frame(ctx)

    assert frame.pad == 3
    mesh = frame.mesh("outline", np.eye(4))
    assert mesh.bounds[:, :2] == pytest.approx(np.array([[3.0, 1.0], [9.0, 7.0]]))
