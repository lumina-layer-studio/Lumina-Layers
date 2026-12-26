from __future__ import annotations

from dataclasses import replace
import math
from pathlib import Path
import re

import numpy as np
import shapely
from shapely.geometry.base import BaseGeometry
import trimesh

from config import PrinterConfig
from core.converter import build_image_model_context
from core.export_materials import resolve_coating_material
from core.layered_coordinate_domain import (
    LayeredCoordinateDomain,
    certify_layered_pattern_scene,
    read_layered_coordinate_domain,
)
from core.model_surface.footprint import polygon_components
from core.print_layers import (
    resolve_coating_height_mm,
    resolve_surface_display_layer_height_mm,
)
from core.vector_layer_geometry import (
    resolve_vector_writer_grid_mm,
)
from core.model_surface.assembly import (
    MODEL_SURFACE_DISPLAY_LAYER_HEIGHTS_KEY,
    MODEL_SURFACE_DISPLAY_Z_BOUNDS_KEY,
    MODEL_SURFACE_LOGICAL_XY_BOUNDS_KEY,
    MODEL_SURFACE_PROJECT_SLOT_NAMES_KEY,
    OverlaySceneResult,
    PreparedSurfacePattern,
    apply_model_transform_to_overlay_scene,
    build_embedded_overlay_scene,
    orient_overlay_scene_for_print,
)
from core.model_surface.loader import load_model_surface_mesh
from core.model_surface.slot_meshing import (
    build_printable_footprint_from_voxels,
    build_slot_surface_scene_from_voxels,
)
from core.model_surface.solid_clip import (
    BACK_SKIN_STEPDOWN_SCHEDULE_MM,
    DEFAULT_BACK_SKIN_MM,
    profile_surface_thickness,
)
from core.model_surface.types import (
    MODEL_SURFACE_ARTWORK_NO_OVERLAP,
    MODEL_SURFACE_FATAL_ERRORS,
    EmbeddingReport,
    ModelSurfaceError,
    SurfaceFootprint,
)
from core.model_surface.validation import (
    MODEL_SURFACE_INSUFFICIENT_THICKNESS,
    assert_exportable_surface_mesh,
)
from core.pipeline.preview_color_utils import resolve_material_preview


# Shapely materializes one Polygon object per upward cap triangle before its
# union. Independent RSS probes reached 26.811x the retained scene arrays, so
# keep a conservative, stage-specific margin instead of reusing the writer's
# much smaller workspace factor.


