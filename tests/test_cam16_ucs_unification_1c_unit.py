"""Acceptance and regression tests for Commit 1C CAM16-UCS unification."""

from __future__ import annotations

import threading

import numpy as np
import pytest

from api.routers.converter.similar_recipes import _predictive_candidates
from api.selection_state import mutate_color_range_toggle
from core.color_science import (
    cam16_ucs_distance,
    srgb_to_cam16_ucs,
)
from core.color_similarity import (
    colors_within_cam16_ucs,
    cam16_ucs_distance_to_reference,
    rank_similar_recipes,
)
from core.material_cache import (
    CACHE_SOLVER_VERSION,
    build_material_solver_cache,
    load_material_solver_cache,
    save_material_solver_cache,
)
from core.material_candidate_cache import (
    HYBRID_CANDIDATE_ALGORITHM_VERSION,
    MaterialCandidateCacheConfig,
    build_material_candidate_runtime,
    load_material_candidate_runtime,
    save_material_candidate_runtime,
)
from core.material_color_solver import (
    DEFAULT_SUGGEST_MIN_SPACING,
    MaterialParams,
    ensure_not_worse_than_smaller_N,
    forward_batch_model,
    linear_to_srgb_uint8,
    rgb_to_lab,
)
from core.material_dynamic_catalog_cache import (
    DYNAMIC_CATALOG_ALGORITHM_VERSION,
    build_dynamic_catalog_cache_key,
    load_or_build_dynamic_candidate_catalog,
)
from core.material_dynamic_solver import (
    DynamicCandidateCatalog,
    build_dynamic_candidate_catalog,
    search_dynamic_catalog_exact,
)
from core.material_inverse_refinement import (
    MaterialInverseRefinementConfig,
    refine_material_matches,
)
from core.predictive_lut import PredictiveModeRuntime


def _beer_mat(name: str, E: tuple[float, float, float], k: tuple[float, float, float]) -> MaterialParams:
    e_arr = np.asarray(E, dtype=np.float64)
    return MaterialParams(
        name=name,
        directory_name=name.lower().replace(" ", "_"),
        E=e_arr,
        k=np.asarray(k, dtype=np.float64),
        C0_white=np.ones(3, dtype=np.float64),
        estimated_rgb=linear_to_srgb_uint8(e_arr.reshape(1, 3))[0],
    )


BEER_PALETTE = [
    _beer_mat("White", (0.95, 0.95, 0.95), (2.5, 2.5, 2.5)),
    _beer_mat("Red", (0.85, 0.08, 0.08), (4.5, 6.0, 6.0)),
    _beer_mat("Yellow", (0.92, 0.85, 0.06), (3.0, 3.0, 5.5)),
    _beer_mat("Blue", (0.06, 0.14, 0.82), (5.5, 4.5, 3.0)),
    _beer_mat("Black", (0.03, 0.03, 0.03), (7.5, 7.5, 7.5)),
]

