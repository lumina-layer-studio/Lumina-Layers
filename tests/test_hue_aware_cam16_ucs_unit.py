"""Regression and performance tests for CAM16-UCS hue protection & dark chroma gate."""

from __future__ import annotations

import time
import tracemalloc
from unittest.mock import patch

import numpy as np
import pytest

from api.dynamic_material_settings import normalize_dynamic_material_settings
from api.schemas.converter import ConvertGenerateRequest, ConvertPreviewRequest
from core.color_matching_hue_aware import (
    DARK_FORCE_J,
    DARK_SUBSET_MAX_J,
    DARK_SUBSET_MAX_M,
    HueAwareColorMatcher,
    build_compact_hue_pool,
    build_dark_achromatic_subset,
    circular_hue_diff,
    match_ucs_hue_aware,
)
from core.color_science import cam16_ucs_to_lch, srgb_to_cam16_ucs
from core.material_cache import MaterialSolverCache, canonical_palette_order, describe_palette
from core.material_candidate_cache import MaterialCandidateRuntime
from core.material_color_solver import MaterialParams, rgb_to_lab, srgb_to_linear
from core.vector_matchers import MaterialVectorMatcher


def _make_beer_material(name: str, rgb: tuple[int, int, int]) -> MaterialParams:
    arr = np.asarray(rgb, dtype=np.uint8)
    lin = np.clip(srgb_to_linear(arr.reshape(1, 3))[0], 0.02, 0.98)
    return MaterialParams(
        name=name,
        directory_name=name.lower().replace(" ", "_"),
        E=lin,
        k=np.array([4.0, 4.0, 4.0], dtype=np.float64),
        C0_white=np.ones(3, dtype=np.float64),
        estimated_rgb=arr,
    )



def _synthetic_runtime(
    materials: list[MaterialParams],
    achieved_srgb: np.ndarray,
) -> MaterialCandidateRuntime:
    n_rows = achieved_srgb.shape[0]
    recipes = np.zeros((n_rows, 5), dtype=np.uint8)
    for i in range(n_rows):
        recipes[i, :] = i % len(materials)
    achieved_lab = rgb_to_lab(achieved_srgb).astype(np.float32)
    return MaterialCandidateRuntime(
        candidate_recipes=recipes,
        achieved_srgb=achieved_srgb.astype(np.uint8),
        achieved_lab=achieved_lab,
        pinned_mask=np.ones(n_rows, dtype=bool),
        metadata={
            "cache_id": "test-cache",
            "layer_count": 5,
            "layer_height_mm": 0.08,
            "substrate": "white",
            "grid_resolution": 64,
            "canonical_materials": describe_palette(materials),
            "inverse_refinement": {"enabled": False},
        },
    )


