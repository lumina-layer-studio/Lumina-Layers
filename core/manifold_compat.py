"""Compatibility helpers spanning manifold3d 3.x and 4.x APIs.

Callers pass the already-imported ``manifold3d`` module so optional lazy-import
boundaries (such as ``core.pipeline.s11_glb_preview``) remain intact.
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def cross_section_even_odd(m3d: Any, contours: Sequence[Any]) -> Any:
    """Build a 2D CrossSection using the even-odd fill rule."""
    even_odd = getattr(m3d.CrossSection, "even_odd", None)
    if even_odd is not None:
        return even_odd(contours)
    return m3d.CrossSection(contours, m3d.FillRule.EvenOdd)


def cross_section_positive(m3d: Any, contours: Sequence[Any]) -> Any:
    """Build a 2D CrossSection using the positive fill rule."""
    fill_rule = getattr(m3d, "FillRule", None)
    if fill_rule is not None:
        return m3d.CrossSection(contours, fill_rule.Positive)
    return m3d.CrossSection(contours)


def compose_cross_sections(m3d: Any, sections: Sequence[Any]) -> Any:
    """Union multiple 2D CrossSections on both manifold3d 3.x and 4.x."""
    compose = getattr(m3d.CrossSection, "compose", None)
    if compose is not None:
        return compose(sections)
    return m3d.CrossSection.batch_boolean(sections, m3d.OpType.Add)


def compose_manifolds(m3d: Any, manifolds: Sequence[Any]) -> Any:
    """Combine multiple Manifolds on both manifold3d 3.x and 4.x."""
    compose = getattr(m3d.Manifold, "compose", None)
    if compose is not None:
        return compose(manifolds)
    return m3d.Manifold.batch_boolean(manifolds, m3d.OpType.Add)


def manifold_error_types(m3d: Any) -> tuple[type[BaseException], ...]:
    """Return the runtime ManifoldError exception tuple when present (4.x+)."""
    err = getattr(m3d, "ManifoldError", None)
    if isinstance(err, type) and issubclass(err, BaseException):
        return (err,)
    return ()


def remove_degenerate_triangles(solid: Any) -> Any:
    """Collapse degenerate triangles after Mesh64 ingest (4.x explicit opt-in)."""
    remove = getattr(solid, "remove_degenerates", None)
    if callable(remove):
        return remove()
    return solid
