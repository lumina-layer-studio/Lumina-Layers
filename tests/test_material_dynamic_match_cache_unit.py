"""Exact dynamic preview/generate reuse with real, small material catalogs."""

from __future__ import annotations

import multiprocessing
import json
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import numpy as np
import pytest

import core.material_dynamic_solver as solver
from core.material_color_solver import MaterialParams
from core.material_cache import default_cache_directory


COMPILED_ENGINE = solver.kernels.ENGINE


def _match_files(root: Path) -> list[Path]:
    return sorted((default_cache_directory(root) / "dynamic-matches").glob("matches-*.npz"))


def _materials() -> list[MaterialParams]:
    # Authored optical values: no archive names or ticket-identifying data.
    return [
        MaterialParams(
            name=name,
            directory_name=name,
            E=np.asarray(equilibrium, dtype=np.float64),
            k=np.asarray(absorption, dtype=np.float64),
            C0_white=np.ones(3, dtype=np.float64),
            estimated_rgb=np.asarray(rgb, dtype=np.uint8),
            material_type="PLA",
        )
        for name, equilibrium, absorption, rgb in (
            ("fixture-backing", (0.92, 0.90, 0.86), (7.2, 8.1, 7.6), (246, 243, 238)),
            ("fixture-red", (0.78, 0.025, 0.018), (6.4, 9.2, 8.7), (229, 44, 36)),
            ("fixture-blue", (0.014, 0.055, 0.73), (8.6, 7.9, 5.8), (31, 66, 222)),
        )
    ]


def _solve(targets: np.ndarray, cache_root: Path, **overrides):
    arguments = {
        "materials": _materials(),
        "backing_material_index": 0,
        "layer_height_mm": 0.08,
        "substrate": "white",
        "config": solver.DynamicMaterialSolveConfig(5, 7, 0.5),
        "material_candidate_budget": 2048,
        "catalog_cache_root": cache_root,
    }
    arguments.update(overrides)
    return solver.solve_dynamic_material_colors(targets, **arguments)


@pytest.fixture(autouse=True)
def _use_exact_numpy(monkeypatch: pytest.MonkeyPatch) -> None:
    # Exercise the production exact fallback without paying a JIT startup per child.
    monkeypatch.setattr(solver.kernels, "ENGINE", "numpy")


def test_preview_then_generate_reuses_every_exact_layer_option_in_input_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = np.asarray([[205, 70, 55], [75, 85, 180], [170, 140, 160]], dtype=np.uint8)
    preview = _solve(targets, tmp_path)

    def forbidden_search(*_args, **_kwargs):
        pytest.fail("a repeated target must reuse its saved exact search result")

    monkeypatch.setattr(solver, "search_dynamic_catalog_exact", forbidden_search)
    generation = _solve(targets[[2, 0, 2, 1]], tmp_path)

    assert generation.matches == tuple(preview.matches[index] for index in (2, 0, 2, 1))
    assert generation.layer_counts == preview.layer_counts
    assert generation.candidate_count_after_dedup == preview.candidate_count_after_dedup


def test_local_color_edit_searches_only_new_unique_rgb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = np.asarray([[205, 70, 55], [75, 85, 180], [170, 140, 160]], dtype=np.uint8)
    expected = _solve(targets, tmp_path / "reference")
    _solve(targets[:2], tmp_path / "shared")
    searched: list[np.ndarray] = []
    exact_search = solver.search_dynamic_catalog_exact

    def observe_search(rows, *args, **kwargs):
        searched.append(rows.copy())
        return exact_search(rows, *args, **kwargs)

    monkeypatch.setattr(solver, "search_dynamic_catalog_exact", observe_search)
    edited = _solve(targets[[1, 2, 0, 2]], tmp_path / "shared")

    assert len(searched) == 1
    np.testing.assert_array_equal(searched[0], targets[2:])
    assert edited.matches == tuple(expected.matches[index] for index in (1, 2, 0, 2))


def _read_saved_in_new_process(cache_root: str, targets: np.ndarray, connection) -> None:
    solver.kernels.ENGINE = "numpy"

    def forbidden_search(*_args, **_kwargs):
        raise AssertionError("the new process recomputed a saved target")

    solver.search_dynamic_catalog_exact = forbidden_search
    try:
        connection.send((True, _solve(targets, Path(cache_root))))
    except BaseException as exc:
        connection.send((False, repr(exc)))
    finally:
        connection.close()


