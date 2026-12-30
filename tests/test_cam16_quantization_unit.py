"""Behavior at the OpenCV/large K boundary and on antialiased fills."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import numpy as np
import pytest
from PIL import Image

from core.color_science import srgb_to_cam16_ucs
from core.pipeline.p03_core_processing import _snap_svg_to_fill_palette
from core.pipeline.processing_ops import kmeans_quantizer as quantizer


@pytest.mark.parametrize("k", [1, 256, 257, 1024, 8192])
@pytest.mark.parametrize("masked", [True, False])
def test_thin_image_uses_real_visible_members_and_repeats_without_cache(
    k: int, masked: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quantizer, "KMEANS_PIXEL_THRESHOLD", 100)
    image = np.random.default_rng(7).integers(256, size=(1, 10000, 3), dtype=np.uint8)
    mask = np.ones(image.shape[:2], dtype=bool)
    if masked:
        mask[:, ::10] = False
    kwargs = dict(n_colors=k, mask=mask if masked else None, seed=32)
    out = quantizer.quantize_colors(image, **kwargs)
    quantizer._kmeans_cache.clear()
    np.testing.assert_array_equal(out, quantizer.quantize_colors(image, **kwargs))
    np.testing.assert_array_equal(out[~mask], image[~mask])
    palette = set(map(tuple, out[mask]))
    assert 1 <= len(palette) <= k
    assert palette <= set(map(tuple, image[mask]))
    if k == 1:
        points = srgb_to_cam16_ucs(image[mask])
        nearest = np.linalg.norm(points - points.mean(axis=0), axis=1).argmin()
        np.testing.assert_array_equal(out[mask][0], image[mask][nearest])


@pytest.mark.parametrize("width", [256, 32768, 32769])
def test_neutral_gradient_and_empty_selection(width: int) -> None:
    ramp = np.linspace(0, 255, width, dtype=np.uint8)
    image = np.repeat(ramp[None, :, None], 3, axis=2)
    empty = np.zeros(image.shape[:2], dtype=bool)
    np.testing.assert_array_equal(quantizer.quantize_colors(image, 1, mask=empty), image)
    np.testing.assert_array_equal(quantizer.quantize_colors(image, 257), image)
    out = quantizer.quantize_colors(image, 16)
    assert np.linalg.norm(srgb_to_cam16_ucs(out)[..., 1:], axis=-1).max() < 0.5


@pytest.mark.parametrize("k", [1, 256, 257, 1024])
def test_masked_lut_fits_repeat_with_duplicate_rows(k: int) -> None:
    rng = np.random.default_rng(13)
    lut = rng.integers(256, size=(1100, 3), dtype=np.uint8)
    lut[-1] = lut[0]
    image = lut.reshape(-1, 1, 3)
    mask = np.ones(image.shape[:2], bool)
    mask[::20] = False
    kwargs = dict(lut_ucs=srgb_to_cam16_ucs(lut), lut_rgb=lut, use_lut_constrained=True)
    out = quantizer.quantize_colors(image, k, mask=mask, **kwargs)
    quantizer._kmeans_cache.clear()
    np.testing.assert_array_equal(out, quantizer.quantize_colors(image, k, mask=mask, **kwargs))
    np.testing.assert_array_equal(out[~mask], image[~mask])
    palette = set(map(tuple, out[mask]))
    assert 1 <= len(palette) <= k
    assert palette <= set(map(tuple, lut))


@pytest.mark.parametrize("k", [48, 256, 257, 1024])
def test_rare_saturated_strokes_survive_frequency_sampling(k: int) -> None:
    image = np.random.default_rng(8).integers(100, 151, size=(320, 320, 3), dtype=np.uint8)
    image[12:15, 78] = [255, 0, 0]
    image[150, 201] = [0, 0, 255]
    out = quantizer.quantize_colors(image, k)
    np.testing.assert_array_equal(out[12:15, 78], image[12:15, 78])
    np.testing.assert_array_equal(out[150, 201], image[150, 201])


@pytest.mark.parametrize("seed", [8, 42])
@pytest.mark.parametrize(
    ("k", "width"),
    [(k, width) for k in (48, 64) for width in (32767, 32768, 32769)]
    + [(64, width) for width in (32831, 32832, 32833)],
)
def test_rare_colors_survive_across_training_budget(k: int, width: int, seed: int) -> None:
    # Keep the same image prefix across the budget and the former second
    # boundary caused by counting up to 64 extra hue extrema as samples.
    image = np.random.default_rng(8).integers(100, 151, (1, 34000, 3), dtype=np.uint8)
    image[0, 12:15] = [255, 0, 0]
    image[0, 150] = [0, 0, 255]
    image = image[:, :width]
    out = quantizer.quantize_colors(image, k, seed=seed)
    rare = [12, 13, 14, 150]
    np.testing.assert_array_equal(out[0, rare], image[0, rare])
    palette = set(map(tuple, out[0]))
    assert len(palette) <= k
    assert palette <= set(map(tuple, image[0]))
    quantizer._kmeans_cache.clear()
    np.testing.assert_array_equal(out, quantizer.quantize_colors(image, k, seed=seed))


def _flat_palette(k: int) -> np.ndarray:
    if k == 8:
        return np.linspace(15, 235, k, dtype=np.uint8)[:, None].repeat(3, axis=1)
    return np.random.default_rng(1).integers(0, 256, (k, 3), dtype=np.uint8)


@pytest.mark.parametrize("k", [47, 48, 49])
def test_thin_line_keeps_its_recipe_on_repeated_color_blocks(tmp_path: Path, k: int) -> None:
    from config import ModelingMode
    from core.image_processing import LuminaImageProcessor

    lut = Path(__file__).parent / "fixtures/lut_regression/bambulab_pla_basic_rybw.npy"
    processor = LuminaImageProcessor(str(lut), "4-Color")
    blocks = np.random.default_rng(8).integers(100, 151, (16, 24, 3), dtype=np.uint8)
    image = blocks.repeat(40, axis=0).repeat(40, axis=1)
    line = np.s_[2:38, 5]
    image[line] = [255, 0, 0]
    path = tmp_path / "line.png"
    Image.fromarray(image).save(path)
    result = processor.process_image(str(path), 96, ModelingMode.HIGH_FIDELITY, k)

    # Compare to solid red through the same LUT, including default cleanup.
    solid = tmp_path / "solid.png"
    Image.new("RGB", (8, 8), (255, 0, 0)).save(solid)
    control = processor.process_image(str(solid), 0.8, ModelingMode.HIGH_FIDELITY, k)
    red_recipe = control["material_matrix"][0, 0]
    assert red_recipe.tolist() == [1, 1, 2, 2, 2]
    np.testing.assert_array_equal(result["quantized_image"][line], image[line])
    assert np.all(result["material_matrix"][line] == red_recipe)


@pytest.mark.parametrize("k", [48, 64])
@pytest.mark.parametrize("multiple", [8, 16])
@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_equal_frequency_bands_do_not_gate_line_protection(
    k: int, multiple: int, offset: int
) -> None:
    # One distinct line color plus equally populated background colors on
    # either side of the former unique-count thresholds.
    n = multiple * k + offset
    colors = np.random.default_rng(8).integers(100, 151, (2 * n, 3), dtype=np.uint8)
    first = np.unique(colors, axis=0, return_index=True)[1]
    background = colors[np.sort(first)[: n - 1]].repeat(1600, axis=0)
    line = np.tile(np.array([255, 0, 0], dtype=np.uint8), (36, 1))
    image = np.concatenate((background, line))[None, :, :]
    out = quantizer.quantize_colors(image, k)
    np.testing.assert_array_equal(out[0, -len(line):], line)


@pytest.mark.parametrize(("k", "dots"), [(8, 1), (8, 6), (48, 1)])
def test_isolated_colors_do_not_displace_flat_recipes_after_cleanup(
    tmp_path: Path, k: int, dots: int
) -> None:
    from config import ModelingMode
    from core.image_processing import LuminaImageProcessor

    lut = Path(__file__).parent / "fixtures/lut_regression/bambulab_pla_basic_rybw.npy"
    processor = LuminaImageProcessor(str(lut), "4-Color")
    palette = _flat_palette(k)
    if k == 8:
        clean = palette[:, None, :].repeat(16, axis=0).repeat(192, axis=1)
    else:
        clean = palette.reshape(6, 8, 3).repeat(20, axis=0).repeat(24, axis=1)
    noisy = clean.copy()
    primaries = [
        (255, 0, 0), (0, 255, 0), (0, 0, 255),
        (255, 255, 0), (0, 255, 255), (255, 0, 255),
    ]
    noisy[0, : 2 * dots : 2] = primaries[:dots]

    def process(image: np.ndarray) -> dict:
        path = tmp_path / "blocks.png"
        Image.fromarray(image).save(path)
        return processor.process_image(str(path), 19.2, ModelingMode.HIGH_FIDELITY, k)

    control = process(clean)
    np.testing.assert_array_equal(control["quantized_image"], clean)
    result = process(noisy)
    unaffected = np.all(clean == noisy, axis=2)
    np.testing.assert_array_equal(result["quantized_image"][unaffected], clean[unaffected])
    np.testing.assert_array_equal(result["matched_rgb"], control["matched_rgb"])
    np.testing.assert_array_equal(result["material_matrix"], control["material_matrix"])


@pytest.mark.parametrize("k", [8, 48])
@pytest.mark.parametrize("width", [32767, 32768, 32769])
def test_flat_palette_rejects_outlier_across_training_budget(k: int, width: int) -> None:
    clean = _flat_palette(k)[np.arange(width) * k // width][None, :, :]
    noisy = clean.copy()
    noisy[0, 0] = [255, 0, 0]
    out = quantizer.quantize_colors(noisy, k)
    np.testing.assert_array_equal(out[:, 1:], clean[:, 1:])
    quantizer._kmeans_cache.clear()
    np.testing.assert_array_equal(out, quantizer.quantize_colors(noisy, k))


def test_lut_single_center_uses_full_visible_frequencies() -> None:
    image = np.zeros((1, 110000, 3), dtype=np.uint8)
    image[0, :10000] = np.random.default_rng(17).integers(180, 256, (10000, 3), dtype=np.uint8)
    image[0, 100000:] = 255
    mask = np.arange(image.shape[1])[None, :] < 100000
    lut = np.arange(256, dtype=np.uint8)[:, None].repeat(3, axis=1)
    ucs = srgb_to_cam16_ucs(lut)
    expected = lut[np.linalg.norm(ucs - srgb_to_cam16_ucs(image[mask]).mean(axis=0), axis=1).argmin()]
    out = quantizer.quantize_colors(
        image, 1, mask=mask, use_lut_constrained=True, lut_ucs=ucs, lut_rgb=lut
    )
    assert np.all(out[mask] == expected)
    np.testing.assert_array_equal(out[~mask], image[~mask])


def test_concurrent_quantization_keeps_cache_bounded() -> None:
    barrier = Barrier(8, timeout=10)

    class SimultaneousSnapshot(np.ndarray):
        def copy(self, order: str = "C") -> np.ndarray:
            # Hold all cache misses at the large input copy, which releases
            # the GIL on actual image-sized arrays.
            barrier.wait()
            return np.array(self, copy=True, order=order)

    lut = np.array([[0] * 3, [255] * 3], dtype=np.uint8)
    ucs = srgb_to_cam16_ucs(lut)

    def run(index: int) -> np.ndarray:
        image = np.full((2, 2, 3), index * 36, np.uint8).view(SimultaneousSnapshot)
        return quantizer.quantize_colors(
            image, 2, use_lut_constrained=True, lut_ucs=ucs, lut_rgb=lut
        )

    quantizer._kmeans_cache.clear()
    with ThreadPoolExecutor(max_workers=8) as pool:
        outputs = list(pool.map(run, range(8)))
    assert len(quantizer._kmeans_cache) <= 4
    assert np.all(outputs[0] == 0) and np.all(outputs[-1] == 255)


def test_svg_small_flat_fills_and_perceptual_edge_snap() -> None:
    image = np.zeros((200, 200, 3), dtype=np.uint8)
    image[:, 100:] = 255
    image[10:190, 4] = [0, 0, 255]
    image[12:14, 7:9] = [255, 0, 0]
    image[0, 100] = 120  # J' > 50, closer to black in encoded RGB
    out = _snap_svg_to_fill_palette(
        rgb_arr=image, mask_transparent=np.zeros(image.shape[:2], bool), quantize_budget=4
    )
    np.testing.assert_array_equal(out[0, 100], [255, 255, 255])
    np.testing.assert_array_equal(out[10:190, 4], image[10:190, 4])
    np.testing.assert_array_equal(out[12:14, 7:9], image[12:14, 7:9])


@pytest.mark.parametrize("mirror", [False, True])
def test_svg_diagonal_stroke_survives_but_parallel_aa_blend_snaps(mirror: bool) -> None:
    y, x = np.indices((200, 200))
    image = np.zeros((200, 200, 3), dtype=np.uint8)
    image[x > y] = 255
    image[x == y] = 120  # One-pixel AA transition between black and white.
    stroke = (x == y + 65) & (y < 100)
    image[stroke] = [255, 0, 0]
    if mirror:
        image = image[:, ::-1]
        stroke = stroke[:, ::-1]
    out = _snap_svg_to_fill_palette(
        rgb_arr=image, mask_transparent=np.zeros(image.shape[:2], bool), quantize_budget=8,
    )
    np.testing.assert_array_equal(out[stroke], image[stroke])
    assert np.unique(out.reshape(-1, 3), axis=0).shape[0] == 3
    assert not np.any(np.all(out == 120, axis=2))
