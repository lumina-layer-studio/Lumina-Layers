from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely.affinity as sa
import shapely.geometry as sg
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.prepared import prep
import trimesh

from core.layered_coordinate_domain import (
    LayeredCoordinateDomain,
    read_layered_coordinate_domain,
)
from core.manifold_compat import (
    cross_section_even_odd,
    remove_degenerate_triangles,
)
from core.model_surface.cleanup import analyze_closed_shells
from core.model_surface.footprint import polygon_components, valid_polygonal_area
from core.model_surface.types import (
    MODEL_SURFACE_FATAL_ERRORS,
    ModelSurfaceError,
    SurfaceFootprint,
)
from core.model_surface.validation import (
    MODEL_SURFACE_CONCAVITY_UNSUPPORTED,
    MODEL_SURFACE_INSUFFICIENT_THICKNESS,
    MODEL_SURFACE_THICKNESS_UNKNOWN,
    get_prepared_boolean_mesh_with_face_map,
    prepare_model_surface_mesh_for_boolean,
    prepare_model_surface_mesh_for_boolean_with_face_map,
)

if TYPE_CHECKING:
    from manifold3d import Manifold

MODEL_SURFACE_DISPLAY_Z_BOUNDS_KEY = "model_surface_display_z_bounds_mm"
MODEL_SURFACE_DISPLAY_LAYER_HEIGHTS_KEY = (
    "model_surface_display_layer_heights_mm"
)
MODEL_SURFACE_LOGICAL_XY_BOUNDS_KEY = "model_surface_logical_xy_bounds_mm"
MODEL_SURFACE_PROJECT_SLOT_NAMES_KEY = "model_surface_project_slot_names"


@dataclass(frozen=True)
class PreparedSurfacePattern:
    """Printable pattern geometry paired with its exact local XY footprint.

    将可打印图案几何与其精确局部 XY 轮廓绑定的中间产物。
    """

    scene: trimesh.Scene
    printable_footprint: BaseGeometry

    @property
    def geometry(self) -> Mapping[str, trimesh.Trimesh]:
        """Expose scene geometry for compatibility with existing callers.

        暴露场景几何，兼容现有调用方。
        """

        return self.scene.geometry

    @property
    def metadata(self) -> dict[str, Any]:
        """Expose scene metadata for compatibility with existing callers.

        暴露场景元数据，兼容现有调用方。
        """

        return self.scene.metadata

    @property
    def bounds(self) -> np.ndarray:
        """Expose scene bounds for compatibility with existing callers.

        暴露场景包围盒，兼容现有调用方。
        """

        return self.scene.bounds


@dataclass(frozen=True)
class OverlaySceneResult:
    """Assembled model-surface overlay scene ready for export.

    可供导出的模型覆面装配场景。
    """

    scene: trimesh.Scene
    slot_names: list[str]
    preview_colors: dict[str, tuple[int, int, int]]

    @property
    def project_slot_names(self) -> list[str]:
        """Return the selected material palette independently of object names.

        返回所选材料调色板，不把对象名称当作新的材料。
        """
        selected = self.scene.metadata.get(MODEL_SURFACE_PROJECT_SLOT_NAMES_KEY)
        if selected is not None:
            return list(selected)
        materials = []
        for name in self.slot_names:
            mesh = self.scene.geometry.get(name)
            metadata = mesh.metadata if mesh is not None else {}
            materials.append(str(metadata.get("bambu_material_name") or name))
        return list(dict.fromkeys(materials))


def build_embedded_overlay_scene(
    *,
    base_mesh: trimesh.Trimesh,
    pattern_scene: PreparedSurfacePattern | trimesh.Scene,
    footprint: SurfaceFootprint,
    pocket_depth_mm: float,
    base_slot_name: str,
    base_color: tuple[int, int, int],
    allow_uncut_base: bool = False,
    _take_pattern_ownership: bool = False,
) -> OverlaySceneResult:
    """Place color pattern meshes into the selected model surface frame.

    将彩色图案网格放入选中模型表面的局部坐标系。
    """

    if pocket_depth_mm <= 0.0:
        raise ModelSurfaceError("Pocket depth must be positive.")

    prepared_pattern = _coerce_prepared_surface_pattern(pattern_scene)
    printable_scene = prepared_pattern.scene
    result_scene = trimesh.Scene()
    embed_depth_mm = _pattern_depth_mm(printable_scene)
    pocket_polygon = (
        None
        if allow_uncut_base
        else _pattern_footprint_in_surface_coordinates(
            prepared_pattern,
            footprint,
        )
    )
    if not allow_uncut_base and pocket_polygon is not None:
        _validate_pattern_component_embedment(
            base_mesh,
            footprint,
            pocket_polygon,
            embed_depth_mm=embed_depth_mm,
        )
    available_depth_mm = _available_surface_depth_mm(
        base_mesh,
        footprint,
        pocket_depth_mm=embed_depth_mm,
        polygon=pocket_polygon,
    )
    required_depth_mm = (
        embed_depth_mm
        if allow_uncut_base
        else embed_depth_mm + _cutter_epsilon_mm(embed_depth_mm)
    )
    if embed_depth_mm > available_depth_mm + 1e-6 or (
        not allow_uncut_base and required_depth_mm >= available_depth_mm - 1e-6
    ):
        raise ModelSurfaceError(
            f"{MODEL_SURFACE_INSUFFICIENT_THICKNESS}: "
            f"pattern={embed_depth_mm:.6f}, "
            f"required={required_depth_mm:.6f}, "
            f"available={available_depth_mm:.6f}"
        )
    display_layer_heights_mm = _pattern_layer_heights_mm(printable_scene)
    display_z_bounds_mm = (
        _pattern_z_bounds_mm(printable_scene)
        if display_layer_heights_mm
        else None
    )
    base_copy = (
        base_mesh.copy()
        if allow_uncut_base
        else cut_pattern_surface_pocket(
            base_mesh,
            footprint,
            prepared_pattern,
            pocket_depth_mm=embed_depth_mm,
        )
    )
    base_copy.metadata["name"] = base_slot_name
    _apply_face_color(base_copy, base_color)
    result_scene.add_geometry(base_copy, node_name=base_slot_name, geom_name=base_slot_name)

    transform = _pattern_to_surface_transform(
        printable_scene,
        footprint,
        embed_depth_mm,
    )
    slot_names = [base_slot_name]
    preview_colors: dict[str, tuple[int, int, int]] = {base_slot_name: base_color}
    for name, mesh in printable_scene.geometry.items():
        if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
            continue
        mesh_copy = mesh if _take_pattern_ownership else mesh.copy()
        mesh_copy.apply_transform(transform)
        mesh_copy.metadata["name"] = str(name)
        result_scene.add_geometry(mesh_copy, node_name=str(name), geom_name=str(name))
        slot_names.append(str(name))
        preview_colors[str(name)] = _extract_preview_color(mesh_copy)

    if len(slot_names) == 1:
        raise ModelSurfaceError("Overlay pattern scene contains no printable color meshes.")
    if display_layer_heights_mm:
        result_scene.metadata[MODEL_SURFACE_DISPLAY_LAYER_HEIGHTS_KEY] = (
            display_layer_heights_mm
        )
        result_scene.metadata[MODEL_SURFACE_DISPLAY_Z_BOUNDS_KEY] = (
            display_z_bounds_mm
        )
    return OverlaySceneResult(result_scene, slot_names, preview_colors)


def apply_model_transform_to_overlay_scene(
    result: OverlaySceneResult,
    model_transform: dict | None,
    *,
    _copy_scene: bool = True,
) -> OverlaySceneResult:
    """Apply the selected model object transform to the assembled overlay scene.

    将用户在三维预览中设置的模型对象变换应用到已合成的覆面场景。
    """

    rotation_deg = _model_rotation_degrees(model_transform)
    if all(abs(value) <= 1e-9 for value in rotation_deg):
        return result

    bounds = np.asarray(result.scene.bounds, dtype=np.float64)
    if bounds.shape != (2, 3) or not np.all(np.isfinite(bounds)):
        raise ModelSurfaceError("Overlay scene has invalid bounds.")
    anchor = np.array(
        [
            (bounds[0, 0] + bounds[1, 0]) / 2.0,
            (bounds[0, 1] + bounds[1, 1]) / 2.0,
            bounds[0, 2],
        ],
        dtype=np.float64,
    )
    matrix = _rotation_matrix_about_anchor(rotation_deg, anchor)
    transformed_scene = result.scene.copy() if _copy_scene else result.scene
    _apply_transform_to_scene_geometry(transformed_scene, matrix)
    return OverlaySceneResult(
        scene=transformed_scene,
        slot_names=list(result.slot_names),
        preview_colors=dict(result.preview_colors),
    )


def orient_overlay_scene_for_print(
    result: OverlaySceneResult,
    face_orientation: str,
    *,
    _copy_scene: bool = True,
) -> OverlaySceneResult:
    """Orient the assembled display face for printing.

    按打印朝向放置已装配场景；面朝下时将覆面转到底部。

    Args:
        result: Assembled model and embedded artwork.
            已装配的模型与嵌入图案。
        face_orientation: Canonical ``down`` or ``up`` orientation.
            标准化后的 ``down`` 或 ``up`` 朝向。

    Returns:
        A scene whose decorated face follows the requested print orientation.
        覆面符合所需打印朝向的场景。
    """

    normalized_orientation = str(face_orientation or "down").lower()
    if normalized_orientation == "up":
        return result
    if normalized_orientation != "down":
        raise ModelSurfaceError("Model-surface overlay requires a single display face.")

    bounds = np.asarray(result.scene.bounds, dtype=np.float64)
    if bounds.shape != (2, 3) or not np.all(np.isfinite(bounds)):
        raise ModelSurfaceError("Overlay scene has invalid bounds.")
    center = (bounds[0] + bounds[1]) / 2.0
    face_down_rotation = trimesh.transformations.rotation_matrix(
        np.pi,
        [0.0, 1.0, 0.0],
        point=center,
    )
    transformed_scene = result.scene.copy() if _copy_scene else result.scene
    _apply_transform_to_scene_geometry(transformed_scene, face_down_rotation)
    return OverlaySceneResult(
        scene=transformed_scene,
        slot_names=list(result.slot_names),
        preview_colors=dict(result.preview_colors),
    )


def _apply_transform_to_scene_geometry(
    scene: trimesh.Scene,
    matrix: np.ndarray,
) -> None:
    """Apply a transform to raw meshes consumed by the 3MF writer."""

    for geometry in scene.geometry.values():
        if isinstance(geometry, trimesh.Trimesh):
            geometry.apply_transform(matrix)


def cut_pattern_surface_pocket(
    base_mesh: trimesh.Trimesh,
    footprint: SurfaceFootprint,
    pattern: PreparedSurfacePattern,
    *,
    pocket_depth_mm: float,
) -> trimesh.Trimesh:
    """Cut a pocket only below the pattern's printable local XY footprint.

    仅在图案的实际可打印局部 XY 轮廓下方开槽。
    """

    pocket_polygon = _pattern_footprint_in_surface_coordinates(
        pattern,
        footprint,
    )
    return _cut_surface_polygon_pocket(
        base_mesh,
        footprint,
        pocket_polygon,
        pocket_depth_mm=pocket_depth_mm,
    )


def cut_surface_pocket(
    base_mesh: trimesh.Trimesh,
    footprint: SurfaceFootprint,
    *,
    pocket_depth_mm: float,
) -> trimesh.Trimesh:
    """Cut a shallow pocket into the selected model surface.

    在选中的模型表面切出浅口袋。
    """

    if pocket_depth_mm <= 0.0:
        raise ModelSurfaceError("Pocket depth must be positive.")

    polygon = sg.Polygon(footprint.outer, holes=list(footprint.holes))
    return _cut_surface_polygon_pocket(
        base_mesh,
        footprint,
        polygon,
        pocket_depth_mm=pocket_depth_mm,
    )


