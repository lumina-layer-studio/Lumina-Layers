from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from core.manifold_compat import remove_degenerate_triangles
from core.model_surface.cleanup import (
    ClosedShellAnalysis,
    _mesh_geometry_fingerprint,
    analyze_closed_shells,
    analyze_closed_shells_for_validation,
)
from core.model_surface.types import (
    MODEL_SURFACE_FATAL_ERRORS,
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

_PREPARED_BOOLEAN_CACHE_KEY = "_lumina_prepared_boolean_mesh"
_REBUILT_GROUP_FACE_RANGES_KEY = "_lumina_rebuilt_group_face_ranges"


def _retriangulate_collinear_faces(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    """Split the neighbor of a flat triangle at its existing middle vertex.

    Manifold can retain collinear faces at Boolean seams. Swapping their long
    edge preserves the surface, vertex positions and oriented outer boundary;
    deleting those faces independently would leave a hole or a T-junction.
    """
    import trimesh

    vertices = np.asarray(mesh.vertices)
    faces = np.asarray(mesh.faces).copy()
    pending = set(np.flatnonzero(mesh.area_faces == 0.0).tolist())
    while pending:
        progressed = False
        for index in sorted(pending):
            triangle = faces[index]
            points = vertices[triangle]
            edge_lengths = np.sum(
                (points - np.roll(points, -1, axis=0)) ** 2, axis=1,
            )
            edge = int(np.argmax(edge_lengths))
            first, second, middle = np.roll(triangle, -edge)
            neighbors = np.flatnonzero(
                np.any(faces == first, axis=1) & np.any(faces == second, axis=1)
            )
            if len(neighbors) != 2:
                raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
            neighbor = int(neighbors[0] if neighbors[1] == index else neighbors[1])
            if neighbor in pending:
                continue
            opposite = faces[neighbor][~np.isin(faces[neighbor], [first, second])]
            if len(opposite) != 1:
                raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
            tip = int(opposite[0])
            # An existing middle-to-tip edge would create a non-manifold seam.
            if np.any(
                np.any(faces == middle, axis=1) & np.any(faces == tip, axis=1)
            ):
                continue
            replacement = np.asarray([(second, middle, tip), (middle, first, tip)])
            triangles = vertices[replacement]
            normals = np.cross(
                triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0],
            )
            old = vertices[faces[neighbor]]
            old_normal = np.cross(old[1] - old[0], old[2] - old[0])
            if np.any(normals @ old_normal <= 0.0):
                continue
            faces[index], faces[neighbor] = replacement
            pending.remove(index)
            progressed = True
        if not progressed:
            candidate = trimesh.Trimesh(vertices, faces, process=False)
            if candidate.is_volume and candidate.is_watertight:
                return candidate
            raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
    return trimesh.Trimesh(vertices, faces, process=False)


def prepare_surface_base_for_export(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    """Finalize the Boolean base after every model/print transform.

    Quantize once to the writer's coordinates, then let Manifold contract
    collapsed edges while preserving the closed solid. Use Mesh64 for that
    topology operation, then retriangulate any remaining collinear seams.
    No independent triangle filtering or wider geometric tolerance is used.
    """
    import trimesh

    vertices = np.asarray(mesh.vertices, dtype=np.float32).astype(np.float64)
    if not np.all(np.isfinite(vertices)):
        raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
    result = trimesh.Trimesh(vertices, mesh.faces, process=False)
    if np.any(result.area_faces == 0.0):
        try:
            import manifold3d as m3d

            solid = remove_degenerate_triangles(
                m3d.Manifold(m3d.Mesh64(
                    vertices,
                    np.asarray(mesh.faces, dtype=np.uint64),
                ))
            )
            if solid.status() != m3d.Error.NoError or solid.is_empty():
                raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
            data = solid.to_mesh64()
            result = trimesh.Trimesh(
                np.asarray(data.vert_properties)[:, :3],
                np.asarray(data.tri_verts),
                process=False,
            )
        except ModelSurfaceError:
            raise
        except MODEL_SURFACE_FATAL_ERRORS:
            raise
        except Exception as exc:
            raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED) from exc

        if np.any(result.area_faces == 0.0):
            result = _retriangulate_collinear_faces(result)

    if (
        not np.array_equal(
            result.vertices, result.vertices.astype(np.float32).astype(np.float64),
        )
        or (np.any(result.area_faces == 0.0) and not result.is_volume)
    ):
        raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
    validate_model_surface_mesh_for_boolean(result)
    result.metadata.update(mesh.metadata)
    # The base has one material/color; its face count may change on contraction.
    result.visual.face_colors = mesh.visual.main_color
    return result


def validate_model_surface_mesh_for_boolean(
    mesh: trimesh.Trimesh,
    *,
    _fingerprint: tuple[tuple[int, ...], tuple[int, ...], bytes] | None = None,
) -> None:
    """Validate that a model-surface mesh is safe for solid booleans.

    验证模型覆面网格能否安全参与实体布尔运算。

    Args:
        mesh: Triangle mesh to validate.
            待验证的三角网格。

    Raises:
        ModelSurfaceError: If the mesh is open, empty, inconsistently wound,
            or does not represent a volume.
            当网格开放、为空、绕序不一致或不构成实体时抛出。
    """

    import trimesh

    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
        raise ModelSurfaceError(MODEL_SURFACE_MESH_NOT_VOLUME)
    if not mesh.is_watertight:
        raise ModelSurfaceError(MODEL_SURFACE_MESH_NOT_WATERTIGHT)
    if not mesh.is_winding_consistent or not mesh.is_volume:
        raise ModelSurfaceError(MODEL_SURFACE_MESH_NOT_VOLUME)
    if _fingerprint is not None:
        analysis = analyze_closed_shells(mesh, _fingerprint=_fingerprint)
        shell_status = analysis.status
    else:
        shell_status, _has_intersecting_positive = analyze_closed_shells_for_validation(mesh)
    if shell_status == "not_watertight":
        raise ModelSurfaceError(MODEL_SURFACE_MESH_NOT_WATERTIGHT)
    if shell_status != "ok":
        raise ModelSurfaceError(MODEL_SURFACE_MESH_NOT_VOLUME)


def _extract_submesh_for_faces(
    vertices: np.ndarray,
    faces: np.ndarray,
    face_indices: np.ndarray,
) -> trimesh.Trimesh:
    import trimesh

    selected_faces = faces[face_indices]
    referenced, inverse = np.unique(selected_faces.reshape(-1), return_inverse=True)
    local_faces = inverse.reshape((-1, 3))
    return trimesh.Trimesh(
        vertices=vertices[referenced].copy(),
        faces=local_faces,
        process=False,
    )


def prepare_model_surface_mesh_for_boolean_with_face_map(
    mesh: trimesh.Trimesh,
    *,
    _take_ownership: bool = False,
    _analysis: ClosedShellAnalysis | None = None,
    _fingerprint: tuple[tuple[int, ...], tuple[int, ...], bytes] | None = None,
) -> tuple[trimesh.Trimesh, np.ndarray | None]:
    """Prepare a validated mesh for booleans, unioning ONLY intersecting groups.

    Non-intersecting groups (including hollow boxes with cavity shells and
    disjoint stacked plates) keep their exact original boundary triangles and
    are mapped 1:1 in the returned ``face_map`` (rebuilt intersecting-group
    faces map to ``-1``; ``None`` means the mesh was untouched with identity map).
    """

    import trimesh

    if _analysis is None:
        validate_model_surface_mesh_for_boolean(mesh)
        analysis = analyze_closed_shells(mesh, _fingerprint=_fingerprint)
    else:
        if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
            raise ModelSurfaceError(MODEL_SURFACE_MESH_NOT_VOLUME)
        if not mesh.is_watertight:
            raise ModelSurfaceError(MODEL_SURFACE_MESH_NOT_WATERTIGHT)
        if not mesh.is_winding_consistent or not mesh.is_volume:
            raise ModelSurfaceError(MODEL_SURFACE_MESH_NOT_VOLUME)
        if _analysis.status == "not_watertight":
            raise ModelSurfaceError(MODEL_SURFACE_MESH_NOT_WATERTIGHT)
        if _analysis.status != "ok":
            raise ModelSurfaceError(MODEL_SURFACE_MESH_NOT_VOLUME)
        analysis = _analysis

    if not analysis.any_needs_union:
        return (mesh if _take_ownership else mesh.copy()), None

    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    face_map = np.full(len(faces), -1, dtype=np.int64)

    untouched_chunks: list[np.ndarray] = []
    for group in analysis.groups:
        if not group.needs_union:
            for shell_idx in group.shell_indices:
                untouched_chunks.append(analysis.components[shell_idx])

    result_parts: list[trimesh.Trimesh] = []
    face_offset = 0
    if untouched_chunks:
        untouched_indices = np.sort(np.concatenate(untouched_chunks))
        untouched_mesh = _extract_submesh_for_faces(vertices, faces, untouched_indices)
        face_map[untouched_indices] = np.arange(len(untouched_indices), dtype=np.int64)
        result_parts.append(untouched_mesh)
        face_offset += len(untouched_mesh.faces)

    rebuilt_group_ranges: dict[int, tuple[int, int]] = {}
    for group in analysis.groups:
        if not group.needs_union:
            continue
        group_parts = [
            _extract_submesh_for_faces(vertices, faces, analysis.components[shell_idx])
            for shell_idx in group.shell_indices
        ]
        try:
            unioned = trimesh.boolean.union(group_parts, engine="manifold")
        except MODEL_SURFACE_FATAL_ERRORS:
            raise
        except Exception as exc:
            raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED) from exc
        if not isinstance(unioned, trimesh.Trimesh) or not unioned.is_volume:
            raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
        start_face = face_offset
        end_face = face_offset + len(unioned.faces)
        face_offset = end_face
        for shell_idx in group.shell_indices:
            rebuilt_group_ranges[int(shell_idx)] = (start_face, end_face)
        result_parts.append(unioned)

    if len(result_parts) == 1:
        result = result_parts[0]
    else:
        result = trimesh.util.concatenate(result_parts)
    if not isinstance(result, trimesh.Trimesh) or not result.is_volume:
        raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)

    result.metadata.update(
        {
            k: v
            for k, v in (mesh.metadata or {}).items()
            if k not in {_PREPARED_BOOLEAN_CACHE_KEY, _REBUILT_GROUP_FACE_RANGES_KEY}
        }
    )
    result.metadata[_REBUILT_GROUP_FACE_RANGES_KEY] = rebuilt_group_ranges
    return result, face_map


