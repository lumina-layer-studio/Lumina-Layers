import numpy as np
import pytest
import json
import os
from pathlib import Path
import cv2

from core.colorchecker.color_metrics import delta_e_2000, linear_srgb_to_lab
from core.material_color_solver import MaterialParams
from core.material_pool_selector import (
    MaterialPhysical, MaterialRecord, PoolRequest, PlanarStackAdapter,
    LayerSwapReliefAdapter, VolumetricDualWallAdapter, PoolValidationError,
    SearchBudget, TargetEvidence, load_measured_material_library,
    recommend_missing_spools, select_material_pool, validate_pool_request,
)
import core.material_pool_selector as selector_core


def material(name, rgb, k=2.0, family="PLA", brand="A"):
    return MaterialRecord(
        name,
        MaterialParams(name, name, np.asarray(rgb, float), np.full(3, k), np.ones(3), np.asarray(rgb, dtype=np.uint8), family),
        brand=brand, color_group="warm" if rgb[0] > rgb[2] else "cool",
        physical=MaterialPhysical(family, family, family),
    )


def pool(n=6):
    colors = [(1, .1, .1), (.1, 1, .1), (.1, .1, 1), (.8, .8, .8), (.2, .2, .2), (.8, .2, .1)]
    return [material(str(i), colors[i % len(colors)], 1 + i / 5) for i in range(n)]


def test_k_is_independent_from_layer_count_and_reports_budget():
    result = select_material_pool(np.array([[220, 80, 50], [40, 90, 220]], dtype=np.uint8), pool(), 4, layer_count=10, budget=SearchBudget(max_ms=0))
    assert result.recommendations and result.evaluated_candidates >= 1
    assert result.budget_hit is True


def test_filter_lock_exclude_and_compatibility_are_hard():
    records = pool()
    eligible, _ = validate_pool_request(records, PoolRequest(2, locked=("0",), excluded=("1",), brands=frozenset({"A"})))
    assert {m.id for m in eligible} == {"0", "2", "3", "4", "5"}
    mixed = [material("pla", (1, .1, .1), family="PLA"), material("petg", (.1, 1, .1), family="PETG")]
    eligible, group = validate_pool_request(mixed, PoolRequest(1))
    assert {m.id for m in eligible} == {"pla", "petg"} and group is None
    with pytest.raises(PoolValidationError, match="incompatible") as error:
        validate_pool_request(mixed, PoolRequest(2, locked=("pla", "petg")))
    assert error.value.code == "incompatible_materials"


def test_same_preview_color_different_k_is_physical_input():
    a = material("slow", (.8, .2, .1), k=.5)
    b = material("fast", (.8, .2, .1), k=8.0)
    assert not np.array_equal(a.params.k, b.params.k)
    result = select_material_pool(np.array([[150, 70, 40]], dtype=np.uint8), [a, b, material("white", (.9, .9, .9))], 2)
    assert result.recommendations[0].materials in (("fast", "slow"), ("slow", "white"), ("fast", "white"))


def test_dynamic_frontier_supports_five_and_ten_layers():
    adapter = PlanarStackAdapter(5)
    assert adapter.layer_count == 5
    assert PlanarStackAdapter(10).layer_count == 10


def test_quantize_keeps_global_mass_and_rare_saturated_pixel():
    from core.material_pool_selector import _quantize
    image = np.zeros((20, 20, 3), dtype=np.uint8)
    image[:, :10] = (220, 220, 220)
    image[:, 10:] = (30, 30, 30)
    image[0, 0] = (255, 0, 0)
    q = _quantize(image, "rgb", None)
    assert q.source_color_count == 400
    assert len(q.lab) <= 64 and len(q.lab) >= 3
    assert np.max(q.rgb[:, 0]) > 200 and np.min(q.rgb[:, 0]) < 80


def test_eleven_choose_four_is_exhaustive_and_k_is_not_layer_count():
    result = select_material_pool(np.array([[220, 80, 50]], dtype=np.uint8), pool(11), 4, layer_count=5)
    assert result.search_method == "exhaustive"
    assert result.total_combinations == 330
    assert result.evaluated_candidates == 330


