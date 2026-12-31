"""Whole-plate multi-object 3MF layout export route (/api/convert/generate-plate)."""

from __future__ import annotations

from contextlib import suppress
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException
import numpy as np

from api.dependencies import (
    get_file_registry,
    get_session_store,
    get_worker_pool,
)
from api.errors import to_http_exception
from api.export_device_validation import validate_export_device_selection
from api.file_registry import FileRegistry
from api.preview_cache_artifacts import get_preview_cache_metadata
from api.routers.converter.export_materials import require_material_selection
from api.routers.converter.generate import (
    BATCH_DOWNLOAD_TTL_SECONDS,
    LUT_DATA_UNAVAILABLE_DETAIL,
    SOURCE_IMAGE_UNAVAILABLE_DETAIL,
    _GenerateBody,
    _capture_generation_snapshot,
    _require_preview_cache_for_generate,
    _resolve_recipe_overrides,
    _resolve_session_dynamic_material_settings,
    _validate_native_vector_relief_compatibility,
    _validate_svg_hole_compensation,
    _validate_unique_dynamic_material_selection,
    convert_generate,
)
from api.schemas.converter import (
    ConvertGenerateRequest,
    PlateGenerateRequest,
    PlateObjectPlacement,
    StructureMode,
)
from api.schemas.responses import GenerateResponse
from api.session_store import SessionStore
from api.structured_logging import get_logger
from api.worker_pool import WorkerPoolManager
from config import ModelingMode as CoreModelingMode
from config import TEMP_DIR
from core.errors import CoreValidationError, NativeMaterialSelectionError, WipeTowerLayoutError
from utils.bambu_3mf_writer import read_wipe_tower_placement_warnings
from utils.fatcat_metadata import MetadataTarget, select_metadata_target
from utils.lut_manager import LUTManager
from utils.merged_bambu_3mf_writer import (
    MaterialSlot as WriterMaterialSlot,
    MergedBambu3MFWriter,
    MergedItem,
    MergedWriteError,
    build_centered_layout_transform,
    read_layout_source_bounds_and_slots,
)

log = get_logger(__name__)
router = APIRouter()

_LOCKED_Z_UNSUPPORTED_FEATURE_FLAGS = (
    "enable_relief",
    "enable_cloisonne",
    "enable_fridge_magnet",
    "enable_coating",
    "enable_outline",
    "enable_inner_outline",
    "add_loop",
    "separate_backing",
)

_GENERIC_SLOT_NAME_RE = re.compile(r"^Slot\s+\d+$", re.IGNORECASE)


def _nullable_float_equal(a: float | None, b: float | None) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=1e-6)


def _is_generic_slot_name(name: str) -> bool:
    return bool(_GENERIC_SLOT_NAME_RE.match(name.strip()))


def _remove_temp_path(path: str | None) -> None:
    if not path:
        return
    with suppress(OSError):
        if os.path.exists(path):
            os.unlink(path)


def _validate_plate_placement_bounds(
    *,
    item: PlateObjectPlacement,
    plate_width_mm: float,
    plate_depth_mm: float,
    tolerance_mm: float = 1e-4,
) -> None:
    """Reject rotated placement rectangles that extend past the build plate before workers run."""
    radians = math.radians(float(item.rotation_deg) % 360.0)
    abs_cos = abs(math.cos(radians))
    abs_sin = abs(math.sin(radians))
    half_x = 0.5 * (float(item.width_mm) * abs_cos + float(item.height_mm) * abs_sin)
    half_y = 0.5 * (float(item.width_mm) * abs_sin + float(item.height_mm) * abs_cos)
    w_min_x = float(item.x_mm) - half_x
    w_max_x = float(item.x_mm) + half_x
    w_min_y = float(item.y_mm) - half_y
    w_max_y = float(item.y_mm) + half_y
    if (
        w_min_x < -tolerance_mm
        or w_min_y < -tolerance_mm
        or w_max_x > float(plate_width_mm) + tolerance_mm
        or w_max_y > float(plate_depth_mm) + tolerance_mm
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                f"Object '{item.name}' extends outside the build plate "
                f"({plate_width_mm:g} × {plate_depth_mm:g} mm)."
            ),
        )


