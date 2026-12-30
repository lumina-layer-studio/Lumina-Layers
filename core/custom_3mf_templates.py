"""Persistent user project templates. / 持久化用户项目模板。"""

from __future__ import annotations

import io
import json
import math
import os
from pathlib import Path
import tempfile
from typing import TYPE_CHECKING, Any, BinaryIO, Mapping, Sequence
from uuid import UUID, uuid4
import zipfile

from core.errors import InvalidSavedTemplateError
from core.zip_budget import ZipBudget, check_zip_archive_size, preflight_zip_directory

TEMPLATE_MAX_ARCHIVE_BYTES = 512 * 1024**2
TEMPLATE_MAX_ENTRIES = 4096
TEMPLATE_MAX_PART_BYTES = 128 * 1024**2
TEMPLATE_MAX_EXPANDED_BYTES = 2 * 1024**3
_IMPORT_PART_KEYS = ("project_settings", "source_model", "slice_info", "model_settings", "plate_sidecar")

if TYPE_CHECKING:
    from core.print_layers import ExportPlan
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


def import_template(payload: bytes, name: str, *, slicer_hint: str | None = None) -> dict[str, Any]:
    """Store project settings, excluding source geometry. / 保存项目配置，不保存来源模型。"""
    check_zip_archive_size(len(payload), TEMPLATE_MAX_ARCHIVE_BYTES)
    with io.BytesIO(payload) as stream:
        return import_template_stream(stream, name, slicer_hint=slicer_hint)


