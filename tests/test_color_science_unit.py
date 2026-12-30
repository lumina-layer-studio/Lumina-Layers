"""Numerical contracts for the shared color pipeline."""

from concurrent.futures import ThreadPoolExecutor
import warnings

import numpy as np
import pytest

from core.color_science import (
    Cam16ColorIndex,
    cam16_ucs_to_lch,
    cam16_ucs_to_srgb,
    decode_opencv_lab_to_std_lab,
    delta_e00,
    exact_cam16_ucs_best_indices,
    lab_to_cam16_ucs,
    relative_xyz_to_cam16_ucs,
    relative_xyz_to_xyz_d65_10deg,
    rgb_to_lab,
    srgb_to_cam16_ucs,
    srgb_to_linear,
    xyz_to_lab,
)
from core.color_science import cam16_ucs as cam
from core.color_science.spaces import D65_2_WHITE_XYZ, linear_srgb_to_xyz_2deg


@pytest.mark.parametrize("dtype", [np.int32, np.int64, np.uint16, bool, list])
def test_only_byte_or_floating_srgb_is_accepted(dtype: type) -> None:
    red = [255, 0, 0]
    with pytest.raises(TypeError, match="uint8"):
        srgb_to_linear(red if dtype is list else np.array(red, dtype=dtype))
    np.testing.assert_equal(srgb_to_linear(np.array(red, dtype=np.uint8)), [1, 0, 0])
    np.testing.assert_equal(srgb_to_linear([1.0, 0.0, 0.0]), [1, 0, 0])


def test_explicit_xyz_white_scales_compose_with_lab() -> None:
    relative = np.array([[1, 1, 1], [0.4, 0.2, 0.7]])
    unit = relative_xyz_to_xyz_d65_10deg(relative, yw=1)
    cam_xyz = relative_xyz_to_xyz_d65_10deg(relative, yw=100)
    np.testing.assert_allclose(cam_xyz, unit * 100)
    np.testing.assert_allclose(
        xyz_to_lab(unit), xyz_to_lab(cam_xyz, yw=100), atol=1e-12
    )
    np.testing.assert_allclose(xyz_to_lab(cam_xyz, yw=100)[0], [100, 0, 0], atol=1e-12)
    with pytest.raises(ValueError, match="yw=100"):
        xyz_to_lab(relative_xyz_to_xyz_d65_10deg(np.ones(3)))
    with pytest.raises(ValueError, match="yw"):
        xyz_to_lab(unit, yw=255)


def test_three_routes_agree_across_chunk_boundary() -> None:
    gray = np.repeat(np.arange(256, dtype=np.uint8)[:, None], 3, axis=1)
    random = np.random.default_rng(1).integers(256, size=(140000, 3), dtype=np.uint8)
    rgb = np.vstack([gray, random])
    direct = srgb_to_cam16_ucs(rgb)
    np.testing.assert_equal(direct[:256, 1:], 0)
    relative = linear_srgb_to_xyz_2deg(srgb_to_linear(rgb)) / D65_2_WHITE_XYZ
    for other in (
        lab_to_cam16_ucs(rgb_to_lab(rgb)),
        relative_xyz_to_cam16_ucs(relative),
        srgb_to_cam16_ucs(rgb, prefer_numba=False),
    ):
        np.testing.assert_allclose(other, direct, rtol=0, atol=1e-9)
    np.testing.assert_array_equal(cam16_ucs_to_srgb(direct), rgb)


def test_entire_byte_cube_round_trip() -> None:
    gb = np.indices((256, 256), dtype=np.uint8)
    rgb = np.empty((4, 256, 256, 3), dtype=np.uint8)
    rgb[..., 1:] = np.moveaxis(gb, 0, -1)
    for start in range(0, 256, 4):
        rgb[..., 0] = np.arange(start, start + 4)[:, None, None]
        np.testing.assert_array_equal(cam16_ucs_to_srgb(srgb_to_cam16_ucs(rgb)), rgb)


def test_gamut_mapping_preserves_hue() -> None:
    rgb = np.array(
        [[255, 0, 0], [0, 255, 0], [0, 0, 255], [255, 255, 0]], dtype=np.uint8
    )
    ucs = srgb_to_cam16_ucs(rgb)
    for delta in [-15, 15]:
        shifted = ucs + [delta, 0, 0]
        output = cam16_ucs_to_srgb(shifted)
        mapped = srgb_to_cam16_ucs(output)
        dh = cam16_ucs_to_lch(mapped)[:, 2] - cam16_ucs_to_lch(ucs)[:, 2]
        valid = (shifted[:, 0] > 0) & (shifted[:, 0] < 100)
        assert np.max(abs((dh[valid] + 180) % 360 - 180)) < 3
        np.testing.assert_equal(output[shifted[:, 0] >= 100], 255)
        np.testing.assert_allclose(mapped[valid, 0], shifted[valid, 0], atol=0.2)
        assert np.all(
            np.linalg.norm(mapped[:, 1:], axis=1) < np.linalg.norm(ucs[:, 1:], axis=1)
        )


