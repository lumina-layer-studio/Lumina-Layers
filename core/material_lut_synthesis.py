"""Material LUT synthesis — material loading, pipeline helpers, and re-exports.
耗材 LUT 合成 — 耗材加载、管线辅助函数及算法再导出。

This module provides:
- Disk I/O for loading saved material archives (``load_material_params``,
  ``load_multiple_materials``)
- Pipeline integration helpers (``build_material_slot_names``,
  ``build_material_preview_colors``)

The pure color-solving algorithm lives in ``core.material_color_solver``.
All solver symbols are re-exported here for backward compatibility.
"""

from __future__ import annotations

import json
import logging
import math
import re
import stat
from dataclasses import dataclass, field, replace
from pathlib import Path, PureWindowsPath
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from config import MATERIALS_DIR
from core.lumina_3mf_metadata import (
    MaterialExportIdentity,
    StageAOpticalProfile,
    sanitize_safe_label,
)

# Re-export solver symbols so existing imports keep working
from core.material_color_solver import (  # noqa: F401
    ALLOWED_LAYER_HEIGHTS_MM,
    DEFAULT_BEAM_WIDTH,
    DEFAULT_LAYER_COUNT,
    DEFAULT_LAYER_HEIGHT_MM,
    MAX_LAYER_COUNT,
    MIN_LAYER_COUNT,
    MaterialParams,
    beer_lambert_layer as _beer_lambert_layer,
    ensure_not_worse_than_smaller_N,
    forward_model,
    linear_to_srgb_uint8 as _linear_to_srgb_uint8,
    map_pixels_to_materials,
    srgb_to_linear as _srgb_to_linear,
    solve_image_colors,
    solve_image_colors_optimal,
)

_log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Material loading
# ---------------------------------------------------------------------------


def _material_solver_value_error(material_label: str, reason: str) -> ValueError:
    label = str(material_label or "selected material").strip() or "selected material"
    return ValueError(
        f"Material '{label}' cannot be used by the material solver: {reason}. "
        "Re-fit Stage A or import a complete Lumina material export."
    )


_STAGE_A_PARAMS_FILE_REASON = (
    "stage_a_params_file must reference an existing file inside the material directory"
)


def _stage_a_params_file_error(material_label: str) -> ValueError:
    return _material_solver_value_error(material_label, _STAGE_A_PARAMS_FILE_REASON)


def _resolve_stage_a_params_path(
    material_dir: Path,
    archive: dict[str, Any],
    *,
    material_label: str,
) -> Path:
    raw_value = archive.get("stage_a_params_file")
    if raw_value is None:
        raw_filename = "stage_A_parameters.json"
    elif isinstance(raw_value, str):
        raw_filename = raw_value.strip()
    else:
        raise _stage_a_params_file_error(material_label)

    normalized = raw_filename.replace("\\", "/")
    windows_path = PureWindowsPath(raw_filename)
    if (
        not normalized
        or normalized.startswith("/")
        or windows_path.drive
        or windows_path.is_absolute()
        or Path(raw_filename).is_absolute()
    ):
        raise _stage_a_params_file_error(material_label)

    path_parts = tuple(part for part in normalized.split("/") if part)
    if not path_parts or any(part in {".", ".."} for part in path_parts):
        raise _stage_a_params_file_error(material_label)

    try:
        material_root = material_dir.resolve(strict=True)
        resolved_path = material_dir.joinpath(*path_parts).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise _stage_a_params_file_error(material_label) from exc

    try:
        resolved_path.relative_to(material_root)
    except ValueError as exc:
        raise _stage_a_params_file_error(material_label) from exc

    if not resolved_path.is_file():
        raise _stage_a_params_file_error(material_label)
    return resolved_path


def _solver_vector(
    raw_value: Any,
    *,
    material_label: str,
    field_path: str,
    bounded_unit: bool = False,
    non_negative: bool = False,
    positive: bool = False,
) -> np.ndarray:
    if not isinstance(raw_value, (list, tuple)) or len(raw_value) != 3:
        raise _material_solver_value_error(
            material_label,
            f"{field_path} must contain exactly 3 finite numbers",
        )
    for item in raw_value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise _material_solver_value_error(
                material_label,
                f"{field_path} must contain exactly 3 finite numbers",
            )
    try:
        vector = np.asarray(raw_value, dtype=np.float64)
    except (TypeError, ValueError, OverflowError) as exc:
        raise _material_solver_value_error(
            material_label,
            f"{field_path} must contain exactly 3 finite numbers",
        ) from exc
    if vector.shape != (3,) or not np.all(np.isfinite(vector)):
        raise _material_solver_value_error(
            material_label,
            f"{field_path} must contain exactly 3 finite numbers",
        )
    if bounded_unit and not np.all((0.0 <= vector) & (vector <= 1.0)):
        raise _material_solver_value_error(
            material_label,
            f"{field_path} must contain numbers in [0, 1]",
        )
    if non_negative and not np.all(vector >= 0.0):
        raise _material_solver_value_error(
            material_label,
            f"{field_path} must contain non-negative numbers",
        )
    if positive and not np.all(vector > 0.0):
        raise _material_solver_value_error(
            material_label,
            f"{field_path} must contain positive numbers",
        )
    return vector


