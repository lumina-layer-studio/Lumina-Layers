"""CAM16-UCS (D65/10°) hue-aware color matching and dark-chroma protection.

基于 CAM16-UCS (D65/10°) 感知均匀空间 ``(J', M', h)`` 的无状态色相保护与暗部无彩锁定引擎。

Design:
  - Pure stateless matching functions operate directly on caller-cached
    ``float32`` or ``float64`` CAM16-UCS arrays and ``cKDTree`` indices
    without copying large candidate tables or rebuilding full trees.
  - For 33M-scale material candidate tables, two lightweight auxiliary indices
    are built lazily in chunked passes:
      1. ``DarkAchromaticSubset`` — only dark near-neutral candidates
         (``J' < 63``, ``M' <= 9``), used for dark outline protection.
      2. ``CompactHuePool`` — perceptual-bucket deduplicated representatives
         preserving original row indices, preventing top-k gray crowding while
         keeping memory under a few megabytes. Normal exact matching
         (``hue_weight == 0``) never uses the compact pool, preserving all
         physical metamers.
  - Unified ``chroma_gate`` semantics:
      * ``chroma_gate > 0`` (default ``15.0``): dark pixels with
        ``M' <= chroma_gate`` enter dark achromatic protection; vivid dark
        pixels with ``M' > chroma_gate`` bypass dark locking and use normal
        hue-priority matching.
      * ``chroma_gate == 0``: disables the chroma bypass gate so *all*
        low-lightness pixels enter dark achromatic protection regardless of
        chroma.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree
from scipy.spatial.distance import cdist

from api.structured_logging import get_logger
from core.color_science import (
    cam16_ucs_to_lch,
    exact_cam16_ucs_best_indices,
    srgb_to_cam16_ucs,
)

log = get_logger(__name__)

# ---------------------------------------------------------------------------
# Calibrated CAM16-UCS (D65/10°) thresholds
# ---------------------------------------------------------------------------
# Empirically calibrated from legacy OpenCV-Lab thresholds (L in [0, 255]):
#   OpenCV L=128 (neutral) -> J' ~= 52.9  => DARK_FORCE_J = 53.0
#   OpenCV L=153 (neutral) -> J' ~= 63.0  => DARK_SUBSET_MAX_J = 63.0
#   OpenCV L=179 (neutral) -> J' ~= 73.2  => DARK_TRANSITION_J = 73.0
#   OpenCV C=8             -> M' ~= 8.2..9.2 => DARK_SUBSET_MAX_M = 9.0
#   OpenCV C=2             -> M' ~= 2.7   => NEUTRAL_CHROMA_MAX = 2.5
DARK_FORCE_J: float = 53.0
DARK_TRANSITION_J: float = 73.0
DARK_SUBSET_MAX_J: float = 63.0
DARK_SUBSET_MAX_M: float = 9.0
NEUTRAL_CHROMA_MAX: float = 2.5
DEFAULT_CHROMA_GATE: float = 15.0

_SCAN_CHUNK_ROWS: int = 524_288
_POOL_EXACT_ROW_LIMIT: int = 65_536
_DEFAULT_POOL_GRID_STEP: float = 1.0
_DEFAULT_DARK_DEDUP_GRID_STEP: float = 0.5
_FALLBACK_TARGET_BLOCK: int = 64


@dataclass(frozen=True)
class DarkAchromaticSubset:
    """Compact index of dark achromatic candidates (``J' < max_j, M' <= max_m``).

    暗部无彩候选子集索引，用于描边线等暗灰区域锁定到无彩暗色，避免偏红/偏蓝。
    """

    indices: np.ndarray
    ucs: np.ndarray
    tree: cKDTree | None


@dataclass(frozen=True)
class CompactHuePool:
    """Perceptual-bucket deduplicated representative pool for hue protection.

    色相保护专用紧凑代表池：对超大规模候选表按 CAM16-UCS 细网格去重并保留原始
    配方索引，避免 top-k 被大量灰白近重复行挤满，同时仅占用数 MB 内存。
    """

    indices: np.ndarray
    ucs: np.ndarray
    lch: np.ndarray
    tree: cKDTree | None


def circular_hue_diff(h1: np.ndarray | float, h2: np.ndarray | float) -> np.ndarray:
    """Circular angular distance in degrees within ``[0, 180]``.

    计算环形色相角差（度，范围 ``[0, 180]``），正确处理 ``359°/1°`` 回绕。
    """
    diff = np.abs(np.asarray(h1, dtype=np.float64) - np.asarray(h2, dtype=np.float64)) % 360.0
    return np.where(diff > 180.0, 360.0 - diff, diff)


def adaptive_hue_threshold(chroma: float) -> tuple[float, float]:
    """Adaptive ``(strict_deg, relaxed_deg)`` hue thresholds for CAM16-UCS ``M'``.

    根据 CAM16-UCS 彩度 ``M'`` 返回自适应色相角阈值 ``(严格, 宽松)``：
    高彩度严格约束，低彩度平滑放宽，近中性（``M' <= 2.5``）不约束色相角。
    """
    m = float(chroma)
    if m > 13.5:
        return 20.0, 45.0
    if m > 8.5:
        return 25.0, 50.0
    if m > 5.5:
        return 30.0, 55.0
    if m > NEUTRAL_CHROMA_MAX:
        return 50.0, 80.0
    return 999.0, 999.0


def adaptive_hue_threshold_vec(chroma_arr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized adaptive hue thresholds ``(strict_deg, relaxed_deg)`` for ``M'``."""
    m = np.asarray(chroma_arr, dtype=np.float64)
    conditions = [m > 13.5, m > 8.5, m > 5.5, m > NEUTRAL_CHROMA_MAX]
    strict = np.select(conditions, [20.0, 25.0, 30.0, 50.0], default=999.0)
    relaxed = np.select(conditions, [45.0, 50.0, 55.0, 80.0], default=999.0)
    return strict, relaxed


