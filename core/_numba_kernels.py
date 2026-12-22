"""Pre-wheel reference kernels. Imported only when lumina-kernels is absent or under test."""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import numpy as np
from scipy import sparse

try:
    from numba import njit

    _NUMBA_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised through import isolation
    _NUMBA_AVAILABLE = False

    def njit(*args: Any, **_kwargs: Any) -> Any:
        """Return a no-op decorator when Numba is not installed."""

        if args and callable(args[0]):
            return args[0]
        return lambda function: function


ENGINE = "numba" if _NUMBA_AVAILABLE else "numpy"


@dataclass(frozen=True)
class _CompactPatches:
    shell_ids: np.ndarray
    normals: np.ndarray
    corners: np.ndarray

    def __len__(self) -> int:
        return int(len(self.shell_ids))


def _pack_grid_key(
    fields: tuple[np.ndarray, ...],
    *,
    coordinate_base: int,
) -> np.ndarray:
    """Pack small non-negative grid fields into one sortable uint64 key."""

    if coordinate_base <= 0:
        raise ValueError("Layered mesh coordinate base must be positive")
    maximum_key = 3 * (coordinate_base ** (len(fields) - 1))
    if maximum_key > np.iinfo(np.uint64).max:
        raise ValueError("Layered mesh grid is too large for compact topology keys")
    packed = np.asarray(fields[0], dtype=np.uint64)
    base = np.uint64(coordinate_base)
    for field in fields[1:]:
        values = np.asarray(field)
        if bool(np.any(values < 0)) or bool(np.any(values >= coordinate_base)):
            raise ValueError("Layered mesh compact topology key is out of range")
        packed = packed * base + values.astype(np.uint64, copy=False)
    return packed