def _cut_surface_polygon_pocket(
    base_mesh: trimesh.Trimesh,
    footprint: SurfaceFootprint,
    polygon: BaseGeometry,
    *,
    pocket_depth_mm: float,
) -> trimesh.Trimesh:
    if pocket_depth_mm <= 0.0:
        raise ModelSurfaceError("Pocket depth must be positive.")

    polygon = _coerce_polygonal_geometry(
        polygon,
        empty_error="Selected surface footprint is empty.",
    )
    epsilon = _cutter_epsilon_mm(pocket_depth_mm)
    top_extension = _cutter_outward_reach_mm(
        base_mesh,
        footprint,
        polygon,
        pocket_depth_mm=pocket_depth_mm,
    )
    prepared_base_mesh = prepare_model_surface_mesh_for_boolean(
        base_mesh,
        _take_ownership=True,
    )
    try:
        import manifold3d as m3d

        cutter = _build_polygon_prism(
            polygon,
            height_mm=float(pocket_depth_mm + epsilon + top_extension),
        )
        transform = _footprint_prism_to_surface_transform(
            footprint,
            z_offset_mm=-(float(pocket_depth_mm) + epsilon),
        )
        base = remove_degenerate_triangles(
            m3d.Manifold(m3d.Mesh64(
                np.asarray(prepared_base_mesh.vertices, dtype=np.float64),
                np.asarray(prepared_base_mesh.faces, dtype=np.uint64),
            ))
        )
        # Export only the final solid: exporting/reimporting the intermediate
        # cutter loses native topology at tiny holes and coincident vertices.
        base_volume = float(base.volume())
        result = base - cutter.transform(transform[:3, :])
        if result.status() != m3d.Error.NoError or result.is_empty():
            raise ModelSurfaceError("model_surface_boolean_failed")
        result_volume = float(result.volume())
        if (
            np.isfinite(base_volume)
            and np.isfinite(result_volume)
            and base_volume - result_volume <= 1e-9
        ):
            raise ModelSurfaceError(MODEL_SURFACE_CONCAVITY_UNSUPPORTED)
        mesh_data = result.to_mesh64()
        result_mesh = trimesh.Trimesh(
            vertices=np.asarray(mesh_data.vert_properties)[:, :3].copy(),
            faces=np.asarray(mesh_data.tri_verts).copy(),
            process=False,
        )
    except ModelSurfaceError:
        raise
    except MODEL_SURFACE_FATAL_ERRORS:
        raise
    except Exception as exc:
        raise ModelSurfaceError("model_surface_boolean_failed") from exc

    result_mesh.metadata.update(base_mesh.metadata or {})
    return result_mesh


def _build_polygon_prism(
    polygon: BaseGeometry,
    *,
    height_mm: float,
) -> Manifold:
    """Keep the pocket prism in its native solid representation."""

    if not np.isfinite(height_mm) or height_mm <= 0.0:
        raise ModelSurfaceError("Pocket depth must be positive.")
    components = polygon_components(polygon)
    contours = []
    for component in components:
        for ring in (component.exterior, *component.interiors):
            coordinates = np.asarray(ring.coords, dtype=np.float64)
            if coordinates.ndim != 2 or coordinates.shape[0] < 4:
                continue
            coordinates = coordinates[:-1, :2]
            if len(coordinates) >= 3 and np.all(np.isfinite(coordinates)):
                contours.append(coordinates)
    if not contours:
        raise ModelSurfaceError("Selected surface footprint is empty.")

    try:
        import manifold3d as m3d

        section = cross_section_even_odd(m3d, contours)
        solid = section.extrude(float(height_mm))
        if solid.is_empty() or solid.status() != m3d.Error.NoError:
            raise ModelSurfaceError("model_surface_boolean_failed")
        return solid
    except ModelSurfaceError:
        raise
    except MODEL_SURFACE_FATAL_ERRORS:
        raise
    except Exception as exc:
        raise ModelSurfaceError("model_surface_boolean_failed") from exc


def _coerce_prepared_surface_pattern(
    pattern: PreparedSurfacePattern | trimesh.Scene,
) -> PreparedSurfacePattern:
    if isinstance(pattern, PreparedSurfacePattern):
        printable_footprint = _coerce_polygonal_geometry(
            pattern.printable_footprint,
            empty_error="Overlay pattern printable footprint is empty.",
        )
        return PreparedSurfacePattern(pattern.scene, printable_footprint)
    if isinstance(pattern, trimesh.Scene):
        logical_bounds = _pattern_xy_bounds_mm(pattern)
        return PreparedSurfacePattern(
            pattern,
            sg.box(*logical_bounds),
        )
    raise ModelSurfaceError("Overlay pattern scene is invalid.")


def _pattern_footprint_in_surface_coordinates(
    pattern: PreparedSurfacePattern,
    footprint: SurfaceFootprint,
) -> BaseGeometry:
    logical_min_x, logical_min_y, logical_max_x, logical_max_y = (
        _pattern_xy_bounds_mm(pattern.scene)
    )
    pattern_width = logical_max_x - logical_min_x
    pattern_height = logical_max_y - logical_min_y
    scale_x = float(footprint.bounds_width_mm) / pattern_width
    scale_y = float(footprint.bounds_height_mm) / pattern_height
    min_x, min_y = footprint.bounds_min

    printable = _coerce_polygonal_geometry(
        pattern.printable_footprint,
        empty_error="Overlay pattern printable footprint is empty.",
    )
    printable_bounds = printable.bounds
    if (
        printable_bounds[0] < logical_min_x - 1e-9
        or printable_bounds[1] < logical_min_y - 1e-9
        or printable_bounds[2] > logical_max_x + 1e-9
        or printable_bounds[3] > logical_max_y + 1e-9
    ):
        raise ModelSurfaceError(
            "Overlay pattern printable footprint exceeds its logical XY bounds."
        )

    mapped = sa.affine_transform(
        printable,
        (
            scale_x,
            0.0,
            0.0,
            scale_y,
            float(min_x) - scale_x * logical_min_x,
            float(min_y) - scale_y * logical_min_y,
        ),
    )
    mapped = _coerce_polygonal_geometry(
        mapped,
        empty_error="Overlay pattern printable footprint is empty.",
    )
    surface_polygon = sg.Polygon(
        footprint.outer,
        holes=list(footprint.holes),
    )
    surface_polygon = _coerce_polygonal_geometry(
        surface_polygon,
        empty_error="Selected surface footprint is empty.",
    )
    try:
        clipped = mapped.intersection(surface_polygon)
    except MODEL_SURFACE_FATAL_ERRORS:
        raise
    except Exception as exc:
        raise ModelSurfaceError("model_surface_boolean_failed") from exc
    return _coerce_polygonal_geometry(
        clipped,
        empty_error="Overlay pattern does not overlap the selected surface.",
    )


def _coerce_polygonal_geometry(
    geometry: BaseGeometry,
    *,
    empty_error: str,
) -> BaseGeometry:
    try:
        polygonal = valid_polygonal_area(geometry)
    except MODEL_SURFACE_FATAL_ERRORS:
        raise
    except Exception as exc:
        raise ModelSurfaceError(empty_error) from exc
    if (
        polygonal is None
        or polygonal.is_empty
        or not np.isfinite(float(polygonal.area))
        or polygonal.area <= 0.0
    ):
        raise ModelSurfaceError(empty_error)
    return polygonal


def _pattern_to_surface_transform(
    pattern_scene: trimesh.Scene,
    footprint: SurfaceFootprint,
    pocket_depth_mm: float,
) -> np.ndarray:
    logical_min_x, logical_min_y, logical_max_x, logical_max_y = (
        _pattern_xy_bounds_mm(pattern_scene)
    )
    logical_z_min, _logical_z_max = _pattern_z_bounds_mm(pattern_scene)
    pattern_width = logical_max_x - logical_min_x
    pattern_height = logical_max_y - logical_min_y

    u_axis = np.asarray(footprint.frame.u_axis, dtype=np.float64)
    v_axis = np.asarray(footprint.frame.v_axis, dtype=np.float64)
    normal = np.asarray(footprint.frame.normal, dtype=np.float64)
    origin = np.asarray(footprint.frame.origin, dtype=np.float64)
    min_x, min_y = footprint.bounds_min
    scale_x = float(footprint.bounds_width_mm) / pattern_width
    scale_y = float(footprint.bounds_height_mm) / pattern_height

    transform = np.eye(4)
    transform[:3, 0] = u_axis * scale_x
    transform[:3, 1] = v_axis * scale_y
    transform[:3, 2] = normal
    transform[:3, 3] = (
        origin
        + u_axis * (float(min_x) - scale_x * logical_min_x)
        + v_axis * (float(min_y) - scale_y * logical_min_y)
        - normal * (float(pocket_depth_mm) + logical_z_min)
    )
    return transform


def _model_rotation_degrees(model_transform: dict | None) -> tuple[float, float, float]:
    if not model_transform:
        return (0.0, 0.0, 0.0)
    rotation = model_transform.get("rotation_deg", {})
    if not isinstance(rotation, dict):
        raise ModelSurfaceError("surface_model_transform.rotation_deg must be an object.")
    try:
        return (
            float(rotation.get("x", 0.0)),
            float(rotation.get("y", 0.0)),
            float(rotation.get("z", 0.0)),
        )
    except (TypeError, ValueError) as exc:
        raise ModelSurfaceError("surface_model_transform rotation values must be numbers.") from exc


def _rotation_matrix_about_anchor(
    rotation_deg: tuple[float, float, float],
    anchor: np.ndarray,
) -> np.ndarray:
    rx, ry, rz = (np.deg2rad(value) for value in rotation_deg)
    rotation = trimesh.transformations.euler_matrix(rx, ry, rz, axes="sxyz")
    to_origin = np.eye(4)
    to_origin[:3, 3] = -anchor
    from_origin = np.eye(4)
    from_origin[:3, 3] = anchor
    return from_origin @ rotation @ to_origin


def _pattern_depth_mm(pattern_scene: trimesh.Scene) -> float:
    min_z, max_z = _pattern_z_bounds_mm(pattern_scene)
    return max_z - min_z


def _precompute_projected_triangles_2d(
    tris: np.ndarray,
    origin: np.ndarray,
    normal: np.ndarray,
    u_axis: np.ndarray,
    v_axis: np.ndarray,
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
] | None:
    if len(tris) == 0:
        return None
    delta = tris - origin
    tu = delta @ u_axis
    tv = delta @ v_axis
    th = delta @ normal
    v0u, v1u, v2u = tu[:, 0], tu[:, 1], tu[:, 2]
    v0v, v1v, v2v = tv[:, 0], tv[:, 1], tv[:, 2]
    e1u = v1u - v0u
    e1v = v1v - v0v
    e2u = v2u - v0u
    e2v = v2v - v0v
    denom = e1u * e2v - e1v * e2u
    valid = np.isfinite(denom) & (np.abs(denom) > 1e-12)
    if not np.any(valid):
        return None
    return (
        v0u[valid],
        v0v[valid],
        e1u[valid],
        e1v[valid],
        e2u[valid],
        e2v[valid],
        1.0 / denom[valid],
        th[valid, 0],
        th[valid, 1],
        th[valid, 2],
    )


@dataclass(frozen=True)
class _GridIndex2D:
    """Compact CSR 2D uniform-grid spatial index for fast local point-to-triangle queries."""

    x0: float
    y0: float
    inv_dx: float
    inv_dy: float
    nx: int
    ny: int
    cell_offsets: np.ndarray
    cell_tri_indices: np.ndarray
    large_indices: np.ndarray

    def query_point(self, u: float, v: float) -> np.ndarray:
        ix = int(math.floor((u - self.x0) * self.inv_dx))
        iy = int(math.floor((v - self.y0) * self.inv_dy))
        if ix < 0:
            ix = 0
        elif ix >= self.nx:
            ix = self.nx - 1
        if iy < 0:
            iy = 0
        elif iy >= self.ny:
            iy = self.ny - 1
        cid = iy * self.nx + ix
        start = int(self.cell_offsets[cid])
        end = int(self.cell_offsets[cid + 1])
        cell_hits = self.cell_tri_indices[start:end]
        if self.large_indices.size == 0:
            return cell_hits
        if cell_hits.size == 0:
            return self.large_indices
        return np.concatenate((cell_hits, self.large_indices))


