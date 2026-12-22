"""Local material archive save/edit/delete, import/export, and listing."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import uuid
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, ParamSpec, Sequence, TypeVar

from api.structured_logging import get_logger
from core.errors import MaterialSyncBusyError
from core.filament_display import filament_display
from . import (
    material_access,
    material_files,
    material_package,
    material_registry_client,
    material_runs,
    material_sync,
)

_log = get_logger(__name__)
_MaterialArgs = ParamSpec("_MaterialArgs")
_MaterialResult = TypeVar("_MaterialResult")


def material_library_lock(materials_dir: str | Path | None = None) -> material_sync._MaterialSyncRefreshFileLock:
    """Serialize publication, rollback, and export on the same library lock as sync."""
    return material_sync._MaterialSyncRefreshFileLock(Path(materials_dir or material_files.MATERIALS_DIR))


def _lock_material_mutation(
    operation: Callable[_MaterialArgs, _MaterialResult],
) -> Callable[_MaterialArgs, _MaterialResult]:
    @wraps(operation)
    def locked(*args: _MaterialArgs.args, **kwargs: _MaterialArgs.kwargs) -> _MaterialResult:
        # Core writers expose the library root as a keyword-only override.
        with material_library_lock(kwargs.get("materials_dir")):
            return operation(*args, **kwargs)

    return locked


def _write_material_json(path: Path, payload: dict[str, Any]) -> None:
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(payload, temporary, ensure_ascii=False, indent=2)
            temporary.flush()
            os.fsync(temporary.fileno())
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


@dataclass(frozen=True)
class MaterialArchiveSaveResult:
    """Persistent material archive save result.
    持久化耗材归档保存结果。

    Attributes:
        archive_path: Saved material archive JSON path. (保存后的耗材归档 JSON 路径)
        stage_a_params_path: Saved Stage A parameter JSON path. (保存后的 Stage A 参数 JSON 路径)
        material_summary: Archive summary for UI/API. (用于 UI/API 的归档摘要)
    """

    archive_path: str
    stage_a_params_path: str
    material_summary: dict[str, Any]


@dataclass(frozen=True)
class MaterialArchiveDeleteResult:
    """Persistent material archive delete result.
    持久化耗材归档删除结果。

    Attributes:
        directory_name: Deleted material directory name. (删除的耗材目录名)
        material_name: Deleted material name. (删除的耗材名称)
        deleted_path: Deleted material directory path. (删除的耗材目录路径)
    """

    directory_name: str
    material_name: str
    deleted_path: str


@dataclass(frozen=True)
class MaterialArchiveUpdateResult:
    """Persistent material archive metadata update result.
    持久化耗材归档元数据更新结果。

    Attributes:
        archive_path: Updated material archive JSON path. (更新后的耗材归档 JSON 路径)
        stage_a_params_path: Updated Stage A parameter JSON path. (更新后的 Stage A 参数 JSON 路径)
        material_summary: Archive summary for UI/API. (用于 UI/API 的归档摘要)
    """

    archive_path: str
    stage_a_params_path: str
    material_summary: dict[str, Any]


@dataclass(frozen=True)
class MaterialArchiveExportResult:
    """Persistent material archive export result.
    持久化耗材归档导出结果。

    Attributes:
        archive_path: Generated ZIP archive path. (生成的 ZIP 归档路径)
        download_filename: Suggested download filename. (建议下载文件名)
        exported_directory_names: Exported saved-material directory names. (导出的耗材目录名)
    """

    archive_path: str
    download_filename: str
    exported_directory_names: list[str]


@dataclass(frozen=True)
class MaterialArchiveImportResult:
    """Persistent material archive import result.
    持久化耗材归档导入结果。

    Attributes:
        imported_materials: Imported material summaries for UI/API. (用于 UI/API 的导入耗材摘要)
    """

    imported_materials: list[dict[str, Any]]


def _valid_backing_ref(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    from pydantic import ValidationError
    from .measurement import BackingRef
    try:
        return BackingRef.model_validate(raw).model_dump()
    except (ValidationError, TypeError, ValueError):
        return None


def _material_summary_from_saved_archive(
    target_root: Path,
    material_dir: Path,
    archive_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    archive_path = material_dir / "material.json"
    payload = archive_payload or material_files._load_json_object(
        archive_path,
        "Saved material archive is not valid UTF-8 JSON",
    )
    relative_directory_name = material_files._relative_directory_name(target_root, material_dir)
    stage_a_params_path = material_files._resolve_stage_a_params_path(material_dir, payload)
    if not stage_a_params_path.exists():
        raise FileNotFoundError(
            f"Saved Stage A parameters not found for material: {relative_directory_name}"
        )
    verification_runs = payload.get("verification_runs")
    try:
        verification_count = int(
            payload.get("verification_count")
            or (len(verification_runs) if isinstance(verification_runs, list) else 1)
            or 1
        )
    except (TypeError, ValueError):
        verification_count = len(verification_runs) if isinstance(verification_runs, list) and verification_runs else 1
    brand_value = material_files._saved_material_brand_from_archive_payload(
        payload,
        relative_directory_name,
    )
    material_name = str(payload.get("material_name") or material_dir.name)
    picker_metadata = material_files._picker_metadata_from_archive(
        payload,
        material_name=material_name,
        relative_directory_name=relative_directory_name,
    )
    aggregation = payload.get("aggregation") if isinstance(payload.get("aggregation"), dict) else None
    aggregation_method: str | None = None
    aggregation_selection: dict[str, Any] | None = None
    if isinstance(aggregation, dict):
        method_value = aggregation.get("method")
        if isinstance(method_value, str):
            aggregation_method = method_value
        selection_value = aggregation.get("selection")
        if isinstance(selection_value, dict):
            aggregation_selection = material_files._json_clone(selection_value)
    usage_payload = material_files._load_usage_payload(material_dir)
    return {
        "material_name": material_name,
        "directory_name": relative_directory_name,
        "brand": brand_value,
        **picker_metadata,
        "archive_path": str(archive_path),
        "stage_a_params_path": str(stage_a_params_path),
        "verification_count": verification_count,
        "created_at": payload.get("created_at"),
        "updated_at": payload.get("updated_at") or payload.get("created_at"),
        # Aggregation diagnostics surfaced to the frontend so the user
        # can see which historical runs participated in the joint refit
        # and which were excluded by the bias filter / cross-val ranking.
        # (聚合诊断信息透传给前端用于"合并诊断"折叠区)
        "aggregation_method": aggregation_method,
        "aggregation_selection": aggregation_selection,
        "usage_total": int(usage_payload.get("total") or 0),
        "usage_by_color_mode": dict(usage_payload.get("by_color_mode") or {}),
        "usage_last_used_at": usage_payload.get("last_used_at"),
        "usage_last_used_color_mode": usage_payload.get("last_used_color_mode"),
    }


def _saved_material_library_item_from_archive(
    target_root: Path,
    material_dir: Path,
    archive_payload: dict[str, Any],
) -> dict[str, Any]:
    archive_path = material_dir / "material.json"
    stage_a_path = material_files._resolve_stage_a_params_path(material_dir, archive_payload)
    archive_payload = dict(archive_payload)
    for field in ("fit_summary", "material_summary"):
        if not isinstance(archive_payload.get(field), dict):
            archive_payload[field] = {}
    fit_summary = archive_payload["fit_summary"]
    material_summary = archive_payload["material_summary"]
    overall_validation = fit_summary.get("overall_validation")
    if not isinstance(overall_validation, dict):
        overall_validation = {}
    estimated_rgb = material_summary.get("estimated_rgb")
    if not isinstance(estimated_rgb, list):
        estimated_rgb = []
    try:
        estimated_rgb_values = [int(value) for value in estimated_rgb[:3]]
    except (TypeError, ValueError):
        estimated_rgb_values = []
    verification_runs = material_runs._load_existing_verification_runs(
        material_dir,
        archive_payload,
    )
    verification_history = material_runs._summarize_verification_runs(verification_runs)
    try:
        verification_count = int(
            archive_payload.get("verification_count")
            or len(verification_history)
            or 1
        )
    except (TypeError, ValueError):
        verification_count = len(verification_history) or 1

    relative_directory_name = material_files._relative_directory_name(target_root, material_dir)
    brand_value = material_files._saved_material_brand_from_archive_payload(
        archive_payload,
        relative_directory_name,
    )
    material_name = str(
        archive_payload.get("material_name") or material_dir.name
    )
    picker_metadata = material_files._picker_metadata_from_archive(
        archive_payload,
        material_name=material_name,
        relative_directory_name=relative_directory_name,
    )
    usage_payload = material_files._load_usage_payload(material_dir)
    return {
        "display": {
            **filament_display(archive_payload),
            **filament_display(archive_payload.get("display")),
            **material_runs.measured_gradient_preview(archive_payload),
        } or None,
        "material_name": material_name,
        "directory_name": relative_directory_name,
        "brand": brand_value,
        **picker_metadata,
        "created_at": archive_payload.get("created_at"),
        "updated_at": archive_payload.get("updated_at")
        or archive_payload.get("created_at"),
        "archive_path": str(archive_path),
        "stage_a_params_path": (
            str(stage_a_path) if stage_a_path.exists() else None
        ),
        "estimated_rgb": estimated_rgb_values,
        "layer_height_mm": material_summary.get("layer_height_mm"),
        "mean_delta_e": overall_validation.get("mean_delta_e"),
        "verification_count": verification_count,
        "verification_history": verification_history,
        "backing_ref": _valid_backing_ref(archive_payload.get("backing_ref")),
        # Usage statistics (sidecar file, never gates main flow):
        # 使用次数（边车文件，缺失/损坏时回退为 0，不阻塞主流程）
        "usage_total": int(usage_payload.get("total") or 0),
        "usage_by_color_mode": dict(usage_payload.get("by_color_mode") or {}),
        "usage_last_used_at": usage_payload.get("last_used_at"),
        "usage_last_used_color_mode": usage_payload.get("last_used_color_mode"),
    }


@_lock_material_mutation
def save_stage_a_material_archive(
    *,
    material_name: str,
    params_payload: dict[str, Any],
    fit_summary: dict[str, Any],
    source_summary: dict[str, Any],
    material_summary: dict[str, Any],
    materials_dir: str | None = None,
    existing_directory_name: str | None = None,
    save_mode: str = "merge",
    brand: str | None = None,
) -> MaterialArchiveSaveResult:
    """Persist a Stage A material archive into the project materials directory.
    将 Stage A 耗材档案持久化保存到项目 materials 目录。

    Args:
        material_name: User-provided material name. (用户输入的耗材名称)
        params_payload: Stage A payload to persist. (待保存的 Stage A 数据)
        fit_summary: Stage A fit summary. (Stage A 拟合摘要)
        source_summary: Input-source metadata. (输入来源元数据)
        material_summary: Material extraction summary. (耗材提取摘要)
        materials_dir: Optional override output directory. (可选的输出目录覆盖)
        existing_directory_name: Optional existing material directory to update. (可选的已有耗材目录名)
        save_mode: ``"merge"`` to append to existing verification runs and
            aggregate, or ``"override"`` to replace all previous runs with the
            current result only. (合并已有验证或覆盖)
        brand: Optional brand sub-directory. When provided and creating a new
            material, the archive is stored under
            ``materials/<brand>/<material_name>/``. Ignored when
            ``existing_directory_name`` is provided. (可选的品牌子目录名称)

    Returns:
        MaterialArchiveSaveResult: Saved archive information. (保存结果)
    """
    if save_mode not in ("merge", "override"):
        raise ValueError(f"Invalid save_mode: {save_mode!r}, expected 'merge' or 'override'")
    target_root = Path(materials_dir or material_files.MATERIALS_DIR)
    target_root.mkdir(parents=True, exist_ok=True)
    archive_path: Path
    created_at: str
    final_material_name = material_name
    final_brand: str | None = None
    picker_metadata: dict[str, str] = {}
    verification_runs: list[dict[str, Any]] = []
    existing_archive_payload: dict[str, Any] = {}
    if existing_directory_name:
        material_dir = material_files._resolve_material_dir(target_root, existing_directory_name)
        archive_path = material_dir / "material.json"
        if not archive_path.exists():
            raise FileNotFoundError(f"Saved material archive not found: {existing_directory_name}")
        try:
            existing_archive_payload = json.loads(archive_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("Existing material archive is not valid UTF-8 JSON") from exc
        created_at = str(existing_archive_payload.get("created_at") or material_files._now_iso())
        final_material_name = str(existing_archive_payload.get("material_name") or material_name)
        final_brand = material_files._saved_material_brand_from_archive_payload(
            existing_archive_payload,
            material_files._relative_directory_name(target_root, material_dir),
        )
        for key in material_files._MATERIAL_PICKER_METADATA_KEYS:
            value = material_files._clean_optional_archive_text(
                existing_archive_payload.get(key)
            )
            if value is not None:
                picker_metadata[key] = value
        if save_mode == "merge":
            verification_runs = material_runs._load_existing_verification_runs(material_dir, existing_archive_payload)
    else:
        sanitized_brand = None
        if isinstance(brand, str) and brand.strip():
            sanitized_brand = brand.strip()
        final_brand = sanitized_brand
        material_dir = material_files._unique_material_dir(
            target_root, material_name, brand=sanitized_brand
        )
        material_dir.mkdir(parents=True, exist_ok=True)
        archive_path = material_dir / "material.json"
        created_at = material_files._now_iso()
    if "material_profile_id" not in picker_metadata:
        picker_metadata["material_profile_id"] = f"profile_{uuid.uuid4().hex}"

    new_image_source = material_runs._coerce_image_source(source_summary.get("image_source"))
    if save_mode == "merge" and verification_runs:
        existing_image_sources = material_runs._collect_run_image_sources(verification_runs)
        # Two physically inconsistent sources cannot be safely merged: their
        # (E, k) live in different "white-balanced reference" frames so any
        # combined refit (or even a parameter mean) is meaningless.
        # Reject the merge with an actionable error so the user can either
        # re-shoot the new capture in the same mode or drop into ``override``.
        # 两种来源的样本不可混合聚合：它们的 (E, k) 处于不同的"白平衡参考系"，
        # 任何合并重拟合或参数均值都没有物理意义。明确拒绝并给出 actionable
        # 错误，让用户要么按相同来源重拍，要么改用 override 模式。
        if (
            existing_image_sources
            and new_image_source not in existing_image_sources
            and new_image_source is not None
        ):
            existing_label = ", ".join(sorted(existing_image_sources))
            raise ValueError(
                "Cannot merge gradient-card captures from different image "
                f"sources: existing runs use [{existing_label}] but the new "
                f"capture is tagged '{new_image_source}'. Re-capture the new "
                "card in the same mode, or use save_mode='override' to "
                "discard previous verification runs."
            )
    verification_runs.append(
        material_runs._build_verification_run(
            params_payload=params_payload,
            fit_summary=fit_summary,
            material_summary=material_summary,
            source_summary=source_summary,
        )
    )

    # Compute the cross-material session reference once per save call.
    # We anchor on the freshly appended run's ``captured_at`` and the
    # current ``image_source`` so the median is drawn only from captures
    # that share the same physical lighting/exposure context. The
    # current material directory is excluded from the walk so its own
    # historical reading does not anchor the median against which it
    # would later be compared (i.e. self-anchoring is forbidden).
    # When no qualifying samples exist (first calibration session,
    # mismatched image source, etc.) the helper returns ``None`` and
    # ``_aggregate_stage_a_runs`` falls back to legacy selection.
    # 一次保存只算一次 session 中位数；锚点是新 run 的捕获时间 + image_source。
    # 排除当前材料目录避免自我参照；无匹配样本时返回 None，落回旧逻辑。
    fresh_run_captured_at = (
        verification_runs[-1].get("captured_at")
        if verification_runs and isinstance(verification_runs[-1], dict)
        else None
    )
    session_white_c0_reference = material_runs._compute_session_white_c0_reference(
        target_root,
        image_source=new_image_source,
        captured_at_iso=(
            fresh_run_captured_at
            if isinstance(fresh_run_captured_at, str)
            else None
        ),
        exclude_directory=material_dir,
    )

    payload, aggregated_fit_summary, aggregated_material_summary = material_runs._aggregate_stage_a_runs(
        material_name=final_material_name,
        params_payload=params_payload,
        fit_summary=fit_summary,
        material_summary=material_summary,
        verification_runs=verification_runs,
        session_white_c0_reference=session_white_c0_reference,
    )

    stage_a_params_path = material_dir / "stage_A_parameters.json"

    updated_at = material_files._now_iso()
    archive_aggregation_method = str(
        ((payload.get("meta") or {}).get("aggregation_method"))
        or "mean"
    )
    archive_selection = (payload.get("meta") or {}).get("selection")
    if not isinstance(archive_selection, dict):
        archive_selection = None
    image_source_tags = material_runs._collect_run_image_sources(verification_runs)
    if not image_source_tags:
        image_source_label: str | None = None
    elif len(image_source_tags) == 1:
        image_source_label = next(iter(image_source_tags))
    else:
        # Cannot happen in normal flow because the merge-consistency check
        # rejects mixed sources earlier, but if it ever does (e.g. legacy
        # archive seeded with mixed sources), preserve the truth so audits
        # can flag it instead of silently picking one.
        # 正常流程不会触发；保留真实状态便于审计而非偷偷择一。
        image_source_label = "mixed"
    archive_payload = {
        # Keep optional measurement evidence and device extensions across refits.
        **existing_archive_payload,
        "schema_version": "1.1",
        "kind": "lumina_stage_a_material",
        "material_name": final_material_name,
        "brand": final_brand,
        **picker_metadata,
        "created_at": created_at,
        "updated_at": updated_at,
        "stage_a_params_file": stage_a_params_path.name,
        "fit_summary": aggregated_fit_summary,
        "material_summary": aggregated_material_summary,
        "source": material_files._json_clone(source_summary),
        "verification_count": len(verification_runs),
        "verification_runs": verification_runs,
        "aggregation": {
            "method": archive_aggregation_method,
            "aggregated_at": updated_at,
            "image_source": image_source_label,
            "selection": archive_selection,
        },
    }
    _write_material_json(stage_a_params_path, payload)
    _write_material_json(archive_path, archive_payload)

    result_summary = _material_summary_from_saved_archive(
        target_root,
        material_dir,
        archive_payload,
    )
    material_files._invalidate_material_library_cache(target_root)
    return MaterialArchiveSaveResult(
        archive_path=str(archive_path),
        stage_a_params_path=str(stage_a_params_path),
        material_summary=result_summary,
    )


_ESTIMATED_RGB_UNSET: Any = object()


def _validate_estimated_rgb_override(value: Sequence[int]) -> list[int]:
    """Validate and normalize a user-supplied sRGB override triplet.
    校验并归一化用户提供的 sRGB 覆盖三元组。

    Args:
        value: Iterable of 3 integer channels in [0, 255]. (3 个 [0, 255] 内整数通道)

    Returns:
        Normalized ``[R, G, B]`` list of ints. (归一化后的 ``[R, G, B]`` 整数列表)

    Raises:
        ValueError: If the value is not a 3-length iterable of valid channels.
    """
    if isinstance(value, (str, bytes)) or not hasattr(value, "__iter__"):
        raise ValueError("estimated_rgb must be a 3-element sequence of integers")
    channels = list(value)
    if len(channels) != 3:
        raise ValueError("estimated_rgb must contain exactly 3 channels")
    normalized: list[int] = []
    for channel in channels:
        try:
            channel_int = int(channel)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "estimated_rgb channels must be integers in [0, 255]"
            ) from exc
        if not 0 <= channel_int <= 255:
            raise ValueError(
                "estimated_rgb channels must be integers in [0, 255]"
            )
        normalized.append(channel_int)
    return normalized


@_lock_material_mutation
def update_saved_stage_a_material_archive_metadata(
    *,
    directory_name: str,
    material_name: str,
    brand: str | None = None,
    estimated_rgb: Sequence[int] | Any = _ESTIMATED_RGB_UNSET,
    materials_dir: str | None = None,
) -> MaterialArchiveUpdateResult:
    """Update editable metadata on a saved Stage A material archive.
    更新已保存 Stage A 耗材档案的可编辑元数据。

    Args:
        directory_name: Saved material directory name. (已保存的耗材目录名)
        material_name: Updated user-facing material name. (更新后的耗材名称)
        brand: Updated optional brand label. (更新后的可选品牌标签)
        estimated_rgb: Optional user-overridden display sRGB ``[R, G, B]``
            triplet. Pass ``_ESTIMATED_RGB_UNSET`` (default) to leave the
            previously stored value unchanged. (可选的用户覆盖显示 sRGB 三元组;
            默认 ``_ESTIMATED_RGB_UNSET`` 时保留原值不变)
        materials_dir: Optional materials root override. (可选的 materials 根目录覆盖)

    Returns:
        MaterialArchiveUpdateResult: Updated archive information. (更新结果)
    """
    cleaned_material_name = str(material_name).strip()
    if not cleaned_material_name:
        raise ValueError("material_name is required")
    cleaned_brand = None
    if isinstance(brand, str):
        stripped_brand = brand.strip()
        cleaned_brand = stripped_brand or None

    normalized_estimated_rgb: list[int] | None
    if estimated_rgb is _ESTIMATED_RGB_UNSET:
        normalized_estimated_rgb = None
    else:
        normalized_estimated_rgb = _validate_estimated_rgb_override(estimated_rgb)

    target_root = Path(materials_dir or material_files.MATERIALS_DIR)
    material_dir = material_files._resolve_material_dir(target_root, directory_name)
    archive_path = material_dir / "material.json"
    if not archive_path.exists():
        raise FileNotFoundError(f"Saved material archive not found: {directory_name}")
    archive_payload = material_files._load_json_object(
        archive_path,
        "Existing material archive is not valid UTF-8 JSON",
    )
    stage_a_params_path = material_files._resolve_stage_a_params_path(material_dir, archive_payload)
    if not stage_a_params_path.exists():
        raise FileNotFoundError(
            f"Saved Stage A parameters not found for material: {directory_name}"
        )
    stage_a_payload = material_files._load_json_object(
        stage_a_params_path,
        "Saved Stage A parameters are not valid UTF-8 JSON",
    )

    updated_at = material_files._now_iso()
    archive_payload["material_name"] = cleaned_material_name
    archive_payload["brand"] = cleaned_brand
    archive_payload["updated_at"] = updated_at
    if normalized_estimated_rgb is not None:
        material_summary = archive_payload.get("material_summary")
        if not isinstance(material_summary, dict):
            material_summary = {}
            archive_payload["material_summary"] = material_summary
        material_summary["estimated_rgb"] = normalized_estimated_rgb
    fit_summary = archive_payload.get("fit_summary")
    if isinstance(fit_summary, dict):
        fit_summary["colors"] = [cleaned_material_name]
    updated_stage_a_payload = material_runs._update_stage_a_payload_material_name(
        stage_a_payload,
        cleaned_material_name,
    )
    _write_material_json(archive_path, archive_payload)
    _write_material_json(stage_a_params_path, updated_stage_a_payload)

    material_files._invalidate_material_library_cache(target_root)
    return MaterialArchiveUpdateResult(
        archive_path=str(archive_path),
        stage_a_params_path=str(stage_a_params_path),
        material_summary=_saved_material_library_item_from_archive(
            target_root,
            material_dir,
            archive_payload,
        ),
    )


@_lock_material_mutation
def delete_saved_stage_a_material_archive(
    *,
    directory_name: str,
    materials_dir: str | None = None,
) -> MaterialArchiveDeleteResult:
    """Delete a saved Stage A material archive directory.
    删除已保存的 Stage A 耗材档案目录。

    Args:
        directory_name: Saved material directory name. (已保存的耗材目录名)
        materials_dir: Optional override output directory. (可选的输出目录覆盖)

    Returns:
        MaterialArchiveDeleteResult: Deleted archive information. (删除结果)
    """
    target_root = Path(materials_dir or material_files.MATERIALS_DIR)
    material_dir = material_files._resolve_material_dir(target_root, directory_name)
    archive_path = material_dir / "material.json"
    material_name = material_dir.name
    if archive_path.exists():
        try:
            archive_payload = json.loads(archive_path.read_text(encoding="utf-8"))
            material_name = str(archive_payload.get("material_name") or material_name)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            material_name = material_dir.name
    relative_directory_name = material_files._relative_directory_name(target_root, material_dir)
    deleted_path = str(material_dir)
    parent_dir = material_dir.parent
    shutil.rmtree(material_dir)
    material_files._prune_empty_parents(parent_dir, target_root)
    material_files._invalidate_material_library_cache(target_root)
    return MaterialArchiveDeleteResult(
        directory_name=relative_directory_name,
        material_name=material_name,
        deleted_path=deleted_path,
    )


def export_saved_stage_a_material_archives(
    *,
    directory_names: list[str],
    materials_dir: str | None = None,
    output_path: str | None = None,
) -> MaterialArchiveExportResult:
    """Export one or more saved Stage A material archives into a ZIP file.
    导出一个或多个已保存的 Stage A 耗材档案为 ZIP 文件。

    Args:
        directory_names: Saved material directory names to export. (要导出的耗材目录名)
        materials_dir: Optional materials root override. (可选的 materials 根目录覆盖)
        output_path: Optional ZIP output path override. (可选的 ZIP 输出路径覆盖)

    Returns:
        MaterialArchiveExportResult: Generated ZIP archive metadata. (生成的 ZIP 归档信息)
    """
    normalized_names = material_files._normalize_material_directory_names(directory_names)
    target_root = Path(materials_dir or material_files.MATERIALS_DIR)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    download_filename = f"lumina_materials_{len(normalized_names)}_{timestamp}.zip"
    zip_output_path = (
        Path(output_path)
        if isinstance(output_path, str) and output_path.strip()
        else Path(material_files.TEMP_DIR) / f"lumina_material_export_{uuid.uuid4().hex}.zip"
    )
    zip_output_path.parent.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": "1.0",
        "kind": "lumina_material_export",
        "exported_at": material_files._now_iso(),
        "directory_names": normalized_names,
        "material_count": len(normalized_names),
    }
    bundle_manifest = {
        "schema_version": material_package._MATERIAL_PACKAGE_SCHEMA_VERSION,
        "kind": "lumina_material_bundle",
        "exported_at": manifest["exported_at"],
        "material_count": len(normalized_names),
        "packages": [],
    }
    try:
        with material_library_lock(target_root), zipfile.ZipFile(
            zip_output_path,
            "w",
            compression=zipfile.ZIP_DEFLATED,
        ) as archive:
            installed_identities = material_sync._installed_package_identities(target_root)
            archive.writestr(
                material_package._MATERIAL_EXPORT_MANIFEST_FILENAME,
                json.dumps(manifest, ensure_ascii=False, indent=2),
            )
            for directory_name in normalized_names:
                material_dir = material_files._resolve_material_dir(target_root, directory_name)
                material_archive_path = material_dir / "material.json"
                if not material_archive_path.is_file():
                    raise FileNotFoundError(
                        f"Saved material archive not found: {directory_name}"
                    )
                package_manifest, _ = (
                    material_package._build_material_bundle_package_manifest(
                        target_root=target_root,
                        material_dir=material_dir,
                        archive=archive,
                    )
                )
                signature = material_sync._material_sync_signature(package_manifest)
                installed_identity = installed_identities.get(signature) if signature else None
                if installed_identity is not None:
                    material_id, revision_id, channel, catalog_source = installed_identity
                    package_manifest.update(material_id=material_id, revision_id=revision_id, channel=channel)
                    if catalog_source is not None:
                        package_manifest["catalog_source"] = catalog_source
                bundle_manifest["packages"].append(package_manifest)
            archive.writestr(
                material_package._MATERIAL_BUNDLE_MANIFEST_FILENAME,
                json.dumps(bundle_manifest, ensure_ascii=False, indent=2),
            )
    except MaterialSyncBusyError:
        # Lock acquisition failed before opening the output path.
        raise
    except Exception:
        try:
            zip_output_path.unlink()
        except OSError:
            pass
        raise

    return MaterialArchiveExportResult(
        archive_path=str(zip_output_path),
        download_filename=download_filename,
        exported_directory_names=normalized_names,
    )


@dataclass(frozen=True)
class PreparedMaterialArchive:
    material_root: Path
    staged_material_dirs: list[Path]
    publication_dirs: list[Path]
    package_by_directory: dict[str, dict[str, Any]]
    selected_material_id: str

    @_lock_material_mutation
    def install(
        self, *, materials_dir: str | None = None,
        selected_display: dict[str, Any] | None = None,
        selected_channel: str | None = None,
        selected_policy: Mapping[str, Any] | None = None,
        preserve_internal_paths: bool = False,
        verified_public_catalog: bool = False,
        verified_package_sha256: str | None = None,
    ) -> MaterialArchiveImportResult:
        from core.material_lut_synthesis import load_material_params, validate_stage_a_solver_parameters
        target_root = Path(materials_dir or material_files.MATERIALS_DIR)
        target_root.mkdir(parents=True, exist_ok=True)
        material_root = self.material_root
        staged_material_dirs = self.staged_material_dirs
        package_by_directory = self.package_by_directory
        selected_material_id = self.selected_material_id
        imported_materials: list[dict[str, Any]] = []
        created_material_dirs: list[Path] = []
        created_backing_files: list[Path] = []
        installed_packages: list[tuple[dict[str, Any], Path]] = []
        try:
            for staged_material_dir, publication_dir in zip(staged_material_dirs, self.publication_dirs, strict=True):
                relative_directory_name = material_files._relative_directory_name(
                    material_root,
                    staged_material_dir,
                )
                restore_to_library = (
                    not preserve_internal_paths
                    and material_files._is_internal_material_directory(relative_directory_name)
                )
                package = package_by_directory.get(relative_directory_name)
                if package is not None:
                    incoming_policy = (
                        dict(selected_policy)
                        if isinstance(selected_policy, Mapping)
                        else {}
                    )
                    if selected_channel and "channel" not in incoming_policy:
                        incoming_policy["channel"] = selected_channel
                    installed_dir = material_sync._installed_material_bundle_revision_path(
                        target_root=target_root,
                        package=package,
                        include_revision_history=bool(selected_material_id),
                    )
                    if installed_dir is not None and (
                        not restore_to_library or not material_files._is_internal_material_directory(
                            material_files._relative_directory_name(target_root, installed_dir),
                        )
                    ):
                        merged_for_sync = (
                            material_sync._merge_profile_export_policy_monotonic(
                                package,
                                incoming_policy,
                            )
                            if incoming_policy
                            else package
                        )
                        material_sync._sync_installed_revision_policy(
                            target_root=target_root,
                            package=merged_for_sync,
                            material_dir=installed_dir,
                        )
                        continue
                material_archive_path = staged_material_dir / "material.json"
                if not material_archive_path.is_file():
                    raise FileNotFoundError(
                        f"Saved material archive not found in ZIP: {relative_directory_name}"
                    )
                archive_payload = material_files._load_json_object(
                    material_archive_path,
                    "Saved material archive is not valid UTF-8 JSON",
                )
                material_package._validate_archive_explicit_ids(archive_payload)
                stage_a_params_path = material_files._resolve_stage_a_params_path(
                    staged_material_dir,
                    archive_payload,
                )
                if not stage_a_params_path.is_file():
                    raise FileNotFoundError(
                        f"Saved Stage A parameters not found in ZIP: {relative_directory_name}"
                    )
                destination_name = relative_directory_name
                if restore_to_library:
                    # Validate with the conversion loader before publishing a restored entry.
                    load_material_params(relative_directory_name, materials_dir=str(material_root))
                    name = material_files._clean_optional_archive_text(archive_payload.get("material_name"))
                    destination_name = material_files._sanitize_material_dirname(name or staged_material_dir.name)
                    if material_files._is_internal_material_directory(destination_name):
                        destination_name = "material"
                else:
                    stage_a_payload = material_files._load_json_object(
                        stage_a_params_path,
                        "Saved Stage A parameters are not valid UTF-8 JSON",
                    )
                    validate_stage_a_solver_parameters(
                        stage_a_payload,
                        material_label=relative_directory_name,
                    )
                destination_dir = material_files._import_target_material_dir(
                    target_root,
                    destination_name,
                )
                if "backing_snapshot" in archive_payload:
                    from .measurement_store import import_backings
                    created_backing_files.extend(import_backings(target_root, archive_payload))
                elif archive_payload.get("backing_ref") is not None:
                    from .measurement import BackingRef
                    BackingRef.model_validate(archive_payload["backing_ref"])
                destination_dir.parent.mkdir(parents=True, exist_ok=True)
                # Prepared on this same filesystem, so readers see either no
                # directory or the complete validated material, never half a copy.
                material_access.publish_material(publication_dir, destination_dir)
                created_material_dirs.append(destination_dir)
                if package is not None:
                    if selected_material_id and selected_display:
                        package = {**package, "display": {**filament_display(package.get("display")), **filament_display(selected_display)}}
                    incoming_policy = (
                        dict(selected_policy)
                        if isinstance(selected_policy, Mapping)
                        else {}
                    )
                    if selected_channel and "channel" not in incoming_policy:
                        incoming_policy["channel"] = selected_channel
                    if incoming_policy:
                        package = material_sync._merge_profile_export_policy_monotonic(
                            package,
                            incoming_policy,
                        )
                    installed_packages.append((package, destination_dir))
                imported_materials.append(
                    _material_summary_from_saved_archive(
                        target_root,
                        destination_dir,
                        archive_payload,
                    )
                )
            material_sync._record_material_sync_entries(
                target_root=target_root,
                installed_packages=installed_packages,
                source="catalog" if selected_material_id else "package",
                verified_public_catalog=bool(verified_public_catalog),
                verified_package_sha256=verified_package_sha256,
            )
            material_files._invalidate_material_library_cache(target_root)
        except Exception as exc:
            leftover: list[str] = []
            for created_backing in reversed(created_backing_files):
                try:
                    created_backing.unlink(missing_ok=True)
                except OSError:
                    leftover.append(str(created_backing))
            for created_dir in reversed(created_material_dirs):
                parent_dir = created_dir.parent
                shutil.rmtree(created_dir, ignore_errors=True)
                material_files._prune_empty_parents(parent_dir, target_root)
            if leftover and hasattr(exc, "add_note"):
                exc.add_note(f"Import rollback left backing files: {', '.join(leftover)}")
            raise

        return MaterialArchiveImportResult(imported_materials=imported_materials)


@contextmanager
def prepare_material_archive(
    archive_path: str, *, selected_material_id: str | None = None,
    selected_revision_id: str | None = None,
    materials_dir: str | None = None,
) -> Iterator[PreparedMaterialArchive]:
    """Extract and verify outside the library transaction; own staging lifetime."""
    selected_material_id = str(selected_material_id or "").strip()
    selected_revision_id = str(selected_revision_id or "").strip()
    if bool(selected_material_id) != bool(selected_revision_id):
        raise ValueError("selected_material_id and selected_revision_id must be provided together")
    target_root = Path(materials_dir or material_files.MATERIALS_DIR)
    staging_root = target_root / "_sync" / "staging"
    staging_root.mkdir(parents=True, exist_ok=True)
    extract_root = Path(tempfile.mkdtemp(prefix="material_archive_import_", dir=staging_root))
    try:
        # Archive-controlled names and publication staging occupy separate trees.
        # A material named "_publish" must never become its own copy destination.
        payload_root = extract_root / "payload"
        extracted_root = material_package._safe_extract_material_zip(archive_path, payload_root)
        manifest_root = extracted_root
        if not (
            (manifest_root / material_package._MATERIAL_BUNDLE_MANIFEST_FILENAME).is_file()
            or (manifest_root / material_package._MATERIAL_EXPORT_MANIFEST_FILENAME).is_file()
        ):
            if (
                (payload_root / material_package._MATERIAL_BUNDLE_MANIFEST_FILENAME).is_file()
                or (payload_root / material_package._MATERIAL_EXPORT_MANIFEST_FILENAME).is_file()
            ):
                manifest_root = payload_root
        bundle_manifest = material_package._load_material_bundle_manifest(manifest_root)
        if selected_material_id and bundle_manifest is None:
            raise ValueError("A selected material revision requires a versioned material bundle manifest")
        manifest = material_package._load_material_export_manifest(manifest_root)
        material_root = (
            extracted_root / "materials"
            if (extracted_root / "materials").is_dir()
            else extracted_root
        )
        package_by_directory: dict[str, dict[str, Any]] = {}
        if bundle_manifest is not None:
            raw_packages = bundle_manifest["packages"]
            normalized_directory_names = []
            selected_package_found = False
            for raw_package in raw_packages:
                if not isinstance(raw_package, dict):
                    raise ValueError("Material bundle manifest contains invalid package")
                raw_material_id = raw_package.get("material_id")
                raw_revision_id = raw_package.get("revision_id")
                if selected_material_id:
                    if (
                        not isinstance(raw_material_id, str)
                        or not isinstance(raw_revision_id, str)
                        or raw_material_id != selected_material_id
                        or raw_revision_id != selected_revision_id
                    ):
                        continue
                    if selected_package_found:
                        raise ValueError("Selected material revision is duplicated in the bundle")
                    selected_package_found = True
                material_package._verify_material_bundle_package(
                    extracted_root=manifest_root,
                    package=raw_package,
                )
                normalized_directory_name = material_files._normalize_relative_directory_name(
                    str(raw_package.get("local_directory") or "")
                )
                normalized_directory_names.append(normalized_directory_name)
                package_by_directory[normalized_directory_name] = raw_package
            if selected_material_id and not selected_package_found:
                raise ValueError(
                    "Selected material bundle package not found: "
                    f"{selected_material_id}/{selected_revision_id}"
                )
            normalized_directory_names = material_files._normalize_material_directory_names(
                normalized_directory_names
            )
            staged_material_dirs = [
                material_root / Path(directory_name)
                for directory_name in normalized_directory_names
            ]
        elif manifest is not None:
            raw_directory_names = manifest.get("directory_names")
            if not isinstance(raw_directory_names, list) or not raw_directory_names:
                raise ValueError(
                    "Material export manifest is missing directory_names"
                )
            normalized_directory_names = material_files._normalize_material_directory_names(
                raw_directory_names
            )
            staged_material_dirs = [
                material_root / Path(directory_name)
                for directory_name in normalized_directory_names
            ]
        else:
            staged_material_dirs = sorted(
                material_files._discover_saved_material_dirs(material_root, include_internal=True),
                key=lambda path: path.as_posix(),
            )

        if not staged_material_dirs:
            raise ValueError(
                "Material archive ZIP does not contain any saved material directories"
            )
        publication_dirs: list[Path] = []
        for index, staged_dir in enumerate(staged_material_dirs):
            publication_dir = extract_root / "_publish" / str(index)
            relative = material_files._relative_directory_name(material_root, staged_dir)
            package = package_by_directory.get(relative)
            if package is not None:
                material_package._copy_material_bundle_package_files(
                    manifest_root=manifest_root, staged_material_dir=staged_dir,
                    destination_dir=publication_dir, package=package,
                )
            else:
                shutil.copytree(staged_dir, publication_dir)
            publication_dirs.append(publication_dir)
        yield PreparedMaterialArchive(material_root, staged_material_dirs, publication_dirs,
                                      package_by_directory, selected_material_id)
    finally:
        shutil.rmtree(extract_root, ignore_errors=True)


def import_saved_stage_a_material_archives(
    *,
    archive_path: str,
    materials_dir: str | None = None,
    selected_material_id: str | None = None,
    selected_revision_id: str | None = None,
    selected_display: dict[str, Any] | None = None,
    selected_channel: str | None = None,
    selected_policy: Mapping[str, Any] | None = None,
    preserve_internal_paths: bool = False,
    verified_public_catalog: bool = False,
    verified_package_sha256: str | None = None,
) -> MaterialArchiveImportResult:
    """Import a validated, staged archive into the local library."""
    target_root = Path(materials_dir or material_files.MATERIALS_DIR)
    target_root.mkdir(parents=True, exist_ok=True)
    with prepare_material_archive(
        archive_path, selected_material_id=selected_material_id,
        selected_revision_id=selected_revision_id, materials_dir=str(target_root),
    ) as prepared:
        return prepared.install(
            materials_dir=str(target_root), selected_display=selected_display,
            selected_channel=selected_channel,
            selected_policy=selected_policy,
            preserve_internal_paths=preserve_internal_paths,
            verified_public_catalog=verified_public_catalog,
            verified_package_sha256=verified_package_sha256,
        )


@contextmanager
def material_import_transaction(imported_directory_names: list[str]) -> Iterator[None]:
    """Keep a bulk import and its rollback isolated from other index writers."""
    target_root = Path(material_files.MATERIALS_DIR)
    with (
        material_library_lock(target_root),
        material_sync._restore_material_sync_index_on_error(target_root),
    ):
        try:
            yield
        except BaseException:
            for name in reversed(imported_directory_names):
                delete_saved_stage_a_material_archive(directory_name=name, materials_dir=str(target_root))
            raise


def list_saved_stage_a_material_archives(
    *,
    materials_dir: str | None = None,
) -> list[dict[str, Any]]:
    """List saved Stage A material archives from the project materials directory.
    列出项目 materials 目录中已保存的 Stage A 耗材档案。

    Args:
        materials_dir: Optional override output directory. (可选的输出目录覆盖)

    Returns:
        list[dict[str, Any]]: Material archive summaries sorted by recency. (按时间倒序的耗材档案摘要)
    """
    from core.material_lut_synthesis import (
        load_material_params,
        load_material_sync_index_snapshot,
    )

    target_root = Path(materials_dir or material_files.MATERIALS_DIR)
    if not target_root.exists():
        return []
    cached_items = material_files._cached_material_library_items(target_root)
    if cached_items is not None:
        return material_registry_client._apply_official_registry_metadata(cached_items)

    items: list[dict[str, Any]] = []
    snapshot = material_files._MaterialLibrarySnapshot()
    sync_index_snapshot = load_material_sync_index_snapshot(target_root)
    sync_metadata_by_directory = material_sync._material_sync_metadata_by_directory(
        target_root,
        index=sync_index_snapshot.index,
    )

    restricted: set[Path] = set()
    directories = material_files.accessible_material_dirs(
        target_root, indexed={Path(name) for name in sync_metadata_by_directory},
        restricted=restricted, snapshot=snapshot,
    )
    for material_dir in sorted(
        directories,
        key=lambda path: (snapshot.path_states.get(path) or (0,))[0],
        reverse=True,
    ):
        directory_name = material_files._relative_directory_name(target_root, material_dir)
        try:
            archive_payload = material_files._load_json_object(
                material_dir / "material.json", "Saved material archive is not valid UTF-8 JSON",
            )
            # Watch the declared path even when missing/invalid, so repairing an
            # incomplete archive makes it visible without waiting for the TTL.
            stage_name = material_files._normalize_relative_directory_name(
                archive_payload.get("stage_a_params_file") or "stage_A_parameters.json",
            )
            stage_path = material_dir / stage_name
            snapshot.path_states[stage_path] = material_files._material_library_path_state(stage_path)
            load_material_params(
                directory_name,
                materials_dir=str(target_root),
                sync_index_snapshot=sync_index_snapshot,
            )
            item = _saved_material_library_item_from_archive(
                target_root,
                material_dir,
                archive_payload,
            )
        except (OSError, ValueError, TypeError, OverflowError) as exc:
            _log.debug("Skipped unavailable saved material", extra={
                "event": "material_library_archive_skipped",
                "directory_name": directory_name,
                "error_type": type(exc).__name__,
                "error_message": str(exc),
            })
            continue
        content_hash = material_package._local_material_content_hash(material_dir, archive_payload)
        if content_hash:
            item["content_hash"] = content_hash
        local_display_raw = item.get("display")
        if isinstance(local_display_raw, dict):
            cleaned_local_display = dict(local_display_raw)
            local_contributor = material_files.clean_contributor_name(
                cleaned_local_display.get("contributor_name")
            )
            if local_contributor is None:
                cleaned_local_display.pop("contributor_name", None)
            else:
                cleaned_local_display["contributor_name"] = local_contributor
            local_author = material_files.clean_contributor_name(
                cleaned_local_display.get("author")
            )
            if local_author is None:
                cleaned_local_display.pop("author", None)
            else:
                cleaned_local_display["author"] = local_author
            item["display"] = cleaned_local_display
        metadata = sync_metadata_by_directory.get(item["directory_name"])
        if metadata:
            indexed = dict(metadata)
            display = indexed.pop("display", None)
            display_hash = indexed.pop("display_hash", None)
            item.update(indexed)
            # A locally renamed or recalibrated archive keeps its own display information.
            if display and content_hash and display_hash == content_hash:
                local_display = dict(item.get("display") or {})
                merged_display = {**local_display, **display}
                sync_contributor = (
                    material_files.clean_contributor_name(display.get("contributor_name"))
                    or material_files.clean_contributor_name(display.get("author"))
                    or material_files.clean_contributor_name(local_display.get("contributor_name"))
                    or material_files.clean_contributor_name(local_display.get("author"))
                )
                if sync_contributor:
                    merged_display["contributor_name"] = sync_contributor
                else:
                    merged_display.pop("contributor_name", None)
                merged_author = (
                    material_files.clean_contributor_name(display.get("author"))
                    or material_files.clean_contributor_name(local_display.get("author"))
                )
                if merged_author is None:
                    merged_display.pop("author", None)
                else:
                    merged_display["author"] = merged_author
                local_swatches = local_display.get("preview_swatches")
                if isinstance(local_swatches, dict) and local_swatches.get("source") == "measured":
                    merged_display["preview_swatches"] = local_swatches
                item["display"] = merged_display
                if material_files.clean_contributor_name(item.get("contributor_name")) is None:
                    item["contributor_name"] = sync_contributor
        items.append(item)
    material_registry_client._apply_official_registry_metadata(items)
    if restricted:
        material_sync._invalidate_material_sync_status_cache(target_root)
    else:
        material_files._store_material_library_cache(target_root, items, snapshot=snapshot)
    return items