def validate_stage_a_solver_parameters(
    stage_a: Any,
    *,
    material_label: str,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Validate and extract the Stage A vectors required by the material solver.
    校验并提取材料求解器所需的 Stage A 向量。

    Args:
        stage_a: Parsed Stage A JSON payload. (已解析的 Stage A JSON 数据)
        material_label: Logical material label for user-facing errors.
            (用于错误提示的逻辑耗材标识)

    Returns:
        ``E``, ``k``, and white-substrate ``C0`` vectors. (E、k 和白底 C0 向量)
    """
    if not isinstance(stage_a, dict):
        raise _material_solver_value_error(
            material_label,
            "Stage A parameters must be a JSON object",
        )
    parameters = stage_a.get("parameters")
    if not isinstance(parameters, dict):
        raise _material_solver_value_error(
            material_label,
            "parameters must be a JSON object",
        )
    channels = parameters.get("channels")
    if not isinstance(channels, list) or not channels:
        raise _material_solver_value_error(
            material_label,
            "parameters.channels[0] must be an object with E and k vectors",
        )
    channel0 = channels[0]
    if not isinstance(channel0, dict):
        raise _material_solver_value_error(
            material_label,
            "parameters.channels[0] must be an object with E and k vectors",
        )

    E = _solver_vector(
        channel0.get("E"),
        material_label=material_label,
        field_path="parameters.channels[0].E",
        non_negative=True,
    )
    k = _solver_vector(
        channel0.get("k"),
        material_label=material_label,
        field_path="parameters.channels[0].k",
        positive=True,
    )

    c0_raw: Any = None
    substrates = parameters.get("substrates")
    if isinstance(substrates, list):
        for substrate in substrates:
            if (
                isinstance(substrate, dict)
                and substrate.get("substrate_id") == "white"
            ):
                c0_raw = substrate.get("C0")
                break
    if c0_raw is None:
        fitted_substrates = stage_a.get("fitted_substrates")
        if isinstance(fitted_substrates, dict):
            white_fitted = fitted_substrates.get("white")
            if isinstance(white_fitted, dict):
                c0_raw = white_fitted.get("C0")
    if c0_raw is None:
        raise _material_solver_value_error(
            material_label,
            "Stage A parameters must include white substrate C0 as "
            "parameters.substrates[substrate_id='white'].C0 or "
            "fitted_substrates.white.C0",
        )
    C0_white = _solver_vector(
        c0_raw,
        material_label=material_label,
        field_path="white substrate C0",
        non_negative=True,
    )
    return E, k, C0_white


_PACKAGE_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CONTENT_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def _extract_optional_non_negative_triple(raw_value: Any) -> tuple[float, float, float] | None:
    """Return a 3-tuple of finite non-negative floats (unbounded above) or None."""
    if not isinstance(raw_value, (list, tuple)) or len(raw_value) != 3:
        return None
    out: list[float] = []
    for item in raw_value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        try:
            num = float(item)
        except OverflowError:
            return None
        if not math.isfinite(num) or num < 0.0:
            return None
        out.append(num)
    return (out[0], out[1], out[2])


def _extract_optional_black_c0(stage_a: Any) -> tuple[float, float, float] | None:
    """Extract real black substrate C0 from Stage A JSON; never fabricate [0, 0, 0]."""
    if not isinstance(stage_a, dict):
        return None
    raw_black: Any = None
    parameters = stage_a.get("parameters")
    if isinstance(parameters, dict):
        substrates = parameters.get("substrates")
        if isinstance(substrates, list):
            for substrate in substrates:
                if (
                    isinstance(substrate, dict)
                    and substrate.get("substrate_id") == "black"
                ):
                    raw_black = substrate.get("C0")
                    break
    if raw_black is None:
        fitted_substrates = stage_a.get("fitted_substrates")
        if isinstance(fitted_substrates, dict):
            black_fitted = fitted_substrates.get("black")
            if isinstance(black_fitted, dict):
                raw_black = black_fitted.get("C0")
    return _extract_optional_non_negative_triple(raw_black)


_SYNC_INDEX_UNSET = object()
_SYNC_INDEX_INVALID = object()


@dataclass(frozen=True)
class _SyncIndexRecord:
    """One revisions/installed record with precomputed directory and hash keys."""

    ordinal: int
    source: str
    material_id: Any
    revision_key: Any
    entry: dict[str, Any]
    entry_dir: str | None
    entry_hash: str | None


@dataclass
class MaterialSyncIndexSnapshot:
    """One-shot parse of ``materials/_sync/index.json`` plus denial/identity lookups.

    Batch loaders build this once and reuse it so each material does not re-read,
    re-parse, or rescan the full sync index.
    """

    state: str
    index: dict[str, Any]
    revision_records: tuple[_SyncIndexRecord, ...] = ()
    installed_records: tuple[_SyncIndexRecord, ...] = ()
    records_by_dir: dict[str, tuple[_SyncIndexRecord, ...]] = field(default_factory=dict)
    records_by_material_id: dict[str, tuple[_SyncIndexRecord, ...]] = field(default_factory=dict)
    unique_dirs: tuple[str, ...] = ()
    fs_id_cache: dict[str, tuple[int, int] | None] = field(default_factory=dict)

    def dir_fs_id(self, root: Path, entry_dir: str) -> tuple[int, int] | None:
        """Return cached ``(st_dev, st_ino)`` for ``root / entry_dir``."""
        from core.single_stage import material_files

        if entry_dir not in self.fs_id_cache:
            try:
                resolved = material_files.resolve_saved_material_dir(root, entry_dir)
                self.fs_id_cache[entry_dir] = _dir_fs_identity(resolved)
            except (FileNotFoundError, OSError, ValueError):
                self.fs_id_cache[entry_dir] = None
        return self.fs_id_cache[entry_dir]


def _build_material_sync_index_snapshot(
    index: dict[str, Any],
    state: str,
) -> MaterialSyncIndexSnapshot:
    """Build directory/material-id lookup tables from a parsed sync index."""
    revision_records: list[_SyncIndexRecord] = []
    installed_records: list[_SyncIndexRecord] = []
    records_by_dir_lists: dict[str, list[_SyncIndexRecord]] = {}
    records_by_mid_lists: dict[str, list[_SyncIndexRecord]] = {}
    unique_dirs: list[str] = []
    seen_dirs: set[str] = set()
    ordinal = 0

    def _add_record(
        *,
        source: str,
        material_id: Any,
        revision_key: Any,
        raw_entry: dict[str, Any],
        bucket: list[_SyncIndexRecord],
    ) -> None:
        nonlocal ordinal
        entry_dir, entry_hash = _sync_entry_dir_and_hash(raw_entry)
        record = _SyncIndexRecord(
            ordinal=ordinal,
            source=source,
            material_id=material_id,
            revision_key=revision_key,
            entry=raw_entry,
            entry_dir=entry_dir,
            entry_hash=entry_hash,
        )
        ordinal += 1
        bucket.append(record)
        if entry_dir is not None:
            records_by_dir_lists.setdefault(entry_dir, []).append(record)
            if entry_dir not in seen_dirs:
                seen_dirs.add(entry_dir)
                unique_dirs.append(entry_dir)
        if isinstance(material_id, str) and material_id:
            records_by_mid_lists.setdefault(material_id, []).append(record)

    revisions_map = index.get("revisions")
    if isinstance(revisions_map, dict):
        for candidate_id, rev_entries in revisions_map.items():
            if not isinstance(rev_entries, dict):
                continue
            for rev_key, raw_entry in rev_entries.items():
                if not isinstance(raw_entry, dict):
                    continue
                _add_record(
                    source="revision",
                    material_id=candidate_id,
                    revision_key=rev_key,
                    raw_entry=raw_entry,
                    bucket=revision_records,
                )

    installed = index.get("installed")
    if isinstance(installed, dict):
        for candidate_id, raw_entry in installed.items():
            if not isinstance(raw_entry, dict):
                continue
            _add_record(
                source="installed",
                material_id=candidate_id,
                revision_key=raw_entry.get("revision_id"),
                raw_entry=raw_entry,
                bucket=installed_records,
            )

    return MaterialSyncIndexSnapshot(
        state=state,
        index=index,
        revision_records=tuple(revision_records),
        installed_records=tuple(installed_records),
        records_by_dir={key: tuple(value) for key, value in records_by_dir_lists.items()},
        records_by_material_id={key: tuple(value) for key, value in records_by_mid_lists.items()},
        unique_dirs=tuple(unique_dirs),
    )


def load_material_sync_index_snapshot(
    root: Path,
    *,
    raw_bytes: Any = _SYNC_INDEX_UNSET,
) -> MaterialSyncIndexSnapshot:
    """Read and parse ``_sync/index.json`` once, preserving missing/invalid/ready states."""
    from core.single_stage import material_sync

    if raw_bytes is _SYNC_INDEX_INVALID:
        return _build_material_sync_index_snapshot(material_sync._empty_material_sync_index(), "invalid")
    if raw_bytes is _SYNC_INDEX_UNSET:
        index, state = material_sync._load_material_sync_index_with_state(root)
        return _build_material_sync_index_snapshot(index, state)
    index, state = material_sync._parse_material_sync_index_bytes(
        raw_bytes if isinstance(raw_bytes, bytes) else None
    )
    return _build_material_sync_index_snapshot(index, state)


def _matching_sync_dirs(
    snapshot: MaterialSyncIndexSnapshot,
    *,
    root: Path | None,
    normalized_dir: str | None,
    target_fs_id: tuple[int, int] | None,
) -> set[str]:
    """Return sync ``local_directory`` values that match by name or physical identity."""
    matching: set[str] = set()
    if normalized_dir is not None:
        matching.add(normalized_dir)
    if root is None or target_fs_id is None:
        return matching
    for entry_dir in snapshot.unique_dirs:
        if entry_dir == normalized_dir or snapshot.dir_fs_id(root, entry_dir) == target_fs_id:
            matching.add(entry_dir)
    return matching


def _records_for_matching_dirs(
    snapshot: MaterialSyncIndexSnapshot,
    matching_dirs: set[str],
    *,
    source: str | None = None,
) -> list[_SyncIndexRecord]:
    """Return matching-directory records in original revisions-then-installed order."""
    collected: list[_SyncIndexRecord] = []
    seen: set[int] = set()
    for entry_dir in matching_dirs:
        for record in snapshot.records_by_dir.get(entry_dir, ()):
            if source is not None and record.source != source:
                continue
            if record.ordinal in seen:
                continue
            seen.add(record.ordinal)
            collected.append(record)
    collected.sort(key=lambda record: record.ordinal)
    return collected


def _dir_fs_identity(path: Path | None) -> tuple[int, int] | None:
    """Return physical directory identity ``(st_dev, st_ino)`` for samefile matching."""
    if path is None:
        return None
    try:
        st = path.stat()
        if not stat.S_ISDIR(st.st_mode):
            return None
        return (st.st_dev, st.st_ino)
    except OSError:
        return None


def _sync_entry_dir_and_hash(entry: dict[str, Any]) -> tuple[str | None, str | None]:
    """Extract normalized ``(local_directory, content_hash)`` from a sync index record."""
    from core.single_stage import material_files

    raw_dir = str(entry.get("local_directory") or "").strip()
    norm_entry_dir: str | None = None
    if raw_dir:
        try:
            norm_entry_dir = material_files._normalize_relative_directory_name(raw_dir)
        except ValueError:
            norm_entry_dir = None
    raw_hash = str(entry.get("content_hash") or "").strip()
    return norm_entry_dir, (raw_hash or None)


def _make_dir_matcher(
    *,
    root: Path | None,
    normalized_dir: str | None,
    target_fs_id: tuple[int, int] | None,
    fs_cache: dict[str, tuple[int, int] | None] | None = None,
    snapshot: MaterialSyncIndexSnapshot | None = None,
) -> Callable[[str | None], bool]:
    """Match a sync record's ``local_directory`` by exact name or physical samefile identity.

    - Exact normalized name match always succeeds (covers deleted/migrated dirs and project aliases).
    - Otherwise, when ``root`` and ``target_fs_id`` are available, resolves ``root / entry_dir``
      and compares ``(st_dev, st_ino)`` (equivalent to ``os.path.samefile``), so case-insensitive
      filesystems (macOS APFS / Windows NTFS) match aliases like ``RED`` vs ``red`` while
      case-sensitive filesystems keep distinct directories separate.
    """
    from core.single_stage import material_files

    cache = fs_cache if fs_cache is not None else {}

    def _matches(entry_dir: str | None) -> bool:
        if entry_dir is None:
            return False
        if normalized_dir is not None and entry_dir == normalized_dir:
            return True
        if root is None or target_fs_id is None:
            return False
        if snapshot is not None:
            return snapshot.dir_fs_id(root, entry_dir) == target_fs_id
        if entry_dir not in cache:
            try:
                resolved = material_files.resolve_saved_material_dir(root, entry_dir)
                cache[entry_dir] = _dir_fs_identity(resolved)
            except (FileNotFoundError, OSError, ValueError):
                cache[entry_dir] = None
        return cache[entry_dir] == target_fs_id

    return _matches


def _extract_policy_material_ids_from_archive(
    archive: Mapping[str, Any],
) -> tuple[str, ...]:
    """Extract candidate material_ids from local archive strictly for denial/policy aggregation.

    Never used for emitting 3MF ``ref``. Preserves a valid ``material_id`` even when
    ``revision_id`` is invalid, and also includes ``raw.strip()`` when ``material_id`` is
    invalid solely due to surrounding whitespace.
    """
    from core.single_stage import material_package

    raw_mid = archive.get("material_id")
    if not isinstance(raw_mid, str):
        return ()
    candidates: list[str] = []
    try:
        valid_mid = material_package._validate_material_package_id(
            raw_mid,
            field_name="material_id",
        )
        candidates.append(valid_mid)
    except ValueError:
        stripped = raw_mid.strip()
        if stripped:
            try:
                valid_stripped = material_package._validate_material_package_id(
                    stripped,
                    field_name="material_id",
                )
                candidates.append(valid_stripped)
            except ValueError:
                pass
    return tuple(dict.fromkeys(candidates))


def _collect_sync_denial_entries(
    sync_index: dict[str, Any],
    *,
    root: Path | None = None,
    target_fs_id: tuple[int, int] | None = None,
    normalized_dir: str | None,
    content_hash: str | None,
    material_id: str | None,
    revision_id: str | None,
    extra_material_ids: Sequence[str] = (),
    snapshot: MaterialSyncIndexSnapshot | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Collect all related sync records across revisions and installed without mutual exclusion.

    Returns ``(all_related_entries, id_matched_entries, sig_matched_entries)`` where:
    - ``all_related_entries`` is the monotonic union of physical-directory-matched entries
      (matching ``content_hash`` or missing ``content_hash``) and ALL ``revisions``/``installed``
      records for ``material_id`` and any ``material_id`` matched by physical directory.
      Never short-circuited when an exact ``(material_id, revision_id)`` exists.
    - ``id_matched_entries`` holds exact ``(material_id, revision_id)`` matches (revisions first, installed last).
    - ``sig_matched_entries`` holds all ``(physical_dir, content_hash)`` matches (revisions first, installed last).
    """
    revisions_map = sync_index.get("revisions")
    installed = sync_index.get("installed")

    all_related: list[dict[str, Any]] = []
    seen_ids: set[int] = set()

    def _add_related(entry: Any) -> None:
        if isinstance(entry, dict):
            obj_id = id(entry)
            if obj_id not in seen_ids:
                seen_ids.add(obj_id)
                all_related.append(entry)

    dir_matches = _make_dir_matcher(
        root=root,
        normalized_dir=normalized_dir,
        target_fs_id=target_fs_id,
        snapshot=snapshot,
    )

    sig_matched: list[dict[str, Any]] = []
    associated_mids: set[str] = set()
    if isinstance(material_id, str) and material_id:
        associated_mids.add(material_id)
    for extra_mid in extra_material_ids:
        if isinstance(extra_mid, str) and extra_mid:
            associated_mids.add(extra_mid)

    def _inspect_dir_entry(cand_mid: Any, raw_entry: Any) -> None:
        if not isinstance(raw_entry, dict):
            return
        entry_dir, entry_hash = _sync_entry_dir_and_hash(raw_entry)
        if not dir_matches(entry_dir):
            return
        if content_hash is not None and entry_hash is not None:
            if entry_hash == content_hash:
                sig_matched.append(raw_entry)
                _add_related(raw_entry)
                if isinstance(cand_mid, str) and cand_mid:
                    associated_mids.add(cand_mid)
        elif entry_hash is None:
            _add_related(raw_entry)
            if isinstance(cand_mid, str) and cand_mid:
                associated_mids.add(cand_mid)

    if normalized_dir is not None or target_fs_id is not None:
        if snapshot is not None:
            matching_dirs = _matching_sync_dirs(
                snapshot,
                root=root,
                normalized_dir=normalized_dir,
                target_fs_id=target_fs_id,
            )
            for record in _records_for_matching_dirs(snapshot, matching_dirs):
                _inspect_dir_entry(record.material_id, record.entry)
        else:
            if isinstance(revisions_map, dict):
                for cand_mid, mat_revs in revisions_map.items():
                    if not isinstance(mat_revs, dict):
                        continue
                    for raw_entry in mat_revs.values():
                        _inspect_dir_entry(cand_mid, raw_entry)
            if isinstance(installed, dict):
                for cand_mid, raw_entry in installed.items():
                    _inspect_dir_entry(cand_mid, raw_entry)

    id_matched: list[dict[str, Any]] = []
    for mid in associated_mids:
        if isinstance(revisions_map, dict):
            mat_revs = revisions_map.get(mid)
            if isinstance(mat_revs, dict):
                if mid == material_id and isinstance(revision_id, str) and revision_id:
                    direct_entry = mat_revs.get(revision_id)
                    if isinstance(direct_entry, dict):
                        id_matched.append(direct_entry)
                    for rev_key, raw_entry in mat_revs.items():
                        if not isinstance(raw_entry, dict):
                            continue
                        if (
                            (rev_key == revision_id or raw_entry.get("revision_id") == revision_id)
                            and raw_entry not in id_matched
                        ):
                            id_matched.append(raw_entry)
                # Monotonic denial: ALWAYS aggregate ALL revisions for this material_id
                # across all directories/histories regardless of exact revision hit.
                for raw_entry in mat_revs.values():
                    _add_related(raw_entry)
        if isinstance(installed, dict):
            inst_entry = installed.get(mid)
            if isinstance(inst_entry, dict):
                _add_related(inst_entry)
                if (
                    mid == material_id
                    and isinstance(revision_id, str)
                    and revision_id
                    and isinstance(inst_entry.get("revision_id"), str)
                    and inst_entry.get("revision_id") == revision_id
                ):
                    id_matched.append(inst_entry)

    return all_related, id_matched, sig_matched


def _resolve_material_export_identity(
    *,
    root: Path,
    material_dir: Path,
    directory_name: str,
    material_name: str,
    archive: dict[str, Any],
    stage_a: Any,
    e_vec: np.ndarray,
    k_vec: np.ndarray,
    white_c0: np.ndarray,
    archive_bytes: bytes | None = None,
    stage_a_bytes: bytes | None = None,
    stage_a_path: Path | None = None,
    include_profile_snapshot: bool = True,
    sync_index_bytes: Any = _SYNC_INDEX_UNSET,
    sync_index_snapshot: MaterialSyncIndexSnapshot | None = None,
) -> MaterialExportIdentity:
    """Capture real revision identity and shareable Stage A snapshot at load time.

    Never fabricates ``material_id`` from directory names, display names,
    ``filament_ids``, or estimated materials, never fabricates ``black_c0``,
    never falls back to directory paths for ``display_label``, and never trusts
    unverified ``package_sha256`` from local ``material.json``.
    """
    from core.single_stage import material_files, material_package, material_sync

    content_hash = material_package._local_material_content_hash(
        material_dir,
        archive,
        archive_bytes=archive_bytes,
        stage_a_bytes=stage_a_bytes,
        stage_a_path=stage_a_path,
    )
    if content_hash is not None and not _CONTENT_HASH_RE.fullmatch(content_hash):
        content_hash = None

    material_id: str | None = None
    revision_id: str | None = None
    package_sha256: str | None = None
    is_public_catalog = False
    sync_explicit_deny = False

    # Validate any explicit material_id / revision_id stored in local material.json first.
    # If local material.json carries an explicit invalid ID (e.g. null, empty, whitespace,
    # non-string, or unsafe chars), omit the reference even if _sync/index.json has a match.
    try:
        material_package._validate_archive_explicit_ids(archive)
        has_invalid_explicit_archive_id = False
    except ValueError:
        has_invalid_explicit_archive_id = True

    local_mid: str | None = None
    local_rev: str | None = None
    if not has_invalid_explicit_archive_id:
        if "material_id" in archive:
            try:
                local_mid = material_package._validate_material_package_id(
                    archive["material_id"],
                    field_name="material_id",
                )
            except ValueError:
                local_mid = None
        if "revision_id" in archive:
            try:
                local_rev = material_package._validate_material_package_id(
                    archive["revision_id"],
                    field_name="revision_id",
                )
            except ValueError:
                local_rev = None

    # Extract policy-only candidate material_ids unconditionally (even when explicit archive
    # IDs are invalid for 3MF ref emission) so cross-directory/cross-revision denial checks
    # are never bypassed by an invalid revision_id or whitespace-padded material_id.
    policy_material_ids = _extract_policy_material_ids_from_archive(archive)

    try:
        normalized_dir = material_files._normalize_relative_directory_name(directory_name)
    except ValueError:
        normalized_dir = None
    target_fs_id = _dir_fs_identity(material_dir)

    snapshot = sync_index_snapshot
    if snapshot is None:
        if sync_index_bytes is _SYNC_INDEX_INVALID:
            snapshot = load_material_sync_index_snapshot(root, raw_bytes=_SYNC_INDEX_INVALID)
        elif sync_index_bytes is _SYNC_INDEX_UNSET:
            snapshot = load_material_sync_index_snapshot(root)
        else:
            snapshot = load_material_sync_index_snapshot(root, raw_bytes=sync_index_bytes)
    sync_index = snapshot.index
    sync_index_state = snapshot.state
    sync_index_invalid = sync_index_state == "invalid"

    # 1. Independent monotonic denial aggregation across ALL related sync records
    # (never gated on candidate uniqueness or skipped when local IDs are present/invalid).
    if (
        not sync_index_invalid
        and isinstance(sync_index, dict)
        and sync_index
        and (
            (content_hash is not None and (normalized_dir is not None or target_fs_id is not None))
            or local_mid is not None
            or bool(policy_material_ids)
        )
    ):
        related_sync_entries, _id_matched, _sig_matched = _collect_sync_denial_entries(
            sync_index,
            root=root,
            target_fs_id=target_fs_id,
            normalized_dir=normalized_dir,
            content_hash=content_hash,
            material_id=local_mid,
            revision_id=local_rev,
            extra_material_ids=policy_material_ids,
            snapshot=snapshot,
        )
        sync_explicit_deny = any(
            material_sync.has_explicit_profile_export_denial(entry)
            for entry in related_sync_entries
        )

    # 2. Separate identity selection across installed and full revision history.
    candidates_by_key: dict[tuple[str, str], tuple[str | None, bool, bool]] = {}
    if (
        content_hash is not None
        and (normalized_dir is not None or target_fs_id is not None)
        and isinstance(sync_index, dict)
    ):
        dir_matches = _make_dir_matcher(
            root=root,
            normalized_dir=normalized_dir,
            target_fs_id=target_fs_id,
            snapshot=snapshot,
        )

        def _record_sync_candidate(
            cand_mid: Any,
            cand_rev: Any,
            raw_entry: dict[str, Any],
            *,
            authoritative: bool,
        ) -> None:
            if (
                not isinstance(cand_mid, str)
                or not isinstance(cand_rev, str)
                or not cand_mid.strip()
                or not cand_rev.strip()
            ):
                return
            entry_dir, entry_hash = _sync_entry_dir_and_hash(raw_entry)
            if entry_hash != content_hash or not dir_matches(entry_dir):
                return
            raw_pkg_val = raw_entry.get("package_sha256")
            raw_pkg_sha = (
                raw_pkg_val.strip().lower().removeprefix("sha256:")
                if isinstance(raw_pkg_val, str)
                else ""
            )
            pkg_sha_trusted = raw_entry.get("package_sha256_verified") is True
            cand_pkg_sha = (
                raw_pkg_sha
                if pkg_sha_trusted and _PACKAGE_SHA256_RE.fullmatch(raw_pkg_sha)
                else None
            )
            cand_deny = material_sync.has_explicit_profile_export_denial(raw_entry)
            cand_public = material_sync.is_verified_public_catalog_revision(raw_entry)
            key = (cand_mid, cand_rev)
            existing = candidates_by_key.get(key)
            if existing is None:
                candidates_by_key[key] = (cand_pkg_sha, cand_public and not cand_deny, cand_deny)
            else:
                prev_pkg_sha, prev_public, prev_deny = existing
                merged_deny = bool(prev_deny or cand_deny)
                if authoritative:
                    candidates_by_key[key] = (
                        cand_pkg_sha,
                        False if merged_deny else cand_public,
                        merged_deny,
                    )
                else:
                    candidates_by_key[key] = (
                        prev_pkg_sha,
                        False if merged_deny else prev_public,
                        merged_deny,
                    )

        matching_dirs = _matching_sync_dirs(
            snapshot,
            root=root,
            normalized_dir=normalized_dir,
            target_fs_id=target_fs_id,
        )
        # First scan full revision history so historical revisions (e.g. h1 alongside h2) resolve.
        for record in _records_for_matching_dirs(snapshot, matching_dirs, source="revision"):
            raw_rev = record.entry.get("revision_id")
            if raw_rev is None:
                raw_rev = record.revision_key
            _record_sync_candidate(record.material_id, raw_rev, record.entry, authoritative=False)

        # Overlay live installed entries as authoritative for the currently installed revision,
        # while preserving any explicit denial from historical revision records.
        for record in _records_for_matching_dirs(snapshot, matching_dirs, source="installed"):
            _record_sync_candidate(
                record.material_id,
                record.entry.get("revision_id"),
                record.entry,
                authoritative=True,
            )

        if len(candidates_by_key) == 1:
            (cand_mid, cand_rev), (cand_pkg_sha, cand_public, cand_deny) = next(
                iter(candidates_by_key.items())
            )
            sync_explicit_deny = bool(sync_explicit_deny or cand_deny)
            is_public_catalog = bool(not sync_explicit_deny and cand_public)
            try:
                material_package._validate_material_package_id(cand_mid, field_name="material_id")
                material_package._validate_material_package_id(cand_rev, field_name="revision_id")
                has_valid_sync_id = True
            except ValueError:
                has_valid_sync_id = False
            if not has_invalid_explicit_archive_id and has_valid_sync_id:
                material_id = cand_mid
                revision_id = cand_rev
                package_sha256 = cand_pkg_sha
        elif len(candidates_by_key) > 1:
            # Multiple sync revisions match (dir, content_hash): denial was already monotonically
            # aggregated above. Only adopt local ID if it is valid AND exact-matches a sync candidate;
            # never fall back to an unmatched local ID (e.g. superseded rev_red).
            if (
                not has_invalid_explicit_archive_id
                and local_mid is not None
                and local_rev is not None
                and (local_mid, local_rev) in candidates_by_key
            ):
                cand_pkg_sha, cand_public, cand_deny = candidates_by_key[(local_mid, local_rev)]
                sync_explicit_deny = bool(sync_explicit_deny or cand_deny)
                is_public_catalog = bool(not sync_explicit_deny and cand_public)
                material_id = local_mid
                revision_id = local_rev
                package_sha256 = cand_pkg_sha
            else:
                is_public_catalog = bool(
                    not sync_explicit_deny
                    and all(cand_pub for _, cand_pub, _ in candidates_by_key.values())
                )

    # Fall back to explicit material_id / revision_id stored directly in material.json ONLY when
    # no _sync/index.json candidates exist for this (dir, content_hash). Block fallback whenever
    # local archive carries any explicit invalid ID, and never trust unverified local package_sha256.
    if (
        not candidates_by_key
        and not has_invalid_explicit_archive_id
        and local_mid is not None
        and local_rev is not None
        and (material_id is None or revision_id is None)
    ):
        material_id = local_mid
        revision_id = local_rev

    # Re-check monotonic denial against the adopted (material_id, revision_id) if it differs from local_mid.
    if (
        not sync_explicit_deny
        and isinstance(sync_index, dict)
        and sync_index
        and material_id is not None
        and (material_id != local_mid or revision_id != local_rev)
    ):
        adopted_related, _, _ = _collect_sync_denial_entries(
            sync_index,
            root=root,
            target_fs_id=target_fs_id,
            normalized_dir=normalized_dir,
            content_hash=content_hash,
            material_id=material_id,
            revision_id=revision_id,
            snapshot=snapshot,
        )
        if any(material_sync.has_explicit_profile_export_denial(entry) for entry in adopted_related):
            sync_explicit_deny = True
            is_public_catalog = False

    # 3. Optional Stage A optical profile snapshot (skipped entirely when export is disabled).
    profile_disabled_reason: str | None = None
    profile: StageAOpticalProfile | None = None
    has_ambiguous_multi_channel = False
    if include_profile_snapshot:
        # Multi-channel guard: if Stage A defines multiple channels without an explicit
        # target channel selection, disable optical profile snapshot export and warn.
        channels = (
            stage_a.get("parameters", {}).get("channels")
            if isinstance(stage_a, dict) and isinstance(stage_a.get("parameters"), dict)
            else None
        )
        has_ambiguous_multi_channel = isinstance(channels, list) and len(channels) > 1
        if has_ambiguous_multi_channel:
            profile_disabled_reason = "ambiguous_multi_channel"
            _log.warning(
                "Disabled Stage A optical profile snapshot export for material %r: "
                "archive defines %d channels without explicit channel selection",
                directory_name,
                len(channels),
            )

        black_c0 = None if has_ambiguous_multi_channel else _extract_optional_black_c0(stage_a)
        if black_c0 is None and profile_disabled_reason is None:
            profile_disabled_reason = "missing_or_invalid_black_c0"
        if black_c0 is not None:
            profile = StageAOpticalProfile(
                E=(float(e_vec[0]), float(e_vec[1]), float(e_vec[2])),
                k_per_mm=(float(k_vec[0]), float(k_vec[1]), float(k_vec[2])),
                white_c0=(float(white_c0[0]), float(white_c0[1]), float(white_c0[2])),
                black_c0=black_c0,
            )
    else:
        profile_disabled_reason = "metadata_export_disabled"

    archive_explicit_deny = material_sync.has_explicit_profile_export_denial(archive)
    explicit_deny = sync_explicit_deny or archive_explicit_deny
    explicit_share = bool(
        not explicit_deny
        and not sync_index_invalid
        and (
            archive.get("allow_3mf_profile_export") is True
            or archive.get("public") is True
        )
    )
    allow_profile_export = bool(
        not explicit_deny
        and not sync_index_invalid
        and not has_ambiguous_multi_channel
        and (is_public_catalog or explicit_share)
    )
    if sync_index_invalid:
        profile = None
        if profile_disabled_reason is None:
            profile_disabled_reason = "sync_index_invalid"

    # Only use explicit safe material_name from archive; never fall back to directory path.
    raw_archive_name = archive.get("material_name")
    normalized_label = sanitize_safe_label(raw_archive_name)

    return MaterialExportIdentity(
        material_id=material_id,
        revision_id=revision_id,
        content_hash=content_hash,
        package_sha256=package_sha256,
        profile=profile,
        display_label=normalized_label,
        allow_profile_export=allow_profile_export,
        profile_export_denied=explicit_deny,
        source_slot_key=directory_name,
        profile_disabled_reason=profile_disabled_reason,
    )


def load_material_params(
    directory_name: str,
    *,
    materials_dir: str | None = None,
    include_profile_snapshot: bool = True,
    sync_index_bytes: Any = _SYNC_INDEX_UNSET,
    sync_index_snapshot: MaterialSyncIndexSnapshot | None = None,
) -> MaterialParams:
    """Load a saved material archive and extract Beer-Lambert parameters.
    加载保存的耗材档案并提取 Beer-Lambert 参数。

    Args:
        directory_name: Name of the material directory under ``materials/``.
            (materials/ 下的耗材目录名)
        materials_dir: Override materials root path. (可选的材料根目录覆盖)
        include_profile_snapshot: When ``False``, skip optional optical profile
            snapshot extraction (e.g. ``black_c0``) while still capturing revision
            lock identity fields.

    Returns:
        MaterialParams with E, k, C0_white vectors loaded.
    """
    from core.single_stage import material_files

    root = Path(materials_dir or MATERIALS_DIR)
    try:
        material_dir = material_files.resolve_saved_material_dir(root, directory_name)
    except FileNotFoundError:
        raise FileNotFoundError(f"Material directory not found: {directory_name}")

    if not materials_dir:
        relative_path = material_dir.relative_to(root.resolve())
        if (
            material_files._is_internal_material_directory(directory_name)
            or material_files._is_internal_material_directory(relative_path.as_posix())
        ):
            raise ValueError(
                f"Material '{directory_name}' belongs to an internal library directory. "
                "Choose a material from your library."
            )

    archive_path = material_dir / "material.json"
    if not archive_path.exists():
        raise FileNotFoundError(f"material.json not found in {directory_name}")

    archive_error = (
        f"Material '{directory_name}' has an unreadable material.json. "
        "Import a complete material archive."
    )
    try:
        archive_bytes = archive_path.read_bytes()
        archive = json.loads(archive_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(archive_error) from exc
    if not isinstance(archive, dict):
        raise ValueError(archive_error)
    material_name = str(archive.get("material_name") or directory_name)

    # Load stage_A_parameters.json bytes once for both solver validation and content_hash.
    stage_a_path = _resolve_stage_a_params_path(
        material_dir,
        archive,
        material_label=directory_name,
    )
    try:
        stage_a_bytes = stage_a_path.read_bytes()
        stage_a = json.loads(stage_a_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _stage_a_params_file_error(directory_name) from exc
    E, k, C0_white = validate_stage_a_solver_parameters(
        stage_a,
        material_label=directory_name,
    )

    # Estimated sRGB for preview
    material_summary = archive.get("material_summary")
    if not isinstance(material_summary, dict):
        material_summary = {}
    estimated_rgb_raw = material_summary.get("estimated_rgb")
    if isinstance(estimated_rgb_raw, list) and len(estimated_rgb_raw) >= 3:
        estimated_rgb = np.asarray(estimated_rgb_raw[:3], dtype=np.uint8)
    else:
        estimated_rgb = _linear_to_srgb_uint8(E.reshape(1, 3))[0]

    export_identity = _resolve_material_export_identity(
        root=root,
        material_dir=material_dir,
        directory_name=directory_name,
        material_name=material_name,
        archive=archive,
        stage_a=stage_a,
        e_vec=E,
        k_vec=k,
        white_c0=C0_white,
        archive_bytes=archive_bytes,
        stage_a_bytes=stage_a_bytes,
        stage_a_path=stage_a_path,
        include_profile_snapshot=include_profile_snapshot,
        sync_index_bytes=sync_index_bytes,
        sync_index_snapshot=sync_index_snapshot,
    )

    return MaterialParams(
        name=material_name,
        directory_name=directory_name,
        E=E,
        k=k,
        C0_white=C0_white,
        estimated_rgb=estimated_rgb,
        material_type=(
            archive["material_type"].strip() or None
            if isinstance(archive.get("material_type"), str)
            else None
        ),
        export_identity=export_identity,
    )


def material_output_names(selected: list[str] | None, backing: str | None) -> list[str]:
    """Order physical slots without changing which materials can form recipes."""
    names = list(selected or [])
    if names and backing and backing not in names:
        names.append(backing)
    return names


def with_independent_backing(materials: list[MaterialParams], backing: str | None) -> list[MaterialParams]:
    """Mark the extra physical slot without mutating a memoized palette."""
    from dataclasses import replace

    if backing and materials and materials[-1].directory_name == backing:
        return [*materials[:-1], replace(materials[-1], backing_only=True)]
    return materials


def load_multiple_materials(
    directory_names: list[str],
    *,
    materials_dir: str | None = None,
    include_profile_snapshot: bool = True,
    sync_index_bytes: Any = _SYNC_INDEX_UNSET,
    sync_index_snapshot: MaterialSyncIndexSnapshot | None = None,
) -> list[MaterialParams]:
    """Load multiple material archives by directory name.
    批量加载耗材档案。

    Args:
        directory_names: List of material directory names. (耗材目录名列表)
        materials_dir: Override materials root path. (可选的材料根目录覆盖)
        include_profile_snapshot: Forwarded to :func:`load_material_params`.

    Returns:
        List of MaterialParams in the same order. (按顺序的耗材参数列表)
    """
    if not directory_names:
        raise ValueError("At least one material must be selected")
    snapshot = sync_index_snapshot
    if snapshot is None:
        snapshot = load_material_sync_index_snapshot(
            Path(materials_dir or MATERIALS_DIR),
            raw_bytes=sync_index_bytes,
        )
    materials = []
    for dir_name in directory_names:
        materials.append(
            load_material_params(
                dir_name,
                materials_dir=materials_dir,
                include_profile_snapshot=include_profile_snapshot,
                sync_index_bytes=sync_index_bytes,
                sync_index_snapshot=snapshot,
            )
        )
    return materials


# ---------------------------------------------------------------------------
# Preview-color / slot-name helpers for pipeline integration
# ---------------------------------------------------------------------------


def build_material_slot_names(materials: list[MaterialParams]) -> list[str]:
    """Build slot_names list from material params — used as mesh/object names in 3MF.
    从耗材参数构建槽位名列表 — 作为 3MF 中的网格/对象名。

    Args:
        materials: List of selected materials. (已选耗材列表)

    Returns:
        List of material names. (耗材名列表)
    """
    return [m.name for m in materials]


def build_material_export_identities(
    slot_names: list[str],
    materials: list[MaterialParams],
) -> tuple[tuple[str, MaterialExportIdentity], ...]:
    """Build ordered (slot_name, export_identity) pairs captured at material selection."""
    pairs: list[tuple[str, MaterialExportIdentity]] = []
    for name, material in zip(slot_names, materials):
        if material.export_identity is not None:
            pairs.append((name, material.export_identity))
    return tuple(pairs)


def refresh_material_export_identity_live(
    identity: MaterialExportIdentity,
    *,
    materials_dir: str | None = None,
) -> MaterialExportIdentity:
    """Re-check live disk sync/archive sharing permissions for a locked revision right before 3MF write.

    If permission was revoked or tightened during conversion, immediately strip the optical profile
    and tighten ``allow_profile_export`` / ``profile_export_denied`` while preserving the valid ``ref``.
    """
    from core.single_stage import material_files, material_sync

    if identity.profile_export_denied:
        return replace(
            identity,
            allow_profile_export=False,
            profile_export_denied=True,
            profile=None,
        )

    root = Path(materials_dir or MATERIALS_DIR)
    found_live_evidence = False
    live_sync_deny = False
    live_public_catalog = False
    live_archive_deny = False
    live_explicit_share = False

    # Resolve physical directory identity once for both live sync matching and archive inspection.
    norm_dir: str | None = None
    material_dir: Path | None = None
    if identity.source_slot_key:
        try:
            norm_dir = material_files._normalize_relative_directory_name(identity.source_slot_key)
        except ValueError:
            norm_dir = None
        try:
            material_dir = material_files.resolve_saved_material_dir(root, identity.source_slot_key)
        except (FileNotFoundError, OSError, ValueError):
            material_dir = None
    target_fs_id = _dir_fs_identity(material_dir)

    # 1. Re-read live material.json from disk first for explicit archive visibility/share/deny
    # flags and policy-only candidate material_ids (even when explicit archive IDs are invalid
    # for 3MF ref emission).
    live_policy_material_ids: tuple[str, ...] = ()
    live_archive_invalid = False
    if material_dir is not None:
        archive_path = material_dir / "material.json"
        try:
            archive_exists = archive_path.is_file()
        except OSError:
            archive_exists = False
            live_archive_invalid = True
        if archive_exists:
            try:
                archive = material_files._load_json_object(
                    archive_path,
                    "Material archive unreadable during live permission re-check",
                )
                found_live_evidence = True
                live_policy_material_ids = _extract_policy_material_ids_from_archive(archive)
                live_archive_deny = material_sync.has_explicit_profile_export_denial(archive)
                live_explicit_share = bool(
                    not live_archive_deny
                    and (
                        archive.get("allow_3mf_profile_export") is True
                        or archive.get("public") is True
                    )
                )
            except FileNotFoundError:
                pass
            except (OSError, ValueError):
                live_archive_invalid = True

    # 2. Re-read live sync index from disk preserving missing / invalid / ready states,
    # and aggregate ALL related records by BOTH (physical_dir, content_hash) AND
    # (material_id, revision_id) / policy material_ids without mutual exclusion.
    sync_index, sync_index_state = material_sync._load_material_sync_index_with_state(root)
    if sync_index_state == "invalid" or live_archive_invalid:
        return replace(
            identity,
            allow_profile_export=False,
            profile_export_denied=bool(identity.profile_export_denied or live_archive_deny),
            profile=None,
            profile_disabled_reason=(
                identity.profile_disabled_reason
                or ("sync_index_invalid" if sync_index_state == "invalid" else "archive_invalid")
            ),
        )
    if sync_index_state == "ready" and isinstance(sync_index, dict):
        all_related, id_matched, sig_matched = _collect_sync_denial_entries(
            sync_index,
            root=root,
            target_fs_id=target_fs_id,
            normalized_dir=norm_dir,
            content_hash=identity.content_hash,
            material_id=identity.material_id,
            revision_id=identity.revision_id,
            extra_material_ids=live_policy_material_ids,
        )

        if all_related:
            found_live_evidence = True
            # Monotonic OR: if ANY related sync record denies export, denial wins unconditionally.
            live_sync_deny = any(
                material_sync.has_explicit_profile_export_denial(e) for e in all_related
            )
            if live_sync_deny:
                live_public_catalog = False
            elif id_matched:
                # Authoritative entry (installed if present, else last revision entry) determines public catalog status.
                live_public_catalog = material_sync.is_verified_public_catalog_revision(
                    id_matched[-1]
                )
            elif sig_matched:
                live_public_catalog = all(
                    material_sync.is_verified_public_catalog_revision(e) for e in sig_matched
                )
            else:
                live_public_catalog = False

    if not found_live_evidence:
        return identity

    final_denied = bool(identity.profile_export_denied or live_sync_deny or live_archive_deny)
    final_allow = bool(
        not final_denied
        and identity.allow_profile_export
        and (live_public_catalog or live_explicit_share)
    )
    if final_denied or not final_allow:
        return replace(
            identity,
            allow_profile_export=False,
            profile_export_denied=final_denied,
            profile=None,
        )
    return identity


def refresh_material_export_identities_for_export(
    identities: Sequence[tuple[str, MaterialExportIdentity]],
    *,
    materials_dir: str | None = None,
) -> tuple[tuple[str, MaterialExportIdentity], ...]:
    """Re-verify live permissions for all export identities immediately prior to 3MF packaging."""
    return tuple(
        (slot_name, refresh_material_export_identity_live(identity, materials_dir=materials_dir))
        for slot_name, identity in identities
    )


def capture_locked_material_revisions(
    materials: list[MaterialParams],
) -> list[dict[str, str | None]]:
    """Capture a picklable per-slot revision lock snapshot at selection/preview time."""
    locked: list[dict[str, str | None]] = []
    for material in materials:
        identity = material.export_identity
        locked.append(
            {
                "source_slot_key": (
                    identity.source_slot_key
                    if identity is not None and identity.source_slot_key
                    else material.directory_name
                ),
                "material_id": identity.material_id if identity is not None else None,
                "revision_id": identity.revision_id if identity is not None else None,
                "content_hash": identity.content_hash if identity is not None else None,
            }
        )
    return locked


def verify_locked_material_revisions(
    locked_revisions: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    current_materials: list[MaterialParams],
) -> str | None:
    """Verify loaded materials still match the revision and content hash locked at preview time.

    Returns ``None`` on match, or a descriptive error message when a material changed.
    Sharing permission changes (e.g. revocation) are intentionally NOT treated as a
    revision mismatch so export proceeds while immediately stripping private profiles.
    """
    current_locked = capture_locked_material_revisions(current_materials)
    if len(locked_revisions) != len(current_locked):
        return (
            f"Selected material count changed since preview "
            f"({len(locked_revisions)} locked vs {len(current_locked)} loaded). "
            "Please re-select materials and re-preview."
        )
    for idx, (expected, actual) in enumerate(zip(locked_revisions, current_locked)):
        if not isinstance(expected, dict):
            return f"Invalid locked material revision record at slot {idx + 1}."
        for field in ("source_slot_key", "material_id", "revision_id", "content_hash"):
            if expected.get(field) != actual.get(field):
                slot_key = actual.get("source_slot_key") or expected.get("source_slot_key") or f"slot {idx + 1}"
                return (
                    f"Material '{slot_key}' changed since preview ({field} mismatch: "
                    f"locked={expected.get(field)!r}, current={actual.get(field)!r}). "
                    "Please re-select materials and re-preview before generating."
                )
    return None


def build_material_preview_colors(
    materials: list[MaterialParams],
) -> dict[int, list[int]]:
    """Build preview_colors mapping from material params.
    从耗材参数构建预览颜色映射。

    Args:
        materials: List of selected materials. (已选耗材列表)

    Returns:
        Dict mapping material_id (int) to [R, G, B, A] list. (材料ID到RGBA映射)
    """
    preview: dict[int, list[int]] = {}
    for idx, mat in enumerate(materials):
        rgb = mat.estimated_rgb.tolist()
        preview[idx] = [int(rgb[0]), int(rgb[1]), int(rgb[2]), 255]
    return preview


def _looks_like_white_material_label(label: object) -> bool:
    text = str(label or "").strip().lower()
    if not text:
        return False
    if "白" in text:
        return True
    tokens = (
        text.replace("\\", "/")
        .replace("/", " ")
        .replace("-", " ")
        .replace("_", " ")
        .split()
    )
    return "white" in tokens or "w" in tokens


def _preview_color_rgb(preview_colors: object, idx: int) -> np.ndarray | None:
    if not isinstance(preview_colors, dict):
        return None
    raw = preview_colors.get(idx)
    if raw is None:
        raw = preview_colors.get(str(idx))
    if not isinstance(raw, (list, tuple)) or len(raw) < 3:
        return None
    try:
        rgb = np.asarray([int(raw[0]), int(raw[1]), int(raw[2])], dtype=np.int32)
    except (TypeError, ValueError):
        return None
    if not bool(np.all((0 <= rgb) & (rgb <= 255))):
        return None
    return rgb


def infer_material_archive_base_channel_idx(
    selected_materials: list,
    slot_names: list,
    preview_colors: object,
) -> int:
    """Infer the white/base channel index for a material-archive palette.
    推断耗材档案 palette 中的白色/底色通道索引。

    Args:
        selected_materials: Material directory names in user-selected order.
            (用户选择顺序下的耗材目录名)
        slot_names: Display slot names aligned with ``selected_materials``.
            (与耗材顺序对齐的显示槽位名)
        preview_colors: Optional preview color map keyed by material index.
            (按材料索引存储的预览颜色映射)

    Returns:
        Best-effort base channel index, falling back to ``0`` when no white
        candidate is identifiable. (推断出的底色通道索引；无法识别时回退 0)
    """
    for idx, dir_name in enumerate(selected_materials):
        raw_slot = slot_names[idx] if idx < len(slot_names) else None
        if (
            _looks_like_white_material_label(raw_slot)
            or _looks_like_white_material_label(dir_name)
        ):
            return idx
    target = np.asarray((245, 245, 245), dtype=np.int32)
    best_idx = 0
    best_dist: int | None = None
    for idx in range(len(selected_materials)):
        rgb = _preview_color_rgb(preview_colors, idx)
        if rgb is None:
            continue
        dist = int(np.sum((rgb - target) ** 2))
        if best_dist is None or dist < best_dist:
            best_dist = dist
            best_idx = idx
    return best_idx if best_dist is not None and best_dist <= 6400 else 0
