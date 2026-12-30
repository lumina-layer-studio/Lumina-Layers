"""
S08 — Auxiliary mesh generation (backing, cloisonne wire, free color, loop, coating, outline).
S08 — 附加网格生成（底板、掐丝、自由颜色、挂件环、涂层、描边）。

从 converter.py 搬入的附加网格逻辑：
- 独立底板网格（separate_backing）
- 掐丝珐琅线网格（cloisonne wire）
- 自由颜色网格（free color）
- 挂件环网格（keychain loop）
- 涂层网格（coating）
- 描边网格（outline）
- _generate_outline_mesh / _parse_outline_slot 辅助函数
"""

from core.errors import LoopMaterialError
from api.structured_logging import get_logger
import os
import time

from typing import Any

import cv2
import numpy as np
import trimesh

from config import PrinterConfig
from core.print_layers import resolve_coating_height_mm, resolve_layer_height_mm
from core.geometry_utils import create_keychain_loop
from core.layered_meshing import build_labeled_surface_mesh
from core.outline_geometry import dilate_raster_outline as _dilate_mask_with_outline_padding
from core.outline_geometry import outline_pixels, outline_widths
from core.raster_frame import RasterFrame, prepare_raster_frame
from core.outline_backing_policy import plan_frame_layers
from core.mesh_export_parts import (
    copy_mesh_export_part_ranges,
    set_concatenated_mesh_export_part_ranges,
)
from core.pipeline.preview_color_utils import (
    build_material_preview_warning_extra,
    resolve_material_preview,
)

S08_HANDLED_ERRORS = (
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    AttributeError,
    OSError,
    RuntimeError,
    cv2.error,
)

_log = get_logger(__name__)

# ========== Helper Functions ==========


def _parse_outline_slot(slot_str: str, num_materials: int) -> int:
    """Parse outline color slot string to material index.
    解析描边颜色槽位字符串为材料索引。

    Args:
        slot_str (str): e.g. "Slot 1", "Slot 2", etc.
        num_materials (int): Total number of materials.

    Returns:
        int: Material index (0-based), clamped to valid range.
    """
    try:
        idx = int(slot_str.replace("Slot ", "")) - 1
        return max(0, min(idx, num_materials - 1))
    except (ValueError, AttributeError):
        return 0


def _generate_outline_mesh(
    mask_solid: np.ndarray,
    pixel_scale: float,
    outline_width_mm: float,
    outline_thickness_mm: float,
    target_h: int,
    *,
    layer_height_mm: float = PrinterConfig.LAYER_HEIGHT,
    inner_width_mm: float | None = None,
) -> trimesh.Trimesh | None:
    """Build a standalone full-height frame for legacy converter callers."""
    outer = outline_pixels(outline_width_mm, pixel_scale)
    inner = outline_pixels(inner_width_mm, pixel_scale) if inner_width_mm is not None else outer
    envelope, pad = _dilate_mask_with_outline_padding(mask_solid, outer, inner)
    count = max(1, round(outline_thickness_mm / layer_height_mm))
    ring = envelope & ~np.pad(mask_solid, pad)
    frame = RasterFrame(mask_solid, ring, pad, plan_frame_layers(count, [], through=True))
    return frame.mesh("outline", np.diag([pixel_scale, pixel_scale, layer_height_mm, 1.]))