def test_mixed_public_library_recommendations_are_single_group():
    records = [material("pla" + str(i), ((i + 1) / 8, .2, .1), family="PLA") for i in range(5)] + [material("petg" + str(i), (.1, (i + 1) / 8, .2), family="PETG") for i in range(5)]
    result = select_material_pool(np.array([[160, 70, 50]], dtype=np.uint8), records, 4, top_n=3)
    assert result.recommendations
    assert all(len({"PLA" if name.startswith("pla") else "PETG" for name in rec.materials}) == 1 for rec in result.recommendations)


def test_candidate_cap_and_budget_are_explicit_for_large_pool():
    result = select_material_pool(np.array([[220, 80, 50], [40, 90, 220]], dtype=np.uint8), pool(80), 8, layer_count=10, budget=SearchBudget(candidate_cap=64, max_ms=0))
    assert result.evaluated_candidates <= 16
    assert result.budget_hit is True


def test_three_modes_use_distinct_optical_physics_and_reconstructions():
    target = np.array([[220, 80, 50], [40, 90, 220], [200, 200, 30], [30, 200, 180]], dtype=np.uint8)
    records = pool(7) + [material("base", (.02, .02, .02), k=12)]
    results = {
        mode: select_material_pool(target, records, 6, mode=mode, layer_count=5, compute_contributions=False)
        for mode in ("planar_multicolor", "layer_swap_relief", "volumetric_dual_wall")
    }
    scores = [results[mode].recommendations[0].metrics.mean_delta_e00 for mode in results]
    assert len({round(value, 6) for value in scores}) == 3
    plans = [results[mode].plans[0] for mode in results]
    assert plans[0]["adapter"] == "planar_stack"
    assert plans[1]["adapter"] == "layer_swap_relief"
    assert set(plans[1]["ordered_bottom_to_top"]) == set(plans[1]["materials"])
    assert plans[2]["adapter"] == "volumetric_dual_wall"
    assert plans[2]["outer_wall_mm"] == pytest.approx(0.42)
    assert plans[2]["inner_wall_mm"] >= 0.42


@pytest.fixture(scope="module")
def measured_library():
    if not (root := os.getenv("LUMINA_MEASURED_LIBRARY")):
        pytest.skip("Set LUMINA_MEASURED_LIBRARY to run measured profile tests")
    return load_measured_material_library(Path(root))


def test_measured_library_loader_accepts_all_174_profiles(measured_library):
    records = measured_library
    assert len(records) == 174
    assert all(np.isfinite(record.params.E).all() and np.isfinite(record.params.k).all() for record in records)
    assert len({record.id for record in records}) == len(records)


def test_missing_spool_recommendation_and_leave_one_out_are_real_scores():
    records = pool(8)
    target = np.array([[220, 80, 50], [40, 90, 220]], dtype=np.uint8)
    plan = recommend_missing_spools(target, (records[0].id, records[1].id), records, max_additional=2)
    assert len(plan.recommendations) == 2
    assert plan.recommendations[0].added_materials[0] not in plan.baseline_materials
    assert plan.recommendations[0].resulting_mean_delta_e00 <= plan.baseline.mean_delta_e00


def test_k_monotonicity_for_each_physics_adapter():
    records = pool(12)
    target = np.array([[220, 80, 50], [40, 90, 220], [200, 200, 30]], dtype=np.uint8)
    for mode in ("planar_multicolor", "layer_swap_relief", "volumetric_dual_wall"):
        scores = []
        materials = records
        if mode == "layer_swap_relief":
            materials = [*records[:-1], material("base", (.02, .02, .02), k=12)]
        for k in (4, 6, 8, 12):
            result = select_material_pool(target, materials, k, mode=mode, compute_contributions=False)
            scores.append(result.recommendations[0].metrics.mean_delta_e00)
        assert scores == sorted(scores, reverse=True), (mode, scores)


