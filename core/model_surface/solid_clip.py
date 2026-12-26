from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import math
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely
import shapely.affinity as sa
import shapely.geometry as sg
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
import trimesh

from core.layered_coordinate_domain import read_layered_coordinate_domain
from core.manifold_compat import compose_manifolds, remove_degenerate_triangles
from core.model_surface.footprint import polygon_components, valid_polygonal_area
from core.model_surface.types import (
    MODEL_SURFACE_FATAL_ERRORS,
    EmbeddingReport,
    ModelSurfaceError,
    PlaneFrame,
    SurfaceDecalSpec,
    SurfaceFootprint,
    SurfaceThicknessProfile,
)
from core.model_surface.validation import (
    MODEL_SURFACE_BOOLEAN_FAILED,
    MODEL_SURFACE_INSUFFICIENT_THICKNESS,
    prepare_model_surface_mesh_for_boolean,
)

if TYPE_CHECKING:
    import manifold3d as m3d

DEFAULT_BACK_SKIN_MM = 0.16
BACK_SKIN_STEPDOWN_SCHEDULE_MM = (0.16, 0.08, 0.0)
DEFAULT_LAYER_HEIGHT_MM = 0.08
_OUTWARD_VIEWING_EPS_MM = 0.02
_LATERAL_CONVEX_EPS_MM = 0.05
_CONCAVE_DIHEDRAL_TOL_MM = 1e-4
_BASE_SUBTRACT_EPS_MM = 1e-3
_MIN_SOLID_VOLUME_MM3 = 1e-4
_THIN_WAFER_COVERAGE_THRESHOLD = 0.10


@dataclass(frozen=True)
class PartitionedOverlaySolids:
    """Exact 3D partitioned solids and embedding telemetry."""

    scene: trimesh.Scene
    slot_names: list[str]
    preview_colors: dict[str, tuple[int, int, int]]
    report: EmbeddingReport


