from __future__ import annotations

import math

import numpy as np
import trimesh

from core.model_surface.types import (
    DEFAULT_SURFACE_ANGLE_TOLERANCE_DEG,
    DEFAULT_SURFACE_PLANE_TOLERANCE_MM,
    ModelSurfaceError,
    SurfaceCandidate,
    SurfaceSelection,
    SurfaceSelectionOptions,
)
from core.model_surface.validation import MODEL_SURFACE_NO_PLANAR_REGION

SLICER_SURFACE_PICK_LIMIT = 254


def select_planar_component(
    mesh: trimesh.Trimesh,
    face_index: int,
    *,
    angle_tolerance_deg: float = DEFAULT_SURFACE_ANGLE_TOLERANCE_DEG,
    plane_tolerance_mm: float = DEFAULT_SURFACE_PLANE_TOLERANCE_MM,
    include_same_plane_disconnected: bool = False,
) -> SurfaceSelection:
    """Select connected faces that stay on the seed face's plane (or gentle micro-curve).

    选择与种子三角面连通且仍位于同一平面或微曲面容差内的面片。

    Args:
        mesh: Source triangle mesh.
            源三角网格。
        face_index: Hit triangle index used as the seed.
            作为种子的命中三角面索引。
        angle_tolerance_deg: Maximum normal angle difference in degrees.
            允许的法线角度差，单位为度。
        plane_tolerance_mm: Maximum vertex distance from the fitted plane.
            顶点到拟合平面的最大距离，单位为毫米。
        include_same_plane_disconnected: Also include disconnected coplanar islands.
            是否同时包含同一平面上不连通的岛状面片。

    Returns:
        Connected planar selection with face indices and area.
        包含面索引和面积的连通平面选择结果。

    Raises:
        ModelSurfaceError: If the requested face is invalid or no planar
            component can be selected.
            当面索引无效或无法选中平面区域时抛出。
    """

    options = SurfaceSelectionOptions(
        angle_tolerance_deg=angle_tolerance_deg,
        plane_tolerance_mm=plane_tolerance_mm,
        include_same_plane_disconnected=include_same_plane_disconnected,
    ).clamped()

    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    area_faces = np.asarray(mesh.area_faces, dtype=np.float64)
    adjacency = _build_face_adjacency(faces)
    return _select_planar_component_from_arrays(
        normals=normals,
        faces=faces,
        vertices=vertices,
        area_faces=area_faces,
        adjacency=adjacency,
        face_index=face_index,
        angle_tolerance_deg=options.angle_tolerance_deg,
        plane_tolerance_mm=options.plane_tolerance_mm,
        include_same_plane_disconnected=options.include_same_plane_disconnected,
    )


def list_planar_surface_candidates(
    mesh: trimesh.Trimesh,
    *,
    angle_tolerance_deg: float = DEFAULT_SURFACE_ANGLE_TOLERANCE_DEG,
    plane_tolerance_mm: float = DEFAULT_SURFACE_PLANE_TOLERANCE_MM,
    min_area_mm2: float = 5.0,
    max_candidates: int = SLICER_SURFACE_PICK_LIMIT,
) -> tuple[SurfaceCandidate, ...]:
    """List large planar/quasi-planar candidates suitable for slicer-style face picking.

    列出适合切片软件式选面的较大平面/微曲面候选区域。
    """

    options = SurfaceSelectionOptions(
        angle_tolerance_deg=angle_tolerance_deg,
        plane_tolerance_mm=plane_tolerance_mm,
    ).clamped()

    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    area_faces = np.asarray(mesh.area_faces, dtype=np.float64)
    adjacency = _build_face_adjacency(faces)
    visited: set[int] = set()
    candidates: list[SurfaceCandidate] = []

    from core.model_surface.footprint import build_surface_footprint

    # Seed from largest faces first so stable flat regions anchor the running
    # plane frame instead of noisy sliver triangles on a fillet border.
    order = np.argsort(-area_faces, kind="stable")
    for raw_face_index in order:
        face_index = int(raw_face_index)
        if face_index in visited:
            continue
        if not np.isfinite(area_faces[face_index]) or area_faces[face_index] <= 1e-10:
            visited.add(face_index)
            continue
        try:
            selection = _select_planar_component_from_arrays(
                normals=normals,
                faces=faces,
                vertices=vertices,
                area_faces=area_faces,
                adjacency=adjacency,
                face_index=face_index,
                angle_tolerance_deg=options.angle_tolerance_deg,
                plane_tolerance_mm=options.plane_tolerance_mm,
                include_same_plane_disconnected=False,
            )
        except ModelSurfaceError:
            visited.add(face_index)
            continue

        visited.update(selection.face_indices)
        if selection.area_mm2 < min_area_mm2:
            continue
        try:
            footprint = build_surface_footprint(mesh, selection.face_indices)
        except ModelSurfaceError:
            continue

        seed_face = int(selection.face_indices[0])
        candidates.append(
            SurfaceCandidate(
                id=surface_candidate_id(seed_face),
                face_index=seed_face,
                face_indices=selection.face_indices,
                normal=selection.normal,
                plane_origin=selection.plane_origin,
                area_mm2=selection.area_mm2,
                face_count=selection.face_count,
                footprint=footprint,
            )
        )

    candidates.sort(key=lambda candidate: candidate.area_mm2, reverse=True)
    return tuple(candidates[: max(0, max_candidates)])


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