def build_surface_overlay_scene(
    *,
    model_path: str,
    artwork_image_path: str,
    lut_path: str,
    converter_params: dict,
    footprint: SurfaceFootprint,
    pocket_depth_mm: float,
    model_transform: dict | None = None,
    preview_output: dict | None = None,
) -> OverlaySceneResult:
    """Build a model-surface overlay scene by reusing the image converter.

    复用图片转换器构建模型覆面装配场景。
    """

    loaded = load_model_surface_mesh(model_path)
    surface_converter_params = dict(converter_params)
    surface_converter_params["structure_mode"] = "Single-sided"

    (
        surface_converter_params,
        pre_requested_layers,
        adapted_back_skin_mm,
        adapted_layer_height_mm,
        coating_adjusted,
        pre_adaptations,
    ) = _adapt_converter_params_for_thickness(
        base_mesh=loaded.mesh,
        footprint=footprint,
        lut_path=lut_path,
        converter_params=surface_converter_params,
        pocket_depth_mm=pocket_depth_mm,
    )

    ctx = build_image_model_context(
        stop_after_step="S08",
        image_path=artwork_image_path,
        lut_path=lut_path,
        **surface_converter_params,
    )
    if ctx.get("error"):
        raise ModelSurfaceError(str(ctx["error"]))
    face_orientation = str(ctx.get("bambu_face_orientation", "down") or "down")
    base_color = (245, 245, 245)
    base_material_name: str | None = None
    project_materials: dict[str, tuple[int, int, int]] = {}
    project_slot_names: tuple[str, ...] = ()
    if ctx.get("material_source") == "material_archive":
        project_slot_names = tuple(ctx["slot_names"])
        backing_index = ctx.get("material_backing_material_index")
        if backing_index is None:
            backing_index = ctx.get("material_base_channel_idx", 0)
        styles = [resolve_material_preview(
            material_id=index,
            slot_names=ctx["slot_names"],
            preview_colors=ctx.get("preview_colors"),
            color_conf=ctx.get("color_conf"),
        ) for index in range(len(ctx["slot_names"]))]
        base_style = styles[int(backing_index)]
        if not base_style.is_resolved:
            raise ModelSurfaceError("Converter did not resolve the surface backing material.")
        loaded.mesh.metadata["bambu_material_name"] = base_style.material_name
        base_material_name = base_style.material_name
        base_color = base_style.rgba[:3]
        project_materials = {
            style.material_name: style.rgba[:3]
            for style in styles if style.is_resolved
        }
    if preview_output is not None:
        from core.pipeline.library_preview import optional_preview, surface_preview

        preview_output["glb"] = optional_preview(
            lambda: surface_preview(ctx, loaded.mesh, footprint, base_color, model_transform)
        )
    pattern_scene = _build_pattern_scene(
        ctx,
        _take_vector_scene_ownership=True,
    )
    if surface_converter_params.get("enable_coating"):
        pattern_scene = _add_surface_coating_pattern(
            pattern_scene,
            ctx,
            surface_converter_params,
        )
    material_types = dict(ctx.get("material_types") or {})
    material_types["surface_base"] = _resolve_surface_base_material_type(
        ctx=ctx,
        material_types=material_types,
        base_material_name=base_material_name,
    )
    # This context is private to the model-surface request. Pattern building
    # has either transferred the native mesh arrays or materialized the voxel
    # pattern, so retaining converter analysis/cache state only inflates peak
    # RSS during the boolean and writer stages.
    ctx.clear()
    if len(pattern_scene.geometry) == 0:
        raise ModelSurfaceError("Converter did not produce an overlay pattern scene.")
    overlay = build_embedded_overlay_scene(
        base_mesh=loaded.mesh,
        pattern_scene=pattern_scene,
        footprint=footprint,
        pocket_depth_mm=pocket_depth_mm,
        base_slot_name="surface_base",
        base_color=base_color,
        back_skin_mm=adapted_back_skin_mm,
        layer_height_mm=adapted_layer_height_mm,
        _take_pattern_ownership=True,
    )
    overlay.scene.metadata["material_types"] = material_types
    if project_slot_names:
        overlay.scene.metadata[MODEL_SURFACE_PROJECT_SLOT_NAMES_KEY] = project_slot_names
        overlay.preview_colors.update(project_materials)
    transformed_overlay = apply_model_transform_to_overlay_scene(
        overlay,
        model_transform,
        _copy_scene=False,
    )
    print_overlay = orient_overlay_scene_for_print(
        transformed_overlay,
        face_orientation,
        footprint=footprint,
        _copy_scene=False,
    )
    for mesh in print_overlay.scene.geometry.values():
        assert_exportable_surface_mesh(mesh)
    if print_overlay.embedding_report is not None:
        merged_adaptations = list(dict.fromkeys([
            *pre_adaptations,
            *print_overlay.embedding_report.adaptations,
        ]))
        final_report = replace(
            print_overlay.embedding_report,
            requested_layers=pre_requested_layers or print_overlay.embedding_report.requested_layers,
            coating_adjusted=coating_adjusted or print_overlay.embedding_report.coating_adjusted,
            adaptations=merged_adaptations,
        )
        print_overlay.scene.metadata["model_surface_embedding_report"] = final_report.to_public_dict()
        print_overlay = OverlaySceneResult(
            scene=print_overlay.scene,
            slot_names=print_overlay.slot_names,
            preview_colors=print_overlay.preview_colors,
            embedding_report=final_report,
        )
    return print_overlay