def profile_surface_thickness(
    base_mesh: trimesh.Trimesh,
    footprint: SurfaceFootprint,
    *,
    requested_depth_mm: float | None = None,
    layer_height_mm: float = DEFAULT_LAYER_HEIGHT_MM,
) -> SurfaceThicknessProfile:
    """Profile local wall thickness across ``footprint`` in < 15 ms via vectorized rays."""

    del layer_height_mm
    surface_poly = _footprint_polygonal_geometry(footprint)
    if surface_poly is None or surface_poly.is_empty or surface_poly.area <= 0.0:
        return SurfaceThicknessProfile(0.0, 0.0, 0.0, 0.0, 1.0, 0)

    sample_uv = _sample_interior_uv(surface_poly)
    if len(sample_uv) == 0:
        return SurfaceThicknessProfile(0.0, 0.0, 0.0, 0.0, 1.0, 0)

    vertices = np.asarray(base_mesh.vertices, dtype=np.float64)
    faces = np.asarray(base_mesh.faces, dtype=np.int64)
    if len(vertices) == 0 or len(faces) == 0:
        return SurfaceThicknessProfile(0.0, 0.0, 0.0, 0.0, 1.0, 0)

    origin = np.asarray(footprint.frame.origin, dtype=np.float64)
    u_axis = np.asarray(footprint.frame.u_axis, dtype=np.float64)
    v_axis = np.asarray(footprint.frame.v_axis, dtype=np.float64)
    normal = np.asarray(footprint.frame.normal, dtype=np.float64)
    frame_sign = 1.0 if float(np.dot(np.cross(u_axis, v_axis), normal)) >= 0.0 else -1.0

    rel = vertices - origin
    vu = rel @ u_axis
    vv = rel @ v_axis
    vw = rel @ normal

    min_u, min_v, max_u, max_v = surface_poly.bounds
    tri_u = vu[faces]
    tri_v = vv[faces]
    tri_min_u = np.min(tri_u, axis=1)
    tri_max_u = np.max(tri_u, axis=1)
    tri_min_v = np.min(tri_v, axis=1)
    tri_max_v = np.max(tri_v, axis=1)

    in_roi = (
        (tri_max_u >= min_u - 0.05)
        & (tri_min_u <= max_u + 0.05)
        & (tri_max_v >= min_v - 0.05)
        & (tri_min_v <= max_v + 0.05)
    )
    roi_indices = np.flatnonzero(in_roi)
    if len(roi_indices) == 0:
        return SurfaceThicknessProfile(0.0, 0.0, 0.0, 0.0, 1.0, 0)

    roi_faces = faces[roi_indices]
    roi_u = tri_u[roi_indices]
    roi_v = tri_v[roi_indices]
    roi_w = vw[roi_faces]

    e1_u = roi_u[:, 1] - roi_u[:, 0]
    e1_v = roi_v[:, 1] - roi_v[:, 0]
    e2_u = roi_u[:, 2] - roi_u[:, 0]
    e2_v = roi_v[:, 2] - roi_v[:, 0]
    denom = (e1_u * e2_v - e1_v * e2_u) * frame_sign

    roi_tris = vertices[roi_faces]
    twice_3d_area = np.linalg.norm(
        np.cross(roi_tris[:, 1] - roi_tris[:, 0], roi_tris[:, 2] - roi_tris[:, 0]),
        axis=1,
    )
    non_grazing = np.isfinite(denom) & (twice_3d_area > 1e-12) & (np.abs(denom) > 1e-4 * twice_3d_area)

    selected_mask: np.ndarray | None = None
    w_min_sel, w_max_sel = _selected_w_bounds(vw, faces, footprint.face_indices)
    if footprint.face_indices:
        valid_sel = [int(i) for i in footprint.face_indices if 0 <= int(i) < len(faces)]
        if len(valid_sel) == len(footprint.face_indices):
            selected_mask = np.zeros(len(faces), dtype=bool)
            selected_mask[valid_sel] = True

    roi_min_u = tri_min_u[roi_indices]
    roi_max_u = tri_max_u[roi_indices]
    roi_min_v = tri_min_v[roi_indices]
    roi_max_v = tri_max_v[roi_indices]

    depths: list[float] = []
    chunk_size = 64
    for start in range(0, len(sample_uv), chunk_size):
        pts = sample_uv[start : start + chunk_size]
        pu = pts[:, 0][:, None]
        pv = pts[:, 1][:, None]
        cand = (
            non_grazing[None, :]
            & (pu >= roi_min_u[None, :] - 1e-7)
            & (pu <= roi_max_u[None, :] + 1e-7)
            & (pv >= roi_min_v[None, :] - 1e-7)
            & (pv <= roi_max_v[None, :] + 1e-7)
        )
        ray_idx, local_tri_idx = np.nonzero(cand)
        if len(ray_idx) == 0:
            continue
        du = pts[ray_idx, 0] - roi_u[local_tri_idx, 0]
        dv = pts[ray_idx, 1] - roi_v[local_tri_idx, 0]
        d_val = denom[local_tri_idx]
        inv_d = 1.0 / d_val
        alpha = (du * e2_v[local_tri_idx] - dv * e2_u[local_tri_idx]) * inv_d * frame_sign
        beta = (e1_u[local_tri_idx] * dv - e1_v[local_tri_idx] * du) * inv_d * frame_sign
        hit = (alpha >= -1e-7) & (beta >= -1e-7) & (alpha + beta <= 1.0 + 1e-7)
        if not np.any(hit):
            continue
        r_hit = ray_idx[hit]
        t_hit = local_tri_idx[hit]
        w_hit = (
            (1.0 - alpha[hit] - beta[hit]) * roi_w[t_hit, 0]
            + alpha[hit] * roi_w[t_hit, 1]
            + beta[hit] * roi_w[t_hit, 2]
        )
        is_entry = d_val[hit] > 0.0
        orig_tri = roi_indices[t_hit]
        is_sel = (
            selected_mask[orig_tri]
            if selected_mask is not None
            else (w_hit >= w_min_sel - 0.1) & (w_hit <= w_max_sel + 0.1)
        )

        for local_r in range(len(pts)):
            mask_r = r_hit == local_r
            if not np.any(mask_r):
                continue
            ws = w_hit[mask_r]
            entries = is_entry[mask_r]
            sels = is_sel[mask_r]
            order = np.lexsort((entries.astype(np.int8), -ws))
            ws = ws[order]
            entries = entries[order]
            sels = sels[order]
            depth_r = _pair_exterior_selected_interval(
                ws, entries, sels, w_min_sel=w_min_sel, w_max_sel=w_max_sel,
            )
            if depth_r is not None:
                depths.append(depth_r)

    if not depths:
        return SurfaceThicknessProfile(0.0, 0.0, 0.0, 0.0, 1.0, 0)

    arr = np.asarray(depths, dtype=np.float64)
    req = float(requested_depth_mm) if requested_depth_mm and requested_depth_mm > 0.0 else 0.0
    thin_ratio = float(np.mean(arr < req - 1e-4)) if req > 0.0 else 0.0
    return SurfaceThicknessProfile(
        depth_min_mm=float(np.min(arr)),
        depth_p10_mm=float(np.percentile(arr, 10)),
        depth_median_mm=float(np.percentile(arr, 50)),
        bulk_thickness_mm=float(np.percentile(arr, 50)),
        thin_area_ratio=thin_ratio,
        valid_sample_count=int(len(arr)),
    )


def _pair_exterior_selected_interval(
    ws_desc: np.ndarray,
    entries: np.ndarray,
    sels: np.ndarray,
    *,
    w_min_sel: float,
    w_max_sel: float,
) -> float | None:
    inside = 0
    matched_entry_w: float | None = None
    fallback_entry_w: float | None = None
    for idx in range(len(ws_desc)):
        w_val = float(ws_desc[idx])
        if entries[idx]:
            if inside == 0:
                if sels[idx]:
                    matched_entry_w = w_val
                elif fallback_entry_w is None and (w_min_sel - 0.05 <= w_val <= w_max_sel + 0.05):
                    fallback_entry_w = w_val
            inside += 1
        else:
            if inside > 0:
                inside -= 1
            if inside == 0:
                if matched_entry_w is not None:
                    return max(0.0, matched_entry_w - w_val)
                if fallback_entry_w is not None and not np.any(sels):
                    return max(0.0, fallback_entry_w - w_val)
                matched_entry_w = None
                fallback_entry_w = None
    return None


