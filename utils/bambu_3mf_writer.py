"""Native slicer 3MF writer with historical Bambu import compatibility.

FatCat composes native project metadata; Neroued writes geometry and metadata
in one package. New callers use ``utils.slicer_3mf_writer``.
FatCat 合成原生项目元数据，Neroued 将几何与元数据单次写包。
新调用方使用 ``utils.slicer_3mf_writer``。
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, replace
from datetime import date
import io
import math
import os
import time
import uuid
from xml.etree import ElementTree
import zipfile
import json
import copy
from pathlib import Path
from typing import TYPE_CHECKING, Any, List, Dict, Mapping, Optional, Sequence, cast
import numpy as np
from PIL import Image
from fatcat_metadata_neroued import (
    apply_root_model_metadata as _apply_root_model_metadata,
    apply_metadata_components as _apply_metadata_components,
)

if TYPE_CHECKING:
    import trimesh
    import neroued_3mf as n3mf

from api.structured_logging import get_logger
from core.errors import CoatingLayerHeightError, ExternalSpoolSelectionError
from core.export_materials import resolve_preview_color_for_slot as _resolve_preview_color_for_slot_name
from core.lumina_3mf_metadata import (
    LUMINA_MATERIALS_INTERNAL_PATH,
    LUMINA_MATERIALS_MEDIA_TYPE,
    LUMINA_MATERIALS_PART_PATH,
    MaterialExportIdentity,
    MaterialIdentityConflictError,
    NativeSlotFields,
    SlotMetadata,
    ValidationError,
    build_lumina_materials_v2_bytes,
    is_safe_ref_id,
    normalize_hex_colour,
    normalize_nfc,
    sanitize_safe_label,
)
from core.mesh_export_parts import (
    MeshExportPartRange,
    get_mesh_export_part_ranges,
    mesh_export_parts_are_conditional,
)
from core.print_layers import (
    BackingProcess, COATING_HEIGHT_STEP_MM, MAX_COATING_HEIGHT_MM,
    MAX_LAYER_HEIGHT_NOZZLE_RATIO, MIN_COATING_HEIGHT_MM,
    compatible_backing_layer_height_mm as _resolve_compatible_base_layer_height_mm,
)
from core.backing_infill import (
    get_viewing_surface_solid_z_ranges,
    resolve_effective_backing_infill_density_percent,
)
from core.wipe_tower_placement import (
    Rect,
    WIPE_TOWER_MANUAL_WARNING_CODE,
    WipeTowerPlacementResult,
    solve_wipe_tower_placement,
)
from utils.bambu_3mf_cover import (
    CoverPngBundle,
    CoverThumbnailBuilder,
    PlatePreviewRenderer,
    build_empty_plate_preview,
    build_plate_small_preview,
)
from utils.slicer_3mf_metadata import complete_native_metadata
from utils.slicer_3mf_support import (
    complete_anycubic_purge_volumes,
    DEFAULT_EXPORT_SETTINGS, export_process_settings,
    resolve_export_device as _resolve_export_device,
    build_wipe_tower_placement_request as _build_wipe_tower_placement_request,
    build_wipe_tower_patch_settings as _build_wipe_tower_patch_settings,
    build_wipe_tower_placement_metadata_payload as _build_wipe_tower_placement_metadata_payload,
)
from utils.fatcat_metadata import (
    ComponentInputs,
    MetadataTarget,
    ModelMetadataRequest,
    PlateSummaryInput,
    ProjectComposition,
    ProjectLayout,
    build_builtin_project_settings_request,
    build_model_metadata_request,
    apply_p3c_hotend_mapping,
    external_spool_filament_map,
    compose_builtin_project_settings,
    compose_model_metadata,
    compose_project_settings,
    metadata_resource_specs,
    native_project_source_catalog,
    native_source_for_target,
    process_setting_aliases,
    select_metadata_target,
    select_user_template_metadata_target,
    patch_wipe_tower,
    read_project_layout,
    has_machine_layer_minimum,
    register_machine_layer_minimum,
    read_project_material_slots,
    read_placement_warnings,
    serialize_layer_config_ranges,
    template_import_parts,
    template_projection_error,
    validate_template_hardware,
)


log = get_logger(__name__)

# Lazy import: avoid loading the native 3MF extension until export is requested.
_n3mf = None
_COATING_Z_TOLERANCE_MM = 1e-7

_LayerHeightRange = tuple[float, float, float]


def _get_n3mf():
    global _n3mf
    if _n3mf is None:
        import neroued_3mf as _n

        _n3mf = _n
    return _n3mf


_VALID_LAYER_CONFIG_FACES = frozenset({"up", "down", "double"})


@dataclass(frozen=True)
class _MeshExportEntry:
    """Internal 3MF mesh export descriptor.

    内部 3MF 网格导出描述。

    Attributes:
        mesh: Trimesh geometry to export. (待导出的 Trimesh 几何体)
        object_name: Unique object name stored in the 3MF object list.
            (写入 3MF 对象列表的唯一对象名)
        material_name: Shared material/slot name used for global filament tables.
            (用于全局耗材表的共享材料或槽位名)
        color_rgb: RGB tuple for the shared material. (共享材料的 RGB 颜色)
        part_range: Optional lazy view into one independently closed mesh leaf.
            (可选的独立闭合网格叶子延迟切片范围)
        contact_repair_ranges: Canonical shell ranges used only for bounded
            writer-domain contact separation. (仅用于有界写出域接触分离的规范
            壳体范围)
    """

    mesh: trimesh.Trimesh
    object_name: str
    material_name: str
    color_rgb: tuple[int, int, int]
    part_range: MeshExportPartRange | None = None
    contact_repair_ranges: tuple[MeshExportPartRange, ...] = ()


def _expand_mesh_export_entries(
    *,
    mesh: trimesh.Trimesh,
    object_name: str,
    material_name: str,
    color_rgb: tuple[int, int, int],
) -> list[_MeshExportEntry]:
    """Expose independently closed leaves without copying parent vertices.

    将合并网格中的独立闭合分片展开为 3MF 叶子对象，同时复用父网格顶点。
    """

    part_ranges = get_mesh_export_part_ranges(mesh)
    if not part_ranges:
        return [
            _MeshExportEntry(
                mesh=mesh,
                object_name=object_name,
                material_name=material_name,
                color_rgb=color_rgb,
            )
        ]

    if mesh_export_parts_are_conditional(mesh):
        return [
            _MeshExportEntry(
                mesh=mesh,
                object_name=object_name,
                material_name=material_name,
                color_rgb=color_rgb,
                contact_repair_ranges=part_ranges,
            )
        ]

    source_faces = np.asarray(getattr(mesh, "faces", None))
    expanded: list[_MeshExportEntry] = []
    for index, part in enumerate(part_ranges, start=1):
        source_part_faces = source_faces[part.face_start : part.face_stop]
        if (
            np.any(source_part_faces < part.vertex_start)
            or np.any(source_part_faces >= part.vertex_stop)
        ):
            raise ValueError("3MF mesh part references vertices outside its range")
        leaf_name = (
            object_name
            if len(part_ranges) == 1
            else f"{object_name}__part_{index}"
        )
        expanded.append(
            _MeshExportEntry(
                mesh=mesh,
                object_name=leaf_name,
                material_name=material_name,
                color_rgb=color_rgb,
                part_range=part,
            )
        )
    return expanded


def _mesh_rows_are_finite(values: np.ndarray) -> bool:
    for start in range(0, len(values), 65_536):
        if not np.all(np.isfinite(values[start:start + 65_536])):
            return False
    return True


def _mesh_indices_are_within(values: np.ndarray, minimum: int, maximum: int) -> bool:
    for start in range(0, len(values), 65_536):
        chunk = values[start:start + 65_536]
        if np.any(chunk < minimum) or np.any(chunk >= maximum):
            return False
    return True


def _materialize_n3mf_mesh_view_arrays(
    mesh: object,
    *,
    part_range: MeshExportPartRange | None = None,
    contact_repair_ranges: tuple[MeshExportPartRange, ...] = (),
) -> tuple[np.ndarray, np.ndarray]:
    """Materialize and validate the exact arrays consumed by the 3MF writer.
    只生成一次并校验 3MF 写入器实际消费的数组。
    """

    from core.vector_mesh_spill import copy_mesh_array

    source_vertices = np.asarray(getattr(mesh, "vertices", None))
    source_faces = np.asarray(getattr(mesh, "faces", None))
    if (
        source_vertices.ndim != 2
        or source_vertices.shape[1:] != (3,)
        or len(source_vertices) == 0
        or source_faces.ndim != 2
        or source_faces.shape[1:] != (3,)
        or len(source_faces) == 0
    ):
        raise ValueError("3MF mesh arrays must be non-empty Nx3 arrays")
    if not _mesh_rows_are_finite(source_vertices):
        raise ValueError("3MF mesh vertices must be finite")
    if not _mesh_indices_are_within(source_faces, 0, len(source_vertices)):
        raise ValueError("3MF mesh face index is out of range")
    if len(source_vertices) > np.iinfo(np.uint32).max:
        raise ValueError("3MF mesh exceeds uint32 vertex indices")

    export_vertices = source_vertices
    export_faces = source_faces
    face_offset = 0
    if part_range is not None and contact_repair_ranges:
        raise ValueError("3MF mesh cannot combine part slicing and contact repair")
    if part_range is not None:
        if (
            part_range.vertex_start < 0
            or part_range.face_start < 0
            or part_range.vertex_stop > len(source_vertices)
            or part_range.face_stop > len(source_faces)
            or part_range.vertex_stop <= part_range.vertex_start
            or part_range.face_stop <= part_range.face_start
        ):
            raise ValueError("3MF mesh part range is out of bounds")
        export_vertices = source_vertices[
            part_range.vertex_start : part_range.vertex_stop
        ]
        source_part_faces = source_faces[
            part_range.face_start : part_range.face_stop
        ]
        if not _mesh_indices_are_within(
            source_part_faces, part_range.vertex_start, part_range.vertex_stop,
        ):
            raise ValueError("3MF mesh part references vertices outside its range")
        export_faces = source_part_faces
        face_offset = part_range.vertex_start
    elif contact_repair_ranges:
        from core.mesh_writer_domain import (
            prepare_indexed_shells_for_float32_export,
        )

        export_vertices, export_faces = prepare_indexed_shells_for_float32_export(
            mesh,
            contact_repair_ranges,
        )

    vertices = copy_mesh_array(export_vertices, np.dtype(np.float32))
    faces = copy_mesh_array(export_faces, np.dtype(np.uint32), offset=face_offset)
    if not _mesh_rows_are_finite(vertices):
        raise ValueError(
            "3MF mesh vertices must remain finite after float32 conversion"
        )
    vertices.setflags(write=False)
    faces.setflags(write=False)
    return vertices, faces


def _queue_n3mf_mesh_object(
    *,
    builder: object,
    entry: _MeshExportEntry,
    material_group_id: int,
    material_index: int,
    retained_views: list[tuple[np.ndarray, np.ndarray]],
) -> int:
    """Queue one mesh through zero-copy arrays when the binding supports it."""

    vertices, faces = _materialize_n3mf_mesh_view_arrays(
        entry.mesh,
        part_range=entry.part_range,
        contact_repair_ranges=entry.contact_repair_ranges,
    )
    add_zero_copy = getattr(builder, "add_mesh_object_zero_copy", None)
    if not callable(add_zero_copy):
        raise RuntimeError(
            "neroued-3mf must provide add_mesh_object_zero_copy"
        )
    object_id = add_zero_copy(
        entry.object_name,
        vertices,
        faces,
        material_group_id,
        material_index,
    )
    retained_views.append((vertices, faces))
    return int(object_id)


def build_layer_config_ranges_data(
    *,
    base_height_mm: float,
    color_height_mm: float,
    nozzle_mm: float,
    face: str,
    fine_layer_height_mm: float = 0.08,
    initial_layer_height_mm: float | None = None,
    min_layer_height_mm: float | None = None,
    max_layer_height_mm: float | None = None,
    object_id: int = 1,
    enable_base_layer_height_modifier: bool = True,
    backing_infill_density_percent: int = 100,
    solid_depth_mm: float | None = None,
    coating_layer_ranges: tuple[_LayerHeightRange, ...] = (),
    backing_planes_mm: tuple[float, ...] = (),
) -> dict[str, Any] | None:
    """Calculate object-height process overrides without choosing XML fields.
    计算对象高度工艺区间，不在业务计算层决定 XML 字段格式。

    Args:
        base_height_mm (float): Backing/base thickness in millimetres.
            （底板厚度，单位为毫米）
        color_height_mm (float): Colored-region thickness in millimetres.
            （彩色区域厚度，单位为毫米）
        nozzle_mm (float): Nozzle diameter in millimetres.
            （喷嘴直径，单位为毫米）
        face (str): Face orientation selector: "up", "down", or "double".
            （朝向选择器："up"、"down" 或 "double"）
        fine_layer_height_mm (float): Fine printing layer height in millimetres.
            （细层高打印层高，单位为毫米）
        initial_layer_height_mm (float | None): Actual slicer first-layer height.
            Required when the backing starts at the build plate; an unknown
            value safely skips that modifier.（切片器实际首层层高；背板从热床
            开始时必须提供，未知时安全跳过该修改器）
        min_layer_height_mm (float | None): Optional printer minimum layer height.
            （打印机允许的可选最小层高）
        max_layer_height_mm (float | None): Optional printer maximum layer height.
            （打印机允许的可选最大层高）
        object_id (int): One-based model-object index used by the slicer.
            （切片器使用的模型对象序号，从 1 开始）
        enable_base_layer_height_modifier (bool): Whether to add the existing
            coarse backing layer-height override.（是否添加既有的底板粗层高覆盖）
        backing_infill_density_percent (int): Requested global backing infill
            density. Values below 100 add protected 100-percent ranges next to
            viewing surfaces when deeper backing remains sparse.
            （请求的全局底板填充率；低于 100 时，在仍有深层稀疏底板的前提下，
            为观赏面附近添加 100% 保护区间。）
        solid_depth_mm (float | None): Optional protected backing depth;
            ``None`` reads ``PrinterConfig.VIEWING_SURFACE_SOLID_DEPTH_MM``.
            （可选的受保护底板深度；``None`` 读取项目配置。）
        coating_layer_ranges: Native layer heights over actual film and transition intervals.

    Returns:
        dict[str, Any] | None: Model index and ordered height ranges, or
            ``None`` when the current geometry/settings require no overrides.
            （返回模型序号与有序层高区间；当前几何/设置无需覆盖时返回 ``None``。）

    Raises:
        ValueError: If numeric inputs cannot be converted to floats.
            （当数值输入无法转换为浮点数时抛出）
    """
    base_height = float(base_height_mm)
    color_height = float(color_height_mm)
    nozzle = float(nozzle_mm)
    fine_layer_height = float(fine_layer_height_mm)
    initial_layer_height = (
        None
        if initial_layer_height_mm is None
        else float(initial_layer_height_mm)
    )
    normalized_face = str(face).strip().lower()

    if base_height <= 0 and not coating_layer_ranges:
        return None
    if color_height < 0 or nozzle <= 0:
        return None
    if normalized_face not in _VALID_LAYER_CONFIG_FACES:
        return None

    overrides: list[tuple[float, float, dict[str, float | int | bool]]] = []
    coarse_lh = None
    if base_height > 0 and enable_base_layer_height_modifier and normalized_face != "double":
        coarse_min_z = 0.0 if normalized_face == "up" else color_height
        coarse_max_z = coarse_min_z + base_height
        has_valid_initial_layer = (
            initial_layer_height is not None
            and math.isfinite(initial_layer_height)
            and initial_layer_height > 0
        )
        if coarse_min_z > 0 or has_valid_initial_layer:
            first_layer_overlap = (
                max(0.0, min(float(initial_layer_height), coarse_max_z) - coarse_min_z)
                if has_valid_initial_layer else 0.0
            )
            coarse_lh = _resolve_compatible_base_layer_height_mm(
                base_height_mm=base_height,
                nozzle_mm=nozzle,
                fine_layer_height_mm=fine_layer_height,
                fixed_first_layer_height_mm=first_layer_overlap,
                backing_planes_mm=backing_planes_mm,
                min_layer_height_mm=min_layer_height_mm,
                max_layer_height_mm=max_layer_height_mm,
            )
            if coarse_lh is not None:
                overrides.append(
                    (
                        coarse_min_z,
                        coarse_max_z,
                        {
                            "use_default_extruder": True,
                            "layer_height_mm": coarse_lh,
                        },
                    )
                )

    effective_density = resolve_effective_backing_infill_density_percent(
        backing_infill_density_percent,
        base_height_mm=base_height,
        face=normalized_face,
        solid_depth_mm=solid_depth_mm,
    )
    if effective_density < 100:
        for min_z, max_z in get_viewing_surface_solid_z_ranges(
            base_height_mm=base_height,
            color_height_mm=color_height,
            face=normalized_face,
            solid_depth_mm=solid_depth_mm,
        ):
            # Protect the complete layer intersecting the density boundary.
            # Changing process settings mid-layer can also shift the optical stack.
            if normalized_face == "up" and initial_layer_height is not None:
                step = coarse_lh or fine_layer_height
                if min_z < initial_layer_height:
                    min_z = 0.0
                elif step > 0:
                    steps = math.floor((min_z - initial_layer_height) / step + 1e-8)
                    min_z = round(initial_layer_height + steps * step, 9)
            elif normalized_face == "down" and fine_layer_height > 0:
                step = coarse_lh or fine_layer_height
                steps = math.ceil((max_z - color_height) / step - 1e-8)
                max_z = min(color_height + base_height, round(color_height + steps * step, 9))
            overrides.append(
                (min_z, max_z, {"infill_density_percent": 100})
            )

    overrides.extend(
        (min_z, max_z, {"layer_height_mm": height})
        for min_z, max_z, height in coating_layer_ranges
    )

    segments = _split_layer_config_overrides(overrides)
    if not segments:
        return None

    return {
        "model_index": int(object_id),
        "ranges": [
            {
                "min_z": min_z,
                "max_z": max_z,
                **business_fields,
            }
            for min_z, max_z, business_fields in segments
        ],
    }


def build_layer_config_ranges_xml(
    *,
    base_height_mm: float,
    color_height_mm: float,
    nozzle_mm: float,
    face: str,
    fine_layer_height_mm: float = 0.08,
    initial_layer_height_mm: float | None = None,
    min_layer_height_mm: float | None = None,
    max_layer_height_mm: float | None = None,
    object_id: int = 1,
    enable_base_layer_height_modifier: bool = True,
    backing_infill_density_percent: int = 100,
    solid_depth_mm: float | None = None,
) -> bytes | None:
    """Serialize shared layer-range geometry through Fat Cat.
    将共享业务计算得到的层高区间交给 Fat Cat 序列化。
    """

    data = build_layer_config_ranges_data(
        base_height_mm=base_height_mm,
        color_height_mm=color_height_mm,
        nozzle_mm=nozzle_mm,
        face=face,
        fine_layer_height_mm=fine_layer_height_mm,
        initial_layer_height_mm=initial_layer_height_mm,
        min_layer_height_mm=min_layer_height_mm,
        max_layer_height_mm=max_layer_height_mm,
        object_id=object_id,
        enable_base_layer_height_modifier=enable_base_layer_height_modifier,
        backing_infill_density_percent=backing_infill_density_percent,
        solid_depth_mm=solid_depth_mm,
    )
    if data is None:
        return None
    return serialize_layer_config_ranges(data, fine_layer_height_mm).encode("utf-8")


def _split_layer_config_overrides(
    overrides: list[tuple[float, float, dict[str, float | int | bool]]],
) -> list[tuple[float, float, dict[str, float | int | bool]]]:
    """Split overlapping Z overrides into deterministic non-overlapping ranges."""
    valid_overrides = [
        (float(start), float(end), dict(options))
        for start, end, options in overrides
        if end > start + 1e-9 and options
    ]
    if not valid_overrides:
        return []
    boundaries = sorted(
        {boundary for start, end, _options in valid_overrides for boundary in (start, end)}
    )
    segments: list[tuple[float, float, dict[str, float | int | bool]]] = []
    for start, end in zip(boundaries, boundaries[1:]):
        if end <= start + 1e-9:
            continue
        active_options: dict[str, float | int | bool] = {}
        for override_start, override_end, options in valid_overrides:
            if start >= override_start - 1e-9 and end <= override_end + 1e-9:
                active_options.update(options)
        if not active_options:
            continue
        if (
            segments
            and abs(segments[-1][1] - start) <= 1e-9
            and segments[-1][2] == active_options
        ):
            previous_start, _previous_end, previous_options = segments[-1]
            segments[-1] = (previous_start, end, previous_options)
        else:
            segments.append((start, end, active_options))
    return segments


def load_export_project_settings(
    printer_id: str,
    slicer: str = "BambuStudio",
    nozzle_size: Optional[str | float] = None,
    device_profile_id: Optional[str] = None,
    *,
    custom_3mf_template_id: Optional[str] = None,
    prepare_materials: bool = True,
) -> dict:
    """Resolve export settings from FatCat or a saved user project.

    从 Fat Cat 精确原生来源或用户保存的项目模板读取配置。

    Built-in targets use the installed Fat Cat source catalog; user templates
    keep their own project fields and are checked against native hardware facts.
    内置目标使用已安装 Fat Cat 来源目录；用户模板保留其项目字段，
    并按原生硬件事实校验。
    """

    from config import normalize_slicer_software_id
    from utils.fatcat_metadata import (
        build_builtin_project_settings_request,
        compose_builtin_project_settings,
        native_source_for_target,
    )

    selected_nozzle_size = nozzle_size
    if selected_nozzle_size is None and device_profile_id:
        from core.machine_registry import (
            load_machine_registry,
            resolve_machine_registry_root,
        )

        registry_path = resolve_machine_registry_root() / "registry.json"
        selected_nozzle_size = load_machine_registry(registry_path).get_device_profile(
            device_profile_id
        ).nozzle_size
    if selected_nozzle_size is None:
        selected_nozzle_size = "0.4"

    target = select_metadata_target(
        slicer=slicer,
        printer_id=printer_id,
        nozzle_size=selected_nozzle_size,
        device_profile_id=device_profile_id,
        build_plate_id=None,
    )
    source = native_source_for_target(target)
    if custom_3mf_template_id:
        from core.custom_3mf_templates import load_template
        from core.template_material_mapping import prepare_template_for_export

        template = load_template(custom_3mf_template_id)
        source_slicer = template.pop("_lumina_template_slicer")
        expected = dict(source.get("hardware_settings") or {})
        if target.slicer_id == "PrusaSlicer":
            # Native structured hardware is validated by FatCat against its
            # exact config, rather than a flattened nozzle/bed summary.
            native = compose_builtin_project_settings(
                build_builtin_project_settings_request({}, [{
                    "name": "PLA", "colour": "#808080", "material_type": "PLA",
                }], target=target)
            )
            expected = json.loads(native["project_settings_json"])
        if not expected:
            raise ValueError("Fat Cat source has no hardware facts for template validation")
        validate_template_hardware(
            template,
            expected,
            source_slicer,
            normalize_slicer_software_id(slicer),
        )
        return prepare_template_for_export(template, target=target) if prepare_materials else template

    request = build_builtin_project_settings_request(
        {}, [{"name": "PLA", "colour": "#808080", "material_type": "PLA"}],
        target=target,
    )
    composed = compose_builtin_project_settings(request)
    project_json = composed.get("project_settings_json")
    if not isinstance(project_json, str):
        raise RuntimeError("Fat Cat did not return built-in project settings JSON")
    try:
        return json.loads(project_json)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Fat Cat returned invalid built-in project settings JSON") from exc


@dataclass(frozen=True)
class _QueuedMeshes:
    """Queued IDs and the zero-copy arrays retained until the file is written."""

    object_ids: list[int]
    material_indexes: list[int]
    retained_mesh_views: list[tuple[np.ndarray, np.ndarray]]


@dataclass(frozen=True)
class _SingleExportProject:
    """One composed project and its final geometry placement."""

    settings: dict[str, Any]
    composition: ProjectComposition
    layout: ProjectLayout
    placement: WipeTowerPlacementResult | None
    build_translation: tuple[float, float, float]
    coating_layers: _CoatingLayerPlan | None


@dataclass(frozen=True)
class _CoatingRegions:
    thickness_mm: float
    on_build_plate: bool
    top_intervals_mm: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class _CoatingAlignmentConflict:
    """One stepped-roof coating endpoint that cannot align within nozzle limits."""

    roof_start_z_mm: float
    target_end_z_mm: float
    scheduled_end_z_mm: float
    deviation_mm: float


@dataclass(frozen=True)
class _CoatingLayerPlan:
    ranges: tuple[_LayerHeightRange, ...]
    finest_layer_height_mm: float
    conflicts: tuple[_CoatingAlignmentConflict, ...] = ()
    recommended_thicknesses_mm: tuple[float, ...] = ()
    requested_thickness_mm: float = 0.0


def _describe_coating_regions(
    scene: trimesh.Scene, thickness_mm: float, face: str,
) -> _CoatingRegions | None:
    """Read each local film roof from the upward-facing horizontal mesh facets."""
    coating = scene.geometry.get("Coating") if thickness_mm > 0 else None
    if coating is None:
        return None
    face = str(face).strip().lower()
    origin = scene.bounds[0, 2]
    bottom = face in {"down", "double"} and abs(coating.bounds[0, 2] - origin) < _COATING_Z_TOLERANCE_MM
    roof_tops: set[float] = set()
    if face in {"up", "double"}:
        # Avoid materializing the full triangle array for a detailed relief.
        batch_size = 65_536
        for start in range(0, len(coating.faces), batch_size):
            triangles = coating.vertices[coating.faces[start:start + batch_size]]
            z = triangles[:, :, 2]
            horizontal = np.ptp(z, axis=1) < _COATING_Z_TOLERANCE_MM
            facets = triangles[horizontal]
            first = facets[:, 1, :2] - facets[:, 0, :2]
            second = facets[:, 2, :2] - facets[:, 0, :2]
            upward = first[:, 0] * second[:, 1] > first[:, 1] * second[:, 0]
            heights = facets[upward, 0, 2] - origin
            roof_tops.update(map(float, np.unique(np.round(heights, 7))))
    top_intervals = tuple(
        (round(top - thickness_mm, 7), top)
        for top in sorted(roof_tops)
        if not bottom or top > thickness_mm + _COATING_Z_TOLERANCE_MM
    )
    return _CoatingRegions(thickness_mm, bottom, top_intervals) if bottom or top_intervals else None


def _fit_coating_layer_height(
    span: float, minimum: float, maximum: float, preferred: float,
) -> float | None:
    """Use whole preferred layers where possible; otherwise fit a printable subdivision."""
    tolerance = _COATING_Z_TOLERANCE_MM
    if span + tolerance < minimum:
        return None
    if minimum <= preferred <= maximum + tolerance and math.isclose(
        span, round(span / preferred) * preferred, abs_tol=tolerance,
    ):
        return preferred
    count = max(1, math.ceil((span - tolerance) / maximum))
    height = round(span / count, 9)
    return height if height >= minimum - tolerance else None


def _fit_bottom_coating_layer_height(
    thickness: float, minimum: float, maximum: float, main: float,
) -> float | None:
    """Prefer a single build-plate coating layer when thicker than main and printable."""
    tolerance = _COATING_Z_TOLERANCE_MM
    if (
        thickness > main + tolerance
        and minimum - tolerance <= thickness <= maximum + tolerance
    ):
        return round(thickness, 9)
    return _fit_coating_layer_height(thickness, minimum, maximum, main)


def _scheduled_top_boundaries(
    origin: float,
    top_end: float,
    ranges: list[_LayerHeightRange],
    main: float,
) -> list[float]:
    """Return ordered slicer Z boundaries across [origin, top_end]."""
    tolerance = _COATING_Z_TOLERANCE_MM
    boundaries = [round(origin, 7)]
    z = origin
    while z < top_end - tolerance:
        sample_z = z + tolerance
        step = next((h for lo, hi, h in ranges if lo <= sample_z < hi), main)
        if step <= tolerance:
            break
        z = round(z + step, 7)
        boundaries.append(z)
    return boundaries


def _plan_top_coating_ranges(
    intervals: tuple[tuple[float, float], ...],
    *,
    main: float,
    minimum: float,
    maximum: float,
    top_layer: float,
) -> tuple[list[_LayerHeightRange], tuple[_CoatingAlignmentConflict, ...]]:
    if not intervals:
        return [], ()
    origin = intervals[0][0]
    top_start, top_end = intervals[-1]
    tolerance = _COATING_Z_TOLERANCE_MM
    ranges: list[_LayerHeightRange] = []
    unaligned: list[tuple[float, float]] = []
    for roof_start, end in intervals[:-1]:
        if end >= top_start - tolerance:
            break
        # Each film starts on an authored body plane. Split the body layer
        # containing the film's end and resume the original grid immediately.
        layer_index = math.floor((end - origin + tolerance) / main)
        lower = round(origin + layer_index * main, 7)
        upper = round(lower + main, 7)
        if abs(end - lower) <= tolerance or abs(upper - end) <= tolerance:
            continue
        before = _fit_coating_layer_height(end - lower, minimum, maximum, main)
        after = _fit_coating_layer_height(upper - end, minimum, maximum, main)
        if before is not None and after is not None:
            ranges.extend(((lower, end, before), (end, upper, after)))
        else:
            unaligned.append((roof_start, end))

    # Above the last body plane, only film endpoints determine the divisions.
    # A pair of endpoints closer than the minimum cannot both be cut exactly.
    # Keep a printable span through that roof and preserve the highest endpoint.
    start = top_start
    remaining_layer = top_layer
    for roof_start, end in intervals[:-1]:
        if end <= top_start + tolerance or end >= top_end - tolerance:
            continue
        if abs(end - start) <= tolerance:
            continue
        height = _fit_coating_layer_height(end - start, minimum, maximum, top_layer)
        tail = _fit_coating_layer_height(top_end - end, minimum, maximum, top_layer)
        if height is not None and tail is not None:
            ranges.append((start, end, height))
            start, remaining_layer = end, tail
        else:
            unaligned.append((roof_start, end))
    ranges.append((start, top_end, remaining_layer))

    if not unaligned:
        return ranges, ()

    boundaries = _scheduled_top_boundaries(origin, top_end, ranges, main)
    conflicts: list[_CoatingAlignmentConflict] = []
    for roof_start, target_end in unaligned:
        scheduled_end = boundaries[-1]
        for z_lo, z_hi in zip(boundaries, boundaries[1:]):
            if z_lo - tolerance <= target_end <= z_hi + tolerance:
                midpoint = (z_lo + z_hi) / 2.0
                scheduled_end = z_hi if target_end >= midpoint - tolerance else z_lo
                break
        conflicts.append(
            _CoatingAlignmentConflict(
                roof_start_z_mm=round(roof_start, 7),
                target_end_z_mm=round(target_end, 7),
                scheduled_end_z_mm=round(scheduled_end, 7),
                deviation_mm=round(scheduled_end - target_end, 7),
            )
        )
    return ranges, tuple(conflicts)


def _recommend_exact_coating_thicknesses(
    intervals: tuple[tuple[float, float], ...],
    *,
    requested_thickness: float,
    main: float,
    minimum: float,
    maximum: float,
) -> tuple[float, ...]:
    """Return grid coating thicknesses that align every stepped roof exactly."""
    roof_starts = tuple(start for start, _ in intervals)
    min_tick = round(MIN_COATING_HEIGHT_MM / COATING_HEIGHT_STEP_MM)
    max_tick = round(MAX_COATING_HEIGHT_MM / COATING_HEIGHT_STEP_MM)
    exact: list[float] = []
    for tick in range(min_tick, max_tick + 1):
        candidate = round(tick * COATING_HEIGHT_STEP_MM, 7)
        candidate_top = _fit_coating_layer_height(candidate, minimum, maximum, main)
        if candidate_top is None:
            continue
        candidate_intervals = tuple((start, round(start + candidate, 7)) for start in roof_starts)
        _, candidate_conflicts = _plan_top_coating_ranges(
            candidate_intervals,
            main=main,
            minimum=minimum,
            maximum=maximum,
            top_layer=candidate_top,
        )
        if not candidate_conflicts:
            exact.append(candidate)
    exact.sort(key=lambda value: (round(abs(value - requested_thickness), 7), value))
    return tuple(exact)


def _allow_authored_layer_height(
    settings: dict[str, Any], height: float, layout: ProjectLayout, slicer_id: str,
) -> None:
    """Keep this project's layer lookup minimum compatible with its authored planes."""
    minima = settings.get("min_layer_height")
    minimum_changed = False
    if isinstance(minima, list):
        for index, value in enumerate(minima):
            try:
                if not 0 < float(value) <= height:
                    minima[index] = f"{height:g}"
                    minimum_changed = True
            except (TypeError, ValueError):
                continue
    elif isinstance(minima, (float, int)):
        settings["min_layer_height"] = min(minima or height, height)
        minimum_changed = settings["min_layer_height"] != minima
    elif minima is None and slicer_id in {"BambuStudio", "OrcaSlicer"}:
        settings["min_layer_height"] = [f"{height:g}"] * len(layout["nozzle_diameters"])
    if minimum_changed or slicer_id != "AnycubicSlicerNext":
        register_machine_layer_minimum(settings, slicer_id=slicer_id)


