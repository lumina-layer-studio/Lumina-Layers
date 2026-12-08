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
