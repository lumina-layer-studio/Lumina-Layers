from __future__ import annotations

from collections import deque
import math
from typing import TYPE_CHECKING

import numpy as np
import shapely

from core.model_surface.types import (
    DEFAULT_SURFACE_ANGLE_TOLERANCE_DEG,
    DEFAULT_SURFACE_PLANE_TOLERANCE_MM,
    MIN_SURFACE_PLANE_TOLERANCE_MM,
    ModelSurfaceError,
    SurfaceCandidate,
    SurfaceSelection,
    SurfaceSelectionOptions,
)
from core.model_surface.validation import (
    MODEL_SURFACE_AREA_TOO_SMALL,
    MODEL_SURFACE_INVALID_FACE_INDEX,
    MODEL_SURFACE_NO_PLANAR_REGION,
)

if TYPE_CHECKING:
    import trimesh

SLICER_SURFACE_PICK_LIMIT = 254
MIN_SELECTABLE_SURFACE_AREA_MM2 = 1.0
_MAX_PLANE_REFINEMENT_ITERATIONS = 64
_HARD_PLANE_REFINEMENT_CAP = 256


def _normalize_face_normals(normals: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Compute unit face normals and valid-normal mask once per mesh."""

    normal_lens = np.linalg.norm(normals, axis=1)
    valid_normals = np.isfinite(normal_lens) & (normal_lens > 1e-12)
    unit_normals = np.zeros_like(normals, dtype=np.float64)
    unit_normals[valid_normals] = (
        normals[valid_normals] / normal_lens[valid_normals, None]
    )
    return unit_normals, valid_normals


class _EdgeFaceAdjacency:
    """Linear-memory edge-indexed face adjacency (O(F) memory even on high-valence edges)."""

    __slots__ = ("faces", "edge_to_faces")

    def __init__(self, faces: np.ndarray) -> None:
        self.faces = faces
        edge_to_faces: dict[tuple[int, int], list[int]] = {}
        for face_idx, (a, b, c) in enumerate(faces):
            ia, ib, ic = int(a), int(b), int(c)
            if ia == ib or ib == ic or ic == ia:
                continue
            for u, v in ((ia, ib), (ib, ic), (ic, ia)):
                key = (u, v) if u < v else (v, u)
                edge_to_faces.setdefault(key, []).append(face_idx)
        self.edge_to_faces = edge_to_faces

    def iter_unvisited_neighbors(
        self,
        face_idx: int,
        visited_edges: set[tuple[int, int]],
    ) -> list[int]:
        a, b, c = (
            int(self.faces[face_idx, 0]),
            int(self.faces[face_idx, 1]),
            int(self.faces[face_idx, 2]),
        )
        if a == b or b == c or c == a:
            return []
        neighbors: list[int] = []
        for u, v in ((a, b), (b, c), (c, a)):
            key = (u, v) if u < v else (v, u)
            if key in visited_edges:
                continue
            visited_edges.add(key)
            incident = self.edge_to_faces.get(key)
            if incident and len(incident) >= 2:
                for other in incident:
                    if other != face_idx:
                        neighbors.append(other)
        return neighbors


def select_planar_component(
    mesh: trimesh.Trimesh,
    face_index: int,
    *,
    angle_tolerance_deg: float = DEFAULT_SURFACE_ANGLE_TOLERANCE_DEG,
    plane_tolerance_mm: float = DEFAULT_SURFACE_PLANE_TOLERANCE_MM,
    include_same_plane_disconnected: bool = False,
    min_area_mm2: float = 0.0,
) -> SurfaceSelection:
    """Select connected faces that stay within tolerance of their final fitted plane.

    选择与种子三角面连通且全体成员均满足最终拟合平面角度与残差容差的面片。
    """

    options = SurfaceSelectionOptions(
        angle_tolerance_deg=angle_tolerance_deg,
        plane_tolerance_mm=plane_tolerance_mm,
        include_same_plane_disconnected=include_same_plane_disconnected,
    ).clamped()

    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    unit_normals, valid_normals = _normalize_face_normals(normals)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    area_faces = np.asarray(mesh.area_faces, dtype=np.float64)
    adjacency = _EdgeFaceAdjacency(faces)
    selection = _select_planar_component_from_arrays(
        unit_normals=unit_normals,
        valid_normals=valid_normals,
        faces=faces,
        vertices=vertices,
        area_faces=area_faces,
        adjacency=adjacency,
        face_index=face_index,
        angle_tolerance_deg=options.angle_tolerance_deg,
        plane_tolerance_mm=options.plane_tolerance_mm,
        include_same_plane_disconnected=options.include_same_plane_disconnected,
    )
    if min_area_mm2 > 0.0 and selection.area_mm2 < min_area_mm2:
        raise ModelSurfaceError(MODEL_SURFACE_AREA_TOO_SMALL)
    return selection


def list_planar_surface_candidates(
    mesh: trimesh.Trimesh,
    *,
    angle_tolerance_deg: float = DEFAULT_SURFACE_ANGLE_TOLERANCE_DEG,
    plane_tolerance_mm: float = DEFAULT_SURFACE_PLANE_TOLERANCE_MM,
    min_area_mm2: float = MIN_SELECTABLE_SURFACE_AREA_MM2,
    max_candidates: int = SLICER_SURFACE_PICK_LIMIT,
    cleaned_to_original_face_map: np.ndarray | None = None,
    _fingerprint: tuple[tuple[int, ...], tuple[int, ...], bytes] | None = None,
) -> tuple[SurfaceCandidate, ...]:
    """List disjoint planar/quasi-planar candidates with unique stable seed IDs.

    按确定性面积优先顺序划分互不重叠的平面/微曲面候选区域，每个候选保留唯一真实起点 ID。
    """

    options = SurfaceSelectionOptions(
        angle_tolerance_deg=angle_tolerance_deg,
        plane_tolerance_mm=plane_tolerance_mm,
    ).clamped()

    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    unit_normals, valid_normals = _normalize_face_normals(normals)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    area_faces = np.asarray(mesh.area_faces, dtype=np.float64)
    adjacency = _EdgeFaceAdjacency(faces)
    claimed: set[int] = set()
    candidates: list[SurfaceCandidate] = []
    if max_candidates <= 0:
        return ()
    # Keep a larger area shortlist so that a thin flange never wins by default
    # when the caller requests just one suggestion.
    shortlist = max(SLICER_SURFACE_PICK_LIMIT, 2 * max_candidates)

    from core.model_surface.footprint import (
        build_surface_footprint,
        prepare_footprint_boolean_context,
    )

    boolean_context = prepare_footprint_boolean_context(
        mesh,
        _fingerprint=_fingerprint,
    )

    # Seed from largest faces first so stable flat regions anchor the plane
    # frame and claim shared boundary faces deterministically before slivers.
    order = np.argsort(-area_faces, kind="stable")
    for raw_face_index in order:
        face_index = int(raw_face_index)
        if cleaned_to_original_face_map is not None and face_index >= len(cleaned_to_original_face_map):
            continue  # Caps can join an existing patch but have no source triangle ID.
        if face_index in claimed:
            continue
        if (
            not valid_normals[face_index]
            or not np.isfinite(area_faces[face_index])
            or area_faces[face_index] <= 1e-10
        ):
            claimed.add(face_index)
            continue
        try:
            selection = _select_planar_component_from_arrays(
                unit_normals=unit_normals,
                valid_normals=valid_normals,
                faces=faces,
                vertices=vertices,
                area_faces=area_faces,
                adjacency=adjacency,
                face_index=face_index,
                angle_tolerance_deg=options.angle_tolerance_deg,
                plane_tolerance_mm=options.plane_tolerance_mm,
                include_same_plane_disconnected=False,
                excluded_faces=claimed,
            )
        except ModelSurfaceError:
            claimed.add(face_index)
            continue

        claimed.update(selection.face_indices)
        if selection.area_mm2 < min_area_mm2:
            continue
        try:
            footprint = build_surface_footprint(
                mesh,
                selection.face_indices,
                _boolean_context=boolean_context,
            )
        except ModelSurfaceError:
            continue
        if footprint.area_mm2 < min_area_mm2:
            continue

        public_face_index = (
            int(cleaned_to_original_face_map[face_index])
            if cleaned_to_original_face_map is not None
            and 0 <= face_index < len(cleaned_to_original_face_map)
            else face_index
        )
        effective_area = (
            footprint.area_mm2
            if footprint.area_mm2 < selection.area_mm2 - 1e-3
            else selection.area_mm2
        )
        candidates.append(
            SurfaceCandidate(
                id=surface_candidate_id(public_face_index),
                face_index=public_face_index,
                face_indices=selection.face_indices,
                normal=selection.normal,
                plane_origin=footprint.frame.origin,
                area_mm2=effective_area,
                face_count=selection.face_count,
                footprint=footprint,
                cleaned_face_index=face_index,
                union_group=(
                    boolean_context.rebuilt_group_ranges.get(int(boolean_context.face_to_shell[face_index]))
                    if boolean_context.rebuilt_group_ranges and boolean_context.face_to_shell is not None
                    else None
                ),
            )
        )
        if len(candidates) > shortlist * 2:
            candidates.sort(key=lambda candidate: candidate.area_mm2, reverse=True)
            del candidates[shortlist:]

    candidates.sort(key=lambda candidate: candidate.area_mm2, reverse=True)
    del candidates[shortlist:]
    # Leave small pads clickable without flooding a crowded picker with side walls.
    if min_area_mm2 == MIN_SELECTABLE_SURFACE_AREA_MM2:
        def narrow_wall(candidate: SurfaceCandidate) -> bool:
            fp = candidate.footprint
            width, length = sorted((fp.bounds_width_mm, fp.bounds_height_mm))
            return not fp.extra_islands and width <= 1.0 and length >= 2 * width and fp.area_mm2 < 5.0

        pads = [c for c in candidates if not narrow_wall(c)]
        if len(pads) >= 32:
            candidates = pads
    solid = boolean_context.prepared_mesh if boolean_context.needs_clip else mesh
    assert solid is not None
    candidates.sort(key=lambda c: (-_printability_score(solid, c), -c.area_mm2, c.face_index))
    return tuple(candidates[:max_candidates])


def _printability_score(mesh: trimesh.Trimesh, candidate: SurfaceCandidate) -> float:
    """Estimate accessible, well-supported area using a sparse grid of normal rays."""
    fp = candidate.footprint
    frame = fp.frame
    axes = np.array([frame.u_axis, frame.v_axis, frame.normal]).T
    local = (np.asarray(mesh.vertices) - frame.origin) @ axes
    # A plane recessed behind an outer rim cannot sit flat on the bed.
    lift = max(0.0, float(local[:, 2].max()) - 0.05)
    contact = 1 / (1 + lift / math.sqrt(fp.area_mm2))
    alignment = 0.9 + 0.1 * abs(frame.normal[2])
    poly = fp.to_shapely()
    grid = np.linspace(fp.bounds_min, fp.bounds_max, 11)[1::2]
    u, v = np.meshgrid(*grid.T)
    inside = shapely.contains_xy(poly, u, v)
    points = np.column_stack((u[inside], v[inside]))
    if not len(points):
        points = np.asarray(poly.representative_point().coords)

    # Only triangles facing away from the candidate can be an exit below it
    # or the underside of an obstruction above it. Cull outside the patch
    # before allocating the point-by-triangle hit matrix.
    faces = mesh.faces[mesh.face_normals @ frame.normal < -1e-6]
    if not len(faces):
        return fp.area_mm2 * alignment * contact
    for axis in (0, 1):
        coords = local[:, axis][faces]
        faces = faces[
            (coords.min(axis=1) <= fp.bounds_max[axis])
            & (coords.max(axis=1) >= fp.bounds_min[axis])
        ]
    depth = np.full(len(points), np.inf)
    for start in range(0, len(faces), 8192):
        _trace_support(points, local[faces[start:start + 8192]], depth)
    depth[~np.isfinite(depth)] = 0
    # Full credit at a millimetre of support. A thin pad stays manually selectable.
    support = float(np.mean(np.minimum(depth, 1.0)))
    return fp.area_mm2 * alignment * contact * (0.05 + 0.95 * support ** 2)


def _trace_support(points: np.ndarray, triangles: np.ndarray, depth: np.ndarray) -> None:
    """Accumulate nearest exits, counting occluded samples as unsupported."""
    lo = triangles[:, :, :2].min(axis=1)
    hi = triangles[:, :, :2].max(axis=1)
    x, y = points.T
    ray, face = np.nonzero(
        (lo[:, 0] <= x[:, None]) & (hi[:, 0] >= x[:, None])
        & (lo[:, 1] <= y[:, None]) & (hi[:, 1] >= y[:, None])
    )
    a, b, c = triangles[face].transpose(1, 0, 2)
    ab, ac = b - a, c - a
    dx, dy = (points[ray] - a[:, :2]).T
    det = ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0]
    alpha = (dx * ac[:, 1] - dy * ac[:, 0]) / det
    beta = (dy * ab[:, 0] - dx * ab[:, 1]) / det
    hit = (alpha >= -1e-8) & (beta >= -1e-8) & (alpha + beta <= 1 + 1e-8)
    z = a[:, 2] + alpha * ab[:, 2] + beta * ac[:, 2]
    behind = hit & (z < -1e-6)
    np.minimum.at(depth, ray[behind], -z[behind])
    depth[ray[hit & (z > 0.05)]] = 0


def surface_candidate_id(face_index: int) -> str:
    """Return the stable public id for a surface candidate seed face.

    返回候选平面种子面的稳定公开 ID。
    """

    return f"surface-{int(face_index)}"


def face_index_from_surface_candidate_id(candidate_id: str) -> int:
    """Decode a public surface candidate id into its seed face index.

    将公开候选平面 ID 解码为种子三角面索引。
    """

    prefix = "surface-"
    if not candidate_id.startswith(prefix):
        raise ModelSurfaceError("Selected surface candidate is invalid.")
    try:
        face_index = int(candidate_id[len(prefix) :])
    except ValueError as exc:
        raise ModelSurfaceError("Selected surface candidate is invalid.") from exc
    if face_index < 0:
        raise ModelSurfaceError("Selected surface candidate is invalid.")
    return face_index


def _fit_area_weighted_plane(
    *,
    unit_normals: np.ndarray,
    faces: np.ndarray,
    vertices: np.ndarray,
    area_faces: np.ndarray,
    face_list: list[int],
    fallback_normal: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    selected_areas = area_faces[face_list]
    weights = np.maximum(selected_areas, 1e-9)
    normal_sum = np.sum(unit_normals[face_list] * weights[:, None], axis=0)
    normal_len = float(np.linalg.norm(normal_sum))
    if np.isfinite(normal_len) and normal_len > 1e-12:
        final_normal = normal_sum / normal_len
    else:
        final_normal = fallback_normal
    centroids = vertices[faces[face_list]].mean(axis=1)
    final_origin = np.sum(centroids * weights[:, None], axis=0) / float(np.sum(weights))
    return final_normal, final_origin


def _connected_subset(
    adjacency: _EdgeFaceAdjacency,
    allowed: set[int],
    seed: int,
) -> set[int]:
    if seed not in allowed:
        return set()
    kept: set[int] = {seed}
    queue: deque[int] = deque([seed])
    visited_edges: set[tuple[int, int]] = set()
    while queue:
        current = queue.popleft()
        for neighbor in adjacency.iter_unvisited_neighbors(current, visited_edges):
            if neighbor in allowed and neighbor not in kept:
                kept.add(neighbor)
                queue.append(neighbor)
    return kept


def _grow_from_fixed_plane(
    *,
    unit_normals: np.ndarray,
    valid_normals: np.ndarray,
    faces: np.ndarray,
    vertices: np.ndarray,
    adjacency: _EdgeFaceAdjacency,
    seed: int,
    plane_normal: np.ndarray,
    plane_origin: np.ndarray,
    min_dot: float,
    plane_tolerance_mm: float,
    excluded_faces: set[int] | None,
) -> set[int]:
    selected: set[int] = {seed}
    queue: deque[int] = deque([seed])
    visited_edges: set[tuple[int, int]] = set()
    while queue:
        current = queue.popleft()
        for neighbor in adjacency.iter_unvisited_neighbors(current, visited_edges):
            if neighbor in selected:
                continue
            if excluded_faces is not None and neighbor in excluded_faces:
                continue
            if not valid_normals[neighbor]:
                continue
            if float(np.dot(unit_normals[neighbor], plane_normal)) < min_dot:
                continue
            triangle = vertices[faces[neighbor]]
            distances = np.abs((triangle - plane_origin) @ plane_normal)
            if float(np.max(distances)) > plane_tolerance_mm:
                continue
            selected.add(neighbor)
            queue.append(neighbor)
    return selected


def _members_within_plane_tolerance(
    *,
    unit_normals: np.ndarray,
    faces: np.ndarray,
    vertices: np.ndarray,
    face_list: list[int],
    plane_normal: np.ndarray,
    plane_origin: np.ndarray,
    min_dot: float,
    plane_tolerance_mm: float,
) -> np.ndarray:
    member_dots = unit_normals[face_list] @ plane_normal
    member_tris = vertices[faces[face_list]]
    member_dists = np.max(
        np.abs(np.einsum("ijk,k->ij", member_tris - plane_origin, plane_normal)),
        axis=1,
    )
    return (member_dots >= min_dot - 1e-12) & (member_dists <= plane_tolerance_mm + 1e-12)


def _select_planar_component_from_arrays(
    *,
    unit_normals: np.ndarray,
    valid_normals: np.ndarray,
    faces: np.ndarray,
    vertices: np.ndarray,
    area_faces: np.ndarray,
    adjacency: _EdgeFaceAdjacency,
    face_index: int,
    angle_tolerance_deg: float,
    plane_tolerance_mm: float,
    include_same_plane_disconnected: bool = False,
    excluded_faces: set[int] | None = None,
) -> SurfaceSelection:
    if face_index < 0 or face_index >= len(faces):
        raise ModelSurfaceError(MODEL_SURFACE_INVALID_FACE_INDEX)
    if excluded_faces is not None and face_index in excluded_faces:
        raise ModelSurfaceError(MODEL_SURFACE_NO_PLANAR_REGION)

    if not valid_normals[face_index]:
        raise ModelSurfaceError(MODEL_SURFACE_NO_PLANAR_REGION)

    seed = int(face_index)
    seed_normal = unit_normals[seed]
    seed_triangle = vertices[faces[seed]]
    seed_centroid = seed_triangle.mean(axis=0)
    seed_area = max(float(area_faces[seed]), 1e-9)

    min_dot = math.cos(math.radians(angle_tolerance_deg))
    weighted_normal_sum = seed_normal * seed_area
    weighted_origin_sum = seed_centroid * seed_area
    weight_total = seed_area
    avg_normal = seed_normal.copy()
    avg_origin = seed_centroid.copy()

    selected: set[int] = {seed}
    visited_edges: set[tuple[int, int]] = set()
    pending: deque[int] = deque(adjacency.iter_unvisited_neighbors(seed, visited_edges))

    while pending:
        current = pending.popleft()
        if current in selected:
            continue
        if excluded_faces is not None and current in excluded_faces:
            continue
        if not valid_normals[current]:
            continue
        current_normal = unit_normals[current]
        if float(np.dot(current_normal, avg_normal)) < min_dot:
            continue
        triangle = vertices[faces[current]]
        distances = np.abs((triangle - avg_origin) @ avg_normal)
        if float(np.max(distances)) > plane_tolerance_mm:
            continue

        selected.add(current)
        face_weight = max(float(area_faces[current]), 1e-9)
        weighted_normal_sum = weighted_normal_sum + current_normal * face_weight
        weighted_origin_sum = weighted_origin_sum + triangle.mean(axis=0) * face_weight
        weight_total += face_weight
        running_len = float(np.linalg.norm(weighted_normal_sum))
        if running_len > 1e-12:
            avg_normal = weighted_normal_sum / running_len
            avg_origin = weighted_origin_sum / weight_total

        for neighbor in adjacency.iter_unvisited_neighbors(current, visited_edges):
            if neighbor not in selected:
                pending.append(neighbor)

    # Each failed fit removes at least one member. If the fitted plane drifts
    # away from the clicked triangle, restart once from its fixed plane.
    for attempt in range(2):
        if attempt:
            selected = _grow_from_fixed_plane(
                unit_normals=unit_normals, valid_normals=valid_normals,
                faces=faces, vertices=vertices, adjacency=adjacency,
                seed=seed, plane_normal=seed_normal, plane_origin=seed_centroid,
                min_dot=min_dot, plane_tolerance_mm=plane_tolerance_mm, excluded_faces=excluded_faces,
            )
            avg_normal, avg_origin = seed_normal, seed_centroid
        if include_same_plane_disconnected and len(faces) > len(selected):
            dots = unit_normals @ avg_normal
            candidate_indices = np.flatnonzero(valid_normals & (dots >= min_dot))
            distances = (vertices[faces[candidate_indices]] - avg_origin) @ avg_normal
            # The connected patch may curve, but a nearby parallel step is a different height.
            height_tol = min(plane_tolerance_mm, MIN_SURFACE_PLANE_TOLERANCE_MM)
            selected.update(candidate_indices[np.max(np.abs(distances), axis=1) <= height_tol].tolist())
        limit = max(_MAX_PLANE_REFINEMENT_ITERATIONS, min(len(selected) + 2, _HARD_PLANE_REFINEMENT_CAP))
        for _ in range(limit):
            members = sorted(selected)
            final_normal, final_origin = _fit_area_weighted_plane(
                unit_normals=unit_normals, vertices=vertices, faces=faces,
                area_faces=area_faces, face_list=members, fallback_normal=seed_normal,
            )
            in_tol = _members_within_plane_tolerance(
                unit_normals=unit_normals, vertices=vertices, faces=faces,
                face_list=members, plane_normal=final_normal, plane_origin=final_origin,
                min_dot=min_dot, plane_tolerance_mm=plane_tolerance_mm,
            )
            if in_tol.all():
                break
            selected = set(np.asarray(members)[in_tol].tolist())
            if seed not in selected:
                break
            if not include_same_plane_disconnected:
                selected = _connected_subset(adjacency, selected, seed)
        if in_tol.all():
            break
    else:
        selected, final_normal, final_origin = {seed}, seed_normal, seed_centroid

    selected_indices = tuple(sorted(selected))
    selected_list = list(selected_indices)
    selected_areas = area_faces[selected_list]
    area = float(np.sum(selected_areas))

    return SurfaceSelection(
        face_indices=selected_indices,
        normal=tuple(float(value) for value in final_normal),
        plane_origin=tuple(float(value) for value in final_origin),
        area_mm2=area,
        face_count=len(selected_indices),
    )
