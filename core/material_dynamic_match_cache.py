"""Persistent exact RGB frontiers, separate from candidate catalogs and UI state."""

from __future__ import annotations

import hashlib
import json
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Iterator

import numpy as np

from api.structured_logging import get_logger
from core.material_cache import _pack_srgb, default_cache_directory
from core.material_color_solver import MaterialParams
from core.material_dynamic_catalog_cache import (
    _DynamicCatalogKeyLock,
    _metadata_bytes,
    _write_catalog_payload_unlocked,
    build_dynamic_catalog_cache_key,
)
from core.material_dynamic_solver import (
    DynamicCandidateCatalog,
    DynamicMaterialCandidateError,
    DynamicMaterialSolveConfig,
    DynamicMaterialSolveSignature,
    ExactDynamicSearchResult,
)


DYNAMIC_MATCH_ALGORITHM_VERSION = "dynamic-exact-cam16-ucs-v3"
_SCHEMA_VERSION = 2
_MAX_TARGET_ROWS = 65_536
_MAX_CACHE_BYTES = 128 * 1024 * 1024
_LOCK_SLOT_COUNT = 32
_log = get_logger(__name__)
_ARRAY_FIELDS = (
    "target_srgb", "candidate_indices", "cam16_ucs_distance", "fixed_max_cam16_ucs_distance",
)


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _warn_cache_io(operation: str, path: Path, error: OSError) -> None:
    _log.warning(
        "Exact dynamic match cache I/O failed; continuing with exact computed results",
        extra={
            "event": "dynamic_material_match_cache_io_failed",
            "operation": operation, "cache_key": path.stem,
            "error_type": type(error).__name__, "error_errno": error.errno,
        },
    )


@contextmanager
def _cache_lock(path: Path, layer_count: int) -> Iterator[bool]:
    """Handle only lock I/O; errors from the protected search still propagate."""
    lock = _DynamicCatalogKeyLock(path, layer_count=layer_count)
    try:
        lock.__enter__()
    except DynamicMaterialCandidateError as exc:
        if not isinstance(exc.__cause__, OSError):
            raise
        _warn_cache_io("lock", path, exc.__cause__)
        yield False
        return
    try:
        yield True
    finally:
        try:
            lock.__exit__(None, None, None)
        except OSError as exc:
            _warn_cache_io("unlock", path, exc)


def _arrays_fingerprint(arrays: tuple[np.ndarray, ...]) -> str:
    digest = hashlib.sha256()
    for array in arrays:
        contiguous = np.ascontiguousarray(array)
        digest.update(_json_bytes((contiguous.dtype.str, contiguous.shape)))
        digest.update(memoryview(contiguous.reshape(-1)).cast("B"))
    return digest.hexdigest()


def _solve_signature(
    materials: list[MaterialParams], catalog: DynamicCandidateCatalog,
    backing_material_index: int, layer_height_mm: float, substrate: str,
    config: DynamicMaterialSolveConfig, candidate_budget: int, search_engine_policy: str,
) -> DynamicMaterialSolveSignature:
    catalog_key = build_dynamic_catalog_cache_key(
        materials, backing_material_index=backing_material_index,
        layer_height_mm=layer_height_mm, substrate=substrate,
        min_layer_count=config.min_layer_count, max_layer_count=config.max_layer_count,
        candidate_budget=candidate_budget,
    )
    # Match identity uses complete values, without the candidate cache's
    # historical six-decimal optical equivalence or canonical material reorder.
    material_fingerprints = tuple(
        hashlib.sha256(_json_bytes({
            "name": material.name, "directory_name": material.directory_name,
            "material_type": material.material_type,
            **{name: np.asarray(getattr(material, name)).tolist()
               for name in ("E", "k", "C0_white", "estimated_rgb")},
        })).hexdigest()
        for material in materials
    )
    return DynamicMaterialSolveSignature(
        material_fingerprints=material_fingerprints,
        backing_material_index=backing_material_index,
        substrate=substrate,
        layer_height_mm=layer_height_mm,
        min_layer_count=config.min_layer_count,
        max_layer_count=config.max_layer_count,
        candidate_budget=candidate_budget,
        cam16_ucs_tolerance=config.cam16_ucs_tolerance,
        algorithm_version=DYNAMIC_MATCH_ALGORITHM_VERSION,
        catalog_algorithm_version=catalog_key.algorithm_version,
        candidate_source_version=catalog_key.candidate_source_version,
        catalog_fingerprint=_arrays_fingerprint((
            catalog.score_srgb, catalog.score_lab, catalog.print_recipes,
            catalog.minimum_actual_layer_counts, catalog.max_layer_reachable,
            catalog.source_indices,
        )),
        search_engine_policy=search_engine_policy,
    )