class TestCam16UcsHueAwareCore:
    def test_light_pink_prefers_same_hue_over_white(self) -> None:
        palette = np.array(
            [
                [255, 255, 255],  # 0: white (closest Euclidean to light pink)
                [245, 242, 238],  # 1: off-white
                [230, 120, 140],  # 2: pink/red
                [30, 80, 220],    # 3: blue
                [245, 220, 20],   # 4: yellow
            ],
            dtype=np.uint8,
        )
        light_pink = np.array([[250, 215, 225]], dtype=np.uint8)

        plain = HueAwareColorMatcher(palette, hue_weight=0.0)
        protected = HueAwareColorMatcher(palette, hue_weight=0.5)

        assert int(plain.match_colors_batch(light_pink)[0]) in (0, 1)
        assert int(protected.match_colors_batch(light_pink)[0]) == 2

    def test_missing_magenta_selects_closest_hue_in_rybw_palette(self) -> None:
        # RYBW-style palette with no magenta, only white, black, gray, red, yellow, blue
        palette = np.array(
            [
                [255, 255, 255],  # 0: white
                [180, 180, 180],  # 1: light gray
                [140, 140, 140],  # 2: mid gray
                [20, 20, 20],     # 3: black
                [220, 30, 30],    # 4: red (hue ~25°, within relaxed 45° of magenta ~350°)
                [245, 220, 20],   # 5: yellow
                [30, 80, 220],    # 6: blue
            ],
            dtype=np.uint8,
        )
        magenta = np.array([[220, 30, 160]], dtype=np.uint8)
        matcher = HueAwareColorMatcher(palette, hue_weight=0.5)
        assert int(matcher.match_colors_batch(magenta)[0]) == 4

    def test_circular_hue_wraparound_359_to_1_degree(self) -> None:
        assert float(circular_hue_diff(359.0, 1.0)) == pytest.approx(2.0)
        assert float(circular_hue_diff(1.0, 359.0)) == pytest.approx(2.0)
        assert float(circular_hue_diff(0.0, 180.0)) == pytest.approx(180.0)

        # Synthetic CAM16-UCS points right across the 359°/1° seam
        def _ucs_from_jmh(j: float, m: float, h_deg: float) -> list[float]:
            rad = np.radians(h_deg)
            return [j, m * float(np.cos(rad)), m * float(np.sin(rad))]

        candidates = np.array(
            [
                _ucs_from_jmh(65.0, 0.0, 0.0),    # 0: neutral closer in J'
                _ucs_from_jmh(60.0, 22.0, 179.0),  # 1: opposite hue
                _ucs_from_jmh(55.0, 22.0, 1.0),    # 2: same hue across seam (diff=2°)
            ],
            dtype=np.float64,
        )
        target = np.array([_ucs_from_jmh(66.0, 18.0, 359.0)], dtype=np.float64)
        idx = match_ucs_hue_aware(target, candidates, hue_weight=0.5)
        assert int(idx[0]) == 2

    def test_dark_gray_outline_locks_100_percent_to_achromatic_subset(self) -> None:
        palette = np.array(
            [
                [15, 15, 15],    # 0: black (achromatic)
                [65, 65, 65],    # 1: dark gray (achromatic)
                [115, 115, 115], # 2: mid gray (achromatic)
                [52, 32, 36],    # 3: dark brownish-red (chromatic, closer to [45,38,40] than pure black/gray!)
                [35, 42, 62],    # 4: dark steel blue (chromatic)
            ],
            dtype=np.uint8,
        )
        # Generate 50 dark near-neutral outline colors with M' < 10 and J' < 53
        rng = np.random.default_rng(123)
        base = rng.integers(25, 105, size=(50, 1))
        jitter = rng.integers(-6, 7, size=(50, 3))
        dark_outlines = np.clip(base + jitter, 10, 115).astype(np.uint8)
        outline_lch = cam16_ucs_to_lch(srgb_to_cam16_ucs(dark_outlines))
        assert np.all(outline_lch[:, 0] < DARK_FORCE_J)
        assert np.all(outline_lch[:, 1] < 10.0)

        matcher = HueAwareColorMatcher(palette, hue_weight=0.5, chroma_gate=15.0)
        picked = matcher.match_colors_batch(dark_outlines)
        picked_lch = cam16_ucs_to_lch(srgb_to_cam16_ucs(palette[picked]))
        assert np.all(picked_lch[:, 0] < DARK_SUBSET_MAX_J)
        assert np.all(picked_lch[:, 1] <= DARK_SUBSET_MAX_M)
        assert set(int(i) for i in picked).issubset({0, 1, 2})

    def test_deep_blue_and_deep_red_bypass_dark_lock_with_default_chroma_gate(self) -> None:
        palette = np.array(
            [
                [15, 15, 15],    # 0: black
                [45, 45, 45],    # 1: dark gray
                [80, 80, 80],    # 2: mid gray
                [20, 35, 135],   # 3: deep blue
                [130, 20, 25],   # 4: deep red
            ],
            dtype=np.uint8,
        )
        deep_colors = np.array(
            [
                [15, 30, 100],   # deep navy (J'~18.5, M'~27.8)
                [10, 25, 120],   # deep cobalt
                [100, 15, 20],   # deep crimson (J'~24.3, M'~32.7)
                [115, 18, 28],   # deep ruby
            ],
            dtype=np.uint8,
        )
        deep_lch = cam16_ucs_to_lch(srgb_to_cam16_ucs(deep_colors))
        assert np.all(deep_lch[:, 0] < DARK_FORCE_J)
        assert np.all(deep_lch[:, 1] > 20.0)

        matcher = HueAwareColorMatcher(palette, hue_weight=0.5, chroma_gate=15.0)
        picked = matcher.match_colors_batch(deep_colors)
        assert picked.tolist() == [3, 3, 4, 4]

    def test_chroma_gate_zero_locks_all_dark_colors_and_matches_schema_docs(self) -> None:
        palette = np.array(
            [
                [25, 25, 25],    # 0: dark achromatic
                [15, 30, 100],   # 1: exact deep navy (M' > 25)
                [100, 15, 20],   # 2: exact deep red (M' > 30)
            ],
            dtype=np.uint8,
        )
        targets = np.array([[15, 30, 100], [100, 15, 20]], dtype=np.uint8)

        # chroma_gate=15 -> vivid dark targets bypass dark lock and hit exact colored entries
        gated = HueAwareColorMatcher(palette, hue_weight=0.5, chroma_gate=15.0)
        assert gated.match_colors_batch(targets).tolist() == [1, 2]

        # chroma_gate=0 -> bypass disabled; all dark targets lock into dark achromatic subset
        ungated = HueAwareColorMatcher(palette, hue_weight=0.5, chroma_gate=0.0)
        assert ungated.match_colors_batch(targets).tolist() == [0, 0]

        # Schema descriptions match the unified semantics
        for model_cls in (ConvertPreviewRequest, ConvertGenerateRequest):
            desc = str(model_cls.model_fields["chroma_gate"].description or "")
            assert "0=不限彩度" in desc
            assert "15=默认" in desc

    def test_empty_dark_achromatic_subset_falls_back_cleanly(self) -> None:
        # Palette has ONLY bright white and vivid saturated colors (no dark achromatic entries)
        palette = np.array(
            [
                [255, 255, 255],  # J'=100, M'=0 (too bright for dark subset)
                [220, 20, 20],    # M' > 40 (too chromatic)
                [20, 40, 200],    # M' > 35 (too chromatic)
                [30, 180, 50],    # M' > 35 (too chromatic)
            ],
            dtype=np.uint8,
        )
        dark_subset = build_dark_achromatic_subset(srgb_to_cam16_ucs(palette))
        assert dark_subset.indices.size == 0
        assert dark_subset.tree is None

        matcher = HueAwareColorMatcher(palette, hue_weight=0.5, chroma_gate=15.0)
        out = matcher.match_colors_batch(np.array([[30, 30, 30], [15, 30, 100]], dtype=np.uint8))
        assert out.shape == (2,)
        assert np.all((out >= 0) & (out < len(palette)))

    def test_large_candidate_table_hits_same_hue_beyond_top32_with_bounded_memory(self) -> None:
        # Build a 150,000-row float32 candidate table where 149,990 rows are near-white/gray
        # crowding every top-32 Euclidean query around light pink, and only 10 rows are pink/red.
        rng = np.random.default_rng(2026)
        n_gray = 149_990
        gray_ucs = np.empty((n_gray, 3), dtype=np.float32)
        gray_ucs[:, 0] = rng.uniform(75.0, 99.5, size=n_gray).astype(np.float32)
        gray_ucs[:, 1] = rng.uniform(-1.5, 1.5, size=n_gray).astype(np.float32)
        gray_ucs[:, 2] = rng.uniform(-1.5, 1.5, size=n_gray).astype(np.float32)

        pink_rgb = np.array(
            [[230, 120, 140], [225, 110, 130], [235, 130, 150]] * 3 + [[220, 90, 115]],
            dtype=np.uint8,
        )
        pink_ucs = srgb_to_cam16_ucs(pink_rgb, dtype=np.float32)
        candidates = np.vstack([gray_ucs, pink_ucs]).astype(np.float32)
        candidates.setflags(write=False)

        tracemalloc.start()
        t0 = time.perf_counter()
        dark_subset = build_dark_achromatic_subset(candidates)
        hue_pool = build_compact_hue_pool(candidates)
        target_ucs = srgb_to_cam16_ucs(np.array([[250, 215, 225]], dtype=np.uint8))
        matched_idx = match_ucs_hue_aware(
            target_ucs,
            candidates,
            hue_weight=0.5,
            chroma_gate=15.0,
            k=32,
            dark_subset=dark_subset,
            hue_pool=hue_pool,
        )
        elapsed_s = time.perf_counter() - t0
        _current, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        # Must hit one of the 10 pink rows far beyond top-32 gray cluster
        assert int(matched_idx[0]) >= n_gray
        # Compact pool dramatically compresses redundant gray rows & preserves float32
        assert hue_pool.ucs.dtype == np.float32
        assert hue_pool.ucs.shape[0] < 5_000
        assert dark_subset.ucs.dtype == np.float32
        # Fast and low memory (< 3s, < 80 MB traced peak even including test-side allocations)
        assert elapsed_s < 3.0
        assert peak_bytes < 80 * 1024 * 1024