def _generate_face_up_coating_mesh(
    full_matrix: np.ndarray,
    z_edges: np.ndarray | None,
    mask_solid: np.ndarray,
    total_layers: int,
    pixel_scale: float,
    *,
    layer_height_mm: float,
    coating_height_mm: float,
    frame: RasterFrame | None,
) -> trimesh.Trimesh | None:
    """Cover the highest occupied layer of each column with one coating thickness."""
    roof = np.zeros(mask_solid.shape, dtype=np.int32)
    layer_tops = range(1, len(full_matrix) + 1) if z_edges is None else z_edges[1:]
    for top, plane in zip(layer_tops, full_matrix, strict=True):
        np.copyto(roof, top, where=plane != -1)

    pad = 0
    roof[~mask_solid] = 0
    if frame is not None:
        pad = frame.pad
        roof = np.pad(roof, pad)
        if frame.tops is not None:
            roof[frame.ring] = frame.tops[frame.ring]
        else:
            roof[frame.ring] = frame.bands[-1].stop if frame.bands else 0

    roof_mm = np.round(roof * layer_height_mm, 12)
    coat_end_mm = np.round(roof_mm + coating_height_mm, 12)
    coat_end_mm[roof == 0] = 0
    roof_tops = np.unique(roof_mm)
    roof_tops = roof_tops[roof_tops > 0]
    if len(roof_tops) == 0:
        return None
    # Widely separated relief faces share a compact schedule. Empty spans
    # take one plane rather than allocating a mask for every physical layer.
    transitions = np.union1d(roof_tops, np.round(roof_tops + coating_height_mm, 12))
    coating = np.empty((len(transitions) - 1, *roof.shape), dtype=bool)
    for bottom_mm, plane in zip(transitions[:-1], coating, strict=True):
        np.logical_and(roof_mm <= bottom_mm, bottom_mm < coat_end_mm, out=plane)
    mesh = build_labeled_surface_mesh(
        coating,
        material_id=True,
        height_px=roof.shape[0],
    )
    if mesh is not None:
        # The mesher builds walls in interval-index space, with integer or
        # half-integer vertices. Map those vertices to the physical schedule.
        mesh.vertices[:, 2] = np.interp(mesh.vertices[:, 2], np.arange(len(transitions)), transitions)
        transform = np.diag([pixel_scale, pixel_scale, 1.0, 1.0])
        transform[:2, 3] = (-pad * pixel_scale, -pad * pixel_scale)
        mesh.apply_transform(transform)
    return mesh


def _coerce_preview_rgba(color) -> list[int]:
    if isinstance(color, (list, tuple, np.ndarray)) and len(color) >= 3:
        try:
            alpha = int(color[3]) if len(color) >= 4 else 255
            return [int(color[0]), int(color[1]), int(color[2]), alpha]
        except (TypeError, ValueError):
            pass
    return [255, 255, 255, 255]


def _resolve_material_archive_base_aux_style(ctx: dict, preview_colors: dict) -> tuple[list[int], str | None]:
    if str(ctx.get("material_source") or "lut") != "material_archive":
        return _coerce_preview_rgba(preview_colors.get(0) or preview_colors.get("0")), None

    try:
        base_idx = int(ctx.get("material_base_channel_idx", 0))
    except (TypeError, ValueError):
        base_idx = 0

    color = preview_colors.get(base_idx)
    if color is None:
        color = preview_colors.get(str(base_idx))
    slot_names = ctx.get("slot_names") or []
    material_name = str(slot_names[base_idx]) if 0 <= base_idx < len(slot_names) else None
    return _coerce_preview_rgba(color), material_name


def _resolve_loop_material_style(
    ctx: dict,
    loop_info: dict,
) -> tuple[list[int], str]:
    """Resolve the loop style while preserving S05 material identity.
    解析挂环样式，同时保留 S05 已确定的材料身份。

    Args:
        ctx: Pipeline context containing authoritative palette metadata.
            包含权威调色板元数据的管线上下文。
        loop_info: Loop metadata produced by S05 or a legacy direct caller.
            由 S05 或旧式直接调用方生成的挂环元数据。

    Returns:
        tuple[list[int], str]: Resolved RGBA and authoritative material name.
            解析后的 RGBA 与权威材料名。

    Raises:
        ValueError: If material identity or preview color cannot be resolved.
            材料身份或预览颜色无法解析时抛出。
    """

    material_id = loop_info.get("color_id")
    slot_names = ctx.get("slot_names")
    color_conf = ctx.get("color_conf") or {}

    carried_rgba = loop_info.get("color_rgba")
    carried_name = loop_info.get("material_name")
    if carried_rgba is not None and carried_name is not None:
        carried_resolution = resolve_material_preview(
            material_id=material_id,
            slot_names=slot_names,
            preview_colors={material_id: carried_rgba},
            color_conf={},
        )
        if (
            carried_resolution.is_resolved
            and carried_resolution.material_name == str(carried_name)
        ):
            return list(carried_resolution.rgba), carried_resolution.material_name

    preview_colors = ctx.get("preview_colors")
    resolution = resolve_material_preview(
        material_id=material_id,
        slot_names=slot_names,
        preview_colors=preview_colors,
        color_conf=color_conf,
    )
    if not resolution.is_resolved:
        _log.warning(
            "Loop material preview metadata is unresolved",
            extra=build_material_preview_warning_extra(
                resolution,
                slot_names=slot_names,
                preview_colors=preview_colors,
                color_conf=color_conf,
                material_source=ctx.get("material_source", "lut"),
            ),
        )
        raise LoopMaterialError.unresolved(resolution.material_id, resolution.source)

    loop_info["material_name"] = resolution.material_name
    loop_info["color_rgba"] = list(resolution.rgba)
    loop_info["color_source"] = resolution.source
    return list(resolution.rgba), resolution.material_name