def test_independent_worker_restores_matches_without_search(tmp_path: Path) -> None:
    targets = np.asarray([[205, 70, 55], [75, 85, 180]], dtype=np.uint8)
    expected = _solve(targets, tmp_path)
    context = multiprocessing.get_context("spawn")
    receiving, sending = context.Pipe(duplex=False)
    process = context.Process(
        target=_read_saved_in_new_process, args=(str(tmp_path), targets, sending),
    )
    process.start()
    sending.close()
    try:
        assert receiving.poll(30), "worker did not return its persisted result"
        ok, result = receiving.recv()
        assert ok, result
        assert result == expected
        process.join(timeout=10)
        assert process.exitcode == 0
    finally:
        if process.is_alive():
            process.terminate()
            process.join(timeout=10)
        receiving.close()


@pytest.mark.parametrize("compiled", [False, True])
def test_cached_raw_frontiers_are_bitwise_equal_to_direct_exact_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compiled: bool,
) -> None:
    import core.material_dynamic_match_cache as cache

    monkeypatch.setattr(solver.kernels, "ENGINE", COMPILED_ENGINE if compiled else "numpy")
    targets = np.asarray([[205, 70, 55], [75, 85, 180], [170, 140, 160]], dtype=np.uint8)
    materials = _materials()
    config = solver.DynamicMaterialSolveConfig(5, 7, 0.5)
    catalog = solver.prepare_dynamic_material_catalog(
        materials, 0, 0.08, "white", config,
        material_candidate_budget=2048, catalog_cache_root=tmp_path,
    ).catalog
    direct = solver.search_dynamic_catalog_exact(targets, catalog, 5, 7)
    assert direct.engine == (COMPILED_ENGINE if compiled else "numpy")
    arguments = dict(
        targets=targets, catalog=catalog, materials=materials, backing_material_index=0,
        layer_height_mm=0.08, substrate="white", config=config, candidate_budget=2048,
        search_engine_policy=f"{COMPILED_ENGINE}-then-numpy" if compiled else "numpy",
        cache_root=tmp_path,
    )
    cold = cache.load_or_search_dynamic_matches(
        **arguments, searcher=lambda rows: solver.search_dynamic_catalog_exact(rows, catalog, 5, 7),
    )
    warm = cache.load_or_search_dynamic_matches(
        **arguments, searcher=lambda _rows: pytest.fail("every target should have been persisted"),
    )
    for field in (
        "cumulative_best_candidate_indices", "cumulative_best_cam16_ucs_distance", "fixed_max_cam16_ucs_distance",
    ):
        np.testing.assert_array_equal(getattr(cold, field), getattr(direct, field))
        np.testing.assert_array_equal(getattr(warm, field), getattr(direct, field))
    expected_matches = solver._build_dynamic_color_matches(targets, catalog, direct, (5, 6, 7), 0.5)
    assert _solve(targets, tmp_path).matches == expected_matches


