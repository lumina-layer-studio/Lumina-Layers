from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
import hashlib
from typing import TYPE_CHECKING, Any, Iterator

import numpy as np
from scipy.spatial import cKDTree

from core.model_surface.types import (
    MODEL_SURFACE_FATAL_ERRORS,
    MODEL_SURFACE_SELECTION_TOO_COMPLEX,
    ModelSurfaceError,
)

if TYPE_CHECKING:
    import trimesh

DEFAULT_VERTEX_WELD_TOLERANCE_MM = 1e-4
DEFAULT_DEGENERATE_AREA_EPS_MM2 = 1e-10
_MAX_WELD_NEIGHBOR_PAIRS = 200_000
_MAX_WELD_CLUSTER_SIZE = 32
_MAX_SHELL_INTERSECTION_PAIRS = 4_096
_MIN_SHELL_VOLUME_MM3 = 1e-9
_MIN_SHELL_THICKNESS_MM = 1e-9
_MIN_OVERLAP_VOLUME_MM3 = 1e-6
_SHELL_ANALYSIS_CACHE_KEY = "_lumina_closed_shell_analysis_cache"


@dataclass(frozen=True)
class ShellInteractionGroup:
    """Connected group of closed shells coupled by real volumetric overlap."""

    shell_indices: tuple[int, ...]
    has_partial_intersection: bool
    has_containment: bool
    has_failure: bool
    needs_union: bool


@dataclass(frozen=True)
class ClosedShellAnalysis:
    """Cached per-shell topology, containment depth, and local-union analysis."""

    status: str  # "ok" | "not_watertight" | "not_volume"
    components: tuple[np.ndarray, ...]
    signed_volumes: tuple[float, ...]
    depths: tuple[int | None, ...]
    groups: tuple[ShellInteractionGroup, ...]

    @property
    def any_needs_union(self) -> bool:
        return any(group.needs_union for group in self.groups)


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
    """Weld open-crack vertices, drop degenerate slivers, and repair winding.

    仅对开放裂缝边界执行有界近邻焊接、剔除零面积退化三角，并按内外壳奇偶包含关系
    修复不一致绕序，保护已闭合实体与内腔结构。
    """

    cleaned, report, _face_map = clean_model_surface_mesh_with_map(
        mesh,
        weld_tolerance_mm=weld_tolerance_mm,
        degenerate_area_eps_mm2=degenerate_area_eps_mm2,
    )
    return cleaned, report


def clean_model_surface_mesh_with_map(
    mesh: trimesh.Trimesh,
    *,
    weld_tolerance_mm: float = DEFAULT_VERTEX_WELD_TOLERANCE_MM,
    degenerate_area_eps_mm2: float = DEFAULT_DEGENERATE_AREA_EPS_MM2,
) -> tuple[trimesh.Trimesh, MeshCleanupReport, np.ndarray]:
    """Clean a mesh and return the mapping from original face index to cleaned face index.

    清洗网格并返回原面索引到清洗后面索引的映射（已删除退化面映射为 -1）。
    """

    import trimesh

    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    raw_face_count = len(faces)
    if vertices.size == 0 or raw_face_count == 0:
        return mesh, MeshCleanupReport(), np.arange(raw_face_count, dtype=np.int64)

    # First merge exact duplicate vertices (preserving face order) so boundary
    # detection sees true shared edges without moving any coordinate.
    vertices, faces = _merge_exact_duplicate_vertices(vertices, faces)

    welded_vertices_count = 0
    if weld_tolerance_mm > 0.0 and len(vertices) > 1:
        vertices, faces, welded_vertices_count = _weld_open_boundary_vertices(
            vertices,
            faces,
            tolerance_mm=float(weld_tolerance_mm),
            degenerate_area_eps_mm2=float(degenerate_area_eps_mm2),
        )

    faces, valid_face_mask, removed_degenerate_faces = _remove_degenerate_faces(
        vertices,
        faces,
        area_eps_mm2=float(degenerate_area_eps_mm2),
    )
    face_map = np.full(raw_face_count, -1, dtype=np.int64)
    kept_original_indices = np.flatnonzero(valid_face_mask)
    face_map[kept_original_indices] = np.arange(len(kept_original_indices), dtype=np.int64)

    if len(faces) == 0:
        cleaned = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
        cleaned.metadata.update(mesh.metadata or {})
        return (
            cleaned,
            MeshCleanupReport(
                welded_vertices=welded_vertices_count,
                removed_degenerate_faces=removed_degenerate_faces,
                repaired_winding=False,
            ),
            face_map,
        )

    vertices, faces = _compact_referenced_vertices(vertices, faces)
    cleaned = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
    cleaned.metadata.update(mesh.metadata or {})

    cleaned, repaired_winding = _repair_winding_if_needed(cleaned)
    return (
        cleaned,
        MeshCleanupReport(
            welded_vertices=welded_vertices_count,
            removed_degenerate_faces=removed_degenerate_faces,
            repaired_winding=repaired_winding,
        ),
        face_map,
    )