def test_inverse_refinement_improves_baseline_in_cam16_ucs() -> None:
    # Construct a genuinely reachable 6-layer mixed recipe, then give inverse refinement
    # a poor pure-white baseline whose CAM16-UCS delta_e is large.
    true_recipe = np.array([[1, 2, 3, 1, 2, 0]], dtype=np.int32)
    target_linear = forward_batch_model(
        true_recipe, BEER_PALETTE, 0.08, np.ones(3, dtype=np.float64)
    )
    target_srgb = linear_to_srgb_uint8(target_linear)

    bad_recipe = np.zeros((1, 6), dtype=np.int32)  # all white
    bad_linear = forward_batch_model(
        bad_recipe, BEER_PALETTE, 0.08, np.ones(3, dtype=np.float64)
    )
    bad_srgb = linear_to_srgb_uint8(bad_linear)
    bad_delta = cam16_ucs_distance(
        srgb_to_cam16_ucs(target_srgb), srgb_to_cam16_ucs(bad_srgb)
    )
    assert float(bad_delta[0]) > 10.0

    refined = refine_material_matches(
        target_srgb=target_srgb,
        baseline_matched_srgb=bad_srgb,
        baseline_recipes=bad_recipe,
        baseline_delta_e=bad_delta,
        materials=BEER_PALETTE,
        layer_count=6,
        layer_height_mm=0.08,
        substrate="white",
        config=MaterialInverseRefinementConfig(
            enabled=True,
            max_refine_materials=5,
            max_refine_bottom_prefixes=256,
            max_refine_top_suffixes=256,
            refine_bottom_neighbors=2,
        ),
    )

    assert refined.improved_mask.any()
    assert float(refined.delta_e[0]) < float(bad_delta[0])
    # Returned delta_e must match exact CAM16-UCS distance
    expected_ucs_de = float(
        cam16_ucs_distance(
            srgb_to_cam16_ucs(target_srgb), srgb_to_cam16_ucs(refined.matched_srgb)
        )[0]
    )
    assert float(refined.delta_e[0]) == pytest.approx(expected_ucs_de, abs=1e-9)


def test_cross_n_not_worse_fallback_uses_cam16_ucs() -> None:
    palette = BEER_PALETTE[:3]
    target = np.array([[200, 90, 80]], dtype=np.uint8)
    # Give a deliberately bad 6-layer baseline (all white = index 0)
    bad_recipes = np.zeros((1, 6), dtype=np.int32)
    bad_matched = np.array([[250, 250, 250]], dtype=np.uint8)
    bad_de = cam16_ucs_distance(
        srgb_to_cam16_ucs(target), srgb_to_cam16_ucs(bad_matched)
    )

    matched, recipes, de, stats = ensure_not_worse_than_smaller_N(
        target,
        palette,
        bad_matched,
        bad_recipes,
        bad_de,
        target_layer_count=6,
        layer_height_mm=0.08,
        substrate="white",
    )

    assert stats["applied"] is True
    assert stats["improved_pixels"] == 1
    assert float(de[0]) < float(bad_de[0])
    assert int(recipes[0, 0]) == 0  # padded with white at bottom


