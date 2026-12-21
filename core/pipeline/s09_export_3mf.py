"""
S09 — Coordinate transform and 3MF export.
S09 — 坐标变换与 3MF 导出。

从 converter.py 搬入的导出逻辑：
- 单面模式 X 镜像
- BambuStudio 3MF 导出（含嵌入打印设置）
"""

from api.structured_logging import get_logger
import os
import time

import numpy as np

from config import MODELS_DIR, get_printer_profile
from core.errors import CoreError, is_allocation_error
from core.naming import generate_model_filename, model_storage_filename
from core.print_layers import resolve_export_plan
from core.pipeline.workshop_form_assembly import assemble_workshop_form_scene
from utils.slicer_3mf_writer import (
    export_scene_with_slicer_metadata as export_scene_with_bambu_metadata,
)
from core.keychain_attachment import validate_keychain_export

_log = get_logger(__name__)


def _center_scene_on_printer_bed(scene, printer_id: str) -> tuple[float, float]:
    """Center the scene and return the XY translation applied to its meshes."""
    bounds = np.asarray(scene.bounds, dtype=np.float64)
    if bounds.shape != (2, 3) or not np.all(np.isfinite(bounds)):
        return 0.0, 0.0

    min_bounds, max_bounds = bounds
    if np.any(max_bounds[:2] <= min_bounds[:2]):
        return 0.0, 0.0

    profile = get_printer_profile(printer_id)
    current_center = (min_bounds[:2] + max_bounds[:2]) / 2.0
    bed_center = np.array([profile.bed_width / 2.0, profile.bed_depth / 2.0], dtype=np.float64)
    delta_xy = bed_center - current_center
    if np.allclose(delta_xy, 0.0):
        return 0.0, 0.0

    transform = np.eye(4)
    transform[0, 3] = float(delta_xy[0])
    transform[1, 3] = float(delta_xy[1])
    for geom_name in list(scene.geometry.keys()):
        scene.geometry[geom_name].apply_transform(transform)

    _log.debug(
        "Centered export scene on printer bed",
        extra={
            "event": "s09_scene_centered_on_bed",
            "printer_id": profile.id,
            "bed_width_mm": int(profile.bed_width),
            "bed_depth_mm": int(profile.bed_depth),
            "delta_x_mm": round(float(delta_xy[0]), 6),
            "delta_y_mm": round(float(delta_xy[1]), 6),
        },
    )
    return float(delta_xy[0]), float(delta_xy[1])