@pytest.mark.parametrize("change", [
    "material", "subprecision", "order", "backing", "height", "substrate",
    "minimum", "maximum", "budget", "tolerance", "algorithm", "candidate_version",
    "catalog_version", "catalog_rows",
])
def test_every_solve_identity_change_invalidates_saved_frontiers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    import core.material_dynamic_match_cache as cache

    targets = np.asarray([[170, 140, 160]], dtype=np.uint8)
    _solve(targets, tmp_path)
    searched: list[np.ndarray] = []
    original_search = solver.search_dynamic_catalog_exact

    def observe_search(rows, *args, **kwargs):
        searched.append(rows.copy())
        return original_search(rows, *args, **kwargs)

    monkeypatch.setattr(solver, "search_dynamic_catalog_exact", observe_search)
    _solve(targets, tmp_path)
    assert searched == [], "the unchanged solve must first demonstrate a real cache hit"
    changes = {}
    if change in {"material", "subprecision"}:
        materials = _materials()
        materials[1].k[0] += 0.3 if change == "material" else 1e-8
        changes["materials"] = materials
    elif change == "order":
        changes.update(materials=list(reversed(_materials())), backing_material_index=2)
    elif change == "backing":
        changes["backing_material_index"] = 1
    elif change == "height":
        changes["layer_height_mm"] = 0.04
    elif change == "substrate":
        changes["substrate"] = "black"
    elif change in {"minimum", "maximum", "tolerance"}:
        changes["config"] = solver.DynamicMaterialSolveConfig(
            6 if change == "minimum" else 5,
            8 if change == "maximum" else 7,
            0.8 if change == "tolerance" else 0.5,
        )
    elif change == "budget":
        changes["material_candidate_budget"] = 4096
    elif change == "algorithm":
        monkeypatch.setattr(cache, "DYNAMIC_MATCH_ALGORITHM_VERSION", "test-next-exact-search")
    elif change in {"candidate_version", "catalog_version"}:
        original_key = cache.build_dynamic_catalog_cache_key
        field = "candidate_source_version" if change == "candidate_version" else "algorithm_version"
        monkeypatch.setattr(cache, "build_dynamic_catalog_cache_key", lambda *a, **k: replace(
            original_key(*a, **k), **{field: "test-next-version"},
        ))
    else:
        original_prepare = solver.prepare_dynamic_material_catalog

        def reordered_catalog(*args, **kwargs):
            prepared = original_prepare(*args, **kwargs)
            catalog = prepared.catalog
            return replace(prepared, catalog=solver.DynamicCandidateCatalog(**{
                name: getattr(catalog, name)[::-1] for name in (
                    "score_srgb", "score_lab", "print_recipes", "minimum_actual_layer_counts",
                    "max_layer_reachable", "source_indices",
                )
            }))

        monkeypatch.setattr(solver, "prepare_dynamic_material_catalog", reordered_catalog)
    result = _solve(targets, tmp_path, **changes)
    assert len(searched) == 1
    np.testing.assert_array_equal(searched[0], targets)
    assert len(result.matches[0].layer_cap_options) == len(result.layer_counts)
    assert len(_match_files(tmp_path)) == 2


def test_single_request_above_retention_limit_still_returns_every_exact_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import core.material_dynamic_match_cache as cache

    targets = np.asarray([[205, 70, 55], [75, 85, 180], [170, 140, 160]], dtype=np.uint8)
    expected = _solve(targets, tmp_path / "reference")
    monkeypatch.setattr(cache, "_MAX_TARGET_ROWS", 2)
    result = _solve(targets, tmp_path / "bounded")
    assert result == expected
    with np.load(_match_files(tmp_path / "bounded")[0], allow_pickle=False) as saved:
        assert len(saved["target_srgb"]) == 2, "only retention may be capped, never the solve"


def test_namespace_budget_evicts_only_derived_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import core.material_dynamic_match_cache as cache

    targets = np.asarray([[205, 70, 55]], dtype=np.uint8)
    expected = _solve(targets, tmp_path)
    candidate_paths = sorted((default_cache_directory(tmp_path) / "dynamic-catalogs").glob("*.npz"))
    candidates_before = {path: path.read_bytes() for path in candidate_paths}
    monkeypatch.setattr(cache, "_MAX_CACHE_BYTES", 1)
    result = _solve(targets, tmp_path, config=solver.DynamicMaterialSolveConfig(5, 7, 0.6))
    assert result.matches[0].best_range == expected.matches[0].best_range
    assert _match_files(tmp_path) == [], "the namespace must enforce its byte limit"
    assert {path: path.read_bytes() for path in candidate_paths} == candidates_before


def test_new_write_removes_only_own_abandoned_atomic_temporary_files(tmp_path: Path) -> None:
    targets = np.asarray([[205, 70, 55], [75, 85, 180]], dtype=np.uint8)
    expected = _solve(targets, tmp_path / "reference")
    _solve(targets[:1], tmp_path)
    path = _match_files(tmp_path)[0]
    abandoned = path.with_name(path.name + ".tmp-crashed-writer")
    unrelated = path.parent / "external.npz.tmp-keep"
    abandoned.write_bytes(b"partial cache payload")
    unrelated.write_bytes(b"other owner")
    assert _solve(targets, tmp_path) == expected
    assert not abandoned.exists()
    assert unrelated.read_bytes() == b"other owner"