def test_planar_l10_preserves_l5_frontier_on_production_images(measured_library):
    if not (root := os.getenv("LUMINA_GOLDEN_IMAGES")):
        pytest.skip("Set LUMINA_GOLDEN_IMAGES to run image comparisons")
    records = measured_library
    names = ("photo_real_portrait_A.jpg", "photo_real_scene_B.jpg", "lut_stress_hd.png")
    image_paths = [Path(root) / name for name in names]
    for image_path in image_paths:
        assert image_path.is_file(), image_path
        image = cv2.cvtColor(cv2.resize(cv2.imread(str(image_path)), (64, 48), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
        scores = []
        for layers in (5, 10):
            result = select_material_pool(
                image, records, 8, mode="planar_multicolor", layer_count=layers,
                families=("PLA",),
                compute_contributions=False,
                budget=SearchBudget(candidate_cap=48, beam_width=8, finalist_count=4, max_ms=1800),
            )
            scores.append(result.recommendations[0].metrics.mean_delta_e00)
        assert scores[1] <= scores[0] + 0.3, (image_path.name, scores)


def test_measured_loader_uses_bulk_reflectance_for_rgb_and_parses_petg_family(tmp_path):
    def write_profile(folder, name, E):
        folder.mkdir(parents=True)
        (folder / "stage_A_parameters.json").write_text(json.dumps({
            "parameters": {"channels": [{"E": E, "k": [2, 2, 2], "color_name": name}]},
            "fitted_substrates": {"white": {"C0": [1, 1, 1]}, "black": {"C0": [0, 0, 0]}},
        }))

    write_profile(tmp_path / "白PETG", "白PETG", [0.8, 0.8, 0.8])
    write_profile(tmp_path / "必应PETGHF黄色", "必应PETGHF黄色", [0.8, 0.7, 0.05])
    write_profile(tmp_path / "红PLA", "红PLA", [0.2, 0.02, 0.02])
    records = load_measured_material_library(tmp_path)
    by_name = {record.params.name: record for record in records}
    assert tuple(by_name["红PLA"].params.estimated_rgb) != (255, 255, 255)
    assert by_name["红PLA"].params.estimated_rgb[1] < 50
    assert by_name["白PETG"].physical.family == "PETG"
    assert by_name["必应PETGHF黄色"].physical.family == "PETG"


def test_unspecified_families_never_mix_pla_and_petg_without_opt_in():
    records = [material("pla0", (0.8, .1, .1), family="PLA"), material("pla1", (.7, .1, .1), family="PLA"),
               material("petg0", (.1, .8, .1), family="PETG"), material("petg1", (.1, .7, .1), family="PETG")]
    by_id = {record.id: record for record in records}
    result = select_material_pool(np.array([[180, 60, 40]], dtype=np.uint8), records, 2, compute_contributions=False)
    assert result.recommendations
    assert all(len({by_id[id].physical.family for id in rec.materials}) == 1 for rec in result.recommendations)
    explicit = select_material_pool(np.array([[180, 60, 40]], dtype=np.uint8), records, 2, families=("PLA",), compute_contributions=False)
    assert all(not any(id.startswith("petg") for id in rec.materials) for rec in explicit.recommendations)


def test_optical_diversity_avoids_near_duplicate_spools_when_unserved_hue_exists():
    records = [
        material("mag_a", (0.72, 0.10, 0.34), k=12.0),
        material("mag_b", (0.73, 0.10, 0.35), k=12.5),
        material("mag_c", (0.71, 0.11, 0.33), k=11.5),
        material("blue_a", (0.05, 0.10, 0.45), k=15.0),
        material("blue_b", (0.05, 0.11, 0.46), k=14.5),
        material("blue_c", (0.06, 0.10, 0.44), k=15.5),
        material("green", (0.08, 0.62, 0.14), k=8.0),
        material("yellow", (0.85, 0.78, 0.08), k=6.0),
        material("white", (0.92, 0.92, 0.92), k=2.5),
        material("black", (0.02, 0.02, 0.02), k=30.0),
    ] + [material(f"filler_{i}", (0.3 + 0.03 * i, 0.3, 0.3), k=5.0) for i in range(14)]
    # Dominant magenta & blue, plus unserved green & yellow accents
    target = np.vstack([
        np.tile([215, 70, 145], (40, 1)),
        np.tile([45, 75, 170], (40, 1)),
        np.tile([50, 195, 75], (8, 1)),
        np.tile([235, 215, 45], (8, 1)),
    ]).astype(np.uint8)
    result = select_material_pool(target, records, 4, compute_contributions=False)
    chosen = set(result.recommendations[0].materials)
    assert len(chosen & {"mag_a", "mag_b", "mag_c"}) == 1
    assert len(chosen & {"blue_a", "blue_b", "blue_c"}) == 1
    assert "green" in chosen and "yellow" in chosen


def test_optical_diversity_allows_tonal_steps_on_monochromatic_targets():
    records = [
        material("white_opaque", (0.92, 0.92, 0.92), k=4.0),
        material("white_glaze", (0.92, 0.92, 0.92), k=0.6),
        material("gray_light", (0.65, 0.65, 0.65), k=6.0),
        material("gray_mid", (0.45, 0.45, 0.45), k=8.0),
        material("black", (0.02, 0.02, 0.02), k=30.0),
    ] + [material(f"hue_{i}", ((i % 5) * 0.2, 0.1, 0.8 - (i % 4) * 0.2), k=4.0) for i in range(18)]
    target = np.array([[235, 235, 235], [190, 190, 190], [140, 140, 140], [30, 30, 30]], dtype=np.uint8)
    result = select_material_pool(target, records, 4, compute_contributions=False)
    assert result.recommendations[0].metrics.mean_delta_e00 < 4.5


def test_tail_accent_covered_in_large_neutral_pool():
    records = [
        material("white", (0.92, 0.92, 0.92), k=3.0),
        material("gray_a", (0.60, 0.60, 0.60), k=8.0),
        material("gray_b", (0.40, 0.40, 0.40), k=10.0),
        material("black", (0.03, 0.03, 0.03), k=30.0),
        material("orange", (0.90, 0.35, 0.04), k=10.0),
    ] + [material(f"extra_{i}", (0.1 + 0.04 * (i % 10), 0.12, 0.5), k=6.0) for i in range(20)]
    # 98% neutral gray, 2% vivid orange accent
    target = np.vstack([
        np.tile([202, 202, 202], (49, 1)),
        np.tile([168, 168, 168], (49, 1)),
        np.tile([240, 125, 25], (2, 1)),
    ]).astype(np.uint8)
    result = select_material_pool(target, records, 5, compute_contributions=False)
    assert "orange" in result.recommendations[0].materials
    assert result.recommendations[0].metrics.p95_delta_e00 < 4.0


def test_select_material_pool_is_stateless_and_deterministic():
    records = pool(12) + [material(f"extra_{i}", (0.1 + 0.05 * i, 0.2, 0.6), k=3.0) for i in range(12)]
    target = np.array([[220, 80, 50], [40, 90, 220], [200, 200, 30], [235, 235, 235]], dtype=np.uint8)
    cold = select_material_pool(target, records, 8, mode="planar_multicolor", compute_contributions=False)
    for k in (4, 6):
        select_material_pool(target, records, k, mode="planar_multicolor", compute_contributions=False)
    warm = select_material_pool(target, records, 8, mode="planar_multicolor", compute_contributions=False)
    assert cold.recommendations[0] == warm.recommendations[0]
    assert cold.plans[0] == warm.plans[0]


def test_all_modes_forbid_out_of_pool_phantom_white_black_substrates():
    dark_records = [
        material("dark_a", (0.04, 0.04, 0.04), k=20.0),
        material("dark_b", (0.10, 0.02, 0.02), k=15.0),
        material("dark_c", (0.02, 0.08, 0.02), k=15.0),
        material("dark_d", (0.02, 0.02, 0.12), k=15.0),
    ]
    white_target = np.array([[255, 255, 255]], dtype=np.uint8)
    for mode in ("planar_multicolor", "layer_swap_relief", "volumetric_dual_wall"):
        adapter = selector_core.adapter_for_mode(mode, layer_count=5)
        evidence = TargetEvidence(selector_core.rgb_to_lab(white_target), np.array([1.0]))
        prepared = adapter.prepare(dark_records, evidence, SearchBudget())
        recon_lab = adapter.reconstruct(prepared, tuple(r.id for r in dark_records))
        assert float(recon_lab[0, 0]) < 45.0, (mode, recon_lab)
        plan = adapter.finalize(prepared, tuple(r.id for r in dark_records))
        if mode == "planar_multicolor":
            assert plan["backing_material"] in {r.id for r in dark_records}
        elif mode == "volumetric_dual_wall":
            assert plan["core_material"] in {r.id for r in dark_records}


def test_relief_base_survives_filtering_locks_and_budget():
    thin = [material(str(i), (.1 + i / 100., .02, .02)) for i in range(75)]
    base = material("base", (.02, .02, .02), k=5)
    target = np.array([[255, 0, 0], [0, 255, 0]])
    with pytest.raises(PoolValidationError) as exc:
        select_material_pool(target, [*thin[:3], base], 2, mode="layer_swap_relief")
    assert exc.value.code == "no_opaque_base"

    relief = LayerSwapReliefAdapter(base_mm=.8, layer_multipliers=(.75, 1.5))
    for n, ms in ((3, 500), (75, 0), (75, 500)):
        result = select_material_pool(target, [*thin[:n], base], 3, adapter=relief,
                                      locked_materials=["0"], budget=SearchBudget(max_ms=ms))
        for plan in result.plans:
            assert plan["base_material"] == plan["ordered_bottom_to_top"][0] == "base"
            assert plan["base_mm"] == .8
            assert plan["opaque_base_transmittance"] == pytest.approx(np.max(np.exp(-base.params.k * .8)))
            assert plan["opaque_base_transmittance"] <= .02
            assert "0" in plan["materials"]
    with pytest.raises(PoolValidationError) as exc:
        select_material_pool(target, [*thin, base], 1, adapter=relief, locked_materials=["0"])
    assert exc.value.code == "no_opaque_base"
    relaxed = LayerSwapReliefAdapter(require_opaque_base=False)
    assert select_material_pool(target, thin[:2], 2, adapter=relaxed).plans[0]["opaque_base_transmittance"] > .02
    with pytest.raises(ValueError, match="base_mm"):
        LayerSwapReliefAdapter(base_mm=0)


def test_relief_schedule_and_compatible_base_group():
    base = material("opaque", (.05, .05, .05), k=10, family="PETG")
    red = material("red", (.9, .05, .05), family="PETG")
    relief = LayerSwapReliefAdapter(layer_multipliers=(.75, 1.25))
    records = [*pool(3), base, red]
    result = select_material_pool(np.array([[200, 20, 20]]), records, 2, adapter=relief)
    assert result.plans[0]["ordered_bottom_to_top"] == ("opaque", "red")
    p = relief.prepare(records, TargetEvidence(np.array([[50, 0, 0]]), np.ones(1)), SearchBudget())
    stops = relief._relief_outputs(p, ("opaque", "red"))
    assert stops.shape == (3, 3)
    np.testing.assert_allclose(stops[1], red.params.E + (stops[0] - red.params.E) * np.exp(-red.params.k * .08 * .75))


def test_regions_and_pins_survive_quantization_with_exact_mass():
    rows = np.arange(200, dtype=float)[:, None] * np.array([.45, .2, -.3])
    pins = np.array([[40.125, 2.3, -10.4], [40.125, 2.3, -10.4], [90., 10., 20.]])
    q = selector_core._quantize(np.vstack([rows, rows]), "lab", np.repeat([3, 1], len(rows)),
                                ["sidewall"] * 200 + ["top"] * 200, pins, .2)
    np.testing.assert_array_equal(q.lab[-3:], pins)
    assert q.regions[-3:] == ("pin",) * 3
    rgb = np.arange(256, dtype=np.uint8)
    rgb = np.stack([rgb, 255 - rgb, rgb // 2], axis=1)
    q_rgb = selector_core._quantize(rgb, "rgb", None, color_pins=rgb)
    np.testing.assert_array_equal(q_rgb.rgb[-len(rgb):], rgb)
    for tag, mass in (("sidewall", .6), ("top", .2), ("pin", .2)):
        assert q.weights[np.asarray(q.regions) == tag].sum() == pytest.approx(mass)
    with pytest.raises(ValueError, match="regions"):
        select_material_pool(rows, pool(), 2, color_space="lab", regions=["sidewall"])


def test_dual_wall_shares_core_but_matches_top_vertically_and_pin_radially():
    white = material("white", (.95, .95, .95), k=1.4)
    red = material("red", (.55, .015, .025), k=4)
    records = [white, red]
    ids = ("white", "red")
    # Both recipes start on the same solid red core.
    def glaze(thickness):
        return linear_srgb_to_lab(white.params.E + (red.params.E - white.params.E) * np.exp(-white.params.k * thickness))
    side, top = glaze(.42), glaze(.08)
    rows = np.stack((side, top, side))
    adapter = VolumetricDualWallAdapter()
    evidence = TargetEvidence(rows, np.ones(3), ("sidewall", "top", "pin"))
    p = adapter.prepare(records, evidence, SearchBudget())
    np.testing.assert_allclose(adapter.reconstruct(p, ids), rows, atol=1e-10)
    result = select_material_pool(rows[:2], records, 2, mode="volumetric", color_space="lab",
                                  regions=["sidewall", "top"], color_pins=[side])
    plan = result.plans[0]
    assert plan["core_material"] == "red" and plan["has_top_region"]
    assert plan["porcelain_coverage"] == pytest.approx(1.)
    assert plan["pin_mean_de00"] == pytest.approx(0., abs=1e-10)
    radial = select_material_pool(rows[:2], records, 2, mode="volumetric", color_space="lab")
    assert not radial.plans[0]["has_top_region"]
    assert radial.recommendations[0].metrics.mean_delta_e00 > .1
    top_only = select_material_pool(top[None], records, 2, mode="volumetric", color_space="lab", regions=["top"])
    assert top_only.plans[0]["outer_wall"] is None and top_only.plans[0]["porcelain_coverage"] == 0.


def test_pin_weight_steers_selection_and_purchase():
    records = [material("red", (1, 0, 0), k=50), material("blue", (0, 0, 1), k=50),
               material("black", (0, 0, 0), k=50)]
    target = np.array([[255, 0, 0]])
    kwargs = dict(regions=["sidewall"], color_pins=[(0, 0, 255)], pin_weight=.9, adapter=VolumetricDualWallAdapter())
    assert select_material_pool(target, records, 1, **kwargs).plans[0]["materials"] == ("blue",)
    plan = recommend_missing_spools(target, ["black"], records, max_additional=1, **kwargs)
    assert plan.recommendations[0].added_materials == ("blue",)


@pytest.mark.parametrize("layers", [5, 7, 10])
def test_external_backing_and_coating_applied_once_outside_color_slots(layers):
    ink = material("ink", (.2, .1, .05), k=2.)
    coating = material("coat", (.98, .98, .98), k=.6)
    backing = material("model", (.6, .7, .8))
    stack = ink.params.E + (backing.params.E - ink.params.E) * np.exp(-ink.params.k * .08 * layers)
    expected = linear_srgb_to_lab(coating.params.E + (stack - coating.params.E) * np.exp(-coating.params.k * .12))
    for options, name in ((dict(fixed_backing_material=backing), "model"),
                          (dict(fixed_backing_linear_rgb=tuple(backing.params.E)), None)):
        result = select_material_pool(expected[None], [ink], 1, layer_count=layers, color_space="lab",
                                      coating_material=coating.params, coating_thickness_mm=.12, **options)
        assert result.recommendations[0].metrics.mean_delta_e00 == pytest.approx(0., abs=1e-9)
        assert result.plans[0]["materials"] == ("ink",)
        assert result.plans[0]["backing_source"] == "fixed_external"
        assert result.plans[0]["backing_material"] == name
    bare = select_material_pool(expected[None], [ink], 1, color_space="lab")
    assert bare.plans[0]["backing_source"] == "pool_spool"
    assert bare.recommendations[0].metrics.mean_delta_e00 > 1


@pytest.mark.parametrize("k", [16, 17])
def test_hifi_coating_only_uses_a_color_slot_if_required(k):
    coat = material("clear", (1., 1., 1.), k=.5)
    records = [coat, *pool(k)]
    kwargs = dict(layer_count=7, coating_material=coat, compute_contributions=False, budget=SearchBudget(max_ms=0))
    for locked in ([], [coat.id]):
        result = select_material_pool(np.array([[255, 255, 255]]), records, k, locked_materials=locked, **kwargs)
        assert len(result.plans[0]["materials"]) == k
        assert (coat.id in result.plans[0]["materials"]) == bool(locked)


def test_seven_layers_preserve_five_layer_recipes_on_pool_backing():
    records = pool(8)
    target = TargetEvidence(np.array([[58., 18., 3.], [49., -44., 19.]]), np.ones(2))
    ids = tuple(m.id for m in records)
    errors = []
    for count in (5, 7):
        adapter = PlanarStackAdapter(count)
        p = adapter.prepare(records, target, SearchBudget())
        errors.append(adapter._solve_planar_for_backing(p, ids, ids[0])[1])
    assert np.all(errors[1] <= errors[0])


def test_fixed_backing_rejects_conflicting_or_invalid_channels():
    with pytest.raises(ValueError, match="only one"):
        PlanarStackAdapter(fixed_backing_material=pool()[0], fixed_backing_linear_rgb=(0, 0, 0))
    for invalid in ((1, 2), (0, -1, 0), (np.inf, 0, 1), (0, np.nan, 1)):
        with pytest.raises(ValueError, match="finite nonnegative"):
            PlanarStackAdapter(fixed_backing_linear_rgb=invalid)


@pytest.mark.parametrize("mode", ["planar", "layer_swap", "volumetric"])
def test_custom_perceptual_distance_changes_ranking(mode):
    target = np.array([[50., 0., 0.]])
    records = [material("gray", (.24, .24, .24), k=60), material("color", (.84, .01, .01), k=60)]
    default = select_material_pool(target, records, 1, color_space="lab", mode=mode)
    assert default.plans[0]["materials"] == ("gray",)
    calls = []
    def lightness(a, b):
        calls.append(a.shape)
        return abs(a[..., 0] - b[..., 0])
    custom = select_material_pool(target, records, 1, color_space="lab", mode=mode, distance_fn=lightness)
    assert calls and custom.plans[0]["materials"] == ("color",)
    assert select_material_pool(target, records, 1, color_space="lab", mode=mode, distance_fn=delta_e_2000).recommendations == default.recommendations


def test_purchase_metric_override_is_local_to_call():
    adapter = VolumetricDualWallAdapter()
    target = np.array([[20, 120, 200]])
    def zero(a, b):
        return np.zeros(np.broadcast_shapes(a.shape, b.shape)[:-1])
    result = recommend_missing_spools(target, ["0"], pool(3), adapter=adapter, distance_fn=zero)
    assert result.baseline.mean_delta_e00 == result.recommendations[0].resulting_mean_delta_e00 == 0
    assert adapter.distance_fn is delta_e_2000
    with pytest.raises(ValueError, match="distance_fn"):
        select_material_pool(target, pool(3), 1, distance_fn=lambda a, b: -1.)


def test_catalog_size_and_request_mapping():
    from api.schemas.material_pool import MaterialPoolRequest
    records = pool(800)
    names = [m.id for m in records]
    request = MaterialPoolRequest(material_directory_names=names, target_count=4, allow_mixed_families=True)
    assert request.pool_request.allow_mixed_families
    assert not MaterialPoolRequest(material_directory_names=names, target_count=4).pool_request.allow_mixed_families
    assert len(validate_pool_request(records, PoolRequest(4))[0]) == 800
    result = select_material_pool(np.array([[100, 80, 200]]), records, 4, budget=SearchBudget(max_ms=0))
    assert len(result.plans[0]["materials"]) == 4
    mixed = [records[0], material("other", (.1, .2, .3), family="PETG")]
    assert len(validate_pool_request(mixed, PoolRequest(2, locked=("0", "other"), allow_mixed_families=True))[0]) == 2


def test_fluorescence_preserved_and_six_stream_sibling_ignored(tmp_path):
    E = [1.35, .25, .95]
    folder = tmp_path / "PLA"
    folder.mkdir()
    (folder / "stage_A_parameters.json").write_text(json.dumps({
        "parameters": {"channels": [{"E": E, "k": [60, 60, 60]}]},
        "fitted_substrates": {"white": {"C0": [1, 1, 1]}, "black": {"C0": [0, 0, 0]}},
    }))
    (folder / "stage_A_parameters_six_stream.json").write_text("unrelated")
    (folder / "material.json").write_text(json.dumps({"material_type": "PETGHF"}))
    record, = load_measured_material_library(tmp_path)
    assert record.physical.family == "PETG"
    assert selector_core._infer_material_family({"material_type": "PLACF"}, "PETG", folder) == "PLA"
    np.testing.assert_array_equal(record.params.E, E)
    assert record.params.estimated_rgb[0] == 255
    assert linear_srgb_to_lab([1.35] * 3)[0] > 100
    target = TargetEvidence(np.array([[50., 0., 0.]]), np.ones(1))
    for adapter in (PlanarStackAdapter(), LayerSwapReliefAdapter(), VolumetricDualWallAdapter()):
        p = adapter.prepare([record], target, SearchBudget())
        np.testing.assert_allclose(adapter.reconstruct(p, (record.id,))[0], linear_srgb_to_lab(E), atol=1e-8)
        assert p["sig_lab"][0, 2, 0] > linear_srgb_to_lab(np.clip(E, 0, 1))[0]


def test_measured_hue_and_tonal_filters(measured_library):
    records = measured_library
    assert records and all(m.hue_bucket for m in records)
    def ids(label):
        return {m.id for m in validate_pool_request(records, PoolRequest(1, hue_buckets={label}))[0]}
    neutral = ids("neutral")
    assert neutral == ids("grayscale") == ids("warm") & ids("cool")
    assert ids("red") < ids("warm")
    assert ids("warm") | ids("cool") == {m.id for m in records}
    red = ids("red")
    assert all(m.hue_bucket == "red" for m in records if m.id in red)


def test_relief_wash_reuses_the_base_without_a_second_slot():
    records = [material("base", (.01, .01, .01), 9), material("glaze", (.9, .1, .1), 2)]
    adapter = LayerSwapReliefAdapter()
    ids = ("base", "glaze")
    expected = ids + ids
    p = adapter.prepare(records, TargetEvidence([[50, 0, 0]], [1]), SearchBudget())
    labs = linear_srgb_to_lab(adapter._relief_outputs(p, expected))
    p = adapter.prepare(records, TargetEvidence(labs, np.ones(len(labs))), SearchBudget())
    plan = adapter.finalize(p, ids)
    assert plan["wash_order"] == expected
    assert plan["materials"] == plan["ordered_bottom_to_top"] == ids
    assert adapter.score(p, ids).mean_de00 == pytest.approx(0., abs=1e-8)


@pytest.mark.parametrize("pair", [
    ((.01, .01, .01), (.055, .055, .055)),
    ((.45, .015, .03), (.58, .022, .03)),
])
def test_relief_prefers_an_unserved_hue_to_a_duplicate_wash_but_honours_locks(pair):
    records = [material("one", pair[0], 15), material("two", pair[1], 15),
               material("other", (.02, .55, .2), 9)]
    rgb = np.array([[35, 35, 35], [192, 50, 60], [40, 205, 115]])
    for locked, expected in [(("one",), "other"), (("one", "two"), "two")]:
        result = select_material_pool(rgb, records, 2, locked_materials=locked, mode="layer_swap_relief")
        assert set(result.plans[0]["materials"]) == {"one", expected}


def test_relief_preserves_a_small_highlight_without_forcing_white_on_a_dark_target():
    records = [material("base", (.01, .01, .01), 18), material("ink", (.4, .04, .015), 8),
               material("bright", (1., .99, .98), 7)]
    target = np.array([[32, 32, 32], [165, 58, 35], [246, 244, 243]])
    for weight, expected in [([48, 50, 2], "bright"), ([50, 50, 0], "ink")]:
        result = select_material_pool(target, records, 2, locked_materials=["base"],
                                      pixel_weights=weight, mode="layer_swap_relief")
        assert set(result.plans[0]["materials"]) == {"base", expected}
