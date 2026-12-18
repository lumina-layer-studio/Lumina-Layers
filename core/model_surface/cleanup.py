from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
from scipy.spatial import cKDTree
import trimesh

DEFAULT_VERTEX_WELD_TOLERANCE_MM = 1e-4
DEFAULT_DEGENERATE_AREA_EPS_MM2 = 1e-10
_MAX_WELD_NEIGHBOR_PAIRS = 200_000
_MAX_WELD_CLUSTER_SIZE = 32
_MIN_SHELL_VOLUME_MM3 = 1e-9
_MIN_SHELL_THICKNESS_MM = 1e-9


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


def _analyze_outward_shell_relations(
    outward_shells: list[trimesh.Trimesh],
) -> tuple[list[int] | None, bool]:
    """Compute exact nesting depths and intersection status for outward closed shells.

    Uses AABB culling followed by exact Manifold3D boolean intersection on
    AABB-overlapping pairs so orthogonal/edge-only crossings are never missed.

    Returns ``(depths, has_intersections)``. When ``has_intersections`` is True
    or any overlapping shell fails exact manifold construction, ``depths`` is
    ``None``.
    """

    count = len(outward_shells)
    if count <= 1:
        return [0] * count, False

    bounds_list = [np.asarray(shell.bounds, dtype=np.float64) for shell in outward_shells]
    eps = 1e-6
    overlapping_pairs: list[tuple[int, int]] = []
    for i in range(count):
        b_i = bounds_list[i]
        for j in range(i + 1, count):
            b_j = bounds_list[j]
            if np.any(b_i[1] < b_j[0] - eps) or np.any(b_i[0] > b_j[1] + eps):
                continue
            overlapping_pairs.append((i, j))

    if not overlapping_pairs:
        return [0] * count, False

    import manifold3d as m3d

    solids: dict[int, Any] = {}
    solid_volumes: dict[int, float] = {}
    needed_indices = {idx for pair in overlapping_pairs for idx in pair}
    for idx in needed_indices:
        shell = outward_shells[idx]
        try:
            solid = m3d.Manifold(
                m3d.Mesh64(
                    np.asarray(shell.vertices, dtype=np.float64),
                    np.asarray(shell.faces, dtype=np.uint64),
                )
            )
            if solid.status() != m3d.Error.NoError or solid.is_empty():
                return None, True
            vol = float(solid.volume())
            if not np.isfinite(vol) or vol <= _MIN_SHELL_VOLUME_MM3:
                return None, True
        except Exception:
            return None, True
        solids[idx] = solid
        solid_volumes[idx] = vol

    depths = [0] * count
    for i, j in overlapping_pairs:
        try:
            inter = solids[i] ^ solids[j]
            inter_vol = 0.0 if inter.is_empty() else float(inter.volume())
        except Exception:
            return None, True
        if not np.isfinite(inter_vol):
            return None, True

        vol_i = solid_volumes[i]
        vol_j = solid_volumes[j]
        vol_tol = max(1e-6, 1e-5 * min(vol_i, vol_j))
        if inter_vol <= vol_tol:
            continue
        b_i = bounds_list[i]
        b_j = bounds_list[j]
        strict_i_in_j = bool(
            np.all(b_i[0] > b_j[0] + eps) and np.all(b_i[1] < b_j[1] - eps)
        )
        strict_j_in_i = bool(
            np.all(b_j[0] > b_i[0] + eps) and np.all(b_j[1] < b_i[1] - eps)
        )
        if abs(inter_vol - vol_i) <= vol_tol and vol_i < vol_j - vol_tol and strict_i_in_j:
            depths[i] += 1
        elif abs(inter_vol - vol_j) <= vol_tol and vol_j < vol_i - vol_tol and strict_j_in_i:
            depths[j] += 1
        else:
            return None, True

    return depths, False