def _validate_plate_shared_request_contract(
    body: PlateGenerateRequest,
) -> tuple[int, ...] | None:
    """Ensure every object on the plate shares device, backing, and Z-plan settings."""
    first = body.objects[0].params
    effective_z = (
        body.plate_z_boundaries_um
        if body.plate_z_boundaries_um is not None
        else first.plate_z_boundaries_um
    )
    if first.backing_output != "same_project":
        raise HTTPException(
            status_code=422,
            detail="Whole-plate layout export does not support separate_project backing output.",
        )
    shared_keys = (
        "printer_id",
        "slicer",
        "nozzle_size",
        "device_profile_id",
        "build_plate_id",
        "custom_3mf_template_id",
        "spacer_thick",
        "backing_infill_density_percent",
        "structure_mode",
        "separate_backing",
        "backing_output",
        "native_filament_profiles",
        "enable_base_layer_height_modifier",
        "enable_wipe_tower_auto_placement",
    )
    for item in body.objects:
        params = item.params
        if getattr(params, "puzzle_enabled", False):
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Object '{item.name}' has Puzzle enabled. "
                    "Whole-plate layout export does not support Puzzle objects yet; "
                    "disable Puzzle on this object or export it individually."
                ),
            )
        if getattr(params, "large_format_enabled", False):
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Object '{item.name}' has Large Format enabled. "
                    "Whole-plate layout export does not support Large Format tiled objects; "
                    "disable Large Format or export it via the large-format workflow."
                ),
            )
        if params.backing_output != "same_project":
            raise HTTPException(
                status_code=422,
                detail="Whole-plate layout export does not support separate_project backing output.",
            )
        if not math.isclose(
            float(item.width_mm), float(params.target_width_mm), rel_tol=0.0, abs_tol=1e-6
        ):
            raise HTTPException(
                status_code=422,
                detail=f"Object '{item.name}' transform width_mm does not match target_width_mm.",
            )
        item_z = (
            params.plate_z_boundaries_um
            if params.plate_z_boundaries_um is not None
            else effective_z
        )
        if item_z != effective_z:
            raise HTTPException(
                status_code=422,
                detail=f"Object '{item.name}' plate_z_boundaries_um conflicts with the plate Z plan.",
            )
        if effective_z is not None:
            unsupported = [
                flag_name
                for flag_name in _LOCKED_Z_UNSUPPORTED_FEATURE_FLAGS
                if bool(getattr(params, flag_name, False))
            ]
            if unsupported:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"Object '{item.name}' uses feature(s) incompatible with a locked plate Z plan: "
                        + ", ".join(unsupported)
                    ),
                )
            if int(params.backing_infill_density_percent) != 100:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"Object '{item.name}' uses sparse backing infill "
                        f"({params.backing_infill_density_percent}%), which is incompatible with a locked plate Z plan; "
                        "explicit plate Z export requires 100% solid backing."
                    ),
                )
        for key in shared_keys:
            item_val = getattr(params, key)
            first_val = getattr(first, key)
            if key == "native_filament_profiles":
                item_val = dict(item_val or {})
                first_val = dict(first_val or {})
            if item_val != first_val:
                raise HTTPException(
                    status_code=422,
                    detail=f"Object '{item.name}' setting '{key}' conflicts with the shared plate configuration.",
                )
        _validate_plate_placement_bounds(
            item=item,
            plate_width_mm=body.plate_width_mm,
            plate_depth_mm=body.plate_depth_mm,
        )
    return effective_z


def _validate_plate_device_bed_bounds(
    body: PlateGenerateRequest,
    params: ConvertGenerateRequest,
) -> None:
    """Reject declared plate dimensions that exceed the selected printer's physical bed."""
    from config import get_printer_profile

    try:
        profile = get_printer_profile(params.printer_id)
    except (KeyError, ValueError):
        return
    bed_w = float(getattr(profile, "bed_width", 0.0) or 0.0)
    bed_d = float(getattr(profile, "bed_depth", 0.0) or 0.0)
    if bed_w <= 0.0 or bed_d <= 0.0:
        return
    tolerance_mm = 1e-4
    if (
        float(body.plate_width_mm) > bed_w + tolerance_mm
        or float(body.plate_depth_mm) > bed_d + tolerance_mm
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                f"Plate dimensions ({body.plate_width_mm:g} × {body.plate_depth_mm:g} mm) "
                f"exceed the selected printer bed ({bed_w:g} × {bed_d:g} mm) "
                f"for '{params.printer_id}'."
            ),
        )


def _resolve_plate_metadata_target(params: ConvertGenerateRequest) -> MetadataTarget:
    """Resolve FatCat metadata target for built-in devices or saved custom 3MF templates."""
    from dataclasses import replace as dc_replace
    from config import normalize_slicer_software_id
    from utils.fatcat_metadata import (
        read_project_layout,
        resolve_template_build_plate,
        select_user_template_metadata_target,
    )

    try:
        if params.custom_3mf_template_id:
            from core.custom_3mf_templates import load_template

            template = load_template(params.custom_3mf_template_id)
            target = select_user_template_metadata_target(
                slicer=params.slicer,
                build_plate_id=params.build_plate_id,
            )
            if not params.build_plate_id:
                template_plate = resolve_template_build_plate(
                    slicer_id=target.slicer_id,
                    default_build_plate_uid=target.build_plate_uid,
                    model_plate_value=template.get("_lumina_template_plate_value"),
                    sidecar_bed_value=template.get("_lumina_template_sidecar_bed"),
                    project_bed_value=read_project_layout(
                        template,
                        slicer_id=normalize_slicer_software_id(params.slicer),
                    )["bed_type"],
                )
                if template_plate is not None:
                    target = dc_replace(
                        target,
                        build_plate_uid=template_plate["build_plate_uid"],
                    )
            return target
        return select_metadata_target(
            slicer=params.slicer,
            printer_id=params.printer_id,
            nozzle_size=params.nozzle_size,
            device_profile_id=params.device_profile_id,
            build_plate_id=params.build_plate_id,
        )
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Custom 3MF template was not found. Select or import a template again.",
        ) from exc
    except (ValueError, CoreValidationError) as exc:
        raise to_http_exception(
            exc if isinstance(exc, CoreValidationError) else CoreValidationError(str(exc)),
            "plate metadata target",
        ) from exc


def _extract_cache_material_matrix_depth(raw_cache: object) -> int | None:
    if not isinstance(raw_cache, dict):
        return None
    mm_arr = raw_cache.get("material_matrix")
    mm_shape = getattr(mm_arr, "shape", None)
    if isinstance(mm_shape, tuple) and len(mm_shape) >= 3:
        depth = int(mm_shape[2])
        return depth if depth > 0 else None
    fields = raw_cache.get("fields")
    if isinstance(fields, dict):
        mm_field = fields.get("material_matrix")
        if isinstance(mm_field, dict):
            field_shape = mm_field.get("shape")
            if isinstance(field_shape, (list, tuple)) and len(field_shape) >= 3:
                depth = int(field_shape[2])
                return depth if depth > 0 else None
    return None