def test_invalid_exact_search_is_not_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_search = solver.search_dynamic_catalog_exact

    def broken_search(*args, **kwargs):
        result = original_search(*args, **kwargs)
        values = result.cumulative_best_cam16_ucs_distance.copy()
        values[0, 0] = np.nan
        return replace(result, cumulative_best_cam16_ucs_distance=values)

    monkeypatch.setattr(solver, "search_dynamic_catalog_exact", broken_search)
    with pytest.raises(solver.DynamicMaterialCandidateError):
        _solve(np.asarray([[170, 140, 160]], dtype=np.uint8), tmp_path)
    assert _match_files(tmp_path) == [], "a rejected search must not poison future solves"


def test_search_results_cannot_be_reopened_for_writing_or_alias_inputs() -> None:
    indices = np.asarray([[1, 1]], dtype=np.int64)
    values = np.asarray([[2.0, 2.0]], dtype=np.float64)
    fixed = np.asarray([3.0], dtype=np.float64)
    result = solver.ExactDynamicSearchResult(indices, values, fixed, "numpy")
    indices[:] = 0
    values[:] = 0
    fixed[:] = 0
    np.testing.assert_array_equal(result.cumulative_best_candidate_indices, [[1, 1]])
    np.testing.assert_array_equal(result.cumulative_best_cam16_ucs_distance, [[2.0, 2.0]])
    np.testing.assert_array_equal(result.fixed_max_cam16_ucs_distance, [3.0])
    for array in (
        result.cumulative_best_candidate_indices,
        result.cumulative_best_cam16_ucs_distance, result.fixed_max_cam16_ucs_distance,
    ):
        with pytest.raises(ValueError):
            array.setflags(write=True)
    with pytest.raises(FrozenInstanceError):
        result.engine = "numba"


def test_empty_targets_return_empty_results_without_match_artifact(tmp_path: Path) -> None:
    result = _solve(np.empty((0, 3), dtype=np.uint8), tmp_path)
    assert result.matches == ()
    assert result.layer_counts == (5, 6, 7)
    assert _match_files(tmp_path) == []


@pytest.mark.parametrize("damage", [
    "truncated", "changed_float", "nan", "duplicate_rgb", "shape",
    "unsupported_compression", "encrypted_member",
])
def test_corrupt_artifact_is_rebuilt_without_changing_exact_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str,
) -> None:
    import core.material_dynamic_match_cache as cache

    targets = np.asarray([[205, 70, 55], [75, 85, 180]], dtype=np.uint8)
    expected = _solve(targets, tmp_path)
    path = _match_files(tmp_path)[0]
    if damage == "truncated":
        path.write_bytes(path.read_bytes()[:37])
    elif damage in {"unsupported_compression", "encrypted_member"}:
        import struct

        data = bytearray(path.read_bytes())
        offset = data.index(b"PK\x01\x02")
        if damage == "unsupported_compression":
            struct.pack_into("<H", data, offset + 10, 99)
        else:
            flags = struct.unpack_from("<H", data, offset + 8)[0]
            struct.pack_into("<H", data, offset + 8, flags | 1)
        path.write_bytes(data)
    else:
        with np.load(path, allow_pickle=False) as archive:
            payload = {name: archive[name] for name in archive.files}
        if damage == "changed_float":
            payload["cam16_ucs_distance"][0, 0] += 1.0
        elif damage == "nan":
            payload["fixed_max_cam16_ucs_distance"][0] = np.nan
        elif damage == "duplicate_rgb":
            payload["target_srgb"][0] = payload["target_srgb"][1]
        else:
            payload["target_srgb"] = payload["target_srgb"].reshape(-1)
        if damage != "changed_float":
            # A structurally wrong but internally checksummed record must also
            # be rejected, not just random ZIP/CRC or payload corruption.
            metadata = json.loads(payload["metadata_json"].tobytes())
            metadata["payload_fingerprint"] = cache._arrays_fingerprint(tuple(
                payload[name] for name in cache._ARRAY_FIELDS
            ))
            payload["metadata_json"] = np.frombuffer(json.dumps(metadata).encode(), dtype=np.uint8)
        with path.open("wb") as handle:
            np.savez_compressed(handle, **payload)
    searched = []
    original_search = solver.search_dynamic_catalog_exact

    def observe_search(rows, *args, **kwargs):
        searched.append(rows.copy())
        return original_search(rows, *args, **kwargs)

    monkeypatch.setattr(solver, "search_dynamic_catalog_exact", observe_search)
    assert _solve(targets, tmp_path) == expected
    assert len(searched) == 1
    assert len(searched[0]) == len(targets)
    searched.clear()
    assert _solve(targets, tmp_path) == expected
    assert searched == []