def _align_project_coating_layers(
    project: dict[str, Any],
    layout: ProjectLayout,
    coating: _CoatingRegions,
    *,
    slicer_id: str,
    nozzle_mm: float,
) -> _CoatingLayerPlan:
    """Author a native layer schedule while keeping the requested film geometry."""
    main = layout["layer_height"]
    thickness = coating.thickness_mm
    native_max = layout["max_layer_height"]
    max_height = min(nozzle_mm * MAX_LAYER_HEIGHT_NOZZLE_RATIO, native_max or math.inf)
    minimum = min(MIN_COATING_HEIGHT_MM, main, layout["min_layer_height"] or MIN_COATING_HEIGHT_MM)
    layer_height = _fit_coating_layer_height(thickness, minimum, max_height, main)
    if layer_height is None:
        raise CoatingLayerHeightError(
            "当前喷嘴无法按请求的厚度切出镀层，请调整喷嘴或镀层厚度。 / "
            "The selected nozzle cannot slice this coating thickness. Change the nozzle or coating thickness."
        )

    native_settings = project
    if slicer_id == "PrusaSlicer" and project.get("config_containers"):
        native_settings = project["config_containers"][0]["configuration"]["print_settings"]
    ranges, conflicts = _plan_top_coating_ranges(
        coating.top_intervals_mm, main=main, minimum=minimum, maximum=max_height, top_layer=layer_height,
    )
    recommended = (
        _recommend_exact_coating_thicknesses(
            coating.top_intervals_mm,
            requested_thickness=thickness,
            main=main,
            minimum=minimum,
            maximum=max_height,
        )
        if conflicts
        else ()
    )
    if conflicts:
        log.warning(
            "Stepped top coating has unaligned local roof endpoints within nozzle layer limits",
            extra={
                "event": "coating_stepped_roof_alignment_conflict",
                "requested_thickness_mm": thickness,
                "main_layer_height_mm": main,
                "min_layer_height_mm": minimum,
                "max_layer_height_mm": max_height,
                "nozzle_mm": nozzle_mm,
                "conflicts": [
                    {
                        "roof_start_z_mm": c.roof_start_z_mm,
                        "target_end_z_mm": c.target_end_z_mm,
                        "scheduled_end_z_mm": c.scheduled_end_z_mm,
                        "deviation_mm": c.deviation_mm,
                    }
                    for c in conflicts
                ],
                "recommended_thicknesses_mm": list(recommended),
            },
        )
    bottom_layer_height = layer_height
    if coating.on_build_plate:
        bottom_layer_height = (
            _fit_bottom_coating_layer_height(thickness, minimum, max_height, main)
            or layer_height
        )
        first_key = process_setting_aliases(slicer_id).get("initial_layer_height", "initial_layer_height")
        native_settings[first_key] = (
            {"is_percent": False, "value": bottom_layer_height}
            if native_settings is not project else f"{bottom_layer_height:g}"
        )
        # The project already fixes the first film layer. Only subsequent
        # non-default layers in that same film need an object range.
        if (
            thickness > bottom_layer_height + _COATING_Z_TOLERANCE_MM
            and not math.isclose(bottom_layer_height, main)
        ):
            ranges.insert(0, (0.0, thickness, bottom_layer_height))

    range_minimum = min((height for _, _, height in ranges), default=main)
    finest = min(range_minimum, bottom_layer_height) if coating.on_build_plate else range_minimum
    if finest < main:
        _allow_authored_layer_height(native_settings, finest, layout, slicer_id)
    return _CoatingLayerPlan(
        tuple(ranges),
        finest,
        conflicts=conflicts,
        recommended_thicknesses_mm=recommended,
        requested_thickness_mm=thickness,
    )