def _extract_lut_calibrated_layer_height_mm(session_data: dict[str, object]) -> float | None:
    if str(session_data.get("material_source") or "lut") == "material_archive":
        return None
    raw_cache = session_data.get("preview_cache")
    cache_meta = (
        get_preview_cache_metadata(raw_cache) if isinstance(raw_cache, dict) else {}
    )
    lut_metadata = cache_meta.get("lut_metadata")
    if lut_metadata is None:
        lut_path = str(session_data.get("lut_path") or "").strip()
        if lut_path and Path(lut_path).exists():
            try:
                _, _, lut_metadata = LUTManager.load_lut_with_metadata(lut_path)
            except Exception:
                lut_metadata = None
    if lut_metadata is None:
        return None
    raw_h = (
        lut_metadata.get("layer_height_mm")
        if isinstance(lut_metadata, dict)
        else getattr(lut_metadata, "layer_height_mm", None)
    )
    if raw_h is None:
        return None
    try:
        value = float(raw_h)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0.0 else None


def _resolve_plate_effective_layer_schedule(
    session_data: dict[str, object],
    req: ConvertGenerateRequest,
) -> tuple[int | None, float | None]:
    from config import PrinterConfig

    material_source = str(session_data.get("material_source") or "lut")
    raw_cache = session_data.get("preview_cache")
    cache_meta = (
        get_preview_cache_metadata(raw_cache) if isinstance(raw_cache, dict) else {}
    )
    mm_depth = _extract_cache_material_matrix_depth(raw_cache)
    lut_metadata = cache_meta.get("lut_metadata")
    stack_layers: int | None = None
    if material_source != "material_archive":
        lut_path = str(session_data.get("lut_path") or "").strip()
        if lut_path and Path(lut_path).exists():
            try:
                _, stacks, loaded_meta = LUTManager.load_lut_with_metadata(lut_path)
                if lut_metadata is None:
                    lut_metadata = loaded_meta
                if stacks is not None and getattr(stacks, "ndim", 0) == 2 and stacks.size > 0:
                    stack_layers = int(stacks.shape[1])
            except Exception:
                pass

    layers: int | None = None
    if material_source == "material_archive":
        if bool(session_data.get("material_dynamic_layer_count_enabled", False)):
            raw_layers: object | None = (
                session_data.get("material_max_layer_count")
                or mm_depth
                or req.material_max_layer_count
                or 10
            )
        else:
            raw_layers = (
                session_data.get("material_layer_count")
                or mm_depth
                or req.color_layers
                or session_data.get("color_layers")
                or cache_meta.get("color_layers")
            )
        if raw_layers is not None:
            layers = int(raw_layers)  # type: ignore[arg-type]
    else:
        layers = req.color_layers
        if layers is None:
            raw_layers = (
                session_data.get("color_layers")
                or cache_meta.get("color_layers")
                or stack_layers
                or (
                    lut_metadata.get("max_color_layers")
                    if isinstance(lut_metadata, dict)
                    else getattr(lut_metadata, "max_color_layers", None)
                )
                or mm_depth
            )
            layers = int(raw_layers) if raw_layers is not None else int(PrinterConfig.COLOR_LAYERS)

    if material_source == "material_archive":
        raw_h: object | None = (
            session_data.get("material_layer_height_mm")
            or req.layer_height_mm
            or session_data.get("layer_height_mm")
            or cache_meta.get("layer_height_mm")
            or (
                lut_metadata.get("layer_height_mm")
                if isinstance(lut_metadata, dict)
                else getattr(lut_metadata, "layer_height_mm", None)
            )
        )
        layer_h = float(raw_h) if raw_h is not None else 0.08  # type: ignore[arg-type]
    else:
        layer_h = req.layer_height_mm
        if layer_h is None:
            raw_h = (
                session_data.get("layer_height_mm")
                or cache_meta.get("layer_height_mm")
                or (
                    lut_metadata.get("layer_height_mm")
                    if isinstance(lut_metadata, dict)
                    else getattr(lut_metadata, "layer_height_mm", None)
                )
            )
            layer_h = float(raw_h) if raw_h is not None else 0.08  # type: ignore[arg-type]
    return layers, layer_h


def _validate_plate_locked_z_preflight(
    sessions: list[tuple[str, dict[str, object], ConvertGenerateRequest]],
    effective_z: tuple[int, ...],
    *,
    first_params: ConvertGenerateRequest,
) -> None:
    from config import normalize_slicer_software_id
    from core.plate_z_plan import (
        PlateZPlanError,
        plate_z_layer_ranges,
        resolve_flat_plate_z_plan,
        resolve_plate_optical_height,
    )
    from utils.bambu_3mf_writer import load_export_project_settings
    from utils.fatcat_metadata import read_project_layout

    try:
        project_settings = load_export_project_settings(
            printer_id=first_params.printer_id,
            slicer=first_params.slicer,
            nozzle_size=first_params.nozzle_size,
            device_profile_id=first_params.device_profile_id,
            custom_3mf_template_id=first_params.custom_3mf_template_id,
        )
        project_layout = read_project_layout(
            project_settings,
            slicer_id=normalize_slicer_software_id(first_params.slicer),
        )
        plate_z_layer_ranges(
            effective_z,
            min_layer_height_mm=project_layout["min_layer_height"],
            max_layer_height_mm=project_layout["max_layer_height"],
        )
        for _obj_name, session_data, req in sessions:
            optical_layers, effective_layer_h = _resolve_plate_effective_layer_schedule(
                session_data, req
            )
            calibrated_h = _extract_lut_calibrated_layer_height_mm(session_data)
            optical_height = resolve_plate_optical_height(
                req.layer_height_mm if req.layer_height_mm is not None else effective_layer_h,
                calibrated_h,
            )
            session_material_source = str(session_data.get("material_source") or "lut")
            is_effective_5color = (
                session_material_source != "material_archive"
                and "5-Color Extended" in req.color_mode.value
            )
            face = (
                "up"
                if is_effective_5color
                else (
                    "double"
                    if req.structure_mode == StructureMode.DOUBLE_SIDED
                    else "down"
                )
            )
            if optical_layers is not None:
                resolve_flat_plate_z_plan(
                    effective_z,
                    optical_layers=optical_layers,
                    optical_layer_height_mm=optical_height,
                    backing_thickness_mm=req.spacer_thick,
                    face=face,
                )
    except (PlateZPlanError, CoreValidationError, NativeMaterialSelectionError) as exc:
        raise to_http_exception(exc, "plate Z plan") from exc