def _sample_interior_uv(surface_poly: BaseGeometry) -> np.ndarray:
    min_u, min_v, max_u, max_v = surface_poly.bounds
    span_u = max_u - min_u
    span_v = max_v - min_v
    if span_u <= 1e-9 or span_v <= 1e-9:
        return np.empty((0, 2), dtype=np.float64)

    pts_list: list[tuple[float, float]] = []
    for res in (18, 36):
        eps_u = span_u * (0.5 / res)
        eps_v = span_v * (0.5 / res)
        us = np.linspace(min_u + eps_u, max_u - eps_u, res)
        vs = np.linspace(min_v + eps_v, max_v - eps_v, res)
        gu, gv = np.meshgrid(us, vs)
        fu = gu.ravel()
        fv = gv.ravel()
        inside = shapely.contains_xy(surface_poly, fu, fv)
        if np.any(inside):
            pts_list = list(zip(fu[inside].tolist(), fv[inside].tolist()))
        if len(pts_list) >= 12:
            break

    for comp in polygon_components(surface_poly):
        rep = comp.representative_point()
        pts_list.append((float(rep.x), float(rep.y)))
    return np.asarray(pts_list, dtype=np.float64) if pts_list else np.empty((0, 2), dtype=np.float64)


def partition_embedded_overlay_solids(
    base_mesh: trimesh.Trimesh,
    *,
    decals: Sequence[SurfaceDecalSpec],
    base_slot_name: str = "surface_base",
    base_color: tuple[int, int, int] = (245, 245, 245),
    default_back_skin_mm: float = DEFAULT_BACK_SKIN_MM,
    default_layer_height_mm: float = DEFAULT_LAYER_HEIGHT_MM,
    allow_uncut_base: bool = False,
    _take_pattern_ownership: bool = False,
) -> PartitionedOverlaySolids:
    """Partition ``base_mesh`` and one or more decal stacks into disjoint 3D solids."""

    if not decals:
        raise ModelSurfaceError("At least one decal specification is required.")

    import manifold3d as m3d

    from core.model_surface.assembly import (
        MODEL_SURFACE_DISPLAY_LAYER_HEIGHTS_KEY,
        MODEL_SURFACE_DISPLAY_Z_BOUNDS_KEY,
        _apply_face_color,
        _coerce_polygonal_geometry,
        _coerce_prepared_surface_pattern,
        _extract_preview_color,
        _footprint_prism_to_surface_transform,
        _pattern_depth_mm,
        _pattern_layer_heights_mm,
        _pattern_to_surface_transform,
        _pattern_xy_bounds_mm,
        _pattern_z_bounds_mm,
    )

    if allow_uncut_base:
        # Legacy passthrough used only when caller explicitly requests uncut base.
        decal = decals[0]
        prepared = _coerce_prepared_surface_pattern(decal.pattern_scene)
        embed_depth = _pattern_depth_mm(prepared.scene)
        transform = _pattern_to_surface_transform(prepared.scene, decal.footprint, embed_depth)
        result_scene = trimesh.Scene()
        base_copy = base_mesh.copy()
        base_copy.metadata["name"] = base_slot_name
        _apply_face_color(base_copy, base_color)
        result_scene.add_geometry(base_copy, node_name=base_slot_name, geom_name=base_slot_name)
        slot_names = [base_slot_name]
        preview_colors: dict[str, tuple[int, int, int]] = {base_slot_name: base_color}
        for name, mesh in prepared.scene.geometry.items():
            if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
                continue
            mesh_copy = mesh if _take_pattern_ownership else mesh.copy()
            mesh_copy.apply_transform(transform)
            mesh_copy.metadata["name"] = str(name)
            result_scene.add_geometry(mesh_copy, node_name=str(name), geom_name=str(name))
            slot_names.append(str(name))
            preview_colors[str(name)] = _extract_preview_color(mesh_copy)
        report = EmbeddingReport(
            requested_layers=max(1, len(_pattern_layer_heights_mm(prepared.scene))),
            effective_layers_min=max(1, len(_pattern_layer_heights_mm(prepared.scene))),
            effective_layers_max=max(1, len(_pattern_layer_heights_mm(prepared.scene))),
            trimmed_area_ratio=0.0,
            coating_adjusted=False,
            back_skin_mm=0.0,
            auto_flipped_up=False,
            depth_min_mm=0.0,
            depth_p10_mm=0.0,
            depth_median_mm=0.0,
            adaptations=[],
        )
        return PartitionedOverlaySolids(result_scene, slot_names, preview_colors, report)

    prepared_base = prepare_model_surface_mesh_for_boolean(base_mesh, _take_ownership=False)
    m_current = _trimesh_to_manifold(m3d, prepared_base)

    slot_manifolds: dict[str, list[Any]] = {}
    slot_colors: dict[str, tuple[int, int, int]] = {}
    slot_metadata: dict[str, dict[str, Any]] = {}
    display_layer_heights_mm: tuple[float, ...] = ()
    display_z_bounds_mm: tuple[float, float] | None = None

    requested_layers_max = 1
    eff_layers_min: int | None = None
    eff_layers_max = 1
    trimmed_ratios: list[float] = []
    used_skins: list[float] = []
    depth_mins: list[float] = []
    depth_p10s: list[float] = []
    depth_medians: list[float] = []
    adaptations: list[str] = []

    vertices_base = np.asarray(base_mesh.vertices, dtype=np.float64)
    faces_base = np.asarray(base_mesh.faces, dtype=np.int64)

    for decal_idx, decal in enumerate(decals):
        if decal.pocket_depth_mm <= 0.0:
            raise ModelSurfaceError("Pocket depth must be positive.")

        footprint = decal.footprint
        prepared = _coerce_prepared_surface_pattern(decal.pattern_scene)
        printable_scene = prepared.scene
        embed_depth_mm = _pattern_depth_mm(printable_scene)
        layer_heights = _pattern_layer_heights_mm(printable_scene)
        if decal_idx == 0 and layer_heights:
            display_layer_heights_mm = layer_heights
            display_z_bounds_mm = _pattern_z_bounds_mm(printable_scene)

        layer_h = float(decal.layer_height_mm or default_layer_height_mm)
        if layer_heights:
            non_coating_heights = [
                h for h in layer_heights
                if not ("Coating" in printable_scene.geometry and abs(h - layer_heights[-1]) < 1e-9)
            ]
            if non_coating_heights:
                layer_h = float(min(non_coating_heights))

        surface_2d = _coerce_polygonal_geometry(
            sg.Polygon(footprint.outer, holes=list(footprint.holes)),
            empty_error="Selected surface footprint is empty.",
        )

        origin = np.asarray(footprint.frame.origin, dtype=np.float64)
        normal = np.asarray(footprint.frame.normal, dtype=np.float64)
        vw_base = (vertices_base - origin) @ normal
        w_min_sel, w_max_sel = _selected_w_bounds(vw_base, faces_base, footprint.face_indices)

        profile = profile_surface_thickness(
            base_mesh,
            footprint,
            requested_depth_mm=embed_depth_mm,
            layer_height_mm=layer_h,
        )
        if profile.valid_sample_count > 0 and profile.bulk_thickness_mm < layer_h - 1e-4:
            raise ModelSurfaceError(
                f"{MODEL_SURFACE_INSUFFICIENT_THICKNESS}: "
                f"bulk={profile.bulk_thickness_mm:.3f}mm < single_layer={layer_h:.3f}mm"
            )

        delta_out = max(0.0, w_max_sel) + _OUTWARD_VIEWING_EPS_MM
        expanded_surface_2d = _build_topology_aware_surface_2d(
            vertices_base, faces_base, footprint, surface_2d,
        )
        mapped_printable = _map_printable_to_surface(prepared, footprint)
        p_cut_2d = valid_polygonal_area(
            mapped_printable.buffer(0.01, join_style=2).intersection(expanded_surface_2d)
        )
        if p_cut_2d is None or p_cut_2d.is_empty or p_cut_2d.area <= 0.0:
            p_cut_2d = _coerce_polygonal_geometry(
                mapped_printable.intersection(expanded_surface_2d),
                empty_error="Overlay pattern does not overlap the selected surface.",
            )
        mapped_area = float(
            max(
                1e-9,
                (valid_polygonal_area(mapped_printable.intersection(expanded_surface_2d)) or p_cut_2d).area,
            )
        )

        # Build extended slot solids Q~_s in surface coordinates.
        pattern_transform = _pattern_to_surface_transform(printable_scene, footprint, embed_depth_mm)
        logical_z_min, logical_z_max = _pattern_z_bounds_mm(printable_scene)
        has_coating = "Coating" in printable_scene.geometry
        coating_h = float(layer_heights[-1]) if (has_coating and layer_heights) else 0.0

        extended_slots: list[tuple[str, Any, trimesh.Trimesh]] = []
        for name, mesh in printable_scene.geometry.items():
            if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
                continue
            slot_mesh = mesh if _take_pattern_ownership else mesh.copy()
            verts = np.asarray(slot_mesh.vertices, dtype=np.float64).copy()
            top_mask = verts[:, 2] >= logical_z_max - 1e-6
            if np.any(top_mask):
                verts[top_mask, 2] = logical_z_max + delta_out
            slot_mesh.vertices = verts
            slot_mesh.apply_transform(pattern_transform)
            slot_solid = _trimesh_to_manifold(m3d, slot_mesh)
            extended_slots.append((str(name), slot_solid, slot_mesh))

        if not extended_slots:
            raise ModelSurfaceError("Overlay pattern scene contains no printable color meshes.")

        # Local slab + 2-step exact back-skin erosion with wafer auto-stepdown.
        skin_target = default_back_skin_mm if decal.back_skin_mm is None else float(decal.back_skin_mm)
        skin_schedule = [skin_target] + [s for s in BACK_SKIN_STEPDOWN_SCHEDULE_MM if s < skin_target - 1e-6]
        if 0.0 not in skin_schedule:
            skin_schedule.append(0.0)
        max_skin = max(skin_schedule)

        w_bot_cut = -embed_depth_mm
        w_bot_deep = min(0.0, w_min_sel) - (embed_depth_mm + max_skin + 0.05)
        p_cut = _extrude_surface_prism(m3d, p_cut_2d, footprint, w_bot=w_bot_cut, w_top=delta_out)
        p_cut_deep = _extrude_surface_prism(m3d, p_cut_2d, footprint, w_bot=w_bot_deep, w_top=delta_out)

        s_slab = p_cut_deep ^ m_current
        if s_slab.status() != m3d.Error.NoError or s_slab.is_empty():
            raise ModelSurfaceError(
                f"{MODEL_SURFACE_INSUFFICIENT_THICKNESS}: no solid volume under selected footprint."
            )

        min_printable_thickness = layer_h
        if has_coating and len(extended_slots) > 1 and coating_h > 0.0:
            min_printable_thickness = coating_h + layer_h

        chosen_env = None
        chosen_skin = skin_schedule[-1]
        for cand_skin in skin_schedule:
            if cand_skin > 1e-6:
                half = 0.5 * cand_skin
                s_1 = s_slab ^ s_slab.translate((normal * half).tolist())
                s_2 = s_1 ^ s_1.translate((normal * half).tolist())
            else:
                s_2 = s_slab
            e_0 = p_cut ^ s_2
            if e_0.status() != m3d.Error.NoError or e_0.is_empty():
                continue
            e_cand = _filter_surface_connected_components(
                m3d, e_0, origin=origin, normal=normal, w_min_sel=w_min_sel,
            )
            if e_cand is None or e_cand.is_empty():
                continue

            # Ensure enough area has at least 1 printable color layer (+ coating if present).
            probe_shift = max(0.01, min_printable_thickness - 1e-3)
            e_printable = e_cand ^ e_cand.translate((normal * probe_shift).tolist())
            if e_printable.is_empty():
                if cand_skin > 0.0:
                    continue
                # Even with 0 back-skin, if not even 1 single print layer fits anywhere:
                e_single = e_cand ^ e_cand.translate((normal * max(0.01, layer_h - 1e-3)).tolist())
                if e_single.is_empty():
                    raise ModelSurfaceError(
                        f"{MODEL_SURFACE_INSUFFICIENT_THICKNESS}: "
                        f"model thickness is below 1 print layer ({layer_h:.3f} mm)."
                    )
                chosen_env = e_cand
                chosen_skin = cand_skin
                break

            cov_area = _projected_upward_area(e_printable, normal)
            if cov_area / mapped_area >= _THIN_WAFER_COVERAGE_THRESHOLD or cand_skin == 0.0:
                chosen_env = e_cand
                chosen_skin = cand_skin
                break

        if chosen_env is None or chosen_env.is_empty():
            raise ModelSurfaceError(
                f"{MODEL_SURFACE_INSUFFICIENT_THICKNESS}: "
                "model thickness is below 1 print layer."
            )

        # Exact complementary partition: A_s = Q~_s ^ E, E_used = union(A_s), R = M \ E_used^+
        non_empty_a: list[Any] = []
        for slot_name, slot_solid, slot_mesh in extended_slots:
            clipped = slot_solid ^ chosen_env
            if clipped.status() != m3d.Error.NoError or clipped.is_empty():
                continue
            clipped = _prune_micro_dust(m3d, clipped)
            if clipped is None or clipped.is_empty() or float(clipped.volume()) <= _MIN_SOLID_VOLUME_MM3:
                continue
            non_empty_a.append(clipped)
            slot_manifolds.setdefault(slot_name, []).append(clipped)
            if slot_name not in slot_colors:
                slot_colors[slot_name] = _extract_preview_color(slot_mesh)
                meta = dict(slot_mesh.metadata or {})
                meta["name"] = slot_name
                slot_metadata[slot_name] = meta

        if not non_empty_a:
            raise ModelSurfaceError(
                f"{MODEL_SURFACE_INSUFFICIENT_THICKNESS}: "
                "all color layers were clipped away by local geometry."
            )

        e_used = (
            non_empty_a[0]
            if len(non_empty_a) == 1
            else compose_manifolds(m3d, non_empty_a)
        )
        e_used_plus = e_used + e_used.translate((normal * _BASE_SUBTRACT_EPS_MM).tolist())
        m_next = m_current - e_used_plus
        if m_next.status() != m3d.Error.NoError:
            raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
        if not m_next.is_empty():
            pruned = _prune_micro_dust(m3d, m_next)
            m_next = pruned if pruned is not None else m3d.Manifold()
        m_current = m_next

        # Telemetry for EmbeddingReport
        req_layers = len(layer_heights) if layer_heights else max(1, round(embed_depth_mm / layer_h))
        requested_layers_max = max(requested_layers_max, req_layers)
        env_area = max(1e-9, _projected_upward_area(chosen_env, normal))
        e_full_depth = chosen_env ^ chosen_env.translate(
            (normal * max(0.01, embed_depth_mm - 1e-3)).tolist()
        )
        full_area = 0.0 if e_full_depth.is_empty() else _projected_upward_area(e_full_depth, normal)
        csg_trim_ratio = max(0.0, min(1.0, 1.0 - full_area / env_area))
        if profile.valid_sample_count > 0:
            depth_mins.append(profile.depth_min_mm)
            depth_p10s.append(profile.depth_p10_mm)
            depth_medians.append(profile.depth_median_mm)
            usable_min = max(0.0, profile.depth_min_mm - chosen_skin)
            usable_max = min(embed_depth_mm, max(0.0, profile.bulk_thickness_mm - chosen_skin))
            eff_min = max(0, min(req_layers, int(math.floor((usable_min + 1e-4) / layer_h))))
            eff_max = max(1, min(req_layers, int(math.floor((usable_max + 1e-4) / layer_h))))
            eff_layers_min = eff_min if eff_layers_min is None else min(eff_layers_min, eff_min)
            eff_layers_max = max(eff_layers_max, eff_max)
            trimmed_ratios.append(max(profile.thin_area_ratio, csg_trim_ratio))
        else:
            eff_layers_min = req_layers if eff_layers_min is None else min(eff_layers_min, req_layers)
            eff_layers_max = max(eff_layers_max, req_layers)
            trimmed_ratios.append(csg_trim_ratio)
        used_skins.append(chosen_skin)
        if chosen_skin < skin_target - 1e-6:
            adaptations.append(f"thin_wafer_back_skin_mm={chosen_skin:.2f}")

    # Assemble final trimesh.Scene
    result_scene = trimesh.Scene()
    slot_names: list[str] = []
    preview_colors: dict[str, tuple[int, int, int]] = {}

    if not m_current.is_empty() and float(m_current.volume()) > _MIN_SOLID_VOLUME_MM3:
        base_out = _manifold_to_trimesh(m_current)
        base_out.metadata.update(base_mesh.metadata or {})
        base_out.metadata["name"] = base_slot_name
        _apply_face_color(base_out, base_color)
        result_scene.add_geometry(base_out, node_name=base_slot_name, geom_name=base_slot_name)
        slot_names.append(base_slot_name)
        preview_colors[base_slot_name] = base_color

    for slot_name, parts in slot_manifolds.items():
        combined = parts[0] if len(parts) == 1 else compose_manifolds(m3d, parts)
        slot_mesh = _manifold_to_trimesh(combined)
        slot_mesh.metadata.update(slot_metadata.get(slot_name, {}))
        slot_mesh.metadata["name"] = slot_name
        _apply_face_color(slot_mesh, slot_colors[slot_name])
        result_scene.add_geometry(slot_mesh, node_name=slot_name, geom_name=slot_name)
        slot_names.append(slot_name)
        preview_colors[slot_name] = slot_colors[slot_name]

    if display_layer_heights_mm:
        result_scene.metadata[MODEL_SURFACE_DISPLAY_LAYER_HEIGHTS_KEY] = display_layer_heights_mm
        result_scene.metadata[MODEL_SURFACE_DISPLAY_Z_BOUNDS_KEY] = display_z_bounds_mm

    report = EmbeddingReport(
        requested_layers=requested_layers_max,
        effective_layers_min=0 if eff_layers_min is None else eff_layers_min,
        effective_layers_max=eff_layers_max,
        trimmed_area_ratio=max(trimmed_ratios) if trimmed_ratios else 0.0,
        coating_adjusted=False,
        back_skin_mm=min(used_skins) if used_skins else default_back_skin_mm,
        auto_flipped_up=False,
        depth_min_mm=min(depth_mins) if depth_mins else 0.0,
        depth_p10_mm=min(depth_p10s) if depth_p10s else 0.0,
        depth_median_mm=float(np.median(depth_medians)) if depth_medians else 0.0,
        adaptations=adaptations,
    )
    return PartitionedOverlaySolids(result_scene, slot_names, preview_colors, report)


