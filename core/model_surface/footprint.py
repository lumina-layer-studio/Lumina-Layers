from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np
import shapely.geometry as sg
from shapely.geometry.base import BaseGeometry
import shapely.ops as so
from shapely.validation import make_valid
import trimesh

from core.model_surface.cleanup import (
    _mesh_geometry_fingerprint,
    analyze_closed_shells,
)
from core.model_surface.types import ModelSurfaceError, PlaneFrame, SurfaceFootprint
from core.model_surface.validation import (
    MODEL_SURFACE_MULTI_ISLAND_UNSUPPORTED,
    MODEL_SURFACE_NO_PLANAR_REGION,
    _REBUILT_GROUP_FACE_RANGES_KEY,
    get_prepared_boolean_mesh_with_face_map,
)

_MICRO_GAP_CLOSE_MM = 1e-4
_MIN_PHYSICAL_ISLAND_AREA_MM2 = 1e-6
_MIN_NUMERICAL_HOLE_AREA_MM2 = 1e-9
_LOCAL_SURFACE_MATCH_TOL_MM = 2e-4
_LOCAL_NORMAL_MATCH_MIN_DOT = math.cos(math.radians(0.5))


@dataclass(frozen=True)
class _FootprintBooleanContext:
    """Precomputed per-call shell/boolean context reused across candidate footprints."""

    needs_clip: bool
    prepared_mesh: trimesh.Trimesh | None = None
    face_map: np.ndarray | None = None
    untouched_count: int = 0
    prepared_vertices: np.ndarray | None = None
    prepared_faces: np.ndarray | None = None
    prepared_unit_normals: np.ndarray | None = None
    prepared_valid_normals: np.ndarray | None = None
    prepared_area_faces: np.ndarray | None = None
    face_to_shell: np.ndarray | None = None
    rebuilt_group_ranges: dict[int, tuple[int, int]] | None = None


def prepare_footprint_boolean_context(
    mesh: trimesh.Trimesh,
    *,
    _fingerprint: tuple[tuple[int, ...], tuple[int, ...], bytes] | None = None,
) -> _FootprintBooleanContext:
    """Validate geometry digest once and prepare boolean clipping context for a call.

    Single-shell and non-intersecting meshes return ``needs_clip=False`` after a
    single digest check so candidate enumeration never re-hashes the whole mesh
    per candidate.
    """

    if len(mesh.faces) == 0 or not mesh.is_watertight:
        return _FootprintBooleanContext(needs_clip=False)

    fingerprint = (
        _fingerprint if _fingerprint is not None else _mesh_geometry_fingerprint(mesh)
    )
    analysis = analyze_closed_shells(mesh, _fingerprint=fingerprint)
    if analysis.status != "ok" or not analysis.any_needs_union:
        return _FootprintBooleanContext(needs_clip=False)

    prepared_mesh, face_map = get_prepared_boolean_mesh_with_face_map(
        mesh,
        _analysis=analysis,
        _fingerprint=fingerprint,
    )
    if face_map is None:
        return _FootprintBooleanContext(needs_clip=False)

    untouched_count = int(np.count_nonzero(face_map >= 0))
    prepared_vertices = np.asarray(prepared_mesh.vertices, dtype=np.float64)
    prepared_faces = np.asarray(prepared_mesh.faces, dtype=np.int64)
    prepared_normals = np.asarray(prepared_mesh.face_normals, dtype=np.float64)
    normal_lens = np.linalg.norm(prepared_normals, axis=1)
    valid_normals = np.isfinite(normal_lens) & (normal_lens > 1e-12)
    unit_normals = np.zeros_like(prepared_normals, dtype=np.float64)
    unit_normals[valid_normals] = (
        prepared_normals[valid_normals] / normal_lens[valid_normals, None]
    )
    prepared_area_faces = np.asarray(prepared_mesh.area_faces, dtype=np.float64)

    face_to_shell = np.full(len(mesh.faces), -1, dtype=np.int64)
    for shell_idx, comp_faces in enumerate(analysis.components):
        face_to_shell[comp_faces] = shell_idx

    raw_ranges = (
        prepared_mesh.metadata.get(_REBUILT_GROUP_FACE_RANGES_KEY)
        if isinstance(prepared_mesh.metadata, dict)
        else None
    )
    rebuilt_group_ranges = (
        dict(raw_ranges) if isinstance(raw_ranges, dict) else None
    )
    return _FootprintBooleanContext(
        needs_clip=True,
        prepared_mesh=prepared_mesh,
        face_map=face_map,
        untouched_count=untouched_count,
        prepared_vertices=prepared_vertices,
        prepared_faces=prepared_faces,
        prepared_unit_normals=unit_normals,
        prepared_valid_normals=valid_normals,
        prepared_area_faces=prepared_area_faces,
        face_to_shell=face_to_shell,
        rebuilt_group_ranges=rebuilt_group_ranges,
    )