def get_prepared_boolean_mesh_with_face_map(
    mesh: trimesh.Trimesh,
    *,
    _analysis: ClosedShellAnalysis | None = None,
    _fingerprint: tuple[tuple[int, ...], tuple[int, ...], bytes] | None = None,
) -> tuple[trimesh.Trimesh, np.ndarray | None]:
    """Return a cached read-only boolean-prepared mesh and face map for ``mesh``.

    Repeated callers (candidate listing, footprint clipping, thickness ray
    probing) reuse the exact same local-union result keyed by geometry digest.
    """

    import trimesh

    metadata = mesh.metadata
    fingerprint = (
        _fingerprint if _fingerprint is not None else _mesh_geometry_fingerprint(mesh)
    )
    if isinstance(metadata, dict):
        cached = metadata.get(_PREPARED_BOOLEAN_CACHE_KEY)
        if (
            isinstance(cached, tuple)
            and len(cached) == 3
            and cached[0] == fingerprint
            and isinstance(cached[1], trimesh.Trimesh)
        ):
            return cached[1], cached[2]

    prepared, face_map = prepare_model_surface_mesh_for_boolean_with_face_map(
        mesh,
        _analysis=_analysis,
        _fingerprint=fingerprint,
    )
    if isinstance(metadata, dict):
        metadata[_PREPARED_BOOLEAN_CACHE_KEY] = (fingerprint, prepared, face_map)
    return prepared, face_map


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
