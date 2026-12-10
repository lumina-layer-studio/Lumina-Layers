"""Puzzle 3MF assembly helpers.
拼图模式 3MF 组装辅助工具。

This module converts multiple per-piece 3MF files into a single combined 3MF
that preserves per-piece placement and groups each puzzle piece as a distinct
object in the final package.
本模块用于将多个单块 3MF 组合为一个统一的 3MF，并保留每块拼图的全局位置，
同时让最终文件中的每个拼图块都作为独立对象出现。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any, Mapping, Sequence
import xml.etree.ElementTree as ET
import zipfile

from core.export_materials import cloisonne_wire_material_name, resolve_preview_color_for_slot

if TYPE_CHECKING:
    from utils.fatcat_metadata import MetadataTarget


_PLACEHOLDER_SLOT_NAME_RE = re.compile(r"^Slot\s+\d+$")
_IGNORED_AUXILIARY_NAMES: frozenset[str] = frozenset({"air", "空气"})
_3MF_CORE_NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"


def _is_placeholder_or_ignored_slot_name(name: str) -> bool:
    """Return whether a slot name is empty, a placeholder Slot N, or Air."""
    cleaned = name.strip()
    if not cleaned:
        return True
    if _PLACEHOLDER_SLOT_NAME_RE.fullmatch(cleaned) is not None:
        return True
    return cleaned.casefold() in _IGNORED_AUXILIARY_NAMES


def _read_piece_base_materials_and_types(
    threemf_path: str,
) -> tuple[dict[int, str], dict[int, str]]:
    """Read authoritative base-material names and filament types from a piece 3MF.

    从单块 3MF 读取权威的 ``<basematerials>/<base>`` 名称以及
    ``project_settings.config`` 中的 ``filament_type``，避免把光学槽上的
    ``<part name>`` 别名误判为新增耗材。
    """
    base_names: dict[int, str] = {}
    base_types: dict[int, str] = {}
    path = Path(threemf_path)
    if not path.is_file():
        return base_names, base_types
    try:
        with zipfile.ZipFile(path) as archive:
            model_members = sorted(
                name
                for name in archive.namelist()
                if name.startswith("3D/") and name.endswith(".model")
            )
            group_tag = f"{{{_3MF_CORE_NS}}}basematerials"
            base_tag = f"{{{_3MF_CORE_NS}}}base"
            for member in model_members:
                try:
                    root = ET.fromstring(archive.read(member))
                except (ET.ParseError, KeyError, OSError):
                    continue
                groups = root.findall(f".//{group_tag}")
                for group in groups:
                    bases = group.findall(base_tag)
                    if bases:
                        base_names = {
                            index: (base.get("name") or "").strip()
                            for index, base in enumerate(bases)
                        }
                        break
                if base_names:
                    break
            if "Metadata/project_settings.config" in archive.namelist():
                try:
                    settings = json.loads(
                        archive.read("Metadata/project_settings.config").decode("utf-8")
                    )
                    filament_types = settings.get("filament_type")
                    if isinstance(filament_types, list):
                        for index, value in enumerate(filament_types):
                            cleaned_type = str(value or "").strip()
                            if cleaned_type:
                                base_types[index] = cleaned_type
                except (UnicodeDecodeError, json.JSONDecodeError, KeyError, OSError, TypeError):
                    pass
    except (zipfile.BadZipFile, OSError):
        return {}, {}
    return base_names, base_types


def _resolve_puzzle_auxiliary_slots(
    piece_sources: Sequence[PuzzlePiece3MFSource],
    piece_slots: Sequence[Sequence[Any]],
    slot_names: Sequence[str] | None,
) -> tuple[tuple[str, ...], list[tuple[Any, ...]], dict[str, str]]:
    """Identify genuinely separate auxiliary slots using source <basematerials>.

    基于单块 3MF 的权威 ``<basematerials>/<base>`` 身份识别真正独立的辅助耗材槽位，
    排除光学槽上的构件名别名与 ``Air``/``空气``/``Slot N`` 占位名，并透传源材料类型。
    """
    normalized_optical_list = [
        str(name).strip() for name in (slot_names or ()) if str(name).strip()
    ]
    optical = set(normalized_optical_list)
    auxiliary: list[str] = [
        "Coating",
        cloisonne_wire_material_name(normalized_optical_list),
    ]
    seen = set(auxiliary)
    normalized_piece_slots: list[tuple[Any, ...]] = []
    aux_material_types: dict[str, str] = {}

    for piece_source, slots in zip(piece_sources, piece_slots):
        base_names, base_types = _read_piece_base_materials_and_types(
            piece_source.threemf_path
        )
        has_authoritative_bases = bool(base_names)
        normalized_slots: list[Any] = []
        for slot in slots:
            slot_id = int(slot.slot_id)
            raw_name = str(getattr(slot, "slot_name", "") or "").strip()
            base_name = base_names.get(slot_id, "").strip()
            if has_authoritative_bases:
                if not _is_placeholder_or_ignored_slot_name(base_name):
                    effective_slot = (
                        replace(slot, slot_name=base_name)
                        if slot.slot_name != base_name
                        else slot
                    )
                    normalized_slots.append(effective_slot)
                    if base_name not in optical:
                        if base_name not in seen:
                            seen.add(base_name)
                            auxiliary.append(base_name)
                        src_type = (
                            base_types.get(slot_id)
                            or str(getattr(slot, "material_type", "") or "").strip()
                        )
                        if src_type and base_name not in aux_material_types:
                            aux_material_types[base_name] = src_type
                else:
                    effective_slot = (
                        replace(slot, slot_name=raw_name)
                        if slot.slot_name != raw_name
                        else slot
                    )
                    normalized_slots.append(effective_slot)
            else:
                effective_slot = (
                    replace(slot, slot_name=raw_name)
                    if slot.slot_name != raw_name
                    else slot
                )
                normalized_slots.append(effective_slot)
                if (
                    not _is_placeholder_or_ignored_slot_name(raw_name)
                    and raw_name not in optical
                ):
                    if raw_name not in seen:
                        seen.add(raw_name)
                        auxiliary.append(raw_name)
                    src_type = (
                        base_types.get(slot_id)
                        or str(getattr(slot, "material_type", "") or "").strip()
                    )
                    if src_type and raw_name not in aux_material_types:
                        aux_material_types[raw_name] = src_type
        normalized_piece_slots.append(tuple(normalized_slots))

    return tuple(auxiliary), normalized_piece_slots, aux_material_types


@dataclass(frozen=True)
class PuzzlePiece3MFSource:
    """Per-piece source metadata for combined 3MF export.
    组合导出时每个拼图块的源文件元数据。

    Attributes:
        label: Stable piece label such as ``A1``.
            稳定的拼图块编号，例如 ``A1``。
        threemf_path: Path to the generated per-piece 3MF file.
            单块 3MF 文件路径。
        offset_x_mm: Global X offset in millimeters.
            拼图块在总装配中的全局 X 偏移，单位毫米。
        offset_y_mm: Global Y offset in millimeters.
            拼图块在总装配中的全局 Y 偏移，单位毫米。
    """

    label: str
    threemf_path: str
    offset_x_mm: float
    offset_y_mm: float


def assemble_puzzle_3mf(
    piece_sources: list[PuzzlePiece3MFSource],
    piece_slots: Sequence[Sequence[Any]],
    output_path: str,
    slot_names: list[str] | None,
    preview_colors: dict[object, object] | None,
    slot_index_by_name: Mapping[str, int] | None,
    printer_id: str,
    nozzle_size: str,
    device_profile_id: str | None,
    build_plate_id: str | None,
    overview_png_bytes: bytes | None,
    metadata_target: MetadataTarget,
    enable_wipe_tower_auto_placement: bool = True,
    material_types: Mapping[str, str | None] | None = None,
    native_filament_profiles: Mapping[str, str] | None = None,
    external_spool_material: str | None = None,
    separate_print_positions: bool = False,
) -> str:
    """Write puzzle metadata through Fat Cat while retaining Lumina placement.

    拼图位置仍由 Lumina 计算；最终元数据由 Fat Cat 合成并交给 neroued 写包。

    Args:
        piece_sources: Generated piece 3MFs with Lumina-computed offsets.
            Lumina 已计算偏移量的拼图单块 3MF。
        piece_slots: Source material identities for each piece 3MF.
            每个拼图单块 3MF 的源材料槽位身份。
        output_path: Destination 3MF path. (输出 3MF 路径)
        slot_names: Ordered global puzzle palette. (全局拼图调色板顺序)
        preview_colors: Product colors for the ordered palette.
            全局调色板对应的产品颜色。
        slot_index_by_name: Business palette slot to source-array index.
            业务调色板槽位到源数组索引的映射。
        printer_id: Selected Lumina printer profile. (所选 Lumina 打印机配置)
        nozzle_size: Selected nozzle size. (所选喷嘴尺寸)
        device_profile_id: Explicit slicer device profile. (明确的切片器设备配置)
        build_plate_id: Explicit native build plate. (明确的原生打印板)
        overview_png_bytes: Combined puzzle overview image. (拼图总览图字节)
        metadata_target: Explicit Fat Cat target selected by the API route.
            API 路由明确选择的 Fat Cat 目标。
        enable_wipe_tower_auto_placement: Whether to solve one final layout.
            是否求解一次最终擦料塔布局。
        material_types: Known types for the full palette. 全局调色板已知材料类型。
        native_filament_profiles: Resolved native presets for sparse slots.
            补齐稀疏槽位时沿用已明确选择的原生预设。

    Returns:
        str: Written 3MF path. (写出的 3MF 路径)

    Raises:
        ValueError: If the source count and material-slot count differ or no
            source pieces are supplied. (源文件与材料槽位数量不匹配或没有源块时抛出)
    """
    if not piece_sources:
        raise ValueError("Puzzle 3MF assembly received no piece sources.")
    if len(piece_sources) != len(piece_slots):
        raise ValueError("Puzzle piece sources and material slots must have equal length.")

    from utils.slicer_3mf_writer import MergedSlicer3MFWriter, MergedItem

    normalized_slot_names = (
        [str(name).strip() for name in slot_names if str(name).strip()]
        if slot_names
        else None
    )
    normalized_slot_index_by_name = (
        {str(key).strip(): int(value) for key, value in slot_index_by_name.items()}
        if slot_index_by_name is not None
        else None
    )
    resolved_material_types: dict[str, str | None] = {
        str(key).strip(): value for key, value in (material_types or {}).items()
    }
    resolved_native_profiles: dict[str, str] = {
        str(key).strip(): value
        for key, value in (native_filament_profiles or {}).items()
    }

    auxiliary_names, normalized_piece_slots, aux_material_types = (
        _resolve_puzzle_auxiliary_slots(
            piece_sources, piece_slots, normalized_slot_names,
        )
    )
    if normalized_slot_names:
        normalized_slot_names = list(normalized_slot_names)
        preview_colors = dict(preview_colors or {})
        for name in auxiliary_names:
            slot = next(
                (
                    s
                    for slots in normalized_piece_slots
                    for s in slots
                    if str(s.slot_name).strip() == name
                ),
                None,
            )
            if slot is not None:
                if name not in normalized_slot_names:
                    normalized_slot_names.append(name)
                preview_colors[name] = _resolve_preview_rgb_for_material_name(
                    name, slot.slot_id, None, slot.preview_color,
                )
                if not resolved_material_types.get(name) and name in aux_material_types:
                    resolved_material_types[name] = aux_material_types[name]
    selected_piece_slots = _select_puzzle_palette_slots(
        piece_slots=normalized_piece_slots,
        slot_names=normalized_slot_names,
        preview_colors=preview_colors,
        slot_index_by_name=normalized_slot_index_by_name,
        auxiliary_names=auxiliary_names,
    )

    # MergedItem translations are bbox minima; puzzle offsets use build_transforms below.
    items = [
        MergedItem(
            source_filename=piece_source.label,
            source_3mf_path=Path(piece_source.threemf_path),
            slots=tuple(slots),
            tx_mm=0.0,
            ty_mm=0.0,
        )
        for piece_source, slots in zip(piece_sources, selected_piece_slots)
    ]
    build_transforms = [
        [
            1.0, 0.0, 0.0,
            0.0, 1.0, 0.0,
            0.0, 0.0, 1.0,
            piece_source.offset_x_mm,
            piece_source.offset_y_mm,
            0.0,
        ]
        for piece_source in piece_sources
    ]
    MergedSlicer3MFWriter().write_puzzle(
        items,
        Path(output_path),
        build_transforms=build_transforms,
        **({"separate_print_positions": True} if separate_print_positions else {}),
        overview_png_bytes=overview_png_bytes,
        metadata_target=metadata_target,
        printer_id=printer_id,
        nozzle_size=nozzle_size,
        device_profile_id=device_profile_id,
        build_plate_id=build_plate_id,
        enable_wipe_tower_auto_placement=enable_wipe_tower_auto_placement,
        external_spool_material=external_spool_material,
        source_materials=[
            {"name": name, "colour": _rgb_to_hex(_resolve_preview_rgb_for_material_name(
                name, index, preview_colors, "#C8C8C8")),
             "material_type": resolved_material_types.get(name),
             **({"native_filament_profile_name": resolved_native_profiles[name]}
                if name in resolved_native_profiles else {})}
            for index, name in enumerate(normalized_slot_names or [])
        ],
    )
    return output_path


def _select_puzzle_palette_slots(
    *,
    piece_slots: Sequence[Sequence[Any]],
    slot_names: list[str] | None,
    preview_colors: dict[object, object] | None,
    slot_index_by_name: Mapping[str, int] | None,
    auxiliary_names: tuple[str, ...] = ("Coating",),
) -> list[tuple[Any, ...]]:
    """Select each source's slots in the final global puzzle palette order.

    按最终全局拼图调色板顺序，为每份源项目选出并重排对应槽位。
    """

    palette = [str(name).strip() for name in (slot_names or []) if str(name).strip()]
    if not palette:
        return [
            tuple(
                slot
                if getattr(slot, "source_slot_index", None) is not None
                else replace(slot, source_slot_index=int(slot.slot_id))
                for slot in source_slots
            )
            for source_slots in piece_slots
        ]

    source_indexes = (
        {str(key).strip(): int(value) for key, value in slot_index_by_name.items()}
        if slot_index_by_name is not None
        else {name: index for index, name in enumerate(palette)}
    )
    normalized_auxiliary = {str(name).strip() for name in auxiliary_names if str(name).strip()}
    optical_palette_size = sum(name not in normalized_auxiliary for name in palette)
    selected_by_piece: list[tuple[Any, ...]] = []
    for source_slots in piece_slots:
        slots_by_index = {int(slot.slot_id): slot for slot in source_slots}
        named_indexes = {
            int(slot.slot_id)
            for slot in source_slots
            if str(slot.slot_name).strip() in palette
        }
        used_indexes: set[int] = set()
        selected: list[Any] = []
        for output_index, name in enumerate(palette):
            source_index = int(source_indexes.get(name, output_index))
            source_slot = next(
                (slot for slot in source_slots if str(slot.slot_name).strip() == name),
                None,
            )
            if source_slot is None and name not in normalized_auxiliary and len(source_slots) >= optical_palette_size:
                # Full piece palettes retain unused slots as "Slot N".
                # ColorSystem.map indexes layer codes, which can differ from
                # the exported palette order. Never borrow another named slot.
                for candidate_index in dict.fromkeys((output_index, source_index)):
                    if candidate_index not in named_indexes and candidate_index not in used_indexes:
                        source_slot = slots_by_index.get(candidate_index)
                        if source_slot is not None:
                            break
            if source_slot is None:
                # A sparse piece contributes only its real source slots.
                # The library completes genuinely absent global selections.
                continue
            source_index = int(source_slot.slot_id)
            if source_index in used_indexes:
                continue
            used_indexes.add(source_index)
            preview_color = _rgb_to_hex(
                _resolve_preview_rgb_for_material_name(
                    material_name=name,
                    material_index=output_index,
                    preview_colors=preview_colors,
                    fallback_hex=source_slot.preview_color,
                )
            )
            selected.append(
                replace(
                    source_slot,
                    slot_id=output_index,
                    slot_name=name,
                    preview_color=preview_color,
                    source_slot_index=source_index,
                )
            )
        selected_by_piece.append(tuple(selected))
    return selected_by_piece


def _resolve_preview_rgb_for_material_name(
    material_name: str,
    material_index: int,
    preview_colors: dict[object, object] | None,
    fallback_hex: str,
) -> tuple[int, int, int]:
    """Resolve the RGB color for one global material name.

    为全局材料名称解析 RGB 颜色。
    """

    color_rgb, source = resolve_preview_color_for_slot(
        material_name, material_index, preview_colors or {},
        palette_index_is_authoritative=True,
    )
    if source != "fallback":
        return color_rgb
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", fallback_hex):
        return (
            int(fallback_hex[1:3], 16),
            int(fallback_hex[3:5], 16),
            int(fallback_hex[5:7], 16),
        )

    return color_rgb


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    """Convert RGB channels to a stable hex color string.

    将 RGB 通道转换为稳定的十六进制颜色字符串。
    """

    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"