def test_legacy_disk_caches_load_zero_rebuild_and_preserve_lab_on_disk(tmp_path) -> None:
    # 1. MaterialSolverCache (Beer-Lambert)
    solver_cache = build_material_solver_cache(
        BEER_PALETTE[:3], layer_count=5, layer_height_mm=0.08, substrate="white"
    )
    saved_solver_path = save_material_solver_cache(solver_cache, cache_root=tmp_path)
    reloaded_solver = load_material_solver_cache(
        BEER_PALETTE[:3], layer_count=5, layer_height_mm=0.08, substrate="white",
        grid_resolution=solver_cache.grid_resolution,
        cache_root=tmp_path,
    )
    assert reloaded_solver is not None
    assert reloaded_solver.metadata["solver_version"] == CACHE_SOLVER_VERSION
    # Verify on-disk achieved_lab stayed standard CIE Lab, NOT CAM16-UCS
    with np.load(saved_solver_path) as data:
        disk_lab = data["achieved_lab"]
        disk_srgb = data["achieved_srgb"]
        # Continuous CIE Lab stays within ~0.5 of uint8-rounded CIE Lab, distinct from CAM16-UCS
        np.testing.assert_allclose(disk_lab, rgb_to_lab(disk_srgb), atol=1.0)
        assert not np.allclose(disk_lab, srgb_to_cam16_ucs(disk_srgb), atol=2.0)
    # Lookup lazily derives CAM16-UCS and returns exact CAM16-UCS distance
    target = np.array([[180, 70, 65]], dtype=np.uint8)
    matched, _rec, de = reloaded_solver.lookup(
        target, BEER_PALETTE[:3], neighbor_coherence=0.0
    )
    expected = cam16_ucs_distance(srgb_to_cam16_ucs(target), srgb_to_cam16_ucs(matched))
    assert float(de[0]) == pytest.approx(float(expected[0]), abs=1e-9)

    # 2. MaterialCandidateRuntime (Beer-Lambert)
    palette = BEER_PALETTE[:3]
    cfg = MaterialCandidateCacheConfig(candidate_budget=64, seed=5)
    rt = build_material_candidate_runtime(
        materials=palette, layer_count=5, layer_height_mm=0.08,
        substrate="white", config=cfg,
    )
    saved_path = save_material_candidate_runtime(rt, cache_root=tmp_path)
    reloaded = load_material_candidate_runtime(
        materials=palette, layer_count=5, layer_height_mm=0.08,
        substrate="white", candidate_budget=64, config=cfg, cache_root=tmp_path,
    )
    assert reloaded is not None
    assert reloaded.metadata["algorithm_version"] == HYBRID_CANDIDATE_ALGORITHM_VERSION
    with np.load(saved_path) as data:
        assert "achieved_lab" in data
        # Standard Lab L* for white/bright entries differs from CAM16-UCS J'
        assert np.all(np.isfinite(data["achieved_lab"]))
    m_rgb, _m_rec, m_de = reloaded.lookup(target, palette, neighbor_coherence=0.0)
    assert m_rgb.shape == (1, 3)
    assert np.isfinite(m_de[0])

    # 3. DynamicCandidateCatalog cache hit without rebuild
    key = build_dynamic_catalog_cache_key(
        BEER_PALETTE[:3],
        backing_material_index=0,
        layer_height_mm=0.08,
        substrate="white",
        min_layer_count=5,
        max_layer_count=6,
        candidate_budget=32,
    )
    assert key.algorithm_version == DYNAMIC_CATALOG_ALGORITHM_VERSION
    build_calls = {"n": 0}

    def _builder():
        build_calls["n"] += 1
        cat = build_dynamic_candidate_catalog(
            np.array([[255, 255, 255], [200, 40, 40]], dtype=np.uint8),
            np.array([[0, 0, 0, 0, 0, 0], [0, 1, 1, 1, 1, 1]], dtype=np.int32),
            np.array([5, 6], dtype=np.int16),
            6,
        )
        return cat, 2

    first = load_or_build_dynamic_candidate_catalog(
        materials=BEER_PALETTE[:3], key=key, builder=_builder, cache_root=tmp_path
    )
    second = load_or_build_dynamic_candidate_catalog(
        materials=BEER_PALETTE[:3], key=key, builder=_builder, cache_root=tmp_path
    )
    assert build_calls["n"] == 1
    assert first.cache_hit is False
    assert second.cache_hit is True
    res = search_dynamic_catalog_exact(
        np.array([[200, 40, 40]], dtype=np.uint8), second.catalog, 5, 6
    )
    assert float(res.fixed_max_cam16_ucs_distance[0]) == pytest.approx(0.0, abs=1e-12)


