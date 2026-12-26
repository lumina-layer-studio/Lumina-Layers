"""
Property-based tests for LUT Merger engine.

Tests correctness properties defined in the design document for
the lut-merge feature.
"""

import os
import inspect
import tempfile
import numpy as np
from hypothesis import given, settings, assume
import hypothesis.strategies as st
import pytest

from core.color_science import srgb_to_cam16_ucs
from core.lut_merger import LUTMerger, _SIZE_TO_MODE, _MODE_PRIORITY

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

non_standard_sizes = st.integers(min_value=1, max_value=5000).filter(
    lambda x: x not in {32, 1024, 1296, 2468, 2738} and not (30 <= x <= 36)
)
color_modes = st.sampled_from(["BW", "4-Color", "6-Color", "8-Color"])
all_modes_with_low = st.sampled_from(["BW", "4-Color"])
high_modes = st.sampled_from(["6-Color", "8-Color"])


# Small RGB arrays for fast testing. Content is a pure function of the
# arguments, so a Hypothesis failure replays with byte-identical arrays.
def rgb_array(size, seed=0):
    rng = np.random.default_rng((seed, size, 3))
    return rng.integers(0, 256, size=(size, 3), dtype=np.uint8)


def stack_array(size, max_id=7, seed=0):
    rng = np.random.default_rng((seed, size, max_id))
    return rng.integers(0, max_id + 1, size=(size, 5), dtype=np.int32)


_rgb_triplets = st.tuples(st.integers(0, 255), st.integers(0, 255), st.integers(0, 255))


# ---------------------------------------------------------------------------
# ══════════════════════════════════════════════════════════════
# Property 1: 色彩模式检测正确性
# ══════════════════════════════════════════════════════════════