class Slicer3MFWriter:
    """Write geometry with FatCat's selected native slicer metadata.
    将几何与 FatCat 提供的目标切片软件原生元数据单次写包。

    ``BambuStudio3MFWriter`` remains an alias for caller compatibility. FatCat
    selects native metadata and core/Production layout; Neroued writes the
    archive once. Lumina supplies meshes, materials and placement facts.
    历史类名作为兼容别名保留；FatCat 选择原生元数据及几何布局，
    Neroued 单次写包，Lumina 提供网格、材料选择和摆放事实。
    """

    DEFAULT_SETTINGS = DEFAULT_EXPORT_SETTINGS

    def __init__(
        self,
        output_path: str,
        settings: Optional[Dict] = None,
        color_mode: str = "4-Color",
        printer_id: str = "bambu-h2d",
        slicer: str = "BambuStudio",
        nozzle_size: Optional[str | float] = None,
        watermark: str = "LuminaStudio",
        *,
        enable_base_layer_height_modifier: bool = True,
        enable_wipe_tower_auto_placement: bool = True,
        enable_relief: bool = False,
        base_height_mm: float = 0.0,
        color_height_mm: float = 0.0,
        face_orientation: str = "down",
        backing_infill_density_percent: int = 100,
        cover_source: "str | bytes | Image.Image | None" = None,
        device_profile_id: Optional[str] = None,
        build_plate_id: Optional[str] = None,
        preserve_template_filament_slots: Optional[bool] = None,
        custom_3mf_template_id: Optional[str] = None,
        material_types: Mapping[str, str | None] | None = None,
        native_filament_profiles: Mapping[str, str] | None = None,
        external_spool_material: str | None = None,
        coating_regions: _CoatingRegions | None = None,
        backing_planes_mm: tuple[float, ...] = (),
        metadata_date: date | None = None,
        metadata_title: str | None = None,
        plate_z_boundaries_um: Sequence[int] | None = None,
        material_export_identities: Mapping[str, MaterialExportIdentity] | Sequence[tuple[str, MaterialExportIdentity]] | None = None,
        embed_lumina_materials_metadata: bool = True,
        include_private_material_profiles: bool = False,
        lumina_materials_mode: str = "planar_single_plate",
        lumina_materials_dir: str | None = None,
        lumina_materials_live_verify: bool = False,
    ) -> None:
        """Initialize a writer for an exact native target or saved user project.
        初始化使用精确原生目标或已保存用户项目的 3MF 写入器。

        Args:
            output_path (str): Output .3mf file path. (输出 .3mf 文件路径)
            settings (Optional[Dict]): Custom print settings overrides. (自定义打印设置覆盖)
            color_mode (str): Color mode ('4-Color', '6-Color', '8-Color', 'BW'). (颜色模式)
            printer_id (str): Lumina printer identifier, default 'bambu-h2d'. (Lumina 打印机标识)
            slicer (str): Slicer software identifier, default 'BambuStudio'. (切片器标识)
            nozzle_size (Optional[str | float]): Exact selected nozzle identity.
                (所选喷嘴的精确身份)
            watermark (str): Watermark text embedded in the 3MF ZIP structure. (嵌入 3MF ZIP 结构的水印文本)
            enable_base_layer_height_modifier (bool): Whether to emit coarse backing layer ranges.
                （是否输出底板粗层高区间。）
            enable_wipe_tower_auto_placement (bool): Whether to adapt the model and
                wipe-tower layout to the selected build area.（是否按所选打印区域自动
                调整模型与擦料塔的摆放和擦料塔尺寸。）
            enable_relief (bool): Relief keeps the local coating layer ranges and
                skips the uniform backing override.（浮雕保留局部镀层的层高区间，
                跳过全局底板覆盖。）
            base_height_mm (float): Backing/base thickness used for coarse layer-height override.
                （用于粗层高覆盖的底板厚度）
            color_height_mm (float): Colored-region thickness used to place the override range.
                （用于定位覆盖区间的彩色区域厚度）
            face_orientation (str): Base orientation selector; invalid values fall back to "down".
                （底板朝向；非法值静默回退到 "down"）
            backing_infill_density_percent (int): Requested deep-backing infill
                percentage. Thin backing is promoted to 100 percent and deeper
                backing receives protected solid ranges next to viewing surfaces.
                （请求的深层底板填充百分比；薄底板会提升为 100%，较深底板会在
                观赏面附近写入实心保护区间。）
            cover_source: Cover thumbnail image source. ``None`` keeps silent
                cover placeholders; plate/top/pick previews use mesh geometry. ``str`` is
                treated as a filesystem path; ``bytes`` as encoded image bytes;
                ``PIL.Image.Image`` as a decoded image. Decode failures fall
                back to placeholder bytes plus one WARNING log per export.
                （封面缩略图图像源；``None`` 走静默占位）
            device_profile_id (Optional[str]): Slicer-scoped generated registry
                device profile ID used to select native machine metadata.
                （切片软件维度的注册表设备配置 ID，用于选择原生机型元数据）
            preserve_template_filament_slots (Optional[bool]): Compatibility
                option controlling whether native project arrays keep their source
                slot count. ``None`` keeps the existing automatic behavior;
                ``False`` trims arrays to the selected palette.（兼容参数，用于控制
                是否保留原生项目的来源槽数；``None`` 保持现有自动行为，``False`` 按
                已选调色板裁剪；声明固定物理槽数的目标始终保留原生容量。）
            custom_3mf_template_id: Successfully loaded user template selects
                preserved tuning instead of target-native material defaults.
                成功加载的用户模板使用保留调校模式，不套用原生耗材默认值。
            material_types: Source material choices keyed by project material
                name. None retains the existing choice for legacy inputs;
                explicit types take precedence over display names. User templates
                preserve their own settings.（按项目材料名提供来源类型；None
                沿用旧输入的既有选择，明确类型优先于显示名；用户模板保留调校。）
        """
        from config import normalize_slicer_software_id

        self.output_path = output_path
        self.objects: list[_MeshExportEntry] = []
        self.coating_layer_plan: _CoatingLayerPlan | None = None
        self.color_mode = color_mode
        self.printer_id = printer_id
        self.slicer = normalize_slicer_software_id(slicer)
        self._material_types = dict(material_types or {})
        self.external_spool_material = external_spool_material
        self._native_filament_profiles = dict(native_filament_profiles or {})
        self.enable_relief = bool(enable_relief)
        self._material_export_identities: dict[str, MaterialExportIdentity] = {}
        self.embed_lumina_materials_metadata = bool(
            embed_lumina_materials_metadata and not self.enable_relief
        )
        self.include_private_material_profiles = bool(include_private_material_profiles)
        self.lumina_materials_mode = str(lumina_materials_mode or "planar_single_plate")
        self.lumina_materials_dir = lumina_materials_dir
        self.lumina_materials_live_verify = bool(
            lumina_materials_live_verify or lumina_materials_dir is not None
        )
        self.last_lumina_materials_status: dict[str, Any] | None = None
        if self.embed_lumina_materials_metadata and material_export_identities is not None:
            pairs = (
                material_export_identities.items()
                if isinstance(material_export_identities, Mapping)
                else material_export_identities
            )
            for mat_name, mat_identity in pairs:
                if mat_identity is not None:
                    _register_material_identity(
                        self._material_export_identities,
                        str(mat_name),
                        mat_identity,
                    )
        self.device_profile_id = str(device_profile_id or "").strip() or None
        self.build_plate_id = str(build_plate_id or "").strip() or None
        (
            self.nozzle_size,
            self._registry_device_profile,
            self._registry_build_plate,
        ) = _resolve_export_device(
            printer_id=self.printer_id,
            slicer=self.slicer,
            nozzle_size=nozzle_size,
            device_profile_id=self.device_profile_id,
            build_plate_id=self.build_plate_id,
        )
        self.watermark = watermark
        self.coating_regions = coating_regions
        self.backing_planes_mm = backing_planes_mm
        self.enable_wipe_tower_auto_placement = bool(
            enable_wipe_tower_auto_placement
        )
        self.base_height_mm = float(base_height_mm)
        self.color_height_mm = float(color_height_mm)
        normalized_face_orientation = str(face_orientation).strip().lower()
        if normalized_face_orientation not in _VALID_LAYER_CONFIG_FACES:
            normalized_face_orientation = "down"
        self.face_orientation = normalized_face_orientation
        backing = BackingProcess.resolve(
            backing_infill_density_percent, self.base_height_mm, self.face_orientation,
            relief=self.enable_relief, layer_modifier=bool(enable_base_layer_height_modifier),
        )
        self.enable_base_layer_height_modifier = backing.layer_modifier
        self.requested_backing_infill_density_percent = backing.requested_density
        self.effective_backing_infill_density_percent = backing.density
        from core.plate_z_plan import PlateZPlanError, validate_plate_z_boundaries, plate_z_process_settings

        self.plate_z_boundaries_um = (
            validate_plate_z_boundaries(plate_z_boundaries_um)
            if plate_z_boundaries_um is not None
            else None
        )
        if self.plate_z_boundaries_um is not None:
            if self.enable_relief or self.effective_backing_infill_density_percent != 100:
                raise PlateZPlanError("Explicit plate Z export currently requires flat, solid backing.")
            required_settings = plate_z_process_settings(self.plate_z_boundaries_um)
            requested_settings = dict(settings or {})
            for key, value in requested_settings.items():
                canonical_key = "initial_layer_height" if key == "initial_layer_print_height" else key
                if canonical_key in required_settings and value is not None:
                    if not math.isclose(float(value), float(required_settings[canonical_key]), abs_tol=1e-9):
                        raise PlateZPlanError(f"Process setting {key} conflicts with the explicit plate Z plan.")
            settings = {**requested_settings, **required_settings}
        self.settings = export_process_settings(
            self.slicer, self.DEFAULT_SETTINGS, settings, self.effective_backing_infill_density_percent,
        )
        self._project_slot_names: list[str] = []
        self._project_preview_colors: dict | None = None
        self._source_slot_indices: dict[str, int] = {}
        self.cover_source: "str | bytes | Image.Image | None" = cover_source
        self.metadata_date = metadata_date
        self.metadata_title = metadata_title
        self.cover_bundle: Optional[CoverPngBundle] = None
        self.preserve_template_filament_slots = preserve_template_filament_slots
        self._custom_template = (
            load_export_project_settings(
                self.printer_id, self.slicer, self.nozzle_size, self.device_profile_id,
                custom_3mf_template_id=custom_3mf_template_id,
            ) if custom_3mf_template_id else None
        )
        self._template_build_plate: dict[str, str] | None = None
        self._resolve_custom_template_build_plate()
        self._wipe_tower_placement_cache: WipeTowerPlacementResult | None = None

    def _resolve_custom_template_build_plate(self) -> None:
        """Keep a native single-plate override unless the caller reselects it."""
        if (
            self._custom_template is None or self.build_plate_id is not None
        ):
            return
        from core.custom_3mf_templates import imported_template_build_plate

        self._template_build_plate = imported_template_build_plate(self._custom_template, self._select_metadata_target())

    def add_mesh(self, mesh: trimesh.Trimesh, name: str, color_rgb: tuple):
        """Add a mesh object to the scene.
        将网格对象添加到场景中。

        Args:
            mesh: Trimesh object
            name: Object name (e.g., "White", "Cyan", "Magenta")
            color_rgb: RGB color tuple (0-255)
        """
        if mesh is None:
            raise ValueError(f"[BAMBU_3MF] Cannot add mesh '{name}': mesh is None")

        vertices = getattr(mesh, "vertices", None)
        faces = getattr(mesh, "faces", None)
        v_count = len(vertices) if vertices is not None else 0
        f_count = len(faces) if faces is not None else 0
        if v_count == 0 or f_count == 0:
            raise ValueError(f"[BAMBU_3MF] Cannot add mesh '{name}': empty geometry (v={v_count}, f={f_count})")

        metadata = getattr(mesh, "metadata", {}) or {}
        material_name = str(metadata.get("bambu_material_name") or name)
        if self.embed_lumina_materials_metadata:
            mesh_identity = metadata.get("lumina_material_identity")
            if isinstance(mesh_identity, MaterialExportIdentity):
                _register_material_identity(
                    self._material_export_identities,
                    material_name,
                    mesh_identity,
                )
        self.objects.extend(
            _expand_mesh_export_entries(
                mesh=mesh,
                object_name=name,
                material_name=material_name,
                color_rgb=cast(tuple[int, int, int], tuple(int(channel) for channel in color_rgb[:3])),
            )
        )
        self._wipe_tower_placement_cache = None

    def _set_project_palette(
        self, slot_names: list[str], preview_colors: Dict,
        source_slot_indices: Mapping[str, int] | None = None,
    ) -> None:
        """Configure the project-wide palette used for exported metadata.

        配置导出元数据使用的项目级完整调色板。
        """

        self._project_slot_names = [str(name) for name in slot_names if str(name)]
        self._project_preview_colors = dict(preview_colors or {})
        self._source_slot_indices = dict(source_slot_indices or {})
        self._wipe_tower_placement_cache = None

    def _build_object_material_palette(self) -> tuple[list[tuple[str, tuple[int, int, int]]], dict[str, int]]:
        """Build the compact material palette from queued mesh objects only.

        从待导出的网格对象中构建仅包含实际对象的紧凑材料调色板。
        """

        palette: list[tuple[str, tuple[int, int, int]]] = []
        name_to_index: dict[str, int] = {}
        for entry in self.objects:
            if entry.material_name in name_to_index:
                continue
            name_to_index[entry.material_name] = len(palette)
            palette.append((entry.material_name, entry.color_rgb))
        return palette, name_to_index

    def _build_material_palette(self) -> tuple[list[tuple[str, tuple[int, int, int]]], dict[str, int]]:
        """Build the shared export palette for meshes and project metadata.

        构建用于网格与项目元数据的共享导出调色板。

        Returns:
            tuple[list[tuple[str, tuple[int, int, int]]], dict[str, int]]:
                Ordered shared-material palette and material-name to palette-index map.
                （有序共享材料调色板，以及材料名到调色板索引的映射）
        """

        object_palette, _ = self._build_object_material_palette()
        if not self._project_slot_names:
            return object_palette, {
                material_name: idx for idx, (material_name, _) in enumerate(object_palette)
            }

        palette: list[tuple[str, tuple[int, int, int]]] = []
        name_to_index: dict[str, int] = {}
        preview_colors = self._project_preview_colors or {}
        for slot_index, slot_name in enumerate(self._project_slot_names):
            if slot_name in name_to_index:
                if slot_name == self.external_spool_material:
                    raise ExternalSpoolSelectionError(f"External spool material {slot_name!r} matches multiple exported slots.")
                continue
            color_rgb, _ = _resolve_preview_color_for_slot_name(
                slot_name=slot_name,
                slot_index=slot_index,
                preview_colors=preview_colors,
                palette_index_is_authoritative=True,
            )
            name_to_index[slot_name] = len(palette)
            palette.append((slot_name, color_rgb))

        for material_name, color_rgb in object_palette:
            if material_name in name_to_index:
                continue
            name_to_index[material_name] = len(palette)
            palette.append((material_name, color_rgb))
        return palette, name_to_index

    def _select_metadata_target(self) -> MetadataTarget:
        """Select the shared Fat Cat route once for this export.

        为本次导出统一选择 Fat Cat 元数据目标。
        """

        if self._custom_template is not None:
            target = select_user_template_metadata_target(
                slicer=self.slicer,
                build_plate_id=self.build_plate_id,
            )
        else:
            target = select_metadata_target(
                slicer=self.slicer,
                printer_id=self.printer_id,
                nozzle_size=self.nozzle_size,
                device_profile_id=self.device_profile_id,
                build_plate_id=self.build_plate_id,
            )
        if self._template_build_plate is not None:
            return replace(target, build_plate_uid=self._template_build_plate["build_plate_uid"])
        return target

    def _build_fatcat_project_request(
        self,
        material_palette: list[tuple[str, tuple[int, int, int]]],
        target: MetadataTarget,
    ) -> dict[str, Any]:
        """Pass the selected source facts to Fat Cat's project policy.

        向 Fat Cat 传递已选来源事实，由 C++ 选择硬件、材料和槽位策略。
        """
        source_slot_colours = {
            str(index): "#{:02X}{:02X}{:02X}".format(*colour)
            for index, (_name, colour) in enumerate(material_palette)
        }
        slot_mode = (
            "auto" if self.preserve_template_filament_slots is None
            else "preserve" if self.preserve_template_filament_slots else "compact"
        )
        # Only Prusa's aggregate catalog owns a native-capacity slot policy.
        # Other catalogs resolve every machine's profiles; an export must not
        # depend on files belonging to unrelated printers.
        slot_policy = (
            native_project_source_catalog(target.slicer_id).get("filament_slot_policy")
            if target.slicer_id == "PrusaSlicer" else None
        )
        if slot_policy == "preserve_native_capacity":
            slot_mode = "preserve"
        if self._custom_template is not None:
            from core.custom_3mf_templates import build_template_project_request

            profile = self._registry_device_profile
            return build_template_project_request(
                self._custom_template,
                [{"name": name, "colour": source_slot_colours[str(index)],
                  "material_type": self._material_types.get(name)}
                 for index, (name, _colour) in enumerate(material_palette)],
                target=target, filament_slot_mode=slot_mode,
                source_slot_indices=self._source_slot_indices,
                process_settings=self.settings,
                source_profile={
                    "registry": profile is not None,
                    "brand": getattr(profile, "brand", ""),
                    "display_name": getattr(profile, "display_name", ""),
                    "slicer_id": self.slicer,
                },
                override_build_plate=self.build_plate_id is not None or self._template_build_plate is not None,
            )

        from core.machine_process_overlay import build_lumina_process_settings

        materials = [
            {
                "name": name,
                "colour": f"#{red:02X}{green:02X}{blue:02X}",
                "material_type": self._material_types.get(name),
                "native_filament_profile_name": self._native_filament_profiles.get(name),
            }
            for name, (red, green, blue) in material_palette
        ]
        request = build_builtin_project_settings_request(
            build_lumina_process_settings(
                self.settings, nozzle_size=self.nozzle_size, slicer_id=self.slicer,
                aliases=process_setting_aliases(self.slicer),
            ),
            materials,
            target=target,
            filament_slot_mode=slot_mode,
            source_slot_colours=source_slot_colours,
        )
        if self.build_plate_id is not None:
            request["build_plate_uid"] = target.build_plate_uid
        return request

    def export(self) -> str:
        """Export all meshes as the selected slicer's native 3MF project.
        将所有网格导出为所选切片软件的原生 3MF 工程。

        Returns:
            str: Path to the exported 3MF file
        """
        if len(self.objects) == 0:
            raise ValueError("[BAMBU_3MF] Refusing to export 3MF: no mesh objects were added")

        log.debug(
            "Exporting Bambu 3MF",
            extra={
                "event": "bambu_3mf_export_started",
                "path": self.output_path,
                "object_count": len(self.objects),
                "color_mode": self.color_mode,
                "printer_id": self.printer_id,
                "slicer": self.slicer,
                "nozzle_size": self.nozzle_size,
            },
        )
        _exp_t0 = time.perf_counter()

        _get_n3mf()
        material_palette, material_indices = self._build_material_palette()
        metadata_target = self._select_metadata_target()
        project_request = self._build_fatcat_project_request(
            material_palette, metadata_target,
        )
        if self._custom_template is not None:
            base_project = {
                key: value for key, value in self._get_base_config_template().items()
                if not key.startswith("_lumina_template_")
            }
        else:
            base_project = None

        builder = self._create_document_builder()
        geometry = self._queue_meshes(builder, material_palette, material_indices)
        project = self._prepare_export_project(base_project, project_request)
        assembly_id = self._add_geometry_layout(builder, geometry.object_ids, project)
        model_request = self._build_export_model_request(
            metadata_target, assembly_id, geometry, material_palette, project,
        )
        fatcat_resource_bytes = self._build_resource_bytes(project, model_request)
        model_request["resource_roles"] = list(fatcat_resource_bytes)
        enamel_ids = {
            str(part_id) for part_id, entry in zip(geometry.object_ids, self.objects)
            if self.slicer == "BambuStudio" and entry.mesh.metadata.get("lumina_print_role") == "optical_enamel"
        }
        if self.slicer == "BambuStudio" and any(
            entry.mesh.metadata.get("lumina_print_role") in {"empty_lineart_wire", "custom_empty_wire", "custom_flat_wire"}
            for entry in self.objects
        ):
            project.settings["wall_generator"] = "classic"
        if enamel_ids:
            # Every optical layer is supported by the preceding layer. Bambu's
            # floating-shell heuristic misclassifies sub-nozzle pigment islands.
            project.settings["detect_floating_vertical_shell"] = "0"
            # Resolve the interfaces in dense structural artwork. Single-bead
            # turns retain the native Arachne path simplification.
            precision = [entry.mesh.metadata["optical_slice_resolution_mm"] for entry in self.objects
                         if "optical_slice_resolution_mm" in entry.mesh.metadata]
            if precision:
                project.settings["resolution"] = str(min(float(project.settings.get("resolution", .012)), *precision))
        # Preserve sub-micron separations where the optical meshes request them.
        radii = [entry.mesh.metadata["optical_slice_closing_radius_mm"] for entry in self.objects
                 if "optical_slice_closing_radius_mm" in entry.mesh.metadata]
        if radii:
            project.settings["slice_closing_radius"] = str(min(float(project.settings.get("slice_closing_radius", .049)), *radii))
        try:
            model_metadata = compose_model_metadata(project.settings, model_request)
        except (ValueError, RuntimeError) as exc:
            if self._custom_template is None:
                raise
            raise template_projection_error(self._custom_template, project_request, exc, "model_settings.config") from exc
        complete_native_metadata(
            model_metadata, model_request, fatcat_resource_bytes, output_path=self.output_path,
            metadata_date=self.metadata_date, title=self.metadata_title,
        )
        if enamel_ids:
            # Solid infill owns the optical layers. A perimeter around each
            # ink pixel introduces sub-nozzle Arachne return strokes.
            settings_part = next(part for part in model_metadata["parts"]
                                 if part["path"].lstrip("/") == "Metadata/model_settings.config")
            root = ElementTree.fromstring(settings_part["content"])
            for volume in root.findall(".//part"):
                if volume.get("id") in enamel_ids:
                    ElementTree.SubElement(volume, "metadata", key="wall_loops", value="0")
            settings_part["content"] = ElementTree.tostring(root, encoding="unicode")
        if project.coating_layers and project.coating_layers.conflicts:
            _attach_coating_alignment_metadata_part(
                model_metadata,
                json.dumps(
                    _build_coating_alignment_metadata_payload(project.coating_layers),
                    ensure_ascii=False,
                ),
            )
        self._maybe_attach_lumina_materials_metadata(
            model_metadata=model_metadata,
            project_settings=project.settings,
            material_palette=material_palette,
        )
        root_model = model_metadata.get("root_model")
        if not isinstance(root_model, dict):
            raise RuntimeError(
                "Fat Cat C++ model composer returned no root model metadata"
            )
        if (
            self.embed_lumina_materials_metadata
            and not self.enable_relief
            and self._material_export_identities
            and self.lumina_materials_live_verify
        ):
            from config import MATERIALS_DIR
            from core.material_lut_synthesis import refresh_material_export_identity_live
            from core.single_stage.material_sync import _MaterialSyncRefreshFileLock

            lock_root = Path(self.lumina_materials_dir or MATERIALS_DIR)
            lock_cm = (
                _MaterialSyncRefreshFileLock(lock_root)
                if lock_root.is_dir()
                else contextlib.nullcontext()
            )
            with lock_cm:
                self._material_export_identities = {
                    slot_name: refresh_material_export_identity_live(
                        identity,
                        materials_dir=self.lumina_materials_dir,
                    )
                    for slot_name, identity in self._material_export_identities.items()
                }
                self._build_and_attach_lumina_materials_metadata(
                    model_metadata=model_metadata,
                    project_settings=project.settings,
                    material_palette=material_palette,
                    replace_existing=True,
                )
                _apply_root_model_metadata(builder, root_model)
                _apply_metadata_components(builder, model_metadata, fatcat_resource_bytes)

                # geometry retains every zero-copy array through the final native write.
                self._write_document(builder)
        else:
            _apply_root_model_metadata(builder, root_model)
            _apply_metadata_components(builder, model_metadata, fatcat_resource_bytes)

            # geometry retains every zero-copy array through the final native write.
            self._write_document(builder)

        log.debug(
            "Bambu 3MF export completed",
            extra={
                "event": "bambu_3mf_export_completed",
                "path": self.output_path,
                "object_count": len(self.objects),
                "duration_ms": round((time.perf_counter() - _exp_t0) * 1000, 3),
            },
        )
        return self.output_path

    def _maybe_attach_lumina_materials_metadata(
        self,
        *,
        model_metadata: dict[str, Any],
        project_settings: Mapping[str, Any],
        material_palette: list[tuple[str, tuple[int, int, int]]],
    ) -> None:
        """Build and attach Metadata/lumina_materials.json v2 for single-plate planar exports."""
        self._build_and_attach_lumina_materials_metadata(
            model_metadata=model_metadata,
            project_settings=project_settings,
            material_palette=material_palette,
            replace_existing=False,
        )

    def _build_and_attach_lumina_materials_metadata(
        self,
        *,
        model_metadata: dict[str, Any],
        project_settings: Mapping[str, Any],
        material_palette: list[tuple[str, tuple[int, int, int]]],
        replace_existing: bool = False,
    ) -> None:
        """Build and attach (or atomically replace) Metadata/lumina_materials.json v2."""
        if replace_existing:
            parts = model_metadata.get("parts")
            if isinstance(parts, list):
                model_metadata["parts"] = [
                    part
                    for part in parts
                    if not (
                        isinstance(part, Mapping)
                        and str(part.get("path") or "").lstrip("/").lower()
                        == LUMINA_MATERIALS_PART_PATH.lower()
                    )
                ]
        if (
            not self.embed_lumina_materials_metadata
            or self.enable_relief
            or not self._material_export_identities
        ):
            return

        slot_count = _determine_native_slot_count(project_settings)
        if slot_count <= 0:
            return

        resolved_identities = _apply_cross_slot_monotonic_denials(
            self._material_export_identities
        )
        slot_entries: list[SlotMetadata] = []
        for slot_index_0based, (material_name, _rgb) in enumerate(material_palette):
            if slot_index_0based >= slot_count:
                break
            identity = resolved_identities.get(material_name)
            if identity is None:
                continue
            native = _extract_native_slot_fields(project_settings, slot_index_0based)
            if native.is_empty():
                continue
            ref = identity.to_material_ref()
            if ref is not None and (
                not is_safe_ref_id(ref.material_id)
                or not is_safe_ref_id(ref.revision_id)
            ):
                log.warning(
                    "Omitted unsafe material ref for slot %d without rewriting ID",
                    slot_index_0based + 1,
                    extra={
                        "event": "bambu_3mf_lumina_material_ref_omitted",
                        "path": self.output_path,
                        "slot_1based": slot_index_0based + 1,
                        "reason": "unsafe_ref_id",
                    },
                )
                ref = None
            profile = (
                identity.profile
                if identity.profile is not None
                and not identity.profile_export_denied
                and (identity.allow_profile_export or self.include_private_material_profiles)
                else None
            )
            if ref is None and profile is None:
                continue
            slot_entries.append(
                SlotMetadata(
                    slot_1based=slot_index_0based + 1,
                    role="physical",
                    native=native,
                    ref=ref,
                    profile=profile,
                    label=sanitize_safe_label(identity.display_label),
                )
            )

        if not slot_entries:
            self.last_lumina_materials_status = {
                "status": "omitted",
                "reason": "no_writable_slots",
            }
            log.debug(
                "Omitted Metadata/lumina_materials.json: no writable slots",
                extra={
                    "event": "bambu_3mf_lumina_materials_omitted",
                    "path": self.output_path,
                    "reason": "no_writable_slots",
                },
            )
            return

        try:
            build_result = build_lumina_materials_v2_bytes(
                mode=self.lumina_materials_mode,
                slot_count=slot_count,
                slots=slot_entries,
            )
        except ValidationError as exc:
            # Non-conflict unwriteable extension metadata degrades cleanly so native 3MF export succeeds.
            reason = f"validation_error:{exc.code}"
            self.last_lumina_materials_status = {
                "status": "omitted",
                "reason": reason,
                "detail": str(exc),
            }
            log.warning(
                "Omitted Metadata/lumina_materials.json due to validation error; preserving native 3MF export",
                extra={
                    "event": "bambu_3mf_lumina_materials_omitted",
                    "path": self.output_path,
                    "reason": reason,
                    "detail": str(exc),
                },
            )
            return

        if build_result.payload_bytes is None:
            reason = str(build_result.omitted_reason or "unknown")
            self.last_lumina_materials_status = {
                "status": "omitted",
                "reason": reason,
                "degraded_steps": list(build_result.degraded_steps),
            }
            log.warning(
                "Omitted Metadata/lumina_materials.json",
                extra={
                    "event": "bambu_3mf_lumina_materials_omitted",
                    "path": self.output_path,
                    "reason": reason,
                    "degraded_steps": list(build_result.degraded_steps),
                },
            )
            return

        if build_result.degraded_steps:
            self.last_lumina_materials_status = {
                "status": "attached_degraded",
                "degraded_steps": list(build_result.degraded_steps),
            }
            log.info(
                "Attached degraded Metadata/lumina_materials.json",
                extra={
                    "event": "bambu_3mf_lumina_materials_degraded",
                    "path": self.output_path,
                    "degraded_steps": list(build_result.degraded_steps),
                },
            )
        else:
            self.last_lumina_materials_status = {
                "status": "attached",
                "degraded_steps": [],
            }

        _attach_lumina_materials_metadata_part(
            model_metadata,
            build_result.payload_bytes.decode("utf-8"),
        )

    @staticmethod
    def _create_document_builder() -> n3mf.DocumentBuilder:
        """Create and validate the installed Production builder."""
        n3mf = _get_n3mf()
        builder = n3mf.DocumentBuilder()
        builder.set_unit(n3mf.Unit.Millimeter)
        builder.set_language("en-US")

        required_production_methods = (
            "add_custom_relationship",
            "enable_production",
            "plan_production_layout",
            "set_production_build_uuid",
            "set_production_assembly_uuid",
            "set_object_uuid",
            "set_component_uuid",
            "set_component_transform",
        )
        missing_production_methods = [
            name
            for name in required_production_methods
            if not hasattr(builder, name)
        ]
        if missing_production_methods:
            raise RuntimeError(
                "Fat Cat requires neroued-3mf Production layout and UUID APIs: "
                + ", ".join(missing_production_methods)
            )

        return builder

    def _queue_meshes(
        self, builder: n3mf.DocumentBuilder,
        material_palette: list[tuple[str, tuple[int, int, int]]],
        material_indices: dict[str, int],
    ) -> _QueuedMeshes:
        """Register one shared palette and retain the queued geometry."""
        n3mf = _get_n3mf()
        materials = [
            n3mf.BaseMaterial(name, n3mf.Color(rgb[0], rgb[1], rgb[2]))
            for name, rgb in material_palette
        ]
        mat_group_id = builder.add_base_material_group(materials)

        object_ids: list[int] = []
        material_index_by_object: list[int] = []
        retained_mesh_views: list[tuple[np.ndarray, np.ndarray]] = []
        for entry in self.objects:
            material_index = material_indices[entry.material_name]
            obj_id = _queue_n3mf_mesh_object(
                builder=builder,
                entry=entry,
                material_group_id=mat_group_id,
                material_index=material_index,
                retained_views=retained_mesh_views,
            )
            object_ids.append(obj_id)
            material_index_by_object.append(material_index)

        return _QueuedMeshes(object_ids, material_index_by_object, retained_mesh_views)

    def _prepare_export_project(
        self, base_project: Mapping[str, Any] | None, project_request: Mapping[str, Any],
    ) -> _SingleExportProject:
        """Compose once and apply the calculated placement to that project."""
        composed_project = (
            compose_project_settings(base_project, project_request)
            if base_project is not None
            else compose_builtin_project_settings(project_request)
        )
        project_json = composed_project.get("project_settings_json")
        if not isinstance(project_json, str):
            raise RuntimeError(
                "Fat Cat C++ project composer returned no project settings JSON"
            )
        try:
            final_project = json.loads(project_json)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                "Fat Cat C++ project composer returned invalid project JSON"
            ) from exc
        if base_project is None:
            from core.machine_process_overlay import align_native_initial_layer_infill_width

            # FatCat preserves this native preset field outside its override contract.
            align_native_initial_layer_infill_width(final_project, self.nozzle_size)

        # Layout consumes the exact project produced by the one C++ compose
        # call.  The placement result is then patched through Fat Cat's
        # existing explicit tower-field API instead of composing the whole
        # project a second time.
        complete_anycubic_purge_volumes(final_project, self.slicer)
        project_layout = read_project_layout(final_project, slicer_id=self.slicer)
        fine = project_layout["layer_height"]
        first = project_layout["initial_layer_height"]
        maximum = min(
            float(self.nozzle_size) * MAX_LAYER_HEIGHT_NOZZLE_RATIO,
            project_layout["max_layer_height"] or math.inf,
        )
        if fine > maximum + 1e-8:
            raise ValueError(
                f"光学层高 {fine:g} mm 超过当前喷嘴上限 {maximum:g} mm。 / "
                f"Optical layer height {fine:g} mm exceeds the selected nozzle limit of {maximum:g} mm."
            )
        reset_first = first is not None and first > maximum + 1e-8
        minimum = min(fine, first) if first and first > 0 else fine
        lower_minimum = project_layout["min_layer_height"] is not None and minimum < project_layout["min_layer_height"]
        if reset_first or lower_minimum:
            native_settings = final_project
            if self.slicer == "PrusaSlicer" and final_project.get("config_containers"):
                native_settings = final_project["config_containers"][0]["configuration"]["print_settings"]
            if reset_first:
                key = process_setting_aliases(self.slicer).get("initial_layer_height", "initial_layer_height")
                native_settings[key] = (
                    {"is_percent": False, "value": fine} if native_settings is not final_project else f"{fine:g}"
                )
            if lower_minimum:
                _allow_authored_layer_height(native_settings, minimum, project_layout, self.slicer)
            project_layout = read_project_layout(final_project, slicer_id=self.slicer)
        coating_layers = None
        if self.coating_regions is not None:
            coating_layers = _align_project_coating_layers(
                final_project, project_layout, self.coating_regions,
                slicer_id=self.slicer, nozzle_mm=float(self.nozzle_size),
            )
            project_layout = read_project_layout(final_project, slicer_id=self.slicer)
        self.coating_layer_plan = coating_layers
        effective_settings = composed_project["effective_settings"]
        placement = self._get_wipe_tower_placement(
            effective_settings=effective_settings,
            project_layout=project_layout,
            coating_layer_height_mm=coating_layers.finest_layer_height_mm if coating_layers else None,
        )
        # Patching tower fields preserves the bed and layer facts reused below.
        tower_changes = (
            _build_wipe_tower_patch_settings(placement)
            if self.enable_wipe_tower_auto_placement else {}
        )
        if tower_changes:
            final_project = patch_wipe_tower(
                final_project, tower_changes,
                composed_project["wipe_tower_dialect"], slicer_id=self.slicer,
            )
        build_item_properties = composed_project.get("build_item_properties")
        if not isinstance(build_item_properties, dict) or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in build_item_properties.items()
        ):
            raise RuntimeError(
                "Fat Cat C++ project composer returned invalid build-item properties"
            )
        build_translation = self._get_build_item_translation(
            effective_settings=effective_settings,
            precomputed_placement=placement,
            placement_was_computed=True,
            project_layout=project_layout,
        )
        return _SingleExportProject(
            final_project, composed_project, project_layout, placement, build_translation,
            coating_layers,
        )

    def _add_geometry_layout(
        self, builder: n3mf.DocumentBuilder, object_ids: list[int],
        project: _SingleExportProject,
    ) -> int:
        """Create the FatCat-selected core or Production assembly."""
        n3mf = _get_n3mf()
        metadata_defaults = project.composition["metadata_defaults"]
        build_item_properties = project.composition["build_item_properties"]
        build_translation = project.build_translation
        if metadata_defaults.get("geometry_layout") == "core":
            assembly_id = builder.add_component_object(
                Path(self.output_path).stem,
                [n3mf.Component(object_id, n3mf.Transform.identity()) for object_id in object_ids],
            )
            builder.add_build_item(
                assembly_id, n3mf.Transform.translation(*build_translation),
                attributes=build_item_properties,
            )
        else:
            for obj_id in object_ids:
                builder.set_object_uuid(obj_id, str(uuid.uuid4()))
                builder.set_component_uuid(obj_id, str(uuid.uuid4()))
                builder.set_component_transform(obj_id, n3mf.Transform.identity())
            builder.enable_production(n3mf.Transform.translation(*build_translation))
            builder.set_production_merge_objects(True)
            builder.set_production_build_uuid(str(uuid.uuid4()))
            builder.set_production_assembly_uuid(str(uuid.uuid4()))
            for index, object_id in enumerate(object_ids):
                builder.add_build_item(
                    object_id, uuid=str(uuid.uuid4()) if index == 0 else "",
                    attributes=build_item_properties,
                )
            plan = builder.plan_production_layout()
            planned_object_ids = tuple(
                int(item.object_id) for item in plan.external_objects
            )
            if planned_object_ids != tuple(object_ids):
                raise RuntimeError("Fat Cat writer layout plan does not match queued object IDs")
            assembly_id = int(plan.assembly_id)
        return assembly_id

    def _build_export_model_request(
        self, metadata_target: MetadataTarget, assembly_id: int, geometry: _QueuedMeshes,
        material_palette: list[tuple[str, tuple[int, int, int]]],
        project: _SingleExportProject,
    ) -> ModelMetadataRequest:
        """Describe queued geometry and the product-owned component inputs."""
        metadata_defaults = project.composition["metadata_defaults"]
        model_request = build_model_metadata_request(
            target=metadata_target,
            assembly_id=assembly_id,
            object_ids=geometry.object_ids,
            entries=self.objects,
            material_index_by_object=geometry.material_indexes,
            output_path=self.output_path,
            bed_type=metadata_defaults["plate_value"],
        )
        model_request["active_material_count"] = len(material_palette)
        model_request["transform"] = [1, 0, 0, 0, 1, 0, 0, 0, 1, *project.build_translation]
        model_request["offset_mm"] = [0, 0, 0]
        apply_p3c_hotend_mapping(model_request, project.settings)
        if self.external_spool_material is not None:
            model_request["plate"]["filament_maps"] = external_spool_filament_map(
                self.external_spool_material, [name for name, _ in material_palette],
                slicer_id=metadata_target.slicer_id, machine_uid=metadata_target.machine_uid,
                source_slot_indices=self._source_slot_indices,
            )
        model_request["identify_id"] = metadata_defaults["identify_id"]
        uuid_seed_prefix = metadata_defaults.get("slice_uuid_seed_prefix")
        if uuid_seed_prefix:
            uuid_seed = ":".join(
                [uuid_seed_prefix, self.printer_id, self.nozzle_size,
                 *(entry.object_name for entry in self.objects)]
            )
            model_request["slice_uuid"] = uuid.uuid5(uuid.NAMESPACE_URL, uuid_seed).hex
        model_request["component_inputs"] = self._build_component_inputs(project, material_palette)
        return model_request

    def _build_component_inputs(
        self, project: _SingleExportProject,
        material_palette: list[tuple[str, tuple[int, int, int]]],
    ) -> ComponentInputs:
        """Provide placement, plate bounds and source-local layer ranges."""
        metadata_defaults = project.composition["metadata_defaults"]
        project_layout = project.layout
        placement = project.placement
        build_translation = project.build_translation
        component_inputs: ComponentInputs = {
            "wipe_tower_placement": (
                _build_wipe_tower_placement_metadata_payload(
                    placement,
                    enabled=self.enable_wipe_tower_auto_placement,
                    output_path=self.output_path,
                    printer_id=self.printer_id,
                    slicer=self.slicer,
                )
            ),
        }
        if metadata_defaults["plate_summary"]:
            component_inputs["plate_summary"] = self._build_plate_summary_input(
                material_palette, build_translation,
                sidecar_bed_type=metadata_defaults["sidecar_bed_value"],
            )
        if self.plate_z_boundaries_um is not None:
            from core.plate_z_plan import plate_z_layer_ranges

            component_inputs["layer_config_ranges"] = plate_z_layer_ranges(
                self.plate_z_boundaries_um,
                min_layer_height_mm=project_layout["min_layer_height"],
                max_layer_height_mm=project_layout["max_layer_height"],
            )
        elif (project.coating_layers and project.coating_layers.ranges) or (
            not self.enable_relief and (
                self.enable_base_layer_height_modifier
                or self.effective_backing_infill_density_percent < 100
            )
        ):
            limits = (
                project_layout["min_layer_height"],
                project_layout["max_layer_height"],
            )
            fine_layer_height = project_layout["layer_height"]
            initial_layer_height = project_layout["initial_layer_height"]
            layer_ranges = build_layer_config_ranges_data(
                base_height_mm=self.base_height_mm,
                color_height_mm=self.color_height_mm,
                nozzle_mm=float(self.nozzle_size),
                face=self.face_orientation,
                fine_layer_height_mm=fine_layer_height,
                initial_layer_height_mm=initial_layer_height,
                min_layer_height_mm=limits[0],
                max_layer_height_mm=limits[1],
                object_id=1,
                enable_base_layer_height_modifier=(
                    self.enable_base_layer_height_modifier
                ),
                backing_infill_density_percent=(
                    100 if self.enable_relief else self.effective_backing_infill_density_percent
                ),
                backing_planes_mm=self.backing_planes_mm,
                coating_layer_ranges=project.coating_layers.ranges if project.coating_layers else (),
            )
            if layer_ranges is not None:
                component_inputs["layer_config_ranges"] = layer_ranges
        return component_inputs

    def _build_resource_bytes(
        self, project: _SingleExportProject, model_request: ModelMetadataRequest,
    ) -> dict[str, bytes]:
        """Build this scene's cover and preview resources."""
        self._ensure_cover_bundle()
        cover_bundle = self.cover_bundle
        if cover_bundle is None:
            raise RuntimeError("Lumina did not produce a cover resource bundle")
        try:
            renderer = PlatePreviewRenderer(project.layout.get("printable_area", []))
        except (TypeError, ValueError):
            # Keep the existing missing-bed export path; unknown coordinates
            # cannot support a truthful picking projection.
            renderer = None
        if renderer is None:
            top_preview = pick_preview = build_empty_plate_preview()
        else:
            for entry in self.objects:
                renderer.add_mesh(
                    entry.mesh.vertices, entry.mesh.faces, entry.color_rgb,
                    int(model_request["identify_id"]), model_request["transform"],
                )
            top_preview, pick_preview = renderer.png_bytes()
        use_projection = renderer is not None and cover_bundle.is_placeholder
        plate_main = top_preview if use_projection else cover_bundle.plate_main
        fatcat_resource_bytes = {
            "plate_main": plate_main,
            "plate_no_light": top_preview if use_projection else cover_bundle.plate_no_light,
            "top_preview": top_preview,
            "pick_preview": pick_preview,
            "thumbnail_package": cover_bundle.thumbnail_3mf,
            "thumbnail_middle": cover_bundle.thumbnail_middle,
            "thumbnail_small": cover_bundle.thumbnail_small,
        }
        if "plate_small" in metadata_resource_specs(self.slicer):
            fatcat_resource_bytes["plate_small"] = (
                self._build_plate_small_bytes(plate_main)
            )
        return fatcat_resource_bytes

    def _write_document(self, builder: n3mf.DocumentBuilder) -> None:
        """Write once while preserving geometry precision and topology."""
        n3mf = _get_n3mf()
        doc = builder.build()

        opts = n3mf.WriteOptions()
        # ``neroued_3mf`` interprets this as significant-digit precision. At
        # bed-scale X/Y coordinates, six digits round independent vertices to
        # the same XML coordinate after the float32 storage boundary. Nine
        # significant digits are sufficient to round-trip every IEEE-754
        # float32 value while avoiding the file-size cost of an arbitrary
        # higher precision.
        # ``neroued_3mf`` 将此值按有效数字而非固定小数位处理。在打印床尺度的
        # X/Y 坐标下，六位会把 float32 边界之后本应独立的顶点写成同一 XML
        # 坐标。九位有效数字足以无歧义地往返任意 IEEE-754 float32，同时避免
        # 任意提高精度带来的文件体积成本。
        opts.vertex_precision = 9
        opts.compact_xml = True
        # Removing an individual face from an otherwise closed indexed shell
        # creates an open mesh. Vector geometry handles exact float32 collapse
        # locally, so the writer must preserve the final topology verbatim.
        opts.triangle_write_mode = n3mf.TriangleWriteMode.Keep
        if self.watermark and hasattr(n3mf, "WatermarkConfig"):
            opts.watermark = n3mf.WatermarkConfig(payload=self.watermark.encode("utf-8"))
        elif self.watermark:
            n3mf_version = getattr(n3mf, "__version__", "unknown")
            log.warning(
                "Watermark disabled because neroued_3mf does not provide WatermarkConfig",
                extra={
                    "event": "bambu_3mf_watermark_disabled",
                    "path": self.output_path,
                    "n3mf_version": n3mf_version,
                },
            )

        from utils.threemf_io import write_3mf_document

        write_3mf_document(self.output_path, doc, opts)

    def _get_wipe_tower_placement(
        self,
        *,
        effective_settings: Mapping[str, Any] | None = None,
        project_layout: Mapping[str, Any] | None = None,
        coating_layer_height_mm: float | None = None,
    ) -> WipeTowerPlacementResult | None:
        """Resolve and cache the joint model/tower placement.

        联合求解并缓存模型与擦料塔摆放结果；开启时始终按当前模型重新规划，
        无解时仅标记需要人工调整，绝不缩放模型或关闭擦料塔。
        """

        if not self.enable_wipe_tower_auto_placement:
            return None
        if self._wipe_tower_placement_cache is not None:
            return self._wipe_tower_placement_cache
        if not self.objects:
            return None

        template = (
            effective_settings
            if effective_settings is not None
            else self._get_base_config_template()
        )
        layout = (
            project_layout if project_layout is not None
            else read_project_layout(template, slicer_id=self.slicer)
        )
        process_layout = (
            layout if effective_settings is not None
            else read_project_layout({**template, **self.settings}, slicer_id=self.slicer)
        )
        bounds_min, bounds_max = self._get_mesh_bounds()
        request = _build_wipe_tower_placement_request(
            layout,
            model_bounds=Rect(
                float(bounds_min[0]),
                float(bounds_min[1]),
                float(bounds_max[0]),
                float(bounds_max[1]),
            ),
            model_height=float(bounds_max[2] - bounds_min[2]),
            material_count=len(self._build_material_palette()[0]),
            printer_id=self.printer_id,
            slicer=self.slicer,
            nozzle_size=self.nozzle_size,
            process_layout=process_layout,
            coating_layer_height_mm=coating_layer_height_mm,
        )
        if request is None:
            return None

        placement = solve_wipe_tower_placement(request)
        self._wipe_tower_placement_cache = placement
        if placement.requires_manual_adjustment:
            log.warning(
                "Automatic layout could not verify a safe model and wipe-tower placement",
                extra={
                    "event": "wipe_tower_manual_adjustment_required",
                    "error_type": "WipeTowerPlacementUnavailable",
                    "error_message": (
                        "Generated without scaling the model or disabling the wipe tower; "
                        "manual slicer adjustment is required."
                    ),
                    "path": self.output_path,
                    "printer_id": self.printer_id,
                    "slicer": self.slicer,
                    "model_width_mm": round(request.model_bounds.width, 3),
                    "model_depth_mm": round(request.model_bounds.height, 3),
                    "layout_reason": placement.reason,
                    "placement_available": placement.placement_available,
                },
            )
        else:
            log.debug(
                "Resolved model and wipe-tower placement",
                extra={
                    "event": "wipe_tower_placement_resolved",
                    "path": self.output_path,
                    "printer_id": self.printer_id,
                    "slicer": self.slicer,
                    "adapted": placement.adapted,
                    "tower_width_mm": round(placement.tower_width, 3),
                    "tower_rotation_deg": round(placement.tower_rotation, 3),
                },
            )
        return placement

    def _get_mesh_bounds(self) -> tuple[np.ndarray, np.ndarray]:
        bounds: list[np.ndarray] = []
        for entry in self.objects:
            mesh_bounds = np.asarray(
                getattr(entry.mesh, "bounds", np.zeros((2, 3))),
                dtype=np.float64,
            )
            if mesh_bounds.shape == (2, 3):
                bounds.append(mesh_bounds)
        if not bounds:
            zeros: np.ndarray = np.zeros(3, dtype=np.float64)
            return zeros, zeros
        stacked = np.stack(bounds, axis=0)
        return stacked[:, 0, :].min(axis=0), stacked[:, 1, :].max(axis=0)

    def _get_build_item_translation(
        self,
        effective_settings: Mapping[str, Any] | None = None,
        *,
        precomputed_placement: WipeTowerPlacementResult | None = None,
        placement_was_computed: bool = False,
        project_layout: Mapping[str, Any] | None = None,
    ) -> tuple[float, float, float]:
        bounds_min, bounds_max = self._get_mesh_bounds()
        placement = (
            precomputed_placement
            if placement_was_computed
            else self._get_wipe_tower_placement(
                effective_settings=effective_settings,
                project_layout=project_layout,
            )
        )
        if placement is not None and placement.placement_available:
            translate_x, translate_y = placement.model_translation
        else:
            model_center = (bounds_min + bounds_max) / 2.0
            if project_layout is None:
                settings = (
                    effective_settings if effective_settings is not None
                    else self._get_base_config_template()
                )
                project_layout = read_project_layout(settings, slicer_id=self.slicer)
            points = project_layout["printable_area"]
            if len(points) < 2:
                translate_x = 0.0
                translate_y = 0.0
            else:
                xs = [point[0] for point in points]
                ys = [point[1] for point in points]
                translate_x = float((min(xs) + max(xs)) / 2.0 - model_center[0])
                translate_y = float((min(ys) + max(ys)) / 2.0 - model_center[1])
        translate_z = float(-bounds_min[2])
        return translate_x, translate_y, translate_z

    def _ensure_cover_bundle(self) -> None:
        """Lazily build ``self.cover_bundle`` and emit at most one WARNING.

        惰性构建封面缩略图字节集合；同一次 ``export()`` 内复用。仅当
        ``cover_source is not None`` 但解码 / 编码失败时才触发结构化
        WARNING ``bambu_3mf_cover_thumbnail_failed``，正常路径与
        ``cover_source is None`` 的静默占位场景都不发日志。
        """

        if self.cover_bundle is not None:
            return

        # Cover-source diagnostics (DEBUG only): describe what the writer
        # received before letting the builder decode it. Helps identify cases
        # where a path is wrong, missing, or unexpectedly None for a given
        # structure_mode without spending INFO budget.
        # 封面源诊断（仅 DEBUG）：在解码之前记录 writer 收到的 cover_source
        # 形态，方便复盘单面/双面差异且不消耗 INFO 配额。
        _src = self.cover_source
        if _src is None:
            _src_kind = "none"
            _src_repr = ""
            _src_exists = False
            _src_size = 0
        elif isinstance(_src, str):
            _src_kind = "path"
            _src_repr = _src[:1024]
            _src_exists = os.path.exists(_src)
            try:
                _src_size = os.path.getsize(_src) if _src_exists else 0
            except OSError:
                _src_size = -1
        elif isinstance(_src, (bytes, bytearray, memoryview)):
            _src_kind = "bytes"
            _src_repr = ""
            _src_exists = True
            _src_size = len(bytes(_src))
        else:
            _src_kind = type(_src).__name__
            _src_repr = ""
            _src_exists = True
            _src_size = -1
        log.debug(
            "Bambu 3MF cover source received",
            extra={
                "event": "bambu_3mf_cover_source_received",
                "path": str(self.output_path)[:1024],
                "cover_source_kind": _src_kind,
                "cover_source_path": _src_repr,
                "cover_source_exists": bool(_src_exists),
                "cover_source_size_bytes": int(_src_size),
            },
        )

        self.cover_bundle = CoverThumbnailBuilder().build(self.cover_source)

        # Cover-bundle diagnostics (DEBUG only): record the per-PNG byte sizes
        # plus the placeholder flag so we can tell at a glance whether the
        # decoded image actually flowed into the bundle for this 3MF.
        # 封面 bundle 诊断（仅 DEBUG）：输出每张缩略图字节数与是否走了占位，
        # 用于一眼判断该次 3MF 的缩略图是否真的来自源图。
        log.debug(
            "Bambu 3MF cover bundle built",
            extra={
                "event": "bambu_3mf_cover_bundle_built",
                "path": str(self.output_path)[:1024],
                "is_placeholder": bool(self.cover_bundle.is_placeholder),
                "thumbnail_3mf_bytes": len(self.cover_bundle.thumbnail_3mf),
                "thumbnail_middle_bytes": len(self.cover_bundle.thumbnail_middle),
                "thumbnail_small_bytes": len(self.cover_bundle.thumbnail_small),
                "plate_main_bytes": len(self.cover_bundle.plate_main),
                "plate_no_light_bytes": len(self.cover_bundle.plate_no_light),
                "warning_error_type": (
                    (self.cover_bundle.warning or {}).get("error_type", "")
                ),
            },
        )

        warning = self.cover_bundle.warning
        if warning is not None:
            extra = {
                "event": "bambu_3mf_cover_thumbnail_failed",
                "path": str(self.output_path)[:1024],
                "error_type": warning.get("error_type", ""),
                "error_message": warning.get("error_message", ""),
                "fallback_action": warning.get(
                    "fallback_action", "placeholder_written"
                ),
            }
            log.warning(
                "Bambu 3MF cover thumbnail generation failed; wrote placeholder",
                extra=extra,
            )

    _build_plate_small_bytes = staticmethod(build_plate_small_preview)

    def _build_plate_summary_input(
        self,
        material_palette: list[tuple[str, tuple[int, int, int]]],
        build_translation: tuple[float, float, float],
        *,
        sidecar_bed_type: str,
    ) -> PlateSummaryInput:
        """Provide final geometry and palette values for the native plate part.

        向 Fat Cat 提供最终几何边界与调色板，由 Fat Cat 生成盘面部件。
        """

        translate_x, translate_y, _ = build_translation
        bounds = [np.asarray(entry.mesh.bounds, dtype=np.float64) for entry in self.objects]
        bbox_all = [
            float(min(box[0, 0] + translate_x for box in bounds)),
            float(min(box[0, 1] + translate_y for box in bounds)),
            float(max(box[1, 0] + translate_x for box in bounds)),
            float(max(box[1, 1] + translate_y for box in bounds)),
        ]
        return {
            "bbox_all": bbox_all,
            "filament_colors": [
                f"#{red:02X}{green:02X}{blue:02X}"
                for _, (red, green, blue) in material_palette
            ],
            "layer_height": float(self.settings.get("layer_height", "0.08")),
            "name": os.path.splitext(os.path.basename(self.output_path))[0],
            "nozzle_diameter": float(self.nozzle_size),
            "bed_type": sidecar_bed_type,
        }

    # ------------------------------------------------------------------
    # User project settings and filament arrays.
    # ------------------------------------------------------------------

    def _get_base_config_template(self) -> dict:
        """Return the current user project or a Fat Cat composed native project.

        返回当前用户项目，或由 Fat Cat 合成的原生项目配置。
        """
        if self._custom_template is not None:
            return {
                key: copy.deepcopy(value) for key, value in self._custom_template.items()
                if not key.startswith("_lumina_template_")
            }
        if not self.objects:
            raise ValueError("A built-in project needs at least one selected material")
        target = self._select_metadata_target()
        request = self._build_fatcat_project_request(
            self._build_material_palette()[0], target,
        )
        composed = compose_builtin_project_settings(request)
        project_json = composed.get("project_settings_json")
        if not isinstance(project_json, str):
            raise RuntimeError("Fat Cat did not return built-in project settings JSON")
        try:
            return json.loads(project_json)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Fat Cat returned invalid built-in project settings JSON") from exc