def _validate_plate_shared_session_source(
    sessions: list[tuple[str, dict[str, object], ConvertGenerateRequest]],
) -> None:
    if not sessions:
        return
    first_name, first_session, first_req = sessions[0]
    first_source = str(first_session.get("material_source") or "lut")
    first_materials = list(first_session.get("selected_materials") or [])  # type: ignore[arg-type]
    first_lut_path = str(first_session.get("lut_path") or "")
    first_color_mode = str(first_req.color_mode.value)
    first_layers, first_layer_h = _resolve_plate_effective_layer_schedule(
        first_session, first_req
    )

    for obj_name, session_data, req in sessions[1:]:
        source = str(session_data.get("material_source") or "lut")
        if source != first_source:
            raise HTTPException(
                status_code=422,
                detail=f"Object '{obj_name}' material_source conflicts with '{first_name}'.",
            )
        if source == "material_archive":
            materials = list(session_data.get("selected_materials") or [])  # type: ignore[arg-type]
            if materials != first_materials:
                raise HTTPException(
                    status_code=422,
                    detail=f"Object '{obj_name}' selected_materials conflicts with the shared plate palette.",
                )
        else:
            lut_path = str(session_data.get("lut_path") or "")
            if lut_path != first_lut_path or str(req.color_mode.value) != first_color_mode:
                raise HTTPException(
                    status_code=422,
                    detail=f"Object '{obj_name}' LUT or color_mode conflicts with the shared plate palette.",
                )
        layers, layer_h = _resolve_plate_effective_layer_schedule(session_data, req)
        if not _nullable_float_equal(layer_h, first_layer_h) or layers != first_layers:
            raise HTTPException(
                status_code=422,
                detail=f"Object '{obj_name}' layer schedule conflicts with the shared plate Z plan.",
            )


def _require_plate_union_material_selection(
    sessions: list[tuple[str, dict[str, object], ConvertGenerateRequest]],
    first_params: ConvertGenerateRequest,
) -> None:
    if not sessions:
        return
    base_session = dict(sessions[0][1])
    coating_materials: list[object] = []
    seen_coating_keys: set[str] = set()
    for _obj_name, _session_data, req in sessions:
        if bool(req.enable_coating):
            mat = req.coating_material
            mat_key = json.dumps(
                mat.model_dump() if hasattr(mat, "model_dump") else mat,
                sort_keys=True,
                default=str,
            )
            if mat_key not in seen_coating_keys:
                seen_coating_keys.add(mat_key)
                coating_materials.append(mat)
    union_overrides: list[dict[str, object]] = []
    seen_override_keys: set[str] = set()
    for _obj_name, session_data, req in sessions:
        resolved = _resolve_recipe_overrides(dict(session_data), req) or []
        for override in resolved:
            key = json.dumps(override, sort_keys=True, default=str)
            if key not in seen_override_keys:
                seen_override_keys.add(key)
                union_overrides.append(override)

    if union_overrides:
        base_session["recipe_overrides"] = union_overrides
    if not coating_materials:
        union_request = first_params.model_copy(
            update={
                "enable_coating": False,
                "coating_material": first_params.coating_material,
                "recipe_overrides": None,
            }
        )
        require_material_selection(union_request, base_session)
        return

    for coating_material in coating_materials:
        union_request = first_params.model_copy(
            update={
                "enable_coating": True,
                "coating_material": coating_material,
                "recipe_overrides": None,
            }
        )
        require_material_selection(union_request, base_session)


def _validate_plate_sessions_preflight(
    *,
    body: PlateGenerateRequest,
    effective_z: tuple[int, ...] | None,
    first_params: ConvertGenerateRequest,
    store: SessionStore,
) -> list[tuple[str, dict[str, object], ConvertGenerateRequest]]:
    preflight_sessions: list[tuple[str, dict[str, object], ConvertGenerateRequest]] = []
    for item in body.objects:
        item_request = (
            item.params.model_copy(update={"plate_z_boundaries_um": effective_z})
            if effective_z is not None
            else item.params
        )
        session_data, _committed_rev, _selection_rev = _capture_generation_snapshot(
            store,
            item.session_id,
            requested_revision=item_request.editor_content_revision,
            requested_selection_revision=item_request.selection_revision,
            revision_mismatch_detail=(
                "Visible content changed before generation started "
                "(editor content revision mismatch); "
                "refresh the editor state and try again."
            ),
        )
        if session_data.get("model_surface_active"):
            raise HTTPException(
                status_code=422,
                detail="Whole-plate layout export does not support model-surface overlay sessions.",
            )
        _require_preview_cache_for_generate(session_data)
        session_material_source = str(session_data.get("material_source") or "lut")
        _validate_native_vector_relief_compatibility(item_request, session_material_source)

        image_path: str | None = session_data.get("image_path")  # type: ignore[assignment]
        lut_path: str | None = session_data.get("lut_path")  # type: ignore[assignment]
        if not image_path or not os.path.exists(image_path):
            raise HTTPException(status_code=409, detail=SOURCE_IMAGE_UNAVAILABLE_DETAIL)
        _validate_svg_hole_compensation(
            enabled=item_request.svg_hole_compensation_enabled,
            image_path=image_path,
            modeling_mode=item_request.modeling_mode,
        )
        if session_material_source != "material_archive":
            if not lut_path or not os.path.exists(lut_path):
                raise HTTPException(status_code=409, detail=LUT_DATA_UNAVAILABLE_DETAIL)

        core_modeling_mode = CoreModelingMode(item_request.modeling_mode.value)
        dynamic_material_settings = _resolve_session_dynamic_material_settings(
            session_data=session_data,
            request=item_request,
            material_source=session_material_source,
            native_svg_vector=(
                core_modeling_mode == CoreModelingMode.COLOR_CARD
                or (
                    core_modeling_mode == CoreModelingMode.VECTOR
                    and str(image_path).lower().endswith(".svg")
                )
            ),
        )
        if core_modeling_mode == CoreModelingMode.COLOR_CARD and dynamic_material_settings[0]:
            raise HTTPException(
                status_code=422,
                detail=(
                    "Dynamic material layer count does not support generated "
                    "color-card SVGs. Use a native uploaded SVG instead."
                ),
            )
        if (
            session_material_source == "material_archive"
            and dynamic_material_settings[0]
        ):
            _validate_unique_dynamic_material_selection(
                session_data.get("selected_materials") or []
            )
        preflight_sessions.append((item.name, session_data, item_request))

    _validate_plate_shared_session_source(preflight_sessions)
    _require_plate_union_material_selection(preflight_sessions, first_params)
    if effective_z is not None:
        _validate_plate_locked_z_preflight(
            preflight_sessions,
            effective_z,
            first_params=first_params,
        )
    return preflight_sessions