def test_color_similarity_selection_and_float_predictive_similar_recipes() -> None:
    ref = (180, 80, 90)
    cands = np.array([[180, 80, 90], [186, 82, 92], [20, 200, 40]], dtype=np.uint8)
    dists = cam16_ucs_distance_to_reference(ref, cands)
    expected = cam16_ucs_distance(
        srgb_to_cam16_ucs(np.array([ref], dtype=np.uint8)),
        srgb_to_cam16_ucs(cands),
    )
    np.testing.assert_allclose(dists, expected, atol=1e-12)

    mid_tol = float(expected[1]) + 0.05
    mask = colors_within_cam16_ucs(ref, cands, mid_tol)
    assert mask.tolist() == [True, True, False]

    # Magic-wand selection obeys CAM16-UCS tolerance
    comp_cache = {
        "height": 1,
        "width": 3,
        "label_map": np.array([[1, 2, 3]], dtype=np.int32),
        "components": {
            1: {"color_hex": "#b4505a"},
            2: {"color_hex": "#ba525c"},
            3: {"color_hex": "#14c828"},
        },
    }
    selected = mutate_color_range_toggle(
        comp_cache,
        np.zeros((1, 3), dtype=bool),
        x=None,
        y=None,
        color_hex="#b4505a",
        tolerance=mid_tol,
    )
    assert selected.tolist() == [[True, True, False]]

    # Predictive similar_recipes preserves float pred_ucs without 8-bit RGB loss
    # Create two predictive float Lab candidates that round to the SAME 8-bit RGB,
    # with candidate 1 closer in float CAM16-UCS to target (120, 120, 120).
    target_lab_exact = rgb_to_lab(np.array([[120, 120, 120]], dtype=np.uint8))[0]
    pred_lab = np.array(
        [
            target_lab_exact + np.array([0.18, 0.12, -0.10]),
            target_lab_exact + np.array([0.01, 0.00, 0.00]),
        ],
        dtype=np.float32,
    )
    runtime = PredictiveModeRuntime(
        mode_key="0.08mm_5L",
        layer_height_mm=0.08,
        color_layers=5,
        layer_order="Top2Bottom",
        candidate_recipes=np.array([[1, 1, 1, 1, 1], [2, 2, 2, 2, 2]], dtype=np.int32),
        pred_lab=pred_lab,
        threshold=2.2,
        margin=0.3,
        encoding="float",
    )
    pred = _predictive_candidates({"predictive_runtime": runtime})
    assert pred is not None
    pred_rgb, pred_ucs, pred_recipes, _order = pred
    assert pred_rgb[0].tolist() == pred_rgb[1].tolist()
    ranked = rank_similar_recipes(
        (120, 120, 120),
        np.array([[255, 255, 255]], dtype=np.uint8),
        np.array([[0, 0, 0, 0, 0]], dtype=np.int32),
        limit=2,
        predictive_rgb=pred_rgb,
        predictive_recipes=pred_recipes,
        predictive_ucs=pred_ucs,
    )
    # Closest float predictive candidate (recipe [2,2,2,2,2]) wins over [1,1,1,1,1]
    assert ranked[0].source == "predictive"
    assert ranked[0].recipe == (2, 2, 2, 2, 2)
    expected_float_de = float(
        cam16_ucs_distance(
            srgb_to_cam16_ucs(np.array([[120, 120, 120]], dtype=np.uint8)),
            pred_ucs[1:2],
        )[0]
    )
    assert ranked[0].cam16_ucs_distance == pytest.approx(expected_float_de, abs=1e-9)


def test_single_stage_suggest_colors_offloads_lookup_to_worker_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import api.routers.single_stage as single_stage
    from core.material_color_solver import ColorSuggestion

    assert DEFAULT_SUGGEST_MIN_SPACING == pytest.approx(1.0)

    seen_threads: list[int] = []
    event_loop_thread: list[int] = []

    class _StubCache:
        valid_cell_count = 16

        def lookup_top_k(self, target_rgb, materials, *, top_k, min_spacing):
            seen_threads.append(threading.get_ident())
            return [
                ColorSuggestion(
                    matched_rgb=np.array([128, 96, 72], dtype=np.uint8),
                    recipe=np.array([0, 0, 0, 0, 0], dtype=np.int32),
                    delta_e=1.25,
                )
            ]

    monkeypatch.setattr(
        single_stage,
        "_load_palette_or_raise",
        lambda *a, **k: event_loop_thread.append(threading.get_ident()) or BEER_PALETTE[:2],
    )
    monkeypatch.setattr(
        single_stage,
        "load_material_solver_cache",
        lambda *a, **k: _StubCache(),
    )

    app = FastAPI()
    app.include_router(single_stage.router)
    app.dependency_overrides[single_stage.get_session_store] = lambda: object()
    client = TestClient(app)
    resp = client.post(
        "/api/extractor/material-solver-cache/suggest-colors",
        data={
            "material_directory_names": json.dumps(["white", "red"]),
            "layer_count": 5,
            "layer_height_mm": 0.08,
            "substrate": "white",
            "target_hex": "#806048",
        },
    )
    assert resp.status_code == 200, resp.text
    assert len(seen_threads) == 1
    assert len(event_loop_thread) == 1
    assert seen_threads[0] != event_loop_thread[0]