def _adapt_converter_params_for_thickness(
    *,
    base_mesh: trimesh.Trimesh,
    footprint: SurfaceFootprint,
    lut_path: str,
    converter_params: dict,
    pocket_depth_mm: float,
) -> tuple[dict, int | None, float, float, bool, list[str]]:
    """Profile model thickness before conversion and auto-adapt layer/coating counts."""

    adapted = dict(converter_params)
    if adapted.get("lut_name") == "__material_archive__":
        adapted["material_source"] = "material_archive"
    is_archive = adapted.get("material_source") == "material_archive"
    lut_max_layers: int | None = None
    lut_layer_height: float | None = None
    if not is_archive and (
        adapted.get("color_layers") is None
        or (
            adapted.get("layer_height_mm") is None
            and adapted.get("display_layer_heights_mm") is None
        )
    ):
        lut_max_layers, lut_layer_height = _peek_lut_stack_metadata(lut_path)
    if (
        not is_archive
        and adapted.get("display_layer_heights_mm") is None
        and adapted.get("layer_height_mm") is None
        and lut_layer_height is not None
    ):
        adapted["layer_height_mm"] = lut_layer_height
    layer_height_mm = resolve_surface_display_layer_height_mm(adapted)
    requested_layers = _peek_requested_color_layers(
        adapted,
        lut_path,
        layer_height_mm,
        lut_max_layers=lut_max_layers,
    )
    enable_coating = bool(adapted.get("enable_coating", False))
    coating_h = (
        resolve_coating_height_mm(adapted.get("coating_height_mm"))
        if enable_coating
        else 0.0
    )

    if requested_layers is not None:
        requested_stack_mm = float(requested_layers) * layer_height_mm + coating_h
    else:
        requested_stack_mm = max(float(pocket_depth_mm), layer_height_mm)

    profile = profile_surface_thickness(
        base_mesh,
        footprint,
        requested_depth_mm=requested_stack_mm,
        layer_height_mm=layer_height_mm,
    )
    if profile.valid_sample_count == 0:
        return adapted, requested_layers, DEFAULT_BACK_SKIN_MM, layer_height_mm, False, []

    if profile.bulk_thickness_mm < layer_height_mm - 1e-4:
        raise ModelSurfaceError(
            f"{MODEL_SURFACE_INSUFFICIENT_THICKNESS}: "
            f"model thickness {profile.bulk_thickness_mm:.3f}mm is below "
            f"1 print layer ({layer_height_mm:.3f}mm). Use a thicker model or check units."
        )

    adaptations: list[str] = []
    coating_adjusted = False
    chosen_skin = DEFAULT_BACK_SKIN_MM
    bulk = profile.bulk_thickness_mm

    # Select largest back-skin in (0.16, 0.08, 0.0) that still accommodates
    # the full stack or at least 1 color layer (+ coating if possible).
    for cand_skin in BACK_SKIN_STEPDOWN_SCHEDULE_MM:
        usable = bulk - cand_skin
        if usable >= requested_stack_mm - 1e-4:
            chosen_skin = cand_skin
            break
    else:
        # Globally thinner than requested stack + full back-skin: adapt before converter!
        chosen_skin = None
        for cand_skin in BACK_SKIN_STEPDOWN_SCHEDULE_MM:
            usable = bulk - cand_skin
            if usable >= layer_height_mm + coating_h - 1e-4:
                chosen_skin = cand_skin
                break
        if chosen_skin is None:
            # Drop coating only if even 1 color layer + coating cannot fit at 0.0 back-skin.
            if enable_coating:
                enable_coating = False
                coating_h = 0.0
                coating_adjusted = True
                adapted["enable_coating"] = False
                adaptations.append("coating_disabled_thin_model")
            chosen_skin = 0.0
            for cand_skin in BACK_SKIN_STEPDOWN_SCHEDULE_MM:
                if bulk - cand_skin >= layer_height_mm - 1e-4:
                    chosen_skin = cand_skin
                    break

        usable = max(layer_height_mm, bulk - chosen_skin)
        max_fitting_layers = max(1, int(math.floor((usable - coating_h + 1e-4) / layer_height_mm)))
        if requested_layers is None or max_fitting_layers < requested_layers:
            adapted["color_layers"] = max_fitting_layers
            if adapted.get("material_layer_count") is not None:
                adapted["material_layer_count"] = min(
                    int(adapted["material_layer_count"]), max_fitting_layers,
                )
            if adapted.get("material_max_layer_count") is not None:
                adapted["material_max_layer_count"] = min(
                    int(adapted["material_max_layer_count"]), max_fitting_layers,
                )
            if adapted.get("material_min_layer_count") is not None:
                adapted["material_min_layer_count"] = min(
                    int(adapted["material_min_layer_count"]), max_fitting_layers,
                )
            adaptations.append(
                f"auto_adapted_layers={requested_layers or '?'}->{max_fitting_layers}"
            )

    if chosen_skin < DEFAULT_BACK_SKIN_MM - 1e-6:
        adaptations.append(f"back_skin_mm={chosen_skin:.2f}")

    total_requested = (
        int(requested_layers) + (1 if bool(converter_params.get("enable_coating")) else 0)
        if requested_layers is not None
        else None
    )
    return adapted, total_requested, chosen_skin, layer_height_mm, coating_adjusted, adaptations