def run(ctx: dict) -> dict:
    """Apply coordinate transforms and export scene to 3MF file.
    应用坐标变换并导出场景为 3MF 文件。

    PipelineContext 输入键 / Input keys:
        - scene (trimesh.Scene): 包含所有网格的 3D 场景
        - valid_slot_names (list[str]): 有效槽位名称
        - preview_colors (dict): 材料预览颜色
        - color_mode (str): 颜色模式
        - image_path (str): 原始图像路径
        - modeling_mode (ModelingMode): 建模模式
        - target_w (int): 图像宽度（像素）
        - pixel_scale (float): mm/px 缩放因子
        - structure_mode (str): 结构模式（双面/单面）
        - total_layers (int): 总层数
        - bambu_base_height_mm (float): Bambu 底板高度，缺省为 0.0
        - bambu_color_height_mm (float): Bambu 彩色层高度，缺省为 0.0
        - bambu_face_orientation (str): Bambu 朝向，缺省为 "down"
        - enable_base_layer_height_modifier (bool): 是否启用底板粗层高覆盖，缺省为 True
        - enable_wipe_tower_auto_placement (bool): 是否自动调整擦料塔布局，缺省为 True
        - device_profile_id (str | None): 机器适配 V2 生成的切片器维度设备配置 ID
        - export_transform_metadata (dict | None): Optional mutable export-transform result.
          可选的可变导出变换结果容器。

    PipelineContext 输出键 / Output keys:
        - out_path (str): 导出的 3MF 文件路径
    """
    scene = ctx["scene"]
    plan = resolve_export_plan(ctx)
    valid_slot_names = list(ctx["valid_slot_names"])
    slot_names = list(ctx.get("slot_names", valid_slot_names))
    preview_colors = ctx["preview_colors"]
    if ctx.get("workshop_form_plan") is not None:
        _printer_profile = get_printer_profile(ctx.get("printer_id", "bambu-h2d"))
        assemble_workshop_form_scene(
            scene,
            ctx,
            valid_slot_names=slot_names,
            export_slot_names=valid_slot_names,
            preview_colors=preview_colors,
            bed_bounds_mm=(float(_printer_profile.bed_width), float(_printer_profile.bed_depth)),
        )
        ctx["valid_slot_names"] = valid_slot_names
    if ctx.get("add_loop"):
        validate_keychain_export(scene, separate_backing=plan.split_backing)
    color_mode = ctx["color_mode"]
    image_path = ctx["image_path"]
    modeling_mode = ctx["modeling_mode"]
    target_w = ctx["target_w"]
    pixel_scale = ctx["pixel_scale"]

    _bench_enabled = ctx.get("_bench_enabled", True)
    _hifi_timings = ctx.get("_hifi_timings", {})

    # Face-down single-sided exports need an X mirror correction. Face-up
    # modes already print with the visible surface on top, so mirroring them
    # would make slicers display the model backwards.
    x_mirrored = plan.mirror_single_sided
    mirror_span_mm = float(target_w * pixel_scale)
    export_transform_metadata = ctx.get("export_transform_metadata")
    if isinstance(export_transform_metadata, dict):
        export_transform_metadata.update(
            {
                "x_mirrored": x_mirrored,
                "mirror_span_mm": mirror_span_mm,
            }
        )
    if x_mirrored:
        mirror_transform = np.array(
            [
                [-1, 0, 0, mirror_span_mm],
                [0, 1, 0, 0],
                [0, 0, 1, 0],
                [0, 0, 0, 1],
            ]
        )
        for geom_name in list(scene.geometry.keys()):
            scene.geometry[geom_name].apply_transform(mirror_transform)

    bed_offset = (0.0, 0.0)
    if bool(ctx.get("center_on_bed", True)):
        bed_offset = _center_scene_on_printer_bed(scene, ctx.get("printer_id", "bambu-h2d"))
    if ctx.get("cloisonne_parts_built") and ctx.get("cloisonne_fill_mode", "printed") == "printed":
        artwork_to_bed = mirror_transform.copy() if x_mirrored else np.eye(4)
        artwork_to_bed[:2, 3] += bed_offset
        ctx["cloisonne_bed_to_artwork"] = np.linalg.inv(artwork_to_bed)

    _prog = ctx.get("progress")
    if _prog is not None:
        _prog(0.50, "导出 3MF 中... | Exporting 3MF...")

    _log.debug(f"export_3mf start")
    _export_t0 = time.perf_counter() if _bench_enabled else None

    piece_path = ctx.get("export_only_3mf_path")
    out_path = piece_path
    if not out_path:
        base_name = os.path.splitext(os.path.basename(image_path))[0]
        filename = generate_model_filename(base_name, modeling_mode, color_mode)
        out_path = os.path.join(MODELS_DIR, model_storage_filename(filename, ctx.get("managed_download")))

    # Check if scene has any geometry before exporting
    if len(scene.geometry) == 0:
        _log.error(
            "No meshes generated, cannot export 3MF",
            extra={
                "event": "s09_export_3mf_empty_scene",
                "error_type": "EmptySceneError",
                "error_message": "No valid meshes generated",
                "geometry_count": 0,
                "color_mode": str(color_mode),
                "modeling_mode": str(modeling_mode),
                "out_path": str(out_path),
            },
        )
        ctx["error"] = "[ERROR] Mesh generation failed: No valid meshes generated"
        return ctx

    # Geometry-driven values; shared product defaults belong to the writer.
    print_settings = plan.layer_settings()

    try:
        _log.debug(f"Exporting with BambuStudio metadata...")
        _log.debug(
            "Base-layer modifier: enabled=%s base_height_mm=%s color_height_mm=%s face_orientation=%s",
            bool(ctx.get("enable_base_layer_height_modifier", True)),
            float(ctx.get("bambu_base_height_mm", 0.0)),
            float(ctx.get("bambu_color_height_mm", 0.0)),
            str(ctx.get("bambu_face_orientation", "down")),
        )

        # Cover-thumbnail resolution: prefer Lumina's already-generated 2D
        # color-matched preview (matched_rgb + mask_solid) so 3MF covers and
        # Launcher library thumbnails show the real print preview instead of
        # the unconverted raw artwork.
        from utils.bambu_3mf_cover import resolve_export_cover_source

        _cover_source = resolve_export_cover_source(ctx, piece_path=piece_path)
        _cover_is_path = isinstance(_cover_source, (str, os.PathLike))
        _cover_path_str = os.fspath(_cover_source) if _cover_is_path else ""
        _cover_exists = bool(_cover_path_str) and os.path.exists(_cover_path_str)
        try:
            _cover_size = os.path.getsize(_cover_path_str) if _cover_exists else 0
        except OSError:
            _cover_size = -1
        _log.debug(
            "Cover thumbnail source resolved",
            extra={
                "event": "s09_cover_source_resolved",
                "structure_mode": str(ctx.get("structure_mode", "")),
                "face_orientation": str(ctx.get("bambu_face_orientation", "down")),
                "color_mode": str(color_mode),
                "cover_source_kind": "preview_image" if not _cover_is_path and _cover_source is not None else ("path" if _cover_is_path else "none"),
                "cover_source_path_param": str(ctx.get("cover_source_path") or ""),
                "image_path": str(ctx.get("image_path") or ""),
                "resolved_cover_path": _cover_path_str,
                "resolved_cover_exists": bool(_cover_exists),
                "resolved_cover_size_bytes": int(_cover_size),
                "out_path": str(out_path),
            },
        )

        from core.material_lut_synthesis import refresh_material_export_identities_for_export
        from core.pipeline._input_validation_common import is_lumina_materials_metadata_eligible

        _lumina_metadata_eligible = is_lumina_materials_metadata_eligible(
            ctx,
            plan=plan,
            piece_path=piece_path,
        )
        _lumina_metadata_kwargs = {}
        if ctx.get("material_export_identities"):
            if _lumina_metadata_eligible:
                _lumina_metadata_kwargs["material_export_identities"] = (
                    refresh_material_export_identities_for_export(
                        ctx["material_export_identities"],
                        materials_dir=ctx.get("materials_dir"),
                    )
                )
                _lumina_metadata_kwargs["embed_lumina_materials_metadata"] = True
                _lumina_metadata_kwargs["lumina_materials_dir"] = ctx.get("materials_dir")
                _lumina_metadata_kwargs["lumina_materials_live_verify"] = True
            else:
                _lumina_metadata_kwargs["embed_lumina_materials_metadata"] = False

        exported_path = export_scene_with_bambu_metadata(
            scene=scene,
            output_path=out_path,
            slot_names=valid_slot_names,
            preview_colors=preview_colors,
            project_slot_names=slot_names,
            material_types=ctx.get("material_types"),
            backing_output="separate_project" if plan.split_backing else "same_project",
            external_spool_material=ctx.get("external_spool_material"),
            native_filament_profiles=ctx.get("native_filament_profiles"),
            **_lumina_metadata_kwargs,
            settings=print_settings,
            color_mode=color_mode,
            printer_id=ctx.get("printer_id", "bambu-h2d"),
            slicer=ctx.get("slicer", "BambuStudio"),
            nozzle_size=ctx.get("nozzle_size", "0.4"),
            enable_base_layer_height_modifier=plan.backing.layer_modifier,
            enable_wipe_tower_auto_placement=bool(
                ctx.get("enable_wipe_tower_auto_placement", True)
            ),
            enable_relief=plan.relief,
            base_height_mm=plan.base_height_mm,
            color_height_mm=plan.color_height_mm,
            face_orientation=plan.structure.face,
            backing_planes_mm=plan.backing_planes_mm,
            backing_infill_density_percent=plan.backing.requested_density,
            cover_source=_cover_source,
            coating_height_mm=plan.coating_height_mm,
            device_profile_id=ctx.get("device_profile_id") or None,
            custom_3mf_template_id=ctx.get("custom_3mf_template_id") or None,
            build_plate_id=ctx.get("build_plate_id") or None,
            preserve_template_filament_slots=(
                False
                if str(ctx.get("material_source") or "lut") == "material_archive"
                else None
            ),
        )
        if _bench_enabled and _export_t0 is not None:
            _export_elapsed = time.perf_counter() - _export_t0
            _hifi_timings["export_3mf_s"] = _export_elapsed
            ctx["_hifi_timings"] = _hifi_timings
            _log.debug(f"export_3mf done: {_export_elapsed:.3f}s")
        _log.debug(f"3MF exported with embedded settings: {out_path}")
    except CoreError:
        raise
    except (ValueError, TypeError, RuntimeError, OSError) as e:
        if is_allocation_error(e):
            raise MemoryError("Allocation failed during export.") from e
        _log.exception(
            "3MF export failed",
            extra={
                "event": "s09_export_3mf_failed",
                "error_type": type(e).__name__,
                "error_message": str(e),
                "geometry_count": int(len(scene.geometry)),
                "color_mode": str(color_mode),
                "modeling_mode": str(modeling_mode),
                "printer_id": str(ctx.get("printer_id", "bambu-h2d")),
                "slicer": str(ctx.get("slicer", "BambuStudio")),
                "out_path": str(out_path),
            },
        )
        ctx["error"] = f"[ERROR] 3MF export failed: {e}"
        return ctx

    ctx["out_path"] = (
        exported_path if plan.split_backing else out_path
    )

    return ctx