def _build_grid_index_2d(
    min_u: np.ndarray,
    max_u: np.ndarray,
    min_v: np.ndarray,
    max_v: np.ndarray,
    bounds: tuple[float, float, float, float],
    *,
    pad: float = 1e-3,
    max_cells_per_tri: int = 64,
) -> _GridIndex2D:
    """Build an O(F) CSR 2D grid index over triangles overlapping ``bounds``."""

    n_tris = len(min_u)
    b_min_x, b_min_y, b_max_x, b_max_y = bounds
    x0 = float(b_min_x) - pad
    y0 = float(b_min_y) - pad
    x1 = float(b_max_x) + pad
    y1 = float(b_max_y) + pad
    span_x = max(x1 - x0, 1e-6)
    span_y = max(y1 - y0, 1e-6)

    if n_tris == 0:
        return _GridIndex2D(
            x0=x0,
            y0=y0,
            inv_dx=1.0 / span_x,
            inv_dy=1.0 / span_y,
            nx=1,
            ny=1,
            cell_offsets=np.zeros(2, dtype=np.int64),
            cell_tri_indices=np.empty(0, dtype=np.int64),
            large_indices=np.empty(0, dtype=np.int64),
        )

    tri_margin = np.maximum(
        2e-4,
        2e-4 * np.maximum(max_u - min_u, max_v - min_v),
    )
    in_bounds = (
        (max_u + tri_margin >= x0)
        & (min_u - tri_margin <= x1)
        & (max_v + tri_margin >= y0)
        & (min_v - tri_margin <= y1)
    )
    active = np.flatnonzero(in_bounds)
    if active.size == 0:
        return _GridIndex2D(
            x0=x0,
            y0=y0,
            inv_dx=1.0 / span_x,
            inv_dy=1.0 / span_y,
            nx=1,
            ny=1,
            cell_offsets=np.zeros(2, dtype=np.int64),
            cell_tri_indices=np.empty(0, dtype=np.int64),
            large_indices=np.empty(0, dtype=np.int64),
        )

    grid_n = max(1, min(64, int(math.sqrt(active.size))))
    nx = grid_n
    ny = grid_n
    inv_dx = nx / span_x
    inv_dy = ny / span_y

    a_margin = tri_margin[active]
    ix0 = np.clip(
        np.floor((min_u[active] - a_margin - x0) * inv_dx).astype(np.int64),
        0,
        nx - 1,
    )
    ix1 = np.clip(
        np.floor((max_u[active] + a_margin - x0) * inv_dx).astype(np.int64),
        0,
        nx - 1,
    )
    iy0 = np.clip(
        np.floor((min_v[active] - a_margin - y0) * inv_dy).astype(np.int64),
        0,
        ny - 1,
    )
    iy1 = np.clip(
        np.floor((max_v[active] + a_margin - y0) * inv_dy).astype(np.int64),
        0,
        ny - 1,
    )
    cx = ix1 - ix0 + 1
    cy = iy1 - iy0 + 1
    cell_counts = cx * cy
    large_mask = cell_counts > max_cells_per_tri
    large_indices = active[large_mask]

    normal_mask = ~large_mask
    if not np.any(normal_mask):
        return _GridIndex2D(
            x0=x0,
            y0=y0,
            inv_dx=inv_dx,
            inv_dy=inv_dy,
            nx=nx,
            ny=ny,
            cell_offsets=np.zeros(nx * ny + 1, dtype=np.int64),
            cell_tri_indices=np.empty(0, dtype=np.int64),
            large_indices=large_indices,
        )

    norm_tris = active[normal_mask]
    n_ix0 = ix0[normal_mask]
    n_iy0 = iy0[normal_mask]
    n_cx = cx[normal_mask]
    n_counts = cell_counts[normal_mask]
    total = int(n_counts.sum())
    starts = np.cumsum(n_counts) - n_counts
    local = np.arange(total, dtype=np.int64) - np.repeat(starts, n_counts)
    rep_cx = np.repeat(n_cx, n_counts)
    rep_ix = np.repeat(n_ix0, n_counts) + (local % rep_cx)
    rep_iy = np.repeat(n_iy0, n_counts) + (local // rep_cx)
    cell_ids = rep_iy * nx + rep_ix
    rep_tris = np.repeat(norm_tris, n_counts)

    order = np.argsort(cell_ids, kind="quicksort")
    sorted_cells = cell_ids[order]
    cell_tri_indices = rep_tris[order]
    cell_offsets = np.searchsorted(
        sorted_cells, np.arange(nx * ny + 1, dtype=np.int64)
    )
    return _GridIndex2D(
        x0=x0,
        y0=y0,
        inv_dx=inv_dx,
        inv_dy=inv_dy,
        nx=nx,
        ny=ny,
        cell_offsets=cell_offsets,
        cell_tri_indices=cell_tri_indices,
        large_indices=large_indices,
    )


def _lookup_original_surface_height_2d(
    projected: tuple[
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
    ],
    u: float,
    v: float,
    *,
    orig_grid: _GridIndex2D | None = None,
) -> tuple[float | None, str]:
    v0u, v0v, e1u, e1v, e2u, e2v, inv_denom, h0, h1, h2 = projected
    if orig_grid is not None:
        cand = orig_grid.query_point(u, v)
        if cand.size == 0:
            return None, "no_entry"
        v0u = v0u[cand]
        v0v = v0v[cand]
        e1u = e1u[cand]
        e1v = e1v[cand]
        e2u = e2u[cand]
        e2v = e2v[cand]
        inv_denom = inv_denom[cand]
        h0 = h0[cand]
        h1 = h1[cand]
        h2 = h2[cand]
    du = u - v0u
    dv = v - v0v
    alpha = (du * e2v - dv * e2u) * inv_denom
    beta = (e1u * dv - e1v * du) * inv_denom
    inside = (alpha >= -1e-6) & (beta >= -1e-6) & (alpha + beta <= 1.0 + 1e-6)
    if np.any(inside):
        heights = (
            (1.0 - alpha[inside] - beta[inside]) * h0[inside]
            + alpha[inside] * h1[inside]
            + beta[inside] * h2[inside]
        )
        return float(np.max(heights)), "hit"
    near_edge = (alpha >= -1e-4) & (beta >= -1e-4) & (alpha + beta <= 1.0 + 1e-4)
    if np.any(near_edge):
        return None, "grazing"
    return None, "no_entry"


_CUTTER_MAX_EPSILON_MM = 0.02


def _cutter_epsilon_mm(pocket_depth_mm: float | None = None) -> float:
    if pocket_depth_mm is None:
        return _CUTTER_MAX_EPSILON_MM
    return min(_CUTTER_MAX_EPSILON_MM, max(0.002, float(pocket_depth_mm) * 0.05))


def _cutter_outward_reach_mm(
    base_mesh: trimesh.Trimesh,
    footprint: SurfaceFootprint,
    polygon: BaseGeometry,
    *,
    pocket_depth_mm: float | None = None,
) -> float:
    """Return the verified outward cutter reach above the fitted plane over ``polygon``."""

    return (
        _max_selected_surface_protrusion_mm(base_mesh, footprint, polygon)
        + _cutter_epsilon_mm(pocket_depth_mm)
    )


def _iter_geometry_coords_2d(geometry: BaseGeometry) -> list[tuple[float, float]]:
    """Collect all 2D vertex coordinates from any Shapely geometry (outer, holes, lines, points)."""

    if geometry is None or geometry.is_empty:
        return []
    if isinstance(geometry, sg.Point):
        return [(float(geometry.x), float(geometry.y))]
    if isinstance(geometry, (sg.LineString, sg.LinearRing)):
        return [(float(coord[0]), float(coord[1])) for coord in geometry.coords]
    if isinstance(geometry, sg.Polygon):
        coords = [(float(coord[0]), float(coord[1])) for coord in geometry.exterior.coords]
        for ring in geometry.interiors:
            coords.extend((float(coord[0]), float(coord[1])) for coord in ring.coords)
        return coords
    if hasattr(geometry, "geoms"):
        coords: list[tuple[float, float]] = []
        for child in geometry.geoms:
            coords.extend(_iter_geometry_coords_2d(child))
        return coords
    return []


def _max_selected_surface_protrusion_mm(
    base_mesh: trimesh.Trimesh,
    footprint: SurfaceFootprint,
    polygon: BaseGeometry,
) -> float:
    """Return exact analytical max outward height of the selected faces over ``polygon``.

    Height is an affine function on each projected triangle, so the maximum over
    ``triangle ∩ polygon`` (including exterior rings, hole rings, and triangle-edge
    intersections with polygon edges) is attained at the intersection vertices.
    """

    if polygon is None or polygon.is_empty:
        return 0.0
    if not footprint.face_indices or len(base_mesh.faces) == 0:
        return 0.0
    if any(
        not isinstance(index, int)
        or isinstance(index, bool)
        or index < 0
        or index >= len(base_mesh.faces)
        for index in footprint.face_indices
    ):
        return 0.0

    origin = np.asarray(footprint.frame.origin, dtype=np.float64)
    normal = np.asarray(footprint.frame.normal, dtype=np.float64)
    normal_len = float(np.linalg.norm(normal))
    if normal_len <= 1e-9:
        return 0.0
    normal = normal / normal_len
    u_axis = np.asarray(footprint.frame.u_axis, dtype=np.float64)
    v_axis = np.asarray(footprint.frame.v_axis, dtype=np.float64)

    vertices = np.asarray(base_mesh.vertices, dtype=np.float64)
    faces = np.asarray(base_mesh.faces, dtype=np.int64)
    orig_tris = vertices[faces[list(footprint.face_indices)]]
    all_h = np.einsum("ijk,k->ij", orig_tris - origin, normal)
    global_max = float(np.max(all_h)) if all_h.size > 0 else 0.0
    if not np.isfinite(global_max) or global_max <= 1e-6:
        return 0.0

    if not polygon.is_valid:
        polygon = polygon.buffer(0)
    if polygon.is_empty:
        return 0.0

    projected = _precompute_projected_triangles_2d(
        orig_tris, origin, normal, u_axis, v_axis
    )
    if projected is None:
        return 0.0

    v0u, v0v, e1u, e1v, e2u, e2v, inv_denom, h0, h1, h2 = projected
    v1u = v0u + e1u
    v1v = v0v + e1v
    v2u = v0u + e2u
    v2v = v0v + e2v
    tri_max_h = np.maximum(np.maximum(h0, h1), h2)
    tri_min_h = np.minimum(np.minimum(h0, h1), h2)

    p_min_x, p_min_y, p_max_x, p_max_y = polygon.bounds
    tri_min_u = np.minimum(np.minimum(v0u, v1u), v2u)
    tri_max_u = np.maximum(np.maximum(v0u, v1u), v2u)
    tri_min_v = np.minimum(np.minimum(v0v, v1v), v2v)
    tri_max_v = np.maximum(np.maximum(v0v, v1v), v2v)
    cand_mask = (
        (tri_max_h > 1e-6)
        & (tri_max_u >= p_min_x - 1e-7)
        & (tri_min_u <= p_max_x + 1e-7)
        & (tri_max_v >= p_min_y - 1e-7)
        & (tri_min_v <= p_max_y + 1e-7)
    )
    cand_indices = np.flatnonzero(cand_mask)
    if cand_indices.size == 0:
        return 0.0

    # Branch-and-bound in descending order of triangle max height.
    order = cand_indices[np.argsort(-tri_max_h[cand_indices])]
    prepared_polygon = prep(polygon)
    max_h = 0.0
    for idx in order:
        t_max = float(tri_max_h[idx])
        if t_max <= max_h + 1e-12:
            break
        tri_poly = sg.Polygon(
            (
                (float(v0u[idx]), float(v0v[idx])),
                (float(v1u[idx]), float(v1v[idx])),
                (float(v2u[idx]), float(v2v[idx])),
            )
        )
        if tri_poly.is_empty or not prepared_polygon.intersects(tri_poly):
            continue
        if prepared_polygon.covers(tri_poly):
            max_h = t_max
            break
        inter = tri_poly.intersection(polygon)
        coords = _iter_geometry_coords_2d(inter)
        if not coords:
            continue
        pts = np.asarray(coords, dtype=np.float64)
        du = pts[:, 0] - float(v0u[idx])
        dv = pts[:, 1] - float(v0v[idx])
        inv_d = float(inv_denom[idx])
        alpha = (du * float(e2v[idx]) - dv * float(e2u[idx])) * inv_d
        beta = (float(e1u[idx]) * dv - float(e1v[idx]) * du) * inv_d
        heights = (
            (1.0 - alpha - beta) * float(h0[idx])
            + alpha * float(h1[idx])
            + beta * float(h2[idx])
        )
        local_max = float(np.max(heights))
        local_max = min(max(local_max, float(tri_min_h[idx])), t_max)
        if local_max > max_h:
            max_h = local_max

    return min(max(0.0, max_h), max(0.0, global_max))


def _min_selected_surface_height_mm(
    base_mesh: trimesh.Trimesh,
    footprint: SurfaceFootprint,
    polygon: BaseGeometry,
) -> float | None:
    """Return exact analytical minimum local surface height over ``polygon``.

    Height is an affine function on each projected selected triangle, so the
    minimum over ``triangle ∩ polygon`` (including exterior rings, hole rings,
    and triangle-edge intersections with polygon edges) is attained at the
    intersection vertices. Returns ``None`` if no selected triangle overlaps
    ``polygon`` with positive area.
    """

    if polygon is None or polygon.is_empty:
        return None
    if not footprint.face_indices or len(base_mesh.faces) == 0:
        return None
    if any(
        not isinstance(index, int)
        or isinstance(index, bool)
        or index < 0
        or index >= len(base_mesh.faces)
        for index in footprint.face_indices
    ):
        return None

    origin = np.asarray(footprint.frame.origin, dtype=np.float64)
    normal = np.asarray(footprint.frame.normal, dtype=np.float64)
    normal_len = float(np.linalg.norm(normal))
    if normal_len <= 1e-9:
        return None
    normal = normal / normal_len
    u_axis = np.asarray(footprint.frame.u_axis, dtype=np.float64)
    v_axis = np.asarray(footprint.frame.v_axis, dtype=np.float64)

    vertices = np.asarray(base_mesh.vertices, dtype=np.float64)
    faces = np.asarray(base_mesh.faces, dtype=np.int64)
    orig_tris = vertices[faces[list(footprint.face_indices)]]
    if orig_tris.size == 0:
        return None

    if not polygon.is_valid:
        polygon = polygon.buffer(0)
    if polygon.is_empty:
        return None

    projected = _precompute_projected_triangles_2d(
        orig_tris, origin, normal, u_axis, v_axis
    )
    if projected is None:
        return None

    v0u, v0v, e1u, e1v, e2u, e2v, inv_denom, h0, h1, h2 = projected
    v1u = v0u + e1u
    v1v = v0v + e1v
    v2u = v0u + e2u
    v2v = v0v + e2v
    tri_min_h = np.minimum(np.minimum(h0, h1), h2)
    tri_max_h = np.maximum(np.maximum(h0, h1), h2)

    p_min_x, p_min_y, p_max_x, p_max_y = polygon.bounds
    tri_min_u = np.minimum(np.minimum(v0u, v1u), v2u)
    tri_max_u = np.maximum(np.maximum(v0u, v1u), v2u)
    tri_min_v = np.minimum(np.minimum(v0v, v1v), v2v)
    tri_max_v = np.maximum(np.maximum(v0v, v1v), v2v)
    cand_mask = (
        (tri_max_u >= p_min_x - 1e-7)
        & (tri_min_u <= p_max_x + 1e-7)
        & (tri_max_v >= p_min_y - 1e-7)
        & (tri_min_v <= p_max_y + 1e-7)
    )
    cand_indices = np.flatnonzero(cand_mask)
    if cand_indices.size == 0:
        return None

    # Branch-and-bound in ascending order of triangle min height.
    order = cand_indices[np.argsort(tri_min_h[cand_indices])]
    prepared_polygon = prep(polygon)
    min_h: float | None = None
    for idx in order:
        t_min = float(tri_min_h[idx])
        if min_h is not None and t_min >= min_h - 1e-12:
            break
        tri_poly = sg.Polygon(
            (
                (float(v0u[idx]), float(v0v[idx])),
                (float(v1u[idx]), float(v1v[idx])),
                (float(v2u[idx]), float(v2v[idx])),
            )
        )
        if tri_poly.is_empty or not prepared_polygon.intersects(tri_poly):
            continue
        if prepared_polygon.covers(tri_poly):
            min_h = t_min if min_h is None else min(min_h, t_min)
            break
        inter = tri_poly.intersection(polygon)
        if inter.is_empty or inter.area <= 1e-12:
            continue
        coords = _iter_geometry_coords_2d(inter)
        if not coords:
            continue
        pts = np.asarray(coords, dtype=np.float64)
        du = pts[:, 0] - float(v0u[idx])
        dv = pts[:, 1] - float(v0v[idx])
        inv_d = float(inv_denom[idx])
        alpha = (du * float(e2v[idx]) - dv * float(e2u[idx])) * inv_d
        beta = (float(e1u[idx]) * dv - float(e1v[idx]) * du) * inv_d
        heights = (
            (1.0 - alpha - beta) * float(h0[idx])
            + alpha * float(h1[idx])
            + beta * float(h2[idx])
        )
        local_min = float(np.min(heights))
        local_min = min(max(local_min, t_min), float(tri_max_h[idx]))
        if min_h is None or local_min < min_h:
            min_h = local_min

    return min_h


def _validate_pattern_component_embedment(
    base_mesh: trimesh.Trimesh,
    footprint: SurfaceFootprint,
    pocket_polygon: BaseGeometry,
    *,
    embed_depth_mm: float,
) -> None:
    """Verify every independent pattern component embeds into solid base material.

    On concave selections with relaxed flatness tolerance, the fitted plane can
    hover above a trough so the pattern bottom sits in air with zero cut volume.
    Checks each connected component analytically against the selected triangles.
    """

    if not footprint.face_indices or len(base_mesh.faces) == 0:
        return
    if any(
        not isinstance(index, int)
        or isinstance(index, bool)
        or index < 0
        or index >= len(base_mesh.faces)
        for index in footprint.face_indices
    ):
        return

    components = polygon_components(pocket_polygon)
    if not components:
        return

    min_support_mm = _cutter_epsilon_mm(embed_depth_mm)
    for comp_poly in components:
        min_w_surf = _min_selected_surface_height_mm(base_mesh, footprint, comp_poly)
        if min_w_surf is None:
            raise ModelSurfaceError(
                f"{MODEL_SURFACE_CONCAVITY_UNSUPPORTED}: no_surface_support"
            )
        local_embed_mm = float(embed_depth_mm) + float(min_w_surf)
        if local_embed_mm < min_support_mm - 1e-6:
            raise ModelSurfaceError(
                f"{MODEL_SURFACE_CONCAVITY_UNSUPPORTED}: "
                f"pattern={embed_depth_mm:.6f}, "
                f"min_surface_height={min_w_surf:.6f}, "
                f"local_embed={local_embed_mm:.6f}, "
                f"required_support={min_support_mm:.6f}"
            )


def _clip_triangle_to_max_w(
    u0: float,
    v0: float,
    w0: float,
    u1: float,
    v1: float,
    w1: float,
    u2: float,
    v2: float,
    w2: float,
    w_max: float,
) -> list[tuple[float, float, float]]:
    """Clip a 3D triangle in local ``(u, v, w)`` coordinates to ``w <= w_max``."""

    pts = ((u0, v0, w0), (u1, v1, w1), (u2, v2, w2))
    out: list[tuple[float, float, float]] = []
    for i in range(3):
        a = pts[i]
        b = pts[(i + 1) % 3]
        a_in = a[2] <= w_max
        b_in = b[2] <= w_max
        if a_in:
            out.append(a)
        if a_in != b_in:
            dw = b[2] - a[2]
            t = 0.0 if abs(dw) <= 1e-15 else (w_max - a[2]) / dw
            t = min(max(t, 0.0), 1.0)
            out.append(
                (
                    a[0] + t * (b[0] - a[0]),
                    a[1] + t * (b[1] - a[1]),
                    w_max,
                )
            )
    return out


def _lookup_surface_height_at_uv(
    projected_orig_tris: tuple[
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
    ]
    | None,
    u: float,
    v: float,
    *,
    orig_grid: _GridIndex2D | None = None,
) -> float:
    """Return local selected-surface height at ``(u, v)``, falling back cleanly at seams."""

    if projected_orig_tris is None:
        return 0.0
    h, status = _lookup_original_surface_height_2d(
        projected_orig_tris, u, v, orig_grid=orig_grid
    )
    if status == "hit" and h is not None:
        return h
    v0u, v0v, e1u, e1v, e2u, e2v, inv_denom, h0, h1, h2 = projected_orig_tris
    if orig_grid is not None:
        cand = orig_grid.query_point(u, v)
        if cand.size == 0:
            return 0.0
        v0u = v0u[cand]
        v0v = v0v[cand]
        e1u = e1u[cand]
        e1v = e1v[cand]
        e2u = e2u[cand]
        e2v = e2v[cand]
        inv_denom = inv_denom[cand]
        h0 = h0[cand]
        h1 = h1[cand]
        h2 = h2[cand]
    du = u - v0u
    dv = v - v0v
    alpha = (du * e2v - dv * e2u) * inv_denom
    beta = (e1u * dv - e1v * du) * inv_denom
    near = (alpha >= -1e-3) & (beta >= -1e-3) & (alpha + beta <= 1.0 + 1e-3)
    if np.any(near):
        a = np.clip(alpha[near], 0.0, 1.0)
        b = np.clip(beta[near], 0.0, 1.0)
        s = a + b
        over = s > 1.0
        a = np.where(over, a / np.where(over, s, 1.0), a)
        b = np.where(over, b / np.where(over, s, 1.0), b)
        heights = (1.0 - a - b) * h0[near] + a * h1[near] + b * h2[near]
        return float(np.max(heights))
    return 0.0


def _triangle_w_at_uv(
    u: float,
    v: float,
    u0: float,
    v0: float,
    w0: float,
    e1u: float,
    e1v: float,
    e2u: float,
    e2v: float,
    inv_denom: float,
    w1: float,
    w2: float,
    w_min: float,
    w_max: float,
) -> float:
    """Evaluate a non-vertical triangle's local height ``w`` at ``(u, v)``."""

    du = u - u0
    dv = v - v0
    alpha = (du * e2v - dv * e2u) * inv_denom
    beta = (e1u * dv - e1v * du) * inv_denom
    w = (1.0 - alpha - beta) * w0 + alpha * w1 + beta * w2
    return min(max(float(w), w_min), w_max)


def _vertical_polygon_w_interval_at_point(
    clipped: list[tuple[float, float, float]],
    origin_u: float,
    origin_v: float,
    dir_u: float,
    dir_v: float,
    target_s: float,
) -> tuple[float, float] | None:
    """Intersect a vertical clipped polygon with the vertical line at coordinate ``target_s``."""

    ws: list[float] = []
    n = len(clipped)
    for i in range(n):
        a = clipped[i]
        b = clipped[(i + 1) % n]
        sa = (a[0] - origin_u) * dir_u + (a[1] - origin_v) * dir_v
        sb = (b[0] - origin_u) * dir_u + (b[1] - origin_v) * dir_v
        if abs(sa - target_s) <= 1e-7:
            ws.append(a[2])
        if (sa - target_s) * (sb - target_s) < 0.0:
            ds = sb - sa
            if abs(ds) > 1e-15:
                t = (target_s - sa) / ds
                ws.append(a[2] + t * (b[2] - a[2]))
    if not ws:
        return None
    return (min(ws), max(ws))


def _iter_line_segments_2d(
    geometry: BaseGeometry,
) -> list[tuple[float, float, float, float]]:
    """Extract all 2D linear sub-segments from a Shapely geometry."""

    if geometry is None or geometry.is_empty:
        return []
    if isinstance(geometry, (sg.LineString, sg.LinearRing)):
        coords = list(geometry.coords)
        return [
            (
                float(coords[i][0]),
                float(coords[i][1]),
                float(coords[i + 1][0]),
                float(coords[i + 1][1]),
            )
            for i in range(len(coords) - 1)
        ]
    if hasattr(geometry, "geoms"):
        segments: list[tuple[float, float, float, float]] = []
        for child in geometry.geoms:
            segments.extend(_iter_line_segments_2d(child))
        return segments
    return []


def _iter_vertical_segment_s_samples(
    clipped: list[tuple[float, float, float]],
    origin_u: float,
    origin_v: float,
    dir_u: float,
    dir_v: float,
    seg_in: BaseGeometry,
) -> list[float]:
    """Return full-interval ``s`` sample coordinates covering every sub-segment of ``seg_in``.

    Includes sub-segment endpoints, interior vertices of ``clipped`` projected onto ``s``,
    and the midpoint of every consecutive sub-interval so pinched triangle vertices at an
    endpoint can never hide an overlapping interior height interval.
    """

    vertex_s = [
        (pt[0] - origin_u) * dir_u + (pt[1] - origin_v) * dir_v
        for pt in clipped
    ]
    samples: list[float] = []
    for x0, y0, x1, y1 in _iter_line_segments_2d(seg_in):
        if (x1 - x0) * (x1 - x0) + (y1 - y0) * (y1 - y0) <= 1e-12:
            continue
        sa = (x0 - origin_u) * dir_u + (y0 - origin_v) * dir_v
        sb = (x1 - origin_u) * dir_u + (y1 - origin_v) * dir_v
        s_lo, s_hi = (sa, sb) if sa <= sb else (sb, sa)
        if s_hi - s_lo <= 1e-9:
            continue
        stops = [s_lo, s_hi]
        for sv in vertex_s:
            if s_lo + 1e-9 < sv < s_hi - 1e-9:
                stops.append(sv)
        stops.sort()
        dedup_stops = [stops[0]]
        for sv in stops[1:]:
            if sv - dedup_stops[-1] > 1e-9:
                dedup_stops.append(sv)
        for idx in range(len(dedup_stops)):
            samples.append(dedup_stops[idx])
            if idx + 1 < len(dedup_stops):
                samples.append(0.5 * (dedup_stops[idx] + dedup_stops[idx + 1]))
    return samples


def _deduplicate_sample_coords(
    target_polygon: BaseGeometry,
) -> list[tuple[float, float]]:
    """Collect deduplicated interior sample coordinates in O(K) using a 2D spatial hash."""

    dedup_tol_sq = 1e-18
    inv_cell = 1e8
    buckets: dict[tuple[int, int], list[tuple[float, float]]] = {}
    sample_coords: list[tuple[float, float]] = []

    def _try_add(x: float, y: float) -> None:
        gx = math.floor(x * inv_cell)
        gy = math.floor(y * inv_cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                existing_list = buckets.get((gx + dx, gy + dy))
                if not existing_list:
                    continue
                for ex, ey in existing_list:
                    if (x - ex) * (x - ex) + (y - ey) * (y - ey) <= dedup_tol_sq:
                        return
        buckets.setdefault((gx, gy), []).append((x, y))
        sample_coords.append((x, y))

    for component in polygon_components(target_polygon):
        rep_point = component.representative_point()
        _try_add(float(rep_point.x), float(rep_point.y))

    prepared_target = prep(target_polygon)
    centroid_point = target_polygon.centroid
    if prepared_target.contains(centroid_point):
        _try_add(float(centroid_point.x), float(centroid_point.y))

    min_x, min_y, max_x, max_y = target_polygon.bounds
    for x_value in np.linspace(min_x, max_x, num=6)[1:-1]:
        fx = float(x_value)
        for y_value in np.linspace(min_y, max_y, num=6)[1:-1]:
            fy = float(y_value)
            if prepared_target.contains(sg.Point(fx, fy)):
                _try_add(fx, fy)

    return sample_coords


def _resolve_rebuilt_selected_face_mask(
    tu: np.ndarray,
    tv: np.ndarray,
    tw: np.ndarray,
    tri_min_u: np.ndarray,
    tri_max_u: np.ndarray,
    tri_min_v: np.ndarray,
    tri_max_v: np.ndarray,
    tri_min_w: np.ndarray,
    tri_max_w: np.ndarray,
    tri_nw: np.ndarray,
    target_bounds: tuple[float, float, float, float],
    projected_orig_tris: tuple[
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
    ]
    | None,
    orig_grid: _GridIndex2D | None,
    target_polygon: BaseGeometry | None = None,
) -> np.ndarray:
    """Identify rebuilt triangles in ``trace_mesh`` that lie directly on the original selected surface.

    Used only when ``surface_face_mask`` is unavailable (e.g. after Manifold3D boolean union
    re-triangulates an intersecting multi-shell group). Every non-selected triangle on the
    same shell (such as a spatially separated cantilever hovering above the surface) remains
    unmasked and is checked against the strict outward cutter clearance tolerance.
    """

    face_count = len(tu)
    matched = np.zeros(face_count, dtype=bool)
    if face_count == 0:
        return matched

    height_tol = 2e-4
    min_normal_dot = float(np.cos(np.deg2rad(0.5)))
    b_min_x, b_min_y, b_max_x, b_max_y = target_bounds

    if projected_orig_tris is None:
        return (
            (tri_nw > 0.5)
            & (tri_min_w >= -height_tol)
            & (tri_max_w <= height_tol)
        )

    v0u, v0v, e1u, e1v, e2u, e2v, inv_denom, h0, h1, h2 = projected_orig_tris
    min_w_surf = float(min(np.min(h0), np.min(h1), np.min(h2)))
    max_w_surf = float(max(np.max(h0), np.max(h1), np.max(h2)))

    cand_mask = (
        (tri_nw > 0.5)
        & (tri_max_w >= min_w_surf - height_tol)
        & (tri_min_w <= max_w_surf + height_tol)
        & (tri_max_u >= b_min_x - 1e-6)
        & (tri_min_u <= b_max_x + 1e-6)
        & (tri_max_v >= b_min_y - 1e-6)
        & (tri_min_v <= b_max_y + 1e-6)
    )
    cand_indices = np.flatnonzero(cand_mask)
    if cand_indices.size == 0:
        return matched

    # Unit normals of original selected triangles in orthonormal (u, v, w) coordinates.
    orig_dh1 = h1 - h0
    orig_dh2 = h2 - h0
    onx = e1v * orig_dh2 - orig_dh1 * e2v
    ony = orig_dh1 * e2u - e1u * orig_dh2
    onz = e1u * e2v - e1v * e2u
    on_len = np.sqrt(onx * onx + ony * ony + onz * onz)
    valid_on = on_len > 1e-12
    safe_on_len = np.where(valid_on, on_len, 1.0)
    onx = np.where(valid_on, onx / safe_on_len, 0.0)
    ony = np.where(valid_on, ony / safe_on_len, 0.0)
    onz = np.where(valid_on, onz / safe_on_len, 0.0)
    all_orig_indices = np.arange(len(v0u), dtype=np.int64)

    prepared_target = prep(target_polygon) if target_polygon is not None else None

    for idx in cand_indices:
        u0, u1, u2 = float(tu[idx, 0]), float(tu[idx, 1]), float(tu[idx, 2])
        v0, v1, v2 = float(tv[idx, 0]), float(tv[idx, 1]), float(tv[idx, 2])
        w0, w1, w2 = float(tw[idx, 0]), float(tw[idx, 1]), float(tw[idx, 2])

        ce1u, ce1v, ce1w = u1 - u0, v1 - v0, w1 - w0
        ce2u, ce2v, ce2w = u2 - u0, v2 - v0, w2 - w0
        cnx = ce1v * ce2w - ce1w * ce2v
        cny = ce1w * ce2u - ce1u * ce2w
        cnz = ce1u * ce2v - ce1v * ce2u
        cn_len = math.sqrt(cnx * cnx + cny * cny + cnz * cnz)
        if cn_len <= 1e-12:
            continue
        cnx /= cn_len
        cny /= cn_len
        cnz /= cn_len

        samples: list[tuple[float, float, float]] = []
        if target_polygon is not None and prepared_target is not None:
            tri_denom = ce1u * ce2v - ce1v * ce2u
            if abs(tri_denom) > 1e-12:
                reb_poly = sg.Polygon(((u0, v0), (u1, v1), (u2, v2)))
                if not reb_poly.is_empty and prepared_target.intersects(reb_poly):
                    clip = (
                        reb_poly
                        if prepared_target.covers(reb_poly)
                        else reb_poly.intersection(target_polygon)
                    )
                    if not clip.is_empty and clip.area > 1e-9:
                        inv_tri_denom = 1.0 / tri_denom
                        rep = clip.representative_point()
                        coords = [(float(rep.x), float(rep.y))]
                        coords.extend(_iter_geometry_coords_2d(clip))
                        for pu, pv in coords:
                            pw = _triangle_w_at_uv(
                                pu,
                                pv,
                                u0,
                                v0,
                                w0,
                                ce1u,
                                ce1v,
                                ce2u,
                                ce2v,
                                inv_tri_denom,
                                w1,
                                w2,
                                float(tri_min_w[idx]),
                                float(tri_max_w[idx]),
                            )
                            samples.append((pu, pv, pw))
        if not samples:
            cu = (u0 + u1 + u2) / 3.0
            cv = (v0 + v1 + v2) / 3.0
            cw = (w0 + w1 + w2) / 3.0
            samples = [
                (cu, cv, cw),
                (0.9 * u0 + 0.1 * cu, 0.9 * v0 + 0.1 * cv, 0.9 * w0 + 0.1 * cw),
                (0.9 * u1 + 0.1 * cu, 0.9 * v1 + 0.1 * cv, 0.9 * w1 + 0.1 * cw),
                (0.9 * u2 + 0.1 * cu, 0.9 * v2 + 0.1 * cv, 0.9 * w2 + 0.1 * cw),
            ]

        all_match = True
        for pu, pv, pw in samples:
            if (
                orig_grid is not None
                and b_min_x <= pu <= b_max_x
                and b_min_y <= pv <= b_max_y
            ):
                orig_cands = orig_grid.query_point(pu, pv)
            else:
                orig_cands = all_orig_indices
            if orig_cands.size == 0:
                all_match = False
                break
            du = pu - v0u[orig_cands]
            dv = pv - v0v[orig_cands]
            alpha = (
                du * e2v[orig_cands] - dv * e2u[orig_cands]
            ) * inv_denom[orig_cands]
            beta = (
                e1u[orig_cands] * dv - e1v[orig_cands] * du
            ) * inv_denom[orig_cands]
            inside = (
                (alpha >= -1e-6)
                & (beta >= -1e-6)
                & (alpha + beta <= 1.0 + 1e-6)
            )
            if not np.any(inside):
                all_match = False
                break
            hit_idx = orig_cands[inside]
            a = alpha[inside]
            b = beta[inside]
            hit_h = (
                (1.0 - a - b) * h0[hit_idx]
                + a * h1[hit_idx]
                + b * h2[hit_idx]
            )
            dots = cnx * onx[hit_idx] + cny * ony[hit_idx] + cnz * onz[hit_idx]
            if not np.any(
                (np.abs(hit_h - pw) <= height_tol) & (dots >= min_normal_dot)
            ):
                all_match = False
                break
        if all_match:
            matched[idx] = True

    return matched


def _check_cutter_outward_interference(
    tu: np.ndarray,
    tv: np.ndarray,
    tw: np.ndarray,
    tri_min_u: np.ndarray,
    tri_max_u: np.ndarray,
    tri_min_v: np.ndarray,
    tri_max_v: np.ndarray,
    tri_min_w: np.ndarray,
    tri_max_w: np.ndarray,
    polygon: BaseGeometry,
    selected_face_mask: np.ndarray | None,
    projected_orig_tris: tuple[
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
    ]
    | None,
    orig_grid: _GridIndex2D | None,
    cutter_outward_reach_mm: float,
) -> None:
    """Reject any non-selected surface or foreign shell intruding into the cutter's outward reach."""

    if len(tu) == 0:
        return
    tri_tol = 1e-5
    min_inter_area = 1e-9
    w_top = float(cutter_outward_reach_mm) + 1e-5
    if projected_orig_tris is not None:
        min_w_surf = float(
            min(
                np.min(projected_orig_tris[7]),
                np.min(projected_orig_tris[8]),
                np.min(projected_orig_tris[9]),
            )
        )
    else:
        min_w_surf = 0.0

    p_min_x, p_min_y, p_max_x, p_max_y = polygon.bounds

    cand_mask = (
        (tri_max_w > min_w_surf + tri_tol)
        & (tri_min_w < w_top)
        & (tri_max_u >= p_min_x - 1e-6)
        & (tri_min_u <= p_max_x + 1e-6)
        & (tri_max_v >= p_min_y - 1e-6)
        & (tri_min_v <= p_max_y + 1e-6)
    )
    if selected_face_mask is not None:
        cand_mask &= ~selected_face_mask
    cand_indices = np.flatnonzero(cand_mask)
    if cand_indices.size == 0:
        return

    prepared_polygon = prep(polygon)
    inner_polygon = None
    prepared_inner = None
    has_inner = False
    boundary_guard = None

    for idx in cand_indices:
        u0, u1, u2 = float(tu[idx, 0]), float(tu[idx, 1]), float(tu[idx, 2])
        v0, v1, v2 = float(tv[idx, 0]), float(tv[idx, 1]), float(tv[idx, 2])
        w0, w1, w2 = float(tw[idx, 0]), float(tw[idx, 1]), float(tw[idx, 2])
        t_min_w = float(tri_min_w[idx])
        t_max_w = float(tri_max_w[idx])

        clipped = (
            [(u0, v0, w0), (u1, v1, w1), (u2, v2, w2)]
            if t_max_w <= w_top
            else _clip_triangle_to_max_w(
                u0, v0, w0, u1, v1, w1, u2, v2, w2, w_top
            )
        )
        if len(clipped) < 3:
            continue
        clip_max_w = max(pt[2] for pt in clipped)
        if clip_max_w <= min_w_surf + tri_tol:
            continue

        e1u = u1 - u0
        e1v = v1 - v0
        e2u = u2 - u0
        e2v = v2 - v0
        denom = e1u * e2v - e1v * e2u
        if abs(denom) > 1e-9:
            slice_poly = sg.Polygon([(pt[0], pt[1]) for pt in clipped])
            if not slice_poly.is_valid:
                slice_poly = slice_poly.buffer(0)
            if slice_poly.is_empty or slice_poly.area <= 1e-9:
                continue
            if not prepared_polygon.intersects(slice_poly):
                continue
            inter = (
                slice_poly
                if prepared_polygon.covers(slice_poly)
                else slice_poly.intersection(polygon)
            )
            if inter.is_empty or inter.area <= min_inter_area:
                continue
            inv_denom = 1.0 / denom
            w_cap = min(t_max_w, w_top)
            rep = inter.representative_point()
            test_coords = [(float(rep.x), float(rep.y))]
            test_coords.extend(_iter_geometry_coords_2d(inter))
            for pu, pv in test_coords:
                w_tri = _triangle_w_at_uv(
                    pu,
                    pv,
                    u0,
                    v0,
                    w0,
                    e1u,
                    e1v,
                    e2u,
                    e2v,
                    inv_denom,
                    w1,
                    w2,
                    t_min_w,
                    w_cap,
                )
                w_surf = _lookup_surface_height_at_uv(
                    projected_orig_tris, pu, pv, orig_grid=orig_grid
                )
                if w_tri > w_surf + tri_tol and w_tri <= w_top:
                    raise ModelSurfaceError(MODEL_SURFACE_THICKNESS_UNKNOWN)
        else:
            # Vertical or near-vertical triangle: check the entire 2D intersecting
            # segment interval inside ``polygon`` within the cutter's outward reach.
            best_pair = None
            best_len_sq = 0.0
            for i in range(len(clipped)):
                for j in range(i + 1, len(clipped)):
                    du_ij = clipped[j][0] - clipped[i][0]
                    dv_ij = clipped[j][1] - clipped[i][1]
                    d_sq = du_ij * du_ij + dv_ij * dv_ij
                    if d_sq > best_len_sq:
                        best_len_sq = d_sq
                        best_pair = (clipped[i], clipped[j])
            if best_pair is None or best_len_sq <= 1e-12:
                continue
            seg_len = float(np.sqrt(best_len_sq))
            p_a, p_b = best_pair
            seg = sg.LineString([(p_a[0], p_a[1]), (p_b[0], p_b[1])])
            if inner_polygon is None:
                inner_polygon = polygon.buffer(-1e-4)
                has_inner = (not inner_polygon.is_empty) and inner_polygon.area > 0.0
                prepared_inner = prep(inner_polygon) if has_inner else None
            if has_inner and prepared_inner is not None:
                if not prepared_inner.intersects(seg):
                    continue
                seg_in = seg.intersection(inner_polygon)
            else:
                if not prepared_polygon.intersects(seg):
                    continue
                if boundary_guard is None:
                    boundary_guard = polygon.boundary.buffer(1e-6)
                seg_in = seg.intersection(polygon).difference(boundary_guard)
            if seg_in.is_empty or seg_in.length <= 1e-5:
                continue
            dir_u = (p_b[0] - p_a[0]) / seg_len
            dir_v = (p_b[1] - p_a[1]) / seg_len
            for target_s in _iter_vertical_segment_s_samples(
                clipped, p_a[0], p_a[1], dir_u, dir_v, seg_in
            ):
                w_interval = _vertical_polygon_w_interval_at_point(
                    clipped, p_a[0], p_a[1], dir_u, dir_v, target_s
                )
                if w_interval is None:
                    continue
                w_lo, w_hi = w_interval
                pu = p_a[0] + target_s * dir_u
                pv = p_a[1] + target_s * dir_v
                w_surf = _lookup_surface_height_at_uv(
                    projected_orig_tris, pu, pv, orig_grid=orig_grid
                )
                if w_hi > w_surf + tri_tol and w_lo < w_top:
                    raise ModelSurfaceError(MODEL_SURFACE_THICKNESS_UNKNOWN)


def _exact_min_back_wall_depth_mm(
    tu: np.ndarray,
    tv: np.ndarray,
    tw: np.ndarray,
    tri_min_u: np.ndarray,
    tri_max_u: np.ndarray,
    tri_min_v: np.ndarray,
    tri_max_v: np.ndarray,
    tri_min_w: np.ndarray,
    tri_max_w: np.ndarray,
    tri_nw: np.ndarray,
    polygon: BaseGeometry,
    surface_face_mask: np.ndarray | None,
    skip_non_back_to_surface_mask: np.ndarray | None,
    projected_orig_tris: tuple[
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
    ]
    | None,
    orig_grid: _GridIndex2D | None,
    upper_bound_depth_mm: float,
) -> float:
    """Return exact minimum local thickness from selected surface to any back/cavity face over ``polygon``."""

    min_depth = float(upper_bound_depth_mm)
    if len(tu) == 0 or min_depth <= 0.0:
        return max(0.0, min_depth)

    if projected_orig_tris is not None:
        h_all = np.concatenate(
            (
                projected_orig_tris[7],
                projected_orig_tris[8],
                projected_orig_tris[9],
            )
        )
        min_w_surf = float(np.min(h_all))
        max_w_surf = float(np.max(h_all))
    else:
        min_w_surf = 0.0
        max_w_surf = 0.0

    p_min_x, p_min_y, p_max_x, p_max_y = polygon.bounds
    surf_floor = min(min_w_surf, 0.0)

    # Keep all back-facing sloped triangles (no coarse -0.01 slope cutoff) as well
    # as near-vertical internal slit faces penetrating underneath the pattern.
    cand_mask = (
        (tri_nw <= 1e-7)
        & (tri_min_w <= max_w_surf + 1e-6)
        & ((surf_floor - tri_max_w) < min_depth - 1e-12)
        & (tri_max_u >= p_min_x - 1e-6)
        & (tri_min_u <= p_max_x + 1e-6)
        & (tri_max_v >= p_min_y - 1e-6)
        & (tri_min_v <= p_max_y + 1e-6)
    )
    if surface_face_mask is not None:
        cand_mask &= ~surface_face_mask
    if skip_non_back_to_surface_mask is not None:
        cand_mask &= ~skip_non_back_to_surface_mask
    cand_indices = np.flatnonzero(cand_mask)
    if cand_indices.size == 0:
        return min_depth

    # Branch-and-bound: highest back-facing triangles first (smallest possible depth).
    order = cand_indices[np.argsort(-tri_max_w[cand_indices])]
    prepared_polygon = prep(polygon)
    # Chords between staggered float32 STL rim vertices can drift up to 0.6 µm.
    rim_tolerance_mm = 6e-4
    inner_polygon = None
    prepared_inner = None
    has_inner = False
    boundary_guard = None

    for idx in order:
        t_max_w = float(tri_max_w[idx])
        if surf_floor - t_max_w >= min_depth - 1e-12:
            break
        u0, u1, u2 = float(tu[idx, 0]), float(tu[idx, 1]), float(tu[idx, 2])
        v0, v1, v2 = float(tv[idx, 0]), float(tv[idx, 1]), float(tv[idx, 2])
        w0, w1, w2 = float(tw[idx, 0]), float(tw[idx, 1]), float(tw[idx, 2])
        e1u = u1 - u0
        e1v = v1 - v0
        e2u = u2 - u0
        e2v = v2 - v0
        denom = e1u * e2v - e1v * e2u
        t_min_w = float(tri_min_w[idx])
        nw_val = float(tri_nw[idx])

        # A long wall can have a real taper even at a near-vertical angle.
        near_vertical = abs(nw_val) <= 1e-3 and abs(nw_val) * (t_max_w - t_min_w) <= rim_tolerance_mm
        if nw_val < -1e-7 and not near_vertical and abs(denom) > 2e-10:
            inv_denom = 1.0 / denom
            if t_max_w > max_w_surf + 1e-6:
                clipped = _clip_triangle_to_max_w(
                    u0, v0, w0, u1, v1, w1, u2, v2, w2, max_w_surf + 1e-6
                )
                if len(clipped) < 3:
                    continue
                tri_poly = sg.Polygon([(pt[0], pt[1]) for pt in clipped])
            else:
                tri_poly = sg.Polygon(((u0, v0), (u1, v1), (u2, v2)))
            if not tri_poly.is_valid:
                tri_poly = tri_poly.buffer(0)
            if tri_poly.is_empty or tri_poly.area <= 1e-10:
                continue
            if not prepared_polygon.intersects(tri_poly):
                continue
            inter = (
                tri_poly
                if prepared_polygon.covers(tri_poly)
                else tri_poly.intersection(polygon)
            )
            if inter.is_empty or inter.area <= 1e-10:
                continue

            rep = inter.representative_point()
            test_coords = [(float(rep.x), float(rep.y))]
            test_coords.extend(_iter_geometry_coords_2d(inter))
            for pu, pv in test_coords:
                w_back = _triangle_w_at_uv(
                    pu,
                    pv,
                    u0,
                    v0,
                    w0,
                    e1u,
                    e1v,
                    e2u,
                    e2v,
                    inv_denom,
                    w1,
                    w2,
                    t_min_w,
                    t_max_w,
                )
                w_surf = _lookup_surface_height_at_uv(
                    projected_orig_tris, pu, pv, orig_grid=orig_grid
                )
                if w_back > w_surf + 1e-6:
                    continue
                local_depth = max(0.0, min(w_surf, 0.0) - w_back)
                if local_depth < min_depth:
                    min_depth = local_depth
                    if min_depth <= 0.0:
                        return 0.0
        elif t_min_w < max_w_surf - 1e-6:
            # Near-vertical / degenerate slit wall underneath the pattern interior:
            # check its full 2D intersecting segment inside ``inner_polygon``.
            clipped = (
                [(u0, v0, w0), (u1, v1, w1), (u2, v2, w2)]
                if t_max_w <= max_w_surf + 1e-6
                else _clip_triangle_to_max_w(
                    u0, v0, w0, u1, v1, w1, u2, v2, w2, max_w_surf + 1e-6
                )
            )
            if len(clipped) < 3:
                continue
            best_pair = None
            best_len_sq = 0.0
            for i in range(len(clipped)):
                for j in range(i + 1, len(clipped)):
                    du_ij = clipped[j][0] - clipped[i][0]
                    dv_ij = clipped[j][1] - clipped[i][1]
                    d_sq = du_ij * du_ij + dv_ij * dv_ij
                    if d_sq > best_len_sq:
                        best_len_sq = d_sq
                        best_pair = (clipped[i], clipped[j])
            if best_pair is None or best_len_sq <= 1e-12:
                continue
            seg_len = float(np.sqrt(best_len_sq))
            p_a, p_b = best_pair
            seg = sg.LineString([(p_a[0], p_a[1]), (p_b[0], p_b[1])])
            if inner_polygon is None:
                inner_polygon = polygon.buffer(-rim_tolerance_mm)
                has_inner = (not inner_polygon.is_empty) and inner_polygon.area > 0.0
                prepared_inner = prep(inner_polygon) if has_inner else None
            if has_inner and prepared_inner is not None:
                if not prepared_inner.intersects(seg):
                    continue
                seg_in = seg.intersection(inner_polygon)
            else:
                if not prepared_polygon.intersects(seg):
                    continue
                if boundary_guard is None:
                    boundary_guard = polygon.boundary.buffer(1e-6)
                seg_in = seg.intersection(polygon).difference(boundary_guard)
            if seg_in.is_empty or seg_in.length <= 1e-5:
                continue
            dir_u = (p_b[0] - p_a[0]) / seg_len
            dir_v = (p_b[1] - p_a[1]) / seg_len
            for target_s in _iter_vertical_segment_s_samples(
                clipped, p_a[0], p_a[1], dir_u, dir_v, seg_in
            ):
                w_interval = _vertical_polygon_w_interval_at_point(
                    clipped, p_a[0], p_a[1], dir_u, dir_v, target_s
                )
                if w_interval is None:
                    continue
                w_lo, w_hi = w_interval
                pu = p_a[0] + target_s * dir_u
                pv = p_a[1] + target_s * dir_v
                w_surf = _lookup_surface_height_at_uv(
                    projected_orig_tris, pu, pv, orig_grid=orig_grid
                )
                if w_lo >= w_surf - 1e-6 or w_hi > w_surf + 1e-6:
                    continue
                local_depth = max(0.0, min(w_surf, 0.0) - w_hi)
                if local_depth < min_depth:
                    min_depth = local_depth
                    if min_depth <= 0.0:
                        return 0.0

    return max(0.0, min_depth)


def _available_surface_depth_mm(
    base_mesh: trimesh.Trimesh,
    footprint: SurfaceFootprint,
    *,
    pocket_depth_mm: float | None = None,
    polygon: BaseGeometry | None = None,
) -> float:
    vertices = np.asarray(base_mesh.vertices, dtype=np.float64)
    normal = np.asarray(footprint.frame.normal, dtype=np.float64)
    origin = np.asarray(footprint.frame.origin, dtype=np.float64)
    normal_length = float(np.linalg.norm(normal))
    if vertices.size == 0 or normal_length <= 1e-9:
        raise ModelSurfaceError(MODEL_SURFACE_THICKNESS_UNKNOWN)
    normal /= normal_length
    u_axis = np.asarray(footprint.frame.u_axis, dtype=np.float64)
    v_axis = np.asarray(footprint.frame.v_axis, dtype=np.float64)
    target_polygon = (
        sg.Polygon(footprint.outer, holes=list(footprint.holes))
        if polygon is None
        else polygon
    )
    if not target_polygon.is_valid:
        target_polygon = target_polygon.buffer(0)
    if target_polygon.is_empty:
        raise ModelSurfaceError(MODEL_SURFACE_THICKNESS_UNKNOWN)

    sample_coords = _deduplicate_sample_coords(target_polygon)
    target_bounds = target_polygon.bounds

    trace_mesh = base_mesh
    mapped_face_indices: tuple[int, ...] = footprint.face_indices
    has_valid_orig_faces = bool(mapped_face_indices) and all(
        isinstance(index, int)
        and not isinstance(index, bool)
        and 0 <= index < len(base_mesh.faces)
        for index in mapped_face_indices
    )
    use_face_mask = bool(mapped_face_indices)
    projected_orig_tris = None
    orig_grid: _GridIndex2D | None = None
    orig_surface_mean_normal: np.ndarray | None = None
    cutter_outward_reach_mm = _cutter_epsilon_mm(pocket_depth_mm)
    if has_valid_orig_faces:
        orig_tris = vertices[
            np.asarray(base_mesh.faces, dtype=np.int64)[list(mapped_face_indices)]
        ]
        orig_cross = np.cross(
            orig_tris[:, 1] - orig_tris[:, 0],
            orig_tris[:, 2] - orig_tris[:, 0],
        )
        orig_cross_norms = np.linalg.norm(orig_cross, axis=1)
        if np.any(orig_cross_norms > 1e-12):
            mean_n = np.sum(orig_cross[orig_cross_norms > 1e-12], axis=0)
            mean_n_len = float(np.linalg.norm(mean_n))
            if mean_n_len > 1e-12:
                orig_surface_mean_normal = mean_n / mean_n_len
        projected_orig_tris = _precompute_projected_triangles_2d(
            orig_tris, origin, normal, u_axis, v_axis
        )
        if projected_orig_tris is not None:
            ov0u, ov0v, oe1u, oe1v, oe2u, oe2v = projected_orig_tris[:6]
            ov1u = ov0u + oe1u
            ov2u = ov0u + oe2u
            ov1v = ov0v + oe1v
            ov2v = ov0v + oe2v
            orig_grid = _build_grid_index_2d(
                np.minimum(np.minimum(ov0u, ov1u), ov2u),
                np.maximum(np.maximum(ov0u, ov1u), ov2u),
                np.minimum(np.minimum(ov0v, ov1v), ov2v),
                np.maximum(np.maximum(ov0v, ov1v), ov2v),
                target_bounds,
            )
        cutter_outward_reach_mm = _cutter_outward_reach_mm(
            base_mesh,
            footprint,
            target_polygon,
            pocket_depth_mm=pocket_depth_mm,
        )

    if len(base_mesh.faces) > 0 and base_mesh.is_watertight:
        analysis = analyze_closed_shells(base_mesh)
        if analysis.status == "ok" and analysis.any_needs_union:
            trace_mesh, face_map = get_prepared_boolean_mesh_with_face_map(base_mesh)
            if use_face_mask and face_map is not None:
                if all(
                    isinstance(index, int)
                    and not isinstance(index, bool)
                    and 0 <= index < len(face_map)
                    and int(face_map[index]) >= 0
                    for index in footprint.face_indices
                ):
                    mapped_face_indices = tuple(
                        int(face_map[index]) for index in footprint.face_indices
                    )
                    use_face_mask = True
                else:
                    use_face_mask = False

    triangles = np.asarray(trace_mesh.triangles, dtype=np.float64)
    surface_face_mask = None
    if use_face_mask:
        if any(
            not isinstance(index, int) or isinstance(index, bool)
            or index < 0 or index >= len(triangles)
            for index in mapped_face_indices
        ):
            raise ModelSurfaceError(MODEL_SURFACE_THICKNESS_UNKNOWN)
        surface_face_mask = np.zeros(len(triangles), dtype=bool)
        surface_face_mask[list(mapped_face_indices)] = True

    if len(triangles) > 0:
        delta = triangles - origin
        tu = delta @ u_axis
        tv = delta @ v_axis
        tw = delta @ normal
        tri_min_u = np.min(tu, axis=1)
        tri_max_u = np.max(tu, axis=1)
        tri_min_v = np.min(tv, axis=1)
        tri_max_v = np.max(tv, axis=1)
        tri_min_w = np.min(tw, axis=1)
        tri_max_w = np.max(tw, axis=1)
        tri_grid = _build_grid_index_2d(
            tri_min_u, tri_max_u, tri_min_v, tri_max_v, target_bounds
        )
    else:
        tu = np.empty((0, 3), dtype=np.float64)
        tv = np.empty((0, 3), dtype=np.float64)
        tw = np.empty((0, 3), dtype=np.float64)
        tri_min_u = np.empty(0, dtype=np.float64)
        tri_max_u = np.empty(0, dtype=np.float64)
        tri_min_v = np.empty(0, dtype=np.float64)
        tri_max_v = np.empty(0, dtype=np.float64)
        tri_min_w = np.empty(0, dtype=np.float64)
        tri_max_w = np.empty(0, dtype=np.float64)
        tri_grid = _build_grid_index_2d(
            tri_min_u, tri_max_u, tri_min_v, tri_max_v, target_bounds
        )

    inward_direction = -normal
    local_depths: list[float] = []
    non_grazing_misses = 0
    grazing_offsets = ((1e-4, 0.0), (-1e-4, 0.0), (0.0, 1e-4), (0.0, -1e-4))
    local_entry_tol_mm = 0.002 if projected_orig_tris is not None else 0.02
    prepared_target_for_grazing = None

    def _trace_at_uv(u_coord: float, v_coord: float) -> tuple[float | None, str]:
        expected_entry: float | None = None
        if projected_orig_tris is not None:
            orig_h, orig_status = _lookup_original_surface_height_2d(
                projected_orig_tris, u_coord, v_coord, orig_grid=orig_grid
            )
            if orig_status != "hit" or orig_h is None:
                return None, orig_status
            expected_entry = -orig_h
        surface_point = origin + u_axis * u_coord + v_axis * v_coord
        cand = tri_grid.query_point(u_coord, v_coord)
        cand_tris = triangles[cand] if cand.size > 0 else triangles[:0]
        cand_mask = (
            surface_face_mask[cand]
            if surface_face_mask is not None and cand.size > 0
            else (surface_face_mask[:0] if surface_face_mask is not None else None)
        )
        return _trace_surface_ray_depth(
            cand_tris,
            surface_point,
            inward_direction,
            cand_mask,
            entry_tolerance_mm=local_entry_tol_mm,
            expected_entry_mm=expected_entry,
            min_overhang_clearance_mm=cutter_outward_reach_mm,
        )

    for px, py in sample_coords:
        depth, status = _trace_at_uv(px, py)
        if status == "hit" and depth is not None:
            local_depths.append(depth)
            continue
        if status == "no_exit":
            raise ModelSurfaceError(MODEL_SURFACE_THICKNESS_UNKNOWN)
        if status == "grazing":
            if prepared_target_for_grazing is None:
                prepared_target_for_grazing = prep(target_polygon)
            neighbor_depths: list[float] = []
            for du, dv in grazing_offsets:
                nx_coord = px + du
                ny_coord = py + dv
                if not prepared_target_for_grazing.contains(
                    sg.Point(nx_coord, ny_coord)
                ):
                    continue
                n_depth, n_status = _trace_at_uv(nx_coord, ny_coord)
                if n_status == "no_exit":
                    raise ModelSurfaceError(MODEL_SURFACE_THICKNESS_UNKNOWN)
                if n_status == "hit" and n_depth is not None:
                    neighbor_depths.append(n_depth)
            if neighbor_depths:
                local_depths.append(min(neighbor_depths))
                continue
        non_grazing_misses += 1

    # Require strictly more than half of deduplicated interior sample rays to
    # resolve cleanly AND reject any unexplained non-grazing coverage gap.
    if (
        not local_depths
        or len(local_depths) * 2 <= len(sample_coords)
        or non_grazing_misses > 0
    ):
        raise ModelSurfaceError(MODEL_SURFACE_THICKNESS_UNKNOWN)

    ray_min_depth = min(local_depths)
    if len(triangles) > 0:
        cross_edges = np.cross(
            triangles[:, 1] - triangles[:, 0],
            triangles[:, 2] - triangles[:, 0],
        )
        cross_norms = np.linalg.norm(cross_edges, axis=1)
        tri_nw = np.zeros(len(triangles), dtype=np.float64)
        valid_n = cross_norms > 1e-12
        tri_nw[valid_n] = (cross_edges[valid_n] @ normal) / cross_norms[valid_n]
        effective_selected_mask = (
            surface_face_mask
            if surface_face_mask is not None
            else _resolve_rebuilt_selected_face_mask(
                tu,
                tv,
                tw,
                tri_min_u,
                tri_max_u,
                tri_min_v,
                tri_max_v,
                tri_min_w,
                tri_max_w,
                tri_nw,
                target_bounds,
                projected_orig_tris,
                orig_grid,
                target_polygon=target_polygon,
            )
        )

        _check_cutter_outward_interference(
            tu,
            tv,
            tw,
            tri_min_u,
            tri_max_u,
            tri_min_v,
            tri_max_v,
            tri_min_w,
            tri_max_w,
            target_polygon,
            effective_selected_mask,
            projected_orig_tris,
            orig_grid,
            cutter_outward_reach_mm,
        )

        skip_non_back_to_surface_mask = None
        if polygon is None and orig_surface_mean_normal is not None:
            tri_nw_orig = np.zeros(len(triangles), dtype=np.float64)
            tri_nw_orig[valid_n] = (
                cross_edges[valid_n] @ orig_surface_mean_normal
            ) / cross_norms[valid_n]
            skip_non_back_to_surface_mask = tri_nw_orig >= -1e-7

        exact_min_depth = _exact_min_back_wall_depth_mm(
            tu,
            tv,
            tw,
            tri_min_u,
            tri_max_u,
            tri_min_v,
            tri_max_v,
            tri_min_w,
            tri_max_w,
            tri_nw,
            target_polygon,
            effective_selected_mask,
            skip_non_back_to_surface_mask,
            projected_orig_tris,
            orig_grid,
            ray_min_depth,
        )
        return min(ray_min_depth, exact_min_depth)

    return ray_min_depth


def _pattern_xy_bounds_mm(
    pattern_scene: trimesh.Scene,
) -> tuple[float, float, float, float]:
    certified_domain = _certified_pattern_domain(pattern_scene)
    if certified_domain is not None:
        return certified_domain.writer_canvas_bounds_mm

    bounds = np.asarray(pattern_scene.bounds, dtype=np.float64)
    if bounds.shape != (2, 3) or not np.all(np.isfinite(bounds)):
        raise ModelSurfaceError("Overlay pattern scene has invalid bounds.")
    actual_min_x = float(bounds[0, 0])
    actual_min_y = float(bounds[0, 1])
    actual_max_x = float(bounds[1, 0])
    actual_max_y = float(bounds[1, 1])
    raw_bounds = pattern_scene.metadata.get(MODEL_SURFACE_LOGICAL_XY_BOUNDS_KEY)
    if raw_bounds is None:
        logical_bounds = (
            actual_min_x,
            actual_min_y,
            actual_max_x,
            actual_max_y,
        )
    else:
        try:
            logical_bounds = tuple(float(value) for value in raw_bounds)
        except (TypeError, ValueError) as exc:
            raise ModelSurfaceError(
                "Overlay pattern logical XY bounds are invalid."
            ) from exc
        if len(logical_bounds) != 4 or not np.all(np.isfinite(logical_bounds)):
            raise ModelSurfaceError("Overlay pattern logical XY bounds are invalid.")

    logical_min_x, logical_min_y, logical_max_x, logical_max_y = logical_bounds
    if logical_max_x <= logical_min_x or logical_max_y <= logical_min_y:
        raise ModelSurfaceError("Overlay pattern scene has invalid logical XY size.")
    if (
        actual_min_x < logical_min_x - 1e-9
        or actual_min_y < logical_min_y - 1e-9
        or actual_max_x > logical_max_x + 1e-9
        or actual_max_y > logical_max_y + 1e-9
    ):
        raise ModelSurfaceError(
            "Overlay pattern geometry exceeds its logical XY bounds."
        )
    return logical_bounds


def _trace_surface_ray_depth(
    triangles: np.ndarray,
    ray_origin: np.ndarray,
    ray_direction: np.ndarray,
    surface_face_mask: np.ndarray | None = None,
    *,
    entry_tolerance_mm: float = 0.02,
    expected_entry_mm: float | None = None,
    min_overhang_clearance_mm: float | None = None,
) -> tuple[float | None, str]:
    """Pair the selected surface entry with its first exit and classify misses.

    Returns ``(depth_mm, status)`` where ``status`` is one of
    ``"hit"``, ``"grazing"``, ``"no_entry"``, or ``"no_exit"``.
    """
    target_entry = 0.0 if expected_entry_mm is None else float(expected_entry_mm)
    overhang_ceiling = (
        None
        if min_overhang_clearance_mm is None
        else -max(entry_tolerance_mm, float(min_overhang_clearance_mm))
    )
    edge_a = triangles[:, 1] - triangles[:, 0]
    edge_b = triangles[:, 2] - triangles[:, 0]
    direction = np.broadcast_to(ray_direction, edge_b.shape)
    cross_direction_edge_b = np.cross(direction, edge_b)
    determinant = np.einsum("ij,ij->i", edge_a, cross_direction_edge_b)
    non_parallel = np.abs(determinant) > 1e-10
    inverse_determinant = np.zeros_like(determinant)
    inverse_determinant[non_parallel] = 1.0 / determinant[non_parallel]

    origin_delta = ray_origin - triangles[:, 0]
    barycentric_u = inverse_determinant * np.einsum(
        "ij,ij->i",
        origin_delta,
        cross_direction_edge_b,
    )
    origin_cross_edge_a = np.cross(origin_delta, edge_a)
    barycentric_v = inverse_determinant * np.einsum(
        "ij,ij->i",
        direction,
        origin_cross_edge_a,
    )
    distance = inverse_determinant * np.einsum(
        "ij,ij->i",
        edge_b,
        origin_cross_edge_a,
    )
    finite_dist = non_parallel & np.isfinite(distance)
    valid = (
        finite_dist
        & (barycentric_u >= -1e-9)
        & (barycentric_v >= -1e-9)
        & (barycentric_u + barycentric_v <= 1.0 + 1e-9)
    )
    # Detect numerical seam/edge grazing (within 1e-5 barycentric margin of an
    # entry/exit triangle edge) so neighborhood resampling is strictly limited
    # to genuine numerical degeneracies rather than real holes.
    near_edge = (
        finite_dist
        & (barycentric_u >= -1e-5)
        & (barycentric_v >= -1e-5)
        & (barycentric_u + barycentric_v <= 1.0 + 1e-5)
    )
    entry_mask = valid & (determinant > 0.0)
    near_entry_mask = near_edge & (determinant > 0.0)
    if surface_face_mask is not None:
        entry_mask &= surface_face_mask
        near_entry_mask &= surface_face_mask

    entries = distance[entry_mask]
    if entries.size == 0:
        if np.any(near_entry_mask):
            return None, "grazing"
        return None, "no_entry"

    if surface_face_mask is not None:
        entry = float(np.min(entries))
        if abs(entry - target_entry) > entry_tolerance_mm:
            return None, "no_entry"
        if overhang_ceiling is not None and entry < overhang_ceiling - 1e-6:
            return None, "no_entry"
        all_exits = distance[valid & (determinant < 0.0)]
        # Verify the selected entry is not buried inside another solid interval
        # along the ray and that no overhang intrudes into the cutter's outward reach.
        other_entries = distance[valid & (determinant > 0.0) & (~surface_face_mask)]
        for other_entry in other_entries:
            other_entry_f = float(other_entry)
            if other_entry_f < entry - entry_tolerance_mm:
                paired_exits = all_exits[all_exits >= other_entry_f - 1e-9]
                if paired_exits.size > 0:
                    paired_exit_f = float(np.min(paired_exits))
                    if paired_exit_f > entry - entry_tolerance_mm:
                        return None, "no_entry"
                    if overhang_ceiling is not None and paired_exit_f > overhang_ceiling:
                        return None, "no_entry"
        exits = all_exits[all_exits >= entry - 1e-9]
        if exits.size == 0:
            near_exits = distance[
                near_edge & (determinant < 0.0) & (distance >= entry - 1e-5)
            ]
            if near_exits.size > 0:
                return None, "grazing"
            return None, "no_exit"
        exit_distance = float(np.min(exits))
    else:
        # Without face provenance (rebuilt intersecting group or legacy footprint),
        # require an exterior entry matching the exact local expected surface
        # height within tight tolerance. Skip separate overhanging solids strictly
        # beyond the cutter's outward reach, and reject any point buried inside a
        # solid interval, blocked by a close overhang, or unreachable by the cutter.
        all_exits = distance[valid & (determinant < 0.0)]
        all_near_exits = distance[near_edge & (determinant < 0.0)]
        chosen_entry: float | None = None
        chosen_exit: float | None = None
        for cand_entry in np.sort(entries):
            cand_entry_f = float(cand_entry)
            cand_exits = all_exits[all_exits >= cand_entry_f - 1e-9]
            if cand_exits.size == 0:
                near_exits = all_near_exits[all_near_exits >= cand_entry_f - 1e-5]
                if near_exits.size > 0:
                    return None, "grazing"
                return None, "no_exit"
            cand_exit_f = float(np.min(cand_exits))
            if cand_entry_f < target_entry - entry_tolerance_mm:
                if cand_exit_f > target_entry - entry_tolerance_mm:
                    return None, "no_entry"
                if overhang_ceiling is not None and cand_exit_f > overhang_ceiling:
                    return None, "no_entry"
                continue
            if cand_entry_f > target_entry + entry_tolerance_mm:
                return None, "no_entry"
            if overhang_ceiling is not None and cand_entry_f < overhang_ceiling - 1e-6:
                return None, "no_entry"
            chosen_entry = cand_entry_f
            chosen_exit = cand_exit_f
            break
        if chosen_entry is None or chosen_exit is None:
            if np.any(
                near_entry_mask
                & (distance >= target_entry - entry_tolerance_mm - 1e-5)
                & (distance <= target_entry + entry_tolerance_mm + 1e-5)
            ):
                return None, "grazing"
            return None, "no_entry"
        entry = chosen_entry
        exit_distance = chosen_exit

    # Exclude empty space above the true surface and material above an inset
    # fitted plane. The overlay is embedded starting at that fitted plane.
    depth = exit_distance - max(entry, 0.0)
    return (max(0.0, depth) if exit_distance - entry > 1e-6 else 0.0), "hit"


def _surface_ray_depth_mm(
    triangles: np.ndarray,
    ray_origin: np.ndarray,
    ray_direction: np.ndarray,
    surface_face_mask: np.ndarray | None = None,
) -> float | None:
    """Pair the selected surface entry with its first exit."""
    depth, _status = _trace_surface_ray_depth(
        triangles,
        ray_origin,
        ray_direction,
        surface_face_mask,
    )
    return depth


def _pattern_z_bounds_mm(pattern_scene: trimesh.Scene) -> tuple[float, float]:
    certified_domain = _certified_pattern_domain(pattern_scene)
    if certified_domain is not None:
        return certified_domain.writer_z_bounds_mm

    bounds = np.asarray(pattern_scene.bounds, dtype=np.float64)
    if bounds.shape != (2, 3) or not np.all(np.isfinite(bounds)):
        raise ModelSurfaceError("Overlay pattern scene has invalid bounds.")
    actual_min_z = float(bounds[0, 2])
    actual_max_z = float(bounds[1, 2])
    raw_bounds = pattern_scene.metadata.get(MODEL_SURFACE_DISPLAY_Z_BOUNDS_KEY)
    if raw_bounds is None:
        logical_min_z, logical_max_z = actual_min_z, actual_max_z
    else:
        try:
            logical_min_z, logical_max_z = (float(value) for value in raw_bounds)
        except (TypeError, ValueError) as exc:
            raise ModelSurfaceError("Overlay pattern logical Z bounds are invalid.") from exc
        if not np.all(np.isfinite([logical_min_z, logical_max_z])):
            raise ModelSurfaceError("Overlay pattern logical Z bounds are invalid.")
        if actual_min_z < logical_min_z - 1e-9 or actual_max_z > logical_max_z + 1e-9:
            raise ModelSurfaceError("Overlay pattern geometry exceeds its logical Z bounds.")
    if logical_max_z <= logical_min_z:
        raise ModelSurfaceError("Overlay pattern scene has invalid Z depth.")
    return logical_min_z, logical_max_z


def _pattern_layer_heights_mm(pattern_scene: trimesh.Scene) -> tuple[float, ...]:
    certified_domain = _certified_pattern_domain(pattern_scene)
    if certified_domain is not None:
        return certified_domain.layer_heights_mm

    raw_heights = pattern_scene.metadata.get(
        MODEL_SURFACE_DISPLAY_LAYER_HEIGHTS_KEY
    )
    if raw_heights is None:
        return ()
    try:
        layer_heights = tuple(float(value) for value in raw_heights)
    except (TypeError, ValueError) as exc:
        raise ModelSurfaceError("Overlay pattern layer heights are invalid.") from exc
    if not layer_heights or not np.all(np.isfinite(layer_heights)):
        raise ModelSurfaceError("Overlay pattern layer heights are invalid.")
    if any(value <= 0.0 for value in layer_heights):
        raise ModelSurfaceError("Overlay pattern layer heights must be positive.")
    logical_min_z, logical_max_z = _pattern_z_bounds_mm(pattern_scene)
    if abs(sum(layer_heights) - (logical_max_z - logical_min_z)) > 1e-9:
        raise ModelSurfaceError(
            "Overlay pattern layer heights do not match its logical Z depth."
        )
    return layer_heights


def _certified_pattern_domain(
    pattern_scene: trimesh.Scene,
) -> LayeredCoordinateDomain | None:
    """Return the producer-certified domain or preserve the legacy path."""

    try:
        return read_layered_coordinate_domain(
            pattern_scene,
            require_certified=True,
        )
    except ValueError as exc:
        raise ModelSurfaceError(
            "Overlay pattern coordinate-domain metadata is invalid."
        ) from exc


def _footprint_prism_to_surface_transform(
    footprint: SurfaceFootprint,
    *,
    z_offset_mm: float,
) -> np.ndarray:
    u_axis = np.asarray(footprint.frame.u_axis, dtype=np.float64)
    v_axis = np.asarray(footprint.frame.v_axis, dtype=np.float64)
    normal = np.asarray(footprint.frame.normal, dtype=np.float64)
    origin = np.asarray(footprint.frame.origin, dtype=np.float64)

    transform = np.eye(4)
    transform[:3, 0] = u_axis
    transform[:3, 1] = v_axis
    transform[:3, 2] = normal
    transform[:3, 3] = origin + normal * float(z_offset_mm)
    return transform


def _apply_face_color(mesh: trimesh.Trimesh, rgb: tuple[int, int, int]) -> None:
    color = np.array((*rgb, 255), dtype=np.uint8)
    mesh.visual.face_colors = np.tile(color, (len(mesh.faces), 1))


def _extract_preview_color(mesh: trimesh.Trimesh) -> tuple[int, int, int]:
    rgba = getattr(mesh.visual, "face_colors", None)
    if rgba is not None and len(rgba):
        return tuple(int(value) for value in rgba[0][:3])
    return (200, 200, 200)