def test_transient_numpy_fallback_does_not_fill_a_compiled_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(solver.kernels, "ENGINE", COMPILED_ENGINE)
    targets = np.asarray([[205, 70, 55], [75, 85, 180]], dtype=np.uint8)

    def fail_compiled(*_args, **_kwargs):
        raise RuntimeError("injected transient kernel failure")

    with monkeypatch.context() as patch:
        patch.setattr(solver, "_search_exact_compiled", fail_compiled)
        fallback = _solve(targets, tmp_path)
    assert fallback.engine == "numpy"
    assert _match_files(tmp_path) == [], "NumPy fallback must not be saved under a compiled signature"
    recovered = _solve(targets, tmp_path)
    assert recovered.engine == COMPILED_ENGINE
    monkeypatch.setattr(solver, "search_dynamic_catalog_exact", lambda *_a, **_k: pytest.fail(
        "the recovered compiled result should be reusable",
    ))
    assert _solve(targets, tmp_path) == recovered


def test_partial_hit_then_engine_fallback_never_mixes_float64_frontiers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = np.asarray([[205, 70, 55], [75, 85, 180]], dtype=np.uint8)
    expected_numpy = _solve(targets, tmp_path / "numpy-reference")
    monkeypatch.setattr(solver.kernels, "ENGINE", COMPILED_ENGINE)
    original_compiled = solver._search_exact_compiled

    def one_ulp_compiled_variation(*args, **kwargs):
        # Float64 scalar/vector math need not be bit-identical on every host.
        # A bounded, valid one-ULP perturbation makes mixed-engine rows visible.
        indices, values, fixed = original_compiled(*args, **kwargs)
        return indices, np.nextafter(values, np.inf), np.nextafter(fixed, np.inf)

    with monkeypatch.context() as patch:
        patch.setattr(solver, "_search_exact_compiled", one_ulp_compiled_variation)
        _solve(targets[:1], tmp_path)
    path = _match_files(tmp_path)[0]
    original_bytes = path.read_bytes()

    def fail_compiled(*_args, **_kwargs):
        raise RuntimeError("injected transient kernel failure")

    monkeypatch.setattr(solver, "_search_exact_compiled", fail_compiled)
    result = _solve(targets, tmp_path)
    assert result == expected_numpy
    assert path.read_bytes() == original_bytes, "fallback must not alter existing compiled rows"


def test_atomic_write_failure_keeps_previous_valid_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import core.material_dynamic_catalog_cache as catalog_cache
    import core.material_dynamic_match_cache as cache

    targets = np.asarray([[205, 70, 55], [75, 85, 180]], dtype=np.uint8)
    complete = _solve(targets, tmp_path / "reference")
    expected = _solve(targets[:1], tmp_path)
    path = _match_files(tmp_path)[0]
    before = path.read_bytes()
    original_replace = catalog_cache.os.replace
    warnings: list[dict] = []
    monkeypatch.setattr(cache._log, "warning", lambda _message, *, extra: warnings.append(extra))

    def fail_match_replace(source, destination):
        if Path(destination) == path:
            raise OSError("injected atomic publication failure")
        return original_replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(catalog_cache.os, "replace", fail_match_replace)
        assert _solve(targets, tmp_path) == complete
    assert path.read_bytes() == before
    assert list(path.parent.glob("*.tmp-*")) == []
    assert any(event["operation"] == "write" for event in warnings)
    monkeypatch.setattr(solver, "search_dynamic_catalog_exact", lambda *_a, **_k: pytest.fail(
        "the valid pre-write artifact must remain reusable",
    ))
    assert _solve(targets[:1], tmp_path) == expected