def _peek_lut_stack_metadata(lut_path: str) -> tuple[int | None, float | None]:
    lut_file = Path(str(lut_path or ""))
    if not (
        lut_file.is_file()
        and lut_file.suffix.lower() in {".json", ".msgpack", ".npy", ".npz"}
    ):
        return None, None
    try:
        from utils.lut_manager import LUTManager

        _, _, meta = LUTManager.load_lut_with_metadata(str(lut_file))
    except Exception:
        return None, None
    max_layers: int | None = None
    raw_layers = getattr(meta, "max_color_layers", None)
    if raw_layers is not None:
        try:
            if int(raw_layers) > 0:
                max_layers = int(raw_layers)
        except (TypeError, ValueError):
            pass
    layer_height: float | None = None
    raw_height = getattr(meta, "layer_height_mm", None)
    if raw_height is not None:
        try:
            height_val = float(raw_height)
            if math.isfinite(height_val) and height_val > 0.0:
                layer_height = height_val
        except (TypeError, ValueError):
            pass
    return max_layers, layer_height


def _peek_requested_color_layers(
    converter_params: dict,
    lut_path: str,
    layer_height_mm: float,
    *,
    lut_max_layers: int | None = None,
) -> int | None:
    del layer_height_mm
    raw = converter_params.get("color_layers")
    if raw is not None:
        try:
            val = int(raw)
            return val if val > 0 else None
        except (TypeError, ValueError):
            return None
    if (
        converter_params.get("material_source") == "material_archive"
        or converter_params.get("lut_name") == "__material_archive__"
    ):
        for key in ("material_max_layer_count", "material_layer_count"):
            if converter_params.get(key) is not None:
                try:
                    val = int(converter_params[key])
                    return val if val > 0 else None
                except (TypeError, ValueError):
                    pass
        return None
    if lut_max_layers is not None:
        return lut_max_layers
    max_layers, _ = _peek_lut_stack_metadata(lut_path)
    return max_layers


def _resolve_surface_base_material_type(
    *,
    ctx: dict,
    material_types: dict[str, str | None],
    base_material_name: str | None,
) -> str:
    if base_material_name and material_types.get(base_material_name):
        return str(material_types[base_material_name])
    slot_names = list(ctx.get("slot_names") or ())
    backing_idx = ctx.get("backing_color_id")
    if backing_idx is not None and isinstance(backing_idx, int) and backing_idx < 0:
        backing_idx = ctx.get("separate_backing_color_id")
    if isinstance(backing_idx, int) and 0 <= backing_idx < len(slot_names):
        slot_name = str(slot_names[backing_idx])
        if material_types.get(slot_name):
            return str(material_types[slot_name])
        match = re.search(r"(?<![A-Z0-9])(PLA|PETG|ABS|ASA|TPU|PA)(?![A-Z0-9])", slot_name.upper())
        if match:
            return match.group(1)
    if base_material_name:
        match = re.search(r"(?<![A-Z0-9])(PLA|PETG|ABS|ASA|TPU|PA)(?![A-Z0-9])", base_material_name.upper())
        if match:
            return match.group(1)
    non_empty = [
        str(v).strip()
        for k, v in material_types.items()
        if k != "Coating" and isinstance(v, str) and str(v).strip()
    ]
    if len(set(non_empty)) == 1:
        return non_empty[0]
    return "PLA Basic"


