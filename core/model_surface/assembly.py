from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np
import shapely.geometry as sg
from shapely.geometry.base import BaseGeometry
import trimesh

from core.layered_coordinate_domain import (
    LayeredCoordinateDomain,
    read_layered_coordinate_domain,
)
from core.model_surface.footprint import valid_polygonal_area
from core.model_surface.solid_clip import (
    DEFAULT_BACK_SKIN_MM,
    DEFAULT_LAYER_HEIGHT_MM,
    cut_exact_surface_pocket,
    partition_embedded_overlay_solids,
)
from core.model_surface.types import (
    MODEL_SURFACE_FATAL_ERRORS,
    EmbeddingReport,
    ModelSurfaceError,
    SurfaceDecalSpec,
    SurfaceFootprint,
)

MODEL_SURFACE_DISPLAY_Z_BOUNDS_KEY = "model_surface_display_z_bounds_mm"
MODEL_SURFACE_DISPLAY_LAYER_HEIGHTS_KEY = "model_surface_display_layer_heights_mm"
MODEL_SURFACE_LOGICAL_XY_BOUNDS_KEY = "model_surface_logical_xy_bounds_mm"
MODEL_SURFACE_PROJECT_SLOT_NAMES_KEY = "model_surface_project_slot_names"
_SURFACE_FRAME_NORMAL_KEY = "_model_surface_frame_normal"
_SURFACE_USER_TILT_KEY = "_model_surface_user_tilt"
_SURFACE_EFFECTIVE_ORIENTATION_KEY = "model_surface_effective_face_orientation"
_SURFACE_EMBEDDING_REPORT_KEY = "model_surface_embedding_report"


@dataclass(frozen=True)
class PreparedSurfacePattern:
    """Printable pattern geometry paired with its exact local XY footprint.

    将可打印图案几何与其精确局部 XY 轮廓绑定的中间产物。
    """

    scene: trimesh.Scene
    printable_footprint: BaseGeometry

    @property
    def geometry(self) -> Mapping[str, trimesh.Trimesh]:
        return self.scene.geometry

    @property
    def metadata(self) -> dict[str, Any]:
        return self.scene.metadata

    @property
    def bounds(self) -> np.ndarray:
        return self.scene.bounds


@dataclass(frozen=True)
class OverlaySceneResult:
    """Assembled model-surface overlay scene ready for export.

    可供导出的模型覆面装配场景。
    """

    scene: trimesh.Scene
    slot_names: list[str]
    preview_colors: dict[str, tuple[int, int, int]]
    embedding_report: EmbeddingReport | None = None

    @property
    def project_slot_names(self) -> list[str]:
        """Return the selected material palette independently of object names."""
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
    pattern_scene: PreparedSurfacePattern | trimesh.Scene | None = None,
    footprint: SurfaceFootprint | None = None,
    pocket_depth_mm: float = 0.0,
    base_slot_name: str = "surface_base",
    base_color: tuple[int, int, int] = (245, 245, 245),
    allow_uncut_base: bool = False,
    decals: Sequence[SurfaceDecalSpec] | None = None,
    back_skin_mm: float = DEFAULT_BACK_SKIN_MM,
    layer_height_mm: float = DEFAULT_LAYER_HEIGHT_MM,
    _take_pattern_ownership: bool = False,
) -> OverlaySceneResult:
    """Partition color pattern meshes and model base into exact disjoint 3D solids.

    使用精确三维实体剖分将彩色图案网格嵌入选中模型表面。
    """

    if decals is None:
        if pattern_scene is None or footprint is None:
            raise ModelSurfaceError("pattern_scene and footprint are required.")
        decal_list = [
            SurfaceDecalSpec(
                pattern_scene=pattern_scene,
                footprint=footprint,
                pocket_depth_mm=float(pocket_depth_mm),
                back_skin_mm=back_skin_mm,
                layer_height_mm=layer_height_mm,
            )
        ]
    else:
        decal_list = list(decals)

    partitioned = partition_embedded_overlay_solids(
        base_mesh,
        decals=decal_list,
        base_slot_name=base_slot_name,
        base_color=base_color,
        default_back_skin_mm=back_skin_mm,
        default_layer_height_mm=layer_height_mm,
        allow_uncut_base=allow_uncut_base,
        _take_pattern_ownership=_take_pattern_ownership,
    )
    partitioned.scene.metadata[_SURFACE_FRAME_NORMAL_KEY] = tuple(
        float(v) for v in decal_list[0].footprint.frame.normal
    )
    partitioned.scene.metadata[_SURFACE_EMBEDDING_REPORT_KEY] = partitioned.report.to_public_dict()
    return OverlaySceneResult(
        scene=partitioned.scene,
        slot_names=partitioned.slot_names,
        preview_colors=partitioned.preview_colors,
        embedding_report=partitioned.report,
    )


