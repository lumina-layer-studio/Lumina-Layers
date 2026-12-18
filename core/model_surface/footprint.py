from __future__ import annotations

import numpy as np
import shapely.geometry as sg
import shapely.ops as so
from shapely.validation import make_valid
import trimesh

from core.model_surface.types import ModelSurfaceError, PlaneFrame, SurfaceFootprint

_MICRO_GAP_CLOSE_MM = 1e-4
_MIN_PHYSICAL_HOLE_AREA_MM2 = 0.01


def build_surface_footprint(
    mesh: trimesh.Trimesh,
    face_indices: tuple[int, ...],
) -> SurfaceFootprint:
    """Project selected mesh faces into a 2D footprint with holes.

    将选中的模型面片投影为带孔洞信息的二维轮廓。

    Args:
        mesh: Source triangle mesh.
            源三角网格。
        face_indices: Selected face indices that belong to one planar surface.
            属于同一平面的已选面索引。

    Returns:
        Two-dimensional footprint in the selected plane's local frame.
        选中平面局部坐标系中的二维轮廓。

    Raises:
        ModelSurfaceError: If the selection is empty or cannot form a valid
            polygon.
            当选择为空或无法形成有效多边形时抛出。
    """

    if not face_indices:
        raise ModelSurfaceError("Surface selection is empty.")

    frame = _frame_from_faces(mesh, face_indices)
    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    selected_faces = faces[list(face_indices)]
    projected = _project(frame, vertices[selected_faces.reshape(-1)]).reshape((-1, 3, 2))

    polygons = []
    for triangle in projected:
        polygon = sg.Polygon(triangle)
        if polygon.area > 1e-9:
            polygons.append(polygon)
    if not polygons:
        raise ModelSurfaceError("Selected surface footprint is empty.")

    merged = so.unary_union(polygons)
    if not merged.is_valid:
        merged = make_valid(merged)
    # Close hairline numerical cracks between slightly non-coplanar projected
    # triangles (e.g., float32 noise or gentle micro-curvature) without
    # altering real physical contours or holes.
    if merged.geom_type in {"MultiPolygon", "GeometryCollection"} or (
        isinstance(merged, sg.Polygon)
        and any(sg.Polygon(ring).area < _MIN_PHYSICAL_HOLE_AREA_MM2 for ring in merged.interiors)
    ):
        closed = merged.buffer(_MICRO_GAP_CLOSE_MM, join_style=2).buffer(
            -_MICRO_GAP_CLOSE_MM, join_style=2
        )
        if not closed.is_valid:
            closed = make_valid(closed)
        if not closed.is_empty:
            merged = closed
    merged = _select_largest_polygon(merged)
    if merged is None or merged.area <= 0.0:
        raise ModelSurfaceError("Selected surface footprint is invalid.")

    # Filter out microscopic numerical sliver holes while preserving real cutouts.
    real_holes = tuple(
        tuple((float(x), float(y)) for x, y in ring.coords)
        for ring in merged.interiors
        if sg.Polygon(ring).area >= _MIN_PHYSICAL_HOLE_AREA_MM2
    )
    cleaned_polygon = sg.Polygon(merged.exterior, holes=real_holes)
    if not cleaned_polygon.is_valid:
        cleaned_polygon = _select_largest_polygon(make_valid(cleaned_polygon)) or merged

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


def _select_largest_polygon(geometry) -> sg.Polygon | None:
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
    normal = np.sum(face_normals * weights[:, None], axis=0)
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