# ======================================================================
# Scene export entry and generated placement warnings.
# ======================================================================

# A single class object keeps imports, subclasses and existing patch points compatible.
BambuStudio3MFWriter = Slicer3MFWriter


ANYCUBIC_FINE_LAYER_NOTICE = "anycubic_save_copy_fine_layer_notice"
COATING_STEPPED_ROOF_ALIGNMENT_WARNING_CODE = "coating_stepped_roof_alignment_conflict"
COATING_ALIGNMENT_METADATA_PATH = "Metadata/lumina_coating_alignment.json"


def _format_coating_mm(value: float, *, signed: bool = False) -> str:
    rounded = round(float(value), 4)
    if abs(rounded) < 1e-9:
        rounded = 0.0
    if abs(rounded - round(rounded, 2)) < 1e-6:
        return f"{rounded:+.2f}" if signed else f"{rounded:.2f}"
    text = f"{rounded:+.4f}" if signed else f"{rounded:.4f}"
    return text.rstrip("0").rstrip(".")


def _build_coating_alignment_metadata_payload(plan: _CoatingLayerPlan) -> dict[str, Any]:
    deviations = list(dict.fromkeys(round(c.deviation_mm, 4) for c in plan.conflicts))
    return {
        "schema_version": 1,
        "warning_code": COATING_STEPPED_ROOF_ALIGNMENT_WARNING_CODE,
        "requested_thickness_mm": round(plan.requested_thickness_mm, 4),
        "deviations_mm": deviations,
        "recommended_thicknesses_mm": [round(v, 4) for v in plan.recommended_thicknesses_mm],
        "conflicts": [
            {
                "roof_start_z_mm": c.roof_start_z_mm,
                "target_end_z_mm": c.target_end_z_mm,
                "scheduled_end_z_mm": c.scheduled_end_z_mm,
                "deviation_mm": c.deviation_mm,
            }
            for c in plan.conflicts
        ],
    }


