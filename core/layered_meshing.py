"""Exact indexed surfaces for labeled Z/Y/X voxel volumes.

This module deliberately keeps topology on an integer lattice until the final
Trimesh materialization.  It emits only exposed material faces, while retaining
separate index domains for volumes that merely touch at an edge or a point.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from itertools import chain

import numpy as np
import trimesh
from scipy import ndimage

from core._kernel_backend import kernels
from core.mesh_export_parts import MeshExportPartRange, set_mesh_export_part_ranges
from core.layered_z import map_doubled_layer_z, validate_layer_z_edges


_CUBOID_FACE_TEMPLATE = np.asarray(
    [
        [0, 2, 1],
        [0, 3, 2],
        [4, 5, 6],
        [4, 6, 7],
        [0, 1, 5],
        [0, 5, 4],
        [1, 2, 6],
        [1, 6, 5],
        [2, 3, 7],
        [2, 7, 6],
        [3, 0, 4],
        [3, 4, 7],
    ],
    dtype=np.uint32,
)
_COMPONENT_SIGNATURE_MAX_WORKING_BYTES = 8 * 1024 * 1024
_COMPONENT_COUNT_BLOCK_VOXELS = 1_048_576
_CONTACT_COUNT_BLOCK_VOXELS = 1_048_576


@dataclass(frozen=True)
class LayeredMeshPolicy:
    """Validation policy for labeled surface construction.
    标签表面构建的验证策略。
    """

    validate_output: bool = False


@dataclass(frozen=True)
class LayeredMeshStats:
    """Observable size counters for one material mesh.
    单个材料网格的可观测规模统计。
    """

    source_voxel_count: int
    component_count: int
    exposed_unit_face_count: int
    merged_patch_count: int
    component_chunk_count: int
    peak_component_patch_count: int
    vertex_count: int
    face_count: int
    lattice_float32_bytes: int
    materialized_bytes: int
    source_contact_edge_pair_count: int
    source_contact_point_pair_count: int
    source_contact_normalized_edge_count: int


class _LatticeFloat32Audit:
    """Audit the pre-transform lattice float32 materialization.

    This is not the final 3MF writer-domain audit.  The writer must separately
    validate coordinates after S07 scale and object translation are applied.
    """

    _MAX_EXACT_DOUBLED_COORDINATE = 1 << 24

    def __init__(self) -> None:
        self._unsafe_float32_coordinates: dict[
            tuple[int, int, int], tuple[int, int, int]
        ] = {}
        self.source_contact_normalized_edge_count = 0

    def observe(
        self,
        exact_world_doubled: np.ndarray,
        float32_vertices: np.ndarray,
    ) -> None:
        unsafe = np.any(
            np.abs(exact_world_doubled)
            >= self._MAX_EXACT_DOUBLED_COORDINATE,
            axis=1,
        )
        if not bool(np.any(unsafe)):
            return

        float32_bits = np.ascontiguousarray(float32_vertices).view(np.uint32)
        for index in np.flatnonzero(unsafe):
            float32_key = tuple(int(value) for value in float32_bits[index])
            exact_key = tuple(int(value) for value in exact_world_doubled[index])
            previous = self._unsafe_float32_coordinates.get(float32_key)
            if previous is not None and previous != exact_key:
                raise ValueError(
                    "Distinct exact lattice vertices collide in the float32 "
                    "lattice float32 collision audit"
                )
            self._unsafe_float32_coordinates[float32_key] = exact_key

    def exact_coordinates(self, vertices: np.ndarray) -> np.ndarray:
        """Recover audited compact coordinates before mapping a physical Z schedule."""
        exact = np.rint(vertices.astype(np.float64) * 2).astype(np.int64)
        if self._unsafe_float32_coordinates:
            bits = np.ascontiguousarray(vertices).view(np.uint32)
            unsafe = np.any(np.abs(exact) >= self._MAX_EXACT_DOUBLED_COORDINATE, axis=1)
            for index in np.flatnonzero(unsafe):
                key = tuple(int(value) for value in bits[index])
                exact[index] = self._unsafe_float32_coordinates.get(key, tuple(exact[index]))
        return exact


class _DiagonalContactNormalizationRequired(ValueError):
    """Signal that a compact first pass left an open edge or T-junction."""


def merge_boolean_rectangles(mask: np.ndarray) -> np.ndarray:
    """Merge a 2D boolean mask into exact non-overlapping rectangles.
    将二维布尔掩码精确合并为互不重叠的矩形。
    """

    candidate = np.ascontiguousarray(mask, dtype=bool)
    if candidate.ndim != 2:
        raise ValueError("rectangle merging expects a 2D boolean mask")
    return kernels.merge_boolean_rectangles(candidate)


def group_identical_material_layers(
    voxel_matrix: np.ndarray,
    material_id: int,
) -> list[tuple[int, int, np.ndarray]]:
    """Group consecutive equal material masks without changing XY coverage.
    合并连续且相同的材料掩码层，不改变 XY 覆盖。
    """

    volume = np.asarray(voxel_matrix)
    if volume.ndim != 3:
        raise ValueError("material layer grouping expects a 3D voxel matrix")
    groups: list[tuple[int, int, np.ndarray]] = []
    previous_mask: np.ndarray | None = None
    start_z = 0
    for z_index in range(volume.shape[0]):
        current_mask = volume[z_index] == int(material_id)
        if not bool(np.any(current_mask)):
            if previous_mask is not None:
                groups.append((start_z, z_index - 1, previous_mask))
                previous_mask = None
            continue
        if previous_mask is None:
            start_z = z_index
            previous_mask = current_mask
        elif not np.array_equal(current_mask, previous_mask):
            groups.append((start_z, z_index - 1, previous_mask))
            start_z = z_index
            previous_mask = current_mask
    if previous_mask is not None:
        groups.append((start_z, volume.shape[0] - 1, previous_mask))
    return groups


def _cuboid_component_arrays(
    origins: np.ndarray,
    ends: np.ndarray,
    *,
    height_px: int,
    lattice_audit: _LatticeFloat32Audit,
) -> tuple[np.ndarray, np.ndarray]:
    """Materialize many independent integer cuboids in one bounded batch."""

    component_count = len(origins)
    if component_count == 0 or origins.shape != ends.shape or origins.shape[1:] != (3,):
        raise ValueError("Layered mesh cuboid batch has invalid bounds")
    if bool(np.any(ends <= origins)):
        raise ValueError("Layered mesh cuboid batch has empty bounds")
    if component_count * 8 > np.iinfo(np.uint32).max:
        raise ValueError("Layered mesh cuboid batch exceeds uint32 lattice indices")

    x0, y0, z0 = origins.T.astype(np.int64, copy=False)
    x1, y1, z1 = ends.T.astype(np.int64, copy=False)
    world_y0 = np.int64(height_px) - y1
    world_y1 = np.int64(height_px) - y0
    exact_world_doubled = np.empty((component_count, 8, 3), dtype=np.int64)
    exact_world_doubled[:, [0, 3, 4, 7], 0] = (x0 * 2)[:, None]
    exact_world_doubled[:, [1, 2, 5, 6], 0] = (x1 * 2)[:, None]
    exact_world_doubled[:, [0, 1, 4, 5], 1] = (world_y0 * 2)[:, None]
    exact_world_doubled[:, [2, 3, 6, 7], 1] = (world_y1 * 2)[:, None]
    exact_world_doubled[:, :4, 2] = (z0 * 2)[:, None]
    exact_world_doubled[:, 4:, 2] = (z1 * 2)[:, None]

    vertices = exact_world_doubled.reshape((-1, 3)).astype(np.float32)
    vertices *= np.float32(0.5)
    lattice_audit.observe(exact_world_doubled.reshape((-1, 3)), vertices)
    offsets = (np.arange(component_count, dtype=np.uint32) * np.uint32(8)).reshape(
        (-1, 1, 1)
    )
    faces = (_CUBOID_FACE_TEMPLATE[None, :, :] + offsets).reshape((-1, 3))
    return vertices, faces


def _component_bound_arrays(
    component_bounds: list[tuple[slice, slice, slice] | None],
) -> tuple[np.ndarray, np.ndarray]:
    """Convert SciPy Z/Y/X component slices into compact X/Y/Z arrays."""

    origins = np.empty((len(component_bounds), 3), dtype=np.int32)
    ends = np.empty_like(origins)
    for index, bounds in enumerate(component_bounds):
        if bounds is None:
            raise ValueError("Layered mesh component labels are not contiguous")
        z_bounds, y_bounds, x_bounds = bounds
        origins[index] = (x_bounds.start, y_bounds.start, z_bounds.start)
        ends[index] = (x_bounds.stop, y_bounds.stop, z_bounds.stop)
    return origins, ends


def _indexed_face_edges_are_paired(faces: np.ndarray) -> bool:
    """Check indexed edge closure without scanning coordinates or volume.
    仅检查索引边闭合，不扫描坐标或体积。
    """

    if faces.ndim != 2 or faces.shape[1] != 3 or len(faces) == 0:
        return False
    edge_keys = np.empty(len(faces) * 3, dtype=np.uint64)
    output_offset = 0
    for first_column, second_column in ((0, 1), (1, 2), (2, 0)):
        for start in range(0, len(faces), 65_536):
            face_block = faces[start : start + 65_536]
            first = face_block[:, first_column]
            second = face_block[:, second_column]
            low = np.minimum(first, second).astype(np.uint64)
            high = np.maximum(first, second).astype(np.uint64)
            block_length = len(face_block)
            edge_keys[output_offset : output_offset + block_length] = (
                (low << np.uint64(32)) | high
            )
            output_offset += block_length
    edge_keys.sort(kind="quicksort")
    return bool(
        len(edge_keys) % 2 == 0
        and np.all(edge_keys[0::2] == edge_keys[1::2])
        and np.all(edge_keys[1:-1:2] != edge_keys[2::2])
    )


def _validate_component_arrays(
    vertices: np.ndarray,
    faces: np.ndarray,
    *,
    expected_volume: int,
) -> None:
    """Validate one bounded component before its compact arrays are retained."""

    if faces.ndim != 2 or faces.shape[1] != 3 or len(faces) == 0:
        raise ValueError("Layered surface meshing produced no triangles")
    if int(faces.min()) < 0 or int(faces.max()) >= len(vertices):
        raise ValueError("Layered surface meshing produced an invalid index")
    if np.any(
        (faces[:, 0] == faces[:, 1])
        | (faces[:, 1] == faces[:, 2])
        | (faces[:, 2] == faces[:, 0])
    ):
        raise ValueError("Layered surface meshing produced an index-degenerate triangle")

    signed_six_volume_terms: list[float] = []
    for start in range(0, len(faces), 65_536):
        face_block = faces[start : start + 65_536]
        triangles = vertices[face_block].astype(np.float64, copy=False)
        twice_area = np.linalg.norm(
            np.cross(
                triangles[:, 1] - triangles[:, 0],
                triangles[:, 2] - triangles[:, 0],
            ),
            axis=1,
        )
        if np.any(twice_area == 0.0):
            raise ValueError(
                "Layered surface meshing produced a coordinate-degenerate triangle"
            )
        signed_six_volume_terms.append(
            float(
                np.einsum(
                    "ij,ij->i",
                    triangles[:, 0],
                    np.cross(triangles[:, 1], triangles[:, 2]),
                ).sum()
            )
        )

    if not _indexed_face_edges_are_paired(faces):
        raise _DiagonalContactNormalizationRequired(
            "Layered surface meshing produced an open edge or T-junction"
        )
    signed_volume = math.fsum(signed_six_volume_terms) / 6.0
    volume_tolerance = max(
        1e-9,
        abs(float(expected_volume)) * np.finfo(np.float64).eps * 64.0,
    )
    if not np.isclose(
        signed_volume,
        float(expected_volume),
        rtol=0.0,
        atol=volume_tolerance,
    ):
        raise ValueError("Layered surface meshing changed occupied volume")


def _mesh_component_group(
    mask: np.ndarray, origins: np.ndarray, height: int, expected_volume: int,
    validate: bool, audit: _LatticeFloat32Audit,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, int, int]:
    """Mesh one component topology at all its translations, in export order."""
    mask = np.ascontiguousarray(mask, dtype=bool)
    vertices, faces, parts, counts, unsafe = kernels.mesh_components(mask, origins, height, False)
    if validate:
        try:
            _validate_component_arrays(vertices, faces, expected_volume=expected_volume)
        except _DiagonalContactNormalizationRequired:
            vertices, faces, parts, counts, unsafe = kernels.mesh_components(mask, origins, height, True)
            _validate_component_arrays(vertices, faces, expected_volume=expected_volume)
    if len(unsafe):
        audit.observe(unsafe, unsafe.astype(np.float32) * np.float32(0.5))
    exposed, patches, normalized = map(int, counts)
    audit.source_contact_normalized_edge_count += normalized * len(origins)
    return vertices, faces, parts, exposed, patches


def _shifted_slices(
    shape: tuple[int, int, int],
    offset: tuple[int, int, int],
) -> tuple[tuple[slice, ...], tuple[slice, ...]]:
    source: list[slice] = []
    target: list[slice] = []
    for length, delta in zip(shape, offset):
        if delta >= 0:
            source.append(slice(0, length - delta))
            target.append(slice(delta, length))
        else:
            source.append(slice(-delta, length))
            target.append(slice(0, length + delta))
    return tuple(source), tuple(target)


def _count_shifted_source_contacts(
    selected: np.ndarray,
    component_labels: np.ndarray,
    offset: tuple[int, int, int],
    layer_weights: np.ndarray | None = None,
) -> int:
    # Align neighbors before blocking so pairs crossing any block boundary
    # are still counted exactly once.
    source, target = _shifted_slices(selected.shape, offset)
    selected_source, selected_target = selected[source], selected[target]
    labels_source, labels_target = component_labels[source], component_labels[target]
    planes, height, width = selected_source.shape
    columns_per_block = min(width, _CONTACT_COUNT_BLOCK_VOXELS)
    rows_per_block = min(height, _CONTACT_COUNT_BLOCK_VOXELS // columns_per_block)
    planes_per_block = min(
        planes, _CONTACT_COUNT_BLOCK_VOXELS // (columns_per_block * rows_per_block),
    )
    workspace = np.empty(planes_per_block * rows_per_block * columns_per_block, dtype=bool)

    pairs = 0
    for z in range(0, planes, planes_per_block):
        z_slice = slice(z, z + planes_per_block)
        weights = None if layer_weights is None else layer_weights[z_slice]
        if weights is not None and not np.any(weights):
            continue
        for y in range(0, height, rows_per_block):
            for x in range(0, width, columns_per_block):
                block = (z_slice, slice(y, y + rows_per_block), slice(x, x + columns_per_block))
                source_block = selected_source[block]
                touching = workspace[:source_block.size].reshape(source_block.shape)
                np.not_equal(labels_source[block], labels_target[block], out=touching)
                touching &= source_block
                touching &= selected_target[block]
                if weights is None:
                    pairs += int(np.count_nonzero(touching))
                else:
                    counts = np.count_nonzero(touching, axis=(1, 2))
                    pairs += sum(int(count) * int(weight) for count, weight in zip(counts, weights))
    return pairs


def _count_source_contacts(
    selected: np.ndarray,
    component_labels: np.ndarray,
    layer_widths: np.ndarray | None = None,
) -> tuple[int, int]:
    """Count edge/point contacts between distinct six-connected components."""

    edge_pairs = 0
    point_pairs = 0
    for dz in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                offset = (dz, dy, dx)
                if offset <= (0, 0, 0):
                    continue
                nonzero_axes = int(dz != 0) + int(dy != 0) + int(dx != 0)
                if nonzero_axes not in {2, 3}:
                    continue
                if any(abs(delta) >= length for delta, length in zip(offset, selected.shape)):
                    continue
                pair_count = _count_shifted_source_contacts(
                    selected, component_labels, offset, layer_widths if dz == 0 else None,
                )
                if nonzero_axes == 2:
                    edge_pairs += pair_count
                else:
                    point_pairs += pair_count
    if layer_widths is not None:
        # Consecutive physical layers inside a repeated plane are absent from
        # the compact array. Their diagonal contacts still belong to the source.
        internal_layer_weights = layer_widths - 1
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                nonzero_axes = 1 + int(dy != 0) + int(dx != 0)
                if nonzero_axes not in {2, 3}:
                    continue
                if abs(dy) >= selected.shape[1] or abs(dx) >= selected.shape[2]:
                    continue
                pairs = _count_shifted_source_contacts(
                    selected, component_labels, (0, dy, dx), internal_layer_weights,
                )
                if nonzero_axes == 2:
                    edge_pairs += pairs
                else:
                    point_pairs += pairs
    return edge_pairs, point_pairs


def _weighted_exposed_face_count(selected: np.ndarray, widths: np.ndarray) -> int:
    """Count physical unit faces without expanding repeated planes."""
    xy_counts = (
        np.count_nonzero(selected[:, :, 0], axis=1)
        + np.count_nonzero(selected[:, :, -1], axis=1)
        + np.count_nonzero(selected[:, 0, :], axis=1)
        + np.count_nonzero(selected[:, -1, :], axis=1)
        + np.count_nonzero(selected[:, :, 1:] != selected[:, :, :-1], axis=(1, 2))
        + np.count_nonzero(selected[:, 1:, :] != selected[:, :-1, :], axis=(1, 2))
    )
    return (
        sum(int(count) * int(width) for count, width in zip(xy_counts, widths))
        + int(np.count_nonzero(selected[0]))
        + int(np.count_nonzero(selected[-1]))
        + int(np.count_nonzero(selected[1:] != selected[:-1]))
    )


def _component_label_dtype(selected: np.ndarray) -> type[np.integer]:
    """Bound the number of six-connected components before allocating their IDs."""
    if selected.size < _COMPONENT_COUNT_BLOCK_VOXELS:
        return np.int32
    upper_bound = 0
    starts = np.empty_like(selected[0])
    for z, plane in enumerate(selected):
        # The first voxel of a component cannot have an earlier face neighbor.
        starts[:] = plane
        if z:
            starts &= ~selected[z - 1]
        starts[1:] &= ~plane[:-1]
        starts[:, 1:] &= ~plane[:, :-1]
        upper_bound += int(np.count_nonzero(starts))
        if upper_bound > 65535:
            return np.int32 if selected.size < 2**31 - 2 else np.int64
    return np.uint8 if upper_bound < 256 else np.uint16


def build_labeled_surface_mesh(
    labels: np.ndarray,
    *,
    material_id: int,
    height_px: int,
    policy: LayeredMeshPolicy | None = None,
    z_edges: np.ndarray | None = None,
) -> trimesh.Trimesh | None:
    """Build one exact closed material surface from a Z/Y/X label volume.
    从 Z/Y/X 标签体构建一个精确闭合的材料表面。

    Args:
        labels: Integer-like material labels in ``(Z, Y, X)`` order.
            按 ``(Z, Y, X)`` 排列的材料标签。
        material_id: Label to extract. 要提取的材料编号。
        height_px: Source image height used for the Y-axis flip.
            用于翻转 Y 轴的源图高度。
        policy: Optional validation policy. 可选的验证策略。
        z_edges: Optional Z+1 strictly increasing integer layer boundaries,
            starting at zero. Each label plane fills its complete interval;
            omitted boundaries give the original dense unit-layer behavior.

    Returns:
        A closed indexed mesh, or ``None`` when the material is absent.
        闭合索引网格；材料不存在时返回 ``None``。
    """

    volume = np.asarray(labels)
    if volume.ndim != 3:
        raise ValueError("labels must have shape (Z, Y, X)")
    physical_z_edges = (
        validate_layer_z_edges(z_edges, volume.shape[0]) if z_edges is not None else None
    )
    layer_widths = np.diff(physical_z_edges) if physical_z_edges is not None else None
    if int(height_px) != height_px or int(height_px) < volume.shape[1]:
        raise ValueError("height_px must be an integer covering the label rows")
    selected = volume == material_id
    voxel_count = int(np.count_nonzero(selected))
    if voxel_count == 0:
        return None
    # Axis projections avoid allocating coordinates for each foreground voxel.
    occupied_z = np.flatnonzero(selected.any(axis=(1, 2)))
    occupied_y = np.flatnonzero(selected.any(axis=(0, 2)))
    occupied_x = np.flatnonzero(selected.any(axis=(0, 1)))
    crop = tuple(slice(int(a[0]), int(a[-1]) + 1) for a in (occupied_z, occupied_y, occupied_x))
    material_origin = (crop[2].start, crop[1].start, crop[0].start)
    selected = np.ascontiguousarray(selected[crop])
    if layer_widths is not None:
        layer_widths = layer_widths[crop[0]]
    logical_voxel_count = (
        sum(int(count) * int(width) for count, width in zip(
            np.count_nonzero(selected, axis=(1, 2)), layer_widths,
        )) if layer_widths is not None else voxel_count
    )
    logical_exposed_count = (
        _weighted_exposed_face_count(selected, layer_widths) if layer_widths is not None else None
    )
    component_labels, component_count = ndimage.label(
        selected,
        structure=ndimage.generate_binary_structure(3, 1),
        output=_component_label_dtype(selected),
    )
    source_edge_contacts = source_point_contacts = 0
    if component_count > 1:
        source_edge_contacts, source_point_contacts = _count_source_contacts(
            selected, component_labels, layer_widths,
        )
    del selected
    effective_policy = policy or LayeredMeshPolicy()
    lattice_audit = _LatticeFloat32Audit()
    vertex_chunks: list[np.ndarray] = []
    face_chunks: list[np.ndarray] = []
    exposed_count = 0
    merged_patch_count = 0
    peak_component_patch_count = 0
    component_voxel_total = 0
    processed_component_count = 0
    component_chunk_count = 0
    vertex_offset = 0
    face_offset = 0
    export_part_ranges: list[MeshExportPartRange] = []
    component_bounds = ndimage.find_objects(component_labels)
    component_origins, component_ends = _component_bound_arrays(component_bounds)
    component_origins += np.asarray(material_origin, dtype=np.int32)
    component_ends += np.asarray(material_origin, dtype=np.int32)
    component_sizes = np.zeros(int(component_count) + 1, dtype=np.int64)
    flat_component_labels = component_labels.reshape(-1)
    # bincount promotes its input to native intp. Bound that hidden copy rather
    # than duplicating the complete int32 component volume for every material.
    for start in range(0, flat_component_labels.size, _COMPONENT_COUNT_BLOCK_VOXELS):
        label_block = flat_component_labels[start : start + _COMPONENT_COUNT_BLOCK_VOXELS]
        if len(component_sizes) <= _COMPONENT_COUNT_BLOCK_VOXELS:
            component_sizes += np.bincount(label_block, minlength=len(component_sizes))
        else:
            # A sparse component field can have more shells than block voxels.
            # Avoid re-allocating a global-sized histogram for every block.
            block_labels, block_counts = np.unique(label_block, return_counts=True)
            component_sizes[block_labels] += block_counts
            del block_labels, block_counts
    del label_block
    component_sizes = component_sizes[1:]
    del flat_component_labels
    component_dimensions = component_ends.astype(np.int64) - component_origins
    component_bbox_volumes = np.prod(component_dimensions, axis=1)
    cuboid_components = component_sizes == component_bbox_volumes

    cuboid_indices = np.flatnonzero(cuboid_components)
    if len(cuboid_indices) > 0:
        cuboid_origins = component_origins[cuboid_indices]
        cuboid_ends = component_ends[cuboid_indices]
        cuboid_vertices, cuboid_faces = _cuboid_component_arrays(
            cuboid_origins,
            cuboid_ends,
            height_px=int(height_px),
            lattice_audit=lattice_audit,
        )
        if vertex_offset + len(cuboid_vertices) > np.iinfo(np.uint32).max:
            raise ValueError("Layered surface mesh exceeds uint32 lattice indices")
        vertex_chunks.append(cuboid_vertices)
        face_chunks.append(cuboid_faces + np.uint32(vertex_offset))
        cuboid_count = len(cuboid_indices)
        if (
            len(cuboid_vertices) != cuboid_count * 8
            or len(cuboid_faces) != cuboid_count * len(_CUBOID_FACE_TEMPLATE)
        ):
            raise ValueError("Layered cuboid component ranges are inconsistent")
        for component_index in range(cuboid_count):
            export_part_ranges.append(
                MeshExportPartRange(
                    vertex_start=vertex_offset + component_index * 8,
                    vertex_stop=vertex_offset + (component_index + 1) * 8,
                    face_start=(
                        face_offset
                        + component_index * len(_CUBOID_FACE_TEMPLATE)
                    ),
                    face_stop=(
                        face_offset
                        + (component_index + 1) * len(_CUBOID_FACE_TEMPLATE)
                    ),
                )
            )
        vertex_offset += len(cuboid_vertices)
        face_offset += len(cuboid_faces)

        cuboid_dimensions = component_dimensions[cuboid_indices]
        x_size, y_size, z_size = cuboid_dimensions.T
        exposed_count += int(
            np.sum(
                2
                * (
                    x_size * y_size
                    + x_size * z_size
                    + y_size * z_size
                )
            )
        )
        cuboid_voxel_count = int(component_sizes[cuboid_indices].sum())
        merged_patch_count += cuboid_count * 6
        peak_component_patch_count = max(peak_component_patch_count, 6)
        component_voxel_total += cuboid_voxel_count
        processed_component_count += cuboid_count
        component_chunk_count += 1
        del (
            cuboid_origins,
            cuboid_ends,
            cuboid_vertices,
            cuboid_faces,
            cuboid_dimensions,
        )

    non_cuboid_indices = np.flatnonzero(~cuboid_components)
    signature_candidate_indices = non_cuboid_indices[
        component_bbox_volumes[non_cuboid_indices]
        <= _COMPONENT_SIGNATURE_MAX_WORKING_BYTES
    ]
    exact_groups: dict[tuple[tuple[int, ...], bytes], list[int]] = {}
    for component_index in signature_candidate_indices:
        bounds = component_bounds[component_index]
        if bounds is None:
            raise ValueError("Layered mesh component labels are not contiguous")
        local_component = component_labels[bounds] == int(component_index) + 1
        signature_key = (
            tuple(int(value) for value in local_component.shape),
            np.packbits(local_component.reshape(-1)).tobytes(),
        )
        exact_groups.setdefault(signature_key, []).append(int(component_index))

    template_groups: list[list[int]] = []
    individual_component_indices = list(
        int(index)
        for index in non_cuboid_indices[
            component_bbox_volumes[non_cuboid_indices]
            > _COMPONENT_SIGNATURE_MAX_WORKING_BYTES
        ]
    )
    for collision_group in exact_groups.values():
        if len(collision_group) > 1:
            template_groups.append(collision_group)
        else:
            individual_component_indices.extend(collision_group)

    # Preserve the writer's established order: batched cuboids, repeated
    # templates in first-seen order, then individually meshed components.
    for group in chain(template_groups, ([index] for index in individual_component_indices)):
        index = group[0]
        bounds = component_bounds[index]
        if bounds is None:
            raise ValueError("Layered mesh component labels are not contiguous")
        mask = component_labels[bounds] == index + 1
        origins = np.ascontiguousarray(component_origins[group], dtype=np.int64)
        group_volume = int(component_sizes[index]) * len(group)
        vertices, faces, parts, exposed, patches = _mesh_component_group(
            mask, origins, int(height_px), group_volume, effective_policy.validate_output, lattice_audit,
        )
        if vertex_offset + len(vertices) > np.iinfo(np.uint32).max:
            raise ValueError("Layered surface mesh exceeds uint32 lattice indices")
        vertex_chunks.append(vertices)
        face_chunks.append(faces + np.uint32(vertex_offset))
        for v0, v1, f0, f1 in parts.tolist():
            export_part_ranges.append(MeshExportPartRange(
                vertex_offset + v0, vertex_offset + v1, face_offset + f0, face_offset + f1,
            ))
        vertex_offset += len(vertices)
        face_offset += len(faces)
        exposed_count += exposed * len(group)
        merged_patch_count += patches * len(group)
        peak_component_patch_count = max(peak_component_patch_count, patches)
        component_voxel_total += group_volume
        processed_component_count += len(group)
        component_chunk_count += 1
        del mask, vertices, faces, parts

    if (
        processed_component_count != int(component_count)
        or component_voxel_total != voxel_count
    ):
        raise ValueError("Layered surface component assembly is incomplete")
    del (
        component_labels,
        component_bounds,
        component_origins,
        component_ends,
        component_sizes,
        component_dimensions,
        component_bbox_volumes,
        cuboid_components,
        cuboid_indices,
        non_cuboid_indices,
        signature_candidate_indices,
        exact_groups,
        template_groups,
        individual_component_indices,
    )

    if len(vertex_chunks) == 1:
        lattice_vertices = vertex_chunks[0]
        lattice_faces = face_chunks[0]
    else:
        lattice_vertices = np.concatenate(vertex_chunks, axis=0)
        lattice_faces = np.concatenate(face_chunks, axis=0)
    vertex_chunks.clear()
    face_chunks.clear()

    if physical_z_edges is not None:
        # Component templates and all connectivity operations stay in the same
        # compact index domain. Map only after their global positions are known.
        exact_coordinates = lattice_audit.exact_coordinates(lattice_vertices)
        exact_coordinates[:, 2] = map_doubled_layer_z(exact_coordinates[:, 2], physical_z_edges)
        lattice_vertices = exact_coordinates.astype(np.float32) * np.float32(0.5)
        _LatticeFloat32Audit().observe(exact_coordinates, lattice_vertices)
        del exact_coordinates
        if effective_policy.validate_output:
            _validate_component_arrays(lattice_vertices, lattice_faces, expected_volume=logical_voxel_count)

    lattice_float32_bytes = int(lattice_vertices.nbytes + lattice_faces.nbytes)
    lattice_vertex_count = len(lattice_vertices)
    lattice_face_count = len(lattice_faces)
    mesh = trimesh.Trimesh(
        vertices=lattice_vertices,
        faces=lattice_faces,
        process=False,
    )
    del lattice_vertices, lattice_faces

    materialized_bytes = int(mesh.vertices.nbytes + mesh.faces.nbytes)

    stats = LayeredMeshStats(
        source_voxel_count=logical_voxel_count,
        component_count=int(component_count),
        exposed_unit_face_count=(logical_exposed_count if logical_exposed_count is not None else exposed_count),
        merged_patch_count=merged_patch_count,
        component_chunk_count=component_chunk_count,
        peak_component_patch_count=peak_component_patch_count,
        vertex_count=lattice_vertex_count,
        face_count=lattice_face_count,
        lattice_float32_bytes=lattice_float32_bytes,
        materialized_bytes=materialized_bytes,
        source_contact_edge_pair_count=source_edge_contacts,
        source_contact_point_pair_count=source_point_contacts,
        source_contact_normalized_edge_count=(
            lattice_audit.source_contact_normalized_edge_count
        ),
    )
    mesh.metadata["layered_mesh_stats"] = asdict(stats)
    mesh.metadata["integer_topology_scale"] = 2
    set_mesh_export_part_ranges(
        mesh,
        export_part_ranges,
        only_when_combined_unsafe=True,
    )

    return mesh


__all__ = [
    "LayeredMeshPolicy",
    "LayeredMeshStats",
    "build_labeled_surface_mesh",
    "group_identical_material_layers",
    "merge_boolean_rectangles",
]