def apply_model_transform_to_overlay_scene(
    result: OverlaySceneResult,
    model_transform: dict | None,
    *,
    _copy_scene: bool = True,
) -> OverlaySceneResult:
    """Apply the user's model object transform to the assembled overlay scene."""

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

    raw_normal = transformed_scene.metadata.get(_SURFACE_FRAME_NORMAL_KEY)
    if raw_normal is not None:
        rotated_normal = matrix[:3, :3] @ np.asarray(raw_normal, dtype=np.float64)
        norm = float(np.linalg.norm(rotated_normal))
        if norm > 1e-12:
            transformed_scene.metadata[_SURFACE_FRAME_NORMAL_KEY] = tuple(
                float(v) for v in (rotated_normal / norm)
            )
    if abs(rotation_deg[0]) > 1e-6 or abs(rotation_deg[1]) > 1e-6:
        transformed_scene.metadata[_SURFACE_USER_TILT_KEY] = True

    return OverlaySceneResult(
        scene=transformed_scene,
        slot_names=list(result.slot_names),
        preview_colors=dict(result.preview_colors),
        embedding_report=result.embedding_report,
    )


def orient_overlay_scene_for_print(
    result: OverlaySceneResult,
    face_orientation: str,
    *,
    footprint: SurfaceFootprint | None = None,
    _copy_scene: bool = True,
) -> OverlaySceneResult:
    """Orient the assembled display face flat onto the build plate (min_z = 0.0).

    When ``face_orientation == "down"`` and a raised lip/bezel lifts the decorated
    face > 0.05 mm above the bed or a broad flange would hang in air, prefer the flatter back.
    """

    normalized_orientation = str(face_orientation or "down").lower()
    if normalized_orientation not in {"down", "up"}:
        raise ModelSurfaceError("Model-surface overlay requires a single display face.")

    bounds = np.asarray(result.scene.bounds, dtype=np.float64)
    if bounds.shape != (2, 3) or not np.all(np.isfinite(bounds)):
        raise ModelSurfaceError("Overlay scene has invalid bounds.")

    raw_normal = result.scene.metadata.get(_SURFACE_FRAME_NORMAL_KEY)
    if raw_normal is not None:
        surface_normal = np.asarray(raw_normal, dtype=np.float64)
    elif footprint is not None:
        surface_normal = np.asarray(footprint.frame.normal, dtype=np.float64)
    else:
        surface_normal = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    n_len = float(np.linalg.norm(surface_normal))
    surface_normal = surface_normal / n_len if n_len > 1e-12 else np.array([0.0, 0.0, 1.0])

    center = (bounds[0] + bounds[1]) / 2.0
    user_tilted = bool(result.scene.metadata.get(_SURFACE_USER_TILT_KEY, False))
    auto_flipped_up = False
    effective_orientation = normalized_orientation

    if user_tilted:
        if normalized_orientation == "down":
            rot_matrix = trimesh.transformations.rotation_matrix(np.pi, [0.0, 1.0, 0.0], point=center)
        else:
            rot_matrix = np.eye(4, dtype=np.float64)
    else:
        target_vec = np.array([0.0, 0.0, -1.0 if normalized_orientation == "down" else 1.0])
        rot_matrix = _right_handed_align_transform(surface_normal, target_vec, center)
        if normalized_orientation == "down":
            bed_lift = _measure_decorated_face_bed_lift(result.scene, rot_matrix)
            up_matrix = _right_handed_align_transform(
                surface_normal, np.array([0.0, 0.0, 1.0]), center,
            )
            down_contact = _bed_contact_area(result.scene, rot_matrix)
            up_contact = _bed_contact_area(result.scene, up_matrix)
            # A broad, thin flange can overhang even when the artwork touches
            # the bed. Flip when the back supports more than twice the area.
            if up_contact > down_contact + 1e-3 and (bed_lift > 0.05 or up_contact > 2 * down_contact):
                rot_matrix = up_matrix
                auto_flipped_up = True
                effective_orientation = "up"
                flip_reason = "auto_flipped_up_raised_lip" if bed_lift > 0.05 else "auto_flipped_up_bed_contact"

    transformed_scene = result.scene.copy() if _copy_scene else result.scene
    if not np.allclose(rot_matrix, np.eye(4), atol=1e-12):
        _apply_transform_to_scene_geometry(transformed_scene, rot_matrix)

    new_bounds = np.asarray(transformed_scene.bounds, dtype=np.float64)
    if new_bounds.shape == (2, 3) and np.all(np.isfinite(new_bounds)):
        min_z = float(new_bounds[0, 2])
        if abs(min_z) > 1e-9:
            snap = np.eye(4, dtype=np.float64)
            snap[2, 3] = -min_z
            _apply_transform_to_scene_geometry(transformed_scene, snap)

    report = result.embedding_report
    if report is not None and auto_flipped_up:
        report = replace(
            report,
            auto_flipped_up=True,
            adaptations=[*report.adaptations, flip_reason],
        )
        transformed_scene.metadata[_SURFACE_EMBEDDING_REPORT_KEY] = report.to_public_dict()
    transformed_scene.metadata[_SURFACE_EFFECTIVE_ORIENTATION_KEY] = effective_orientation

    return OverlaySceneResult(
        scene=transformed_scene,
        slot_names=list(result.slot_names),
        preview_colors=dict(result.preview_colors),
        embedding_report=report,
    )