@dataclass(frozen=True)
class _ExactMatchArtifact:
    signature: DynamicMaterialSolveSignature
    targets: np.ndarray
    search: ExactDynamicSearchResult

    def __post_init__(self) -> None:
        source = np.asarray(self.targets, dtype=np.uint8)
        targets = np.frombuffer(source.tobytes(), dtype=np.uint8).reshape(source.shape)
        object.__setattr__(self, "targets", targets)


def _validate_search(
    search: ExactDynamicSearchResult, targets: np.ndarray,
    catalog: DynamicCandidateCatalog, signature: DynamicMaterialSolveSignature,
) -> None:
    """Reject partial/invalid results before they can become reusable evidence."""
    indices = search.cumulative_best_candidate_indices
    values = search.cumulative_best_cam16_ucs_distance
    caps = np.arange(signature.min_layer_count, signature.max_layer_count + 1)
    if indices.shape != (len(targets), len(caps)):
        raise DynamicMaterialCandidateError(
            "exact search shape does not match its targets and layer range",
            layer_count=signature.max_layer_count, phase="exact_search",
        )
    invalid = (indices < 0) | (indices >= len(catalog.score_srgb)) | ~np.isfinite(values) | (values < 0)
    if not np.any(invalid):
        invalid = catalog.minimum_actual_layer_counts[indices] > caps[None, :]
    if np.any(invalid):
        row, offset = np.argwhere(invalid)[0]
        raise DynamicMaterialCandidateError(
            "exact search contains an invalid layer-cap candidate or color error",
            layer_count=int(caps[offset]), phase="exact_search",
            target_srgb=tuple(int(value) for value in targets[row]),
        )
    if np.any(~np.isfinite(search.fixed_max_cam16_ucs_distance)) or np.any(search.fixed_max_cam16_ucs_distance < 0):
        raise DynamicMaterialCandidateError(
            "fixed maximum-layer baseline is unavailable",
            layer_count=signature.max_layer_count, phase="fixed_max_baseline",
        )
    if np.any(np.diff(values, axis=1) > 0) or np.any(values[:, -1] > search.fixed_max_cam16_ucs_distance):
        raise DynamicMaterialCandidateError(
            "exact search frontier or fixed maximum-layer baseline is inconsistent",
            layer_count=signature.max_layer_count, phase="exact_search",
        )


def _load_artifact(
    path: Path, signature: DynamicMaterialSolveSignature, catalog: DynamicCandidateCatalog,
) -> _ExactMatchArtifact | None:
    if not path.is_file():
        return None
    try:
        with np.load(path, allow_pickle=False) as archive:
            if set(archive.files) != {*_ARRAY_FIELDS, "metadata_json"}:
                return None
            try:
                raw_metadata = archive["metadata_json"]
                targets, indices, values, fixed = (archive[name] for name in _ARRAY_FIELDS)
            except (NotImplementedError, RuntimeError):
                # ZIP member flags/methods can be corrupt despite a readable
                # central directory. Limit these catches to member extraction.
                return None
            if raw_metadata.dtype != np.uint8 or raw_metadata.ndim != 1:
                return None
            metadata = json.loads(raw_metadata.tobytes().decode("utf-8"))
            if (
                metadata["schema_version"] != _SCHEMA_VERSION
                or _json_bytes(metadata["signature"]) != _json_bytes(asdict(signature))
                or metadata["engine"] != signature.search_engine_policy.removesuffix("-then-numpy")
            ):
                return None
            if (
                targets.dtype != np.uint8 or targets.ndim != 2 or targets.shape[1] != 3
                or len(targets) > _MAX_TARGET_ROWS
                or indices.dtype != np.int64 or values.dtype != np.float64
                or fixed.dtype != np.float64
                or np.any(np.diff(_pack_srgb(targets).astype(np.int64)) <= 0)
            ):
                return None
            if metadata["payload_fingerprint"] != _arrays_fingerprint((targets, indices, values, fixed)):
                return None
            search = ExactDynamicSearchResult(
                cumulative_best_candidate_indices=indices,
                cumulative_best_cam16_ucs_distance=values, fixed_max_cam16_ucs_distance=fixed,
                engine=metadata["engine"],
            )
            _validate_search(search, targets, catalog, signature)
            return _ExactMatchArtifact(signature, targets, search)
    except (
        ValueError, TypeError, KeyError, EOFError, zipfile.BadZipFile,
        zlib.error, DynamicMaterialCandidateError,
    ):
        return None