def valid_polygonal_area(geometry: BaseGeometry | None) -> sg.Polygon | sg.MultiPolygon | None:
    """Keep printable faces, including both lobes of a self-crossing ring."""
    if geometry is None or geometry.is_empty:
        return None
    # A self-crossing ring can have zero signed area before repair.
    if not geometry.is_valid:
        geometry = make_valid(geometry)
    if isinstance(geometry, (sg.Polygon, sg.MultiPolygon)):
        return geometry if geometry.area > 0 else None
    # Repairs can return nested collections containing collapsed lines or points.
    polygons = polygon_components(geometry)
    if not polygons:
        return None
    return polygons[0] if len(polygons) == 1 else so.unary_union(polygons)


def polygon_components(
    geometry: BaseGeometry,
) -> list[sg.Polygon]:
    if geometry is None or geometry.is_empty:
        return []
    if isinstance(geometry, sg.Polygon):
        return [geometry] if geometry.area > 0.0 else []
    if isinstance(geometry, (sg.MultiPolygon, sg.GeometryCollection)):
        components: list[sg.Polygon] = []
        for child in geometry.geoms:
            components.extend(polygon_components(child))
        return components
    return []


def build_surface_footprint(
    mesh: trimesh.Trimesh,
    face_indices: tuple[int, ...],
    *,
    _boolean_context: _FootprintBooleanContext | None = None,
) -> SurfaceFootprint:
    """Project selected mesh faces into a single-ring 2D footprint with true holes.

    将选中的模型面片投影为带真实孔洞信息的单外环二维轮廓；真实孔洞从原网格拓扑边界识别，
    不被数值缝隙闭合误删；多岛选区在单环契约下显式拒绝。
    """

    if not face_indices:
        raise ModelSurfaceError("Surface selection is empty.")

    frame = _frame_from_faces(mesh, face_indices)
    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    selected_faces = faces[list(face_indices)]

    # First attempt exact topological boundary-loop extraction from the selected
    # mesh patch. Real physical holes (even < 0.01 mm^2) are exact boundary loops
    # in the mesh, whereas internal shared edges produce zero boundary loops.
    topo_outer_loops, topo_hole_loops, topo_clean = _extract_projected_boundary_loops(
        vertices=vertices,
        selected_faces=selected_faces,
        frame=frame,
    )

    if topo_clean and len(topo_outer_loops) > 1:
        physical_outers = [
            loop
            for loop in topo_outer_loops
            if sg.Polygon(loop).area > _MIN_PHYSICAL_ISLAND_AREA_MM2
        ]
        if len(physical_outers) > 1:
            raise ModelSurfaceError(MODEL_SURFACE_MULTI_ISLAND_UNSUPPORTED)

    cleaned_polygon: sg.Polygon | None = None
    if topo_clean and len(topo_outer_loops) == 1:
        candidate = sg.Polygon(topo_outer_loops[0], holes=topo_hole_loops)
        if candidate.is_valid and candidate.area > 0.0:
            cleaned_polygon = candidate

    if cleaned_polygon is None:
        cleaned_polygon = _build_footprint_via_union(
            vertices=vertices,
            selected_faces=selected_faces,
            frame=frame,
            has_topological_holes=bool(topo_hole_loops) or not topo_clean,
        )

    frame, cleaned_polygon = _clip_footprint_to_boolean_exposed_surface(
        mesh=mesh,
        face_indices=face_indices,
        frame=frame,
        polygon=cleaned_polygon,
        boolean_context=_boolean_context,
    )

    minx, miny, maxx, maxy = cleaned_polygon.bounds
    return SurfaceFootprint(
        frame=frame,
        outer=tuple((float(x), float(y)) for x, y in cleaned_polygon.exterior.coords),
        holes=tuple(
            tuple((float(x), float(y)) for x, y in ring.coords)
            for ring in cleaned_polygon.interiors
        ),
        bounds_min=(float(minx), float(miny)),
        bounds_max=(float(maxx), float(maxy)),
        bounds_width_mm=float(maxx - minx),
        bounds_height_mm=float(maxy - miny),
        area_mm2=float(cleaned_polygon.area),
        hole_count=len(cleaned_polygon.interiors),
        face_indices=tuple(int(index) for index in face_indices),
    )