def _pack_ucs_grid_keys(ucs_chunk: np.ndarray, inv_step: float) -> np.ndarray:
    """Pack quantized CAM16-UCS coordinates into deterministic ``int64`` bucket keys."""
    def quantize(axis: np.ndarray) -> np.ndarray:
        scaled = np.rint(axis.astype(np.float64, copy=False) * inv_step)
        return np.clip(scaled + 1_048_576.0, 0, 2_097_151).astype(np.int64)

    qj, qa, qb = (quantize(axis) for axis in ucs_chunk.T)
    return (qj << 42) | (qa << 21) | qb


def _deduplicate_ucs_indices(
    candidate_ucs: np.ndarray,
    *,
    grid_step: float,
    subset_indices: np.ndarray | None = None,
) -> np.ndarray:
    """Return sorted original row indices keeping one representative per UCS cell.

    Streams in fixed-size chunks so even 33M-row ``float32`` arrays never allocate
    large temporary copies.
    """
    if not grid_step > 0:
        raise ValueError("grid_step must be positive")
    inv_step = 1.0 / float(grid_step)
    total = len(candidate_ucs) if subset_indices is None else len(subset_indices)
    if total == 0:
        return np.empty((0,), dtype=np.intp)

    acc_keys: list[np.ndarray] = []
    acc_indices: list[np.ndarray] = []
    acc_count = 0

    def _compact() -> None:
        nonlocal acc_keys, acc_indices, acc_count
        if len(acc_keys) <= 1:
            return
        merged_keys = np.concatenate(acc_keys)
        merged_idx = np.concatenate(acc_indices)
        uniq_keys, first_pos = np.unique(merged_keys, return_index=True)
        acc_keys = [uniq_keys]
        acc_indices = [merged_idx[first_pos]]
        acc_count = len(uniq_keys)

    for start in range(0, total, _SCAN_CHUNK_ROWS):
        end = min(start + _SCAN_CHUNK_ROWS, total)
        if subset_indices is None:
            chunk = candidate_ucs[start:end]
            global_idx = np.arange(start, end, dtype=np.intp)
        else:
            global_idx = subset_indices[start:end]
            chunk = candidate_ucs[global_idx]
        keys = _pack_ucs_grid_keys(chunk, inv_step)
        uniq_keys, first_pos = np.unique(keys, return_index=True)
        acc_keys.append(uniq_keys)
        acc_indices.append(global_idx[first_pos])
        acc_count += len(uniq_keys)
        if acc_count >= _SCAN_CHUNK_ROWS:
            _compact()

    _compact()
    selected = acc_indices[0] if acc_indices else np.empty((0,), dtype=np.intp)
    return np.sort(selected.astype(np.intp, copy=False))