def _resolve_plate_canonical_base_slot_names(
    session_data: dict[str, object],
    params: ConvertGenerateRequest,
) -> list[str]:
    from config import ColorSystem
    from core.material_lut_provider import load_materials
    from core.material_lut_synthesis import build_material_slot_names
    from core.pipeline.preview_color_utils import build_palette_preview_colors

    material_source = str(session_data.get("material_source") or "lut")
    if material_source == "material_archive":
        selected_materials = list(session_data.get("selected_materials") or [])  # type: ignore[arg-type]
        if not selected_materials:
            return []
        try:
            materials = load_materials(selected_materials)
            return list(build_material_slot_names(materials))
        except Exception:
            return []

    raw_cache = session_data.get("preview_cache")
    cache_meta = (
        get_preview_cache_metadata(raw_cache) if isinstance(raw_cache, dict) else {}
    )
    lut_metadata = cache_meta.get("lut_metadata")
    if lut_metadata is None:
        lut_path = str(session_data.get("lut_path") or "").strip()
        if lut_path and Path(lut_path).exists():
            try:
                _, _, lut_metadata = LUTManager.load_lut_with_metadata(lut_path)
            except Exception:
                lut_metadata = None
    colour_config = ColorSystem.get(str(params.color_mode.value))
    palette = getattr(lut_metadata, "palette", None) or []
    if palette:
        names, _ = build_palette_preview_colors(palette, colour_config)
        return list(names)
    return list(colour_config["slots"])


def _read_layout_source_used_slot_indices(
    source_3mf_path: str | Path,
    *,
    metadata_target: MetadataTarget | None = None,
) -> set[int] | None:
    import zipfile
    from utils.fatcat_metadata import _read_source_metadata_parts

    try:
        with zipfile.ZipFile(source_3mf_path, "r") as zf:
            source_metadata, _parts = _read_source_metadata_parts(
                zf, target=metadata_target
            )
    except Exception:
        return None
    raw_used = source_metadata.get("used_slot_indices")
    if raw_used is None:
        return None
    return {int(index) for index in raw_used}


def _align_plate_material_slots(
    raw_slots_per_object: list[list[dict[str, object]]],
    *,
    canonical_base_names: list[str] | None = None,
    preserve_template_slots: bool = False,
    used_slot_indices_per_object: list[set[int] | None] | None = None,
) -> list[tuple[WriterMaterialSlot, ...]]:
    base_names = list(canonical_base_names or [])
    known_name_by_pos: dict[tuple[int, str, str], str] = {}
    for obj_idx, raw_slots in enumerate(raw_slots_per_object):
        used_set = (
            used_slot_indices_per_object[obj_idx]
            if used_slot_indices_per_object is not None
            and obj_idx < len(used_slot_indices_per_object)
            else None
        )
        for s in raw_slots:
            source_idx = int(s["slot_id"])  # type: ignore[arg-type]
            if (
                source_idx >= len(base_names)
                and used_set is not None
                and source_idx not in used_set
            ):
                continue
            slot_name = str(s["slot_name"])
            preview_color = str(s["preview_color"]).upper()
            material_id = str(s["material_id"])
            pos_key = (source_idx, material_id, preview_color)
            if not _is_generic_slot_name(slot_name) and pos_key not in known_name_by_pos:
                known_name_by_pos[pos_key] = slot_name

    global_slots_by_key: dict[tuple[object, ...], int] = {}
    aligned: list[tuple[WriterMaterialSlot, ...]] = []
    for obj_idx, raw_slots in enumerate(raw_slots_per_object):
        used_set = (
            used_slot_indices_per_object[obj_idx]
            if used_slot_indices_per_object is not None
            and obj_idx < len(used_slot_indices_per_object)
            else None
        )
        item_slots: list[WriterMaterialSlot] = []
        seen_ids: set[int] = set()
        extra_key_occurrences: dict[tuple[object, ...], int] = {}
        for s in raw_slots:
            source_idx = int(s["slot_id"])  # type: ignore[arg-type]
            if (
                source_idx >= len(base_names)
                and used_set is not None
                and source_idx not in used_set
            ):
                continue
            raw_name = str(s["slot_name"])
            preview_color = str(s["preview_color"])
            color_upper = preview_color.upper()
            material_id = str(s["material_id"])
            pos_key = (source_idx, material_id, color_upper)

            if 0 <= source_idx < len(base_names):
                if preserve_template_slots:
                    resolved_name = (
                        known_name_by_pos.get(pos_key)
                        or (raw_name if not _is_generic_slot_name(raw_name) else base_names[source_idx])
                    )
                else:
                    resolved_name = base_names[source_idx]
                key: tuple[object, ...] = ("base", source_idx, material_id, color_upper)
            else:
                resolved_name = (
                    raw_name
                    if not _is_generic_slot_name(raw_name)
                    else known_name_by_pos.get(pos_key, raw_name)
                )
                if not _is_generic_slot_name(resolved_name):
                    base_extra_key: tuple[object, ...] = ("extra", resolved_name, material_id, color_upper)
                else:
                    base_extra_key = ("extra_idx", source_idx, material_id, color_upper)
                occurrence = extra_key_occurrences.get(base_extra_key, 0)
                extra_key_occurrences[base_extra_key] = occurrence + 1
                key = base_extra_key if occurrence == 0 else (*base_extra_key, occurrence)

            global_id = global_slots_by_key.get(key)
            if global_id is None:
                global_id = len(global_slots_by_key)
                global_slots_by_key[key] = global_id
            if global_id in seen_ids:
                continue
            seen_ids.add(global_id)
            item_slots.append(
                WriterMaterialSlot(
                    slot_id=global_id,
                    slot_name=resolved_name,
                    preview_color=preview_color,
                    material_id=material_id,
                    source_slot_index=source_idx,
                )
            )
        if not item_slots and raw_slots:
            first = raw_slots[0]
            first_idx = int(first["slot_id"])  # type: ignore[arg-type]
            first_name = str(first["slot_name"])
            first_color = str(first["preview_color"])
            first_mat = str(first["material_id"])
            fallback_key = ("fallback", first_idx, first_mat, first_color.upper())
            fallback_id = global_slots_by_key.setdefault(fallback_key, len(global_slots_by_key))
            item_slots.append(
                WriterMaterialSlot(
                    slot_id=fallback_id,
                    slot_name=first_name,
                    preview_color=first_color,
                    material_id=first_mat,
                    source_slot_index=first_idx,
                )
            )
        aligned.append(tuple(item_slots))
    return aligned