class TestFixedLayerMaterialModesAndWiring:
    def test_candidate_runtime_cam16_hue_and_dark_gate(self) -> None:
        materials = [
            _make_beer_material("White", (255, 255, 255)),
            _make_beer_material("Black", (20, 20, 20)),
            _make_beer_material("Red", (220, 30, 35)),
            _make_beer_material("Blue", (25, 40, 180)),
        ]
        palette_rgb = np.array(
            [
                [255, 255, 255],  # white
                [20, 20, 20],     # black
                [60, 60, 60],     # dark gray
                [52, 30, 34],     # dark chromatic brown-red
                [230, 120, 140],  # pink
                [20, 35, 135],    # deep blue
            ],
            dtype=np.uint8,
        )
        runtime = _synthetic_runtime(materials, palette_rgb)
        targets = np.array(
            [
                [250, 215, 225],  # light pink -> pink (idx 4)
                [48, 40, 42],     # dark outline M'<10 -> dark gray/black (idx 1 or 2)
                [15, 30, 100],    # deep navy M'>20 -> deep blue (idx 5) with gate=15
            ],
            dtype=np.uint8,
        )
        matched_rgb, recipes, delta = runtime.lookup(
            targets, materials, hue_weight=0.5, chroma_gate=15.0
        )
        assert recipes.shape == (3, 5)
        assert delta.shape == (3,)
        assert matched_rgb[0].tolist() == [230, 120, 140]
        assert matched_rgb[1].tolist() in ([20, 20, 20], [60, 60, 60])
        assert matched_rgb[2].tolist() == [20, 35, 135]

        # With chroma_gate=0, deep navy locks into dark achromatic subset
        matched_ungated, _, _ = runtime.lookup(
            targets[2:3], materials, hue_weight=0.5, chroma_gate=0.0
        )
        assert matched_ungated[0].tolist() in ([20, 20, 20], [60, 60, 60])

    def test_material_solver_cache_honors_hue_weight_and_chroma_gate(self) -> None:
        materials = [
            _make_beer_material("White", (255, 255, 255)),
            _make_beer_material("Black", (20, 20, 20)),
            _make_beer_material("Red", (220, 30, 35)),
            _make_beer_material("Blue", (25, 40, 180)),
        ]
        achieved_srgb = np.array(
            [
                [255, 255, 255],
                [20, 20, 20],
                [60, 60, 60],
                [230, 120, 140],
                [20, 35, 135],
            ],
            dtype=np.uint8,
        )
        achieved_lab = rgb_to_lab(achieved_srgb).astype(np.float32)
        recipes = np.zeros((len(achieved_srgb), 5), dtype=np.uint8)
        cache = MaterialSolverCache(
            lab_centers=achieved_lab,
            recipes=recipes,
            achieved_srgb=achieved_srgb,
            achieved_lab=achieved_lab,
            center_delta_e=np.zeros(len(achieved_srgb), dtype=np.float32),
            uniform_recipes=np.zeros((0, 5), dtype=np.uint8),
            uniform_achieved_srgb=np.zeros((0, 3), dtype=np.uint8),
            metadata={
                "cache_id": "solver-cache-test",
                "mode": "exact",
                "layer_count": 5,
                "layer_height_mm": 0.08,
                "substrate": "white",
                "grid_resolution": 64,
                "canonical_materials": describe_palette(materials),
            },
        )
        targets = np.array([[250, 215, 225], [15, 30, 100]], dtype=np.uint8)
        matched_gated, _, _ = cache.lookup(
            targets, materials, hue_weight=0.5, chroma_gate=15.0
        )
        assert matched_gated[0].tolist() == [230, 120, 140]
        assert matched_gated[1].tolist() == [20, 35, 135]

        matched_ungated, _, _ = cache.lookup(
            targets[1:2], materials, hue_weight=0.5, chroma_gate=0.0
        )
        assert matched_ungated[0].tolist() in ([20, 20, 20], [60, 60, 60])

    def test_vector_matcher_forwards_hue_weight_and_chroma_gate(self) -> None:
        materials = [_make_beer_material("White", (255, 255, 255))]
        recorded: list[dict[str, float]] = []

        class _CaptureCache:
            def lookup(
                self,
                targets,
                mats,
                *,
                hue_weight: float = 0.0,
                chroma_gate: float = 15.0,
                neighbor_coherence: float = 0.5,
                parallelism: int = 1,
            ):
                recorded.append({"hue_weight": hue_weight, "chroma_gate": chroma_gate})
                n = targets.shape[0]
                return (
                    targets.copy(),
                    np.zeros((n, 5), dtype=np.int32),
                    np.zeros(n, dtype=np.float64),
                )

        matcher = MaterialVectorMatcher(
            materials=materials,
            layer_count=5,
            layer_height_mm=0.08,
            substrate="white",
            slot_names=["White"],
            preview_colors={0: (255, 255, 255, 255)},
            color_conf={"slots": ["White"], "preview": {}, "name": {}, "map": {}},
            solver_cache=_CaptureCache(),
            hue_weight=0.6,
            chroma_gate=11.5,
        )
        matcher.solve_for_fills([(250, 215, 225)])
        assert recorded == [{"hue_weight": 0.6, "chroma_gate": 11.5}]

    def test_p03_raster_material_branch_forwards_hue_weight_and_chroma_gate(
        self, tmp_path
    ) -> None:
        from PIL import Image
        from core.pipeline.p03_core_processing import run as run_p03

        img_path = tmp_path / "sample.png"
        Image.fromarray(np.full((4, 4, 3), [250, 215, 225], dtype=np.uint8)).save(img_path)
        materials = [_make_beer_material("White", (255, 255, 255))]
        recorded: list[dict[str, float]] = []

        class _CaptureCache:
            mode = "candidate_hybrid"
            layer_count = 5
            grid_resolution = 64
            valid_cell_count = 1
            metadata = {}
            palette_hash = "abc"

            def lookup(self, targets, mats, *, hue_weight: float = 0.0, chroma_gate: float = 15.0):
                recorded.append({"hue_weight": hue_weight, "chroma_gate": chroma_gate})
                n = targets.shape[0]
                return (
                    targets.copy(),
                    np.zeros((n, 5), dtype=np.int32),
                    np.zeros(n, dtype=np.float64),
                )

        ctx = {
            "material_source": "material_archive",
            "_material_params": materials,
            "image_path": str(img_path),
            "target_width_mm": 20.0,
            "modeling_mode": "high-fidelity",
            "quantize_colors": 4,
            "enable_cleanup": False,
            "color_layers": 5,
            "layer_height_mm": 0.08,
            "material_substrate": "white",
            "hue_weight": 0.7,
            "chroma_gate": 9.5,
        }
        with patch(
            "core.material_lut_provider.load_solver_runtime",
            return_value=(_CaptureCache(), 64),
        ):
            result = run_p03(ctx)

        assert "error" not in result
        assert recorded == [{"hue_weight": 0.7, "chroma_gate": 9.5}]

    def test_dynamic_material_still_rejects_nonzero_hue_weight(self) -> None:
        with pytest.raises(ValueError, match="hue_weight"):
            normalize_dynamic_material_settings(
                material_source="material_archive",
                enabled=True,
                min_layer_count=5,
                max_layer_count=10,
                delta_e00_tolerance=0.5,
                hue_weight=0.5,
            )

    def test_manual_replacement_passes_zero_hue_weight(self) -> None:
        from core.pipeline.s03_color_replacement import _apply_material_archive_color_replacements

        materials = [_make_beer_material("White", (255, 255, 255))]
        recorded: list[float] = []

        class _CaptureCache:
            def lookup(self, targets, mats, *, hue_weight: float = 0.5):
                recorded.append(float(hue_weight))
                n = targets.shape[0]
                return (
                    targets.copy(),
                    np.zeros((n, 5), dtype=np.int32),
                    np.zeros(n, dtype=np.float64),
                )

        matched = np.full((2, 2, 3), [200, 100, 50], dtype=np.uint8)
        mat_matrix = np.zeros((2, 2, 5), dtype=np.int32)
        mask = np.ones((2, 2), dtype=bool)
        with (
            patch(
                "core.material_lut_provider.load_solver_cache",
                return_value=(_CaptureCache(), 64),
            ),
            patch(
                "core.material_lut_synthesis.ensure_not_worse_than_smaller_N",
                side_effect=lambda u, m, rgb, rec, de, **_kw: (
                    rgb,
                    rec,
                    de,
                    {"applied": False, "improved_pixels": 0},
                ),
            ),
        ):
            _apply_material_archive_color_replacements(
                matched,
                mat_matrix,
                mask,
                {"#c86432": "#fab4c8"},
                materials,
                5,
                0.08,
                "white",
            )
        assert recorded == [0.0]