def import_template_stream(stream: BinaryIO, name: str, *, slicer_hint: str | None = None) -> dict[str, Any]:
    """Read settings directly from a bounded, seekable upload stream."""
    from config import SUPPORTED_SLICERS, normalize_slicer_software_id
    from utils.fatcat_metadata import (
        detect_template_source,
        import_template_metadata,
        template_import_parts,
    )

    check_zip_archive_size(stream.seek(0, os.SEEK_END), TEMPLATE_MAX_ARCHIVE_BYTES)
    slicer_ids = {item["id"] for item in SUPPORTED_SLICERS}
    selected = normalize_slicer_software_id(slicer_hint) if slicer_hint else None
    if selected is not None and selected not in slicer_ids:
        raise ValueError("Selected slicer is not supported for custom templates")
    try:
        preflight_zip_directory(stream, TEMPLATE_MAX_ENTRIES)
        with zipfile.ZipFile(stream) as package:
            paths_by_slicer = {slicer: template_import_parts(slicer) for slicer in slicer_ids}
            budget = ZipBudget(TEMPLATE_MAX_ENTRIES, TEMPLATE_MAX_PART_BYTES, TEMPLATE_MAX_EXPANDED_BYTES)
            budget.preflight(package.infolist(), selected_parts={
                paths[key] for paths in paths_by_slicer.values() for key in _IMPORT_PART_KEYS
            })
            parts: dict[str, str] = {}

            def read_part(part: str) -> str:
                if part not in parts:
                    member = package.getinfo(part)
                    if member.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
                        raise zipfile.BadZipFile("Unsupported 3MF part compression")
                    with io.BytesIO() as contents:
                        contents.writelines(budget.chunks(package, member))
                        parts[part] = contents.getvalue().decode("utf-8")
                return parts[part]

            def optional_part(part: str) -> str | None:
                try:
                    return read_part(part)
                except KeyError:
                    return None

            source_paths = paths_by_slicer["BambuStudio"]
            source_model = optional_part(source_paths["source_model"])
            slice_info = optional_part(source_paths["slice_info"])
            source = detect_template_source(source_model, slice_info)
            source_slicer = source["source_slicer"]
            target_slicer = selected or source_slicer
            if target_slicer is None:
                raise ValueError("Save the template as a project in a supported slicer first")
            paths = paths_by_slicer[target_slicer]
            result = import_template_metadata(
                read_part(paths["project_settings"]),
                optional_part(paths["source_model"]),
                optional_part(paths["slice_info"]),
                optional_part(paths["model_settings"]),
                optional_part(paths["plate_sidecar"]),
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
        "print_process": extract_print_process(settings, nozzle_diameter=result["nozzle_diameter"]),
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
            metadata = dict(document["metadata"])
            settings = document.get("settings")
            metadata["print_process"] = extract_print_process(
                settings if isinstance(settings, dict) else {},
                nozzle_diameter=metadata.get("nozzle_diameter"),
            )
            result.append(metadata)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return result


def load_template(template_id: str) -> dict[str, Any]:
    """Load saved settings with source slicer identity. / 加载配置及来源切片软件标识。"""
    path = _path(template_id)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        settings, metadata = document["settings"], document["metadata"]
        if not isinstance(settings, dict) or not isinstance(metadata, dict):
            raise TypeError("Saved 3MF template settings and metadata must be objects")
        return _settings_with_source(settings, metadata)
    except (ValueError, KeyError, TypeError) as error:
        raise InvalidSavedTemplateError(
            "The saved 3MF template is damaged. Import the original template again."
        ) from error


def _first_setting_value(raw: object) -> object:
    if isinstance(raw, (list, tuple)):
        return raw[0] if raw else None
    return raw


def _template_nozzle_mm(settings: Mapping[str, Any], nozzle_diameter: object) -> float:
    raw = _first_setting_value(settings.get("nozzle_diameter"))
    if raw is None:
        raw = _first_setting_value(nozzle_diameter)
    if raw is None:
        return 0.4
    text = str(raw).strip().lower().removesuffix("mm").strip()
    try:
        parsed = float(text)
    except (TypeError, ValueError):
        return 0.4
    if not math.isfinite(parsed) or parsed <= 0.0:
        return 0.4
    return parsed


def _parse_percent_setting(raw: object) -> float | None:
    value = _first_setting_value(raw)
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    had_percent = text.endswith("%")
    if had_percent:
        text = text[:-1].strip()
    try:
        parsed = float(text)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed <= 0.0:
        return None
    if not had_percent and parsed <= 1.0:
        parsed *= 100.0
    return round(parsed, 3)


def _parse_length_mm_setting(raw: object, nozzle_mm: float) -> float | None:
    value = _first_setting_value(raw)
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    try:
        if text.endswith("%"):
            pct = float(text[:-1].strip())
            if not math.isfinite(pct) or pct <= 0.0:
                return None
            return round(nozzle_mm * pct / 100.0, 4)
        parsed = float(text.removesuffix("mm").strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed <= 0.0:
        return None
    return round(parsed, 4)


def extract_print_process(
    settings: Mapping[str, Any] | None,
    *,
    nozzle_diameter: object = None,
) -> dict[str, Any]:
    """Parse optional first-layer process knobs from saved or imported template settings."""
    data = settings if isinstance(settings, Mapping) else {}
    nozzle_mm = _template_nozzle_mm(data, nozzle_diameter)
    wall_raw = _first_setting_value(data.get("wall_generator"))
    wall_text = str(wall_raw or "arachne").strip().lower()
    wall_generator = "classic" if wall_text in {"classic", "classicwall", "classic_wall"} else "arachne"
    initial_width = _parse_length_mm_setting(data.get("initial_layer_line_width"), nozzle_mm)
    if initial_width is None:
        initial_width = _parse_length_mm_setting(data.get("line_width"), nozzle_mm)
    return {
        "wall_generator": wall_generator,
        "initial_layer_line_width_mm": initial_width,
        "min_feature_size_pct": _parse_percent_setting(data.get("min_feature_size")),
        "min_bead_width_pct": _parse_percent_setting(data.get("min_bead_width")),
    }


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


def template_export_process_settings(
    params: Mapping[str, Any], *, slicer: str, backing_height_mm: float | None = None,
    plan: ExportPlan | None = None,
) -> dict:
    from core.print_layers import resolve_export_plan, resolve_vector_line_width_mm
    from utils.slicer_3mf_support import DEFAULT_EXPORT_SETTINGS, export_process_settings

    if plan is None:
        plan = resolve_export_plan(params if backing_height_mm is None else {**params, "bambu_base_height_mm": backing_height_mm})
    width = None
    if not plan.surface and str(params.get("modeling_mode")) == "vector":
        from core.native_svg_adapter import svg_vector_requires_raster_compositing
        if not svg_vector_requires_raster_compositing(params.get("image_path"), "vector"):
            width = resolve_vector_line_width_mm(params.get("nozzle_size"))
    return export_process_settings(slicer, DEFAULT_EXPORT_SETTINGS, plan.layer_settings(vector_line_width=width), plan.backing.density)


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
        "top_shell_layers", "top_surface_pattern", "bottom_shell_layers", "sparse_infill_density",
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
