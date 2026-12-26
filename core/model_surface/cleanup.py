from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
from typing import TYPE_CHECKING, Any

import numpy as np
from scipy.spatial import cKDTree

from core.manifold_compat import manifold_error_types
from core.model_surface.types import ModelSurfaceError

if TYPE_CHECKING:
    import manifold3d as m3d
    import trimesh

DEFAULT_VERTEX_WELD_TOLERANCE_MM = 1e-4
DEFAULT_DEGENERATE_AREA_EPS_MM2 = 1e-10
_MIN_SHELL_VOLUME_MM3 = 1e-9
_SHELL_ANALYSIS_CACHE_KEY = "_lumina_closed_shell_analysis_cache"


@dataclass(frozen=True)
class ClosedShellAnalysis:
    """Original shell triangles and the local CSG replacements, in source order."""

    status: str
    components: tuple[np.ndarray, ...] = ()
    replacements: tuple[tuple[tuple[int, ...], trimesh.Trimesh], ...] = ()

    @property
    def any_needs_union(self) -> bool:
        return bool(self.replacements)


@dataclass(frozen=True)
class MeshCleanupReport:
    """Non-destructive topology cleanup summary for an uploaded 3D mesh."""

    welded_vertices: int = 0
    removed_degenerate_faces: int = 0
    repaired_winding: bool = False
    removed_debris_faces: int = 0
    filled_faces: int = 0

    @property
    def modified(self) -> bool:
        return any(asdict(self).values())

    def to_public_dict(self) -> dict[str, Any]:
        return asdict(self)


def clean_model_surface_mesh(
    mesh: trimesh.Trimesh,
    *,
    weld_tolerance_mm: float = DEFAULT_VERTEX_WELD_TOLERANCE_MM,
    degenerate_area_eps_mm2: float = DEFAULT_DEGENERATE_AREA_EPS_MM2,
) -> tuple[trimesh.Trimesh, MeshCleanupReport]:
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
    """Keep surviving input triangles in file order. Append caps after all mapped faces."""
    import trimesh

    if not np.isfinite(mesh.vertices).all():
        raise ModelSurfaceError("model_surface_mesh_not_volume")
    original = np.arange(len(mesh.faces))
    if not len(original):
        return mesh, MeshCleanupReport(), original

    # Exact STL deduplication, including signed zero. Keep first occurrence order.
    vertices = np.asarray(mesh.vertices)
    _, first, inverse = np.unique(vertices, axis=0, return_index=True, return_inverse=True)
    order = first.argsort()
    faces = order.argsort()[inverse.ravel()[mesh.faces]]
    cleaned = trimesh.Trimesh(vertices[first[order]], faces, process=False)
    valid = cleaned.area_faces > degenerate_area_eps_mm2
    cleaned.update_faces(valid)
    original = original[valid]
    cleaned.remove_unreferenced_vertices()

    welded = debris = filled = 0
    if len(original) and not cleaned.is_watertight and weld_tolerance_mm > 0:
        for tolerance in (weld_tolerance_mm, 5 * weld_tolerance_mm):
            cleaned, kept, count = _weld_open_boundary_vertices(
                cleaned, tolerance, degenerate_area_eps_mm2,
            )
            original = original[kept]
            welded += count
            if cleaned.is_watertight:
                break

    components = _edge_connected_face_components(cleaned)
    # Tiny open fragments would otherwise prevent fill_holes from reporting a
    # closed mesh. Cap a pinhole only after checking every new triangle.
    if len(components) > 1:
        keep = _without_debris(cleaned, components)
        debris = int(np.count_nonzero(~keep))
        if debris:
            cleaned.update_faces(keep)
            cleaned.remove_unreferenced_vertices()
            original = original[keep]
            components = _edge_connected_face_components(cleaned)

    if len(original) and not cleaned.is_watertight:
        capped = cleaned.copy()
        trimesh.repair.fill_holes(capped)
        caps = capped.triangles[len(original):]
        if len(caps) and np.linalg.norm(np.ptp(caps, axis=1), axis=1).max() <= 0.5:
            capped_components = _edge_connected_face_components(capped)
            keep = _without_debris(capped, capped_components)
            capped.update_faces(keep)
            capped.remove_unreferenced_vertices()
            if capped.is_watertight:
                cleaned = capped
                debris += int(np.count_nonzero(~keep[:len(original)]))
                filled = int(keep[len(original):].sum())
                original = original[keep[:len(original)]]
                components = _edge_connected_face_components(cleaned)

    repaired = False
    cleaned.metadata.update(mesh.metadata)
    if len(original) and cleaned.is_watertight:
        if not cleaned.is_winding_consistent:
            trimesh.repair.fix_winding(cleaned)
            repaired = True
        analysis, flipped = _analyze(cleaned, components, repair=True)
        repaired |= flipped
        cleaned.metadata[_SHELL_ANALYSIS_CACHE_KEY] = (_mesh_geometry_fingerprint(cleaned), analysis)

    face_map = np.full(len(mesh.faces), -1, dtype=np.int64)
    face_map[original] = np.arange(len(original))
    removed = len(mesh.faces) - len(original) - debris
    return cleaned, MeshCleanupReport(welded, removed, repaired, debris, filled), face_map