def test_hue_presets_trade_distance_for_progressively_smaller_hue_errors() -> None:
    target = np.array([[85.0, 10.0, 0.0]])
    candidates = [[85.0, 0.0, 0.0]]
    # Construct a different optimal hue at each preset, all at the same J'.
    for angle, distance in [(30, 12), (20, 22), (0, 29)]:
        theta = np.radians(angle)
        m = 10 * np.cos(theta) + np.sqrt(distance**2 - (10 * np.sin(theta))**2)
        candidates.append([85.0, m * np.cos(theta), m * np.sin(theta)])
    indices = [
        match_ucs_hue_aware(target, np.array(candidates), hue_weight=weight)[0]
        for weight in (0.0, 0.3, 0.5, 1.0)
    ]
    assert indices == [0, 1, 2, 3]


@pytest.mark.parametrize("white_count", [1, 40])
def test_light_pink_rejects_near_black_both_in_top_k_and_beyond(white_count: int) -> None:
    target = np.array([[250, 220, 228]], dtype=np.uint8)
    palette = np.array([[248, 244, 245]] * white_count + [[60, 10, 20], [30, 80, 220]], dtype=np.uint8)
    for weight in (0.01, 0.3, 0.5, 1.0):
        index = HueAwareColorMatcher(palette, hue_weight=weight).match_colors_batch(target)[0]
        assert index < white_count
    palette = np.vstack([palette, [230, 120, 140]]).astype(np.uint8)
    assert HueAwareColorMatcher(palette, hue_weight=0.5).match_colors_batch(target)[0] == len(palette) - 1