def _attach_coating_alignment_metadata_part(
    model_metadata: dict[str, Any], content: str,
) -> None:
    model_metadata.setdefault("parts", []).append({
        "path": f"/{COATING_ALIGNMENT_METADATA_PATH}",
        "media_type": "application/json",
        "content": content,
    })
    content_types = model_metadata.setdefault("content_types", [])
    if not any(
        isinstance(item, Mapping) and item.get("extension") == "json"
        for item in content_types
    ):
        content_types.append({"extension": "json", "media_type": "application/json"})


def _register_material_identity(
    registry: dict[str, MaterialExportIdentity],
    material_name: str,
    identity: MaterialExportIdentity,
) -> None:
    """Register one material identity per exported name and reject revision or content conflicts.

    - Same exported name with different ``(material_id, revision_id, content_hash)``
      (or different profile from different sources) raises ``MaterialIdentityConflictError``.
    - Any two slots (even with different names) declaring the same ``(material_id, revision_id)``
      but different ``content_hash`` raise ``MaterialIdentityConflictError``.
    - Repackaging identical content (same ``content_hash``, different ``package_sha256``)
      across distinct slot names is allowed without false conflict.
    """
    if identity.material_id and identity.revision_id:
        for other_name, other_identity in registry.items():
            if (
                other_identity.material_id == identity.material_id
                and other_identity.revision_id == identity.revision_id
                and other_identity.content_hash is not None
                and identity.content_hash is not None
                and other_identity.content_hash != identity.content_hash
            ):
                raise MaterialIdentityConflictError(
                    f"Conflicting content_hash for material revision "
                    f"({identity.material_id!r}, {identity.revision_id!r}) "
                    f"between slots {other_name!r} and {material_name!r}: "
                    f"{other_identity.content_hash} vs {identity.content_hash}"
                )

    existing = registry.get(material_name)
    if existing is None:
        registry[material_name] = identity
        return

    same_revision_and_content = (
        existing.material_id == identity.material_id
        and existing.revision_id == identity.revision_id
        and existing.content_hash == identity.content_hash
    )
    same_profile = existing.profile == identity.profile
    same_source = (
        existing.source_slot_key is None
        or identity.source_slot_key is None
        or existing.source_slot_key == identity.source_slot_key
    )
    if not same_revision_and_content or (not same_source and not same_profile):
        raise MaterialIdentityConflictError(
            f"Conflicting material revisions share exported slot name {material_name!r}: "
            f"{existing.identity_fingerprint()} vs {identity.identity_fingerprint()}"
        )

    merged_denied = bool(existing.profile_export_denied or identity.profile_export_denied)
    merged_allow = bool(
        not merged_denied
        and existing.allow_profile_export
        and identity.allow_profile_export
    )
    if merged_denied or existing.profile is None or identity.profile is None:
        merged_profile = None
    else:
        merged_profile = existing.profile
    registry[material_name] = replace(
        existing,
        profile=merged_profile,
        allow_profile_export=merged_allow,
        profile_export_denied=merged_denied,
        profile_disabled_reason=(
            existing.profile_disabled_reason or identity.profile_disabled_reason
        ),
    )