def _resolve_plate_object_declared_canvas_mm(
    *,
    placement: PlateObjectPlacement,
    bounds_xyz: tuple[float, float, float, float, float, float],
    session_data: dict[str, object],
) -> tuple[float, float, float, dict[str, object]]:
    min_x, max_x, min_y, max_y, _min_z, _max_z = bounds_xyz
    src_w = float(max_x) - float(min_x)
    src_h = float(max_y) - float(min_y)

    raw_cache = session_data.get("preview_cache")
    cache_meta = (
        get_preview_cache_metadata(raw_cache) if isinstance(raw_cache, dict) else {}
    )
    gen_w = float(getattr(placement.params, "target_width_mm", 0.0) or 0.0)
    base_canvas_w = float(cache_meta.get("canvas_width_mm") or 0.0)
    base_canvas_h = float(cache_meta.get("canvas_height_mm") or 0.0)
    if not (base_canvas_w > 0.0 and base_canvas_h > 0.0):
        cache_w = float(cache_meta.get("target_w") or 0.0)
        cache_h = float(cache_meta.get("target_h") or 0.0)
        base_target_w = float(cache_meta.get("target_width_mm") or gen_w or 0.0)
        if cache_w > 0.0 and cache_h > 0.0 and base_target_w > 0.0:
            base_canvas_w = base_target_w
            base_canvas_h = base_target_w * (cache_h / cache_w)

    if base_canvas_w > 0.0 and base_canvas_h > 0.0:
        gen_ratio = (gen_w / base_canvas_w) if gen_w > 0.0 else 1.0
        canvas_w_mm = base_canvas_w * gen_ratio
        canvas_h_mm = base_canvas_h * gen_ratio
    else:
        gen_ratio = 1.0
        canvas_w_mm = gen_w if gen_w > 0.0 else src_w
        canvas_h_mm = src_h
    return canvas_w_mm, canvas_h_mm, gen_ratio, cache_meta


def _resolve_plate_object_scales(
    *,
    placement: PlateObjectPlacement,
    bounds_xyz: tuple[float, float, float, float, float, float],
    session_data: dict[str, object],
) -> tuple[float, float]:
    min_x, max_x, min_y, max_y, _min_z, _max_z = bounds_xyz
    src_w = float(max_x) - float(min_x)
    src_h = float(max_y) - float(min_y)
    req_w = float(placement.width_mm)
    req_h = float(placement.height_mm)
    if src_w <= 0.0 or src_h <= 0.0 or req_w <= 0.0 or req_h <= 0.0:
        return 1.0, 1.0

    canvas_w_mm, canvas_h_mm, _gen_ratio, _cache_meta = (
        _resolve_plate_object_declared_canvas_mm(
            placement=placement,
            bounds_xyz=bounds_xyz,
            session_data=session_data,
        )
    )
    if canvas_w_mm <= 0.0 or canvas_h_mm <= 0.0:
        return 1.0, 1.0

    scale_x = req_w / canvas_w_mm
    scale_y = req_h / canvas_h_mm
    if abs(scale_x - 1.0) <= 1e-4:
        scale_x = 1.0
    if abs(scale_y - 1.0) <= 1e-4:
        scale_y = 1.0
    return scale_x, scale_y


