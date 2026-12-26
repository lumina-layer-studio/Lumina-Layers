"""CIE CAM16-UCS perceptual uniform color space (Li et al. 2017 / CIE 248:2022).

CIE CAM16-UCS 感知均匀色彩空间（D65 10° 标准观察者参考环境）。
Provides vectorized NumPy and GIL-free Numba transformations from CIELAB to
CAM16-UCS ``(J', a', b')`` plus deterministic Euclidean nearest-neighbor search.
"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import numpy as np

from scipy.spatial import cKDTree

from .spaces import (
    WHITE_D65,
    RGB_TO_XYZ_D65,
    SRGB_U8_TO_LINEAR,
    lab_to_xyz,
    linear_srgb_to_xyz,
    linear_to_srgb,
    relative_xyz_to_xyz_d65_10deg,
)
from core.task_parallelism import (
    resolve_task_parallelism_plan,
    task_parallelism_worker_scope,
)
from core.task_parallelism_runtime import current_demand_snapshot_path

try:
    from numba import njit
    from numba.core.errors import NumbaError

    _NUMBA_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised when Numba is unavailable
    _NUMBA_AVAILABLE = False
    NumbaError = RuntimeError  # type: ignore[misc, assignment]

    def njit(*args: object, **_kwargs: object) -> Callable[..., Any]:
        """Return a no-op decorator when Numba is not installed."""
        if args and callable(args[0]):
            return args[0]
        return lambda function: function


# CIE 1964 D65 10° white point, Yw=100.
_XW, _YW, _ZW = WHITE_D65 * 100.0
_GRAY_Y = RGB_TO_XYZ_D65[1].sum()

# CIE reference viewing conditions: 1000 lx, 20% gray background, avg surround.
_YB = 20.0
_LA = 1000.0 / math.pi * 0.2
_C_SURR = 0.69
_NC = 1.0

# M16 chromatic adaptation / cone-response matrix (Li et al. 2017).
_M16_00, _M16_01, _M16_02 = 0.401288, 0.650173, -0.051461
_M16_10, _M16_11, _M16_12 = -0.250268, 1.204414, 0.045854
_M16_20, _M16_21, _M16_22 = -0.002079, 0.048952, 0.953127

_RGB_W_R = _M16_00 * _XW + _M16_01 * _YW + _M16_02 * _ZW
_RGB_W_G = _M16_10 * _XW + _M16_11 * _YW + _M16_12 * _ZW
_RGB_W_B = _M16_20 * _XW + _M16_21 * _YW + _M16_22 * _ZW

# Full chromatic adaptation (D = 1.0) so D65 neutrals map to exact a' = b' = 0.
_DR = 100.0 / _RGB_W_R
_DG = 100.0 / _RGB_W_G
_DB = 100.0 / _RGB_W_B

_K_A = 1.0 / (5.0 * _LA + 1.0)
_K_A4 = _K_A**4
_FL = 0.2 * _K_A4 * (5.0 * _LA) + 0.1 * ((1.0 - _K_A4) ** 2) * (
    (5.0 * _LA) ** (1.0 / 3.0)
)
_FL_100 = _FL / 100.0
_FL_025 = _FL**0.25

_N_BG = _YB / _YW
_Z_BG = 1.48 + math.sqrt(_N_BG)
_NBB = 0.725 * (_N_BG**-0.2)
_NCB = _NBB
_POW_A = _C_SURR * _Z_BG
_ALPHA_SCALE = (1.64 - (0.29**_N_BG)) ** 0.73
_T_COEFF = (50000.0 / 13.0) * _NC * _NCB

_RAW_W_X = _FL**0.42
_RAW_W = 400.0 * _RAW_W_X / (_RAW_W_X + 27.13) + 0.1
_AW = (2.0 * _RAW_W + _RAW_W + 0.05 * _RAW_W - 0.305) * _NBB

_CONVERT_CHUNK_SIZE = 131_072
_SEARCH_CHUNK_SIZE = 65_536
_MIN_PARALLEL_CONVERT_ITEMS = 16_384
_MIN_PARALLEL_SEARCH_COMPARISONS = 10_000


@njit(nogil=True, fastmath=False, cache=True)
def _xyz_to_cam16_ucs_numba_block(
    xyz_flat: np.ndarray,
    out_flat: np.ndarray,
    start: int,
    end: int,
) -> None:
    for i in range(start, end):
        x = xyz_flat[i, 0]
        y = xyz_flat[i, 1]
        z = xyz_flat[i, 2]

        r = (_M16_00 * x + _M16_01 * y + _M16_02 * z) * _DR
        g = (_M16_10 * x + _M16_11 * y + _M16_12 * z) * _DG
        b = (_M16_20 * x + _M16_21 * y + _M16_22 * z) * _DB

        xr1 = (_FL_100 * abs(r)) ** 0.42
        xg1 = (_FL_100 * abs(g)) ** 0.42
        xb1 = (_FL_100 * abs(b)) ** 0.42

        ra = (
            400.0 * xr1 / (xr1 + 27.13) if r >= 0.0 else -400.0 * xr1 / (xr1 + 27.13)
        ) + 0.1
        ga = (
            400.0 * xg1 / (xg1 + 27.13) if g >= 0.0 else -400.0 * xg1 / (xg1 + 27.13)
        ) + 0.1
        ba = (
            400.0 * xb1 / (xb1 + 27.13) if b >= 0.0 else -400.0 * xb1 / (xb1 + 27.13)
        ) + 0.1

        ca = ra - (12.0 / 11.0) * ga + (1.0 / 11.0) * ba
        cb = (ra + ga - 2.0 * ba) / 9.0
        cab = math.sqrt(ca * ca + cb * cb)

        achromatic = (2.0 * ra + ga + 0.05 * ba - 0.305) * _NBB
        lightness_j = (
            0.0 if achromatic <= 0.0 else 100.0 * ((achromatic / _AW) ** _POW_A)
        )
        j_prime = 1.7 * lightness_j / (1.0 + 0.007 * lightness_j)

        u = ra + ga + (21.0 / 20.0) * ba
        if cab <= 1e-12 or u <= 1e-12 or lightness_j <= 0.0:
            out_flat[i, 0] = 100.0 if abs(j_prime - 100) < 1e-12 else j_prime
            out_flat[i, 1] = 0.0
            out_flat[i, 2] = 0.0
            continue

        hue = math.atan2(cb, ca)
        if hue < 0.0:
            hue += 2.0 * math.pi
        eccentricity = 0.25 * (math.cos(hue + 2.0) + 3.8)
        t_val = (_T_COEFF * eccentricity * cab) / u
        alpha = (t_val**0.9) * _ALPHA_SCALE
        chroma = alpha * math.sqrt(lightness_j / 100.0)
        colorfulness = chroma * _FL_025
        m_prime = math.log1p(0.0228 * colorfulness) / 0.0228

        out_flat[i, 0] = j_prime
        out_flat[i, 1] = m_prime * math.cos(hue)
        out_flat[i, 2] = m_prime * math.sin(hue)


def _xyz_to_cam16_ucs_numpy_chunk(xyz_chunk: np.ndarray) -> np.ndarray:
    arr = np.asarray(xyz_chunk, dtype=np.float64)
    x, y, z = arr.T

    r = (_M16_00 * x + _M16_01 * y + _M16_02 * z) * _DR
    g = (_M16_10 * x + _M16_11 * y + _M16_12 * z) * _DG
    b = (_M16_20 * x + _M16_21 * y + _M16_22 * z) * _DB

    xr1 = (_FL_100 * np.abs(r)) ** 0.42
    xg1 = (_FL_100 * np.abs(g)) ** 0.42
    xb1 = (_FL_100 * np.abs(b)) ** 0.42

    ra = (
        np.where(r >= 0.0, 400.0 * xr1 / (xr1 + 27.13), -400.0 * xr1 / (xr1 + 27.13))
        + 0.1
    )
    ga = (
        np.where(g >= 0.0, 400.0 * xg1 / (xg1 + 27.13), -400.0 * xg1 / (xg1 + 27.13))
        + 0.1
    )
    ba = (
        np.where(b >= 0.0, 400.0 * xb1 / (xb1 + 27.13), -400.0 * xb1 / (xb1 + 27.13))
        + 0.1
    )

    ca = ra - (12.0 / 11.0) * ga + (1.0 / 11.0) * ba
    cb = (ra + ga - 2.0 * ba) / 9.0
    cab = np.hypot(ca, cb)

    achromatic = (2.0 * ra + ga + 0.05 * ba - 0.305) * _NBB
    lightness_j = np.where(
        achromatic > 0.0,
        100.0 * (np.maximum(achromatic, 0.0) / _AW) ** _POW_A,
        0.0,
    )
    j_prime = 1.7 * lightness_j / (1.0 + 0.007 * lightness_j)

    u = ra + ga + (21.0 / 20.0) * ba
    valid = (cab > 1e-12) & (u > 1e-12) & (lightness_j > 0.0)

    hue = np.mod(np.arctan2(cb, ca), 2.0 * math.pi)
    eccentricity = 0.25 * (np.cos(hue + 2.0) + 3.8)
    safe_u = np.where(valid, u, 1.0)
    t_val = np.where(valid, (_T_COEFF * eccentricity * cab) / safe_u, 0.0)
    alpha = (np.maximum(t_val, 0.0) ** 0.9) * _ALPHA_SCALE
    chroma = alpha * np.sqrt(np.maximum(lightness_j, 0.0) / 100.0)
    colorfulness = chroma * _FL_025
    m_prime = np.where(valid, np.log1p(0.0228 * colorfulness) / 0.0228, 0.0)

    out = np.empty((arr.shape[0], 3), dtype=np.float64)
    out[:, 0] = np.where((~valid) & (np.abs(j_prime - 100) < 1e-12), 100, j_prime)
    out[:, 1] = np.where(valid, m_prime * np.cos(hue), 0.0)
    out[:, 2] = np.where(valid, m_prime * np.sin(hue), 0.0)
    return out


def _xyz_to_cam16_ucs_numba_run(xyz_flat: np.ndarray, out_flat: np.ndarray) -> None:
    count = xyz_flat.shape[0]
    if count < _MIN_PARALLEL_CONVERT_ITEMS:
        with task_parallelism_worker_scope():
            _xyz_to_cam16_ucs_numba_block(xyz_flat, out_flat, 0, count)
        return

    plan = resolve_task_parallelism_plan(
        "material",
        work_items=count,
        work_units=count * 40,
        min_parallel_work_units=_MIN_PARALLEL_CONVERT_ITEMS * 40,
        hard_max_workers=None,
        outer_demand=1 if current_demand_snapshot_path() is None else None,
    )
    workers = min(plan.workers, max(1, count // _MIN_PARALLEL_CONVERT_ITEMS))
    if workers <= 1:
        with task_parallelism_worker_scope():
            _xyz_to_cam16_ucs_numba_block(xyz_flat, out_flat, 0, count)
        return

    edges = np.linspace(0, count, workers + 1, dtype=np.int64)

    def _run_slice(start: int, end: int) -> None:
        with task_parallelism_worker_scope():
            _xyz_to_cam16_ucs_numba_block(xyz_flat, out_flat, start, end)

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [
            executor.submit(_run_slice, int(edges[k]), int(edges[k + 1]))
            for k in range(workers)
        ]
        for future in futures:
            future.result()


def lab_to_cam16_ucs(
    lab: np.ndarray,
    *,
    dtype: np.dtype | type = np.float64,
    prefer_numba: bool = True,
) -> np.ndarray:
    """Convert CIELAB coordinates to CAM16-UCS ``(J', a', b')``.
    将 CIELAB 坐标转换为 CAM16-UCS ``(J', a', b')`` 感知均匀空间坐标。
    """
    return _convert(lab, "lab", dtype, prefer_numba)


def srgb_to_cam16_ucs(
    rgb_u8: np.ndarray,
    *,
    dtype: np.dtype | type = np.float64,
    prefer_numba: bool = True,
) -> np.ndarray:
    """Convert byte sRGB directly via the transfer LUT and D65 XYZ."""
    return _convert(rgb_u8, "srgb", dtype, prefer_numba)


def relative_xyz_to_cam16_ucs(
    relative_xyz: np.ndarray,
    *,
    dtype: np.dtype | type = np.float64,
    prefer_numba: bool = True,
) -> np.ndarray:
    """Map white-relative XYZ (1, 1, 1 is white) to CAM16-UCS."""
    return _convert(relative_xyz, "relative_xyz", dtype, prefer_numba)


def _convert(
    values: np.ndarray, source: str, dtype: np.dtype | type, prefer_numba: bool
) -> np.ndarray:
    arr = np.asarray(values)
    if source == "srgb" and arr.dtype != np.uint8:
        raise TypeError("rgb_u8 must be uint8")
    if arr.ndim < 1 or arr.shape[-1] != 3:
        raise ValueError(
            f"{source} must have trailing dimension 3, got shape {arr.shape}"
        )
    out_dtype = np.dtype(dtype)
    if out_dtype not in (np.dtype(np.float32), np.dtype(np.float64)):
        raise ValueError(f"dtype must be float32 or float64, got {out_dtype}")

    flat = arr.reshape(-1, 3)
    out = np.empty(flat.shape, dtype=out_dtype)
    for start in range(0, len(flat), _CONVERT_CHUNK_SIZE):
        part = slice(start, start + _CONVERT_CHUNK_SIZE)
        if source == "srgb":
            xyz = linear_srgb_to_xyz(SRGB_U8_TO_LINEAR[flat[part]])
            xyz *= 100.0
        elif source == "lab":
            xyz = lab_to_xyz(flat[part]) * 100.0
        else:
            xyz = relative_xyz_to_xyz_d65_10deg(flat[part], yw=100)
        # The legacy matrix Y row sums to 1.0000001. Recognize just
        # that gray ray in all three input paths, without changing input values.
        x, y, z = xyz.T
        gray = (np.abs(x * (_ZW / _XW) - z) < 1e-12) & (
            np.abs(x * (_YW / _XW) * _GRAY_Y - y) < 1e-12
        )
        y[gray] = x[gray] * (_YW / _XW)
        if prefer_numba and _NUMBA_AVAILABLE:
            try:
                _xyz_to_cam16_ucs_numba_run(xyz, out[part])
                continue
            except NumbaError:
                prefer_numba = False
        out[part] = _xyz_to_cam16_ucs_numpy_chunk(xyz)
    return out.reshape(arr.shape)


def cam16_ucs_distance(ucs1: np.ndarray, ucs2: np.ndarray) -> np.ndarray:
    """Compute Euclidean distance in CAM16-UCS space.
    计算 CAM16-UCS 空间中的欧几里得色差距离。
    """
    a = np.asarray(ucs1, dtype=np.float64)
    b = np.asarray(ucs2, dtype=np.float64)
    return np.linalg.norm(a - b, axis=-1)


# Three squared terms can round differently even for permutations of a
# vector. A relative bound keeps exact matches distinct from near-zero ones.
_TIE_FACTOR = 1.0 + 4.0 * np.finfo(np.float64).eps


def _squared_distances(diff: np.ndarray) -> np.ndarray:
    j, a, b = np.moveaxis(diff, -1, 0)
    return j * j + a * a + b * b


@njit(nogil=True, fastmath=False, cache=True)
def _exact_cam16_ucs_numba_kernel(
    targets: np.ndarray,
    candidates: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    target_count = len(targets)
    candidate_count = len(candidates)
    indices = np.full(target_count, -1, dtype=np.int64)
    distances = np.full(target_count, np.inf, dtype=np.float64)

    for i in range(target_count):
        tj = float(targets[i, 0])
        ta = float(targets[i, 1])
        tb = float(targets[i, 2])
        best_idx = -1
        best_sq = np.inf
        recheck = False
        for j in range(candidate_count):
            dj = tj - float(candidates[j, 0])
            da = ta - float(candidates[j, 1])
            db = tb - float(candidates[j, 2])
            sq = dj * dj + da * da + db * db
            if sq < best_sq:
                recheck = best_sq <= sq * _TIE_FACTOR
                best_sq = sq
                best_idx = j
                if sq == 0.0:
                    break
        # Compare against the final minimum, not a chain of near-ties.
        if recheck:
            for j in range(best_idx):
                dj = tj - float(candidates[j, 0])
                da = ta - float(candidates[j, 1])
                db = tb - float(candidates[j, 2])
                sq = dj * dj + da * da + db * db
                if sq <= best_sq * _TIE_FACTOR:
                    best_sq = sq
                    best_idx = j
                    break
        indices[i] = best_idx
        distances[i] = math.sqrt(best_sq) if best_idx >= 0 else np.inf
    return indices, distances


def _exact_cam16_ucs_numba_block(
    targets: np.ndarray,
    candidates: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    with task_parallelism_worker_scope():
        return _exact_cam16_ucs_numba_kernel(targets, candidates)


def exact_cam16_ucs_best_indices(
    target_ucs: np.ndarray,
    candidate_ucs: np.ndarray,
    *,
    prefer_numba: bool = True,
) -> tuple[np.ndarray, np.ndarray]:
    """Find exact Euclidean nearest neighbors in CAM16-UCS with first-tie order.
    在 CAM16-UCS 空间中执行确定性最近邻查找（平局保留最小索引）。
    """
    targets = np.asarray(target_ucs, dtype=np.float64)
    candidates = np.asarray(candidate_ucs)
    if targets.ndim != 2 or targets.shape[1] != 3:
        raise ValueError("target_ucs must have shape (T, 3)")
    if candidates.ndim != 2 or candidates.shape[1] != 3:
        raise ValueError("candidate_ucs must have shape (K, 3)")
    if not np.isfinite(targets).all() or any(
        not np.isfinite(candidates[start:start + _SEARCH_CHUNK_SIZE]).all()
        for start in range(0, len(candidates), _SEARCH_CHUNK_SIZE)
    ):
        raise ValueError("target_ucs and candidate_ucs must be finite")

    target_count = targets.shape[0]
    candidate_count = candidates.shape[0]
    if target_count == 0:
        return np.empty((0,), dtype=np.int64), np.empty((0,), dtype=np.float64)
    if candidate_count == 0:
        return (
            np.full(target_count, -1, dtype=np.int64),
            np.full(target_count, np.inf, dtype=np.float64),
        )

    if prefer_numba and _NUMBA_AVAILABLE:
        try:
            plan = resolve_task_parallelism_plan(
                "material",
                work_items=target_count,
                work_units=target_count * candidate_count,
                min_parallel_work_units=_MIN_PARALLEL_SEARCH_COMPARISONS,
                hard_max_workers=None,
                outer_demand=1 if current_demand_snapshot_path() is None else None,
            )
            if plan.workers <= 1:
                return _exact_cam16_ucs_numba_block(targets, candidates)
            blocks = np.array_split(targets, plan.workers)
            with ThreadPoolExecutor(max_workers=plan.workers) as executor:
                futures = [
                    executor.submit(_exact_cam16_ucs_numba_block, block, candidates)
                    for block in blocks
                ]
                results = [future.result() for future in futures]
            return (
                np.concatenate([item[0] for item in results]),
                np.concatenate([item[1] for item in results]),
            )
        except (NumbaError, RuntimeError, ValueError, TypeError):
            pass

    best_indices = np.full(target_count, -1, dtype=np.int64)
    best_sq = np.full(target_count, np.inf, dtype=np.float64)
    for row in range(0, target_count, _SEARCH_CHUNK_SIZE):
        part = slice(row, row + _SEARCH_CHUNK_SIZE)
        block = targets[part]
        width = max(1, 524_288 // len(block))
        minima = np.full(len(block), np.inf)
        recheck = np.zeros(len(block), dtype=bool)
        for start in range(0, candidate_count, width):
            chunk = candidates[start : start + width].astype(np.float64, copy=False)
            diff = block[:, None, :] - chunk[None, :, :]
            sq = _squared_distances(diff)
            local_min = sq.min(axis=1)
            limit = local_min * _TIE_FACTOR
            local_indices = np.argmax(sq <= limit[:, None], axis=1)
            local_sq = sq[np.arange(len(block)), local_indices]
            improved = local_min < minima
            replace = improved & (best_sq[part] > limit)
            recheck[replace] = minima[replace] <= limit[replace]
            minima[improved] = local_min[improved]
            best_sq[part][replace] = local_sq[replace]
            best_indices[part][replace] = start + local_indices[replace]
        # A later block may have lowered the minimum by only a few ulps.
        for i in np.flatnonzero(recheck):
            for start in range(0, best_indices[row + i], width):
                sq = _squared_distances(block[i] - candidates[start : start + width])
                tied = np.flatnonzero(sq <= minima[i] * _TIE_FACTOR)
                if tied.size:
                    best_indices[row + i] = start + tied[0]
                    best_sq[row + i] = sq[tied[0]]
                    break
    return best_indices, np.sqrt(best_sq)


class Cam16ColorIndex:
    """Immutable candidate snapshot with first-index ties at every size."""

    def __init__(self, candidate_ucs: np.ndarray) -> None:
        values = np.asarray(candidate_ucs)
        if values.ndim != 2 or values.shape[1] != 3 or not np.all(np.isfinite(values)):
            raise ValueError("candidate_ucs must have finite shape (K, 3)")
        large = len(values) > 8192
        dtype = np.float32 if large and values.dtype == np.float32 else np.float64
        self.candidates = np.array(values, dtype=dtype, order="C", copy=True)
        self.candidates.setflags(write=False)
        self._tree = cKDTree(self.candidates) if large else None

    def query_neighbors(self, targets: np.ndarray, k: int) -> np.ndarray:
        """Return a local candidate pool for coherence or spaced suggestions."""
        if self._tree is not None:
            _, indices = self._tree.query(targets, k=k)
            return indices.reshape(len(targets), k)
        from scipy.spatial.distance import cdist

        return np.array([
            np.argsort(cdist(target[None], self.candidates)[0], kind="stable")[:k]
            for target in targets
        ])

    def query(
        self, target_ucs: np.ndarray, *, prefer_numba: bool = True
    ) -> tuple[np.ndarray, np.ndarray]:
        """Return (indices, distances) for a (T, 3) query."""
        targets = np.asarray(target_ucs, dtype=np.float64)
        if (
            targets.ndim != 2
            or targets.shape[1] != 3
            or not np.all(np.isfinite(targets))
        ):
            raise ValueError("target_ucs must have finite shape (T, 3)")
        if self._tree is None or not len(targets):
            return exact_cam16_ucs_best_indices(
                targets, self.candidates, prefer_numba=prefer_numba
            )
        plan = resolve_task_parallelism_plan(
            "material",
            work_items=len(targets),
            work_units=len(targets) * 40,
            min_parallel_work_units=_MIN_PARALLEL_SEARCH_COMPARISONS,
            outer_demand=1 if current_demand_snapshot_path() is None else None,
        )
        distances, indices = self._tree.query(targets, k=2, workers=plan.workers)
        # cKDTree does not promise an order for equal distances. Only expand
        # ambiguous queries, one neighborhood at a time to bound memory.
        tied = distances[:, 1] <= distances[:, 0] * _TIE_FACTOR
        if tied.any():
            unique, first, inverse = np.unique(
                targets[tied], axis=0, return_index=True, return_inverse=True
            )
            radii = distances[tied, 1][first] * _TIE_FACTOR
            winners = np.empty(len(unique), dtype=np.int64)
            for i, (target, radius) in enumerate(zip(unique, radii)):
                neighbors = np.asarray(self._tree.query_ball_point(target, radius))
                sq = _squared_distances(target - self.candidates[neighbors])
                winners[i] = neighbors[sq <= sq.min() * _TIE_FACTOR].min()
            indices[tied, 0] = winners[inverse]
            distances[tied, 0] = np.sqrt(
                _squared_distances(targets[tied] - self.candidates[indices[tied, 0]])
            )
        return indices[:, 0], distances[:, 0]


def cam16_ucs_to_lch(ucs: np.ndarray) -> np.ndarray:
    """Return J', M' and hue in [0, 360) degrees, using zero for neutrals."""
    j, a, b = np.moveaxis(np.asarray(ucs, dtype=np.float64), -1, 0)
    m = np.hypot(a, b)
    h = np.degrees(np.arctan2(b, a)) % 360.0
    return np.stack((j, m, np.where((m <= 1e-10) | (h >= 360), 0.0, h)), axis=-1)


# Undo the adapted cone transform using the exact inverse of the forward
# sRGB matrix.
_M16 = np.array(
    [
        [_M16_00, _M16_01, _M16_02],
        [_M16_10, _M16_11, _M16_12],
        [_M16_20, _M16_21, _M16_22],
    ]
)
_CONE_TO_LINEAR = np.linalg.inv(np.diag([_DR, _DG, _DB]) @ _M16 @ RGB_TO_XYZ_D65 * 100)


def _inverse_linear(jp: np.ndarray, mp: np.ndarray, hue: np.ndarray) -> np.ndarray:
    """Li et al. 2017 inverse for bounded J', M' and hue in radians."""
    j = jp / (1.7 - 0.007 * jp)
    p2 = (_AW / _NBB) * (j / 100) ** (1 / _POW_A)
    m = np.expm1(0.0228 * mp) / 0.0228
    scale = _FL_025 * _ALPHA_SCALE * np.sqrt(j / 100)
    t = np.divide(m, scale, out=np.zeros_like(m), where=scale > 1e-12) ** (1 / 0.9)
    c, s = np.cos(hue), np.sin(hue)
    p1 = _T_COEFF * 0.25 * (np.cos(hue + 2) + 3.8)
    denominator = 23 * p1 + t * (11 * c + 108 * s)
    # A nonpositive denominator has no physical solution along this ray.
    radius = 23 * (p2 + 0.305) * t / np.maximum(denominator, 1e-12)
    a, b = radius * c, radius * s
    # Responses with the 0.1 compression offset already removed.
    response = (
        np.stack(
            (
                460 * p2 + 451 * a + 288 * b,
                460 * p2 - 891 * a - 261 * b,
                460 * p2 - 220 * a - 6300 * b,
            ),
            axis=-1,
        )
        / 1403
    )
    magnitude = np.minimum(np.abs(response), 400 - 1e-9)
    cone = (27.13 * magnitude / (400 - magnitude)) ** (1 / 0.42) / _FL_100
    return np.copysign(cone, response) @ _CONE_TO_LINEAR.T


def _outside(rgb: np.ndarray) -> np.ndarray:
    return np.any((rgb < -1e-10) | (rgb > 1 + 1e-10), axis=-1)


def cam16_ucs_to_srgb(ucs: np.ndarray) -> np.ndarray:
    """Return byte sRGB. Reduce only out-of-gamut chroma at fixed J' and hue.

    Nonfinite rows become black. J' saturates at display black and white.
    """
    arr = np.asarray(ucs, dtype=np.float64)
    if arr.ndim < 1 or arr.shape[-1] != 3:
        raise ValueError("ucs must have trailing dimension 3")
    flat = arr.reshape(-1, 3)
    out = np.empty(flat.shape, dtype=np.uint8)
    for start in range(0, len(flat), _CONVERT_CHUNK_SIZE):
        part = slice(start, start + _CONVERT_CHUNK_SIZE)
        values = flat[part]
        jp, a, b = np.where(np.isfinite(values).all(axis=1, keepdims=True), values, 0).T
        # Bound before hypot/expm1 and inversion of the UCS lightness curve.
        hue = np.arctan2(b, a)
        mp = np.minimum(np.hypot(np.minimum(abs(a), 128), np.minimum(abs(b), 128)), 128)
        jp = np.clip(jp, 0.0, 100.0)
        mp[(jp == 0) | (jp == 100)] = 0.0
        rgb = _inverse_linear(jp, mp, hue)
        mask = _outside(rgb)
        if mask.any():
            high = mp[mask]
            low = np.zeros_like(high)
            j, h = jp[mask], hue[mask]
            for _ in range(22):
                mid = (low + high) * 0.5
                outside = _outside(_inverse_linear(j, mid, h))
                high = np.where(outside, mid, high)
                low = np.where(outside, low, mid)
            rgb[mask] = _inverse_linear(j, low, h)
        out[part] = np.rint(255 * linear_to_srgb(np.clip(rgb, 0, 1)))
    return out.reshape(arr.shape)