@pytest.mark.parametrize("operation", ["read", "trim", "lock"])
def test_cache_io_failure_returns_exact_results_and_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str,
) -> None:
    import core.material_dynamic_match_cache as cache

    targets = np.asarray([[205, 70, 55], [75, 85, 180]], dtype=np.uint8)
    expected = _solve(targets, tmp_path / "reference")
    warnings: list[dict] = []
    # API initialization intentionally disables logger propagation. Observe this
    # logger's warning boundary, independent of other suites' logging setup.
    monkeypatch.setattr(cache._log, "warning", lambda _message, *, extra: warnings.append(extra))

    def unavailable(*_args):
        raise PermissionError(13, "injected match cache I/O failure")

    if operation == "read":
        monkeypatch.setattr(cache, "_load_artifact", unavailable)
    elif operation == "trim":
        monkeypatch.setattr(cache, "_enforce_namespace_budget", unavailable)
    else:
        class UnavailableLock(cache._DynamicCatalogKeyLock):
            def __enter__(self):
                raise solver.DynamicMaterialCandidateError(
                    "injected unavailable cache lock", layer_count=7,
                    phase="dynamic_catalog_cache_lock",
                ) from PermissionError(13, "injected match cache I/O failure")

        monkeypatch.setattr(cache, "_DynamicCatalogKeyLock", UnavailableLock)
    assert _solve(targets, tmp_path) == expected
    assert any(event["operation"] == operation for event in warnings)
    assert all(event["event"] == "dynamic_material_match_cache_io_failed" for event in warnings)


def test_exact_computation_io_error_is_not_swallowed_as_cache_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_search(*_args, **_kwargs):
        raise OSError("injected computation fault")

    monkeypatch.setattr(solver, "search_dynamic_catalog_exact", broken_search)
    with pytest.raises(OSError, match="injected computation fault"):
        _solve(np.asarray([[205, 70, 55]], dtype=np.uint8), tmp_path)
    assert _match_files(tmp_path) == []


def test_custom_runtime_loader_bypasses_exact_match_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import core.material_dynamic_match_cache as cache

    monkeypatch.setattr(cache, "load_or_search_dynamic_matches", lambda **_kwargs: pytest.fail(
        "custom runtime loaders must never share persisted matching results",
    ))
    searches = []
    original_search = solver.search_dynamic_catalog_exact

    def observe_search(rows, *args, **kwargs):
        searches.append(rows.copy())
        return original_search(rows, *args, **kwargs)

    monkeypatch.setattr(solver, "search_dynamic_catalog_exact", observe_search)
    targets = np.asarray([[205, 70, 55]], dtype=np.uint8)

    def loader(materials, layer_count, height, substrate):
        return solver.load_dynamic_candidate_runtime(
            materials, layer_count, height, substrate, candidate_budget=2048,
            cache_root=tmp_path / "custom-loader",
        )

    first = _solve(targets, tmp_path, runtime_loader=loader)
    assert _solve(targets, tmp_path, runtime_loader=loader) == first
    assert len(searches) == 2
    assert _match_files(tmp_path) == []


def _concurrent_solve(
    cache_root: str, targets: np.ndarray, connection, search_started=None,
    release_search=None, lock_attempted=None,
) -> None:
    import core.material_dynamic_match_cache as cache

    solver.kernels.ENGINE = "numpy"
    original_enter = cache._DynamicCatalogKeyLock.__enter__
    original_search = solver.search_dynamic_catalog_exact
    searched = []

    def observe_enter(lock):
        if (lock_attempted is not None and lock._lock_path.parent.name == "dynamic-matches"
                and lock._lock_path.name.startswith("slot-")):
            lock_attempted.set()
        return original_enter(lock)

    def observe_search(rows, *args, **kwargs):
        searched.extend(rows.tolist())
        if search_started is not None:
            search_started.set()
            assert release_search.wait(30), "test did not release the exact search"
        return original_search(rows, *args, **kwargs)

    cache._DynamicCatalogKeyLock.__enter__ = observe_enter
    solver.search_dynamic_catalog_exact = observe_search
    try:
        connection.send((True, _solve(targets, Path(cache_root)), searched))
    except BaseException as exc:
        connection.send((False, repr(exc), searched))
    finally:
        connection.close()