def _build_pattern_scene(
    ctx: dict,
    *,
    _take_vector_scene_ownership: bool = False,
) -> PreparedSurfacePattern:
    if ctx.get("is_svg_vector"):
        return _build_vector_pattern_scene(
            ctx,
            _take_scene_ownership=_take_vector_scene_ownership,
        )

    full_matrix = ctx.get("full_matrix")
    slot_names = ctx.get("slot_names")
    preview_colors = ctx.get("preview_colors")
    target_h = ctx.get("target_h")
    pixel_scale = ctx.get("pixel_scale")
    if (
        full_matrix is not None
        and slot_names is not None
        and preview_colors is not None
        and target_h is not None
        and pixel_scale is not None
    ):
        pattern_matrix, layer_heights_mm = _resolve_surface_display_stack(
            ctx,
            np.asarray(full_matrix),
        )
        pattern_scene = build_slot_surface_scene_from_voxels(
            full_matrix=pattern_matrix,
            slot_names=slot_names,
            preview_colors=preview_colors,
            target_h=int(target_h),
            pixel_scale=float(pixel_scale),
            layer_heights_mm=layer_heights_mm,
        )
        domain = LayeredCoordinateDomain.from_canvas_and_layers(
            width_mm=float(pattern_matrix.shape[2]) * float(pixel_scale),
            height_mm=float(target_h) * float(pixel_scale),
            xy_grid_mm=float(pixel_scale),
            layer_heights_mm=layer_heights_mm,
        )
        _certify_surface_pattern_scene(pattern_scene, domain)
        printable_footprint = build_printable_footprint_from_voxels(
            full_matrix=pattern_matrix,
            material_count=len(slot_names),
            target_h=int(target_h),
            pixel_scale=float(pixel_scale),
        )
        return PreparedSurfacePattern(
            scene=pattern_scene,
            printable_footprint=printable_footprint,
        )
    raise ModelSurfaceError("Converter did not produce a display voxel stack.")