def _boundary(mesh: trimesh.Trimesh) -> np.ndarray:
    return mesh.edges_unique[np.bincount(mesh.edges_unique_inverse) == 1]


def _weld_open_boundary_vertices(
    mesh: trimesh.Trimesh, tolerance: float, area_eps: float,
) -> tuple[trimesh.Trimesh, np.ndarray, int]:
    """Collapse crack slivers, without moving closed features or chaining close vertices."""
    import trimesh

    edges = _boundary(mesh)
    ids = np.unique(edges)
    unchanged = mesh, np.arange(len(mesh.faces)), 0
    if not len(ids):
        return unchanged
    vertices = mesh.vertices.copy()
    remap = _boundary_merge_map(mesh, ids, tolerance)
    if remap is None:
        return unchanged
    # Use a common centroid for each cluster, independent of triangle order.
    members, groups, counts = np.unique(remap[ids], return_inverse=True, return_counts=True)
    for axis in range(3):
        vertices[members, axis] = np.bincount(groups.ravel(), weights=vertices[ids, axis]) / counts

    candidate = trimesh.Trimesh(vertices, remap[mesh.faces], process=False)
    kept = np.flatnonzero(candidate.area_faces > area_eps)
    if not len(kept):
        return unchanged
    candidate.update_faces(kept)
    candidate.remove_unreferenced_vertices()
    if len(_boundary(candidate)) >= len(edges):
        return unchanged
    # Two opposing open sheets can collapse into a closed zero-thickness sandwich.
    if candidate.is_watertight and any(
        abs(_signed_volume(candidate.triangles[c])) <= _MIN_SHELL_VOLUME_MM3
        for c in _edge_connected_face_components(candidate)
    ):
        return unchanged
    return candidate, kept, int(np.count_nonzero(remap[ids] != ids))


def _boundary_merge_map(mesh: trimesh.Trimesh, ids: np.ndarray, tolerance: float) -> np.ndarray | None:
    """Translate merge hints into a face-order-preserving map, never a remeshed solid."""
    import manifold3d as m3d

    vertices = np.asarray(mesh.vertices)
    # 3.x mutates its mesh and returns bool. 4.x returns a new mesh.
    if hasattr(m3d, "ManifoldError"):
        data = _mesh64(vertices, mesh.faces).merge(tolerance)
    else:
        data = _mesh64(vertices, mesh.faces, tolerance=tolerance)
        data.merge()
    source = np.asarray(data.merge_from_vert, dtype=int)
    target = np.asarray(data.merge_to_vert, dtype=int)
    remap = np.arange(len(vertices))
    if (
        len(source)
        and np.isin(np.r_[source, target], ids).all()
        and not np.intersect1d(source, target).size
        and np.max(np.linalg.norm(vertices[source] - vertices[target], axis=1)) <= tolerance
    ):
        remap[source] = target
        return remap

    # Some cracked STLs have valid slivers bridging the gap. Their endpoints
    # need a local weld even when Manifold cannot infer a closed edge pairing.
    coords = vertices[ids]
    tree = cKDTree(coords)
    assigned = np.zeros(len(vertices), dtype=bool)
    for i, vertex in enumerate(ids):
        if assigned[vertex]:
            continue
        neighbors = ids[tree.query_ball_point(coords[i], tolerance)]
        group = neighbors[~assigned[neighbors]]
        if len(group) < 2:
            continue
        center = vertices[group].mean(axis=0)
        if np.max(np.linalg.norm(vertices[group] - center, axis=1)) > tolerance:
            continue
        assigned[group] = True
        remap[group] = vertex
    return remap if assigned.any() else None