def cut_exact_surface_pocket(
    base_mesh: trimesh.Trimesh,
    footprint: SurfaceFootprint,
    polygon: BaseGeometry,
    *,
    pocket_depth_mm: float,
) -> trimesh.Trimesh:
    """Cut an exact pocket of depth ``pocket_depth_mm`` without a 0.02 mm bottom void."""

    if pocket_depth_mm <= 0.0:
        raise ModelSurfaceError("Pocket depth must be positive.")
    import manifold3d as m3d

    prepared = prepare_model_surface_mesh_for_boolean(base_mesh, _take_ownership=True)
    base_solid = _trimesh_to_manifold(m3d, prepared)
    cutter = _extrude_surface_prism(
        m3d, polygon, footprint, w_bot=-float(pocket_depth_mm), w_top=_OUTWARD_VIEWING_EPS_MM,
    )
    result = base_solid - cutter
    if result.status() != m3d.Error.NoError or result.is_empty():
        raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
    mesh = _manifold_to_trimesh(result)
    mesh.metadata.update(base_mesh.metadata or {})
    return mesh


def _footprint_polygonal_geometry(footprint: SurfaceFootprint) -> BaseGeometry | None:
    if not footprint.outer or len(footprint.outer) < 3:
        return None
    poly = sg.Polygon(footprint.outer, holes=list(footprint.holes))
    return valid_polygonal_area(poly)