def test_overlapping_processes_merge_new_rgb_without_losing_prior_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = np.asarray([[205, 70, 55], [75, 85, 180], [170, 140, 160]], dtype=np.uint8)
    expected = _solve(targets, tmp_path / "reference")
    shared = tmp_path / "shared"
    _solve(targets[:1], shared)
    context = multiprocessing.get_context("spawn")
    started, release, attempted = (context.Event() for _ in range(3))
    first_read, first_write = context.Pipe(duplex=False)
    second_read, second_write = context.Pipe(duplex=False)
    first = context.Process(target=_concurrent_solve, args=(
        str(shared), targets[:2], first_write, started, release,
    ))
    second = context.Process(target=_concurrent_solve, args=(
        str(shared), targets[[1, 2, 0]], second_write, None, None, attempted,
    ))
    first.start()
    first_write.close()
    try:
        assert started.wait(30), "first worker did not reach its missing RGB search"
        second.start()
        second_write.close()
        assert attempted.wait(30), "second worker did not attempt the shared cache lock"
        release.set()
        for reader, process in ((first_read, first), (second_read, second)):
            assert reader.poll(30), "concurrent worker did not finish"
            ok, result, searched = reader.recv()
            assert ok, result
            expected_new = targets[1:2] if process is first else targets[2:]
            np.testing.assert_array_equal(searched, expected_new)
            expected_order = (0, 1) if process is first else (1, 2, 0)
            assert result.matches == tuple(expected.matches[index] for index in expected_order)
            process.join(timeout=10)
            assert process.exitcode == 0
    finally:
        release.set()
        for process in (first, second):
            if process.is_alive():
                process.terminate()
                process.join(timeout=10)
        first_read.close()
        second_read.close()
        second_write.close()
    monkeypatch.setattr(solver, "search_dynamic_catalog_exact", lambda *_a, **_k: pytest.fail(
        "all rows from both completed writers must survive",
    ))
    assert _solve(targets, shared) == expected


def test_cached_matches_reweight_current_pipeline_area_and_do_not_share_ui_dicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from copy import deepcopy
    from core.pipeline.material_dynamic_layers import solve_dynamic_material_targets

    monkeypatch.setenv("LUMINA_RUNTIME_CACHE_DIR", str(tmp_path))
    arguments = dict(
        unique_colors=np.asarray([[75, 85, 180], [205, 70, 55]], dtype=np.uint8),
        materials=_materials(), backing_material_index=0, layer_height_mm=0.08,
        substrate="white", min_layer_count=5, max_layer_count=7, cam16_ucs_tolerance=0.5,
    )
    first = solve_dynamic_material_targets(pixel_counts=np.asarray([1, 9]), **arguments)
    original_colors = deepcopy(first[3]["colors"])
    first[3]["colors"][0]["print_recipe_top_to_bottom"][0] = 99
    monkeypatch.setattr(solver, "search_dynamic_catalog_exact", lambda *_a, **_k: pytest.fail(
        "changing image area must reuse per-RGB exact matches",
    ))
    second = solve_dynamic_material_targets(pixel_counts=np.asarray([9, 1]), **arguments)
    for index in range(3):
        np.testing.assert_array_equal(first[index], second[index])
    assert second[3]["colors"] == original_colors
    assert second[3]["benefit_curve"] != first[3]["benefit_curve"]
    for offset, point in enumerate(second[3]["benefit_curve"]):
        expected_mean = sum(weight * color["layer_cap_options"][offset]["cam16_ucs_distance"]
                            for weight, color in zip((9, 1), original_colors)) / 10
        assert point["weighted_mean_cam16_ucs_distance"] == expected_mean


def test_signature_churn_does_not_accumulate_per_signature_lock_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import core.material_dynamic_match_cache as cache

    for index in range(40):
        monkeypatch.setattr(cache, "DYNAMIC_MATCH_ALGORITHM_VERSION", f"fixture-generation-{index}")
        _solve(np.asarray([[170, 140, 160]], dtype=np.uint8), tmp_path)
    locks = list((default_cache_directory(tmp_path) / "dynamic-matches").glob("*.lock"))
    assert len(locks) <= 33


def test_native_and_numpy_frontiers_have_separate_cache_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    native = pytest.importorskip("lumina_kernels")
    import kernel_python_reference as reference

    monkeypatch.setattr(native, "ENGINE", COMPILED_ENGINE)
    targets = np.asarray([[205, 70, 55], [75, 85, 180]], dtype=np.uint8)
    with monkeypatch.context() as patch:
        patch.setattr(solver, "kernels", reference)
        assert _solve(targets, tmp_path).engine == reference.ENGINE
    assert _solve(targets, tmp_path).engine == "native"
    assert len(_match_files(tmp_path)) == 2
    monkeypatch.setattr(solver, "search_dynamic_catalog_exact", lambda *_a, **_k: pytest.fail("cache miss"))
    assert _solve(targets, tmp_path).engine == "native"
