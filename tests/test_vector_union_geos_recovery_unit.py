"""Regression tests for deterministic GEOSException recovery in vector geometry unions."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
import shapely
from shapely.errors import GEOSException
from shapely.geometry import Polygon

import core.vector_engine as vector_engine
import core.vector_structure as vector_structure


def _self_intersecting_bowtie_pair() -> list[Polygon]:
    """Build two self-intersecting polygons that raise GEOSException in raw unary_union."""
    return [
        Polygon([(0.0, 0.0), (2.0, 2.0), (2.0, 0.0), (0.0, 2.0), (0.0, 0.0)]),
        Polygon([(0.5, 0.0), (2.5, 2.0), (2.5, 0.0), (0.5, 2.0), (0.5, 0.0)]),
    ]


def test_union_run_group_geometries_recovers_from_real_geos_topology_exception(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    geometries = _self_intersecting_bowtie_pair()
    monkeypatch.setattr(logging.getLogger("lumina"), "propagate", True)
    with caplog.at_level(logging.WARNING, logger="lumina.core.vector_structure"):
        result = vector_engine._union_run_group_geometries(geometries)

    assert result is not None
    assert not result.is_empty
    assert result.is_valid
    assert result.area > 0.0
    warning_records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "vector_geometry_union_geos_fallback"
    ]
    assert warning_records
    assert warning_records[0].error_type == "GEOSException"


def test_union_run_group_geometries_recovers_non_noded_intersection_via_fixed_grid(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When valid polygons still hit non-noded intersection, fixed-grid union_all succeeds."""
    geometries = [
        Polygon([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]),
        Polygon([(1.0, 0.0), (2.0, 0.0), (2.0, 1.0), (1.0, 1.0)]),
    ]
    real_union_all = shapely.union_all
    grid_sizes_attempted: list[float | None] = []

    def flaky_unary_union(_geoms):
        raise GEOSException(
            "TopologyException: found non-noded intersection between "
            "LINESTRING (1 0, 1 1) and LINESTRING (1 0, 1 0.5)"
        )

    def recording_union_all(geoms, grid_size=None):
        grid_sizes_attempted.append(grid_size)
        return real_union_all(geoms, grid_size=grid_size)

    monkeypatch.setattr(vector_engine, "disjoint_subset_union_all", None)
    monkeypatch.setattr(vector_engine, "unary_union", flaky_unary_union)
    monkeypatch.setattr(vector_engine, "union_all", recording_union_all)
    monkeypatch.setattr(logging.getLogger("lumina"), "propagate", True)

    with caplog.at_level(logging.WARNING, logger="lumina.core.vector_structure"):
        result = vector_engine._union_run_group_geometries(geometries)

    assert result is not None
    assert not result.is_empty
    assert result.is_valid
    assert result.area == pytest.approx(2.0, abs=1e-4)
    assert any(step is not None and step > 0.0 for step in grid_sizes_attempted)
    assert any(
        getattr(record, "event", None) == "vector_geometry_union_geos_fallback"
        for record in caplog.records
    )


def test_union_occluder_and_structure_fallback_recover_from_geos_exception() -> None:
    geometries = _self_intersecting_bowtie_pair()

    occluder = vector_engine._union_occluder_geometries(geometries)
    assert occluder is not None and not occluder.is_empty and occluder.is_valid

    analysis = SimpleNamespace(
        silhouette=None,
        clipped_shapes=[{"geometry": geom} for geom in geometries],
        scale_factor=1.0,
    )
    backing = vector_engine._physical_backing_geometry(analysis)
    assert backing is not None and not backing.is_empty and backing.is_valid

    plan = vector_structure.resolve_structure_plan(analysis, outline_width_mm=0.0)
    assert plan.body is not None and not plan.body.is_empty