def _rank_packed_keys(
    keys: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Sort compact keys with explicit, bounded intermediate arrays."""

    order = np.argsort(keys, kind="quicksort")
    sorted_keys = keys[order]
    change = np.empty(len(keys), dtype=bool)
    change[0] = True
    change[1:] = sorted_keys[1:] != sorted_keys[:-1]
    sorted_rank = np.cumsum(change, dtype=np.uint32) - np.uint32(1)
    inverse = np.empty(len(keys), dtype=np.uint32)
    inverse[order] = sorted_rank
    group_counts = np.bincount(sorted_rank).astype(np.int32, copy=False)
    unique_keys = sorted_keys[change]
    return unique_keys, inverse, group_counts, order


def _component_membership(
    component_labels: np.ndarray,
    shell_id: int,
    x: np.ndarray,
    y: np.ndarray,
    z: np.ndarray,
) -> np.ndarray:
    """Sample one component without allocating a full per-component volume."""

    inside = (
        (x >= 0)
        & (x < component_labels.shape[2])
        & (y >= 0)
        & (y < component_labels.shape[1])
        & (z >= 0)
        & (z < component_labels.shape[0])
    )
    occupied = np.zeros(len(x), dtype=bool)
    if bool(np.any(inside)):
        occupied[inside] = (
            component_labels[z[inside], y[inside], x[inside]] == shell_id
        )
    return occupied


def _diagonal_edge_contact_mask(
    starts: np.ndarray,
    ends: np.ndarray,
    *,
    component_labels: np.ndarray,
    shell_id: int,
) -> np.ndarray:
    """Locate voxel-diagonal boundary edges within one six-connected shell."""

    low = np.minimum(starts, ends)
    axis = np.argmax(starts != ends, axis=1)
    result = np.zeros(len(starts), dtype=bool)
    for current_axis in range(3):
        selected = np.flatnonzero(axis == current_axis)
        if len(selected) == 0:
            continue
        x = low[selected, 0]
        y = low[selected, 1]
        z = low[selected, 2]
        if current_axis == 0:
            samples = (
                (x, y - 1, z - 1),
                (x, y, z - 1),
                (x, y - 1, z),
                (x, y, z),
            )
        elif current_axis == 1:
            samples = (
                (x - 1, y, z - 1),
                (x, y, z - 1),
                (x - 1, y, z),
                (x, y, z),
            )
        else:
            samples = (
                (x - 1, y - 1, z),
                (x, y - 1, z),
                (x - 1, y, z),
                (x, y, z),
            )
        first, second, third, fourth = (
            _component_membership(
                component_labels,
                shell_id,
                sample_x,
                sample_y,
                sample_z,
            )
            for sample_x, sample_y, sample_z in samples
        )
        result[selected] = (
            (first & fourth & ~second & ~third)
            | (second & third & ~first & ~fourth)
        )
    return result


def _packed_segment_keys(
    token_coordinates: np.ndarray,
    segment_start: np.ndarray,
    segment_end: np.ndarray,
    *,
    coordinate_base: int,
) -> np.ndarray:
    """Pack boundary segments without full advanced-index coordinate copies."""

    keys = np.empty(len(segment_start), dtype=np.uint64)
    for block_start in range(0, len(keys), 65_536):
        block_end = min(block_start + 65_536, len(keys))
        first = token_coordinates[segment_start[block_start:block_end]]
        second = token_coordinates[segment_end[block_start:block_end]]
        axis = np.argmax(first != second, axis=1).astype(np.int32)
        low = np.minimum(first, second)
        high = np.maximum(first, second)
        rows = np.arange(len(first))
        fixed_first = np.where(axis == 0, low[:, 1], low[:, 0])
        fixed_second = np.where(axis == 2, low[:, 1], low[:, 2])
        keys[block_start:block_end] = _pack_grid_key(
            (
                axis,
                fixed_first,
                fixed_second,
                low[rows, axis],
                high[rows, axis],
            ),
            coordinate_base=coordinate_base,
        )
    return keys


class _DiagonalContactNormalizationRequired(ValueError):
    """Signal that a compact first pass left an open edge or T-junction."""


def _greedy_rectangles_python(
    mask: np.ndarray,
) -> list[tuple[int, int, int, int]]:
    """Cover a boolean plane with non-overlapping axis-aligned rectangles."""

    rows, _columns = mask.shape
    used = np.zeros_like(mask, dtype=bool)
    rectangles: list[tuple[int, int, int, int]] = []
    for row in range(rows):
        available = mask[row] & ~used[row]
        if not bool(np.any(available)):
            continue
        padded = np.pad(available, (1, 1), constant_values=False)
        transitions = np.diff(padded.astype(np.int8))
        starts = np.flatnonzero(transitions == 1)
        ends = np.flatnonzero(transitions == -1)
        for column, column_end in zip(starts, ends):
            if used[row, column]:
                continue
            row_end = row + 1
            while row_end < rows:
                candidate = mask[row_end, column:column_end]
                already_used = used[row_end, column:column_end]
                if not bool(np.all(candidate)) or bool(np.any(already_used)):
                    break
                row_end += 1
            used[row:row_end, column:column_end] = True
            rectangles.append(
                (int(column), row, int(column_end), row_end)
            )
    return rectangles


@njit(cache=True, fastmath=False, nogil=True)
def _greedy_rectangles_numba(mask: np.ndarray) -> np.ndarray:
    """Run the exact greedy partition without per-cell Python dispatch."""

    rows, columns = mask.shape
    # Long solid scanlines often collapse millions of faces into one rectangle.
    rectangles = np.empty((16, 4), dtype=np.int32)
    used = np.zeros(mask.shape, dtype=np.uint8)
    rectangle_count = 0

    for row in range(rows):
        column = 0
        while column < columns:
            if not mask[row, column] or used[row, column] != 0:
                column += 1
                continue

            column_end = column + 1
            while (
                column_end < columns
                and mask[row, column_end]
                and used[row, column_end] == 0
            ):
                column_end += 1

            row_end = row + 1
            while row_end < rows:
                complete = True
                for candidate_column in range(column, column_end):
                    if (
                        not mask[row_end, candidate_column]
                        or used[row_end, candidate_column] != 0
                    ):
                        complete = False
                        break
                if not complete:
                    break
                row_end += 1

            for mark_row in range(row, row_end):
                for mark_column in range(column, column_end):
                    used[mark_row, mark_column] = 1

            if rectangle_count == len(rectangles):
                larger = np.empty((2 * rectangle_count, 4), dtype=np.int32)
                larger[:rectangle_count] = rectangles
                rectangles = larger
            rectangles[rectangle_count, 0] = column
            rectangles[rectangle_count, 1] = row
            rectangles[rectangle_count, 2] = column_end
            rectangles[rectangle_count, 3] = row_end
            rectangle_count += 1
            column = column_end

    return rectangles[:rectangle_count]


def merge_boolean_rectangles(mask: np.ndarray) -> np.ndarray:
    """Merge a 2D boolean mask into exact non-overlapping rectangles.
    将二维布尔掩码精确合并为互不重叠的矩形。
    """

    candidate = np.ascontiguousarray(mask, dtype=bool)
    if candidate.ndim != 2:
        raise ValueError("rectangle merging expects a 2D boolean mask")
    if not bool(np.any(candidate)):
        return np.empty((0, 4), dtype=np.int32)
    if _NUMBA_AVAILABLE:
        return _greedy_rectangles_numba(candidate)
    rectangles = _greedy_rectangles_python(candidate)
    return np.asarray(rectangles, dtype=np.int32).reshape((-1, 4))


def _append_plane_patch_arrays(
    shell_chunks: list[np.ndarray],
    normal_chunks: list[np.ndarray],
    corner_chunks: list[np.ndarray],
    *,
    shell_id: int,
    direction: str,
    plane: int,
    mask: np.ndarray,
    origin: tuple[int, int, int],
) -> None:
    """Append one plane as compact arrays, bounding Python objects per plane."""

    rectangle_array = merge_boolean_rectangles(mask)
    if len(rectangle_array) == 0:
        return
    u0, v0, u1, v1 = rectangle_array.T
    count = len(rectangle_array)
    corners = np.empty((count, 4, 3), dtype=np.int32)

    axis = "xyz".index(direction[1])
    u_axis, v_axis = ((1, 2), (0, 2), (0, 1))[axis]
    corners[:, :, axis] = plane
    target = corners[:, ::-1] if direction in {"-x", "+y", "-z"} else corners
    target[:, 0, u_axis] = target[:, 3, u_axis] = u0
    target[:, 1, u_axis] = target[:, 2, u_axis] = u1
    target[:, 0, v_axis] = target[:, 1, v_axis] = v0
    target[:, 2, v_axis] = target[:, 3, v_axis] = v1
    corners += np.asarray(origin, dtype=np.int32)
    shell_chunks.append(np.full(count, shell_id, dtype=np.int32))
    normals = np.zeros((count, 3), dtype=np.int8)
    normals[:, axis] = -1 if direction[0] == "-" else 1
    normal_chunks.append(normals)
    corner_chunks.append(corners)


@njit(cache=True, fastmath=False, nogil=True)
def _merged_family_corners(
    planes: np.ndarray, axis: int, sign: int, origin: tuple[int, int, int],
) -> tuple[np.ndarray, int]:
    """Merge each exposed plane in traversal order, then fill one corner buffer."""
    plane_count, rows, columns = planes.shape
    mask = np.empty((rows, columns), dtype=np.bool_)
    active_planes = []
    partitions = []
    rectangle_count = 0
    exposed_count = 0
    for plane in range(plane_count):
        neighbor = plane + sign
        on_boundary = neighbor < 0 or neighbor >= plane_count
        count = 0
        for row in range(rows):
            for column in range(columns):
                visible = planes[plane, row, column] and (
                    on_boundary or not planes[neighbor, row, column]
                )
                mask[row, column] = visible
                count += visible
        if count:
            rectangles = _greedy_rectangles_numba(mask)
            active_planes.append(plane)
            partitions.append(rectangles)
            exposed_count += count
            rectangle_count += len(rectangles)

    corners = np.empty((rectangle_count, 4, 3), dtype=np.int32)
    u_axis = 1 if axis == 0 else 0
    v_axis = 1 if axis == 2 else 2
    reverse = (sign < 0) != (axis == 1)
    cursor = 0
    for i in range(len(active_planes)):
        fixed = origin[axis] + active_planes[i] + int(sign > 0)
        for rectangle in partitions[i]:
            u0, v0, u1, v1 = rectangle
            for corner in range(4):
                j = 3 - corner if reverse else corner
                corners[cursor, j, axis] = fixed
                corners[cursor, j, u_axis] = origin[u_axis] + (u1 if corner in (1, 2) else u0)
                corners[cursor, j, v_axis] = origin[v_axis] + (v1 if corner >= 2 else v0)
            cursor += 1
    return corners, exposed_count


def _component_patches(
    component: np.ndarray,
    *,
    shell_id: int,
    origin: tuple[int, int, int] = (0, 0, 0),
) -> tuple[_CompactPatches, int]:
    """Extract and merge the six exposed face families of one component."""

    shell_chunks: list[np.ndarray] = []
    normal_chunks: list[np.ndarray] = []
    corner_chunks: list[np.ndarray] = []
    exposed_count = 0

    for axis in range(3):
        planes = np.moveaxis(component, 2 - axis, 0)
        for sign in (-1, 1):
            if _NUMBA_AVAILABLE:
                corners, count = _merged_family_corners(planes, axis, sign, origin)
                if len(corners):
                    corner_chunks.append(corners)
                    normals = np.zeros((len(corners), 3), dtype=np.int8)
                    normals[:, axis] = sign
                    normal_chunks.append(normals)
                    shell_chunks.append(np.full(len(corners), shell_id, dtype=np.int32))
                    exposed_count += count
                continue

            direction = ("-" if sign < 0 else "+") + "xyz"[axis]
            for plane_index, plane in enumerate(planes):
                neighbor = plane_index + sign
                mask = plane if not 0 <= neighbor < len(planes) else plane & ~planes[neighbor]
                count = np.count_nonzero(mask)
                if count:
                    _append_plane_patch_arrays(
                        shell_chunks, normal_chunks, corner_chunks, shell_id=shell_id,
                        direction=direction, plane=plane_index + int(sign > 0), mask=mask,
                        origin=origin,
                    )
                    exposed_count += count
    if not shell_chunks:
        raise ValueError("Layered surface component produced no exposed patches")
    return (
        _CompactPatches(
            shell_ids=np.concatenate(shell_chunks),
            normals=np.concatenate(normal_chunks, axis=0),
            corners=np.concatenate(corner_chunks, axis=0),
        ),
        exposed_count,
    )


DENSE_SPLIT_TABLE_MAX_BYTES = 8 * 1024 * 1024


@njit(cache=True, fastmath=False, nogil=True)
def _rank_collinear_endpoints(
    first: np.ndarray,
    second: np.ndarray,
    axes: np.ndarray,
    axis: int,
    coordinates: np.ndarray,
    used: int,
    first_ranks: np.ndarray,
    counts: np.ndarray,
) -> int:
    """Sort one axis by its pair of fixed int32 coordinates, then rank each line."""
    edges = np.flatnonzero(axes == axis)
    line_keys = np.empty(len(edges), dtype=np.uint64)
    for i, edge in enumerate(edges):
        high = np.uint64(np.uint32(first[edge, (axis + 1) % 3]))
        low = np.uint64(np.uint32(first[edge, (axis + 2) % 3]))
        line_keys[i] = (high << np.uint64(32)) | low
    order = np.argsort(line_keys)
    begin = 0
    while begin < len(order):
        end = begin + 1
        while end < len(order) and line_keys[order[end]] == line_keys[order[begin]]:
            end += 1

        # Reuse the unused tail for sorting. Compact duplicates in place.
        line = coordinates[used:used + 2 * (end - begin)]
        for i in range(begin, end):
            edge = edges[order[i]]
            line[2 * (i - begin)] = first[edge, axis]
            line[2 * (i - begin) + 1] = second[edge, axis]
        line.sort()
        unique = 1
        for i in range(1, len(line)):
            if line[i] != line[unique - 1]:
                line[unique] = line[i]
                unique += 1
        points = line[:unique]
        for i in range(begin, end):
            edge = edges[order[i]]
            start = np.searchsorted(points, first[edge, axis])
            stop = np.searchsorted(points, second[edge, axis])
            first_ranks[edge] = used + start
            counts[edge] = abs(stop - start)
        used += unique
        begin = end
    return used


@njit(cache=True, fastmath=False, nogil=True)
def _split_sparse_patch_edges(
    first: np.ndarray,
    second: np.ndarray,
    axes: np.ndarray,
    first_ranks: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Emit consecutive collinear endpoints in original edge order and direction."""
    coordinates = np.empty(2 * len(axes), dtype=np.int32)
    counts = np.empty(len(axes), dtype=np.int32)
    used = 0
    for axis in range(3):
        used = _rank_collinear_endpoints(
            first, second, axes, axis, coordinates, used, first_ranks, counts,
        )
    # Shared corners can repeat many times. Drop the unused capacity before
    # allocating the two output arrays, which dominate on detailed artwork.
    coordinates = coordinates[:used].copy()
    starts = np.empty((counts.sum(), 3), dtype=np.int32)
    ends = np.empty_like(starts)
    out = 0
    for edge in range(len(axes)):
        axis = axes[edge]
        rank = first_ranks[edge]
        step = 1 if second[edge, axis] > first[edge, axis] else -1
        for _ in range(counts[edge]):
            starts[out] = first[edge]
            ends[out] = first[edge]
            starts[out, axis] = coordinates[rank]
            rank += step
            ends[out, axis] = coordinates[rank]
            out += 1
    return starts, ends, counts


@njit(cache=True, fastmath=False, nogil=True)
def _split_patch_edges_numba(
    edge_first: np.ndarray,
    edge_second: np.ndarray,
    edge_axis: np.ndarray,
    dense_budget: int = DENSE_SPLIT_TABLE_MAX_BYTES,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Split edges at every collinear endpoint on the exact integer lattice."""

    edge_count = len(edge_first)
    coordinate_minimum = edge_first[0].copy()
    coordinate_maximum = edge_first[0].copy()
    for edge_index in range(edge_count):
        zero_length = True
        for dimension in range(3):
            first_value = edge_first[edge_index, dimension]
            second_value = edge_second[edge_index, dimension]
            if first_value != second_value:
                zero_length = False
            if first_value < coordinate_minimum[dimension]:
                coordinate_minimum[dimension] = first_value
            if second_value < coordinate_minimum[dimension]:
                coordinate_minimum[dimension] = second_value
            if first_value > coordinate_maximum[dimension]:
                coordinate_maximum[dimension] = first_value
            if second_value > coordinate_maximum[dimension]:
                coordinate_maximum[dimension] = second_value
        if zero_length:
            raise ValueError("Layered mesh patch contains a zero-length edge")

    x_size = np.int64(coordinate_maximum[0]) - np.int64(coordinate_minimum[0]) + 1
    y_size = np.int64(coordinate_maximum[1]) - np.int64(coordinate_minimum[1]) + 1
    z_size = np.int64(coordinate_maximum[2]) - np.int64(coordinate_minimum[2]) + 1
    # A division test also works when the full bounding volume exceeds int64.
    if z_size > dense_budget // x_size // y_size:
        # At most two distinct endpoint ranks per edge. Most meshes fit int32.
        if edge_count <= np.iinfo(np.int32).max // 2:
            return _split_sparse_patch_edges(
                edge_first, edge_second, edge_axis, np.empty(edge_count, dtype=np.int32),
            )
        return _split_sparse_patch_edges(
            edge_first, edge_second, edge_axis, np.empty(edge_count, dtype=np.int64),
        )
    events = np.zeros((z_size, y_size, x_size), dtype=np.uint8)
    base_counts_by_edge = np.empty(edge_count, dtype=np.int32)

    for axis in range(3):
        events.fill(0)
        for edge_index in range(edge_count):
            if edge_axis[edge_index] != axis:
                continue
            events[
                edge_first[edge_index, 2] - coordinate_minimum[2],
                edge_first[edge_index, 1] - coordinate_minimum[1],
                edge_first[edge_index, 0] - coordinate_minimum[0],
            ] = 1
            events[
                edge_second[edge_index, 2] - coordinate_minimum[2],
                edge_second[edge_index, 1] - coordinate_minimum[1],
                edge_second[edge_index, 0] - coordinate_minimum[0],
            ] = 1

        for edge_index in range(edge_count):
            if edge_axis[edge_index] != axis:
                continue
            start_value = edge_first[edge_index, axis]
            end_value = edge_second[edge_index, axis]
            step = 1 if end_value > start_value else -1
            value = start_value + step
            segment_count = 0
            while True:
                x = edge_first[edge_index, 0]
                y = edge_first[edge_index, 1]
                z = edge_first[edge_index, 2]
                if axis == 0:
                    x = value
                elif axis == 1:
                    y = value
                else:
                    z = value
                if events[
                    z - coordinate_minimum[2],
                    y - coordinate_minimum[1],
                    x - coordinate_minimum[0],
                ] != 0:
                    segment_count += 1
                if value == end_value:
                    break
                value += step
            if segment_count <= 0:
                raise ValueError("Layered mesh patch contains a zero-length edge")
            base_counts_by_edge[edge_index] = segment_count

    base_offsets_by_edge = np.empty(len(edge_first) + 1, dtype=np.int64)
    base_offsets_by_edge[0] = 0
    for edge_index in range(edge_count):
        base_offsets_by_edge[edge_index + 1] = (
            base_offsets_by_edge[edge_index]
            + base_counts_by_edge[edge_index]
        )
    base_start = np.empty((int(base_offsets_by_edge[-1]), 3), dtype=np.int32)
    base_end = np.empty_like(base_start)

    for axis in range(3):
        events.fill(0)
        for edge_index in range(edge_count):
            if edge_axis[edge_index] != axis:
                continue
            events[
                edge_first[edge_index, 2] - coordinate_minimum[2],
                edge_first[edge_index, 1] - coordinate_minimum[1],
                edge_first[edge_index, 0] - coordinate_minimum[0],
            ] = 1
            events[
                edge_second[edge_index, 2] - coordinate_minimum[2],
                edge_second[edge_index, 1] - coordinate_minimum[1],
                edge_second[edge_index, 0] - coordinate_minimum[0],
            ] = 1

        for edge_index in range(edge_count):
            if edge_axis[edge_index] != axis:
                continue
            previous_value = edge_first[edge_index, axis]
            end_value = edge_second[edge_index, axis]
            step = 1 if end_value > previous_value else -1
            value = previous_value + step
            output_index = base_offsets_by_edge[edge_index]
            while True:
                x = edge_first[edge_index, 0]
                y = edge_first[edge_index, 1]
                z = edge_first[edge_index, 2]
                if axis == 0:
                    x = value
                elif axis == 1:
                    y = value
                else:
                    z = value
                if events[
                    z - coordinate_minimum[2],
                    y - coordinate_minimum[1],
                    x - coordinate_minimum[0],
                ] != 0:
                    base_start[output_index] = edge_first[edge_index]
                    base_end[output_index] = edge_first[edge_index]
                    base_start[output_index, axis] = previous_value
                    base_end[output_index, axis] = value
                    output_index += 1
                    previous_value = value
                if value == end_value:
                    break
                value += step
            if output_index != base_offsets_by_edge[edge_index + 1]:
                raise ValueError("Layered mesh patch split count changed")

    return base_start, base_end, base_counts_by_edge


def _split_patch_edges(
    edge_first: np.ndarray,
    edge_second: np.ndarray,
    edge_axis: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Split patch edges with one exact native-compiled lattice kernel."""

    first = np.ascontiguousarray(edge_first, dtype=np.int32)
    second = np.ascontiguousarray(edge_second, dtype=np.int32)
    axis = np.ascontiguousarray(edge_axis, dtype=np.int32)
    if (
        first.ndim != 2
        or first.shape[1:] != (3,)
        or second.shape != first.shape
        or axis.shape != (len(first),)
        or len(first) == 0
    ):
        raise ValueError("Layered mesh patch edges have invalid shape")
    if bool(np.any(np.all(first == second, axis=1))):
        raise ValueError("Layered mesh patch contains a zero-length edge")
    return _split_patch_edges_numba(first, second, axis, DENSE_SPLIT_TABLE_MAX_BYTES)


def _make_rectangle_ring_triangle_offsets(
    edge_lengths: tuple[int, int, int, int],
) -> np.ndarray:
    """Create local triangle indices for one split rectangle ring.

    A diagonal between opposite rectangle corners creates two right-triangle
    halves. Each half is filled as a zipper between its two subdivided legs.
    This preserves every boundary segment, adds no center vertex, and emits the
    minimum ``ring_length - 2`` non-degenerate triangles in linear time.
    """

    counts = tuple(int(value) for value in edge_lengths)
    if any(value <= 0 for value in counts):
        raise ValueError("Layered mesh rectangle ring has invalid edge lengths")
    ring_length = sum(counts)
    triangles: list[tuple[int, int, int]] = []

    def ring_token(offset: int) -> int:
        return offset % ring_length

    def write_half(
        *,
        apex_offset: int,
        backward_count: int,
        forward_count: int,
    ) -> None:
        apex = ring_token(apex_offset)
        backward_first = ring_token(apex_offset - 1)
        forward_first = ring_token(apex_offset + 1)
        triangles.append((apex, backward_first, forward_first))

        for step in range(2, backward_count + 1):
            triangles.append(
                (
                    ring_token(apex_offset - step + 1),
                    ring_token(apex_offset - step),
                    forward_first,
                )
            )

        backward_end = ring_token(apex_offset - backward_count)
        for step in range(2, forward_count + 1):
            triangles.append(
                (
                    backward_end,
                    ring_token(apex_offset + step),
                    ring_token(apex_offset + step - 1),
                )
            )

    first, second, third, fourth = counts
    write_half(
        apex_offset=first,
        backward_count=first,
        forward_count=second,
    )
    write_half(
        apex_offset=first + second + third,
        backward_count=third,
        forward_count=fourth,
    )
    result = np.asarray(triangles, dtype=np.uint32)
    if len(result) != ring_length - 2:
        raise ValueError("Layered mesh rectangle triangle count mismatch")
    result.setflags(write=False)
    return result


@lru_cache(maxsize=64)
def _cached_rectangle_ring_triangle_offsets(
    edge_lengths: tuple[int, int, int, int],
) -> np.ndarray:
    return _make_rectangle_ring_triangle_offsets(edge_lengths)


def _rectangle_ring_triangle_offsets(
    edge_lengths: np.ndarray,
) -> np.ndarray:
    """Return bounded-cache local triangles for one split rectangle.
    返回带有有界缓存的分割矩形局部三角面。
    """

    counts = tuple(int(value) for value in edge_lengths)
    if len(counts) != 4:
        raise ValueError("Layered mesh rectangle ring must have four edges")
    if sum(counts) <= 64:
        return _cached_rectangle_ring_triangle_offsets(counts)
    return _make_rectangle_ring_triangle_offsets(counts)


def _segment_pairs_have_material(
    first_segments: np.ndarray,
    second_segments: np.ndarray,
    *,
    segment_start: np.ndarray,
    segment_end: np.ndarray,
    segment_normal: np.ndarray,
    token_coordinates: np.ndarray,
    component_labels: np.ndarray,
    shell_id: int,
) -> np.ndarray:
    """Classify candidate pairings along four-incidence boundary segments."""

    first_normals = segment_normal[first_segments].astype(np.int64)
    second_normals = segment_normal[second_segments].astype(np.int64)
    orthogonal = np.einsum("ij,ij->i", first_normals, second_normals) == 0
    first_tokens = segment_start[first_segments]
    second_tokens = segment_end[first_segments]
    low = np.minimum(
        token_coordinates[first_tokens],
        token_coordinates[second_tokens],
    )
    high = np.maximum(
        token_coordinates[first_tokens],
        token_coordinates[second_tokens],
    )
    sample = np.floor_divide(
        low + (high - first_normals) - second_normals,
        4,
    )
    x, y, z = sample.T
    inside = (
        (x >= 0)
        & (x < component_labels.shape[2])
        & (y >= 0)
        & (y < component_labels.shape[1])
        & (z >= 0)
        & (z < component_labels.shape[0])
    )
    occupied = np.zeros(len(first_segments), dtype=bool)
    if bool(np.any(inside)):
        occupied[inside] = (
            component_labels[z[inside], y[inside], x[inside]] == shell_id
        )
    return orthogonal & occupied


def _segment_pair_token_relations(
    first_segments: np.ndarray,
    second_segments: np.ndarray,
    *,
    segment_start: np.ndarray,
    segment_end: np.ndarray,
    token_coordinates: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Return exact endpoint-equivalence relations for segment pairs."""

    first_start = segment_start[first_segments]
    first_end = segment_end[first_segments]
    second_start = segment_start[second_segments]
    second_end = segment_end[second_segments]
    same_direction = np.all(
        token_coordinates[first_start] == token_coordinates[second_start],
        axis=1,
    )
    reverse_direction = np.all(
        token_coordinates[first_start] == token_coordinates[second_end],
        axis=1,
    )
    if not bool(np.all(same_direction ^ reverse_direction)):
        raise ValueError("Layered mesh boundary segments do not match")
    related_start = np.where(same_direction, second_start, second_end)
    related_end = np.where(same_direction, second_end, second_start)
    return (
        np.concatenate((first_start, first_end)).astype(np.int64, copy=False),
        np.concatenate((related_start, related_end)).astype(np.int64, copy=False),
    )


def _token_components_from_segment_pairs(
    *,
    token_count: int,
    token_coordinates: np.ndarray,
    segment_start: np.ndarray,
    segment_end: np.ndarray,
    segment_normal: np.ndarray,
    segment_order: np.ndarray,
    segment_group_starts: np.ndarray,
    segment_group_counts: np.ndarray,
    component_labels: np.ndarray,
    shell_id: int,
) -> np.ndarray:
    """Resolve shared token identities with vectorized sparse connectivity."""

    paired_first: list[np.ndarray] = []
    paired_second: list[np.ndarray] = []
    four_surface_segments: np.ndarray | None = None

    two_groups = np.flatnonzero(segment_group_counts == 2)
    if len(two_groups) > 0:
        two_starts = segment_group_starts[two_groups]
        paired_first.append(segment_order[two_starts])
        paired_second.append(segment_order[two_starts + 1])

    four_groups = np.flatnonzero(segment_group_counts == 4)
    if len(four_groups) > 0:
        four_starts = segment_group_starts[four_groups]
        instances = segment_order[four_starts[:, None] + np.arange(4)]
        pair_01 = _segment_pairs_have_material(
            instances[:, 0],
            instances[:, 1],
            segment_start=segment_start,
            segment_end=segment_end,
            segment_normal=segment_normal,
            token_coordinates=token_coordinates,
            component_labels=component_labels,
            shell_id=shell_id,
        )
        pair_02 = _segment_pairs_have_material(
            instances[:, 0],
            instances[:, 2],
            segment_start=segment_start,
            segment_end=segment_end,
            segment_normal=segment_normal,
            token_coordinates=token_coordinates,
            component_labels=component_labels,
            shell_id=shell_id,
        )
        pair_03 = _segment_pairs_have_material(
            instances[:, 0],
            instances[:, 3],
            segment_start=segment_start,
            segment_end=segment_end,
            segment_normal=segment_normal,
            token_coordinates=token_coordinates,
            component_labels=component_labels,
            shell_id=shell_id,
        )
        pair_12 = _segment_pairs_have_material(
            instances[:, 1],
            instances[:, 2],
            segment_start=segment_start,
            segment_end=segment_end,
            segment_normal=segment_normal,
            token_coordinates=token_coordinates,
            component_labels=component_labels,
            shell_id=shell_id,
        )
        pair_13 = _segment_pairs_have_material(
            instances[:, 1],
            instances[:, 3],
            segment_start=segment_start,
            segment_end=segment_end,
            segment_normal=segment_normal,
            token_coordinates=token_coordinates,
            component_labels=component_labels,
            shell_id=shell_id,
        )
        pair_23 = _segment_pairs_have_material(
            instances[:, 2],
            instances[:, 3],
            segment_start=segment_start,
            segment_end=segment_end,
            segment_normal=segment_normal,
            token_coordinates=token_coordinates,
            component_labels=component_labels,
            shell_id=shell_id,
        )
        matching = np.column_stack(
            (
                pair_01 & pair_23,
                pair_02 & pair_13,
                pair_03 & pair_12,
            )
        )
        if not bool(np.all(np.count_nonzero(matching, axis=1) == 1)):
            raise ValueError("Layered mesh could not separate a diagonal edge contact")
        matching_index = np.argmax(matching, axis=1)
        first_lookup = np.asarray([[0, 2], [0, 1], [0, 1]], dtype=np.int64)
        second_lookup = np.asarray([[1, 3], [2, 3], [3, 2]], dtype=np.int64)
        rows = np.arange(len(instances))[:, None]
        selected_first = instances[rows, first_lookup[matching_index]]
        selected_second = instances[rows, second_lookup[matching_index]]
        four_surface_segments = selected_first
        paired_first.append(selected_first.reshape(-1))
        paired_second.append(selected_second.reshape(-1))

    if not paired_first:
        raise ValueError("Layered mesh boundary has no paired segments")
    first_segments = np.concatenate(paired_first)
    second_segments = np.concatenate(paired_second)
    relation_first, relation_second = _segment_pair_token_relations(
        first_segments,
        second_segments,
        segment_start=segment_start,
        segment_end=segment_end,
        token_coordinates=token_coordinates,
    )
    graph = sparse.csr_matrix(
        (
            np.ones(len(relation_first), dtype=np.uint8),
            (relation_first, relation_second),
        ),
        shape=(token_count, token_count),
    )
    _component_count, token_to_vertex = sparse.csgraph.connected_components(
        graph,
        directed=False,
        return_labels=True,
    )
    if four_surface_segments is not None:
        surface_start = token_to_vertex[segment_start[four_surface_segments]]
        surface_end = token_to_vertex[segment_end[four_surface_segments]]
        surface_low = np.minimum(surface_start, surface_end)
        surface_high = np.maximum(surface_start, surface_end)
        collapsed = (
            (surface_low[:, 0] == surface_low[:, 1])
            & (surface_high[:, 0] == surface_high[:, 1])
        )
        if bool(np.any(collapsed)):
            raise _DiagonalContactNormalizationRequired(
                "Layered surface contact needs one local edge subdivision"
            )
    return token_to_vertex.astype(np.uint32, copy=False)


def _mesh_arrays_from_patches(
    patches: _CompactPatches,
    *,
    component_labels: np.ndarray,
    shell_id: int,
    normalize_diagonal_contacts: bool = True,
) -> tuple[np.ndarray, np.ndarray, int]:
    patch_count = len(patches)
    if patch_count == 0:
        raise ValueError("Layered surface meshing received no patches")

    edge_first = patches.corners.reshape((-1, 3))
    edge_second = np.roll(patches.corners, -1, axis=1).reshape((-1, 3))
    edge_delta = edge_second - edge_first
    edge_axis = np.argmax(edge_delta != 0, axis=1).astype(np.int32)
    if not bool(np.all(patches.shell_ids == patches.shell_ids[0])):
        raise ValueError("Compact meshing accepts one six-connected component")
    base_start, base_end, base_counts_by_edge = _split_patch_edges(
        edge_first,
        edge_second,
        edge_axis,
    )

    if normalize_diagonal_contacts:
        base_nonmanifold = _diagonal_edge_contact_mask(
            base_start,
            base_end,
            component_labels=component_labels,
            shell_id=shell_id,
        )
    else:
        base_nonmanifold = np.zeros(len(base_start), dtype=bool)
    del (
        edge_delta,
        edge_axis,
    )

    edge_base_offsets = np.empty(len(base_counts_by_edge) + 1, dtype=np.int64)
    edge_base_offsets[0] = 0
    np.cumsum(base_counts_by_edge, out=edge_base_offsets[1:])
    extra_by_edge = np.add.reduceat(
        base_nonmanifold.astype(np.int32),
        edge_base_offsets[:-1],
    )
    ring_counts_by_edge = base_counts_by_edge + extra_by_edge
    ring_lengths = ring_counts_by_edge.reshape((patch_count, 4)).sum(axis=1)
    boundary_token_count = int(ring_lengths.sum())
    token_count = boundary_token_count
    face_count = int((ring_lengths - 2).sum())
    if token_count > np.iinfo(np.uint32).max:
        raise ValueError("Layered surface component exceeds uint32 lattice indices")

    # Coordinates are doubled exact integers. Most raster grids fit int32;
    # retain int64 for the larger domain, including the final Y-axis flip.
    coordinate_dtype = (
        np.int32
        if 2 * int(patches.corners.max()) <= np.iinfo(np.int32).max
        else np.int64
    )
    token_coordinates = np.empty((token_count, 3), dtype=coordinate_dtype)
    faces_by_token = np.empty((face_count, 3), dtype=np.uint32)
    segment_start = np.empty(boundary_token_count, dtype=np.uint32)
    segment_end = np.empty(boundary_token_count, dtype=np.uint32)
    segment_normal = np.empty((boundary_token_count, 3), dtype=np.int8)
    patch_token_offsets = np.empty(patch_count + 1, dtype=np.int64)
    patch_token_offsets[0] = 0
    np.cumsum(ring_lengths, out=patch_token_offsets[1:])
    patch_face_offsets = np.empty(patch_count + 1, dtype=np.int64)
    patch_face_offsets[0] = 0
    np.cumsum(ring_lengths - 2, out=patch_face_offsets[1:])

    if bool(np.any(base_nonmanifold)):
        # Insert a midpoint immediately after each diagonally shared segment.
        # Every boundary retains the original traversal and token order.
        starts = np.arange(len(base_start), dtype=np.int64)
        starts[1:] += np.cumsum(base_nonmanifold[:-1])
        token_coordinates[starts] = np.multiply(base_start, 2, dtype=coordinate_dtype)
        token_coordinates[starts[base_nonmanifold] + 1] = np.add(
            base_start[base_nonmanifold], base_end[base_nonmanifold], dtype=coordinate_dtype,
        )
        if starts[-1] + 1 + int(base_nonmanifold[-1]) != token_count:
            raise ValueError("Layered mesh compact allocation count mismatch")
    else:
        np.multiply(base_start, 2, out=token_coordinates, dtype=coordinate_dtype)
    segment_start[:] = np.arange(boundary_token_count, dtype=np.uint32)
    segment_end[:] = segment_start + np.uint32(1)
    segment_end[patch_token_offsets[1:] - 1] = patch_token_offsets[
        :-1
    ].astype(np.uint32)
    segment_normal[:] = np.repeat(
        patches.normals,
        ring_lengths,
        axis=0,
    )

    four_patch_indices = np.flatnonzero(ring_lengths == 4)
    if len(four_patch_indices) > 0:
        ring_begins = patch_token_offsets[four_patch_indices].astype(np.uint32)
        face_begins = patch_face_offsets[four_patch_indices]
        faces_by_token[face_begins] = np.column_stack(
            (ring_begins, ring_begins + 2, ring_begins + 1)
        )
        faces_by_token[face_begins + 1] = np.column_stack(
            (ring_begins, ring_begins + 3, ring_begins + 2)
        )
    non_four_patch_indices = np.flatnonzero(ring_lengths != 4)
    for patch_index in non_four_patch_indices:
        ring_begin = int(patch_token_offsets[patch_index])
        face_begin = int(patch_face_offsets[patch_index])
        triangle_offsets = _rectangle_ring_triangle_offsets(
            ring_counts_by_edge[patch_index * 4 : (patch_index + 1) * 4]
        )
        np.add(
            triangle_offsets,
            np.uint32(ring_begin),
            out=faces_by_token[
                face_begin : face_begin + len(triangle_offsets)
            ],
        )
    normalized = int(np.count_nonzero(base_nonmanifold) // 4)
    del (
        edge_first,
        edge_second,
        base_counts_by_edge,
        base_start,
        base_end,
        base_nonmanifold,
        edge_base_offsets,
        extra_by_edge,
        ring_counts_by_edge,
        ring_lengths,
        patch_token_offsets,
        patch_face_offsets,
    )

    doubled_coordinate_base = max(3, int(token_coordinates.max()) + 1)
    segment_keys = _packed_segment_keys(
        token_coordinates,
        segment_start,
        segment_end,
        coordinate_base=doubled_coordinate_base,
    )
    (
        _unique_segment_keys,
        segment_inverse,
        segment_group_counts,
        segment_order,
    ) = _rank_packed_keys(segment_keys)
    segment_group_starts = np.empty(len(segment_group_counts), dtype=np.int64)
    segment_group_starts[0] = 0
    if len(segment_group_counts) > 1:
        np.cumsum(
            segment_group_counts[:-1],
            out=segment_group_starts[1:],
        )
    if bool(np.any((segment_group_counts != 2) & (segment_group_counts != 4))):
        raise ValueError("Layered mesh boundary segment has unsupported incidence")
    del (
        segment_keys,
        _unique_segment_keys,
        segment_inverse,
    )

    token_to_vertex = _token_components_from_segment_pairs(
        token_count=token_count,
        token_coordinates=token_coordinates,
        segment_start=segment_start,
        segment_end=segment_end,
        segment_normal=segment_normal,
        segment_order=segment_order,
        segment_group_starts=segment_group_starts,
        segment_group_counts=segment_group_counts,
        component_labels=component_labels,
        shell_id=shell_id,
    )

    del (
        segment_start,
        segment_end,
        segment_normal,
        segment_order,
        segment_group_starts,
        segment_group_counts,
    )

    _vertex_labels, representative_tokens = np.unique(
        token_to_vertex,
        return_index=True,
    )
    exact_world_doubled = token_coordinates[representative_tokens]
    faces = token_to_vertex[faces_by_token].astype(np.uint32, copy=False)
    del (
        _vertex_labels,
        representative_tokens,
        token_coordinates,
        token_to_vertex,
        faces_by_token,
    )

    return exact_world_doubled, faces, normalized


def mesh_components(
    mask: np.ndarray, origins: np.ndarray, height: int, normalize: bool,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    patches, exposed = _component_patches(mask, shell_id=1)
    try:
        exact, faces, normalized = _mesh_arrays_from_patches(
            patches, component_labels=mask, shell_id=1, normalize_diagonal_contacts=normalize,
        )
    except _DiagonalContactNormalizationRequired:
        if normalize:
            raise
        exact, faces, normalized = _mesh_arrays_from_patches(
            patches, component_labels=mask, shell_id=1, normalize_diagonal_contacts=True,
        )

    copies, nv, nf = len(origins), len(exact), len(faces)
    if copies * nv > np.iinfo(np.uint32).max:
        raise ValueError("Layered mesh component template exceeds uint32 indices")
    vertices = np.empty((copies * nv, 3), dtype=np.float32)
    unsafe = []
    block = max(1, 65_536 // nv)
    for start in range(0, copies, block):
        stop = min(copies, start + block)
        xyz = (exact[None] + 2 * origins[start:stop, None]).reshape(-1, 3)
        xyz[:, 1] = 2 * height - xyz[:, 1]
        vertices[start * nv:stop * nv] = xyz.astype(np.float32) * np.float32(0.5)
        if xyz.max() >= 1 << 24:
            unsafe.append(xyz[np.any(xyz >= 1 << 24, axis=1)])
    offsets = np.arange(copies, dtype=np.int64)
    ranges = np.column_stack((offsets * nv, (offsets + 1) * nv, offsets * nf, (offsets + 1) * nf))
    if copies > 1:
        faces = (faces[None] + (offsets * nv).astype(np.uint32)[:, None, None]).reshape(-1, 3)
    stats = np.asarray([exposed, len(patches), normalized], dtype=np.int64)
    return vertices, faces, ranges, stats, np.concatenate(unsafe) if unsafe else np.zeros((0, 3), dtype=np.int64)


def _delta_e00_scalar_components(
    lightness1: float,
    a1: float,
    b1: float,
    lightness2: float,
    a2: float,
    b2: float,
) -> float:
    chroma1 = math.sqrt(a1 * a1 + b1 * b1)
    chroma2 = math.sqrt(a2 * a2 + b2 * b2)
    mean_chroma = (chroma1 + chroma2) / 2.0
    mean_chroma_seventh = mean_chroma**7
    compensation = 0.5 * (
        1.0
        - math.sqrt(
            mean_chroma_seventh / (mean_chroma_seventh + 25.0**7)
        )
    )

    adjusted_a1 = a1 * (1.0 + compensation)
    adjusted_a2 = a2 * (1.0 + compensation)
    adjusted_chroma1 = math.sqrt(adjusted_a1**2 + b1**2)
    adjusted_chroma2 = math.sqrt(adjusted_a2**2 + b2**2)
    hue1 = math.degrees(math.atan2(b1, adjusted_a1)) % 360.0
    hue2 = math.degrees(math.atan2(b2, adjusted_a2)) % 360.0

    delta_lightness = lightness2 - lightness1
    delta_chroma = adjusted_chroma2 - adjusted_chroma1
    if adjusted_chroma1 * adjusted_chroma2 == 0.0:
        delta_hue_degrees = 0.0
    elif abs(hue2 - hue1) <= 180.0:
        delta_hue_degrees = hue2 - hue1
    elif hue2 - hue1 > 180.0:
        delta_hue_degrees = hue2 - hue1 - 360.0
    else:
        delta_hue_degrees = hue2 - hue1 + 360.0
    delta_hue = (
        2.0
        * math.sqrt(adjusted_chroma1 * adjusted_chroma2)
        * math.sin(math.radians(delta_hue_degrees / 2.0))
    )

    mean_lightness = (lightness1 + lightness2) / 2.0
    mean_adjusted_chroma = (adjusted_chroma1 + adjusted_chroma2) / 2.0
    if adjusted_chroma1 * adjusted_chroma2 == 0.0:
        mean_hue = hue1 + hue2
    elif abs(hue1 - hue2) <= 180.0:
        mean_hue = (hue1 + hue2) / 2.0
    elif hue1 + hue2 < 360.0:
        mean_hue = (hue1 + hue2 + 360.0) / 2.0
    else:
        mean_hue = (hue1 + hue2 - 360.0) / 2.0

    hue_rotation = (
        1.0
        - 0.17 * math.cos(math.radians(mean_hue - 30.0))
        + 0.24 * math.cos(math.radians(2.0 * mean_hue))
        + 0.32 * math.cos(math.radians(3.0 * mean_hue + 6.0))
        - 0.20 * math.cos(math.radians(4.0 * mean_hue - 63.0))
    )
    lightness_scale = 1.0 + (
        0.015 * (mean_lightness - 50.0) ** 2
        / math.sqrt(20.0 + (mean_lightness - 50.0) ** 2)
    )
    chroma_scale = 1.0 + 0.045 * mean_adjusted_chroma
    hue_scale = 1.0 + 0.015 * mean_adjusted_chroma * hue_rotation

    mean_adjusted_chroma_seventh = mean_adjusted_chroma**7
    rotation_chroma = 2.0 * math.sqrt(
        mean_adjusted_chroma_seventh
        / (mean_adjusted_chroma_seventh + 25.0**7)
    )
    rotation_angle = 30.0 * math.exp(-((mean_hue - 275.0) / 25.0) ** 2)
    rotation_term = -math.sin(math.radians(2.0 * rotation_angle)) * rotation_chroma

    lightness_term = delta_lightness / lightness_scale
    chroma_term = delta_chroma / chroma_scale
    hue_term = delta_hue / hue_scale
    return math.sqrt(
        lightness_term**2
        + chroma_term**2
        + hue_term**2
        + rotation_term * chroma_term * hue_term
    )


_delta_e00_numba_components = njit(cache=True, fastmath=False)(
    _delta_e00_scalar_components
)


def _delta_e00_scalar(lab1: np.ndarray, lab2: np.ndarray) -> float:
    first = np.asarray(lab1, dtype=np.float64)
    second = np.asarray(lab2, dtype=np.float64)
    return _delta_e00_scalar_components(
        float(first[0]),
        float(first[1]),
        float(first[2]),
        float(second[0]),
        float(second[1]),
        float(second[2]),
    )


@njit(cache=True, fastmath=False)
def _delta_e00_numba_scalar(lab1: np.ndarray, lab2: np.ndarray) -> float:
    return _delta_e00_numba_components(
        lab1[0],
        lab1[1],
        lab1[2],
        lab2[0],
        lab2[1],
        lab2[2],
    )


@njit(nogil=True, fastmath=False, cache=True)
def search_exact(
    target_lab: np.ndarray,
    candidate_lab: np.ndarray,
    minimum_actual_layer_counts: np.ndarray,
    max_layer_reachable: np.ndarray,
    min_layer_count: int,
    max_layer_count: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    target_count = target_lab.shape[0]
    candidate_count = candidate_lab.shape[0]
    cap_count = max_layer_count - min_layer_count + 1
    best_indices = np.full((target_count, cap_count), -1, dtype=np.int64)
    best_values = np.full((target_count, cap_count), np.inf, dtype=np.float64)
    fixed_max_values = np.full(target_count, np.inf, dtype=np.float64)

    for target_index in range(target_count):
        target_lightness = target_lab[target_index, 0]
        target_a = target_lab[target_index, 1]
        target_b = target_lab[target_index, 2]
        for candidate_index in range(candidate_count):
            candidate_value = _delta_e00_numba_components(
                target_lightness,
                target_a,
                target_b,
                candidate_lab[candidate_index, 0],
                candidate_lab[candidate_index, 1],
                candidate_lab[candidate_index, 2],
            )
            first_cap = minimum_actual_layer_counts[candidate_index]
            if first_cap < min_layer_count:
                first_cap = min_layer_count
            first_cap_offset = first_cap - min_layer_count
            for cap_index in range(first_cap_offset, cap_count):
                current_value = best_values[target_index, cap_index]
                current_index = best_indices[target_index, cap_index]
                if candidate_value < current_value or (
                    candidate_value == current_value
                    and (current_index < 0 or candidate_index < current_index)
                ):
                    best_values[target_index, cap_index] = candidate_value
                    best_indices[target_index, cap_index] = candidate_index

            if (
                max_layer_reachable[candidate_index]
                and candidate_value < fixed_max_values[target_index]
            ):
                fixed_max_values[target_index] = candidate_value

    return best_indices, best_values, fixed_max_values