def _resolve_plate_object_content_center_offset_xy(
    *,
    placement: PlateObjectPlacement,
    bounds_xyz: tuple[float, float, float, float, float, float],
    session_data: dict[str, object],
) -> tuple[float, float]:
    if bool(getattr(placement.params, "add_loop", False)):
        return (0.0, 0.0)

    canvas_w_mm, canvas_h_mm, gen_ratio, cache_meta = (
        _resolve_plate_object_declared_canvas_mm(
            placement=placement,
            bounds_xyz=bounds_xyz,
            session_data=session_data,
        )
    )
    if canvas_w_mm <= 0.0 or canvas_h_mm <= 0.0 or gen_ratio <= 0.0:
        return (0.0, 0.0)

    required_keys = (
        "content_min_x_mm",
        "content_max_x_mm",
        "content_min_y_mm",
        "content_max_y_mm",
    )
    if not all(k in cache_meta for k in required_keys):
        return (0.0, 0.0)

    base_canvas_w = canvas_w_mm / gen_ratio
    base_canvas_h = canvas_h_mm / gen_ratio
    content_min_x = float(cache_meta["content_min_x_mm"])
    content_max_x = float(cache_meta["content_max_x_mm"])
    content_min_y = float(cache_meta["content_min_y_mm"])
    content_max_y = float(cache_meta["content_max_y_mm"])

    content_cx = (content_min_x + content_max_x) * 0.5
    content_cy = (content_min_y + content_max_y) * 0.5
    canvas_cx = base_canvas_w * 0.5
    canvas_cy = base_canvas_h * 0.5

    ox_unmirrored = (content_cx - canvas_cx) * gen_ratio
    oy_3d = (canvas_cy - content_cy) * gen_ratio

    sm = str(
        getattr(
            placement.params.structure_mode,
            "value",
            placement.params.structure_mode,
        )
        or "单面"
    )
    cm = str(
        getattr(
            placement.params.color_mode,
            "value",
            placement.params.color_mode,
        )
        or ""
    )
    is_material_archive_obj = (
        str(getattr(placement.params, "material_source", "") or "lut")
        == "material_archive"
    )
    is_mirrored = (
        ("单面" in sm or "Single" in sm)
        and (is_material_archive_obj or "5-Color Extended" not in cm)
        and not bool(getattr(placement.params, "enable_relief", False))
    )

    ox_3d = -ox_unmirrored if is_mirrored else ox_unmirrored
    if abs(ox_3d) <= 1e-6:
        ox_3d = 0.0
    if abs(oy_3d) <= 1e-6:
        oy_3d = 0.0
    return (ox_3d, oy_3d)


def _extract_file_id_from_url(url: str | None) -> str | None:
    if not url:
        return None
    prefix = "/api/files/"
    if url.startswith(prefix):
        fid = url[len(prefix):].split("?", 1)[0].strip()
        return fid or None
    return None