def test_fine_grid_distinguishes_signed_chroma_and_retains_first_representatives() -> None:
    candidates = np.array([[80, 0, 0], [80, 0.06, 0], [80, 0, -0.06], [80, 0, 0.01],
                           [80, 40, 40], [80, -40, -40]], dtype=np.float32)
    pool = build_compact_hue_pool(candidates, grid_step=0.05, max_exact_rows=0)
    assert pool.indices.tolist() == [0, 1, 2, 4, 5]
    with pytest.raises(ValueError, match="grid_step"):
        build_compact_hue_pool(candidates, grid_step=0)


def test_large_hue_lookup_is_exact_before_and_after_plain_lookup() -> None:
    materials = [_make_beer_material("W", (255, 255, 255)), _make_beer_material("K", (0, 0, 0))]
    palette = np.full((65_540, 3), 230, dtype=np.uint8)
    palette[1:5] = [[231] * 3, [149] * 3, [150] * 3, [20] * 3]
    runtime = _synthetic_runtime(materials, palette)
    targets = np.array([[231] * 3, [150] * 3, [250, 220, 228]], dtype=np.uint8)
    before = runtime.lookup(targets, materials, hue_weight=0.5, neighbor_coherence=0)
    plain = runtime.lookup(targets, materials, neighbor_coherence=0)
    after = runtime.lookup(targets, materials, hue_weight=0.5, neighbor_coherence=0)
    for first, classic, last in zip(before, plain, after):
        assert first.tobytes() == last.tobytes() == classic.tobytes()
    np.testing.assert_array_equal(before[0][:2], targets[:2])


