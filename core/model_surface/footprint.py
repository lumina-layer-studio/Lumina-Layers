from __future__ import annotations

import numpy as np
import shapely.geometry as sg
from shapely.geometry.base import BaseGeometry
import shapely.ops as so
from shapely.validation import make_valid
import trimesh

from core.model_surface.types import ModelSurfaceError, PlaneFrame, SurfaceFootprint
from core.model_surface.validation import MODEL_SURFACE_MULTI_ISLAND_UNSUPPORTED

_MICRO_GAP_CLOSE_MM = 1e-4
_MIN_PHYSICAL_ISLAND_AREA_MM2 = 1e-6
_MIN_NUMERICAL_HOLE_AREA_MM2 = 1e-9


def build_surface_footprint(
    mesh: trimesh.Trimesh,
    face_indices: tuple[int, ...],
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


def _project(frame: PlaneFrame, points: np.ndarray) -> np.ndarray:
    origin = np.asarray(frame.origin, dtype=np.float64)
    u_axis = np.asarray(frame.u_axis, dtype=np.float64)
    v_axis = np.asarray(frame.v_axis, dtype=np.float64)
    relative = points - origin
    return np.column_stack([relative @ u_axis, relative @ v_axis])