def _selected_w_bounds(
    vw: np.ndarray,
    faces: np.ndarray,
    face_indices: tuple[int, ...],
) -> tuple[float, float]:
    if not face_indices:
        return 0.0, 0.0
    valid = [int(i) for i in face_indices if 0 <= int(i) < len(faces)]
    if not valid:
        return 0.0, 0.0
    sel_w = vw[faces[valid]]
    return float(np.min(sel_w)), float(np.max(sel_w))


def _build_topology_aware_surface_2d(
    vertices: np.ndarray,
    faces: np.ndarray,
    footprint: SurfaceFootprint,
    surface_2d: BaseGeometry,
) -> BaseGeometry:
    if not footprint.face_indices:
        return surface_2d
    valid_indices = [int(i) for i in footprint.face_indices if 0 <= int(i) < len(faces)]
    if not valid_indices:
        return surface_2d

    selected_set = set(valid_indices)
    selected_edges: set[tuple[int, int]] = set()
    for f_idx in valid_indices:
        a, b, c = (int(faces[f_idx, 0]), int(faces[f_idx, 1]), int(faces[f_idx, 2]))
        if a == b or b == c or c == a:
            continue
        selected_edges.add((a, b))
        selected_edges.add((b, c))
        selected_edges.add((c, a))

    boundary_edges = [(u, v) for (u, v) in selected_edges if (v, u) not in selected_edges]
    if not boundary_edges:
        return surface_2d

    boundary_verts = np.asarray(sorted({v for e in boundary_edges for v in e}), dtype=np.int64)
    in_b = np.isin(faces, boundary_verts)
    adj_candidates = np.flatnonzero(np.sum(in_b, axis=1) >= 2)
    opp_map: dict[tuple[int, int], int] = {}
    for f_idx in adj_candidates:
        if int(f_idx) in selected_set:
            continue
        a, b, c = (int(faces[f_idx, 0]), int(faces[f_idx, 1]), int(faces[f_idx, 2]))
        opp_map[(a, b)] = c
        opp_map[(b, c)] = a
        opp_map[(c, a)] = b

    origin = np.asarray(footprint.frame.origin, dtype=np.float64)
    u_axis = np.asarray(footprint.frame.u_axis, dtype=np.float64)
    v_axis = np.asarray(footprint.frame.v_axis, dtype=np.float64)
    normal = np.asarray(footprint.frame.normal, dtype=np.float64)

    concave_lines: list[sg.LineString] = []
    for u, v in boundary_edges:
        opp = opp_map.get((v, u))
        if opp is None:
            continue
        edge_mid = 0.5 * (vertices[u] + vertices[v])
        h_opp = float(np.dot(vertices[opp] - edge_mid, normal))
        if h_opp > _CONCAVE_DIHEDRAL_TOL_MM:
            du = vertices[u] - origin
            dv = vertices[v] - origin
            p_u = (float(np.dot(du, u_axis)), float(np.dot(du, v_axis)))
            p_v = (float(np.dot(dv, u_axis)), float(np.dot(dv, v_axis)))
            if (p_u[0] - p_v[0]) ** 2 + (p_u[1] - p_v[1]) ** 2 > 1e-12:
                concave_lines.append(sg.LineString([p_u, p_v]))

    expanded = surface_2d.buffer(_LATERAL_CONVEX_EPS_MM, join_style=2, mitre_limit=3.0)
    if concave_lines:
        guard = unary_union([
            line.buffer(_LATERAL_CONVEX_EPS_MM + 0.01, cap_style=2, join_style=2)
            for line in concave_lines
        ])
        clipped = valid_polygonal_area(expanded.difference(guard.difference(surface_2d)))
        if clipped is not None and not clipped.is_empty:
            return clipped
    return valid_polygonal_area(expanded) or surface_2d


