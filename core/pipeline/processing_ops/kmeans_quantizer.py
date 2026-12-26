"""CAM16-UCS quantization with real-pixel or LUT-constrained representatives."""

from threading import Lock

import cv2
import numpy as np
from scipy.spatial import KDTree

from core.pipeline.processing_ops.color_histogram import (
    RGB_LOOKUP_BLOCK_PIXELS, count_visible_rgb, pack_rgb24,
)
from core.color_science import cam16_ucs_to_srgb, srgb_to_cam16_ucs

# At most four exact input snapshots; no digest or caller identity is needed.
_kmeans_cache: list[tuple[tuple, tuple[np.ndarray, ...], np.ndarray]] = []
_KMEANS_CACHE_MAX = 4
_cache_lock = Lock()


def _cached_quantization(parameters: tuple, arrays: tuple[np.ndarray, ...]) -> np.ndarray | None:
    with _cache_lock:
        entries = tuple(_kmeans_cache)
    for stored_parameters, snapshots, result in entries:
        if stored_parameters == parameters and all(
            current.dtype == saved.dtype and np.array_equal(current, saved)
            for current, saved in zip(arrays, snapshots, strict=True)
        ):
            return result.copy()
    return None


def _store_quantization(parameters: tuple, arrays: tuple[np.ndarray, ...], result: np.ndarray) -> None:
    # NumPy can release the GIL during copies. Only publish complete entries
    # and keep the eviction and insertion in one critical section.
    entry = (parameters, tuple(array.copy() for array in arrays), result.copy())
    with _cache_lock:
        if len(_kmeans_cache) >= _KMEANS_CACHE_MAX:
            del _kmeans_cache[0]
        _kmeans_cache.append(entry)


KMEANS_PIXEL_THRESHOLD = 500_000


def _stratified_sample_indices(
    population_size: int,
    sample_size: int,
    seed: int,
) -> np.ndarray:
    """Return one reproducible random index from each contiguous stratum."""

    boundaries = np.linspace(
        0,
        population_size,
        num=sample_size + 1,
        dtype=np.int64,
    )
    widths = np.diff(boundaries)
    rng = np.random.default_rng(seed)
    offsets = rng.integers(0, widths, dtype=np.int64)
    boundaries[:-1] += offsets
    return boundaries[:-1]