def test_exact_six_layers_has_no_spurious_smaller_n_improvements() -> None:
    runtime = build_material_candidate_runtime(
        materials=BEER_PALETTE, layer_count=6, layer_height_mm=0.08, substrate="white",
        config=MaterialCandidateCacheConfig(candidate_budget=5**6, enable_inverse_refinement=False),
    )
    assert runtime.exact_recipe_space
    targets = np.random.default_rng(213).integers(0, 256, size=(128, 3), dtype=np.uint8)
    baseline = runtime.lookup(targets, BEER_PALETTE, neighbor_coherence=0.0)
    np.testing.assert_allclose(
        baseline[2], cam16_ucs_distance(srgb_to_cam16_ucs(targets), srgb_to_cam16_ucs(baseline[0])),
        rtol=0, atol=1e-10,
    )
    matched, recipes, delta, stats = ensure_not_worse_than_smaller_N(
        targets, BEER_PALETTE, *baseline, target_layer_count=6, white_material_index=0,
    )
    assert stats["applied"] and stats["improved_pixels"] == 0
    for actual, expected in zip((matched, recipes, delta), baseline):
        np.testing.assert_array_equal(actual, expected)


def test_all_air_measured_row_does_not_suppress_real_prediction() -> None:
    rgb = np.array([[50, 90, 120]], dtype=np.uint8)
    result = rank_similar_recipes(
        tuple(rgb[0]), rgb, np.full((1, 5), -1), limit=1,
        predictive_rgb=rgb, predictive_recipes=np.array([[0, 1, 0, 1, 0]]),
    )
    assert [(item.source, item.recipe) for item in result] == [("predictive", (0, 1, 0, 1, 0))]


def test_shared_ucs_caches_publish_one_complete_snapshot_across_eight_threads() -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    palette = BEER_PALETTE[:3]
    runtime = build_material_candidate_runtime(
        materials=palette, layer_count=5, layer_height_mm=0.08, substrate="white",
        config=MaterialCandidateCacheConfig(candidate_budget=243, enable_inverse_refinement=False),
    )
    solver = build_material_solver_cache(palette, layer_count=5, layer_height_mm=0.08, substrate="white")
    predictive = PredictiveModeRuntime(
        mode_key="test", layer_height_mm=0.08, color_layers=5, layer_order="Top2Bottom",
        candidate_recipes=runtime.candidate_recipes, pred_lab=runtime.achieved_lab,
        threshold=3.05, margin=0.427, encoding="float",
    )
    size = len(runtime.achieved_lab)
    dynamic = DynamicCandidateCatalog(
        score_srgb=runtime.achieved_srgb, score_lab=runtime.achieved_lab,
        print_recipes=runtime.candidate_recipes, minimum_actual_layer_counts=np.full(size, 5),
        max_layer_reachable=np.ones(size, dtype=bool), source_indices=np.arange(size),
    )
    targets = np.array([[250, 215, 225], [50, 45, 48], [191, 191, 191]], dtype=np.uint8)
    barrier = Barrier(8)

    def query(_: int) -> tuple:
        barrier.wait(timeout=30)
        first = runtime.lookup(targets, palette, hue_weight=0.5)
        second = solver.lookup(targets, palette, hue_weight=0.5)
        return (
            predictive.pred_ucs, dynamic.score_ucs, runtime._ensure_ucs_tree(),
            runtime._ensure_hue_pool(), solver._ensure_ucs_tree(), solver._ensure_hue_ucs_bundle(),
            tuple(x.tobytes() for x in (*first, *second)),
        )

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(query, range(32)))
    for result in results:
        assert all(x is y for x, y in zip(result[:-1], results[0][:-1]))
        assert result[-1] == results[0][-1]
