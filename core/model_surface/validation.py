from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict

import numpy as np

from core.model_surface.cleanup import (
    ClosedShellAnalysis,
    _mesh_geometry_fingerprint,
    analyze_closed_shells,
)
from core.model_surface.types import (
    MODEL_SURFACE_SELECTION_TOO_COMPLEX,
    ModelSurfaceError,
)

if TYPE_CHECKING:
    import trimesh

MODEL_SURFACE_MESH_NOT_WATERTIGHT = "model_surface_mesh_not_watertight"
MODEL_SURFACE_MESH_NOT_VOLUME = "model_surface_mesh_not_volume"
MODEL_SURFACE_EMPTY_GEOMETRY = "model_surface_empty_geometry"
MODEL_SURFACE_INVALID_FILE = "model_surface_invalid_file"
MODEL_SURFACE_THICKNESS_UNKNOWN = "model_surface_thickness_unknown"
MODEL_SURFACE_INSUFFICIENT_THICKNESS = "model_surface_insufficient_thickness"
MODEL_SURFACE_BOOLEAN_FAILED = "model_surface_boolean_failed"
MODEL_SURFACE_NO_PLANAR_REGION = "model_surface_no_planar_region"
MODEL_SURFACE_AREA_TOO_SMALL = "model_surface_area_too_small"
MODEL_SURFACE_INVALID_FACE_INDEX = "model_surface_invalid_face_index"
MODEL_SURFACE_MULTI_ISLAND_UNSUPPORTED = "model_surface_multi_island_unsupported"
MODEL_SURFACE_CONCAVITY_UNSUPPORTED = "model_surface_concavity_unsupported"

_REBUILT_GROUP_FACE_RANGES_KEY = "_lumina_rebuilt_group_face_ranges"


class SurfaceMeshInspection(TypedDict):
    finite: bool
    face_count: int
    watertight: bool
    consistent: bool
    volume_mm3: float
    zero_area_faces: int


def inspect_surface_mesh(mesh: trimesh.Trimesh) -> SurfaceMeshInspection:
    """Report quality independently of export policy, including harmless seam slivers."""
    finite = bool(np.isfinite(mesh.vertices).all())
    return {
        "finite": finite,
        "face_count": len(mesh.faces),
        "watertight": bool(mesh.is_watertight),
        "consistent": bool(mesh.is_winding_consistent),
        "volume_mm3": float(mesh.volume) if finite and len(mesh.faces) else 0.0,
        "zero_area_faces": int(np.count_nonzero(mesh.area_faces == 0)) if finite else 0,
    }


def assert_exportable_surface_mesh(mesh: trimesh.Trimesh) -> None:
    """Check closure and volume at writer precision without altering shared seam topology."""
    import trimesh

    with np.errstate(over="ignore"):
        vertices = np.asarray(mesh.vertices, dtype=np.float32)
    if not len(mesh.faces) or not np.isfinite(vertices).all():
        raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
    written = trimesh.Trimesh(vertices, mesh.faces, process=False)
    if np.any(written.extents <= 0):
        raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
    quality = inspect_surface_mesh(written)
    if (
        not quality["watertight"]
        or not quality["consistent"]
        or not np.isfinite(quality["volume_mm3"])
        or quality["volume_mm3"] <= 1e-9
    ):
        raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)


def prepare_surface_base_for_export(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    """Compatibility entry point for callers expecting the validated base."""
    assert_exportable_surface_mesh(mesh)
    return mesh


def validate_model_surface_mesh_for_boolean(
    mesh: trimesh.Trimesh,
    *,
    _fingerprint: tuple[tuple[int, ...], tuple[int, ...], bytes] | None = None,
) -> None:
    import trimesh

    if not isinstance(mesh, trimesh.Trimesh) or not len(mesh.faces) or not np.isfinite(mesh.vertices).all():
        raise ModelSurfaceError(MODEL_SURFACE_MESH_NOT_VOLUME)
    analysis = analyze_closed_shells(mesh, _fingerprint=_fingerprint)
    if analysis.status == "not_watertight":
        raise ModelSurfaceError(MODEL_SURFACE_MESH_NOT_WATERTIGHT)
    if analysis.status != "ok":
        raise ModelSurfaceError(MODEL_SURFACE_MESH_NOT_VOLUME)


def prepare_model_surface_mesh_for_boolean_with_face_map(
    mesh: trimesh.Trimesh,
    *,
    _take_ownership: bool = False,
    _analysis: ClosedShellAnalysis | None = None,
    _fingerprint: tuple[tuple[int, ...], tuple[int, ...], bytes] | None = None,
) -> tuple[trimesh.Trimesh, np.ndarray | None]:
    """Replace only overlapping groups. Original triangles retain a one-to-one map."""
    import trimesh

    fingerprint = _fingerprint or _mesh_geometry_fingerprint(mesh)
    if _analysis is None:
        validate_model_surface_mesh_for_boolean(mesh, _fingerprint=fingerprint)
    analysis = _analysis or analyze_closed_shells(mesh, _fingerprint=fingerprint)
    if not analysis.any_needs_union:
        return (mesh if _take_ownership else mesh.copy()), None

    keep = np.ones(len(mesh.faces), dtype=bool)
    for group, _ in analysis.replacements:
        for idx in group:
            keep[analysis.components[idx]] = False
    offset = int(keep.sum())
    face_map = np.full(len(keep), -1, dtype=np.int64)
    face_map[keep] = np.arange(offset)
    parts = []
    if offset:
        untouched = trimesh.Trimesh(mesh.vertices, mesh.faces[keep], process=False)
        untouched.remove_unreferenced_vertices()
        parts.append(untouched)
    ranges = {}
    for group, rebuilt in analysis.replacements:
        end = offset + len(rebuilt.faces)
        for idx in group:
            ranges[idx] = (offset, end)
        parts.append(rebuilt)
        offset = end

    result = trimesh.util.concatenate(parts)
    if not result.is_volume:
        raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
    result.metadata.update(mesh.metadata)
    result.metadata[_REBUILT_GROUP_FACE_RANGES_KEY] = ranges
    return result, face_map


def get_prepared_boolean_mesh_with_face_map(
    mesh: trimesh.Trimesh,
    *,
    _analysis: ClosedShellAnalysis | None = None,
    _fingerprint: tuple[tuple[int, ...], tuple[int, ...], bytes] | None = None,
) -> tuple[trimesh.Trimesh, np.ndarray | None]:
    """Reuse cached local CSG results for read-only footprint queries."""
    return prepare_model_surface_mesh_for_boolean_with_face_map(
        mesh, _take_ownership=True, _analysis=_analysis, _fingerprint=_fingerprint,
    )


def prepare_model_surface_mesh_for_boolean(
    mesh: trimesh.Trimesh,
    *,
    _take_ownership: bool = False,
) -> trimesh.Trimesh:
    """Return a validated volume mesh for model-surface booleans.

    返回经验证、可用于模型覆面布尔运算的实体网格。仅对真实相交的正体积壳组
    执行局部布尔求并，保持无关独立实体与空腔壳的原始几何边界。
    """

    result, _face_map = prepare_model_surface_mesh_for_boolean_with_face_map(
        mesh,
        _take_ownership=_take_ownership,
    )
    return result
