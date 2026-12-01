"""Persistent user project templates. / 持久化用户项目模板。"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import tempfile
from typing import TYPE_CHECKING, Any, Mapping, Sequence
from uuid import UUID, uuid4
import zipfile

if TYPE_CHECKING:
    from utils.fatcat_metadata import MetadataTarget


def _root() -> Path:
    from config import _desktop_user_data_dir

    return Path(_desktop_user_data_dir()) / "3mf-templates"


def _path(template_id: str) -> Path:
    project_local = template_id.startswith("project:") if isinstance(template_id, str) else False
    if project_local:
        template_id = template_id.removeprefix("project:")
    try:
        canonical = UUID(template_id).hex
    except (ValueError, AttributeError) as error:
        raise ValueError("Invalid custom 3MF template ID") from error
    if project_local:
        from config import TEMP_DIR
        return Path(TEMP_DIR) / "project_3mf_templates" / f"{canonical}.json"
    return _root() / f"{canonical}.json"


def _optional_text(package: zipfile.ZipFile, part: str) -> str | None:
    if part not in package.namelist():
        return None
    return package.read(part).decode("utf-8")


def import_template(payload: bytes, name: str, *, slicer_hint: str | None = None) -> dict[str, Any]:
    """Store project settings, excluding source geometry. / 保存项目配置，不保存来源模型。"""
    from utils.fatcat_metadata import (
        detect_template_source,
        import_template_metadata,
        template_import_parts,
    )

    selected = None
    if slicer_hint:
        from config import SUPPORTED_SLICERS, normalize_slicer_software_id

        selected = normalize_slicer_software_id(slicer_hint)
        if selected not in {item["id"] for item in SUPPORTED_SLICERS}:
            raise ValueError("Selected slicer is not supported for custom templates")
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as package:
            source_paths = template_import_parts("BambuStudio")
            source_model = _optional_text(package, source_paths["source_model"])
            slice_info = _optional_text(package, source_paths["slice_info"])
            source = detect_template_source(source_model, slice_info)
            source_slicer = source["source_slicer"]
            target_slicer = selected or source_slicer
            if target_slicer is None:
                raise ValueError("Save the template as a project in a supported slicer first")
            paths = template_import_parts(target_slicer)
            result = import_template_metadata(
                package.read(paths["project_settings"]).decode("utf-8"),
                _optional_text(package, paths["source_model"]),
                _optional_text(package, paths["slice_info"]),
                _optional_text(package, paths["model_settings"]),
                _optional_text(package, paths["plate_sidecar"]),
                slicer_id=target_slicer,
                explicit_slicer_hint=selected is not None,
            )
            settings = result["settings"]
            if result["plate_value"] is not None:
                settings["_lumina_template_plate_value"] = result["plate_value"]
            if result["sidecar_bed"] is not None:
                settings["_lumina_template_sidecar_bed"] = result["sidecar_bed"]
    except (zipfile.BadZipFile, KeyError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("Import a project 3MF containing printer and material settings, not a geometry-only 3MF") from error
    template_id = uuid4().hex
    metadata = {
        "id": template_id, "name": name.strip() or "3MF template",
        "printer_model": result["printer_model"], "slicer": result["selected_slicer"],
        "nozzle_diameter": result["nozzle_diameter"], "filament_count": result["filament_count"],
        "source_slicer": result["source_slicer"], "source_version": result["source_version"],
    }
    from core.template_material_mapping import prepare_template_for_export
    from utils.fatcat_metadata import read_project_material_slots, select_user_template_metadata_target

    target = select_user_template_metadata_target(slicer=metadata["slicer"], build_plate_id=None)
    prepared = prepare_template_for_export(_settings_with_source(settings, metadata), target=target)
    read_project_material_slots(prepared, target=target)
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, suffix=".tmp", delete=False) as temporary:
            temporary_path = Path(temporary.name)
            json.dump({"metadata": metadata, "settings": settings}, temporary, ensure_ascii=False)
        os.replace(temporary_path, _path(template_id))
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return metadata


def list_templates() -> list[dict[str, Any]]:
    """List saved templates. / 列出已保存模板。"""
    result = []
    for path in sorted(_root().glob("*.json")):
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            result.append(document["metadata"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return result


def load_template(template_id: str) -> dict[str, Any]:
    """Load saved settings with source slicer identity. / 加载配置及来源切片软件标识。"""
    document = json.loads(_path(template_id).read_text(encoding="utf-8"))
    return _settings_with_source(document["settings"], document["metadata"])


def _settings_with_source(settings: Mapping[str, Any], metadata: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **settings, "_lumina_template_slicer": metadata["slicer"],
        **{f"_lumina_template_{key}": value for key in ("source_slicer", "source_version")
           if isinstance(value := metadata.get(key), str) and value},
    }


def require_template_slot_capacity(
    template: Mapping[str, Any], required_slots: int, *, target: MetadataTarget,
) -> int:
    """Return native capacity, rejecting material slots the template cannot supply."""
    from core.errors import TemplateSlotCapacityError
    from utils.fatcat_metadata import project_source_hints, read_project_material_slots

    available_slots = len(read_project_material_slots(template, target=target))
    if required_slots > available_slots:
        raise TemplateSlotCapacityError(required_slots, available_slots, project_source_hints(template))
    return available_slots


def imported_template_build_plate(template: Mapping[str, Any], target: MetadataTarget) -> dict[str, str]:
    """Resolve the imported bed using the native sidecar and project precedence."""
    from utils.fatcat_metadata import read_project_layout, resolve_template_build_plate

    return resolve_template_build_plate(
        slicer_id=target.slicer_id, default_build_plate_uid=target.build_plate_uid,
        model_plate_value=template.get("_lumina_template_plate_value"),
        sidecar_bed_value=template.get("_lumina_template_sidecar_bed"),
        project_bed_value=read_project_layout(template, slicer_id=target.slicer_id)["bed_type"],
    )


def template_export_process_settings(params: Mapping[str, Any], *, slicer: str, backing_height_mm: float) -> dict:
    from core.backing_infill import resolve_effective_backing_infill_density_percent
    from core.print_layers import resolve_layer_height_mm, resolve_print_structure, resolve_surface_display_layer_height_mm, resolve_vector_line_width_mm
    from utils.slicer_3mf_support import DEFAULT_EXPORT_SETTINGS, export_process_settings

    surface = bool(params.get("surface_overlay_enabled"))
    height = f"{(resolve_surface_display_layer_height_mm(params) if surface else resolve_layer_height_mm(params)):g}"
    overrides = {"layer_height": height}
    if not surface:
        overrides["initial_layer_height"] = height
        if str(params.get("modeling_mode")) == "vector":
            from core.pipeline.svg_opacity import should_use_opacity_safe_svg_raster_fallback
            if not should_use_opacity_safe_svg_raster_fallback(
                image_path=params.get("image_path"), color_mode=params.get("color_mode"),
                modeling_mode="vector", material_source=params.get("material_source"),
            ):
                width = resolve_vector_line_width_mm(params.get("nozzle_size"))
                overrides.update(line_width=width, initial_layer_line_width=width)
    structure = resolve_print_structure(
        params.get("structure_mode"), params.get("color_mode"), params.get("material_source"),
        relief=bool(params.get("enable_relief")), cloisonne=bool(params.get("enable_cloisonne")),
    )
    density = resolve_effective_backing_infill_density_percent(
        100 if surface else params.get("backing_infill_density_percent", 100),
        base_height_mm=backing_height_mm, face=structure.face,
    )
    return export_process_settings(slicer, DEFAULT_EXPORT_SETTINGS, overrides, density)


def build_template_project_request(
    template: Mapping[str, Any], materials: Sequence[Mapping[str, Any]], *,
    target: MetadataTarget, filament_slot_mode: str = "auto",
    source_slot_indices: Mapping[str, int] | None = None,
    process_settings: Mapping[str, Any] | None = None,
    source_profile: Mapping[str, Any] | None = None,
    override_build_plate: bool = False,
) -> dict[str, Any]:
    """Use one final material projection for early validation and 3MF export.

    The complete palette includes auxiliary materials before any plate split.
    FatCat owns the native per-slot, variant and device-array transformations.
    """
    from utils.fatcat_metadata import native_project_source_catalog, process_setting_aliases, project_source_hints

    count = require_template_slot_capacity(template, len(materials), target=target)
    if (target.slicer_id == "PrusaSlicer" and
            native_project_source_catalog(target.slicer_id).get("filament_slot_policy") == "preserve_native_capacity"):
        filament_slot_mode = "preserve"
    aliases = process_setting_aliases(target.slicer_id)
    geometry_fields = {aliases.get(key, key) for key in (
        "layer_height", "initial_layer_print_height", "initial_layer_height",
        "line_width", "initial_layer_line_width", "wall_loops",
        "top_shell_layers", "bottom_shell_layers", "sparse_infill_density",
    )}
    indices = source_slot_indices or {}
    source_slots = [indices.get(str(material["name"]), index) for index, material in enumerate(materials)]
    if any(not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < count for index in source_slots):
        from core.errors import TemplateLayoutError

        raise TemplateLayoutError({
            "field": "filament_source_slots", "domain": "material",
            "source_slots": count, "target_slots": len(materials), "actual_length": len(source_slots),
            **project_source_hints(template), "reason": "source slot index is outside the template material axis",
        })
    request = {
        "hardware_mode": "auto", "slicer_id": target.slicer_id,
        "application_version": target.application_version,
        **project_source_hints(template),
        "material_mode": "preserve_template",
        "source_materials": [{key: material.get(key) for key in ("name", "colour", "material_type")}
                             for material in materials],
        "source_slot_colours": {str(index): material["colour"] for index, material in enumerate(materials)},
        "process_settings": {key: value for key, value in (process_settings or {}).items()
                             if aliases.get(key, key) in geometry_fields},
        "preserve_source_material_settings": True,
        "filament_slot_mode": filament_slot_mode,
        "filament_source_slots": source_slots,
        "source_profile": dict(source_profile or {
            "registry": False, "brand": "", "display_name": "", "slicer_id": target.slicer_id,
        }),
    }
    if override_build_plate:
        request["build_plate_uid"] = target.build_plate_uid
    return request


def delete_template(template_id: str) -> None:
    """Remove one explicitly selected template. / 删除指定模板。"""
    _path(template_id).unlink()