def _material_identity_match_keys(
    identity: MaterialExportIdentity,
) -> set[tuple[str, ...]]:
    """Return canonical non-empty identity keys used for cross-slot denial aggregation."""
    keys: set[tuple[str, ...]] = set()
    mid = str(identity.material_id or "").strip()
    rev = str(identity.revision_id or "").strip()
    ch = str(identity.content_hash or "").strip().lower()
    pkg = str(identity.package_sha256 or "").strip().lower()
    src = str(identity.source_slot_key or "").strip()
    if mid and rev:
        keys.add(("material_revision", mid, rev))
    if ch:
        keys.add(("content_hash", ch))
    if pkg:
        keys.add(("package_sha256", pkg))
    if src:
        keys.add(("source_slot_key", src))
    return keys


def _apply_cross_slot_monotonic_denials(
    identities: Mapping[str, MaterialExportIdentity],
) -> dict[str, MaterialExportIdentity]:
    """Propagate explicit profile_export_denied monotonically across all slots sharing a material identity."""
    denied_keys: set[tuple[str, ...]] = set()
    for identity in identities.values():
        if identity.profile_export_denied:
            denied_keys.update(_material_identity_match_keys(identity))
    if not denied_keys:
        return dict(identities)

    resolved: dict[str, MaterialExportIdentity] = dict(identities)
    changed = True
    while changed:
        changed = False
        for slot_name, identity in list(resolved.items()):
            slot_keys = _material_identity_match_keys(identity)
            if slot_keys & denied_keys:
                if (
                    not identity.profile_export_denied
                    or identity.allow_profile_export
                    or identity.profile is not None
                ):
                    resolved[slot_name] = replace(
                        identity,
                        profile=None,
                        allow_profile_export=False,
                        profile_export_denied=True,
                        profile_disabled_reason=(
                            identity.profile_disabled_reason
                            or "cross_slot_profile_export_denied"
                        ),
                    )
                    changed = True
                before = len(denied_keys)
                denied_keys.update(slot_keys)
                if len(denied_keys) > before:
                    changed = True
    return resolved