def _map_printable_to_surface(
    prepared: Any,
    footprint: SurfaceFootprint,
) -> BaseGeometry:
    from core.model_surface.assembly import _coerce_polygonal_geometry, _pattern_xy_bounds_mm

    lmin_x, lmin_y, lmax_x, lmax_y = _pattern_xy_bounds_mm(prepared.scene)
    scale_x = float(footprint.bounds_width_mm) / (lmax_x - lmin_x)
    scale_y = float(footprint.bounds_height_mm) / (lmax_y - lmin_y)
    min_x, min_y = footprint.bounds_min
    printable = _coerce_polygonal_geometry(
        prepared.printable_footprint,
        empty_error="Overlay pattern printable footprint is empty.",
    )
    mapped = sa.affine_transform(
        printable,
        (
            scale_x, 0.0, 0.0, scale_y,
            float(min_x) - scale_x * lmin_x,
            float(min_y) - scale_y * lmin_y,
        ),
    )
    return _coerce_polygonal_geometry(
        mapped, empty_error="Overlay pattern printable footprint is empty.",
    )


def _extrude_surface_prism(
    m3d: Any,
    polygon: BaseGeometry,
    footprint: SurfaceFootprint,
    *,
    w_bot: float,
    w_top: float,
) -> Any:
    from core.manifold_compat import cross_section_even_odd
    from core.model_surface.assembly import _footprint_prism_to_surface_transform

    height = float(w_top) - float(w_bot)
    if not np.isfinite(height) or height <= 0.0:
        raise ModelSurfaceError("Prism height must be positive.")

    contours: list[np.ndarray] = []
    for comp in polygon_components(polygon):
        for ring in (comp.exterior, *comp.interiors):
            coords = np.asarray(ring.coords, dtype=np.float64)
            if coords.ndim == 2 and coords.shape[0] >= 4:
                pts = coords[:-1, :2]
                if len(pts) >= 3 and np.all(np.isfinite(pts)):
                    contours.append(pts)
    if not contours:
        raise ModelSurfaceError("Selected surface footprint is empty.")

    try:
        solid = cross_section_even_odd(m3d, contours).extrude(height)
        if solid.status() != m3d.Error.NoError or solid.is_empty():
            raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
        xform = _footprint_prism_to_surface_transform(footprint, z_offset_mm=float(w_bot))
        return solid.transform(xform[:3, :])
    except ModelSurfaceError:
        raise
    except MODEL_SURFACE_FATAL_ERRORS:
        raise
    except Exception as exc:
        raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED) from exc