def build_dark_achromatic_subset(
    candidate_ucs: np.ndarray,
    *,
    max_j: float = DARK_SUBSET_MAX_J,
    max_m: float = DARK_SUBSET_MAX_M,
    dedup_grid_step: float = _DEFAULT_DARK_DEDUP_GRID_STEP,
    max_exact_rows: int = _POOL_EXACT_ROW_LIMIT,
) -> DarkAchromaticSubset:
    """Build a compact dark achromatic index without copying full candidate tables.

    Args:
        candidate_ucs: ``(K, 3)`` ``float32`` or ``float64`` CAM16-UCS array.
        max_j: Upper bound on ``J'`` (exclusive).
        max_m: Upper bound on ``M'`` (inclusive).
        dedup_grid_step: Grid spacing used when the dark subset exceeds
            ``max_exact_rows``.
        max_exact_rows: Keep all dark rows verbatim up to this size.
    """
    candidates = np.asarray(candidate_ucs)
    if candidates.ndim != 2 or candidates.shape[1] != 3:
        raise ValueError(f"candidate_ucs must have shape (K, 3), got {candidates.shape}")

    out_dtype = np.float32 if candidates.dtype == np.float32 else np.float64
    total = candidates.shape[0]
    if total == 0:
        return DarkAchromaticSubset(
            indices=np.empty((0,), dtype=np.intp),
            ucs=np.empty((0, 3), dtype=out_dtype),
            tree=None,
        )

    max_m_sq = float(max_m) * float(max_m)
    chunks: list[np.ndarray] = []
    for start in range(0, total, _SCAN_CHUNK_ROWS):
        end = min(start + _SCAN_CHUNK_ROWS, total)
        part = candidates[start:end]
        j = part[:, 0]
        a = part[:, 1]
        b = part[:, 2]
        mask = (j < max_j) & ((a * a + b * b) <= max_m_sq)
        local_idx = np.flatnonzero(mask)
        if local_idx.size:
            chunks.append((local_idx + start).astype(np.intp, copy=False))

    if not chunks:
        return DarkAchromaticSubset(
            indices=np.empty((0,), dtype=np.intp),
            ucs=np.empty((0, 3), dtype=out_dtype),
            tree=None,
        )

    dark_indices = np.concatenate(chunks)
    if dark_indices.size > max_exact_rows and dedup_grid_step > 0.0:
        dark_indices = _deduplicate_ucs_indices(
            candidates,
            grid_step=dedup_grid_step,
            subset_indices=dark_indices,
        )

    dark_ucs = np.ascontiguousarray(candidates[dark_indices], dtype=out_dtype)
    dark_ucs.setflags(write=False)
    dark_indices.setflags(write=False)
    return DarkAchromaticSubset(
        indices=dark_indices,
        ucs=dark_ucs,
        tree=cKDTree(dark_ucs),
    )


def build_compact_hue_pool(
    candidate_ucs: np.ndarray,
    *,
    grid_step: float = _DEFAULT_POOL_GRID_STEP,
    max_exact_rows: int = _POOL_EXACT_ROW_LIMIT,
    candidate_tree: cKDTree | None = None,
) -> CompactHuePool:
    """Build or wrap a compact CAM16-UCS representative pool for hue matching.

    Small tables (``K <= max_exact_rows``) are wrapped without copying or
    quantization, reusing ``candidate_tree`` when provided. Large tables are
    compressed via fine CAM16-UCS grid deduplication while preserving original
    row indices.
    """
    if not grid_step > 0:
        raise ValueError("grid_step must be positive")
    candidates = np.asarray(candidate_ucs)
    if candidates.ndim != 2 or candidates.shape[1] != 3:
        raise ValueError(f"candidate_ucs must have shape (K, 3), got {candidates.shape}")

    out_dtype = np.float32 if candidates.dtype == np.float32 else np.float64
    total = candidates.shape[0]
    if total == 0:
        return CompactHuePool(
            indices=np.empty((0,), dtype=np.intp),
            ucs=np.empty((0, 3), dtype=out_dtype),
            lch=np.empty((0, 3), dtype=out_dtype),
            tree=None,
        )

    if total <= max_exact_rows:
        indices = np.arange(total, dtype=np.intp)
        lch = cam16_ucs_to_lch(candidates).astype(out_dtype, copy=False)
        tree = candidate_tree if candidate_tree is not None else cKDTree(candidates)
        return CompactHuePool(indices=indices, ucs=candidates, lch=lch, tree=tree)

    pool_indices = _deduplicate_ucs_indices(candidates, grid_step=grid_step)
    pool_ucs = np.ascontiguousarray(candidates[pool_indices], dtype=out_dtype)
    pool_lch = np.ascontiguousarray(cam16_ucs_to_lch(pool_ucs), dtype=out_dtype)
    pool_indices.setflags(write=False)
    pool_ucs.setflags(write=False)
    pool_lch.setflags(write=False)
    return CompactHuePool(
        indices=pool_indices,
        ucs=pool_ucs,
        lch=pool_lch,
        tree=cKDTree(pool_ucs),
    )


