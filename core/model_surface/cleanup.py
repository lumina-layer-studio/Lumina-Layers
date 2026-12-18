from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
from scipy.spatial import cKDTree
import trimesh

DEFAULT_VERTEX_WELD_TOLERANCE_MM = 1e-4
DEFAULT_DEGENERATE_AREA_EPS_MM2 = 1e-10


@dataclass(frozen=True)
class MeshCleanupReport:
    """Non-destructive topology cleanup summary for an uploaded 3D mesh.

    上传三维网格的无损拓扑清洗摘要。
    """

    welded_vertices: int = 0
    removed_degenerate_faces: int = 0
    repaired_winding: bool = False

    @property
    def modified(self) -> bool:
        return (
            self.welded_vertices > 0
            or self.removed_degenerate_faces > 0
            or self.repaired_winding
        )

    def to_public_dict(self) -> dict[str, Any]:
        return asdict(self)


def clean_model_surface_mesh(
    mesh: trimesh.Trimesh,
    *,
    weld_tolerance_mm: float = DEFAULT_VERTEX_WELD_TOLERANCE_MM,
    degenerate_area_eps_mm2: float = DEFAULT_DEGENERATE_AREA_EPS_MM2,
) -> tuple[trimesh.Trimesh, MeshCleanupReport]:
    """Weld near-duplicate vertices, drop degenerate slivers, and repair winding.

    通过空间近邻焊接重复顶点、剔除零面积退化三角并修复不一致绕序，
    在不破坏物理尺寸与有效几何边界的前提下提升真实模型的选面与布尔稳健性。
    """

    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if vertices.size == 0 or faces.size == 0:
        return mesh, MeshCleanupReport()

    welded_vertices_count = 0
    if weld_tolerance_mm > 0.0 and len(vertices) > 1:
        vertices, faces, welded_vertices_count = _weld_close_vertices(
            vertices,
            faces,
            tolerance_mm=float(weld_tolerance_mm),
        )

    faces, removed_degenerate_faces = _remove_degenerate_faces(
        vertices,
        faces,
        area_eps_mm2=float(degenerate_area_eps_mm2),
    )

    if len(faces) == 0:
        cleaned = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
        cleaned.metadata.update(mesh.metadata or {})
        return cleaned, MeshCleanupReport(
            welded_vertices=welded_vertices_count,
            removed_degenerate_faces=removed_degenerate_faces,
            repaired_winding=False,
        )

    vertices, faces = _compact_referenced_vertices(vertices, faces)
    cleaned = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
    cleaned.metadata.update(mesh.metadata or {})

    cleaned, repaired_winding = _repair_winding_if_needed(cleaned)
    return cleaned, MeshCleanupReport(
        welded_vertices=welded_vertices_count,
        removed_degenerate_faces=removed_degenerate_faces,
        repaired_winding=repaired_winding,
    )


def _weld_close_vertices(
    vertices: np.ndarray,
    faces: np.ndarray,
    *,
    tolerance_mm: float,
) -> tuple[np.ndarray, np.ndarray, int]:
    """Merge vertices within Euclidean distance ``tolerance_mm`` using exact cluster means."""

    n_vertices = len(vertices)
    if not np.all(np.isfinite(vertices)):
        return vertices, faces, 0

    tree = cKDTree(vertices)
    pairs = tree.query_pairs(r=tolerance_mm, output_type="ndarray")
    if len(pairs) == 0:
        return vertices, faces, 0

    parent = np.arange(n_vertices, dtype=np.int64)

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = int(parent[node])
        return node

    for left, right in pairs:
        root_left = find(int(left))
        root_right = find(int(right))
        if root_left != root_right:
            if root_left < root_right:
                parent[root_right] = root_left
            else:
                parent[root_left] = root_right

    roots = np.empty(n_vertices, dtype=np.int64)
    for index in range(n_vertices):
        roots[index] = find(index)

    unique_roots, inverse = np.unique(roots, return_inverse=True)
    merged_count = int(n_vertices - len(unique_roots))
    if merged_count <= 0:
        return vertices, faces, 0

    # Compute exact centroid of each welded cluster so geometry does not drift.
    counts = np.bincount(inverse, minlength=len(unique_roots)).astype(np.float64)
    new_vertices = np.zeros((len(unique_roots), 3), dtype=np.float64)
    for axis in range(3):
        new_vertices[:, axis] = np.bincount(
            inverse,
            weights=vertices[:, axis],
            minlength=len(unique_roots),
        ) / counts

    new_faces = inverse[faces]
    return new_vertices, new_faces, merged_count


def _remove_degenerate_faces(
    vertices: np.ndarray,
    faces: np.ndarray,
    *,
    area_eps_mm2: float,
) -> tuple[np.ndarray, int]:
    """Drop triangles with repeated vertices or near-zero area."""

    if len(faces) == 0:
        return faces, 0

    non_collapsed = (
        (faces[:, 0] != faces[:, 1])
        & (faces[:, 1] != faces[:, 2])
        & (faces[:, 2] != faces[:, 0])
    )
    triangles = vertices[faces]
    cross = np.cross(
        triangles[:, 1] - triangles[:, 0],
        triangles[:, 2] - triangles[:, 0],
    )
    twice_area = np.linalg.norm(cross, axis=1)
    valid = non_collapsed & np.isfinite(twice_area) & (twice_area > 2.0 * area_eps_mm2)
    removed = int(len(faces) - np.count_nonzero(valid))
    if removed == 0:
        return faces, 0
    return faces[valid], removed


def _compact_referenced_vertices(
    vertices: np.ndarray,
    faces: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    referenced, inverse = np.unique(faces.reshape(-1), return_inverse=True)
    if len(referenced) == len(vertices):
        return vertices, faces
    return vertices[referenced], inverse.reshape((-1, 3))


def _repair_winding_if_needed(
    mesh: trimesh.Trimesh,
) -> tuple[trimesh.Trimesh, bool]:
    """Fix inconsistent triangle winding or inverted outward volume without harming valid solids."""

    needs_winding = not bool(mesh.is_winding_consistent)
    needs_inversion = bool(mesh.is_watertight) and bool(mesh.is_winding_consistent) and float(mesh.volume) < 0.0
    if not needs_winding and not needs_inversion:
        return mesh, False

    was_watertight = bool(mesh.is_watertight)
    was_consistent = bool(mesh.is_winding_consistent)
    old_volume = float(mesh.volume) if was_watertight and was_consistent else None

    candidate = mesh.copy()
    try:
        if needs_winding:
            trimesh.repair.fix_winding(candidate)
            trimesh.repair.fix_normals(candidate, multibody=True)
        elif needs_inversion:
            trimesh.repair.fix_inversion(candidate, multibody=True)
    except Exception:
        return mesh, False

    if was_watertight and not candidate.is_watertight:
        return mesh, False
    if needs_winding and candidate.is_winding_consistent:
        if candidate.is_watertight and float(candidate.volume) < 0.0:
            try:
                trimesh.repair.fix_inversion(candidate, multibody=True)
            except Exception:
                pass
        candidate.metadata.update(mesh.metadata or {})
        return candidate, True
    if needs_inversion and candidate.is_winding_consistent and float(candidate.volume) > 0.0:
        candidate.metadata.update(mesh.metadata or {})
        return candidate, True
    if old_volume is not None and float(candidate.volume) > old_volume:
        candidate.metadata.update(mesh.metadata or {})
        return candidate, True
    return mesh, False