def _right_handed_align_transform(
    src_normal: np.ndarray,
    target_normal: np.ndarray,
    anchor: np.ndarray,
) -> np.ndarray:
    src = src_normal / max(1e-12, float(np.linalg.norm(src_normal)))
    dst = target_normal / max(1e-12, float(np.linalg.norm(target_normal)))
    dot = float(np.clip(np.dot(src, dst), -1.0, 1.0))
    if dot > 1.0 - 1e-12:
        rot3 = np.eye(3, dtype=np.float64)
    elif dot < -1.0 + 1e-12:
        axis = np.array([0.0, 1.0, 0.0]) if abs(src[1]) < 0.9 else np.array([1.0, 0.0, 0.0])
        axis = axis - float(np.dot(axis, src)) * src
        axis = axis / float(np.linalg.norm(axis))
        rot4 = trimesh.transformations.rotation_matrix(np.pi, axis)
        rot3 = rot4[:3, :3]
    else:
        v = np.cross(src, dst)
        k = np.array([
            [0.0, -v[2], v[1]],
            [v[2], 0.0, -v[0]],
            [-v[1], v[0], 0.0],
        ], dtype=np.float64)
        rot3 = np.eye(3, dtype=np.float64) + k + (k @ k) / (1.0 + dot)

    mat = np.eye(4, dtype=np.float64)
    mat[:3, :3] = rot3
    mat[:3, 3] = anchor - rot3 @ anchor
    return mat


def _measure_decorated_face_bed_lift(scene: trimesh.Scene, rot_matrix: np.ndarray) -> float:
    rot3 = rot_matrix[:3, :3]
    trans = rot_matrix[:3, 3]
    scene_min_z = float("inf")
    pattern_min_z = float("inf")
    for name, geom in scene.geometry.items():
        if not isinstance(geom, trimesh.Trimesh) or len(geom.vertices) == 0:
            continue
        z_vals = (np.asarray(geom.vertices, dtype=np.float64) @ rot3.T)[:, 2] + trans[2]
        g_min = float(np.min(z_vals))
        scene_min_z = min(scene_min_z, g_min)
        if name != "surface_base":
            pattern_min_z = min(pattern_min_z, g_min)
    if not np.isfinite(scene_min_z) or not np.isfinite(pattern_min_z):
        return 0.0
    return max(0.0, pattern_min_z - scene_min_z)