def _nearest_euclidean(
    targets: np.ndarray,
    candidate_ucs: np.ndarray,
    candidate_tree: cKDTree | None,
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(indices, distances)`` for pure CAM16-UCS Euclidean nearest match."""
    if candidate_tree is not None:
        dists, indices = candidate_tree.query(targets)
        return (
            np.asarray(indices, dtype=np.intp).reshape(-1),
            np.asarray(dists, dtype=np.float64).reshape(-1),
        )
    indices, dists = exact_cam16_ucs_best_indices(targets, candidate_ucs)
    return indices.astype(np.intp, copy=False), dists


_MAX_EXTRA_DE = 48.0
_BASE_JUMP = 12.0
_EXTRA_JUMP = 26.0


def _hue_limits(weight: float) -> tuple[float, float]:
    # Balanced allows a 24 UCS detour and a 25 J' change for pastel-to-ink
    # matches. Even strong protection cannot jump from a pastel to near black.
    return _MAX_EXTRA_DE * weight, _BASE_JUMP + _EXTRA_JUMP * weight


def _hue_penalty(target_lch: np.ndarray, candidate_lch: np.ndarray) -> np.ndarray:
    """Normalized angular loss. Neutrals and out-of-window hues cost one."""
    m = target_lch[..., 1]
    strict, relaxed = adaptive_hue_threshold_vec(m)
    angle = circular_hue_diff(target_lch[..., 2], candidate_lch[..., 2])
    chroma = candidate_lch[..., 1]
    minimum = np.maximum(NEUTRAL_CHROMA_MAX, m * 0.3)
    return np.select(
        [
            (angle < strict) & (chroma > minimum),
            (angle < relaxed) & (chroma > np.maximum(NEUTRAL_CHROMA_MAX, minimum * 0.5)),
        ],
        [0.25 * angle / strict, 0.5 + 0.5 * angle / relaxed],
        default=1.0,
    )


@dataclass
class HueRefinementGuard:
    """Preserve dark locks and hue constraints through both refinement passes."""

    targets: np.ndarray
    current: np.ndarray
    nearest: np.ndarray
    weight: float
    gate: float
    dark: DarkAchromaticSubset

    def __post_init__(self) -> None:
        self.lch = cam16_ucs_to_lch(self.targets)
        self.locked = (
            (self.dark.tree is not None)
            & ((self.gate <= 0) | (self.lch[:, 1] <= self.gate))
            & (
                (self.lch[:, 0] < DARK_FORCE_J)
                | (
                    (self.lch[:, 0] < DARK_TRANSITION_J)
                    & (self.current[:, 0] < DARK_SUBSET_MAX_J)
                    & (np.hypot(self.current[:, 1], self.current[:, 2]) <= DARK_SUBSET_MAX_M)
                )
            )
        )

    def allowed(self, rows: np.ndarray, proposed: np.ndarray) -> np.ndarray:
        extra, dj = _hue_limits(min(self.weight, 1.0))
        delta = proposed - self.targets[rows]
        within_limits = (
            (np.linalg.norm(delta, axis=1) <= self.nearest[rows] + extra)
            & (np.abs(delta[:, 0]) <= dj)
        )
        lch = self.lch[rows]
        preserves_hue = _hue_penalty(lch, cam16_ucs_to_lch(proposed)) <= _hue_penalty(
            lch, cam16_ucs_to_lch(self.current[rows])
        )
        return ~self.locked[rows] & (
            (lch[:, 1] <= NEUTRAL_CHROMA_MAX) | (within_limits & preserves_hue)
        )


def _hue_scores(
    target_lch: np.ndarray,
    candidate_lch: np.ndarray,
    distances: np.ndarray,
    nearest: np.ndarray,
    weight: float,
) -> np.ndarray:
    extra, dj = _hue_limits(weight)
    jumps = np.abs(candidate_lch[..., 0] - target_lch[:, None, 0])
    allowed = (distances <= nearest[:, None] + extra) & (jumps <= dj)
    penalty = _hue_penalty(target_lch[:, None], candidate_lch)
    # Charge the minimum detour budget needed to admit a lightness jump.
    # A newly admitted candidate cannot win by sacrificing hue as weight rises.
    jump_cost = (jumps - _BASE_JUMP) * (_MAX_EXTRA_DE / _EXTRA_JUMP)
    cost = np.maximum(distances, nearest[:, None] + jump_cost)
    return np.where(allowed, cost + extra * penalty, np.inf)


def _scan_full_pool_for_hue(
    targets: np.ndarray,
    target_lch: np.ndarray,
    nearest: np.ndarray,
    pool: CompactHuePool,
    weight: float,
    best_scores: np.ndarray,
    best_indices: np.ndarray,
) -> None:
    """Improve top-k winners in bounded blocks using the same score and caps."""
    for start in range(0, len(targets), _FALLBACK_TARGET_BLOCK):
        rows = slice(start, start + _FALLBACK_TARGET_BLOCK)
        for offset in range(0, len(pool.ucs), 4096):
            cols = slice(offset, offset + 4096)
            scores = _hue_scores(
                target_lch[rows], pool.lch[None, cols],
                cdist(targets[rows], pool.ucs[cols]), nearest[rows], weight,
            )
            pos = scores.argmin(axis=1)
            score = scores[np.arange(len(pos)), pos]
            improved = score < best_scores[rows]
            best_indices[rows][improved] = pool.indices[offset + pos[improved]]
            best_scores[rows][improved] = score[improved]


def match_ucs_hue_aware(
    target_ucs: np.ndarray,
    candidate_ucs: np.ndarray,
    *,
    candidate_tree: cKDTree | None = None,
    hue_weight: float = 0.0,
    chroma_gate: float = DEFAULT_CHROMA_GATE,
    k: int = 32,
    dark_subset: DarkAchromaticSubset | None = None,
    hue_pool: CompactHuePool | None = None,
    return_distances: bool = False,
    euclidean: tuple[np.ndarray, np.ndarray] | None = None,
) -> np.ndarray | tuple[np.ndarray, np.ndarray]:
    """Stateless CAM16-UCS hue-aware and dark-chroma-protected nearest matching.

    Args:
        target_ucs: ``(N, 3)`` CAM16-UCS targets.
        candidate_ucs: ``(K, 3)`` ``float32`` or ``float64`` CAM16-UCS candidates.
        candidate_tree: Optional pre-built ``cKDTree`` over ``candidate_ucs``.
        hue_weight: Hue-protection strength in ``[0, 1]``. ``<= 0`` performs pure
            CAM16-UCS Euclidean nearest-neighbor matching.
        chroma_gate: Dark achromatic bypass threshold on CAM16-UCS ``M'``.
            ``> 0`` lets vivid dark targets (``M' > chroma_gate``) skip the dark
            achromatic lock; ``0`` disables the bypass so all low-lightness
            targets enter dark achromatic protection.
        k: Initial neighbor count queried from ``hue_pool`` per chromatic target.
        dark_subset: Optional pre-built :class:`DarkAchromaticSubset`.
        hue_pool: Optional pre-built :class:`CompactHuePool`.
        return_distances: When True, return ``(indices, cam16_ucs_distances)``.
        euclidean: Optional exact baseline (indices, distances) shared with refinement.

    Returns:
        ``(N,)`` ``intp`` candidate indices, or ``(indices, distances)`` when
        ``return_distances=True``.
    """
    targets = np.asarray(target_ucs, dtype=np.float64)
    if targets.ndim != 2 or targets.shape[1] != 3:
        raise ValueError(f"target_ucs must have shape (N, 3), got {targets.shape}")
    candidates = np.asarray(candidate_ucs)
    if candidates.ndim != 2 or candidates.shape[1] != 3:
        raise ValueError(f"candidate_ucs must have shape (K, 3), got {candidates.shape}")

    n = targets.shape[0]
    if n == 0:
        empty_idx = np.empty((0,), dtype=np.intp)
        if return_distances:
            return empty_idx, np.empty((0,), dtype=np.float64)
        return empty_idx
    if candidates.shape[0] == 0:
        raise ValueError("candidate_ucs must not be empty")

    hw = min(float(hue_weight), 1.0)
    if hw <= 0.0:
        indices, dists = _nearest_euclidean(targets, candidates, candidate_tree)
        return (indices, dists) if return_distances else indices

    target_lch = cam16_ucs_to_lch(targets)
    input_j = target_lch[:, 0]
    input_m = target_lch[:, 1]

    cg = float(chroma_gate)
    # Unified chroma_gate semantics:
    #   chroma_gate > 0 -> vivid dark targets (M' > chroma_gate) bypass dark lock
    #   chroma_gate == 0 -> bypass disabled; all dark targets enter dark lock
    is_chromatic_dark_bypass = (cg > 0.0) & (input_m > cg)

    dark = (
        dark_subset
        if dark_subset is not None
        else build_dark_achromatic_subset(candidates)
    )
    has_dark = dark.tree is not None and dark.indices.size > 0

    dark_force_mask = np.zeros(n, dtype=bool)
    dark_trans_mask = np.zeros(n, dtype=bool)
    if has_dark:
        low_chroma = ~is_chromatic_dark_bypass
        dark_force_mask = low_chroma & (input_j < DARK_FORCE_J)
        dark_trans_mask = (
            low_chroma & ~dark_force_mask & (input_j < DARK_TRANSITION_J)
        )
    normal_mask = ~dark_force_mask & ~dark_trans_mask

    # The compact pool can propose a better hue, never the Euclidean baseline.
    if euclidean is None:
        euclidean = _nearest_euclidean(targets, candidates, candidate_tree)
    nearest_idx, nearest_dist = euclidean
    result = nearest_idx.astype(np.intp, copy=True)

    # ---- Branch 1: Dark achromatic force (J' < DARK_FORCE_J) ----
    if np.any(dark_force_mask):
        idx = np.flatnonzero(dark_force_mask)
        _dist, df_local = dark.tree.query(targets[idx], k=1)
        result[idx] = dark.indices[np.asarray(df_local, dtype=np.intp).reshape(-1)]

    # ---- Branch 2: Dark achromatic transition (DARK_FORCE_J <= J' < DARK_TRANSITION_J) ----
    if np.any(dark_trans_mask):
        idx = np.flatnonzero(dark_trans_mask)
        t = (input_j[idx] - DARK_FORCE_J) / (DARK_TRANSITION_J - DARK_FORCE_J)

        full_idx, dist_full = nearest_idx[idx], nearest_dist[idx]
        dist_dark, dark_local = dark.tree.query(targets[idx], k=1)
        dark_idx = dark.indices[np.asarray(dark_local, dtype=np.intp).reshape(-1)]
        dist_dark = np.asarray(dist_dark, dtype=np.float64).reshape(-1)

        use_dark = dist_dark * (1.0 + t) <= dist_full * (2.0 - t)
        result[idx] = np.where(use_dark, dark_idx, full_idx)

    # ---- Branch 3: Chromatic targets compete against their exact baseline. ----
    idx = np.flatnonzero(normal_mask & (input_m > NEUTRAL_CHROMA_MAX))
    if idx.size:
        pool = hue_pool or build_compact_hue_pool(candidates, candidate_tree=candidate_tree)
        k_pool = min(max(int(k), 32), len(pool.ucs))
        distances, positions = pool.tree.query(targets[idx], k=k_pool)
        distances = distances.reshape(len(idx), -1)
        positions = positions.reshape(len(idx), -1)
        lch = target_lch[idx]
        nearest = nearest_dist[idx]
        chosen = result[idx]
        extra, _ = _hue_limits(hw)
        best = nearest + extra * _hue_penalty(lch, cam16_ucs_to_lch(candidates[chosen]))
        scores = _hue_scores(lch, pool.lch[positions], distances, nearest, hw)
        rows = np.arange(len(idx))
        cols = scores.argmin(axis=1)
        improved = scores[rows, cols] < best
        chosen[improved] = pool.indices[positions[rows, cols][improved]]
        best = np.minimum(best, scores[rows, cols])

        # No unseen candidate can beat its own unweighted distance.
        missed = (distances[:, -1] < best) & (k_pool < len(pool.ucs))
        if missed.any():
            winners = chosen[missed]
            _scan_full_pool_for_hue(
                targets[idx[missed]], lch[missed], nearest[missed],
                pool, hw, best[missed], winners,
            )
            chosen[missed] = winners
        result[idx] = chosen

    if not return_distances:
        return result

    matched_ucs = candidates[result].astype(np.float64, copy=False)
    distances = np.linalg.norm(targets - matched_ucs, axis=1)
    return result, distances


class HueAwareColorMatcher:
    """Lightweight CAM16-UCS hue-aware matcher wrapper over :func:`match_ucs_hue_aware`.

    Reuses caller-supplied ``lut_ucs`` and ``ucs_tree`` without copying large
    candidate tables or rebuilding full KD-trees.
    """

    PRESETS: dict[str, float] = {
        "classic": 0.0,
        "mild": 0.3,
        "balanced": 0.5,
        "strong": 1.0,
    }

    def __init__(
        self,
        lut_rgb: np.ndarray,
        lut_ucs: np.ndarray | None = None,
        hue_weight: float = 0.0,
        preset: str | None = None,
        chroma_gate: float = DEFAULT_CHROMA_GATE,
        ucs_tree: cKDTree | None = None,
    ) -> None:
        self.lut_rgb = np.asarray(lut_rgb, dtype=np.uint8)
        self.n_colors = int(self.lut_rgb.shape[0])
        if lut_ucs is None:
            self.lut_ucs = srgb_to_cam16_ucs(self.lut_rgb)
        else:
            self.lut_ucs = np.asarray(lut_ucs)
        self.ucs_tree = ucs_tree if ucs_tree is not None else (
            cKDTree(self.lut_ucs) if self.lut_ucs.size else None
        )

        if preset is not None and preset in self.PRESETS:
            resolved_hw = self.PRESETS[preset]
        else:
            resolved_hw = float(np.clip(float(hue_weight), 0.0, 1.0))
        self.hue_weight = resolved_hw
        self.chroma_gate = float(chroma_gate)

        self._dark_subset = build_dark_achromatic_subset(self.lut_ucs)
        self._hue_pool = build_compact_hue_pool(
            self.lut_ucs,
            candidate_tree=self.ucs_tree,
        )

        log.debug(
            "Hue-aware matcher initialized",
            extra={
                "event": "hue_aware_matcher_initialized",
                "color_count": self.n_colors,
                "hue_weight": round(float(self.hue_weight), 3),
                "chroma_gate": round(float(self.chroma_gate), 3),
                "dark_subset_count": int(self._dark_subset.indices.size),
                "hue_pool_count": int(self._hue_pool.indices.size),
            },
        )

    @staticmethod
    def _hue_diff(h1: np.ndarray | float, h2: np.ndarray | float) -> np.ndarray:
        """Circular hue angle difference in degrees within ``[0, 180]``."""
        return circular_hue_diff(h1, h2)

    @staticmethod
    def _adaptive_hue_threshold(chroma: float) -> tuple[float, float]:
        return adaptive_hue_threshold(chroma)

    @staticmethod
    def _adaptive_hue_threshold_vec(chroma_arr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return adaptive_hue_threshold_vec(chroma_arr)

    def match_ucs_batch(self, input_ucs: np.ndarray, k: int = 32) -> np.ndarray:
        """Match ``(N, 3)`` CAM16-UCS targets to LUT row indices."""
        return match_ucs_hue_aware(
            input_ucs,
            self.lut_ucs,
            candidate_tree=self.ucs_tree,
            hue_weight=self.hue_weight,
            chroma_gate=self.chroma_gate,
            k=k,
            dark_subset=self._dark_subset,
            hue_pool=self._hue_pool,
        )

    def match_colors_batch(self, input_rgb: np.ndarray, k: int = 32) -> np.ndarray:
        """Match ``(N, 3)`` uint8 sRGB targets to LUT row indices."""
        rgb = np.asarray(input_rgb, dtype=np.uint8)
        log.debug(
            "Hue-aware batch matching started",
            extra={
                "event": "hue_aware_batch_matching_started",
                "input_count": int(rgb.shape[0]),
                "candidate_count": int(k),
            },
        )
        if rgb.shape[0] == 0:
            return np.empty((0,), dtype=np.intp)
        return self.match_ucs_batch(srgb_to_cam16_ucs(rgb), k=k)