def _build_vector_pattern_scene(
    ctx: dict,
    *,
    _take_scene_ownership: bool = False,
) -> PreparedSurfacePattern:
    """Extract native vector color layers for model-surface assembly."""

    if _take_scene_ownership:
        source_scene = ctx.pop("scene", None)
        analysis = ctx.pop("vector_analysis", None)
    else:
        source_scene = ctx.get("scene")
        analysis = ctx.get("vector_analysis")
    if not isinstance(source_scene, trimesh.Scene) or analysis is None:
        raise ModelSurfaceError(
            "Converter did not produce a native vector pattern scene."
        )

    pattern_scene = trimesh.Scene()
    for raw_name in getattr(analysis, "slot_names", ()) or ():
        name = str(raw_name)
        mesh = source_scene.geometry.get(name)
        if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
            continue
        pattern_scene.add_geometry(
            mesh if _take_scene_ownership else mesh.copy(),
            node_name=name,
            geom_name=name,
        )
    if len(pattern_scene.geometry) == 0:
        raise ModelSurfaceError(
            "Converter did not produce native vector color layers."
        )

    try:
        bbox = tuple(float(value) for value in analysis.bbox)
        scale_factor = float(analysis.scale_factor)
        layer_count = int(analysis.num_layers)
        layer_height_mm = float(
            ctx.get("layer_height_mm") or PrinterConfig.LAYER_HEIGHT
        )
    except (TypeError, ValueError) as exc:
        raise ModelSurfaceError(
            "Converter produced invalid native vector pattern metadata."
        ) from exc
    if (
        len(bbox) < 4
        or not np.all(np.isfinite(bbox[:4]))
        or not np.isfinite(scale_factor)
        or scale_factor <= 0.0
        or layer_count <= 0
        or not np.isfinite(layer_height_mm)
        or layer_height_mm <= 0.0
    ):
        raise ModelSurfaceError(
            "Converter produced invalid native vector pattern metadata."
        )

    coordinate_domain = getattr(analysis, "coordinate_domain", None)
    if coordinate_domain is not None and not isinstance(
        coordinate_domain,
        LayeredCoordinateDomain,
    ):
        raise ModelSurfaceError(
            "Converter produced invalid native vector coordinate metadata."
        )
    if coordinate_domain is None:
        try:
            coordinate_domain = read_layered_coordinate_domain(source_scene)
        except ValueError as exc:
            raise ModelSurfaceError(
                "Converter produced invalid native vector coordinate metadata."
            ) from exc
    if coordinate_domain is None:
        logical_width_mm = bbox[2] * scale_factor
        logical_height_mm = bbox[3] * scale_factor
        if logical_width_mm <= 0.0 or logical_height_mm <= 0.0:
            raise ModelSurfaceError(
                "Converter produced an invalid native vector canvas."
            )
        vector_grid_mm = resolve_vector_writer_grid_mm(
            max(abs(logical_width_mm), abs(logical_height_mm)),
        )
        coordinate_domain = LayeredCoordinateDomain.from_canvas_and_layers(
            width_mm=logical_width_mm,
            height_mm=logical_height_mm,
            xy_grid_mm=vector_grid_mm,
            layer_heights_mm=(layer_height_mm,) * layer_count,
        )
    if len(coordinate_domain.layer_heights_mm) != layer_count:
        raise ModelSurfaceError(
            "Converter vector layer schedule does not match its coordinate domain."
        )

    logical_bounds = coordinate_domain.writer_canvas_bounds_mm

    pattern_bounds = np.asarray(pattern_scene.bounds, dtype=np.float64)
    face_orientation = str(
        ctx.get("bambu_face_orientation", "down") or "down"
    ).lower()
    if face_orientation == "down":
        # The native vector engine has already prepared its single-sided
        # scene for direct face-down export. Normalize it back to a face-up
        # local pattern before embedding; the assembled model receives the
        # final rigid face-down rotation as one unit. Vector export now keeps
        # its X/Y placement out of mesh vertices, so both axes live in the
        # negative local quadrant here. Restore the historical model-surface
        # canvas without changing the standalone 3MF writer-domain contract.
        normalize_for_embedding = np.asarray(
            [
                [-1.0, 0.0, 0.0, 0.0],
                [0.0, 1.0, 0.0, logical_bounds[3]],
                [0.0, 0.0, -1.0, pattern_bounds[0, 2] + pattern_bounds[1, 2]],
                [0.0, 0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )
        for geometry in pattern_scene.geometry.values():
            if isinstance(geometry, trimesh.Trimesh):
                geometry.apply_transform(normalize_for_embedding)
        pattern_bounds = np.asarray(pattern_scene.bounds, dtype=np.float64)
    elif face_orientation == "up":
        # Up-facing vector scenes still use the translation-free SVG Y flip.
        # Bring that local negative Y canvas back to the model-surface frame.
        normalize_for_embedding = np.eye(4, dtype=np.float64)
        normalize_for_embedding[1, 3] = logical_bounds[3]
        normalize_for_embedding[2, 3] = -float(pattern_bounds[0, 2])
        for geometry in pattern_scene.geometry.values():
            if isinstance(geometry, trimesh.Trimesh):
                geometry.apply_transform(normalize_for_embedding)
        pattern_bounds = np.asarray(pattern_scene.bounds, dtype=np.float64)
    else:
        raise ModelSurfaceError(
            "Model-surface overlay requires a single display face."
        )

    _certify_surface_pattern_scene(pattern_scene, coordinate_domain)
    printable_footprint = _build_scene_printable_footprint(pattern_scene)
    return PreparedSurfacePattern(
        scene=pattern_scene,
        printable_footprint=printable_footprint,
    )


def _add_surface_coating_pattern(
    pattern: PreparedSurfacePattern,
    ctx: dict,
    converter_params: dict,
) -> PreparedSurfacePattern:
    """Place a flush coating film on the outward side of the local pattern.

    在局部图案朝外一侧铺上齐平透明镀层，使嵌入后镀层贴热床。
    """

    coating_height_mm = resolve_coating_height_mm(
        converter_params.get("coating_height_mm", ctx.get("coating_height_mm"))
    )
    coating_material = ctx.get("resolved_coating_material")
    if coating_material is None:
        coating_material = resolve_coating_material(
            converter_params.get("coating_material"),
            slot_names=tuple(ctx.get("slot_names") or ()),
            preview_colors=ctx.get("preview_colors") or {},
            material_types=ctx.get("material_types") or {},
        )
        ctx["resolved_coating_material"] = coating_material
        ctx["material_types"] = {
            **(ctx.get("material_types") or {}),
            coating_material.name: coating_material.material_type,
        }

    scene = pattern.scene
    color_top_z = float(np.asarray(scene.bounds, dtype=np.float64)[1, 2])
    coating_mesh = _extrude_coating_footprint(
        pattern.printable_footprint,
        coating_height_mm,
    )
    coating_mesh.apply_translation((0.0, 0.0, color_top_z))
    coating_mesh.visual.face_colors = [*coating_material.rgb, 255]
    coating_mesh.metadata["name"] = coating_material.name
    coating_mesh.metadata["bambu_material_name"] = coating_material.name
    scene.add_geometry(
        coating_mesh,
        node_name=coating_material.name,
        geom_name=coating_material.name,
    )

    domain = read_layered_coordinate_domain(scene, require_certified=True)
    if domain is None:
        raise ModelSurfaceError("Overlay pattern coordinate-domain metadata is invalid.")
    canvas_width_mm = (
        domain.canvas_max_units[0] - domain.canvas_min_units[0]
    ) * domain.xy_grid_mm
    canvas_height_mm = (
        domain.canvas_max_units[1] - domain.canvas_min_units[1]
    ) * domain.xy_grid_mm
    coated_domain = LayeredCoordinateDomain.from_canvas_and_layers(
        width_mm=canvas_width_mm,
        height_mm=canvas_height_mm,
        xy_grid_mm=domain.xy_grid_mm,
        layer_heights_mm=(*domain.layer_heights_mm, coating_height_mm),
    )
    _certify_surface_pattern_scene(scene, coated_domain)
    return PreparedSurfacePattern(scene, pattern.printable_footprint)


def _extrude_coating_footprint(
    footprint: BaseGeometry,
    coating_height_mm: float,
) -> trimesh.Trimesh:
    components = polygon_components(footprint)
    if not components:
        raise ModelSurfaceError("Overlay pattern printable footprint is empty.")
    meshes = [
        trimesh.creation.extrude_polygon(component, coating_height_mm)
        for component in components
    ]
    mesh = meshes[0] if len(meshes) == 1 else trimesh.util.concatenate(meshes)
    if mesh is None or len(mesh.faces) == 0:
        raise ModelSurfaceError("Transparent coating mesh is empty.")
    return mesh


def _certify_surface_pattern_scene(
    pattern_scene: trimesh.Scene,
    domain: LayeredCoordinateDomain,
) -> None:
    """Publish compatibility metadata and certify one canonical pattern."""

    if not pattern_scene.geometry:
        raise ModelSurfaceError(MODEL_SURFACE_ARTWORK_NO_OVERLAP)
    pattern_scene.metadata[MODEL_SURFACE_DISPLAY_Z_BOUNDS_KEY] = (
        domain.writer_z_bounds_mm
    )
    pattern_scene.metadata[MODEL_SURFACE_DISPLAY_LAYER_HEIGHTS_KEY] = (
        domain.layer_heights_mm
    )
    pattern_scene.metadata[MODEL_SURFACE_LOGICAL_XY_BOUNDS_KEY] = (
        domain.writer_canvas_bounds_mm
    )
    try:
        certify_layered_pattern_scene(pattern_scene, domain)
    except ValueError as exc:
        raise ModelSurfaceError(str(exc)) from exc


def _build_scene_printable_footprint(
    pattern_scene: trimesh.Scene,
) -> BaseGeometry:
    """Project the final printable vector meshes into an exact XY footprint."""

    slot_footprints = []
    try:
        for mesh in pattern_scene.geometry.values():
            if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
                continue
            triangles = np.asarray(mesh.triangles, dtype=np.float64)
            upward_caps = np.asarray(mesh.face_normals)[:, 2] > 1.0 - 1e-7
            cap_triangles = triangles[upward_caps]
            if len(cap_triangles) == 0:
                continue
            edge_a = cap_triangles[:, 1, :2] - cap_triangles[:, 0, :2]
            edge_b = cap_triangles[:, 2, :2] - cap_triangles[:, 0, :2]
            twice_area = (
                edge_a[:, 0] * edge_b[:, 1]
                - edge_a[:, 1] * edge_b[:, 0]
            )
            cap_triangles = cap_triangles[np.abs(twice_area) > 1e-12]
            if len(cap_triangles) == 0:
                continue
            triangle_polygons = shapely.polygons(cap_triangles[:, :, :2])
            slot_footprint = shapely.union_all(triangle_polygons)
            if not slot_footprint.is_empty:
                slot_footprints.append(slot_footprint)
        footprint = shapely.union_all(slot_footprints)
    except MODEL_SURFACE_FATAL_ERRORS:
        raise
    except Exception as exc:
        raise ModelSurfaceError(
            "Converter produced an invalid native vector footprint."
        ) from exc
    if (
        not slot_footprints
        or footprint.is_empty
        or not np.isfinite(float(footprint.area))
        or footprint.area <= 0.0
    ):
        raise ModelSurfaceError(
            "Converter did not produce a printable native vector footprint."
        )
    return footprint


def _resolve_surface_display_stack(
    ctx: dict,
    full_matrix: np.ndarray,
) -> tuple[np.ndarray, tuple[float, ...]]:
    """Return display voxels with embedded Z order and standard print orientation.

    返回按嵌入方向排列并保持标准打印朝向的纯展示体素。
    """

    if full_matrix.ndim != 3:
        raise ModelSurfaceError("Converter produced an invalid voxel matrix.")

    material_matrix = ctx.get("material_matrix")
    if isinstance(material_matrix, np.ndarray) and material_matrix.ndim == 3:
        display_layer_count = int(material_matrix.shape[2])
    else:
        try:
            display_layer_count = int(ctx.get("color_layers"))
        except (TypeError, ValueError) as exc:
            raise ModelSurfaceError("Converter did not report display layer count.") from exc
    if display_layer_count <= 0 or display_layer_count > full_matrix.shape[0]:
        raise ModelSurfaceError("Converter produced an invalid display layer count.")

    canonical_heights_raw = ctx.get("display_layer_heights_mm")
    if canonical_heights_raw is None:
        uniform_height_raw = ctx.get("layer_height_mm")
        if uniform_height_raw is None:
            uniform_height_raw = PrinterConfig.LAYER_HEIGHT
        try:
            uniform_height_mm = float(uniform_height_raw)
        except (TypeError, ValueError) as exc:
            raise ModelSurfaceError("Converter produced an invalid display layer height.") from exc
        canonical_heights = np.full(
            display_layer_count,
            uniform_height_mm,
            dtype=np.float64,
        )
    else:
        try:
            canonical_heights = np.asarray(
                canonical_heights_raw,
                dtype=np.float64,
            )
        except (TypeError, ValueError) as exc:
            raise ModelSurfaceError("Converter produced invalid display layer heights.") from exc

    if canonical_heights.shape != (display_layer_count,):
        raise ModelSurfaceError("Converter display layer heights do not match its layer count.")
    if not np.all(np.isfinite(canonical_heights)) or np.any(canonical_heights <= 0.0):
        raise ModelSurfaceError("Converter display layer heights must be positive and finite.")

    face_orientation = str(ctx.get("bambu_face_orientation", "down") or "down").lower()
    if ctx.get("voxel_z_edges") is not None:
        from core.layered_z import validate_layer_z_edges

        edges = validate_layer_z_edges(ctx["voxel_z_edges"], full_matrix.shape[0])
        widths = np.diff(edges)
        display_widths = (
            widths[:display_layer_count] if face_orientation == "down" else widths[-display_layer_count:]
        )
        if np.any(display_widths != 1):
            raise ModelSurfaceError("Converter display layers must retain their individual Z intervals.")
    if face_orientation == "down":
        # Reverse only the display stack so its viewing layer faces outward
        # while the pattern is embedded. The final rigid rotation of the
        # assembled model supplies the print-time X mirror.
        display_matrix = np.flip(full_matrix[:display_layer_count], axis=0)
    elif face_orientation == "up":
        display_matrix = full_matrix[-display_layer_count:]
    else:
        raise ModelSurfaceError("Model-surface overlay requires a single display face.")

    return (
        np.ascontiguousarray(display_matrix),
        tuple(float(value) for value in canonical_heights[::-1]),
    )