def _bed_contact_area(scene: trimesh.Scene, rot_matrix: np.ndarray, *, tol_mm: float = 0.05) -> float:
    rot3 = rot_matrix[:3, :3]
    trans = rot_matrix[:3, 3]
    all_mins: list[float] = []
    geom_data: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
    for geom in scene.geometry.values():
        if not isinstance(geom, trimesh.Trimesh) or len(geom.faces) == 0:
            continue
        verts = (np.asarray(geom.vertices, dtype=np.float64) @ rot3.T) + trans
        faces = np.asarray(geom.faces, dtype=np.int64)
        all_mins.append(float(np.min(verts[:, 2])))
        normals = np.asarray(geom.face_normals, dtype=np.float64) @ rot3.T
        areas = np.asarray(geom.area_faces, dtype=np.float64)
        geom_data.append((verts, faces, normals, areas))
    if not all_mins:
        return 0.0
    scene_min_z = min(all_mins)
    total = 0.0
    for verts, faces, normals, areas in geom_data:
        tri_z_max = np.max(verts[faces, 2], axis=1)
        on_bed = (tri_z_max <= scene_min_z + tol_mm) & (normals[:, 2] < -0.95)
        total += float(np.sum(areas[on_bed]))
    return total


def _apply_transform_to_scene_geometry(scene: trimesh.Scene, matrix: np.ndarray) -> None:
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
    """Cut an exact pocket below the pattern's printable local XY footprint."""

    pocket_polygon = _pattern_footprint_in_surface_coordinates(pattern, footprint)
    return cut_exact_surface_pocket(
        base_mesh, footprint, pocket_polygon, pocket_depth_mm=pocket_depth_mm,
    )


def cut_surface_pocket(
    base_mesh: trimesh.Trimesh,
    footprint: SurfaceFootprint,
    *,
    pocket_depth_mm: float,
) -> trimesh.Trimesh:
    """Cut an exact pocket into the selected model surface (no 0.02 mm void)."""

    polygon = _coerce_polygonal_geometry(
        footprint.to_shapely(),
        empty_error="Selected surface footprint is empty.",
    )
    return cut_exact_surface_pocket(
        base_mesh, footprint, polygon, pocket_depth_mm=pocket_depth_mm,
    )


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
        return PreparedSurfacePattern(pattern, sg.box(*logical_bounds))
    raise ModelSurfaceError("Overlay pattern scene is invalid.")


def _pattern_footprint_in_surface_coordinates(
    pattern: PreparedSurfacePattern,
    footprint: SurfaceFootprint,
) -> BaseGeometry:
    import shapely.affinity as sa

    logical_min_x, logical_min_y, logical_max_x, logical_max_y = _pattern_xy_bounds_mm(pattern.scene)
    scale_x = float(footprint.bounds_width_mm) / (logical_max_x - logical_min_x)
    scale_y = float(footprint.bounds_height_mm) / (logical_max_y - logical_min_y)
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
        raise ModelSurfaceError("Overlay pattern printable footprint exceeds its logical XY bounds.")
    mapped = sa.affine_transform(
        printable,
        (
            scale_x, 0.0, 0.0, scale_y,
            float(min_x) - scale_x * logical_min_x,
            float(min_y) - scale_y * logical_min_y,
        ),
    )
    mapped = _coerce_polygonal_geometry(mapped, empty_error="Overlay pattern printable footprint is empty.")
    surface_polygon = _coerce_polygonal_geometry(
        footprint.to_shapely(),
        empty_error="Selected surface footprint is empty.",
    )
    try:
        clipped = mapped.intersection(surface_polygon)
    except MODEL_SURFACE_FATAL_ERRORS:
        raise
    except Exception as exc:
        raise ModelSurfaceError("model_surface_boolean_failed") from exc
    return _coerce_polygonal_geometry(
        clipped, empty_error="Overlay pattern does not overlap the selected surface.",
    )


def _coerce_polygonal_geometry(geometry: BaseGeometry, *, empty_error: str) -> BaseGeometry:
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
    logical_min_x, logical_min_y, logical_max_x, logical_max_y = _pattern_xy_bounds_mm(pattern_scene)
    logical_z_min, _logical_z_max = _pattern_z_bounds_mm(pattern_scene)
    u_axis = np.asarray(footprint.frame.u_axis, dtype=np.float64)
    v_axis = np.asarray(footprint.frame.v_axis, dtype=np.float64)
    normal = np.asarray(footprint.frame.normal, dtype=np.float64)
    origin = np.asarray(footprint.frame.origin, dtype=np.float64)
    min_x, min_y = footprint.bounds_min
    scale_x = float(footprint.bounds_width_mm) / (logical_max_x - logical_min_x)
    scale_y = float(footprint.bounds_height_mm) / (logical_max_y - logical_min_y)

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