def test_union_run_group_geometries_preserves_valid_geometry_without_warning(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    geometries = [
        Polygon([(0.0, 0.0), (1.123456789, 0.0), (1.123456789, 1.0), (0.0, 1.0)]),
        Polygon([(2.0, 0.0), (3.0, 0.0), (3.0, 1.0), (2.0, 1.0)]),
    ]
    monkeypatch.setattr(logging.getLogger("lumina"), "propagate", True)
    with caplog.at_level(logging.WARNING, logger="lumina.core.vector_structure"):
        result = vector_engine._union_run_group_geometries(geometries)

    assert result.is_valid
    assert result.area == pytest.approx(2.123456789, abs=1e-9)
    assert not [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "vector_geometry_union_geos_fallback"
    ]


def test_union_run_group_geometries_does_not_swallow_non_topology_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    geometries = [
        Polygon([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]),
        Polygon([(1.0, 0.0), (2.0, 0.0), (2.0, 1.0), (1.0, 1.0)]),
    ]

    def fail_memory(_geoms):
        raise MemoryError("out of memory")

    monkeypatch.setattr(vector_engine, "disjoint_subset_union_all", None)
    monkeypatch.setattr(vector_engine, "unary_union", fail_memory)

    with pytest.raises(MemoryError, match="out of memory"):
        vector_engine._union_run_group_geometries(geometries)


def test_safe_union_recovers_on_integer_print_grid_and_buffer_zero_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """uniform_precision >= 1e-3 (e.g. 1.0) must still execute coarsened-grid and buffer(0) fallbacks."""
    geoms = [
        shapely.set_precision(Polygon([(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]), 1.0),
        shapely.set_precision(Polygon([(10.0, 0.0), (20.0, 0.0), (20.0, 10.0), (10.0, 10.0)]), 1.0),
    ]
    real_union_all = shapely.union_all
    attempted_grids: list[float | None] = []

    def fail_unit_grid(items, grid_size=None):
        attempted_grids.append(grid_size)
        if grid_size == 1.0:
            raise GEOSException("TopologyException: integer grid failure")
        return real_union_all(items, grid_size=grid_size)

    result = vector_structure.safe_union_geometries(
        geoms,
        context="integer_grid_test",
        respect_uniform_precision=True,
        union_all_fn=fail_unit_grid,
    )
    assert not result.is_empty
    assert result.is_valid
    assert result.area == pytest.approx(200.0, abs=1.0)
    assert any(g is not None and g > 1.0 for g in attempted_grids)

    # Also verify buffer(0) stage runs when direct union_all fails for every grid step on unbuffered inputs.
    real_unary_union = shapely.unary_union
    buffer_calls = 0

    class _FailUntilBuffered:
        def __init__(self) -> None:
            self.calls = 0

        def __call__(self, items, grid_size=None):
            self.calls += 1
            if self.calls <= 6:
                raise GEOSException("TopologyException: requires buffer(0)")
            return real_union_all(items, grid_size=grid_size)

    flaky = _FailUntilBuffered()
    buffered_result = vector_structure.safe_union_geometries(
        geoms,
        context="buffer_zero_test",
        respect_uniform_precision=True,
        union_all_fn=flaky,
        unary_union_fn=real_unary_union,
    )
    assert not buffered_result.is_empty
    assert buffered_result.is_valid
    assert flaky.calls > 6


def test_safe_union_polygonal_only_drops_degenerate_1d_remnants() -> None:
    """polygonal_only=True must strip 0D/1D remnants and never leak LineString/MultiLineString."""
    from shapely.geometry import GeometryCollection, LineString, Point

    line_only = LineString([(0.0, 0.0), (10.0, 0.0)])
    point_only = Point(5.0, 5.0)
    valid_square = Polygon([(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)])
    mixed = GeometryCollection([valid_square, line_only, point_only])

    only_lines = vector_structure.safe_union_geometries(
        [line_only, point_only],
        context="degenerate_1d",
        polygonal_only=True,
    )
    assert only_lines.is_empty

    cleaned = vector_structure.safe_union_geometries(
        [mixed, line_only],
        context="mixed_1d_2d",
        polygonal_only=True,
    )
    assert cleaned.geom_type in {"Polygon", "MultiPolygon"}
    assert cleaned.area == pytest.approx(16.0, abs=1e-6)


def test_vector_glb_preview_guards_pixel_and_coverage_union_against_geos_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """vector_glb_preview union sites must handle GEOSException without crashing."""
    import numpy as np
    from core.pipeline import vector_glb_preview as glb_preview

    def _boom_union(*_args, **_kwargs):
        raise GEOSException("TopologyException: preview union failure")

    # Pixel extraction path must degrade cleanly to None instead of propagating GEOSException.
    monkeypatch.setattr(glb_preview, "safe_union_geometries", _boom_union)
    monkeypatch.setattr(
        glb_preview,
        "_get_preview_mask_polygonizer",
        lambda: lambda _mask, **_kw: [
            ({"type": "Polygon", "coordinates": [[(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)]]}, 1)
        ],
    )
    mask = np.ones((2, 2), dtype=bool)
    component = Polygon([(0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0)])
    assert glb_preview._polygonize_preview_classification(
        mask, component=component, x_offset=0, y_offset=0, coord_scale=1.0,
    ) is None


def test_coalesce_unmerged_slabs_parallel_matches_serial_union_bytes(monkeypatch):
    import numpy as np

    slabs = {
        "Red": {
            "mat_id": 1,
            "slabs": [
                {"geometry": shapely.box(0, 0, 2, 2), "z_offset": 0.0, "height": 0.08},
                {"geometry": shapely.box(1, 1, 3, 3), "z_offset": 0.0, "height": 0.08},
                {"geometry": shapely.box(4, 0, 5, 1), "z_offset": 0.08, "height": 0.08},
                {"geometry": shapely.box(4, 1, 6, 2), "z_offset": 0.08, "height": 0.08},
            ],
        }
    }
    monkeypatch.setattr(
        "core.system_capacity.get_effective_cpu_capacity",
        lambda: SimpleNamespace(effective_cpu_count=1),
    )
    serial = vector_engine._coalesce_unmerged_slabs(slabs)
    monkeypatch.setattr(
        "core.system_capacity.get_effective_cpu_capacity",
        lambda: SimpleNamespace(effective_cpu_count=4),
    )
    parallel = vector_engine._coalesce_unmerged_slabs(slabs)
    assert list(serial) == list(parallel) == ["Red"]
    assert len(serial["Red"]["slabs"]) == len(parallel["Red"]["slabs"]) == 2
    for left, right in zip(serial["Red"]["slabs"], parallel["Red"]["slabs"], strict=True):
        assert left["z_offset"] == right["z_offset"]
        assert left["height"] == right["height"]
        np.testing.assert_array_equal(
            shapely.get_coordinates(left["geometry"]),
            shapely.get_coordinates(right["geometry"]),
        )