def analyze_closed_shells_for_validation(
    mesh: trimesh.Trimesh,
) -> tuple[str, bool]:
    """Validate per-shell watertightness, non-degeneracy, containment, and parity.

    Returns ``(status, has_intersecting_positive_shells)`` where ``status`` is
    one of ``"ok"``, ``"not_watertight"``, or ``"not_volume"``.
    """

    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    components = _edge_connected_face_components(faces)
    if not components:
        return "not_volume", False

    signed_vols: list[float] = []
    outward_shells: list[trimesh.Trimesh] = []

    for comp_face_indices in components:
        comp_faces = faces[comp_face_indices]
        sub = _build_local_submesh(vertices, comp_faces)
        if not sub.is_watertight:
            return "not_watertight", False
        if not sub.is_winding_consistent:
            return "not_volume", False
        if _component_is_collapsed_or_overlapping(sub):
            return "not_volume", False
        vol = float(sub.volume)
        signed_vols.append(vol)
        if len(components) > 1:
            outward = sub.copy()
            if vol < 0.0:
                outward.invert()
            outward_shells.append(outward)

    if len(components) == 1:
        return ("ok" if signed_vols[0] > _MIN_SHELL_VOLUME_MM3 else "not_volume"), False

    depths, has_intersections = _analyze_outward_shell_relations(outward_shells)
    if has_intersections or depths is None:
        # Intersecting shells are only unambiguous when every shell is already
        # an outward-oriented positive solid (unioned by prepare_for_boolean).
        if all(vol > _MIN_SHELL_VOLUME_MM3 for vol in signed_vols):
            return "ok", True
        return "not_volume", False

    for vol, depth in zip(signed_vols, depths):
        desired_positive = (depth % 2) == 0
        if (vol > 0.0) != desired_positive:
            return "not_volume", False

    return "ok", False


def _repair_winding_if_needed(
    mesh: trimesh.Trimesh,
) -> tuple[trimesh.Trimesh, bool]:
    """Fix per-shell winding consistency and restore even-odd cavity/solid orientation.

    Never short-circuits multi-shell meshes on positive global volume: every
    connected shell is checked for containment, exact intersection, and
    even-odd solid/cavity orientation before returning.
    """

    if not bool(mesh.is_watertight):
        return mesh, False

    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    components = _edge_connected_face_components(faces)
    if not components:
        return mesh, False

    # Single-shell fast path: already winding-consistent and positive volume.
    if (
        len(components) == 1
        and bool(mesh.is_winding_consistent)
        and float(mesh.volume) > _MIN_SHELL_VOLUME_MM3
    ):
        return mesh, False

    repaired_shells: list[trimesh.Trimesh] = []
    outward_shells: list[trimesh.Trimesh] = []
    comp_vertex_maps: list[np.ndarray] = []
    any_repaired = False

    for comp_face_indices in components:
        comp_faces = faces[comp_face_indices]
        referenced, inverse = np.unique(comp_faces.reshape(-1), return_inverse=True)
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
            except Exception:
                return mesh, False
            if not sub.is_winding_consistent or not sub.is_watertight:
                return mesh, False
            any_repaired = True
        if _component_is_collapsed_or_overlapping(sub):
            return mesh, False
        vol = float(sub.volume)

        outward = sub.copy()
        if vol < 0.0:
            outward.invert()
        repaired_shells.append(sub)
        outward_shells.append(outward)
        comp_vertex_maps.append(referenced)

    depths, has_intersections = _analyze_outward_shell_relations(outward_shells)
    if depths is None or has_intersections:
        return mesh, False

    repaired_faces = faces.copy()
    for comp_face_indices, sub, depth, referenced in zip(
        components, repaired_shells, depths, comp_vertex_maps
    ):
        desired_positive = (depth % 2) == 0
        if (float(sub.volume) > 0.0) != desired_positive:
            sub.invert()
            any_repaired = True
        repaired_faces[comp_face_indices] = referenced[np.asarray(sub.faces, dtype=np.int64)]

    if not any_repaired:
        return mesh, False

    candidate = trimesh.Trimesh(vertices=vertices, faces=repaired_faces, process=False)
    if (
        not candidate.is_watertight
        or not candidate.is_winding_consistent
        or float(candidate.volume) <= _MIN_SHELL_VOLUME_MM3
    ):
        return mesh, False

    candidate.metadata.update(mesh.metadata or {})
    return candidate, True