def _pattern_xy_bounds_mm(pattern_scene: trimesh.Scene) -> tuple[float, float, float, float]:
    certified_domain = _certified_pattern_domain(pattern_scene)
    if certified_domain is not None:
        return certified_domain.writer_canvas_bounds_mm

    bounds = np.asarray(pattern_scene.bounds, dtype=np.float64)
    if bounds.shape != (2, 3) or not np.all(np.isfinite(bounds)):
        raise ModelSurfaceError("Overlay pattern scene has invalid bounds.")
    actual_min_x, actual_min_y = float(bounds[0, 0]), float(bounds[0, 1])
    actual_max_x, actual_max_y = float(bounds[1, 0]), float(bounds[1, 1])
    raw_bounds = pattern_scene.metadata.get(MODEL_SURFACE_LOGICAL_XY_BOUNDS_KEY)
    if raw_bounds is None:
        logical_bounds = (actual_min_x, actual_min_y, actual_max_x, actual_max_y)
    else:
        try:
            logical_bounds = tuple(float(value) for value in raw_bounds)
        except (TypeError, ValueError) as exc:
            raise ModelSurfaceError("Overlay pattern logical XY bounds are invalid.") from exc
        if len(logical_bounds) != 4 or not np.all(np.isfinite(logical_bounds)):
            raise ModelSurfaceError("Overlay pattern logical XY bounds are invalid.")
    lmin_x, lmin_y, lmax_x, lmax_y = logical_bounds
    if lmax_x <= lmin_x or lmax_y <= lmin_y:
        raise ModelSurfaceError("Overlay pattern scene has invalid logical XY size.")
    if (
        actual_min_x < lmin_x - 1e-9
        or actual_min_y < lmin_y - 1e-9
        or actual_max_x > lmax_x + 1e-9
        or actual_max_y > lmax_y + 1e-9
    ):
        raise ModelSurfaceError("Overlay pattern geometry exceeds its logical XY bounds.")
    return logical_bounds


def _pattern_z_bounds_mm(pattern_scene: trimesh.Scene) -> tuple[float, float]:
    certified_domain = _certified_pattern_domain(pattern_scene)
    if certified_domain is not None:
        return certified_domain.writer_z_bounds_mm

    bounds = np.asarray(pattern_scene.bounds, dtype=np.float64)
    if bounds.shape != (2, 3) or not np.all(np.isfinite(bounds)):
        raise ModelSurfaceError("Overlay pattern scene has invalid bounds.")
    actual_min_z, actual_max_z = float(bounds[0, 2]), float(bounds[1, 2])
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

    raw_heights = pattern_scene.metadata.get(MODEL_SURFACE_DISPLAY_LAYER_HEIGHTS_KEY)
    if raw_heights is None:
        return ()
    try:
        layer_heights = tuple(float(value) for value in raw_heights)
    except (TypeError, ValueError) as exc:
        raise ModelSurfaceError("Overlay pattern layer heights are invalid.") from exc
    if not layer_heights or not np.all(np.isfinite(layer_heights)) or any(v <= 0.0 for v in layer_heights):
        raise ModelSurfaceError("Overlay pattern layer heights are invalid.")
    logical_min_z, logical_max_z = _pattern_z_bounds_mm(pattern_scene)
    if abs(sum(layer_heights) - (logical_max_z - logical_min_z)) > 1e-9:
        raise ModelSurfaceError("Overlay pattern layer heights do not match its logical Z depth.")
    return layer_heights


def _certified_pattern_domain(pattern_scene: trimesh.Scene) -> LayeredCoordinateDomain | None:
    try:
        return read_layered_coordinate_domain(pattern_scene, require_certified=True)
    except ValueError as exc:
        raise ModelSurfaceError("Overlay pattern coordinate-domain metadata is invalid.") from exc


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