def _edge_connected_face_components(mesh: trimesh.Trimesh) -> tuple[np.ndarray, ...]:
    import trimesh

    if not len(mesh.faces):
        return ()
    return tuple(trimesh.graph.connected_components(
        mesh.face_adjacency, nodes=np.arange(len(mesh.faces)), engine="scipy",
    ))


def _signed_volume(triangles: np.ndarray) -> float:
    # A local origin keeps the debris test independent of the STL's bed position.
    a, b, c = (triangles - triangles[0, 0]).transpose(1, 0, 2)
    return float(np.einsum("ij,ij->", a, np.cross(b, c)) / 6)


def _closed_component(mesh: trimesh.Trimesh, faces: np.ndarray) -> bool:
    edges = mesh.edges_unique_inverse.reshape(-1, 3)[faces]
    _, incidence = np.unique(edges, return_counts=True)
    return bool(np.all(incidence == 2))


def _without_debris(mesh: trimesh.Trimesh, components: tuple[np.ndarray, ...]) -> np.ndarray:
    keep = np.ones(len(mesh.faces), dtype=bool)
    areas = np.array([mesh.area_faces[c].sum() for c in components])
    small = np.flatnonzero(areas < 0.01)
    if not len(small):
        return keep
    if not any(
        abs(_signed_volume(mesh.triangles[c])) > 1.0
        and (mesh.is_watertight or _closed_component(mesh, c))
        for c in components
    ):
        return keep
    for idx in small:
        faces = components[idx]
        if abs(_signed_volume(mesh.triangles[faces])) < 1e-4:
            keep[faces] = False
    return keep


def _mesh_geometry_fingerprint(
    mesh: trimesh.Trimesh,
) -> tuple[tuple[int, ...], tuple[int, ...], bytes]:
    vertices = np.ascontiguousarray(mesh.vertices, dtype=np.float64)
    faces = np.ascontiguousarray(mesh.faces, dtype=np.int64)
    hasher = hashlib.blake2b(digest_size=16)
    hasher.update(vertices.view(np.uint8))
    hasher.update(faces.view(np.uint8))
    return vertices.shape, faces.shape, hasher.digest()


def _mesh64(vertices: np.ndarray, faces: np.ndarray, **kwargs: float) -> m3d.Mesh64:
    import manifold3d as m3d

    # 3.4 requires writable buffers even for a read-only validation pass.
    return m3d.Mesh64(
        np.require(vertices, dtype=np.float64, requirements=["C", "W"]),
        np.require(faces, dtype=np.uint64, requirements=["C", "W"]),
        **kwargs,
    )


def _overlap_groups(bounds: np.ndarray) -> list[tuple[int, ...]]:
    """Sweep along the most dispersed axis. Face-only contact stays independent."""
    lower, upper = bounds.transpose(1, 0, 2)
    axis = np.argmax(np.ptp(lower, axis=0) / np.maximum(np.median(upper - lower, axis=0), 1e-9))
    active = np.empty(0, dtype=int)
    labels = np.arange(len(bounds))
    for i in np.argsort(lower[:, axis], kind="stable"):
        active = active[upper[active, axis] > lower[i, axis]]
        overlaps = active[np.all((upper[active] > lower[i]) & (lower[active] < upper[i]), axis=1)]
        if len(overlaps):
            labels[i] = labels[overlaps[0]]
            for label in np.unique(labels[overlaps]):
                if label != labels[i]:
                    labels[labels == label] = labels[i]
        active = np.append(active, i)
    groups = {}
    for i, label in enumerate(labels):
        groups.setdefault(label, []).append(i)
    return [tuple(group) for group in groups.values() if len(group) > 1]