def _histogram(pixels: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Sort visible RGB triples once and retain frequencies and pixel membership."""
    flat = pixels.reshape(-1, 3)
    if len(flat) > RGB_LOOKUP_BLOCK_PIXELS:
        # Bound sorting and lookup scratch space on large images.
        image = pixels.reshape(1, -1, 3) if pixels.ndim == 2 else pixels
        colors, counts = count_visible_rgb(image, np.broadcast_to(True, image.shape[:2]))
        keys = pack_rgb24(colors)
        inverse = np.empty(len(flat), dtype=np.int32)
        for start in range(0, len(flat), RGB_LOOKUP_BLOCK_PIXELS):
            block = flat[start:start + RGB_LOOKUP_BLOCK_PIXELS]
            inverse[start:start + len(block)] = np.searchsorted(keys, pack_rgb24(block))
        return colors, inverse, counts
    keys, inverse, counts = np.unique(pack_rgb24(flat), return_inverse=True, return_counts=True)
    colors = np.column_stack((keys >> 16, keys >> 8, keys)).astype(np.uint8)
    return colors, inverse.reshape(-1), counts


def _training_budget(k: int) -> int:
    return max(2 * k, min(KMEANS_PIXEL_THRESHOLD, 32768 if k <= 256 else 65536))


def _training_indices(
    points: np.ndarray, counts: np.ndarray, k: int, seed: int
) -> np.ndarray:
    """Mix frequency strata with distinct colors and chromatic extrema.

    Packed RGB order makes the strata independent of spatial periodicity.
    The distinct stratum alone provides at least K samples even when one
    background dominates. Reserve each hue's most colorful point for thin
    strokes that could otherwise disappear from both samples.
    """
    total = int(counts.sum())
    budget = _training_budget(k)
    if total <= budget:
        return np.repeat(np.arange(len(counts)), counts)
    distinct = min(len(points), max(k, budget // 4))
    unique_sample = _stratified_sample_indices(len(points), distinct, seed)
    ranks = _stratified_sample_indices(total, budget - distinct, seed + 1)
    weighted = np.searchsorted(counts.cumsum(), ranks, side="right")
    if k < 64:
        return np.concatenate((unique_sample, weighted))
    return np.concatenate((_hue_extrema(points), unique_sample, weighted))


def _hue_extrema(points: np.ndarray) -> np.ndarray:
    a, b = points[:, 1:].T
    hue = np.floor(np.arctan2(b, a) * (32 / np.pi)).astype(int) % 64
    chroma_sq = a * a + b * b
    peaks = np.zeros(64)
    np.maximum.at(peaks, hue, chroma_sq)
    candidates = np.flatnonzero(chroma_sq == peaks[hue])
    return candidates[np.unique(hue[candidates], return_index=True)[1]]


def _cluster_means(
    points: np.ndarray, labels: np.ndarray, centers: np.ndarray, weights: np.ndarray | None = None
) -> np.ndarray:
    """Compute all occupied centroids together, leaving empty centers stable."""
    k = len(centers)
    sizes = np.bincount(labels, weights=weights, minlength=k)
    sums = np.column_stack([
        np.bincount(labels, weights=channel if weights is None else channel * weights, minlength=k)
        for channel in points.T
    ])
    return np.divide(sums, sizes[:, None], out=centers.copy(), where=sizes[:, None] > 0)


def _fit_centers(points: np.ndarray, counts: np.ndarray, k: int, seed: int) -> np.ndarray:
    if k == 1:
        return np.average(points, axis=0, weights=counts)[None, :]
    total = int(counts.sum())
    base_size = min(total, _training_budget(k))
    indices = _training_indices(points, counts, k, seed)
    eps = 0.15 if base_size < total else 0.05
    if k <= 256:
        # Scale the boost by the pixel share outside the K most frequent
        # colors. A few stray pixels on an otherwise complete flat palette
        # get negligible weight, while repeated blocks can still need many
        # more than K colors. Partition only the visible frequency histogram.
        tail_pixels = total - int(np.partition(counts, -k)[-k:].sum())
        boost_budget = base_size * tail_pixels // total
        if boost_budget >= max(64, 8 * k):
            # A single draw of a saturated stroke can still be swallowed by
            # the background during Lloyd updates. Boost only the upper 1%
            # chroma tail, at most 1/64 of training and 1/8 of an average
            # cluster per hue. Full-resolution representatives stay unbiased.
            # Apply the same protection to full and sampled inputs. Exclude
            # prepended hue extrema from the percentile and weight budget.
            extrema = indices[:-base_size] if len(indices) > base_size else _hue_extrema(points)
            sample_ab = points[indices[-base_size:], 1:]
            cutoff = np.percentile(np.linalg.norm(sample_ab, axis=1), 99)
            peaks = extrema[np.linalg.norm(points[extrema, 1:], axis=1) > cutoff]
            if peaks.size:
                repeats = boost_budget // max(64 * len(peaks), 8 * k)
                indices = np.concatenate((indices, np.tile(peaks, repeats)))
        criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_MAX_ITER, 50, eps)
        cv2.setRNGSeed(seed)
        _, _, centers = cv2.kmeans(
            points[indices].astype(np.float32), k, None, criteria,
            2 if k >= 64 else 5, cv2.KMEANS_PP_CENTERS,
        )
        return centers.astype(np.float64)

    # Dense OpenCV assignment becomes expensive up to K=8192. Use one
    # stratified start and Lloyd updates on a weighted sample instead.
    rows, weights = np.unique(indices, return_counts=True)
    work = points[rows]
    extrema = _hue_extrema(work)
    available = np.ones(len(work), dtype=bool)
    available[extrema] = False
    other = np.flatnonzero(available)
    initial = _stratified_sample_indices(len(other), k - len(extrema), seed)
    centers = work[np.concatenate((extrema, other[initial]))]
    for _ in range(20):
        _, labels = KDTree(centers).query(work)
        updated = _cluster_means(work, labels, centers, weights)
        shift = np.linalg.norm(updated - centers, axis=1).max()
        centers = updated
        if shift <= eps:
            break
    return centers


def _representatives(
    colors: np.ndarray, points: np.ndarray, counts: np.ndarray, centers: np.ndarray
) -> np.ndarray:
    """Choose the closest actual member of each full-resolution cluster."""
    _, labels = KDTree(centers).query(points)
    means = _cluster_means(points, labels, centers, counts)
    diff = points - means[labels]
    distances = np.einsum("ij,ij->i", diff, diff)
    minima = np.full(len(centers), np.inf)
    np.minimum.at(minima, labels, distances)
    # Equal-weight pairs straddle their midpoint. Roundoff in the two
    # squared distances must not change the sorted RGB tie-break.
    candidates = np.flatnonzero(np.isclose(distances, minima[labels], rtol=1e-12, atol=1e-12))
    chosen = np.full(len(centers), len(colors))
    np.minimum.at(chosen, labels[candidates], candidates)
    empty = chosen == len(colors)
    palette = np.empty((len(centers), 3), dtype=np.uint8)
    palette[~empty] = colors[chosen[~empty]]
    if empty.any():
        palette[empty] = cam16_ucs_to_srgb(centers[empty])
    return palette[labels]


def _seed_lut_rows(
    lut_ucs: np.ndarray, counts: np.ndarray, k: int, rng: np.random.Generator
) -> np.ndarray:
    """Weighted K-Means++ with one incremental O(L) update per center."""
    rows = np.empty(k, dtype=np.intp)
    min_dist_sq = np.full(len(lut_ucs), np.inf)
    weights = counts
    for i in range(k):
        cumulative = weights.cumsum()
        if cumulative[-1] <= 0:
            return rows[:i]
        row = np.searchsorted(cumulative, rng.random() * cumulative[-1], side="right")
        rows[i] = row
        diff = lut_ucs - lut_ucs[row]
        np.minimum(min_dist_sq, np.einsum("ij,ij->i", diff, diff), out=min_dist_sq)
        weights = counts * min_dist_sq
    return rows


def _lut_constrained_quantize(
    rgb: np.ndarray,
    n_colors: int,
    seed: int,
    *,
    lut_ucs: np.ndarray,
    lut_rgb: np.ndarray,
) -> np.ndarray:
    k = min(n_colors, len(lut_ucs))
    if not rgb.size or k <= 0:
        return rgb.copy()
    key = ("lut", k, seed, KMEANS_PIXEL_THRESHOLD)
    arrays = (rgb, lut_ucs, lut_rgb)
    cached = _cached_quantization(key, arrays)
    if cached is not None:
        return cached

    # The supplied tree's metric and tie-breaking are not authoritative.
    tree = KDTree(lut_ucs)
    colors, inverse, counts = _histogram(rgb)
    points = srgb_to_cam16_ucs(colors)
    if k == 1:
        # With one cluster the full weighted mean is exact and cheaper than
        # sampling or assigning individual pixels to the complete LUT.
        _, row = tree.query(np.average(points, axis=0, weights=counts))
        result = np.broadcast_to(lut_rgb[row], rgb.shape).copy()
        _store_quantization(key, arrays, result)
        return result
    _, nearest = tree.query(points)
    frequencies = np.bincount(nearest, weights=counts, minlength=len(lut_ucs))
    if np.count_nonzero(frequencies) > k:
        sample = _training_indices(points, counts, k, seed)
        indices, weights = np.unique(sample, return_counts=True)
        work = points[indices]
        rng = np.random.default_rng(seed)
        best_sse = np.inf
        for _ in range(1 if k >= 256 else 3):
            rows = _seed_lut_rows(lut_ucs, frequencies, k, rng)
            for _ in range(20):
                centers = lut_ucs[rows]
                _, labels = KDTree(centers).query(work)
                means = _cluster_means(work, labels, centers, weights)
                _, updated = tree.query(means)
                # Keep row identity for ties and avoid duplicate centers.
                unchanged = np.all(lut_ucs[updated] == centers, axis=1)
                updated[unchanged] = rows[unchanged]
                updated = np.unique(updated)
                if np.array_equal(rows, updated):
                    break
                rows = updated
            distances, _ = KDTree(lut_ucs[rows]).query(work)
            sse = np.sum(weights * distances**2)
            if sse < best_sse:
                best_sse = sse
                best_rows = rows
        _, labels = KDTree(lut_ucs[best_rows]).query(points)
        nearest = best_rows[labels]
    result = lut_rgb[nearest][inverse].reshape(rgb.shape)
    _store_quantization(key, arrays, result)
    return result


def quantize_colors(
    rgb: np.ndarray,
    n_colors: int,
    seed: int = 42,
    *,
    mask: np.ndarray | None = None,
    skip_post_blur: bool = False,
    lut_ucs: np.ndarray | None = None,
    lut_rgb: np.ndarray | None = None,
    lut_tree: KDTree | None = None,
    use_lut_constrained: bool = False,
    lut_fingerprint: str | None = None,
) -> np.ndarray:
    """Quantize visible byte sRGB in CAM16-UCS, preserving unselected RGB.

    Cache identity uses actual pixels and LUT rows. Legacy blur and fingerprint
    arguments remain no-ops. The canonical tree is rebuilt from LUT coordinates.
    """
    if mask is not None:
        mask = np.asarray(mask, dtype=bool)
        if mask.shape != rgb.shape[:2]:
            raise ValueError(f"mask shape {mask.shape} does not match RGB shape {rgb.shape[:2]}")
        if mask.all():
            mask = None
    pixels = rgb.reshape(-1, 3) if mask is None else rgb[mask]
    if not len(pixels):
        return rgb.copy()
    if use_lut_constrained and lut_ucs is not None and lut_ucs.size and lut_rgb is not None:
        selected = rgb if mask is None else pixels.reshape(1, -1, 3)
        mapped = _lut_constrained_quantize(
            selected, n_colors, seed, lut_ucs=lut_ucs, lut_rgb=lut_rgb
        )
        if mask is None:
            return mapped
        result = rgb.copy()
        result[mask] = mapped.reshape(-1, 3)
        return result

    k = max(1, min(n_colors, len(pixels)))
    key = ("ucs", k, seed, KMEANS_PIXEL_THRESHOLD, rgb.shape, mask is not None)
    arrays = (rgb,) if mask is None else (pixels, mask)
    cached = _cached_quantization(key, arrays)
    if cached is not None:
        if mask is not None:
            cached[~mask] = rgb[~mask]
        return cached
    colors, inverse, counts = _histogram(rgb if mask is None else pixels)
    if len(colors) <= k:
        return rgb.copy()
    points = srgb_to_cam16_ucs(colors)
    centers = _fit_centers(points, counts, k, seed)
    mapped = _representatives(colors, points, counts, centers)[inverse]
    if mask is None:
        result = mapped.reshape(rgb.shape)
    else:
        result = rgb.copy()
        result[mask] = mapped
    _store_quantization(key, arrays, result)
    return result