def _extract_projected_boundary_loops(
    *,
    vertices: np.ndarray,
    selected_faces: np.ndarray,
    frame: PlaneFrame,
) -> tuple[list[list[tuple[float, float]]], list[list[tuple[float, float]]], bool]:
    """Trace directed boundary loops of the selected triangle patch and project to 2D."""

    directed_counts: dict[tuple[int, int], int] = {}
    for a, b, c in selected_faces:
        ia, ib, ic = int(a), int(b), int(c)
        if ia == ib or ib == ic or ic == ia:
            continue
        for u, v in ((ia, ib), (ib, ic), (ic, ia)):
            directed_counts[(u, v)] = directed_counts.get((u, v), 0) + 1

    outgoing: dict[int, list[int]] = {}
    for (u, v), count in directed_counts.items():
        opp_count = directed_counts.get((v, u), 0)
        net = count - opp_count
        if net <= 0:
            continue
        if net > 1:
            return [], [], False
        outgoing.setdefault(u, []).append(v)

    if not outgoing:
        return [], [], False

    # Any pinch vertex (branching boundary) falls back to Shapely union.
    if any(len(targets) != 1 for targets in outgoing.values()):
        return [], [], False

    next_vertex = {u: targets[0] for u, targets in outgoing.items()}
    visited: set[int] = set()
    outer_loops: list[list[tuple[float, float]]] = []
    hole_loops: list[list[tuple[float, float]]] = []

    for start in next_vertex:
        if start in visited:
            continue
        loop_ids: list[int] = []
        current = start
        while current not in visited:
            visited.add(current)
            loop_ids.append(current)
            nxt = next_vertex.get(current)
            if nxt is None:
                return [], [], False
            current = nxt
        if current != start or len(loop_ids) < 3:
            return [], [], False

        pts_2d = _project(frame, vertices[loop_ids])
        signed_area = _signed_polygon_area_2d(pts_2d)
        if abs(signed_area) <= _MIN_NUMERICAL_HOLE_AREA_MM2:
            continue
        ring = [(float(x), float(y)) for x, y in pts_2d]
        ring.append(ring[0])
        if signed_area > 0.0:
            outer_loops.append(ring)
        else:
            hole_loops.append(ring)

    return outer_loops, hole_loops, bool(outer_loops)