def test_oversized_small_query_scans_without_tree_and_keeps_first_tie() -> None:
    materials = [_make_beer_material("W", (255, 255, 255)), _make_beer_material("K", (0, 0, 0))]
    runtime = _synthetic_runtime(materials, np.array([[230] * 3, [230] * 3], np.uint8))
    runtime.candidate_recipes = np.tile(runtime.candidate_recipes, (500_001, 1))
    runtime.achieved_srgb = np.tile(runtime.achieved_srgb, (500_001, 1))
    runtime._ucs = np.broadcast_to(srgb_to_cam16_ucs(runtime.achieved_srgb[:1], dtype=np.float32), (1_000_002, 3))
    with patch.object(runtime, "_ensure_ucs_tree", side_effect=AssertionError("large tree")):
        _, recipes, _ = runtime.lookup(np.array([[230] * 3], np.uint8), materials)
    assert recipes.tolist() == [[canonical_palette_order(materials)[0]] * 5]


def test_legacy_float_byte_lab_cache_without_srgb_and_standard_dark_cyan() -> None:
    from core.color_science import decode_opencv_lab_to_std_lab, lab_to_cam16_ucs
    from core.native_reference import standard_lab_to_rgb_uint8

    np.testing.assert_allclose(standard_lab_to_rgb_uint8([[30, -20, -30]]), [[0, 81, 117]], atol=1)
    encoded = np.array([[76, 108, 98], [255, 128, 128]], dtype=np.float32)
    standard = np.array([[76 * 100 / 255, -20, -30], [100, 0, 0]])
    np.testing.assert_allclose(decode_opencv_lab_to_std_lab(encoded), standard)
    materials = [_make_beer_material("W", (255, 255, 255))]
    cache = MaterialSolverCache(
        lab_centers=encoded, achieved_lab=encoded, achieved_srgb=np.empty((0, 3), np.uint8),
        recipes=np.zeros((2, 5), np.uint8), center_delta_e=np.zeros(2),
        uniform_recipes=np.zeros((1, 5), np.uint8), uniform_achieved_srgb=np.array([[10] * 3], np.uint8),
        metadata={"layer_count": 5, "canonical_materials": describe_palette(materials)},
    )
    ucs, _, _ = cache._ensure_hue_ucs_bundle()
    np.testing.assert_allclose(ucs[:2], lab_to_cam16_ucs(standard))
    np.testing.assert_allclose(ucs[2:], srgb_to_cam16_ucs(cache.uniform_achieved_srgb))
    matched, _, _ = cache.lookup(np.array([[255] * 3], np.uint8), materials, hue_weight=0.5)
    assert matched.tolist() == [[255] * 3]