def _resolve_group(
    mesh: trimesh.Trimesh,
    components: tuple[np.ndarray, ...],
    group: tuple[int, ...],
    bounds: np.ndarray,
    volumes: np.ndarray,
) -> tuple[dict[int, int], trimesh.Trimesh | None]:
    """Normalize strictly enclosed voids, then union each material or cavity level.

    A partial intersection cannot turn an inverted standalone boss into a void.
    Test only candidate containers with exact CSG. A cavity inside two overlapping
    bodies is still one void. Keep the result whole on manifold3d 3.4.
    """
    import manifold3d as m3d
    import trimesh

    solids = {}
    levels = {}
    ordered = sorted(group, key=lambda i: -abs(volumes[i]))
    for i in ordered:
        faces = mesh.faces[components[i]]
        refs, local = np.unique(faces, return_inverse=True)
        local = local.reshape(-1, 3)
        if volumes[i] < 0:
            local = local[:, ::-1]
        solid = m3d.Manifold(_mesh64(mesh.vertices[refs], local))
        if solid.status() != m3d.Error.NoError or solid.is_empty():
            raise ModelSurfaceError("model_surface_mesh_not_volume")
        levels[i] = 0
        for j in reversed(solids):
            if np.all(bounds[i, 0] > bounds[j, 0]) and np.all(bounds[i, 1] < bounds[j, 1]):
                outside = solid - solids[j]
                if outside.status() != m3d.Error.NoError:
                    raise ModelSurfaceError("model_surface_boolean_failed")
                if outside.is_empty() or abs(outside.volume()) <= _MIN_SHELL_VOLUME_MM3:
                    levels[i] = levels[j] + 1
                    break
        solids[i] = solid

    # Check each level separately: equal overlaps in bosses and cavities
    # can cancel in the final signed volume even though both need rebuilding.
    changed = False
    result = None
    for level in range(max(levels.values()) + 1):
        parts = [solid for i, solid in solids.items() if levels[i] == level]
        layer = m3d.Manifold.batch_boolean(parts, m3d.OpType.Add)
        expected = sum(abs(volumes[i]) for i in group if levels[i] == level)
        changed |= abs(layer.volume() - expected) > _MIN_SHELL_VOLUME_MM3
        if result is None:
            result = layer
        elif level % 2:
            result = result - layer
        else:
            result = result + layer
    if result.status() != m3d.Error.NoError or result.is_empty():
        raise ModelSurfaceError("model_surface_boolean_failed")
    if not changed:
        return levels, None
    data = result.to_mesh64()
    return levels, trimesh.Trimesh(
        data.vert_properties[:, :3].copy(), data.tri_verts.copy(), process=False,
    )


def _analyze(
    mesh: trimesh.Trimesh,
    components: tuple[np.ndarray, ...],
    *,
    repair: bool = False,
) -> tuple[ClosedShellAnalysis, bool]:
    import manifold3d as m3d

    invalid = ClosedShellAnalysis("not_volume")
    replacements: list[tuple[tuple[int, ...], trimesh.Trimesh]] = []
    levels = np.zeros(len(components), dtype=int)
    if not components or not mesh.is_winding_consistent:
        return invalid, False
    try:
        if len(components) == 1:
            solid = m3d.Manifold(_mesh64(mesh.vertices, mesh.faces))
            if solid.status() != m3d.Error.NoError or solid.is_empty():
                return invalid, False
            volumes = np.array([solid.volume()])
        else:
            triangles = np.asarray(mesh.triangles)
            volumes = np.array([_signed_volume(triangles[c]) for c in components])
            bounds = np.array([(triangles[c].min((0, 1)), triangles[c].max((0, 1))) for c in components])
            for group in _overlap_groups(bounds):
                depths, rebuilt = _resolve_group(mesh, components, group, bounds, volumes)
                for i, depth in depths.items():
                    levels[i] = depth
                if rebuilt is not None:
                    replacements.append((group, rebuilt))
    except manifold_error_types(m3d) as exc:
        raise ModelSurfaceError("model_surface_boolean_failed") from exc

    if not np.isfinite(volumes).all() or (np.abs(volumes) <= _MIN_SHELL_VOLUME_MM3).any():
        return invalid, False
    inverted = np.flatnonzero((volumes < 0) != (levels % 2 == 1))
    if len(inverted):
        if not repair:
            return invalid, False
        indices = np.concatenate([components[i] for i in inverted])
        mesh.faces[indices] = mesh.faces[indices, ::-1]
    return ClosedShellAnalysis("ok", components, tuple(replacements)), bool(len(inverted))


def analyze_closed_shells(
    mesh: trimesh.Trimesh,
    *,
    _fingerprint: tuple[tuple[int, ...], tuple[int, ...], bytes] | None = None,
) -> ClosedShellAnalysis:
    fingerprint = _fingerprint or _mesh_geometry_fingerprint(mesh)
    cached = mesh.metadata.get(_SHELL_ANALYSIS_CACHE_KEY)
    if cached and cached[0] == fingerprint:
        return cached[1]
    if not mesh.is_watertight:
        return ClosedShellAnalysis("not_watertight")
    analysis, _ = _analyze(mesh, _edge_connected_face_components(mesh))
    mesh.metadata[_SHELL_ANALYSIS_CACHE_KEY] = (fingerprint, analysis)
    return analysis