def _signed_polygon_area_2d(points: np.ndarray) -> float:
    x = points[:, 0]
    y = points[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def _build_footprint_via_union(
    *,
    vertices: np.ndarray,
    selected_faces: np.ndarray,
    frame: PlaneFrame,
    has_topological_holes: bool,
) -> sg.Polygon:
    projected = _project(frame, vertices[selected_faces.reshape(-1)]).reshape((-1, 3, 2))
    polygons = []
    for triangle in projected:
        polygon = sg.Polygon(triangle)
        if polygon.area > 1e-9:
            polygons.append(polygon)
    if not polygons:
        raise ModelSurfaceError("Selected surface footprint is empty.")

    merged: BaseGeometry = so.unary_union(polygons)
    if not merged.is_valid:
        merged = make_valid(merged)

    # Only close microscopic numerical cracks when the patch has NO real
    # topological holes, so real small holes are never eroded or eliminated.
    if not has_topological_holes and (
        merged.geom_type in {"MultiPolygon", "GeometryCollection"}
        or (isinstance(merged, sg.Polygon) and len(merged.interiors) > 0)
    ):
        closed = merged.buffer(_MICRO_GAP_CLOSE_MM, join_style=2).buffer(
            -_MICRO_GAP_CLOSE_MM, join_style=2
        )
        if not closed.is_valid:
            closed = make_valid(closed)
        if not closed.is_empty:
            merged = closed

    physical_polygons = _extract_physical_polygons(merged)
    if not physical_polygons:
        raise ModelSurfaceError("Selected surface footprint is invalid.")
    if len(physical_polygons) > 1:
        raise ModelSurfaceError(MODEL_SURFACE_MULTI_ISLAND_UNSUPPORTED)

    chosen = physical_polygons[0]
    if not has_topological_holes and len(chosen.interiors) > 0:
        real_holes = tuple(
            tuple((float(x), float(y)) for x, y in ring.coords)
            for ring in chosen.interiors
            if sg.Polygon(ring).area > _MIN_PHYSICAL_ISLAND_AREA_MM2
        )
        candidate = sg.Polygon(chosen.exterior, holes=real_holes)
        if candidate.is_valid and candidate.area > 0.0:
            chosen = candidate
    return chosen


def _extract_physical_polygons(geometry: BaseGeometry | None) -> list[sg.Polygon]:
    if geometry is None or geometry.is_empty:
        return []
    if isinstance(geometry, sg.Polygon):
        return [geometry] if geometry.area > _MIN_PHYSICAL_ISLAND_AREA_MM2 else []
    if isinstance(geometry, (sg.MultiPolygon, sg.GeometryCollection)):
        return [
            item
            for item in geometry.geoms
            if isinstance(item, sg.Polygon) and item.area > _MIN_PHYSICAL_ISLAND_AREA_MM2
        ]
    return []


def _select_largest_polygon(geometry: BaseGeometry | None) -> sg.Polygon | None:
    if geometry is None or geometry.is_empty:
        return None
    if isinstance(geometry, sg.Polygon):
        return geometry if geometry.area > 0.0 else None
    if isinstance(geometry, (sg.MultiPolygon, sg.GeometryCollection)):
        polys = [
            item
            for item in geometry.geoms
            if isinstance(item, sg.Polygon) and item.area > 0.0
        ]
        if polys:
            return max(polys, key=lambda item: item.area)
    return None


def _frame_from_faces(mesh: trimesh.Trimesh, face_indices: tuple[int, ...]) -> PlaneFrame:
    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    index_list = list(face_indices)
    area_faces = np.asarray(mesh.area_faces, dtype=np.float64)
    weights = np.maximum(area_faces[index_list], 1e-9)
    centroids = vertices[faces[index_list]].mean(axis=1)
    origin = np.sum(centroids * weights[:, None], axis=0) / float(np.sum(weights))

    face_normals = np.asarray(mesh.face_normals[index_list], dtype=np.float64)
    normal_lens = np.linalg.norm(face_normals, axis=1)
    valid = np.isfinite(normal_lens) & (normal_lens > 1e-12)
    unit_normals = np.zeros_like(face_normals, dtype=np.float64)
    unit_normals[valid] = face_normals[valid] / normal_lens[valid, None]
    normal = np.sum(unit_normals * weights[:, None], axis=0)
    normal_len = float(np.linalg.norm(normal))
    if normal_len <= 0.0:
        raise ModelSurfaceError("Selected surface has invalid normal.")
    normal = normal / normal_len

    u_axis = _project_axis_onto_plane(np.array([1.0, 0.0, 0.0]), normal)
    if u_axis is None:
        u_axis = _project_axis_onto_plane(np.array([0.0, 1.0, 0.0]), normal)
    if u_axis is None:
        raise ModelSurfaceError("Selected surface frame is invalid.")
    v_axis = np.cross(normal, u_axis)
    v_axis = v_axis / np.linalg.norm(v_axis)

    return PlaneFrame(
        origin=tuple(float(value) for value in origin),
        normal=tuple(float(value) for value in normal),
        u_axis=tuple(float(value) for value in u_axis),
        v_axis=tuple(float(value) for value in v_axis),
    )


def _project_axis_onto_plane(axis: np.ndarray, normal: np.ndarray) -> np.ndarray | None:
    projected = axis - float(np.dot(axis, normal)) * normal
    length = float(np.linalg.norm(projected))
    if length <= 1e-9:
        return None
    return projected / length


def _rebuilt_triangles_match_original_surface(
    *,
    orig_tris: np.ndarray,
    orig_unit_normals: np.ndarray,
    orig_valid_normals: np.ndarray,
    rebuilt_tris: np.ndarray,
    rebuilt_unit_normals: np.ndarray,
    frame: PlaneFrame,
    height_tol_mm: float = _LOCAL_SURFACE_MATCH_TOL_MM,
    min_local_normal_dot: float = _LOCAL_NORMAL_MATCH_MIN_DOT,
) -> np.ndarray:
    """Verify each candidate rebuilt triangle lies on the original selected surface.

    Checks exact local height and outward normal at interior sample points
    (centroid and 3 inset corners) against the original selected triangles,
    never using the patch's global plane-fit residual as a loose matching band.
    """

    num_candidates = len(rebuilt_tris)
    if num_candidates == 0 or len(orig_tris) == 0:
        return np.zeros(num_candidates, dtype=bool)

    origin = np.asarray(frame.origin, dtype=np.float64)
    normal = np.asarray(frame.normal, dtype=np.float64)
    u_axis = np.asarray(frame.u_axis, dtype=np.float64)
    v_axis = np.asarray(frame.v_axis, dtype=np.float64)

    delta_orig = orig_tris - origin
    orig_u = delta_orig @ u_axis
    orig_v = delta_orig @ v_axis
    orig_h = delta_orig @ normal

    v0u, v1u, v2u = orig_u[:, 0], orig_u[:, 1], orig_u[:, 2]
    v0v, v1v, v2v = orig_v[:, 0], orig_v[:, 1], orig_v[:, 2]
    e1u = v1u - v0u
    e1v = v1v - v0v
    e2u = v2u - v0u
    e2v = v2v - v0v
    denom = e1u * e2v - e1v * e2u
    valid_orig = orig_valid_normals & np.isfinite(denom) & (np.abs(denom) > 1e-12)
    if not np.any(valid_orig):
        return np.zeros(num_candidates, dtype=bool)

    v0u = v0u[valid_orig]
    v0v = v0v[valid_orig]
    e1u = e1u[valid_orig]
    e1v = e1v[valid_orig]
    e2u = e2u[valid_orig]
    e2v = e2v[valid_orig]
    inv_denom = 1.0 / denom[valid_orig]
    h0 = orig_h[valid_orig, 0]
    h1 = orig_h[valid_orig, 1]
    h2 = orig_h[valid_orig, 2]
    o_normals = orig_unit_normals[valid_orig]

    centroids = rebuilt_tris.mean(axis=1)
    samples = np.empty((num_candidates, 4, 3), dtype=np.float64)
    samples[:, 0, :] = centroids
    samples[:, 1, :] = 0.98 * rebuilt_tris[:, 0, :] + 0.02 * centroids
    samples[:, 2, :] = 0.98 * rebuilt_tris[:, 1, :] + 0.02 * centroids
    samples[:, 3, :] = 0.98 * rebuilt_tris[:, 2, :] + 0.02 * centroids

    delta_samples = samples - origin
    sample_u = delta_samples @ u_axis
    sample_v = delta_samples @ v_axis
    sample_h = delta_samples @ normal

    matched_mask = np.zeros(num_candidates, dtype=bool)
    for idx in range(num_candidates):
        compat = np.flatnonzero((o_normals @ rebuilt_unit_normals[idx]) >= min_local_normal_dot)
        if compat.size == 0:
            continue
        qu = sample_u[idx][:, None]
        qv = sample_v[idx][:, None]
        qh = sample_h[idx][:, None]

        du = qu - v0u[compat][None, :]
        dv = qv - v0v[compat][None, :]
        inv_d = inv_denom[compat][None, :]
        alpha = (du * e2v[compat][None, :] - dv * e2u[compat][None, :]) * inv_d
        beta = (e1u[compat][None, :] * dv - e1v[compat][None, :] * du) * inv_d
        inside = (alpha >= -1e-6) & (beta >= -1e-6) & (alpha + beta <= 1.0 + 1e-6)
        if not np.all(np.any(inside, axis=1)):
            continue

        h_interp = (
            (1.0 - alpha - beta) * h0[compat][None, :]
            + alpha * h1[compat][None, :]
            + beta * h2[compat][None, :]
        )
        point_match = inside & (np.abs(qh - h_interp) <= height_tol_mm)
        if np.all(np.any(point_match, axis=1)):
            matched_mask[idx] = True

    return matched_mask


def _clip_footprint_to_boolean_exposed_surface(
    *,
    mesh: trimesh.Trimesh,
    face_indices: tuple[int, ...],
    frame: PlaneFrame,
    polygon: sg.Polygon,
    boolean_context: _FootprintBooleanContext | None = None,
) -> tuple[PlaneFrame, sg.Polygon]:
    """Clip a unioned-group patch footprint to its truly exposed exterior boundary.

    When intersecting positive shells undergo local boolean union, portions of
    originally selected faces may end up buried inside the merged solid.
    Untouched groups keep their exact original footprint; rebuilt groups are
    intersected only with exterior union triangles that match the original
    selected faces in exact local height and outward normal.
    """

    ctx = (
        boolean_context
        if boolean_context is not None
        else prepare_footprint_boolean_context(mesh)
    )
    if not ctx.needs_clip or ctx.face_map is None or ctx.prepared_faces is None:
        return frame, polygon

    face_map = ctx.face_map
    if all(
        0 <= int(idx) < len(face_map) and int(face_map[int(idx)]) >= 0
        for idx in face_indices
    ):
        return frame, polygon

    assert ctx.prepared_vertices is not None
    assert ctx.prepared_unit_normals is not None
    assert ctx.prepared_valid_normals is not None
    assert ctx.prepared_area_faces is not None

    # Narrow the rebuilt-face search to the specific unioned group(s) owning
    # the selected faces whenever per-group ranges are available.
    slice_ranges: list[tuple[int, int]] = []
    if ctx.face_to_shell is not None and ctx.rebuilt_group_ranges:
        seen_ranges: set[tuple[int, int]] = set()
        for raw_idx in face_indices:
            idx_i = int(raw_idx)
            if 0 <= idx_i < len(ctx.face_to_shell):
                shell_idx = int(ctx.face_to_shell[idx_i])
                rng = ctx.rebuilt_group_ranges.get(shell_idx)
                if rng is not None and rng not in seen_ranges:
                    seen_ranges.add(rng)
                    slice_ranges.append(rng)

    if slice_ranges:
        rebuilt_indices = np.concatenate(
            [np.arange(start, end, dtype=np.int64) for start, end in sorted(slice_ranges)]
        )
    else:
        rebuilt_indices = np.arange(
            ctx.untouched_count, len(ctx.prepared_faces), dtype=np.int64
        )

    if rebuilt_indices.size == 0:
        raise ModelSurfaceError(MODEL_SURFACE_NO_PLANAR_REGION)

    rebuilt_faces = ctx.prepared_faces[rebuilt_indices]
    origin = np.asarray(frame.origin, dtype=np.float64)
    normal = np.asarray(frame.normal, dtype=np.float64)

    orig_vertices = np.asarray(mesh.vertices, dtype=np.float64)
    orig_faces = np.asarray(mesh.faces, dtype=np.int64)
    index_list = [int(idx) for idx in face_indices]
    orig_tris = orig_vertices[orig_faces[index_list]]
    fit_residual = float(
        np.max(np.abs(np.einsum("ijk,k->ij", orig_tris - origin, normal)))
    )
    # Fast coarse bounding pre-filter only; exact local height & normal matching
    # below decides whether a rebuilt triangle genuinely belongs to the selection.
    coarse_band_mm = max(0.02, fit_residual + 1e-3)

    orig_normals = np.asarray(mesh.face_normals[index_list], dtype=np.float64)
    orig_lens = np.linalg.norm(orig_normals, axis=1)
    valid_orig = np.isfinite(orig_lens) & (orig_lens > 1e-12)
    orig_unit_normals = np.zeros_like(orig_normals, dtype=np.float64)
    orig_unit_normals[valid_orig] = (
        orig_normals[valid_orig] / orig_lens[valid_orig, None]
    )
    min_orig_dot = (
        float(np.min(orig_unit_normals[valid_orig] @ normal))
        if np.any(valid_orig)
        else 1.0
    )
    min_dot = min(math.cos(math.radians(5.0)), min_orig_dot - 1e-3)

    valid_rebuilt = ctx.prepared_valid_normals[rebuilt_indices]
    unit_rebuilt = ctx.prepared_unit_normals[rebuilt_indices]
    dots = unit_rebuilt @ normal

    prepared_vertices = ctx.prepared_vertices
    rebuilt_tris = prepared_vertices[rebuilt_faces]
    dists = np.max(
        np.abs(np.einsum("ijk,k->ij", rebuilt_tris - origin, normal)),
        axis=1,
    )
    rebuilt_areas = ctx.prepared_area_faces[rebuilt_indices]
    coarse_mask = (
        valid_rebuilt
        & (dots >= min_dot)
        & (dists <= coarse_band_mm)
        & np.isfinite(rebuilt_areas)
        & (rebuilt_areas > 1e-10)
    )
    candidate_faces = rebuilt_faces[coarse_mask]
    if len(candidate_faces) == 0:
        raise ModelSurfaceError(MODEL_SURFACE_NO_PLANAR_REGION)

    local_match_mask = _rebuilt_triangles_match_original_surface(
        orig_tris=orig_tris,
        orig_unit_normals=orig_unit_normals,
        orig_valid_normals=valid_orig,
        rebuilt_tris=rebuilt_tris[coarse_mask],
        rebuilt_unit_normals=unit_rebuilt[coarse_mask],
        frame=frame,
    )
    matching_faces = candidate_faces[local_match_mask]
    if len(matching_faces) == 0:
        raise ModelSurfaceError(MODEL_SURFACE_NO_PLANAR_REGION)

    projected = _project(
        frame, prepared_vertices[matching_faces.reshape(-1)]
    ).reshape((-1, 3, 2))
    exposed_polys: list[sg.Polygon] = []
    for tri_2d in projected:
        tri_poly = sg.Polygon(tri_2d)
        if tri_poly.area > 1e-9:
            exposed_polys.append(tri_poly)
    if not exposed_polys:
        raise ModelSurfaceError(MODEL_SURFACE_NO_PLANAR_REGION)

    exposed_union = so.unary_union(exposed_polys)
    if not exposed_union.is_valid:
        exposed_union = make_valid(exposed_union)

    clipped = polygon.intersection(exposed_union)
    if not clipped.is_valid:
        clipped = make_valid(clipped)

    physical_polygons = _extract_physical_polygons(clipped)
    if not physical_polygons:
        raise ModelSurfaceError(MODEL_SURFACE_NO_PLANAR_REGION)
    if len(physical_polygons) > 1:
        raise ModelSurfaceError(MODEL_SURFACE_MULTI_ISLAND_UNSUPPORTED)

    chosen = physical_polygons[0]
    anchor_2d = chosen.centroid
    if not chosen.contains(anchor_2d):
        anchor_2d = chosen.representative_point()
    dx = float(anchor_2d.x)
    dy = float(anchor_2d.y)

    u_axis = np.asarray(frame.u_axis, dtype=np.float64)
    v_axis = np.asarray(frame.v_axis, dtype=np.float64)
    new_origin = origin + u_axis * dx + v_axis * dy
    new_frame = PlaneFrame(
        origin=tuple(float(val) for val in new_origin),
        normal=frame.normal,
        u_axis=frame.u_axis,
        v_axis=frame.v_axis,
    )
    shifted_outer = [(float(x) - dx, float(y) - dy) for x, y in chosen.exterior.coords]
    shifted_holes = [
        [(float(x) - dx, float(y) - dy) for x, y in ring.coords]
        for ring in chosen.interiors
    ]
    shifted_poly = sg.Polygon(shifted_outer, holes=shifted_holes)
    if not shifted_poly.is_valid:
        repaired = make_valid(shifted_poly)
        extracted = _extract_physical_polygons(repaired)
        if not extracted:
            raise ModelSurfaceError(MODEL_SURFACE_NO_PLANAR_REGION)
        if len(extracted) > 1:
            raise ModelSurfaceError(MODEL_SURFACE_MULTI_ISLAND_UNSUPPORTED)
        shifted_poly = extracted[0]
    return new_frame, shifted_poly


def _project(frame: PlaneFrame, points: np.ndarray) -> np.ndarray:
    origin = np.asarray(frame.origin, dtype=np.float64)
    u_axis = np.asarray(frame.u_axis, dtype=np.float64)
    v_axis = np.asarray(frame.v_axis, dtype=np.float64)
    relative = points - origin
    return np.column_stack([relative @ u_axis, relative @ v_axis])