def test_inverse_refinement_cannot_unlock_dark_or_swap_protected_pink_for_white() -> None:
    from core.material_inverse_refinement import MaterialInverseRefinementResult

    materials = [_make_beer_material("W", (255, 255, 255)), _make_beer_material("K", (0, 0, 0))]
    palette = np.array([[40] * 3, [255] * 3, [230, 120, 140]], dtype=np.uint8)
    runtime = _synthetic_runtime(materials, palette)
    runtime.metadata["inverse_refinement"] = {"enabled": True}
    targets = np.array([[42, 40, 40], [250, 215, 225], [200, 200, 200]], dtype=np.uint8)
    proposed = np.array([[255] * 3, [200] * 3], dtype=np.uint8)
    result = MaterialInverseRefinementResult(
        matched_srgb=proposed, recipes=np.ones((2, 5), np.int32),
        delta_e=np.linalg.norm(srgb_to_cam16_ucs(proposed) - srgb_to_cam16_ucs(targets[1:]), axis=1),
        improved_mask=np.ones(2, bool),
    )
    with patch("core.material_candidate_cache.refine_material_matches", return_value=result) as refine:
        matched, _, de = runtime.lookup(targets, materials, hue_weight=0.5)
    np.testing.assert_array_equal(refine.call_args.kwargs["target_srgb"], targets[1:])
    np.testing.assert_array_equal(matched, [palette[0], palette[2], targets[2]])
    np.testing.assert_allclose(
        de, np.linalg.norm(srgb_to_cam16_ucs(targets) - srgb_to_cam16_ucs(matched), axis=1)
    )