def _merge_exact_duplicate_vertices(
    vertices: np.ndarray,
    faces: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Deduplicate bit-identical vertices without changing face order or coordinates."""

    if len(vertices) <= 1 or not np.all(np.isfinite(vertices)):
        return vertices, faces
    # Canonicalize -0.0 to +0.0 before exact byte-level deduplication.
    normalized = np.where(vertices == 0.0, 0.0, vertices)
    contiguous = np.ascontiguousarray(normalized, dtype=np.float64)
    row_view = contiguous.view(
        np.dtype((np.void, contiguous.dtype.itemsize * contiguous.shape[1]))
    ).ravel()
    _, unique_indices, inverse = np.unique(
        row_view, return_index=True, return_inverse=True
    )
    if len(unique_indices) == len(vertices):
        return vertices, faces
    # Keep first-seen vertex ordering for deterministic geometry.
    order = np.argsort(unique_indices, kind="stable")
    remap = np.empty_like(order)
    remap[order] = np.arange(len(order), dtype=order.dtype)
    ordered_vertices = contiguous[unique_indices[order]]
    new_faces = remap[inverse[faces]]
    return ordered_vertices, new_faces


def _edge_incidence_counts(faces: np.ndarray) -> dict[tuple[int, int], int]:
    counts: dict[tuple[int, int], int] = {}
    for a, b, c in faces:
        ia, ib, ic = int(a), int(b), int(c)
        if ia == ib or ib == ic or ic == ia:
            continue
        for u, v in ((ia, ib), (ib, ic), (ic, ia)):
            key = (u, v) if u < v else (v, u)
            counts[key] = counts.get(key, 0) + 1
    return counts


def _valid_face_mask(
    vertices: np.ndarray,
    faces: np.ndarray,
    area_eps_mm2: float,
) -> np.ndarray:
    if len(faces) == 0:
        return np.zeros(0, dtype=bool)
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
    return non_collapsed & np.isfinite(twice_area) & (twice_area > 2.0 * area_eps_mm2)


def _weld_open_boundary_vertices(
    vertices: np.ndarray,
    faces: np.ndarray,
    *,
    tolerance_mm: float,
    degenerate_area_eps_mm2: float,
) -> tuple[np.ndarray, np.ndarray, int]:
    """Merge only open-boundary vertices within strict cluster diameter/displacement bounds."""

    if not np.all(np.isfinite(vertices)):
        return vertices, faces, 0

    valid_before = _valid_face_mask(vertices, faces, degenerate_area_eps_mm2)
    active_faces = faces[valid_before]
    if len(active_faces) == 0:
        return vertices, faces, 0

    edge_counts = _edge_incidence_counts(active_faces)
    boundary_edges = [edge for edge, count in edge_counts.items() if count == 1]
    if not boundary_edges:
        # All active shells are already closed; never disturb closed geometry.
        return vertices, faces, 0

    boundary_vertex_set: set[int] = set()
    for u, v in boundary_edges:
        boundary_vertex_set.add(u)
        boundary_vertex_set.add(v)
    if len(boundary_vertex_set) <= 1:
        return vertices, faces, 0

    boundary_vertices = np.asarray(sorted(boundary_vertex_set), dtype=np.int64)
    boundary_coords = vertices[boundary_vertices]
    tree = cKDTree(boundary_coords)

    # Check total neighbor pair budget in O(1) extra memory before materializing pairs.
    ordered_pair_count = int(tree.count_neighbors(tree, r=tolerance_mm))
    unordered_pair_count = max(0, (ordered_pair_count - len(boundary_vertices)) // 2)
    if unordered_pair_count == 0 or unordered_pair_count > _MAX_WELD_NEIGHBOR_PAIRS:
        return vertices, faces, 0

    pairs = tree.query_pairs(r=tolerance_mm, output_type="ndarray")
    if len(pairs) == 0:
        return vertices, faces, 0

    # Sort candidate pairs by ascending Euclidean distance and build complete-linkage
    # clusters whose diameter and centroid displacement never exceed tolerance_mm.
    deltas = boundary_coords[pairs[:, 0]] - boundary_coords[pairs[:, 1]]
    dist_sq = np.einsum("ij,ij->i", deltas, deltas)
    order = np.argsort(dist_sq, kind="stable")
    tol_sq = tolerance_mm * tolerance_mm + 1e-18

    cluster_of: dict[int, int] = {}
    clusters: list[list[int]] = []

    def _can_merge(members_a: list[int], members_b: list[int]) -> bool:
        if len(members_a) + len(members_b) > _MAX_WELD_CLUSTER_SIZE:
            return False
        coords_a = boundary_coords[members_a]
        coords_b = boundary_coords[members_b]
        diff = coords_a[:, None, :] - coords_b[None, :, :]
        if float(np.max(np.einsum("ijk,ijk->ij", diff, diff))) > tol_sq:
            return False
        combined = np.vstack([coords_a, coords_b])
        centroid = combined.mean(axis=0)
        disp_sq = np.einsum("ij,ij->i", combined - centroid, combined - centroid)
        return float(np.max(disp_sq)) <= tol_sq

    for pair_idx in order:
        left = int(pairs[pair_idx, 0])
        right = int(pairs[pair_idx, 1])
        cid_left = cluster_of.get(left)
        cid_right = cluster_of.get(right)
        if cid_left is None and cid_right is None:
            cid = len(clusters)
            clusters.append([left, right])
            cluster_of[left] = cid
            cluster_of[right] = cid
        elif cid_left is not None and cid_right is None:
            members = clusters[cid_left]
            if _can_merge(members, [right]):
                members.append(right)
                cluster_of[right] = cid_left
        elif cid_left is None and cid_right is not None:
            members = clusters[cid_right]
            if _can_merge(members, [left]):
                members.append(left)
                cluster_of[left] = cid_right
        elif cid_left != cid_right:
            assert cid_left is not None and cid_right is not None
            members_left = clusters[cid_left]
            members_right = clusters[cid_right]
            if _can_merge(members_left, members_right):
                members_left.extend(members_right)
                for member in members_right:
                    cluster_of[member] = cid_left
                clusters[cid_right] = []

    remap = np.arange(len(vertices), dtype=np.int64)
    new_vertices = vertices.copy()
    merged_count = 0
    for members in clusters:
        if len(members) <= 1:
            continue
        global_ids = boundary_vertices[members]
        canonical = int(np.min(global_ids))
        centroid = vertices[global_ids].mean(axis=0)
        new_vertices[canonical] = centroid
        for gid in global_ids:
            remap[int(gid)] = canonical
        merged_count += len(members) - 1

    if merged_count <= 0:
        return vertices, faces, 0

    new_faces = remap[faces]

    # Guardrails: welding must reduce open boundary edges, must not collapse
    # previously valid faces, and must keep bounding-box drift within 2*tolerance.
    valid_after = _valid_face_mask(new_vertices, new_faces, degenerate_area_eps_mm2)
    newly_collapsed = int(np.count_nonzero(valid_before & ~valid_after))
    if newly_collapsed > 0:
        return vertices, faces, 0

    old_extents = np.ptp(vertices[np.unique(active_faces)], axis=0)
    new_active_faces = new_faces[valid_after]
    if len(new_active_faces) == 0:
        return vertices, faces, 0
    new_extents = np.ptp(new_vertices[np.unique(new_active_faces)], axis=0)
    if float(np.max(np.abs(new_extents - old_extents))) > 2.0 * tolerance_mm + 1e-12:
        return vertices, faces, 0

    new_edge_counts = _edge_incidence_counts(new_active_faces)
    new_boundary_count = sum(1 for count in new_edge_counts.values() if count == 1)
    if new_boundary_count >= len(boundary_edges):
        return vertices, faces, 0

    # P1-2: Reject welding if it collapses any open sheet into a zero-volume
    # or zero-thickness closed sandwich or creates coincident opposite faces.
    for comp_face_indices in _edge_connected_face_components(new_active_faces):
        comp_faces = new_active_faces[comp_face_indices]
        comp_edge_counts = _edge_incidence_counts(comp_faces)
        if any(count == 1 for count in comp_edge_counts.values()):
            continue
        sub = _build_local_submesh(new_vertices, comp_faces)
        if _component_is_collapsed_or_overlapping(sub):
            return vertices, faces, 0

    return new_vertices, new_faces, merged_count


def _remove_degenerate_faces(
    vertices: np.ndarray,
    faces: np.ndarray,
    *,
    area_eps_mm2: float,
) -> tuple[np.ndarray, np.ndarray, int]:
    """Drop triangles with repeated vertices or near-zero area."""

    if len(faces) == 0:
        return faces, np.zeros(0, dtype=bool), 0

    valid = _valid_face_mask(vertices, faces, area_eps_mm2)
    removed = int(len(faces) - np.count_nonzero(valid))
    if removed == 0:
        return faces, valid, 0
    return faces[valid], valid, removed


def _compact_referenced_vertices(
    vertices: np.ndarray,
    faces: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    referenced, inverse = np.unique(faces.reshape(-1), return_inverse=True)
    if len(referenced) == len(vertices):
        return vertices, faces
    return vertices[referenced], inverse.reshape((-1, 3))


def _edge_connected_face_components(faces: np.ndarray) -> list[np.ndarray]:
    """Partition faces into edge-connected shells while preserving face indices."""

    n_faces = len(faces)
    if n_faces == 0:
        return []
    edge_to_faces: dict[tuple[int, int], list[int]] = {}
    for face_idx, (a, b, c) in enumerate(faces):
        ia, ib, ic = int(a), int(b), int(c)
        for u, v in ((ia, ib), (ib, ic), (ic, ia)):
            key = (u, v) if u < v else (v, u)
            edge_to_faces.setdefault(key, []).append(face_idx)

    visited = np.zeros(n_faces, dtype=bool)
    visited_edges: set[tuple[int, int]] = set()
    components: list[np.ndarray] = []

    for seed in range(n_faces):
        if visited[seed]:
            continue
        visited[seed] = True
        queue: deque[int] = deque([seed])
        component: list[int] = []
        while queue:
            current = queue.popleft()
            component.append(current)
            a, b, c = int(faces[current, 0]), int(faces[current, 1]), int(faces[current, 2])
            for u, v in ((a, b), (b, c), (c, a)):
                key = (u, v) if u < v else (v, u)
                if key in visited_edges:
                    continue
                visited_edges.add(key)
                for neighbor in edge_to_faces.get(key, ()):
                    if not visited[neighbor]:
                        visited[neighbor] = True
                        queue.append(neighbor)
        components.append(np.asarray(component, dtype=np.int64))
    return components


def _build_local_submesh(
    vertices: np.ndarray,
    comp_faces: np.ndarray,
) -> trimesh.Trimesh:
    import trimesh

    referenced, inverse = np.unique(comp_faces.reshape(-1), return_inverse=True)
    local_faces = inverse.reshape((-1, 3))
    return trimesh.Trimesh(
        vertices=vertices[referenced].copy(),
        faces=local_faces,
        process=False,
    )


def _component_has_duplicate_vertex_triples(faces: np.ndarray) -> bool:
    if len(faces) <= 1:
        return False
    sorted_faces = np.sort(faces, axis=1)
    contiguous = np.ascontiguousarray(sorted_faces, dtype=np.int64)
    row_view = contiguous.view(
        np.dtype((np.void, contiguous.dtype.itemsize * contiguous.shape[1]))
    ).ravel()
    return len(np.unique(row_view)) < len(contiguous)


def _component_is_collapsed_or_overlapping(sub: trimesh.Trimesh) -> bool:
    vol = float(sub.volume)
    if not np.isfinite(vol) or abs(vol) <= _MIN_SHELL_VOLUME_MM3:
        return True
    extents = np.asarray(sub.extents, dtype=np.float64)
    if (
        extents.shape != (3,)
        or not np.all(np.isfinite(extents))
        or float(np.min(extents)) <= _MIN_SHELL_THICKNESS_MM
    ):
        return True
    return _component_has_duplicate_vertex_triples(np.asarray(sub.faces, dtype=np.int64))


def _mesh_geometry_fingerprint(
    mesh: trimesh.Trimesh,
) -> tuple[tuple[int, ...], tuple[int, ...], bytes]:
    vertices = np.ascontiguousarray(mesh.vertices, dtype=np.float64)
    faces = np.ascontiguousarray(mesh.faces, dtype=np.int64)
    hasher = hashlib.blake2b(digest_size=16)
    hasher.update(vertices.view(np.uint8))
    hasher.update(faces.view(np.uint8))
    return vertices.shape, faces.shape, hasher.digest()


def _get_cached_shell_analysis(
    mesh: trimesh.Trimesh,
    *,
    fingerprint: tuple[tuple[int, ...], tuple[int, ...], bytes] | None = None,
) -> ClosedShellAnalysis | None:
    metadata = mesh.metadata
    if not isinstance(metadata, dict):
        return None
    cached = metadata.get(_SHELL_ANALYSIS_CACHE_KEY)
    if not isinstance(cached, tuple) or len(cached) != 2:
        return None
    cached_fp, cached_analysis = cached
    if not isinstance(cached_analysis, ClosedShellAnalysis):
        return None
    actual_fp = (
        fingerprint if fingerprint is not None else _mesh_geometry_fingerprint(mesh)
    )
    if cached_fp != actual_fp:
        return None
    return cached_analysis


def _store_cached_shell_analysis(
    mesh: trimesh.Trimesh,
    analysis: ClosedShellAnalysis,
    *,
    fingerprint: tuple[tuple[int, ...], tuple[int, ...], bytes] | None = None,
) -> None:
    if not isinstance(mesh.metadata, dict):
        return
    actual_fp = (
        fingerprint if fingerprint is not None else _mesh_geometry_fingerprint(mesh)
    )
    mesh.metadata[_SHELL_ANALYSIS_CACHE_KEY] = (
        actual_fp,
        analysis,
    )


def _component_signed_volume_and_bounds(
    vertices: np.ndarray,
    comp_faces: np.ndarray,
) -> tuple[float, np.ndarray, np.ndarray]:
    tris = vertices[comp_faces]
    b_min = np.min(tris, axis=(0, 1))
    b_max = np.max(tris, axis=(0, 1))
    bounds = np.vstack((b_min, b_max))
    extents = b_max - b_min
    cross = np.cross(tris[:, 1], tris[:, 2])
    signed_vol = float(np.einsum("ij,ij->i", tris[:, 0], cross).sum() / 6.0)
    return signed_vol, bounds, extents


def _component_metrics_collapsed_or_overlapping(
    signed_vol: float,
    extents: np.ndarray,
    comp_faces: np.ndarray,
) -> bool:
    if not np.isfinite(signed_vol) or abs(signed_vol) <= _MIN_SHELL_VOLUME_MM3:
        return True
    if (
        extents.shape != (3,)
        or not np.all(np.isfinite(extents))
        or float(np.min(extents)) <= _MIN_SHELL_THICKNESS_MM
    ):
        return True
    return _component_has_duplicate_vertex_triples(comp_faces)


def _iter_aabb_overlapping_pairs(
    bounds_list: list[np.ndarray],
    *,
    eps: float = 1e-6,
) -> Iterator[tuple[int, int]]:
    """Stream AABB-overlapping shell pairs using axis-sorted Sweep-and-Prune."""

    count = len(bounds_list)
    if count <= 1:
        return

    bounds_arr = np.asarray(bounds_list, dtype=np.float64)
    mins = bounds_arr[:, 0, :]
    maxs = bounds_arr[:, 1, :]
    extents = np.maximum(maxs - mins, eps)
    spreads = np.max(maxs, axis=0) - np.min(mins, axis=0)
    medians = np.median(extents, axis=0)
    axis = int(np.argmax(spreads / np.maximum(medians, eps)))
    other_a = (axis + 1) % 3
    other_b = (axis + 2) % 3

    order = np.argsort(mins[:, axis], kind="mergesort")
    s_min0 = mins[order, axis].tolist()
    s_max0 = maxs[order, axis].tolist()
    s_min1 = mins[order, other_a].tolist()
    s_max1 = maxs[order, other_a].tolist()
    s_min2 = mins[order, other_b].tolist()
    s_max2 = maxs[order, other_b].tolist()
    s_idx = order.tolist()

    for pos_a in range(count):
        max0_a = s_max0[pos_a] + eps
        min1_a = s_min1[pos_a] - eps
        max1_a = s_max1[pos_a] + eps
        min2_a = s_min2[pos_a] - eps
        max2_a = s_max2[pos_a] + eps
        idx_a = s_idx[pos_a]
        pos_b = pos_a + 1
        while pos_b < count and s_min0[pos_b] <= max0_a:
            if (
                s_max1[pos_b] >= min1_a
                and s_min1[pos_b] <= max1_a
                and s_max2[pos_b] >= min2_a
                and s_min2[pos_b] <= max2_a
            ):
                idx_b = s_idx[pos_b]
                yield (idx_a, idx_b) if idx_a < idx_b else (idx_b, idx_a)
            pos_b += 1


def _find_aabb_overlapping_pairs(
    bounds_list: list[np.ndarray],
    *,
    eps: float = 1e-6,
) -> list[tuple[int, int]]:
    """Find AABB-overlapping shell pairs using axis-sorted Sweep-and-Prune."""

    return list(_iter_aabb_overlapping_pairs(bounds_list, eps=eps))


def _analyze_outward_shell_groups(
    vertices: np.ndarray,
    component_faces_list: list[np.ndarray],
    signed_vols: list[float],
    bounds_list: list[np.ndarray],
) -> tuple[list[int | None], list[ShellInteractionGroup]]:
    """Partition closed shells into geometric interaction groups and compute depths.

    Uses streaming Sweep-and-Prune AABB culling followed by exact Manifold3D
    intersection only on AABB-overlapping pairs. Disjoint groups are completely
    isolated so distant intersecting solids never affect containment depths or
    parity of independent hollow or stacked components.
    """

    count = len(component_faces_list)
    if count == 0:
        return [], []
    if count == 1:
        return [0], [
            ShellInteractionGroup(
                shell_indices=(0,),
                has_partial_intersection=False,
                has_containment=False,
                has_failure=False,
                needs_union=False,
            )
        ]

    eps = 1e-6
    pair_iter = _iter_aabb_overlapping_pairs(bounds_list, eps=eps)
    first_pair = next(pair_iter, None)
    if first_pair is None:
        return [0] * count, [
            ShellInteractionGroup(
                shell_indices=(idx,),
                has_partial_intersection=False,
                has_containment=False,
                has_failure=False,
                needs_union=False,
            )
            for idx in range(count)
        ]

    import manifold3d as m3d

    solids: dict[int, Any] = {}
    solid_volumes: dict[int, float] = {}
    failed_shells: set[int] = set()

    def _get_solid(idx: int) -> Any | None:
        if idx in solids:
            return solids[idx]
        if idx in failed_shells:
            return None
        comp_faces = component_faces_list[idx]
        referenced, inverse = np.unique(comp_faces.reshape(-1), return_inverse=True)
        local_faces = inverse.reshape((-1, 3))
        if signed_vols[idx] < 0.0:
            local_faces = local_faces[:, [0, 2, 1]]
        try:
            solid = m3d.Manifold(
                m3d.Mesh64(
                    np.asarray(vertices[referenced], dtype=np.float64),
                    np.asarray(local_faces, dtype=np.uint64),
                )
            )
            if solid.status() != m3d.Error.NoError or solid.is_empty():
                failed_shells.add(idx)
                return None
            vol = float(solid.volume())
            if not np.isfinite(vol) or vol <= _MIN_SHELL_VOLUME_MM3:
                failed_shells.add(idx)
                return None
        except MODEL_SURFACE_FATAL_ERRORS:
            raise
        except Exception:
            failed_shells.add(idx)
            return None
        solids[idx] = solid
        solid_volumes[idx] = vol
        return solid

    parent = list(range(count))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    depths: list[int | None] = [0] * count
    containment_shells: set[int] = set()
    partial_shells: set[int] = set()
    failure_shells: set[int] = set()

    def _process_pair(i: int, j: int) -> None:
        solid_i = _get_solid(i)
        solid_j = _get_solid(j)
        if solid_i is None or solid_j is None:
            union(i, j)
            failure_shells.add(i)
            return
        try:
            inter = solid_i ^ solid_j
            inter_vol = 0.0 if inter.is_empty() else float(inter.volume())
        except MODEL_SURFACE_FATAL_ERRORS:
            raise
        except Exception:
            union(i, j)
            failure_shells.add(i)
            return
        if not np.isfinite(inter_vol):
            union(i, j)
            failure_shells.add(i)
            return

        # Distinguish empty / zero-volume contact (coplanar touching, edge/point
        # tangency) from genuine positive-volume penetration using an absolute
        # physical floor. Never scale this threshold by whole-part volume, or
        # small real corner penetrations on large plates would be dropped.
        if inter_vol <= _MIN_OVERLAP_VOLUME_MM3:
            return

        union(i, j)
        vol_i = solid_volumes[i]
        vol_j = solid_volumes[j]
        contain_vol_tol = max(_MIN_OVERLAP_VOLUME_MM3, 1e-5 * min(vol_i, vol_j))
        b_i = bounds_list[i]
        b_j = bounds_list[j]
        strict_i_in_j = bool(
            np.all(b_i[0] > b_j[0] + eps) and np.all(b_i[1] < b_j[1] - eps)
        )
        strict_j_in_i = bool(
            np.all(b_j[0] > b_i[0] + eps) and np.all(b_j[1] < b_i[1] - eps)
        )
        if (
            abs(inter_vol - vol_i) <= contain_vol_tol
            and vol_i < vol_j - contain_vol_tol
            and strict_i_in_j
        ):
            depths[i] = int(depths[i] or 0) + 1
            containment_shells.add(i)
        elif (
            abs(inter_vol - vol_j) <= contain_vol_tol
            and vol_j < vol_i - contain_vol_tol
            and strict_j_in_i
        ):
            depths[j] = int(depths[j] or 0) + 1
            containment_shells.add(i)
        else:
            partial_shells.add(i)

    pair_count = 1
    _process_pair(*first_pair)
    for pair in pair_iter:
        pair_count += 1
        if pair_count > _MAX_SHELL_INTERSECTION_PAIRS:
            raise ModelSurfaceError(MODEL_SURFACE_SELECTION_TOO_COMPLEX)
        _process_pair(*pair)

    group_members: dict[int, list[int]] = {}
    for idx in range(count):
        group_members.setdefault(find(idx), []).append(idx)

    group_has_partial: set[int] = {find(i) for i in partial_shells}
    group_has_containment: set[int] = {find(i) for i in containment_shells}
    group_has_failure: set[int] = {find(i) for i in failed_shells} | {
        find(i) for i in failure_shells
    }

    groups: list[ShellInteractionGroup] = []
    for root in sorted(group_members):
        members = tuple(group_members[root])
        has_partial = root in group_has_partial
        has_containment = root in group_has_containment
        has_failure = root in group_has_failure
        if has_partial or has_failure:
            for idx in members:
                depths[idx] = None
        all_positive = all(signed_vols[idx] > _MIN_SHELL_VOLUME_MM3 for idx in members)
        needs_union = bool(
            has_partial and not has_containment and not has_failure and all_positive
        )
        groups.append(
            ShellInteractionGroup(
                shell_indices=members,
                has_partial_intersection=has_partial,
                has_containment=has_containment,
                has_failure=has_failure,
                needs_union=needs_union,
            )
        )

    return depths, groups


def _evaluate_groups_status(
    signed_vols: list[float],
    depths: list[int | None],
    groups: list[ShellInteractionGroup],
) -> str:
    for group in groups:
        if group.has_failure:
            return "not_volume"
        if group.has_partial_intersection:
            if not group.needs_union:
                return "not_volume"
            continue
        for idx in group.shell_indices:
            depth = depths[idx]
            if depth is None:
                return "not_volume"
            desired_positive = (depth % 2) == 0
            vol = signed_vols[idx]
            if abs(vol) <= _MIN_SHELL_VOLUME_MM3 or (vol > 0.0) != desired_positive:
                return "not_volume"
    return "ok"


def analyze_closed_shells(
    mesh: trimesh.Trimesh,
    *,
    _fingerprint: tuple[tuple[int, ...], tuple[int, ...], bytes] | None = None,
) -> ClosedShellAnalysis:
    """Analyze closed-shell watertightness, containment groups, and union needs.

    Results are cached on ``mesh.metadata`` keyed by an exact geometry digest so
    repeated validation, boolean preparation, and thickness queries reuse the
    same analysis without risking stale data after mutation.
    """

    cached = _get_cached_shell_analysis(mesh, fingerprint=_fingerprint)
    if cached is not None:
        return cached

    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    components = _edge_connected_face_components(faces)
    if not components:
        result = ClosedShellAnalysis(
            status="not_volume",
            components=(),
            signed_volumes=(),
            depths=(),
            groups=(),
        )
        _store_cached_shell_analysis(mesh, result, fingerprint=_fingerprint)
        return result

    whole_watertight = bool(mesh.is_watertight)
    whole_winding_consistent = bool(mesh.is_winding_consistent)

    signed_vols: list[float] = []
    bounds_list: list[np.ndarray] = []
    comp_faces_list: list[np.ndarray] = []

    for comp_face_indices in components:
        comp_faces = faces[comp_face_indices]
        if not whole_watertight or not whole_winding_consistent:
            sub = _build_local_submesh(vertices, comp_faces)
            if not sub.is_watertight:
                result = ClosedShellAnalysis(
                    status="not_watertight",
                    components=tuple(components),
                    signed_volumes=(),
                    depths=(),
                    groups=(),
                )
                _store_cached_shell_analysis(mesh, result, fingerprint=_fingerprint)
                return result
            if not sub.is_winding_consistent:
                result = ClosedShellAnalysis(
                    status="not_volume",
                    components=tuple(components),
                    signed_volumes=(),
                    depths=(),
                    groups=(),
                )
                _store_cached_shell_analysis(mesh, result, fingerprint=_fingerprint)
                return result

        vol, bounds, extents = _component_signed_volume_and_bounds(vertices, comp_faces)
        if _component_metrics_collapsed_or_overlapping(vol, extents, comp_faces):
            result = ClosedShellAnalysis(
                status="not_volume",
                components=tuple(components),
                signed_volumes=(),
                depths=(),
                groups=(),
            )
            _store_cached_shell_analysis(mesh, result, fingerprint=_fingerprint)
            return result
        signed_vols.append(vol)
        bounds_list.append(bounds)
        comp_faces_list.append(comp_faces)

    if len(components) == 1:
        status = "ok" if signed_vols[0] > _MIN_SHELL_VOLUME_MM3 else "not_volume"
        result = ClosedShellAnalysis(
            status=status,
            components=tuple(components),
            signed_volumes=(signed_vols[0],),
            depths=(0,),
            groups=(
                ShellInteractionGroup(
                    shell_indices=(0,),
                    has_partial_intersection=False,
                    has_containment=False,
                    has_failure=False,
                    needs_union=False,
                ),
            ),
        )
        _store_cached_shell_analysis(mesh, result, fingerprint=_fingerprint)
        return result

    depths, groups = _analyze_outward_shell_groups(
        vertices, comp_faces_list, signed_vols, bounds_list
    )
    status = _evaluate_groups_status(signed_vols, depths, groups)
    result = ClosedShellAnalysis(
        status=status,
        components=tuple(components),
        signed_volumes=tuple(signed_vols),
        depths=tuple(depths),
        groups=tuple(groups),
    )
    _store_cached_shell_analysis(mesh, result, fingerprint=_fingerprint)
    return result


def analyze_closed_shells_for_validation(
    mesh: trimesh.Trimesh,
) -> tuple[str, bool]:
    """Validate per-shell watertightness, non-degeneracy, containment, and parity.

    Returns ``(status, has_intersecting_positive_shells)`` where ``status`` is
    one of ``"ok"``, ``"not_watertight"``, or ``"not_volume"``.
    """

    analysis = analyze_closed_shells(mesh)
    return analysis.status, analysis.any_needs_union


def _repair_winding_if_needed(
    mesh: trimesh.Trimesh,
) -> tuple[trimesh.Trimesh, bool]:
    """Fix per-shell winding consistency and restore even-odd cavity/solid orientation.

    Operates independently per geometric interaction group so distant intersecting
    solids never block parity repair of unrelated hollow or disjoint components,
    while intersecting groups themselves are never silently auto-repaired.
    """

    import trimesh

    if not bool(mesh.is_watertight):
        return mesh, False

    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    components = _edge_connected_face_components(faces)
    if not components:
        return mesh, False

    whole_winding_consistent = bool(mesh.is_winding_consistent)

    # Single-shell fast path: already winding-consistent and positive volume.
    if len(components) == 1 and whole_winding_consistent:
        vol, _bounds, extents = _component_signed_volume_and_bounds(
            vertices, faces[components[0]]
        )
        if not _component_metrics_collapsed_or_overlapping(vol, extents, faces[components[0]]):
            if vol > _MIN_SHELL_VOLUME_MM3:
                _store_cached_shell_analysis(
                    mesh,
                    ClosedShellAnalysis(
                        status="ok",
                        components=(components[0],),
                        signed_volumes=(vol,),
                        depths=(0,),
                        groups=(
                            ShellInteractionGroup(
                                shell_indices=(0,),
                                has_partial_intersection=False,
                                has_containment=False,
                                has_failure=False,
                                needs_union=False,
                            ),
                        ),
                    ),
                )
                return mesh, False

    comp_faces_list: list[np.ndarray] = []
    comp_winding_fixed: list[bool] = []
    signed_vols: list[float] = []
    bounds_list: list[np.ndarray] = []

    for comp_face_indices in components:
        orig_comp_faces = faces[comp_face_indices]
        fixed_local_faces = orig_comp_faces
        winding_fixed = False

        if not whole_winding_consistent:
            referenced, inverse = np.unique(
                orig_comp_faces.reshape(-1), return_inverse=True
            )
            local_faces = inverse.reshape((-1, 3))
            sub = trimesh.Trimesh(
                vertices=vertices[referenced].copy(),
                faces=local_faces,
                process=False,
            )
            if not sub.is_watertight:
                return mesh, False
            if not sub.is_winding_consistent:
                try:
                    trimesh.repair.fix_winding(sub)
                except MODEL_SURFACE_FATAL_ERRORS:
                    raise
                except Exception:
                    return mesh, False
                if not sub.is_winding_consistent or not sub.is_watertight:
                    return mesh, False
                fixed_local_faces = referenced[np.asarray(sub.faces, dtype=np.int64)]
                winding_fixed = True

        vol, bounds, extents = _component_signed_volume_and_bounds(
            vertices, fixed_local_faces
        )
        if _component_metrics_collapsed_or_overlapping(vol, extents, fixed_local_faces):
            return mesh, False

        comp_faces_list.append(fixed_local_faces)
        comp_winding_fixed.append(winding_fixed)
        signed_vols.append(vol)
        bounds_list.append(bounds)

    depths, groups = _analyze_outward_shell_groups(
        vertices, comp_faces_list, signed_vols, bounds_list
    )

    repaired_faces = faces.copy()
    final_signed_vols = list(signed_vols)
    any_repaired = False
    unrepaired_inconsistent = False

    for group in groups:
        if group.has_partial_intersection or group.has_failure:
            # Never auto-repair winding or orientation on intersecting/failed groups.
            for idx in group.shell_indices:
                if comp_winding_fixed[idx]:
                    unrepaired_inconsistent = True
            continue
        for idx in group.shell_indices:
            depth = depths[idx]
            if depth is None:
                continue
            comp_faces = comp_faces_list[idx]
            vol = signed_vols[idx]
            desired_positive = (depth % 2) == 0
            modified_this = comp_winding_fixed[idx]
            if (vol > 0.0) != desired_positive:
                comp_faces = comp_faces[:, [0, 2, 1]]
                vol = -vol
                modified_this = True
            if modified_this:
                repaired_faces[components[idx]] = comp_faces
                final_signed_vols[idx] = vol
                any_repaired = True

    if unrepaired_inconsistent:
        return mesh, False

    if not any_repaired:
        status = _evaluate_groups_status(final_signed_vols, depths, groups)
        _store_cached_shell_analysis(
            mesh,
            ClosedShellAnalysis(
                status=status,
                components=tuple(components),
                signed_volumes=tuple(final_signed_vols),
                depths=tuple(depths),
                groups=tuple(groups),
            ),
        )
        return mesh, False

    candidate = trimesh.Trimesh(vertices=vertices, faces=repaired_faces, process=False)
    if (
        not candidate.is_watertight
        or not candidate.is_winding_consistent
        or float(candidate.volume) <= _MIN_SHELL_VOLUME_MM3
    ):
        return mesh, False

    candidate.metadata.update(mesh.metadata or {})
    status = _evaluate_groups_status(final_signed_vols, depths, groups)
    _store_cached_shell_analysis(
        candidate,
        ClosedShellAnalysis(
            status=status,
            components=tuple(components),
            signed_volumes=tuple(final_signed_vols),
            depths=tuple(depths),
            groups=tuple(groups),
        ),
    )
    return candidate, True