class TestColorModeDetection:
    """
    **Feature: lut-merge, Property 1: 色彩模式检测正确性**
    **Validates: Requirements 2.2**
    """

    @pytest.mark.parametrize("size", [32, 1024, 1296, 2468, 2738])
    def test_standard_size_detection(self, size):
        """For any standard LUT size, detect_color_mode returns the correct mode."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "test.npy")
            np.save(path, rgb_array(size))
            mode, count = LUTMerger.detect_color_mode(path)
            assert count == size
            assert mode == _SIZE_TO_MODE[size], f"Expected {_SIZE_TO_MODE[size]} for size {size}, got {mode}"

    @given(size=non_standard_sizes)
    @settings(max_examples=100)
    def test_non_standard_size_returns_merged(self, size):
        """For any non-standard LUT size, detect_color_mode returns 'Merged'."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "test.npy")
            np.save(path, rgb_array(size))
            mode, count = LUTMerger.detect_color_mode(path)
            assert count == size
            assert mode == "Merged", f"Expected 'Merged' for non-standard size {size}, got {mode}"

    def test_2468_compat_mode_can_return_merged(self, monkeypatch):
        """2468 size can be treated as Merged when compat env switch is enabled."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "test.npy")
            np.save(path, rgb_array(2468))

            monkeypatch.setenv("LUMINA_LUT_2468_MODE", "merged")
            mode, count = LUTMerger.detect_color_mode(path)

            assert count == 2468
            assert mode == "Merged"

    def test_npz_detection(self):
        """A .npz file with rgb and stacks keys is detected as 'Merged'."""
        rgb = rgb_array(500)
        stacks = stack_array(500)
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "test.npz")
            np.savez(path, rgb=rgb, stacks=stacks)
            mode, count = LUTMerger.detect_color_mode(path)
            assert mode == "Merged"
            assert count == 500


# ---------------------------------------------------------------------------
# ══════════════════════════════════════════════════════════════
# Property 2: 兼容性校验正确性
# ══════════════════════════════════════════════════════════════


class TestCompatibilityValidation:
    """
    **Feature: lut-merge, Property 2: 兼容性校验正确性**
    **Validates: Requirements 2.3, 2.4, 2.5**
    """

    @given(
        low_modes=st.lists(all_modes_with_low, min_size=1, max_size=3),
        high_mode=high_modes,
    )
    @settings(max_examples=100)
    def test_valid_with_high_mode(self, low_modes, high_mode):
        """Any combination containing a 6-Color or 8-Color LUT is valid
        (assuming 6-Color max only has BW/4-Color/6-Color)."""
        modes = low_modes + [high_mode]
        valid, msg = LUTMerger.validate_compatibility(modes)

        if high_mode == "8-Color":
            assert valid, f"8-Color combo should be valid: {modes}, msg={msg}"
        else:
            # 6-Color max: only BW/4-Color/6-Color allowed
            has_invalid = any(m not in {"BW", "4-Color", "6-Color"} for m in modes)
            if has_invalid:
                assert not valid
            else:
                assert valid, f"6-Color combo should be valid: {modes}, msg={msg}"

    @given(modes=st.lists(all_modes_with_low, min_size=2, max_size=4))
    @settings(max_examples=100)
    def test_invalid_without_high_mode(self, modes):
        """A combination without any 6-Color or 8-Color LUT is invalid."""
        # Ensure no high modes
        assume("6-Color" not in modes and "8-Color" not in modes)
        valid, msg = LUTMerger.validate_compatibility(modes)
        assert not valid, f"Should be invalid without high mode: {modes}"

    def test_single_lut_invalid(self):
        """A single LUT is not enough for merging."""
        valid, msg = LUTMerger.validate_compatibility(["6-Color"])
        assert not valid

    def test_8color_allows_all(self):
        """8-Color mode allows any combination."""
        modes = ["BW", "4-Color", "6-Color", "8-Color"]
        valid, msg = LUTMerger.validate_compatibility(modes)
        assert valid


# ---------------------------------------------------------------------------
# ══════════════════════════════════════════════════════════════
# Property 3: 合并拼接完整性
# ══════════════════════════════════════════════════════════════


class TestMergeConcatenation:
    """
    **Feature: lut-merge, Property 3: 合并拼接完整性**
    **Validates: Requirements 3.2**
    """

    @given(
        colors=st.lists(_rgb_triplets, min_size=2, max_size=40, unique=True),
        seed=st.integers(min_value=0, max_value=2**32 - 1),
        data=st.data(),
    )
    @settings(max_examples=100)
    def test_no_dedup_preserves_all(self, colors, seed, data):
        """With threshold=0 and no exact duplicates, merged count = sum of inputs."""
        split = data.draw(st.integers(min_value=1, max_value=len(colors) - 1), label="split")
        total = len(colors)
        n1, n2 = split, total - split
        rgb1 = np.array(colors[:split], dtype=np.uint8)
        rgb2 = np.array(colors[split:], dtype=np.uint8)
        stacks1 = stack_array(n1, max_id=5, seed=seed)
        stacks2 = stack_array(n2, max_id=7, seed=seed)

        entries = [
            (rgb1, stacks1, "6-Color"),
            (rgb2, stacks2, "8-Color"),
        ]

        merged_rgb, merged_stacks, stats = LUTMerger.merge_luts(entries, dedup_threshold=0)

        assert stats["total_before"] == total
        assert stats["total_after"] == total
        assert merged_rgb.shape[0] == total


# ---------------------------------------------------------------------------
# ══════════════════════════════════════════════════════════════
# Property 4: 材料 ID 范围不变量
# ══════════════════════════════════════════════════════════════


class TestMaterialIDRange:
    """
    **Feature: lut-merge, Property 4: 材料 ID 范围不变量**
    **Validates: Requirements 3.3**
    """

    @given(
        n=st.integers(min_value=2, max_value=20),
        seed=st.integers(min_value=0, max_value=2**32 - 1),
    )
    @settings(max_examples=100)
    def test_material_ids_in_range(self, n, seed):
        """All material IDs in merged stacks are within valid range."""
        # Mix BW (0-1) and 6-Color (0-5)
        rgb_bw = rgb_array(min(n, 5), seed=seed)
        stacks_bw = stack_array(min(n, 5), max_id=1, seed=seed)

        rgb_6c = rgb_array(n, seed=seed + 1)
        stacks_6c = stack_array(n, max_id=5, seed=seed + 1)

        entries = [
            (rgb_bw, stacks_bw, "BW"),
            (rgb_6c, stacks_6c, "6-Color"),
        ]

        merged_rgb, merged_stacks, stats = LUTMerger.merge_luts(entries, dedup_threshold=0)

        # BW max=1, 6-Color max=5 → overall max should be 5
        assert merged_stacks.min() >= 0
        assert merged_stacks.max() <= 5


# ---------------------------------------------------------------------------
# ══════════════════════════════════════════════════════════════
# Property 5: 去重后无相近色
# ══════════════════════════════════════════════════════════════


class TestDedupNoSimilarColors:
    """
    **Feature: lut-merge, Property 5: 去重后无相近色**
    **Validates: Requirements 3.4, 4.2, 4.4**
    """

    def test_exact_dedup_removes_duplicates(self):
        """With threshold=0, exact RGB duplicates are removed."""
        rgb1 = np.array([[255, 0, 0], [0, 255, 0]], dtype=np.uint8)
        rgb2 = np.array([[255, 0, 0], [0, 0, 255]], dtype=np.uint8)
        stacks1 = np.array([[0, 0, 0, 0, 0], [1, 1, 1, 1, 1]], dtype=np.int32)
        stacks2 = np.array([[2, 2, 2, 2, 2], [3, 3, 3, 3, 3]], dtype=np.int32)

        entries = [
            (rgb1, stacks1, "6-Color"),
            (rgb2, stacks2, "8-Color"),
        ]

        merged_rgb, _, stats = LUTMerger.merge_luts(entries, dedup_threshold=0)

        assert stats["exact_dupes"] == 1
        assert stats["total_after"] == 3  # 4 - 1 duplicate

    def test_threshold_dedup_removes_similar(self):
        """With threshold > 0, similar colors (CAM16-UCS < threshold) are removed."""
        # Two identical reds 鈥?guaranteed Delta-E = 0
        rgb1 = np.array([[255, 0, 0]], dtype=np.uint8)
        rgb2 = np.array([[255, 0, 0]], dtype=np.uint8)
        stacks1 = np.array([[0, 0, 0, 0, 0]], dtype=np.int32)
        stacks2 = np.array([[1, 1, 1, 1, 1]], dtype=np.int32)

        entries = [
            (rgb1, stacks1, "8-Color"),
            (rgb2, stacks2, "6-Color"),
        ]

        merged_rgb, _, stats = LUTMerger.merge_luts(entries, dedup_threshold=5.0)

        # Exact duplicate removed first, then no similar left
        assert stats["total_after"] == 1
        # The 8-Color one should be kept (higher priority)
        assert tuple(merged_rgb[0]) == (255, 0, 0)

    def test_default_threshold_is_shared_by_core_and_api(self):
        from api.schemas.lut import MergeRequest

        signature = inspect.signature(LUTMerger.merge_luts)
        assert signature.parameters["dedup_threshold"].default == 3.5
        request = MergeRequest(primary_name="primary", secondary_names=["secondary"])
        assert request.dedup_threshold == 3.5

    def test_ucs_threshold_is_strictly_less_than(self):
        rgb = np.array([[100, 120, 140], [101, 121, 141]], dtype=np.uint8)
        stacks = np.array([[0] * 5, [1] * 5], dtype=np.int32)
        distance = float(np.linalg.norm(np.diff(srgb_to_cam16_ucs(rgb), axis=0)[0]))
        assert distance > 0

        at_boundary, kept_at_boundary, stats = LUTMerger.merge_luts(
            [(rgb, stacks, "8-Color")], dedup_threshold=distance
        )
        above_boundary, kept_above, above_stats = LUTMerger.merge_luts(
            [(rgb, stacks, "8-Color")],
            dedup_threshold=np.nextafter(distance, np.inf),
        )

        np.testing.assert_array_equal(at_boundary, rgb)
        np.testing.assert_array_equal(kept_at_boundary, stacks)
        assert stats["similar_removed"] == 0
        np.testing.assert_array_equal(above_boundary, rgb[:1])
        np.testing.assert_array_equal(kept_above, stacks[:1])
        assert above_stats["similar_removed"] == 1

    def test_removed_intermediate_does_not_create_transitive_merge_chain(self):
        rgb = np.array(
            [[100, 100, 100], [105, 105, 105], [110, 110, 110]], dtype=np.uint8
        )
        stacks = np.array([[0] * 5, [1] * 5, [2] * 5], dtype=np.int32)
        ucs = srgb_to_cam16_ucs(rgb)
        distances = np.linalg.norm(ucs[:, None, :] - ucs[None, :, :], axis=2)
        threshold = float(np.nextafter(max(distances[0, 1], distances[1, 2]), np.inf))
        assert distances[0, 2] > threshold

        merged_rgb, merged_stacks, stats = LUTMerger.merge_luts(
            [(rgb, stacks, "8-Color")],
            dedup_threshold=threshold,
            source_names=["source-order"],
        )

        np.testing.assert_array_equal(merged_rgb, rgb[[0, 2]])
        np.testing.assert_array_equal(merged_stacks, stacks[[0, 2]])
        assert stats["similar_removed"] == 1
        assert stats["entry_sources"] == ["source-order", "source-order"]


# ---------------------------------------------------------------------------
# ══════════════════════════════════════════════════════════════
# Property 6: 去重优先级正确性
# ══════════════════════════════════════════════════════════════


class TestDedupPriority:
    """
    **Feature: lut-merge, Property 6: 去重优先级正确性**
    **Validates: Requirements 4.3**
    """

    def test_higher_mode_preserved(self):
        """When deduping similar colors, the higher mode color is kept."""
        # Same color in both modes
        rgb_4c = np.array([[128, 64, 32]], dtype=np.uint8)
        rgb_8c = np.array([[128, 64, 32]], dtype=np.uint8)
        stacks_4c = np.array([[0, 1, 2, 3, 0]], dtype=np.int32)
        stacks_8c = np.array([[0, 1, 2, 3, 4]], dtype=np.int32)

        entries = [
            (rgb_4c, stacks_4c, "4-Color"),
            (rgb_8c, stacks_8c, "8-Color"),
        ]

        merged_rgb, merged_stacks, stats = LUTMerger.merge_luts(entries, dedup_threshold=0)

        assert stats["total_after"] == 1
        # 8-Color has higher priority, so its stack should be kept
        assert list(merged_stacks[0]) == [0, 1, 2, 3, 4]

# ---------------------------------------------------------------------------
# ══════════════════════════════════════════════════════════════
# Property 6.1: 同配方对比统计正确性
# ══════════════════════════════════════════════════════════════


class TestCompareByRecipe:
    """Verify same-recipe comparison stats remain internally consistent."""

    @given(n=st.integers(min_value=1, max_value=8))
    @settings(max_examples=100)
    def test_identical_inputs_produce_zero_delta(self, n):
        """Identical RGB/stacks produce zero Delta-E for every shared recipe."""
        rgb = rgb_array(n)
        stacks = np.array([[i, 0, 0, 0, 0] for i in range(n)], dtype=np.int32)

        result = LUTMerger.compare_luts_by_recipe(
            rgb,
            stacks,
            rgb.copy(),
            stacks.copy(),
            top_n=5,
        )

        stats = result["stats"]
        assert stats["matched_recipe_count"] == n
        assert stats["identical_rgb_count"] == n
        assert stats["mean_delta_e00"] == 0.0
        assert stats["max_delta_e00"] == 0.0
        assert stats["recipes_only_in_a"] == 0
        assert stats["recipes_only_in_b"] == 0

    def test_unshared_recipe_counts_are_reported(self):
        """Recipes present on only one side are counted correctly."""
        rgb_a = np.array([[255, 0, 0], [0, 255, 0]], dtype=np.uint8)
        rgb_b = np.array([[255, 0, 0], [0, 0, 255]], dtype=np.uint8)
        stacks_a = np.array([[0, 0, 0, 0, 0], [1, 0, 0, 0, 0]], dtype=np.int32)
        stacks_b = np.array([[0, 0, 0, 0, 0], [2, 0, 0, 0, 0]], dtype=np.int32)

        result = LUTMerger.compare_luts_by_recipe(rgb_a, stacks_a, rgb_b, stacks_b, top_n=5)
        stats = result["stats"]

        assert stats["matched_recipe_count"] == 1
        assert stats["recipes_only_in_a"] == 1
        assert stats["recipes_only_in_b"] == 1
        assert len(result["worst_diffs"]) == 1

    def test_recipe_comparison_remains_delta_e_2000(self):
        rgb_a = np.array([[255, 0, 0]], dtype=np.uint8)
        rgb_b = np.array([[0, 255, 0]], dtype=np.uint8)
        stacks = np.zeros((1, 5), dtype=np.int32)

        result = LUTMerger.compare_luts_by_recipe(
            rgb_a, stacks, rgb_b, stacks, top_n=1
        )

        assert result["worst_diffs"][0]["delta_e00"] == pytest.approx(
            86.608381, abs=1e-6
        )
        assert result["stats"]["mean_delta_e00"] == pytest.approx(
            86.608381, abs=1e-6
        )


# ══════════════════════════════════════════════════════════════
# Property 9: 合并统计一致性
# ══════════════════════════════════════════════════════════════


class TestMergeStatsConsistency:
    """
    **Feature: lut-merge, Property 9: 合并统计一致性**
    **Validates: Requirements 8.2**
    """

    @given(
        n1=st.integers(min_value=1, max_value=15),
        n2=st.integers(min_value=1, max_value=15),
    )
    @settings(max_examples=100)
    def test_stats_add_up(self, n1, n2):
        """total_before >= total_after, and exact_dupes + similar_removed = total_before - total_after."""
        rgb1 = rgb_array(n1)
        rgb2 = rgb_array(n2, seed=1)
        stacks1 = stack_array(n1, max_id=5)
        stacks2 = stack_array(n2, max_id=7, seed=1)

        entries = [
            (rgb1, stacks1, "6-Color"),
            (rgb2, stacks2, "8-Color"),
        ]

        _, _, stats = LUTMerger.merge_luts(entries, dedup_threshold=0)

        assert stats["total_before"] == n1 + n2
        assert stats["total_before"] >= stats["total_after"]
        assert stats["exact_dupes"] + stats["similar_removed"] == stats["total_before"] - stats["total_after"]


# ---------------------------------------------------------------------------
# ══════════════════════════════════════════════════════════════
# Property 7: 保存/加载往返一致性
# ══════════════════════════════════════════════════════════════


class TestSaveLoadRoundTrip:
    """
    **Feature: lut-merge, Property 7: 保存/加载往返一致性**
    **Validates: Requirements 5.2**
    """

    @given(n=st.integers(min_value=1, max_value=100))
    @settings(max_examples=100)
    def test_roundtrip(self, n):
        """save_merged_lut then load produces identical arrays."""
        rgb = rgb_array(n)
        stacks = stack_array(n)

        tmpdir = tempfile.mkdtemp()
        path = os.path.join(tmpdir, "test_merged.npz")
        saved_path = LUTMerger.save_merged_lut(rgb, stacks, path)

        assert saved_path.endswith(".npz")
        assert os.path.exists(saved_path)

        data = np.load(saved_path)
        loaded_rgb = data["rgb"].copy()
        loaded_stacks = data["stacks"].copy()
        data.close()

        np.testing.assert_array_equal(loaded_rgb, rgb)
        np.testing.assert_array_equal(loaded_stacks, stacks)

    def test_npz_extension_enforced(self):
        """Output path always ends with .npz even if .npy is given."""
        rgb = rgb_array(5)
        stacks = stack_array(5)

        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "test.npy")
            saved_path = LUTMerger.save_merged_lut(rgb, stacks, path)
            assert saved_path.endswith(".npz")


# ---------------------------------------------------------------------------
# ══════════════════════════════════════════════════════════════
# Property 8: 非标准尺寸检测
# ══════════════════════════════════════════════════════════════


class TestNonStandardSizeDetection:
    """
    **Feature: lut-merge, Property 8: 非标准尺寸检测**
    **Validates: Requirements 5.4, 6.2**
    """

    def test_npz_detected_as_merged(self):
        """A .npz LUT file is detected as 'Merged' by converter's detect_lut_color_mode."""
        from core.converter import detect_lut_color_mode

        rgb = rgb_array(500)
        stacks = stack_array(500)
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "merged.npz")
            np.savez(path, rgb=rgb, stacks=stacks)
            result = detect_lut_color_mode(path)
            assert result == "Merged", f"Expected 'Merged' for .npz, got {result}"

    @given(size=non_standard_sizes.filter(lambda x: x > 35 and (x < 900 or x > 2800)))
    @settings(max_examples=100)
    def test_non_standard_npy_detected_as_merged(self, size):
        """For any .npy with non-standard color count (outside known ranges),
        detect_lut_color_mode returns 'Merged'."""
        from core.converter import detect_lut_color_mode

        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "test.npy")
            np.save(path, rgb_array(size))
            result = detect_lut_color_mode(path)
            assert result == "Merged", f"Expected 'Merged' for non-standard size {size}, got {result}"