def _filter_surface_connected_components(
    m3d: Any,
    solid: Any,
    *,
    origin: np.ndarray,
    normal: np.ndarray,
    w_min_sel: float,
) -> Any | None:
    if solid.is_empty():
        return None
    raw_parts = [comp for comp in solid.decompose() if not comp.is_empty()]
    if not raw_parts:
        return None
    vols = [float(comp.volume()) for comp in raw_parts]
    has_cavity = any(vol < -_MIN_SOLID_VOLUME_MM3 for vol in vols)
    positive_parts = [comp for comp, vol in zip(raw_parts, vols) if vol > _MIN_SOLID_VOLUME_MM3]
    kept = []
    dropped_positive = []
    for comp in positive_parts:
        mesh_data = comp.to_mesh64()
        verts = np.asarray(mesh_data.vert_properties)[:, :3]
        if len(verts) == 0:
            continue
        w_max_comp = float(np.max((verts - origin) @ normal))
        if w_max_comp >= w_min_sel - 1e-3:
            kept.append(comp)
        else:
            dropped_positive.append(comp)
    if not kept:
        return None
    if has_cavity:
        dust = [comp for comp, vol in zip(raw_parts, vols) if 0.0 < vol <= _MIN_SOLID_VOLUME_MM3]
        to_subtract = dropped_positive + dust
        cleaned = solid
        if to_subtract:
            sub_union = to_subtract[0] if len(to_subtract) == 1 else compose_manifolds(m3d, to_subtract)
            candidate = solid - sub_union
            if candidate.status() == m3d.Error.NoError:
                cleaned = candidate
        return None if cleaned.is_empty() or float(cleaned.volume()) <= _MIN_SOLID_VOLUME_MM3 else cleaned
    return kept[0] if len(kept) == 1 else compose_manifolds(m3d, kept)


