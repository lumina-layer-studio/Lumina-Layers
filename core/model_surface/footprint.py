from __future__ import annotations

from dataclasses import dataclass, replace
import math
from typing import TYPE_CHECKING

import numpy as np
import shapely
import shapely.geometry as sg
from shapely.affinity import affine_transform
from shapely.geometry.base import BaseGeometry
import shapely.ops as so
from shapely.strtree import STRtree
from shapely.validation import make_valid

from core.model_surface.cleanup import (
    _mesh_geometry_fingerprint,
    analyze_closed_shells,
)
from core.model_surface.types import ModelSurfaceError, PlaneFrame, SurfaceCandidate, SurfaceFootprint, SurfaceIsland
from core.model_surface.validation import (
    MODEL_SURFACE_NO_PLANAR_REGION,
    _REBUILT_GROUP_FACE_RANGES_KEY,
    get_prepared_boolean_mesh_with_face_map,
)

if TYPE_CHECKING:
    import trimesh

_MIN_PHYSICAL_ISLAND_AREA_MM2 = 0.05
_LOCAL_SURFACE_MATCH_TOL_MM = 2e-4
_LOCAL_NORMAL_MATCH_MIN_DOT = math.cos(math.radians(0.5))


@dataclass(frozen=True)
class _FootprintBooleanContext:
    """Precomputed per-call shell/boolean context reused across candidate footprints."""

    needs_clip: bool
    prepared_mesh: trimesh.Trimesh | None = None
    face_map: np.ndarray | None = None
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

    face_to_shell = np.full(len(mesh.faces), -1, dtype=np.int64)
    for shell_idx, comp_faces in enumerate(analysis.components):
        face_to_shell[comp_faces] = shell_idx

    return _FootprintBooleanContext(
        needs_clip=True,
        prepared_mesh=prepared_mesh,
        face_map=face_map,
        face_to_shell=face_to_shell,
        rebuilt_group_ranges=prepared_mesh.metadata[_REBUILT_GROUP_FACE_RANGES_KEY],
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
    """Project the visible part of every selected triangle, retaining holes per island."""
    if not face_indices:
        raise ModelSurfaceError("Surface selection is empty.")

    frame = _frame_from_faces(mesh, face_indices)
    indices = np.asarray(face_indices)
    context = _boolean_context or prepare_footprint_boolean_context(mesh)
    axes = np.array([frame.u_axis, frame.v_axis]).T
    projected = (mesh.triangles[indices] - frame.origin) @ axes
    patches = shapely.polygons(projected)
    clipped = context.face_map is not None and np.any(context.face_map[indices] < 0)
    if clipped:
        patches = _exposed_patches(mesh, indices, patches, frame, context)

    # Filter after the union: fine tessellation can have thousands of sub-threshold faces.
    geometry = patches[0] if len(patches) == 1 else shapely.union_all(patches)
    geometry = _physical_islands(geometry)
    if clipped:
        frame, geometry = _center_polygon(frame, geometry)
    return _polygon_footprint(frame, geometry, face_indices)


def _physical_islands(geometry: BaseGeometry) -> sg.Polygon | sg.MultiPolygon:
    parts = [
        part for part in polygon_components(valid_polygonal_area(geometry))
        if part.area >= _MIN_PHYSICAL_ISLAND_AREA_MM2
    ]
    if not parts:
        raise ModelSurfaceError(MODEL_SURFACE_NO_PLANAR_REGION)
    return parts[0] if len(parts) == 1 else sg.MultiPolygon(parts)


def _polygon_footprint(
    frame: PlaneFrame, geometry: BaseGeometry, face_indices: tuple[int, ...],
) -> SurfaceFootprint:
    minx, miny, maxx, maxy = geometry.bounds
    parts = sorted(polygon_components(geometry), key=lambda p: (-p.area, p.bounds))
    islands = [
        SurfaceIsland(tuple(part.exterior.coords), tuple(tuple(ring.coords) for ring in part.interiors))
        for part in parts
    ]
    return SurfaceFootprint(
        frame=frame,
        outer=islands[0].outer,
        holes=islands[0].holes,
        extra_islands=tuple(islands[1:]),
        bounds_min=(float(minx), float(miny)),
        bounds_max=(float(maxx), float(maxy)),
        bounds_width_mm=float(maxx - minx),
        bounds_height_mm=float(maxy - miny),
        area_mm2=float(geometry.area),
        hole_count=sum(len(part.holes) for part in islands),
        face_indices=tuple(int(index) for index in face_indices),
    )


def grouped_surface_candidate(
    seed: SurfaceCandidate, candidates: tuple[SurfaceCandidate, ...],
) -> SurfaceCandidate:
    """Join only connected, exposed patches of the same boolean union in grouped mode."""
    if seed.union_group is None:
        return seed
    frame = seed.footprint.frame
    axes = np.array([frame.u_axis, frame.v_axis])
    patches = []
    for other in candidates:
        if other.union_group != seed.union_group or np.dot(other.normal, seed.normal) < 1 - 1e-9:
            continue
        fp = other.footprint
        delta = np.subtract(fp.frame.origin, frame.origin)
        if abs(delta @ frame.normal) > _LOCAL_SURFACE_MATCH_TOL_MM:
            continue
        # Project the already clipped patch, preserving its holes and the original face IDs.
        transform = axes @ np.array([fp.frame.u_axis, fp.frame.v_axis]).T
        polygon = affine_transform(fp.to_shapely(), [*transform.flat, *(axes @ delta)])
        patches.append((other, polygon))
    if len(patches) < 2:
        return seed
    # A single source patch can be split by a raised rib. Keep both exposed lobes.
    region = seed.footprint.to_shapely()
    members = set(seed.face_indices)
    pending = [(c, p) for c, p in patches if c.id != seed.id]
    while pending:
        touching = [(c, p) for c, p in pending if p.intersects(region)]
        if not touching:
            break
        joined = {c.id for c, _ in touching}
        pending = [(c, p) for c, p in pending if c.id not in joined]
        region = shapely.union_all([region, *(p for _, p in touching)])
        for other, _ in touching:
            members.update(other.face_indices)
    indices = tuple(sorted(members))
    if len(indices) == seed.face_count:
        return seed
    frame, region = _center_polygon(frame, region)
    footprint = _polygon_footprint(frame, region, indices)
    return replace(seed, footprint=footprint, plane_origin=frame.origin,
                   face_indices=indices, face_count=len(indices), area_mm2=region.area)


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


def _exposed_patches(
    mesh: trimesh.Trimesh,
    indices: np.ndarray,
    patches: np.ndarray,
    frame: PlaneFrame,
    context: _FootprintBooleanContext,
) -> np.ndarray:
    """Clip against the rebuilt exterior of the owning group, preserving untouched patches."""
    prepared = context.prepared_mesh
    assert prepared is not None and context.face_to_shell is not None
    assert context.rebuilt_group_ranges is not None and context.face_map is not None
    untouched = context.face_map[indices] >= 0
    visible = [patches[untouched]]
    groups = {}
    for pos in np.flatnonzero(~untouched):
        shell = context.face_to_shell[indices[pos]]
        groups.setdefault(context.rebuilt_group_ranges[shell], []).append(pos)

    axes = np.array([frame.u_axis, frame.v_axis, frame.normal]).T
    for (start, end), positions in groups.items():
        original = indices[positions]
        src = (mesh.triangles[original] - frame.origin) @ axes
        dst = (prepared.triangles[start:end] - frame.origin) @ axes
        src_normals = mesh.face_normals[original] @ axes
        dst_normals = prepared.face_normals[start:end] @ axes
        band = np.max(np.abs(src[:, :, 2])) + _LOCAL_SURFACE_MATCH_TOL_MM
        possible = (
            (dst_normals[:, 2] > 1e-8)
            & (dst[:, :, 2].min(axis=1) <= band)
            & (dst[:, :, 2].max(axis=1) >= -band)
        )
        if not possible.any():
            continue
        dst = dst[possible]
        dst_normals = dst_normals[possible]
        old = patches[positions]
        new = shapely.polygons(dst[:, :, :2])
        b, a = STRtree(old).query(new, predicate="intersects")
        parallel = np.einsum("ij,ij->i", src_normals[a], dst_normals[b]) >= _LOCAL_NORMAL_MATCH_MIN_DOT
        a, b = a[parallel], b[parallel]
        overlap = shapely.intersection(old[a], new[b])
        usable = shapely.area(overlap) > 1e-12
        a, b, overlap = a[usable], b[usable], overlap[usable]
        if not len(overlap):
            continue

        # Height difference is affine on each intersection. Its extrema occur at
        # the vertices, including when the fitted patch spans a shallow curve.
        xy, owner = shapely.get_coordinates(overlap, return_index=True)

        def heights(triangles: np.ndarray, normals: np.ndarray, hits: np.ndarray) -> np.ndarray:
            n = normals[hits]
            offset = np.einsum("ij,ij->i", n, triangles[hits, 0])
            return (offset[owner] - np.einsum("ij,ij->i", xy, n[owner, :2])) / n[owner, 2]

        error = np.abs(heights(src, src_normals, a) - heights(dst, dst_normals, b))
        matches = np.ones(len(overlap), dtype=bool)
        matches[owner[error > _LOCAL_SURFACE_MATCH_TOL_MM]] = False
        visible.append(overlap[matches])
    return np.concatenate(visible)


def _center_polygon(frame: PlaneFrame, chosen: BaseGeometry) -> tuple[PlaneFrame, BaseGeometry]:
    anchor = chosen.centroid
    if not chosen.contains(anchor):
        anchor = chosen.representative_point()
    delta = np.array([frame.u_axis, frame.v_axis]).T @ [anchor.x, anchor.y]
    origin = tuple(float(x) for x in frame.origin + delta)
    shifted = affine_transform(chosen, [1, 0, 0, 1, -anchor.x, -anchor.y])
    return replace(frame, origin=origin), shifted