@router.post("/generate-plate")
async def convert_generate_plate(
    body: PlateGenerateRequest,
    store: SessionStore = Depends(get_session_store),
    registry: FileRegistry = Depends(get_file_registry),
    pool: WorkerPoolManager = Depends(get_worker_pool),
) -> GenerateResponse:
    """Generate and merge all confirmed plate objects into one layout-locked 3MF."""
    api_t0 = time.perf_counter()
    log.debug(
        "Plate layout generation started",
        extra={
            "event": "plate_generate_init",
            "object_count": len(body.objects),
            "plate_width_mm": body.plate_width_mm,
            "plate_depth_mm": body.plate_depth_mm,
        },
    )

    effective_z = _validate_plate_shared_request_contract(body)
    first_params = body.objects[0].params
    if effective_z is not None:
        first_params = first_params.model_copy(
            update={"plate_z_boundaries_um": effective_z}
        )

    validate_export_device_selection(
        printer_id=first_params.printer_id,
        slicer=first_params.slicer,
        nozzle_size=first_params.nozzle_size,
        device_profile_id=first_params.device_profile_id,
        build_plate_id=first_params.build_plate_id,
        custom_3mf_template_id=first_params.custom_3mf_template_id,
        supports_custom_template=True,
    )
    _validate_plate_device_bed_bounds(body, first_params)
    metadata_target = _resolve_plate_metadata_target(first_params)

    preflight_sessions = _validate_plate_sessions_preflight(
        body=body,
        effective_z=effective_z,
        first_params=first_params,
        store=store,
    )

    generated_items: list[dict[str, object]] = []
    temp_file_ids: list[str] = []
    merged_3mf_path: Path | None = None
    download_id: str | None = None
    registration_complete = False

    try:
        for item, (_name, session_data, item_request) in zip(body.objects, preflight_sessions):
            resp = await convert_generate(
                _GenerateBody(session_id=item.session_id, params=item_request),
                store=store,
                registry=registry,
                pool=pool,
            )
            file_id = _extract_file_id_from_url(resp.download_url)
            if not file_id:
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to resolve generated 3MF for plate object '{item.name}'.",
                )
            temp_file_ids.append(file_id)
            resolved = registry.resolve(file_id)
            threemf_path = resolved[0] if isinstance(resolved, tuple) else resolved
            if not threemf_path or not os.path.exists(threemf_path):
                raise HTTPException(
                    status_code=500,
                    detail=f"Generated 3MF file is missing for plate object '{item.name}'.",
                )
            generated_items.append(
                {
                    "placement": item,
                    "session_data": session_data,
                    "request": item_request,
                    "response": resp,
                    "threemf_path": threemf_path,
                }
            )

        raw_slots_per_object: list[list[dict[str, object]]] = []
        used_slot_indices_per_object: list[set[int] | None] = []
        build_transforms: list[tuple[float, ...]] = []
        tolerance_mm = 1e-4

        for entry in generated_items:
            placement = entry["placement"]  # type: ignore[assignment]
            session_data = entry["session_data"]  # type: ignore[assignment]
            threemf_path = str(entry["threemf_path"])
            try:
                bounds_xyz, raw_slots = read_layout_source_bounds_and_slots(
                    threemf_path, metadata_target=metadata_target
                )
                used_slot_indices = _read_layout_source_used_slot_indices(
                    threemf_path, metadata_target=metadata_target
                )
                min_x, max_x, min_y, max_y, min_z, max_z = bounds_xyz
                scale_x, scale_y = _resolve_plate_object_scales(
                    placement=placement,
                    bounds_xyz=bounds_xyz,
                    session_data=session_data,
                )
                content_center_offset_xy = (
                    _resolve_plate_object_content_center_offset_xy(
                        placement=placement,
                        bounds_xyz=bounds_xyz,
                        session_data=session_data,
                    )
                )
                transform_12 = build_centered_layout_transform(
                    min_x=min_x,
                    max_x=max_x,
                    min_y=min_y,
                    max_y=max_y,
                    min_z=min_z,
                    x_mm=placement.x_mm,
                    y_mm=placement.y_mm,
                    rotation_deg=placement.rotation_deg,
                    scale_x=scale_x,
                    scale_y=scale_y,
                    content_center_offset_xy=content_center_offset_xy,
                )
            except MergedWriteError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

            corners = np.asarray(
                [
                    (x, y, z)
                    for x in (min_x, max_x)
                    for y in (min_y, max_y)
                    for z in (min_z, max_z)
                ],
                dtype=np.float64,
            )
            matrix = np.asarray(transform_12, dtype=np.float64)
            world_corners = corners @ matrix[:9].reshape(3, 3) + matrix[9:12]
            w_min_x = float(world_corners[:, 0].min())
            w_max_x = float(world_corners[:, 0].max())
            w_min_y = float(world_corners[:, 1].min())
            w_max_y = float(world_corners[:, 1].max())
            if (
                w_min_x < -tolerance_mm
                or w_min_y < -tolerance_mm
                or w_max_x > float(body.plate_width_mm) + tolerance_mm
                or w_max_y > float(body.plate_depth_mm) + tolerance_mm
            ):
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"Object '{placement.name}' extends outside the build plate "
                        f"({body.plate_width_mm:g} × {body.plate_depth_mm:g} mm)."
                    ),
                )

            raw_slots_per_object.append(raw_slots)
            used_slot_indices_per_object.append(used_slot_indices)
            build_transforms.append(transform_12)

        canonical_base_names = _resolve_plate_canonical_base_slot_names(
            generated_items[0]["session_data"],  # type: ignore[arg-type]
            first_params,
        )
        aligned_slots = _align_plate_material_slots(
            raw_slots_per_object,
            canonical_base_names=canonical_base_names,
            preserve_template_slots=bool(first_params.custom_3mf_template_id),
            used_slot_indices_per_object=used_slot_indices_per_object,
        )
        merged_items = [
            MergedItem(
                source_filename=entry["placement"].name,  # type: ignore[union-attr]
                source_3mf_path=Path(str(entry["threemf_path"])),
                slots=slots,
                tx_mm=0.0,
                ty_mm=0.0,
            )
            for entry, slots in zip(generated_items, aligned_slots)
        ]

        fd, merged_path_str = tempfile.mkstemp(
            suffix=".3mf", dir=TEMP_DIR, prefix="plate-layout-"
        )
        os.close(fd)
        merged_3mf_path = Path(merged_path_str)

        try:
            MergedBambu3MFWriter().write_layout(
                merged_items,
                merged_3mf_path,
                build_transforms=build_transforms,
                overview_png_bytes=None,
                metadata_target=metadata_target,
                printer_id=first_params.printer_id,
                nozzle_size=first_params.nozzle_size,
                device_profile_id=first_params.device_profile_id,
                build_plate_id=first_params.build_plate_id,
                enable_wipe_tower_auto_placement=first_params.enable_wipe_tower_auto_placement,
                external_spool_material=first_params.external_spool_material,
            )
        except (WipeTowerLayoutError, NativeMaterialSelectionError, CoreValidationError) as exc:
            raise to_http_exception(exc, "plate 3MF layout") from exc
        except ValueError as exc:
            raise to_http_exception(CoreValidationError(str(exc)), "plate 3MF layout") from exc
        except MergedWriteError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        placement_warnings = read_wipe_tower_placement_warnings(str(merged_3mf_path))
        download_id = registry.register_path(
            str(uuid.uuid4()),
            str(merged_3mf_path),
            filename="plate.3mf",
            ttl_seconds=BATCH_DOWNLOAD_TTL_SECONDS,
        )
        registration_complete = True
    finally:
        for fid in temp_file_ids:
            with suppress(Exception):
                registry.cleanup_file(fid)
        if merged_3mf_path is not None and not registration_complete:
            if download_id is not None:
                with suppress(Exception):
                    registry.cleanup_file(download_id)
            else:
                _remove_temp_path(str(merged_3mf_path))

    plate_warnings = list(placement_warnings)
    plate_vector_diagnostics: list[dict[str, object]] = []
    for entry in generated_items:
        resp = entry["response"]
        for diag in getattr(resp, "vector_diagnostics", None) or []:
            plate_vector_diagnostics.append(diag)
        for warning in getattr(resp, "warnings", None) or []:
            if warning and warning not in plate_warnings:
                plate_warnings.append(warning)

    total_ms = round((time.perf_counter() - api_t0) * 1000, 3)
    log.info(
        "Plate layout generation complete",
        extra={
            "event": "plate_generate_done",
            "object_count": len(generated_items),
            "duration_ms": total_ms,
        },
    )
    return GenerateResponse(
        status="ok",
        message=f"Plate layout generated ({len(generated_items)} object(s))",
        download_url=f"/api/files/{download_id}",
        preview_3d_url=None,
        threemf_disk_path=None,
        warnings=plate_warnings,
        vector_diagnostics=plate_vector_diagnostics,
        performance_timing={"total_ms": total_ms},
    )