def _save_artifact(path: Path, artifact: _ExactMatchArtifact) -> None:
    search = artifact.search
    arrays = (
        artifact.targets, search.cumulative_best_candidate_indices,
        search.cumulative_best_cam16_ucs_distance, search.fixed_max_cam16_ucs_distance,
    )
    payload = dict(zip(_ARRAY_FIELDS, arrays))
    payload["metadata_json"] = _metadata_bytes({
        "schema_version": _SCHEMA_VERSION,
        "signature": asdict(artifact.signature),
        "engine": search.engine,
        "payload_fingerprint": _arrays_fingerprint(arrays),
    })
    _write_catalog_payload_unlocked(path, payload)


def _take_search(search: ExactDynamicSearchResult, positions: np.ndarray) -> ExactDynamicSearchResult:
    return ExactDynamicSearchResult(
        cumulative_best_candidate_indices=search.cumulative_best_candidate_indices[positions],
        cumulative_best_cam16_ucs_distance=search.cumulative_best_cam16_ucs_distance[positions],
        fixed_max_cam16_ucs_distance=search.fixed_max_cam16_ucs_distance[positions], engine=search.engine,
    )


def _retain_requested_rows(
    artifact: _ExactMatchArtifact, requested_keys: np.ndarray,
) -> _ExactMatchArtifact:
    if len(artifact.targets) <= _MAX_TARGET_ROWS:
        return artifact
    keys = _pack_srgb(artifact.targets)
    requested = np.isin(keys, requested_keys)
    positions = np.concatenate((np.flatnonzero(requested), np.flatnonzero(~requested)))
    retained = np.sort(positions[:_MAX_TARGET_ROWS])
    return _ExactMatchArtifact(
        artifact.signature, artifact.targets[retained], _take_search(artifact.search, retained),
    )


def _enforce_namespace_budget(directory: Path) -> None:
    """Evict only this module's rebuildable payloads while holding its I/O lock."""
    # Every writer owns this same namespace lock. Any temporary file left here
    # at a later lock acquisition belongs to a writer that already exited.
    for abandoned in directory.glob("matches-*.npz.tmp-*"):
        abandoned.unlink(missing_ok=True)
    records = [(path.stat().st_mtime_ns, path.stat().st_size, path)
               for path in directory.glob("matches-*.npz") if path.is_file()]
    total = sum(size for _modified, size, _path in records)
    for _modified, size, path in sorted(records):
        if total <= _MAX_CACHE_BYTES:
            break
        path.unlink(missing_ok=True)
        total -= size