def test_highlights_saturate_without_lightness_reversal() -> None:
    jp = np.array([97, 98, 99, 99.9, 100, 100.001, 110, 243])
    for a, b in [(0.01, 0), (30, -45), (-30, 80)]:
        ucs = np.column_stack((jp, np.full_like(jp, a), np.full_like(jp, b)))
        output = cam16_ucs_to_srgb(ucs)
        np.testing.assert_equal(output[jp >= 100], 255)
        assert np.all(np.diff(srgb_to_cam16_ucs(output)[:, 0]) >= 0)


def test_inverse_extremes_and_neutral_hue() -> None:
    maximum = np.finfo(float).max
    samples = np.array(
        [
            [1.7 / 0.007, maximum, -maximum],
            [0, 1, 1],
            [-1, 0, 0],
            [50, -100, -100],
            [1e-20, 1e9, 0],
            [50, 0, 0],
            [np.nan, 0, 0],
            [50, np.inf, 1],
            [-np.inf, 1, 0],
            [maximum, 0, 0],
        ]
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        rgb = cam16_ucs_to_srgb(samples)
        assert rgb.dtype == np.uint8
        assert not rgb[[1, 2, 4, 6, 7, 8]].any()
        assert (rgb[-1] == 255).all()
        assert cam16_ucs_to_srgb(np.empty((2, 0, 3))).shape == (2, 0, 3)
    h = cam16_ucs_to_lch([[50, -1e-13, 0], [50, 1, -1e-20], [50, 0, -1]])[:, 2]
    np.testing.assert_equal(h, [0, 0, 270])


def test_numba_real_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("numba")
    rgb = np.array([[5, 29, 80], [248, 40, 50]], dtype=np.uint8)
    expected = srgb_to_cam16_ucs(rgb, prefer_numba=False)

    def fail(*args: object, **kwargs: object) -> None:
        pytest.fail("unexpected NumPy fallback")

    monkeypatch.setattr(cam, "_xyz_to_cam16_ucs_numpy_chunk", fail)
    actual = srgb_to_cam16_ucs(rgb)
    np.testing.assert_allclose(actual, expected, atol=1e-10)
    assert cam._xyz_to_cam16_ucs_numba_block.nopython_signatures
    monkeypatch.setattr(cam, "_squared_distances", fail)
    assert Cam16ColorIndex(actual).query(actual)[0].tolist() == [0, 1]
    assert cam._exact_cam16_ucs_numba_kernel.nopython_signatures


@pytest.mark.parametrize(
    "count,source,dtype",
    [
        (8192, np.float32, np.float64),
        (8193, np.float32, np.float32),
        (8193, np.float64, np.float64),
    ],
)
def test_index_threads_and_precision(count: int, source: type, dtype: type) -> None:
    values = np.random.default_rng(42).random((count, 3)).astype(source)
    targets = values[:16].copy()
    values[-1] = values[0]
    index = Cam16ColorIndex(values)
    values[:] = 0
    assert index.candidates.dtype == dtype
    with ThreadPoolExecutor(4) as pool:
        for indices, distances in pool.map(index.query, [targets] * 8):
            np.testing.assert_equal(indices, np.arange(16))
            np.testing.assert_equal(distances, 0)


@pytest.mark.parametrize("prefer_numba", [False, True])
def test_permuted_components_are_ties(prefer_numba: bool) -> None:
    targets = np.zeros((1, 3))
    candidates = np.array([[1, 1.3, 3], [1, 3, 1.3]])
    indices, distances = exact_cam16_ucs_best_indices(
        targets, candidates, prefer_numba=prefer_numba
    )
    np.testing.assert_equal(indices, [0])
    np.testing.assert_allclose(distances, [np.sqrt(11.69)])
    large = np.full((8193, 3), 10.0)
    large[[0, 2048, 8192]] = candidates[[0, 1, 1]]
    np.testing.assert_equal(Cam16ColorIndex(large).query(targets)[0], [0])


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_direct_search_rejects_nonfinite_inputs(bad: float) -> None:
    valid = np.zeros((1, 3))
    invalid = np.array([[1, 2, bad]])
    for targets, candidates in [(valid, invalid), (invalid, valid)]:
        with pytest.raises(ValueError, match="finite"):
            exact_cam16_ucs_best_indices(targets, candidates)


def test_numpy_ties_across_both_chunk_axes() -> None:
    targets = np.zeros((65537, 3))
    candidates = np.ones((9, 3))
    candidates[0] = [-1, 0, 0]
    candidates[-1] = [1, 0, 0]
    indices, distances = Cam16ColorIndex(candidates).query(targets, prefer_numba=False)
    np.testing.assert_equal(indices, 0)
    np.testing.assert_equal(distances, 1)

    # The second block lowers the rounded distance by one ulp.
    candidates[:] = 10
    candidates[0] = [1, 1.3, 3]
    candidates[-1] = [1, 3, 1.3]
    indices, _ = Cam16ColorIndex(candidates).query(targets, prefer_numba=False)
    np.testing.assert_equal(indices, 0)


def test_cache_decoding() -> None:
    lab = np.array([[0, 0, 0], [100, 12, -28]], dtype=float)
    np.testing.assert_equal(decode_opencv_lab_to_std_lab(lab), lab)
    np.testing.assert_equal(
        decode_opencv_lab_to_std_lab(
            np.array([[0, 128, 128], [255, 140, 100]], np.uint8)
        ),
        lab,
    )


def test_sharma_2005() -> None:
    # https://hajim.rochester.edu/ece/sites/gsharma/ciede2000/dataNprograms/ciede2000testdata.txt
    samples = np.array(
        [
            [50, 2.6772, -79.7751, 50, 0, -82.7485, 2.0425],
            [50, 3.1571, -77.2803, 50, 0, -82.7485, 2.8615],
            [50, 2.8361, -74.02, 50, 0, -82.7485, 3.4412],
            [50, -1.3802, -84.2814, 50, 0, -82.7485, 1],
            [50, -1.1848, -84.8006, 50, 0, -82.7485, 1],
            [50, -0.9009, -85.5211, 50, 0, -82.7485, 1],
            [50, 0, 0, 50, -1, 2, 2.3669],
            [50, -1, 2, 50, 0, 0, 2.3669],
            [50, 2.49, -0.001, 50, -2.49, 0.0009, 7.1792],
            [50, 2.49, -0.001, 50, -2.49, 0.001, 7.1792],
            [50, 2.49, -0.001, 50, -2.49, 0.0011, 7.2195],
            [50, 2.49, -0.001, 50, -2.49, 0.0012, 7.2195],
            [50, -0.001, 2.49, 50, 0.0009, -2.49, 4.8045],
            [50, -0.001, 2.49, 50, 0.001, -2.49, 4.8045],
            [50, -0.001, 2.49, 50, 0.0011, -2.49, 4.7461],
            [50, 2.5, 0, 50, 0, -2.5, 4.3065],
            [50, 2.5, 0, 73, 25, -18, 27.1492],
            [50, 2.5, 0, 61, -5, 29, 22.8977],
            [50, 2.5, 0, 56, -27, -3, 31.903],
            [50, 2.5, 0, 58, 24, 15, 19.4535],
            [50, 2.5, 0, 50, 3.1736, 0.5854, 1],
            [50, 2.5, 0, 50, 3.2972, 0, 1],
            [50, 2.5, 0, 50, 1.8634, 0.5757, 1],
            [50, 2.5, 0, 50, 3.2592, 0.335, 1],
            [60.2574, -34.0099, 36.2677, 60.4626, -34.1751, 39.4387, 1.2644],
            [63.0109, -31.0961, -5.8663, 62.8187, -29.7946, -4.0864, 1.263],
            [61.2901, 3.7196, -5.3901, 61.4292, 2.248, -4.962, 1.8731],
            [35.0831, -44.1164, 3.7933, 35.0232, -40.0716, 1.5901, 1.8645],
            [22.7233, 20.0904, -46.694, 23.0331, 14.973, -42.5619, 2.0373],
            [36.4612, 47.858, 18.3852, 36.2715, 50.5065, 21.2231, 1.4146],
            [90.8027, -2.0831, 1.441, 91.1528, -1.6435, 0.0447, 1.4441],
            [90.9257, -0.5406, -0.9208, 88.6381, -0.8985, -0.7239, 1.5381],
            [6.7747, -0.2908, -2.4247, 5.8714, -0.0985, -2.2286, 0.6377],
            [2.0776, 0.0795, -1.135, 0.9033, -0.0636, -0.5514, 0.9082],
        ]
    )
    for a, b in [(samples[:, :3], samples[:, 3:6]), (samples[:, 3:6], samples[:, :3])]:
        np.testing.assert_allclose(delta_e00(a, b), samples[:, 6], atol=5e-5, rtol=0)


def test_custom_recipe_dialog_golden_distances() -> None:
    """Keep frontend missing-primary choices aligned with backend D65/10 degree UCS."""
    palette = np.array([[255, 212, 0], [229, 57, 53], [245, 245, 245], [67, 160, 71]], np.uint8)
    yellow, red, white, green = srgb_to_cam16_ucs(palette, prefer_numba=False)
    distances = [np.linalg.norm(a - b) for a, b in ((yellow, red), (yellow, white), (red, green))]
    np.testing.assert_allclose(
        distances, [56.55146421966593, 38.065789631495974, 69.26534690088405],
        rtol=0, atol=1e-9,
    )