def _prune_micro_dust(m3d: Any, solid: Any) -> Any | None:
    if solid.is_empty():
        return None
    raw_parts = [comp for comp in solid.decompose() if not comp.is_empty()]
    if not raw_parts:
        return None
    vols = [float(comp.volume()) for comp in raw_parts]
    has_cavity = any(vol < -_MIN_SOLID_VOLUME_MM3 for vol in vols)
    if has_cavity:
        dust = [comp for comp, vol in zip(raw_parts, vols) if 0.0 < vol <= _MIN_SOLID_VOLUME_MM3]
        cleaned = solid
        if dust:
            dust_union = dust[0] if len(dust) == 1 else compose_manifolds(m3d, dust)
            candidate = solid - dust_union
            if candidate.status() == m3d.Error.NoError:
                cleaned = candidate
        return None if cleaned.is_empty() or float(cleaned.volume()) <= _MIN_SOLID_VOLUME_MM3 else cleaned
    parts = [comp for comp, vol in zip(raw_parts, vols) if vol > _MIN_SOLID_VOLUME_MM3]
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else compose_manifolds(m3d, parts)


def _projected_upward_area(solid: Any, normal: np.ndarray) -> float:
    mesh_data = solid.to_mesh64()
    verts = np.asarray(mesh_data.vert_properties, dtype=np.float64)[:, :3]
    faces = np.asarray(mesh_data.tri_verts, dtype=np.int64)
    if len(faces) == 0:
        return 0.0
    tris = verts[faces]
    cross = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    proj = 0.5 * (cross @ normal)
    return float(np.sum(proj[proj > 0.0]))


def _trimesh_to_manifold(m3d: Any, mesh: trimesh.Trimesh) -> Any:
    try:
        solid = remove_degenerate_triangles(
            m3d.Manifold(
                m3d.Mesh64(
                    np.asarray(mesh.vertices, dtype=np.float64),
                    np.asarray(mesh.faces, dtype=np.uint64),
                )
            )
        )
        if solid.status() != m3d.Error.NoError or solid.is_empty():
            raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED)
        return solid
    except ModelSurfaceError:
        raise
    except MODEL_SURFACE_FATAL_ERRORS:
        raise
    except Exception as exc:
        raise ModelSurfaceError(MODEL_SURFACE_BOOLEAN_FAILED) from exc


def _manifold_to_trimesh(solid: Any) -> trimesh.Trimesh:
    data = solid.to_mesh64()
    return trimesh.Trimesh(
        vertices=np.asarray(data.vert_properties)[:, :3].copy(),
        faces=np.asarray(data.tri_verts).copy(),
        process=False,
    )