def _determine_native_slot_count(project_settings: Mapping[str, Any]) -> int:
    """Return the final native slot count from finalized project_settings arrays."""
    count = 0
    for key in ("filament_colour", "filament_type", "filament_settings_id", "filament_ids"):
        raw_array = project_settings.get(key)
        if isinstance(raw_array, list):
            count = max(count, len(raw_array))
    return count


def _extract_native_slot_fields(
    project_settings: Mapping[str, Any],
    slot_index_0based: int,
) -> NativeSlotFields:
    """Copy all populated native fields for one 0-based slot from finalized project_settings."""
    def _clean_text(key: str) -> str | None:
        raw_array = project_settings.get(key)
        if not isinstance(raw_array, list) or slot_index_0based >= len(raw_array):
            return None
        raw_val = raw_array[slot_index_0based]
        if not isinstance(raw_val, str):
            return None
        cleaned = normalize_nfc(raw_val).strip()
        return cleaned if cleaned else None

    raw_colour = _clean_text("filament_colour")
    normalized_colour = normalize_hex_colour(raw_colour) if raw_colour is not None else None
    return NativeSlotFields(
        filament_type=_clean_text("filament_type"),
        filament_settings_id=_clean_text("filament_settings_id"),
        filament_ids=_clean_text("filament_ids"),
        filament_colour=normalized_colour,
    )


def _attach_lumina_materials_metadata_part(
    model_metadata: dict[str, Any],
    content: str,
) -> None:
    """Attach Metadata/lumina_materials.json once and ensure valid .json content type."""
    parts = model_metadata.setdefault("parts", [])
    if any(
        isinstance(part, Mapping)
        and str(part.get("path") or "").lstrip("/").lower() == LUMINA_MATERIALS_PART_PATH.lower()
        for part in parts
    ):
        raise ValueError(f"Duplicate 3MF metadata part: {LUMINA_MATERIALS_PART_PATH}")

    parts.append({
        "path": LUMINA_MATERIALS_INTERNAL_PATH,
        "media_type": LUMINA_MATERIALS_MEDIA_TYPE,
        "content": content,
    })

    content_types = model_metadata.setdefault("content_types", [])
    found_valid_json = False
    for item in content_types:
        if isinstance(item, Mapping) and str(item.get("extension") or "").strip().lower() == "json":
            existing_media_type = str(item.get("media_type") or "").strip().lower()
            if existing_media_type != LUMINA_MATERIALS_MEDIA_TYPE:
                raise ValueError(
                    "Conflicting [Content_Types].xml registration for .json: "
                    f"expected {LUMINA_MATERIALS_MEDIA_TYPE!r}, got {item.get('media_type')!r}"
                )
            found_valid_json = True
    if not found_valid_json:
        content_types.append({"extension": "json", "media_type": LUMINA_MATERIALS_MEDIA_TYPE})


def _extract_coating_alignment_entries(raw: object) -> list[dict[str, Any]]:
    if not isinstance(raw, Mapping):
        return []
    raw_entries = raw.get("entries")
    if isinstance(raw_entries, list):
        return [dict(item) for item in raw_entries if isinstance(item, Mapping)]
    if raw.get("warning_code") == COATING_STEPPED_ROOF_ALIGNMENT_WARNING_CODE or raw.get("conflicts"):
        return [dict(raw)]
    return []


def merge_coating_alignment_metadata_payloads(
    raw_payloads: list[bytes | str] | tuple[bytes | str, ...],
) -> str | None:
    """Combine coating alignment conflict metadata across merged source 3MFs."""
    entries: list[dict[str, Any]] = []
    for raw_item in raw_payloads:
        try:
            text = raw_item.decode("utf-8") if isinstance(raw_item, (bytes, bytearray)) else str(raw_item)
            parsed = json.loads(text)
        except (UnicodeDecodeError, ValueError):
            continue
        for entry in _extract_coating_alignment_entries(parsed):
            if _format_coating_alignment_entry_warning(entry) is None:
                continue
            entries.append(entry)
    if not entries:
        return None
    if len(entries) == 1:
        return json.dumps(entries[0], ensure_ascii=False)
    return json.dumps(
        {
            "schema_version": 1,
            "warning_code": COATING_STEPPED_ROOF_ALIGNMENT_WARNING_CODE,
            "entries": entries,
        },
        ensure_ascii=False,
    )


def _format_coating_alignment_entry_warning(entry: Mapping[str, Any]) -> str | None:
    conflicts = entry.get("conflicts")
    deviations_raw = entry.get("deviations_mm")
    deviations: list[float] = []
    if isinstance(deviations_raw, list):
        for val in deviations_raw:
            try:
                num = float(val)
            except (TypeError, ValueError):
                continue
            if math.isfinite(num):
                deviations.append(num)
    elif isinstance(conflicts, list):
        for item in conflicts:
            if not isinstance(item, Mapping):
                continue
            try:
                num = float(item.get("deviation_mm"))
            except (TypeError, ValueError):
                continue
            if math.isfinite(num):
                deviations.append(num)
    if not deviations and not (isinstance(conflicts, list) and conflicts):
        return None
    parts: list[str] = []
    target_raw = entry.get("requested_thickness_mm")
    try:
        target = float(target_raw) if target_raw is not None else None
    except (TypeError, ValueError):
        target = None
    if target is not None and math.isfinite(target) and target > 0:
        parts.append(f"target={_format_coating_mm(target)}")
    if deviations:
        unique_devs = list(dict.fromkeys(_format_coating_mm(d, signed=True) for d in deviations))
        parts.append("deviation=" + ",".join(unique_devs))
    rec_raw = entry.get("recommended_thicknesses_mm")
    if isinstance(rec_raw, list):
        recs: list[str] = []
        for val in rec_raw:
            try:
                num = float(val)
            except (TypeError, ValueError):
                continue
            if math.isfinite(num) and num > 0:
                formatted = _format_coating_mm(num)
                if formatted not in recs:
                    recs.append(formatted)
            if len(recs) >= 2:
                break
        if recs:
            parts.append("recommended=" + ",".join(recs))
    if not parts:
        return COATING_STEPPED_ROOF_ALIGNMENT_WARNING_CODE
    return f"{COATING_STEPPED_ROOF_ALIGNMENT_WARNING_CODE}:{';'.join(parts)}"


def read_coating_alignment_warnings(payload: str | None) -> list[str]:
    """Read stepped-roof coating alignment warning codes from metadata JSON."""
    if not payload:
        return []
    try:
        parsed = json.loads(payload)
    except ValueError:
        return []
    warnings: list[str] = []
    for entry in _extract_coating_alignment_entries(parsed):
        warning = _format_coating_alignment_entry_warning(entry)
        if warning is not None:
            warnings.append(warning)
    return list(dict.fromkeys(warnings))


def format_coating_alignment_warning_message(warning: str) -> str:
    """Format a human-readable bilingual notice from a coating alignment warning code."""
    fields: dict[str, str] = {}
    prefix = f"{COATING_STEPPED_ROOF_ALIGNMENT_WARNING_CODE}:"
    if warning.startswith(prefix):
        for token in warning[len(prefix):].split(";"):
            key, sep, value = token.partition("=")
            if sep and key:
                fields[key] = value
    target = f"{fields['target']} mm" if fields.get("target") else ""
    deviation = " / ".join(f"{v} mm" for v in fields.get("deviation", "").split(",") if v)
    recommended = " / ".join(f"{v} mm" for v in fields.get("recommended", "").split(",") if v)
    if target and deviation and recommended:
        return (
            f"文件已生成，但部分阶梯顶面镀层无法与切片层高精确对齐（目标厚度 {target}，实际偏差 {deviation}）。"
            f"建议改用 {recommended} 以获得精确对齐。 / "
            f"The file is ready, but some stepped top-surface coating roofs cannot align exactly with slicer layers "
            f"(target {target}, actual deviation {deviation}). Consider using {recommended} for exact alignment."
        )
    if target and deviation:
        return (
            f"文件已生成，但部分阶梯顶面镀层无法与切片层高精确对齐（目标厚度 {target}，实际偏差 {deviation}）。"
            f"请调整镀层厚度或主层高以获得精确对齐。 / "
            f"The file is ready, but some stepped top-surface coating roofs cannot align exactly with slicer layers "
            f"(target {target}, actual deviation {deviation}). Adjust the coating thickness or main layer height for exact alignment."
        )
    return (
        "文件已生成，但部分阶梯顶面镀层无法与切片层高精确对齐。请调整镀层厚度或主层高。 / "
        "The file is ready, but some stepped top-surface coating roofs cannot align exactly with slicer layers. "
        "Adjust the coating thickness or main layer height."
    )