def _select_planar_component_from_arrays(
    *,
    normals: np.ndarray,
    faces: np.ndarray,
    vertices: np.ndarray,
    area_faces: np.ndarray,
    adjacency: dict[int, list[int]],
    face_index: int,
    angle_tolerance_deg: float,
    plane_tolerance_mm: float,
    include_same_plane_disconnected: bool = False,
) -> SurfaceSelection:
    if face_index < 0 or face_index >= len(faces):
        raise ModelSurfaceError(MODEL_SURFACE_NO_PLANAR_REGION)

    seed_normal = normals[face_index]
    normal_len = float(np.linalg.norm(seed_normal))
    if not np.isfinite(normal_len) or normal_len <= 1e-12:
        raise ModelSurfaceError(MODEL_SURFACE_NO_PLANAR_REGION)
    seed_normal = seed_normal / normal_len

    seed_triangle = vertices[faces[face_index]]
    seed_centroid = seed_triangle.mean(axis=0)
    seed_area = max(float(area_faces[face_index]), 1e-9)

    min_dot = math.cos(math.radians(angle_tolerance_deg))
    # Running area-weighted plane normal and origin absorb per-triangle
    # floating-point jitter so clicking a slightly noisy triangle still grows
    # across the entire physical face.
    weighted_normal_sum = seed_normal * seed_area
    weighted_origin_sum = seed_centroid * seed_area
    weight_total = seed_area
    avg_normal = seed_normal.copy()
    avg_origin = seed_centroid.copy()

    selected: set[int] = {int(face_index)}
    pending: list[int] = list(adjacency.get(int(face_index), ()))

    while pending:
        current = pending.pop()
        if current in selected:
            continue
        current_normal = normals[current]
        current_len = float(np.linalg.norm(current_normal))
        if not np.isfinite(current_len) or current_len <= 1e-12:
            continue
        current_normal = current_normal / current_len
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

        for neighbor in adjacency.get(current, ()):
            if neighbor not in selected:
                pending.append(neighbor)

    if include_same_plane_disconnected and len(faces) > len(selected):
        normal_lens = np.linalg.norm(normals, axis=1)
        valid_mask = np.isfinite(normal_lens) & (normal_lens > 1e-12)
        unit_normals = np.zeros_like(normals)
        unit_normals[valid_mask] = normals[valid_mask] / normal_lens[valid_mask, None]
        dots = unit_normals @ avg_normal
        candidate_indices = np.flatnonzero(valid_mask & (dots >= min_dot))
        for raw_idx in candidate_indices:
            idx = int(raw_idx)
            if idx in selected:
                continue
            triangle = vertices[faces[idx]]
            distances = np.abs((triangle - avg_origin) @ avg_normal)
            if float(np.max(distances)) <= plane_tolerance_mm:
                selected.add(idx)

    if not selected:
        raise ModelSurfaceError(MODEL_SURFACE_NO_PLANAR_REGION)

    selected_indices = tuple(sorted(selected))
    selected_list = list(selected_indices)
    selected_areas = area_faces[selected_list]
    area = float(np.sum(selected_areas))

    # Recompute final area-weighted plane normal and centroid cleanly.
    weights = np.maximum(selected_areas, 1e-9)
    final_normal = np.sum(normals[selected_list] * weights[:, None], axis=0)
    final_normal_len = float(np.linalg.norm(final_normal))
    if final_normal_len > 1e-12:
        final_normal = final_normal / final_normal_len
    else:
        final_normal = avg_normal
    centroids = vertices[faces[selected_list]].mean(axis=1)
    final_origin = np.sum(centroids * weights[:, None], axis=0) / float(np.sum(weights))

    return SurfaceSelection(
        face_indices=selected_indices,
        normal=tuple(float(value) for value in final_normal),
        plane_origin=tuple(float(value) for value in final_origin),
        area_mm2=area,
        face_count=len(selected_indices),
    )


def _build_face_adjacency(faces: np.ndarray) -> dict[int, list[int]]:
    """Build undirected edge-based face adjacency including non-manifold edges.

    Unlike ``trimesh.Trimesh.face_adjacency`` (which drops edges shared by
    more than two triangles), an explicit edge-to-faces map keeps planar
    connectivity intact across non-manifold seams.
    """

    edge_to_faces: dict[tuple[int, int], list[int]] = {}
    for face_idx, (a, b, c) in enumerate(faces):
        ia, ib, ic = int(a), int(b), int(c)
        if ia == ib or ib == ic or ic == ia:
            continue
        for u, v in ((ia, ib), (ib, ic), (ic, ia)):
            key = (u, v) if u < v else (v, u)
            edge_to_faces.setdefault(key, []).append(face_idx)

    adjacency: dict[int, list[int]] = {}
    for incident_faces in edge_to_faces.values():
        count = len(incident_faces)
        if count < 2:
            continue
        for i in range(count):
            left = incident_faces[i]
            neighbors = adjacency.setdefault(left, [])
            for j in range(count):
                if i != j:
                    neighbors.append(incident_faces[j])
    return adjacency