def load_or_search_dynamic_matches(
    *, targets: np.ndarray, catalog: DynamicCandidateCatalog,
    materials: list[MaterialParams], backing_material_index: int,
    layer_height_mm: float, substrate: str, config: DynamicMaterialSolveConfig,
    candidate_budget: int, searcher: Callable[[np.ndarray], ExactDynamicSearchResult],
    search_engine_policy: str, cache_root: str | Path | None = None,
) -> ExactDynamicSearchResult:
    """Reuse complete exact frontiers; compute only new unique RGB rows.

    Results contain no area, session, tolerance-selected recipe, or override.
    The caller always reapplies its own selection and pipeline metadata. A
    signature retains at most 65536 RGB rows and all match payloads together
    retain at most 128 MiB. These limits never limit a request or its search.
    """
    if len(targets) == 0:
        return searcher(targets)
    signature = _solve_signature(
        materials, catalog, backing_material_index, layer_height_mm, substrate,
        config, candidate_budget, search_engine_policy,
    )
    signature_id = hashlib.sha256(_json_bytes(asdict(signature))).hexdigest()
    directory = default_cache_directory(cache_root) / "dynamic-matches"
    path = directory / f"matches-{signature_id}.npz"
    unique_targets, inverse = np.unique(targets, axis=0, return_inverse=True)
    # Fixed lock slots prevent unbounded lock-file growth as signatures change.
    # Search holds only its slot. Reads/writes/eviction hold the short I/O lock,
    # so an eviction cannot race an NPZ read or a write from another slot.
    slot = int(signature_id[:8], 16) % _LOCK_SLOT_COUNT
    slot_path = directory / f"slot-{slot}"
    io_path = directory / "namespace"
    with _cache_lock(slot_path, config.max_layer_count) as slot_locked:
        if not slot_locked:
            fresh = searcher(targets)
            _validate_search(fresh, targets, catalog, signature)
            return fresh
        cached = None
        with _cache_lock(io_path, config.max_layer_count) as io_locked:
            if io_locked:
                try:
                    cached = _load_artifact(path, signature, catalog)
                except OSError as exc:
                    _warn_cache_io("read", path, exc)
        previous_targets = cached.targets if cached is not None else np.empty((0, 3), dtype=np.uint8)
        previous_keys = _pack_srgb(previous_targets)
        requested_keys = _pack_srgb(unique_targets)
        missing = ~np.isin(requested_keys, previous_keys)
        if np.any(missing) or cached is None:
            new_targets = unique_targets[missing]
            fresh = searcher(new_targets)
            _validate_search(fresh, new_targets, catalog, signature)
            if fresh.engine != search_engine_policy.removesuffix("-then-numpy"):
                # A transient fallback must not become persistent NumPy rows
                # under a compiled signature. If there were hits, solve this whole
                # request again so one returned batch never mixes engines.
                if np.all(missing):
                    return _take_search(fresh, inverse)
                complete = searcher(targets)
                _validate_search(complete, targets, catalog, signature)
                return complete
            merged_targets = np.concatenate((previous_targets, new_targets))
            if cached is None:
                merged_search = fresh
            else:
                merged_search = ExactDynamicSearchResult(
                    cumulative_best_candidate_indices=np.concatenate((
                        cached.search.cumulative_best_candidate_indices,
                        fresh.cumulative_best_candidate_indices,
                    )),
                    cumulative_best_cam16_ucs_distance=np.concatenate((
                        cached.search.cumulative_best_cam16_ucs_distance, fresh.cumulative_best_cam16_ucs_distance,
                    )),
                    fixed_max_cam16_ucs_distance=np.concatenate((
                        cached.search.fixed_max_cam16_ucs_distance, fresh.fixed_max_cam16_ucs_distance,
                    )), engine=fresh.engine,
                )
            order = np.argsort(_pack_srgb(merged_targets))
            cached = _ExactMatchArtifact(signature, merged_targets[order], _take_search(merged_search, order))
            retained = _retain_requested_rows(cached, requested_keys)
            with _cache_lock(io_path, config.max_layer_count) as io_locked:
                if io_locked:
                    try:
                        _enforce_namespace_budget(directory)
                    except OSError as exc:
                        _warn_cache_io("trim", directory, exc)
                    try:
                        _save_artifact(path, retained)
                    except OSError as exc:
                        _warn_cache_io("write", path, exc)
                    try:
                        _enforce_namespace_budget(directory)
                    except OSError as exc:
                        _warn_cache_io("trim", directory, exc)
        positions = np.searchsorted(_pack_srgb(cached.targets), requested_keys)
        return _take_search(cached.search, positions[inverse])