def run(ctx: dict) -> dict:
    """Generate auxiliary meshes: backing, wire, free color, loop, coating, outline.
    生成附加网格：底板、掐丝、自由颜色、挂件环、涂层、描边。

    PipelineContext 输入键 / Input keys:
        - scene (trimesh.Scene): 当前 3D 场景
        - valid_slot_names (list[str]): 已有的有效槽位名称
        - full_matrix (np.ndarray): (Z, H, W) signed material label planes.
        - voxel_z_edges (np.ndarray | None): Z+1 logical boundaries belonging
          only to full_matrix, not independent coating or outline volumes.
        - mask_solid (np.ndarray): (H, W) bool 实体掩码
        - matched_rgb (np.ndarray): (H, W, 3) 匹配后的 RGB
        - target_h (int): 图像高度（像素）
        - target_w (int): 图像宽度（像素）
        - pixel_scale (float): mm/px 缩放因子
        - total_layers (int): 总层数
        - preview_colors (dict): 材料预览颜色
        - transform (np.ndarray): 4x4 变换矩阵
        - mesher: 网格生成器实例
        - separate_backing (bool): 是否分离底板
        - enable_cloisonne (bool): 启用掐丝珐琅
        - backing_metadata (dict): 底板元数据
        - enable_coating (bool): 启用涂层
        - coating_height_mm (float): 涂层高度
        - enable_outline (bool): 启用描边
        - outline_width (float): 描边宽度
        - structure_mode (str): 单面或双面结构模式
        - free_color_set (set | None): 自由颜色集合
        - add_loop (bool): 添加挂件环
        - loop_info (dict | None): 挂件环信息

    PipelineContext 输出键 / Output keys:
        - scene (trimesh.Scene): 更新后的 3D 场景
        - valid_slot_names (list[str]): 更新后的有效槽位名称
        - loop_added (bool): 挂件环是否成功添加
        - outline_added (bool): 描边是否成功添加
    """
    _t0 = time.perf_counter()

    scene = ctx["scene"]
    valid_slot_names = ctx["valid_slot_names"]
    full_matrix = ctx["full_matrix"]
    volume_kwargs = (
        {"z_edges": ctx["voxel_z_edges"]} if ctx.get("voxel_z_edges") is not None else {}
    )
    mask_solid = ctx["mask_solid"]
    matched_rgb = ctx["matched_rgb"]
    target_h = ctx["target_h"]
    target_w = ctx.get("target_w", mask_solid.shape[1])
    pixel_scale = ctx["pixel_scale"]
    layer_height_mm = resolve_layer_height_mm(ctx)
    total_layers = ctx["total_layers"]
    preview_colors = ctx["preview_colors"]
    transform = ctx["transform"]
    mesher = ctx["mesher"]
    separate_backing = ctx.get("separate_backing", False)
    separate_backing_color_id = ctx.get(
        "separate_backing_color_id",
        ctx.get("backing_color_id", 0),
    )
    enable_cloisonne = ctx.get("enable_cloisonne", False)
    backing_metadata = ctx["backing_metadata"]
    enable_coating = ctx.get("enable_coating", False)
    enable_outline = any(outline_widths(ctx))
    structure_mode_text = str(ctx.get("structure_mode", "") or "")
    is_double_sided = "双面" in structure_mode_text or "Double" in structure_mode_text
    free_color_set = ctx.get("free_color_set")
    add_loop = ctx.get("add_loop", False)
    loop_info = ctx.get("loop_info")
    frame = ctx.get("raster_frame")
    if enable_outline and frame is None and "cloisonne_outline_mesh" not in ctx:
        frame = prepare_raster_frame(ctx, getattr(mesher, "boundary_mask", None))
    if frame is not None:
        footprint = frame.body
    else:
        footprint = mask_solid
        if ctx.get("backing_mask") is not None:
            footprint = footprint | ctx["backing_mask"]
        boundary_mask = getattr(mesher, "boundary_mask", None)
        if boundary_mask is None and ctx.get("boundary_geometry") is not None:
            from core.mesh_generators import rasterize_boundary_geometry

            boundary_mask = rasterize_boundary_geometry(ctx["boundary_geometry"], height_px=target_h, width_px=target_w)
        if boundary_mask is not None:
            footprint = footprint & boundary_mask

    loop_added = False
    outline_added = False
    base_aux_color, base_aux_material_name = _resolve_material_archive_base_aux_style(ctx, preview_colors)
    has_explicit_backing_color = (
        "separate_backing_color_id" in ctx
        and ctx.get("separate_backing_color_id") != ctx.get("material_base_channel_idx")
    )
    if separate_backing and (
        str(ctx.get("material_source") or "lut") != "material_archive" or has_explicit_backing_color
    ):
        try:
            separate_backing_color_idx = int(separate_backing_color_id)
        except (TypeError, ValueError):
            separate_backing_color_idx = 0
        separate_backing_color = preview_colors.get(separate_backing_color_idx)
        if separate_backing_color is None:
            separate_backing_color = preview_colors.get(str(separate_backing_color_idx))
        if separate_backing_color is not None:
            base_aux_color = _coerce_preview_rgba(separate_backing_color)
        slot_names = ctx.get("slot_names") or []
        if 0 <= separate_backing_color_idx < len(slot_names):
            base_aux_material_name = str(slot_names[separate_backing_color_idx])

    # Finish both structural parts before mutating the scene or material table.
    backing_mesh = ctx.get("cloisonne_vector_backing_mesh")
    if separate_backing and backing_mesh is None:
        backing_mesh = mesher.generate_backing_mesh(full_matrix, target_h, frame=frame, **volume_kwargs)
        if backing_mesh is not None:
            backing_mesh.apply_transform(transform)
        elif any(np.any((plane == -2) & footprint) for plane in full_matrix):
            raise ValueError("Separated backing is empty after meshing")
    outline_mesh = ctx.get("cloisonne_outline_mesh")
    if frame is not None:
        outline_mesh = frame.mesh("outline", transform)
    for name, mesh in (("Backing", backing_mesh), ("Outline", outline_mesh)):
        if mesh is None:
            continue
        if not len(mesh.faces):
            raise ValueError(f"{name} has no printable faces")
        mesh.visual.face_colors = base_aux_color
        mesh.metadata["name"] = name
        if name == "Backing":
            mesh.metadata["lumina_print_role"] = "backing"
        if base_aux_material_name:
            mesh.metadata["bambu_material_name"] = base_aux_material_name
        preview_colors[name] = base_aux_color
        scene.add_geometry(mesh, node_name=name, geom_name=name)
        valid_slot_names.append(name)
    outline_added = outline_mesh is not None
    if ctx.get("batch_preview") and outline_added:
        for part, mesh in (("outline", outline_mesh), ("backing", backing_mesh)):
            if mesh is None:
                continue
            preview = mesh.copy()
            if ctx.get("bambu_face_orientation", "down") == "down":
                preview.vertices[:, 2] = total_layers * layer_height_mm - preview.vertices[:, 2]
                preview.invert()
            ctx[f"preview_{part}_mesh"] = preview

    if enable_cloisonne and backing_metadata.get("is_cloisonne") and not ctx.get("cloisonne_parts_built"):
        _s08_t_wire = time.perf_counter()
        _log.debug(f"Generating cloisonné wire mesh (mat_id=-3)...")
        try:
            wire_mesh = mesher.generate_mesh(full_matrix, mat_id=-3, height_px=target_h, **volume_kwargs)
            if wire_mesh is not None and len(wire_mesh.vertices) > 0:
                wire_mesh.apply_transform(transform)
                wire_mesh.visual.face_colors = [218, 165, 32, 255]  # Gold colour
                wire_name = "Wire"
                wire_mesh.metadata["name"] = wire_name
                scene.add_geometry(wire_mesh, node_name=wire_name, geom_name=wire_name)
                valid_slot_names.append(wire_name)
                _log.debug(f"Added wire mesh as standalone object ({len(wire_mesh.vertices)} verts)")
            else:
                _log.warning("Wire mesh is empty, skipping")
        except S08_HANDLED_ERRORS as e:
            _log.exception(f"Error generating wire mesh: {e}")
        _log.debug(f"wire: {time.perf_counter() - _s08_t_wire:.3f}s")

    # ========== Free Color Mesh Extraction ==========
    if free_color_set and not ctx.get("cloisonne_parts_built") and not ctx.get("free_colors_in_optical_stack"):
        _s08_t_free = time.perf_counter()
        _free_set = {c.lower() for c in free_color_set if c}
        if _free_set:
            _log.debug(f"Free Color mode: {len(_free_set)} colors marked")
            for hex_c in sorted(_free_set):
                try:
                    # Parse hex to RGB
                    r_fc = int(hex_c[1:3], 16)
                    g_fc = int(hex_c[3:5], 16)
                    b_fc = int(hex_c[5:7], 16)
                    # Build mask for this color in matched_rgb
                    color_mask = (
                        (matched_rgb[:, :, 0] == r_fc)
                        & (matched_rgb[:, :, 1] == g_fc)
                        & (matched_rgb[:, :, 2] == b_fc)
                        & mask_solid
                    )
                    if not np.any(color_mask):
                        _log.debug(f"{hex_c}: no pixels found, skipping")
                        continue
                    # Build a sub-voxel matrix: keep only this color's voxels
                    fc_matrix = np.where(
                        np.broadcast_to(color_mask[np.newaxis, :, :], full_matrix.shape), full_matrix, -1
                    )
                    # Replace all non-air values with a single ID (0) for meshing
                    fc_matrix = np.where(fc_matrix >= 0, 0, -1)
                    fc_mesh = mesher.generate_mesh(fc_matrix, 0, target_h, **volume_kwargs)
                    if fc_mesh and len(fc_mesh.vertices) > 0:
                        fc_mesh.apply_transform(transform)
                        fc_mesh.visual.face_colors = [r_fc, g_fc, b_fc, 255]
                        fc_name = f"Free_{hex_c[1:]}"
                        fc_mesh.metadata["name"] = fc_name
                        scene.add_geometry(fc_mesh, node_name=fc_name, geom_name=fc_name)
                        valid_slot_names.append(fc_name)
                        _log.debug(f"{hex_c} -> standalone object '{fc_name}' ({np.sum(color_mask)} px)")
                    else:
                        _log.debug(f"{hex_c}: mesh empty, skipping")
                except S08_HANDLED_ERRORS as e:
                    _log.exception(f"Error extracting free color {hex_c}: {e}")
        _log.debug(f"free_color: {time.perf_counter() - _s08_t_free:.3f}s")

    # ========== Coating Mesh ==========
    if enable_coating:
        _s08_t_coating = time.perf_counter()
        try:
            coating_height_mm = resolve_coating_height_mm(ctx.get("coating_height_mm"))
            face_orientation = ctx.get("bambu_face_orientation") or ("double" if is_double_sided else "down")
            coat_face_up = face_orientation == "up"
            coating_pad_px = 0
            if ctx.get("cloisonne_parts_built"):
                coating_mesh = ctx["cloisonne_coating_mesh"]
            elif coat_face_up:
                coating_mesh = _generate_face_up_coating_mesh(
                    full_matrix, ctx.get("voxel_z_edges"), footprint, total_layers, pixel_scale,
                    layer_height_mm=layer_height_mm, coating_height_mm=coating_height_mm, frame=frame,
                )
            else:
                coating_mask = footprint
                if frame is not None:
                    coating_pad_px = frame.pad
                    coating_mask = np.pad(footprint, frame.pad) | frame.ring
                coating_mesh = build_labeled_surface_mesh(
                    coating_mask[None], material_id=True, height_px=coating_mask.shape[0],
                )

            if coating_mesh and len(coating_mesh.vertices) > 0:
                if not coat_face_up:
                    coat_transform = np.diag([pixel_scale, pixel_scale, coating_height_mm, 1.0])
                    coat_transform[:3, 3] = (
                        -coating_pad_px * pixel_scale, -coating_pad_px * pixel_scale,
                        -coating_height_mm,
                    )
                    coating_mesh.apply_transform(coat_transform)
                if face_orientation == "double":
                    top_coating_mesh = coating_mesh.copy()
                    copy_mesh_export_part_ranges(
                        coating_mesh,
                        top_coating_mesh,
                    )
                    top_coating_mesh.apply_translation(
                        [
                            0.0,
                            0.0,
                            total_layers * layer_height_mm + coating_height_mm,
                        ]
                    )
                    coating_sources = [coating_mesh, top_coating_mesh]
                    coating_mesh = trimesh.util.concatenate(coating_sources)
                    set_concatenated_mesh_export_part_ranges(
                        coating_mesh,
                        coating_sources,
                    )
                coating_material = ctx["resolved_coating_material"]
                coating_mesh.visual.face_colors = [*coating_material.rgb, 255]
                coating_name = "Coating"
                coating_mesh.metadata["name"] = coating_name
                coating_mesh.metadata["bambu_material_name"] = coating_material.name
                scene.add_geometry(coating_mesh, node_name=coating_name, geom_name=coating_name)
                valid_slot_names.append(coating_name)
                _log.debug("Coating added as standalone %s (%.3f mm)", coating_name, coating_height_mm)
            else:
                raise ValueError("Coating mesh is empty")
        except S08_HANDLED_ERRORS as e:
            raise ValueError(f"Coating generation failed: {e}") from e
        _log.debug(f"coating: {time.perf_counter() - _s08_t_coating:.3f}s")

    # ========== Keychain Loop ==========
    if add_loop and loop_info is not None:
        _s08_t_loop = time.perf_counter()
        loop_color_rgba, loop_material_name = _resolve_loop_material_style(
            ctx,
            loop_info,
        )
        loop_preview_color_added = False
        try:
            z_min, z_max = 0., total_layers * layer_height_mm
            if ctx.get("backing_output") == "separate_project":
                from core.keychain_attachment import model_plate_z_range

                z_min, z_max = model_plate_z_range(scene)
            elif enable_coating and not coat_face_up and (outline_added or ctx.get("cloisonne_parts_built")):
                z_min = -coating_height_mm
            loop_mesh = create_keychain_loop(
                width_mm=loop_info["width_mm"],
                length_mm=loop_info["length_mm"],
                hole_dia_mm=loop_info["hole_dia_mm"],
                thickness_mm=z_max - z_min,
                attach_x_mm=loop_info["attach_x_mm"],
                attach_y_mm=loop_info["attach_y_mm"],
                angle_deg=loop_info.get("angle_deg", 0.0),
            )

            if loop_mesh is None or len(loop_mesh.vertices) == 0:
                raise RuntimeError("Keychain loop geometry is empty")

            if z_min:
                loop_mesh.apply_translation((0., 0., z_min))
            loop_mesh.visual.face_colors = loop_color_rgba
            loop_mesh.metadata["name"] = "Keychain_Loop"
            loop_mesh.metadata["bambu_material_name"] = loop_material_name
            if "Keychain_Loop" not in preview_colors:
                preview_colors["Keychain_Loop"] = list(loop_color_rgba)
                loop_preview_color_added = True
            scene.add_geometry(
                loop_mesh,
                node_name="Keychain_Loop",
                geom_name="Keychain_Loop",
            )
            valid_slot_names.append("Keychain_Loop")
            loop_added = True
            _log.debug("Loop added successfully")
        except S08_HANDLED_ERRORS as exc:
            if loop_preview_color_added:
                preview_colors.pop("Keychain_Loop", None)
            raise ValueError(f"Could not create Keychain_Loop: {exc}") from exc
        _log.debug(f"loop: {time.perf_counter() - _s08_t_loop:.3f}s")

    # Seat the loop against the completed shell, including color layers and
    # any bed-side coating, so the ring never occupies optical volume.
    if loop_added:
        from core.cloisonne_mesh import fit_keychain_loop

        scene.geometry["Keychain_Loop"] = fit_keychain_loop(scene)

    ctx["scene"] = scene
    ctx["valid_slot_names"] = valid_slot_names
    ctx["loop_added"] = loop_added
    ctx["outline_added"] = outline_added

    _elapsed = time.perf_counter() - _t0
    _log.debug(f"aux_meshes done: {_elapsed:.3f}s")
    ctx.setdefault("_hifi_timings", {})["aux_meshes_s"] = _elapsed

    return ctx
