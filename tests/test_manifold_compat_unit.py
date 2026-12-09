"""Unit tests for manifold3d 3.x / 4.x compatibility helpers."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
import shapely
from shapely.geometry import Polygon

from core import manifold_compat
from core.errors import CloisonneSolidError


def test_cross_section_helpers_dispatch_v3_and_v4_apis() -> None:
    calls: list[tuple] = []

    class FakeCrossSectionV3:
        def __init__(self, contours, fill_rule=None):
            calls.append(("v3_init", contours, fill_rule))

        @staticmethod
        def compose(sections):
            calls.append(("v3_compose", list(sections)))
            return "v3_composed"

    m3d_v3 = SimpleNamespace(
        CrossSection=FakeCrossSectionV3,
        FillRule=SimpleNamespace(EvenOdd="EO", Positive="POS"),
        OpType=SimpleNamespace(Add="ADD"),
    )
    assert isinstance(manifold_compat.cross_section_even_odd(m3d_v3, ["c"]), FakeCrossSectionV3)
    assert isinstance(manifold_compat.cross_section_positive(m3d_v3, ["c"]), FakeCrossSectionV3)
    assert manifold_compat.compose_cross_sections(m3d_v3, ["s1", "s2"]) == "v3_composed"
    assert calls == [
        ("v3_init", ["c"], "EO"),
        ("v3_init", ["c"], "POS"),
        ("v3_compose", ["s1", "s2"]),
    ]

    calls.clear()

    class FakeCrossSectionV4:
        def __init__(self, contours):
            calls.append(("v4_init", contours))

        @staticmethod
        def even_odd(contours):
            calls.append(("v4_even_odd", contours))
            return "v4_eo"

        @staticmethod
        def batch_boolean(sections, op):
            calls.append(("v4_batch_boolean", list(sections), op))
            return "v4_unioned"

    m3d_v4 = SimpleNamespace(
        CrossSection=FakeCrossSectionV4,
        OpType=SimpleNamespace(Add="ADD"),
    )
    assert manifold_compat.cross_section_even_odd(m3d_v4, ["c"]) == "v4_eo"
    assert isinstance(manifold_compat.cross_section_positive(m3d_v4, ["c"]), FakeCrossSectionV4)
    assert manifold_compat.compose_cross_sections(m3d_v4, ["s1", "s2"]) == "v4_unioned"
    assert calls == [
        ("v4_even_odd", ["c"]),
        ("v4_init", ["c"]),
        ("v4_batch_boolean", ["s1", "s2"], "ADD"),
    ]


def test_compose_manifolds_dispatches_v3_and_v4_apis() -> None:
    class FakeManifoldV3:
        @staticmethod
        def compose(manifolds):
            return ("composed", list(manifolds))

    class FakeManifoldV4:
        @staticmethod
        def batch_boolean(manifolds, op):
            return ("batch", list(manifolds), op)

    m3d_v3 = SimpleNamespace(Manifold=FakeManifoldV3, OpType=SimpleNamespace(Add="ADD"))
    m3d_v4 = SimpleNamespace(Manifold=FakeManifoldV4, OpType=SimpleNamespace(Add="ADD"))
    assert manifold_compat.compose_manifolds(m3d_v3, ["m1", "m2"]) == ("composed", ["m1", "m2"])
    assert manifold_compat.compose_manifolds(m3d_v4, ["m1", "m2"]) == ("batch", ["m1", "m2"], "ADD")


def test_manifold_error_types_and_remove_degenerates() -> None:
    class FakeError(Exception):
        pass

    assert manifold_compat.manifold_error_types(SimpleNamespace()) == ()
    assert manifold_compat.manifold_error_types(SimpleNamespace(ManifoldError=FakeError)) == (FakeError,)

    sentinel = object()
    assert manifold_compat.remove_degenerate_triangles(sentinel) is sentinel

    cleaned = SimpleNamespace(remove_degenerates=lambda: "clean")
    assert manifold_compat.remove_degenerate_triangles(cleaned) == "clean"


def test_cloisonne_wire_solid_retries_double_precision_when_manifold_error_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import manifold3d as m3d

    from core import cloisonne_mesh

    class FakeManifoldError(Exception):
        def __init__(self, code):
            super().__init__(str(code))
            self.code = code

    precisions: list[float] = []

    def fake_bevel_solid(shape, _height, _bevel):
        precision = shapely.get_precision(shape)
        precisions.append(precision)
        if precision > 0:
            raise FakeManifoldError(m3d.Error.NotManifold)
        return "double_precision_solid"

    monkeypatch.setattr(cloisonne_mesh, "_bevel_solid", fake_bevel_solid)
    monkeypatch.setattr(cloisonne_mesh, "manifold_error_types", lambda _m3d: (FakeManifoldError,))

    shape = shapely.set_precision(Polygon([(0, 0), (2, 0), (2, 2), (0, 2)]), 0.0001)
    assert cloisonne_mesh._wire_solid(shape, 0.8, 0.06) == "double_precision_solid"
    assert precisions == [0.0001, 0.0]

    def always_fail_bevel(_shape, _height, _bevel):
        raise FakeManifoldError(m3d.Error.NotManifold)

    monkeypatch.setattr(cloisonne_mesh, "_bevel_solid", always_fail_bevel)
    with pytest.raises(CloisonneSolidError, match="NotManifold"):
        cloisonne_mesh._wire_solid(shape, 0.8, 0.06)


def test_real_v2_extrude_produces_watertight_mesh() -> None:
    from core.pipeline import s11_glb_preview as s11

    mask = np.zeros((12, 12), dtype=bool)
    mask[2:10, 2:10] = True
    mask[4:8, 4:8] = False
    mesh = s11._build_color_extruded_mesh_v2(
        mask, height=12, total_layers=4, rgba=np.array([255, 0, 0, 255], dtype=np.uint8)
    )
    assert mesh is not None
    assert mesh.is_watertight
    assert mesh.volume == pytest.approx(float(mask.sum() * 4), rel=1e-6)