def read_export_warnings(threemf_path: str | os.PathLike[str]) -> list[str]:
    """Collect download notices from native projects, including independent plates in a ZIP."""

    def package_warnings(package: zipfile.ZipFile) -> list[str]:
        from utils.fatcat_metadata import detect_template_source

        common = template_import_parts("BambuStudio")
        members = set(package.namelist())
        source = detect_template_source(*(
            package.read(common[role]).decode("utf-8") if common[role] in members else None
            for role in ("source_model", "slice_info")
        ))
        slicer = source["source_slicer"] or "BambuStudio"
        paths = template_import_parts(slicer)
        placement = paths["wipe_tower_placement"]
        warnings = read_placement_warnings(package.read(placement).decode("utf-8")) if placement in members else []
        if slicer == "AnycubicSlicerNext" and paths["project_settings"] in members:
            try:
                settings = json.loads(package.read(paths["project_settings"]))
            except (ValueError, UnicodeDecodeError):
                settings = None
            if isinstance(settings, dict) and has_machine_layer_minimum(settings, slicer_id=slicer):
                warnings.append(ANYCUBIC_FINE_LAYER_NOTICE)
        if COATING_ALIGNMENT_METADATA_PATH in members:
            try:
                coating_payload = package.read(COATING_ALIGNMENT_METADATA_PATH).decode("utf-8")
            except UnicodeDecodeError:
                coating_payload = None
            if coating_payload:
                warnings.extend(read_coating_alignment_warnings(coating_payload))
        return warnings

    warnings: list[str] = []
    try:
        with zipfile.ZipFile(os.fspath(threemf_path), "r") as package:
            try:
                warnings.extend(package_warnings(package))
            except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, ValueError):
                pass
            # Independent plate downloads carry complete native 3MF projects.
            # Surface warnings from each project through the same API contract.
            for name in package.namelist():
                if name.lower().endswith(".3mf"):
                    try:
                        with zipfile.ZipFile(io.BytesIO(package.read(name))) as project:
                            warnings.extend(package_warnings(project))
                    except (OSError, zipfile.BadZipFile, KeyError, UnicodeDecodeError, ValueError):
                        continue
    except (OSError, zipfile.BadZipFile):
        return []
    return list(dict.fromkeys(warnings))


def read_wipe_tower_placement_warnings(threemf_path: str | os.PathLike[str]) -> list[str]:
    """Keep the placement-only contract for calibration and legacy callers."""
    return [
        code for code in read_export_warnings(threemf_path)
        if code != ANYCUBIC_FINE_LAYER_NOTICE
        and not code.startswith(COATING_STEPPED_ROOF_ALIGNMENT_WARNING_CODE)
    ]


def export_scene_with_slicer_metadata(
    scene: trimesh.Scene,
    output_path: str,
    slot_names: List[str],
    preview_colors: Dict,
    settings: Optional[Dict] = None,
    color_mode: str = "4-Color",
    printer_id: str = "bambu-h2d",
    slicer: str = "BambuStudio",
    nozzle_size: Optional[str | float] = None,
    watermark: str = "LuminaStudio",
    project_slot_names: Optional[List[str]] = None,
    *,
    enable_base_layer_height_modifier: bool = True,
    enable_wipe_tower_auto_placement: bool = True,
    enable_relief: bool = False,
    base_height_mm: float = 0.0,
    color_height_mm: float = 0.0,
    face_orientation: str = "down",
    backing_infill_density_percent: int = 100,
    cover_source: "str | bytes | Image.Image | None" = None,
    device_profile_id: Optional[str] = None,
    build_plate_id: Optional[str] = None,
    preserve_template_filament_slots: Optional[bool] = None,
    custom_3mf_template_id: Optional[str] = None,
    material_types: Mapping[str, str | None] | None = None,
    native_filament_profiles: Mapping[str, str] | None = None,
    backing_output: str = "same_project",
    source_slot_indices: Mapping[str, int] | None = None,
    external_spool_material: str | None = None,
    coating_height_mm: float = 0.0,
    backing_planes_mm: tuple[float, ...] = (),
    plate_z_boundaries_um: Sequence[int] | None = None,
    material_export_identities: Mapping[str, MaterialExportIdentity] | Sequence[tuple[str, MaterialExportIdentity]] | None = None,
    embed_lumina_materials_metadata: bool = True,
    include_private_material_profiles: bool = False,
    lumina_materials_mode: str = "planar_single_plate",
    lumina_materials_dir: str | None = None,
    lumina_materials_live_verify: bool = False,
) -> str:
    """Export a Trimesh scene as the selected slicer's native 3MF project.
    将 Trimesh 场景导出为所选切片软件的原生 3MF 工程。

    Args:
        scene (trimesh.Scene): Trimesh Scene containing all meshes. (包含所有网格的场景)
        output_path (str): Output .3mf file path. (输出 .3mf 文件路径)
        slot_names (List[str]): Actually used material names. (实际使用的材料名称列表)
        preview_colors (Dict): Material ID to RGBA color mapping. (材料 ID 到 RGBA 颜色映射)
        settings (Optional[Dict]): Custom print settings. (自定义打印设置)
        color_mode (str): Color mode ('4-Color', '6-Color', '8-Color', 'BW'). (颜色模式)
        printer_id (str): Lumina printer identifier, default 'bambu-h2d'. (Lumina 打印机标识)
        slicer (str): Slicer software identifier, default 'BambuStudio'. (切片器标识)
        nozzle_size (Optional[str | float]): Exact selected nozzle identity.
            (所选喷嘴的精确身份)
        watermark (str): Watermark text embedded in the 3MF ZIP structure. (嵌入 3MF ZIP 结构的水印文本)
        project_slot_names (Optional[List[str]]): Full selected source palette/material names to preserve
            in exported project metadata when available. (可选，导出项目元数据时应保留的完整来源调色板/材料名称)
        enable_base_layer_height_modifier (bool): Whether to emit coarse backing layer ranges.
            （是否输出底板粗层高区间。）
        enable_wipe_tower_auto_placement (bool): Whether to adapt the model and
            wipe-tower layout to the selected build area.（是否按所选打印区域自动
            调整模型与擦料塔的摆放和擦料塔尺寸。）
        enable_relief (bool): Relief keeps the local coating layer ranges and skips
            the uniform backing override.（浮雕保留局部镀层区间，跳过全局底板覆盖。）
        base_height_mm (float): Backing/base thickness used for coarse layer-height override.
            （用于粗层高覆盖的底板厚度）
        color_height_mm (float): Colored-region thickness used to place the override range.
            （用于定位覆盖区间的彩色区域厚度）
        face_orientation (str): Base orientation selector passed to the writer.
            （透传给写入器的底板朝向）
        backing_infill_density_percent (int): Requested deep-backing infill
            percentage. The writer promotes fully protected backing to 100 and
            emits viewing-surface solid ranges for deeper backing.
            （请求的深层底板填充百分比；写入器会把完全受保护的底板提升为 100%，
            并为较深底板输出观赏面实心区间。）
        cover_source: Cover thumbnail image source. ``None`` keeps silent cover
            placeholders and renders plate/top/pick previews from mesh geometry;
            ``str`` is a filesystem path, ``bytes`` is encoded image bytes,
            ``PIL.Image.Image`` is a decoded image. Decode failures fall back
            to placeholder bytes plus one WARNING log per export.
            （封面缩略图图像源；``None`` 走静默占位，保持既有调用方零侵入）
        device_profile_id (Optional[str]): Slicer-scoped generated registry
            device profile ID used to select native machine metadata.
            （切片软件维度的注册表设备配置 ID，用于选择原生机型元数据）
        build_plate_id (Optional[str]): Native build-plate identifier for the
            selected device profile.（所选设备配置的原生打印板 ID）
        preserve_template_filament_slots (Optional[bool]): Compatibility option
            controlling whether native project arrays keep their source slot
            count. ``False`` trims arrays to the selected palette.（兼容参数，用于
            控制是否保留原生项目的来源槽数；``False`` 会按已选调色板裁剪。）
        custom_3mf_template_id: Stored user template to load without native
            material replacement.（加载已保存的用户模板并保留耗材调校。）
        material_types: Explicit source material choices keyed by project slot
            name, independent of display colours. None retains the legacy
            material choice; explicit values override display-name inference.
            （按项目槽名提供明确材料选择，与显示颜色分离；None 沿用旧输入的
            既有材料选择，明确值优先于显示名称推断。）

    Returns:
        str: Path to the exported 3MF file. (导出的 3MF 文件路径)
    """
    if scene is None:
        raise ValueError("[BAMBU_3MF] Scene is None")
    if not slot_names:
        raise ValueError("[BAMBU_3MF] slot_names is empty - no exportable objects")
    if backing_output == "separate_project":
        from functools import partial
        from core.export_plates import export_separate_backing_projects

        source_palette = list(dict.fromkeys([
            *(project_slot_names or []),
            *(str(mesh.metadata.get("bambu_material_name") or name)
              for name, mesh in scene.geometry.items()),
        ]))
        source_indices = {name: index for index, name in enumerate(source_palette)}
        source_indices.update(source_slot_indices or {})
        split_settings = dict(settings or {})
        split_settings["initial_layer_height"] = split_settings.get("layer_height", DEFAULT_EXPORT_SETTINGS["layer_height"])
        named_colors = dict(preview_colors)
        for index, name in enumerate(source_palette):
            named_colors[name] = _resolve_preview_color_for_slot_name(
                slot_name=name, slot_index=index, preview_colors=preview_colors,
                palette_index_is_authoritative=bool(project_slot_names),
            )[0]
        return export_separate_backing_projects(
            scene, output_path, project_slot_names=source_palette,
            base_height_mm=base_height_mm, color_height_mm=color_height_mm,
            exporter=partial(
                export_scene_with_slicer_metadata, preview_colors=named_colors,
                source_slot_indices=source_indices,
                settings=split_settings, color_mode=color_mode, printer_id=printer_id,
                slicer=slicer, nozzle_size=nozzle_size, watermark=watermark,
                enable_base_layer_height_modifier=False,
                enable_wipe_tower_auto_placement=enable_wipe_tower_auto_placement,
                enable_relief=enable_relief, face_orientation=face_orientation,
                backing_infill_density_percent=backing_infill_density_percent,
                cover_source=cover_source, device_profile_id=device_profile_id,
                build_plate_id=build_plate_id, custom_3mf_template_id=custom_3mf_template_id,
                material_types=material_types, native_filament_profiles=native_filament_profiles,
                external_spool_material=external_spool_material,
                coating_height_mm=coating_height_mm,
            ),
        )
    if backing_output != "same_project":
        raise ValueError("Unknown backing output mode")

    resolved_project_slot_names = [str(name) for name in (project_slot_names or []) if str(name)]
    palette_color_count = len(resolved_project_slot_names) if resolved_project_slot_names else len(slot_names)

    if palette_color_count <= 2:
        actual_color_mode = "BW"
    elif palette_color_count <= 4:
        actual_color_mode = "4-Color"
    elif palette_color_count <= 6:
        actual_color_mode = "6-Color"
    else:
        actual_color_mode = "8-Color"

    log.debug(
        "Resolved Bambu 3MF color mode",
        extra={
            "event": "bambu_3mf_color_mode_resolved",
            "path": output_path,
            "input_color_mode": color_mode,
            "palette_color_count": palette_color_count,
            "actual_color_mode": actual_color_mode,
        },
    )

    writer = BambuStudio3MFWriter(
        output_path=output_path,
        settings=settings,
        color_mode=actual_color_mode,
        printer_id=printer_id,
        slicer=slicer,
        nozzle_size=nozzle_size,
        watermark=watermark,
        cover_source=cover_source,
        device_profile_id=device_profile_id,
        build_plate_id=build_plate_id,
        preserve_template_filament_slots=preserve_template_filament_slots,
        custom_3mf_template_id=custom_3mf_template_id,
        material_types=material_types,
        native_filament_profiles=native_filament_profiles,
        external_spool_material=external_spool_material,
        coating_regions=_describe_coating_regions(scene, coating_height_mm, face_orientation),
        enable_relief=bool(enable_relief),
        enable_base_layer_height_modifier=bool(enable_base_layer_height_modifier),
        backing_planes_mm=backing_planes_mm,
        enable_wipe_tower_auto_placement=bool(enable_wipe_tower_auto_placement),
        base_height_mm=float(base_height_mm),
        color_height_mm=float(color_height_mm),
        face_orientation=face_orientation,
        backing_infill_density_percent=backing_infill_density_percent,
        plate_z_boundaries_um=plate_z_boundaries_um,
        material_export_identities=(
            material_export_identities
            if bool(embed_lumina_materials_metadata and not enable_relief and backing_output != "separate_project")
            else None
        ),
        embed_lumina_materials_metadata=bool(
            embed_lumina_materials_metadata and not enable_relief and backing_output != "separate_project"
        ),
        include_private_material_profiles=include_private_material_profiles,
        lumina_materials_mode=lumina_materials_mode,
        lumina_materials_dir=lumina_materials_dir,
        lumina_materials_live_verify=lumina_materials_live_verify,
    )
    if resolved_project_slot_names:
        writer._set_project_palette(resolved_project_slot_names, preview_colors, source_slot_indices)

    name_to_color: dict[str, tuple[int, int, int]] = {}
    project_slot_indices = {name: idx for idx, name in enumerate(resolved_project_slot_names)}
    color_sources: dict[str, int] = {}
    for idx, slot_name in enumerate(slot_names):
        mesh = scene.geometry.get(slot_name)
        material_name = str(mesh.metadata.get("bambu_material_name") or slot_name) if mesh is not None else slot_name
        resolved_slot_index = project_slot_indices.get(material_name, idx)
        color_rgb, source = _resolve_preview_color_for_slot_name(
            slot_name=material_name,
            slot_index=resolved_slot_index,
            preview_colors=preview_colors,
            palette_index_is_authoritative=material_name in project_slot_indices,
        )
        name_to_color[slot_name] = color_rgb
        color_sources[source] = color_sources.get(source, 0) + 1
        log.debug(
            "Resolved Bambu 3MF slot color",
            extra={
                "event": "bambu_3mf_slot_color_resolved",
                "path": output_path,
                "slot_index": idx,
                "slot_name": slot_name,
                "color_rgb": color_rgb,
                "source": source,
            },
        )

    unmatched = []
    added_count = 0
    for idx, slot_name in enumerate(slot_names):
        mesh = scene.geometry.get(slot_name)
        if mesh is None:
            unmatched.append(slot_name)
            log.debug(
                "Slot mesh not found in scene",
                extra={
                    "event": "bambu_3mf_slot_mesh_missing",
                    "path": output_path,
                    "slot_index": idx,
                    "slot_name": slot_name,
                },
            )
            continue

        color_rgb = name_to_color.get(slot_name, (200, 200, 200))
        writer.add_mesh(mesh, slot_name, color_rgb)
        added_count += 1
        log.debug(
            "Added slot mesh to Bambu 3MF",
            extra={
                "event": "bambu_3mf_slot_mesh_added",
                "path": output_path,
                "slot_index": idx,
                "slot_name": slot_name,
                "color_rgb": color_rgb,
            },
        )

    if unmatched:
        raise ValueError("[BAMBU_3MF] Missing geometries for slot names: " + ", ".join(unmatched))

    log.debug(
        "Prepared Bambu 3MF scene",
        extra={
            "event": "bambu_3mf_scene_prepared",
            "path": output_path,
            "slot_count": len(slot_names),
            "added_count": added_count,
            "color_source_counts": color_sources,
        },
    )

    return writer.export()


export_scene_with_bambu_metadata = export_scene_with_slicer_metadata
