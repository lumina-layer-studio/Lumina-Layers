"""Exact-topology contracts for labeled-volume surface meshing."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import textwrap
import tracemalloc
from types import SimpleNamespace

import numpy as np
import pytest
import trimesh

import core.layered_meshing as layered_meshing
import core.mesh_writer_domain as mesh_writer_domain
import kernel_python_reference as reference
from core.layered_meshing import build_labeled_surface_mesh
from core.mesh_export_parts import (
    MeshExportPartRange,
    get_mesh_export_part_ranges,
    mesh_export_parts_are_conditional,
)


def _edge_incidence(mesh: trimesh.Trimesh) -> np.ndarray:
    faces = np.asarray(mesh.faces, dtype=np.int64)
    edges = np.concatenate(
        (faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]),
        axis=0,
    )
    edges.sort(axis=1)
    return np.unique(edges, axis=0, return_counts=True)[1]


def _assert_exact_closed_mesh(
    mesh: trimesh.Trimesh,
    *,
    volume: float,
    shell_count: int,
) -> None:
    assert mesh.is_watertight
    assert np.all(_edge_incidence(mesh) == 2)
    assert float(mesh.volume) == pytest.approx(volume, abs=1e-9)
    assert len(mesh.split(only_watertight=False)) == shell_count
    triangles = np.asarray(mesh.vertices)[np.asarray(mesh.faces)]
    twice_area = np.linalg.norm(
        np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]),
        axis=1,
    )
    assert np.all(twice_area > 0.0)


def test_rectangle_merging_uses_the_compiled_exact_kernel(monkeypatch) -> None:
    mask = np.asarray(
        [
            [True, True, False, True],
            [True, True, False, True],
            [False, True, True, True],
        ],
        dtype=bool,
    )
    expected = np.asarray(
        reference._greedy_rectangles_python(mask),
        dtype=np.int32,
    ).reshape((-1, 4))
    calls: list[np.ndarray] = []

    def compiled_kernel(candidate: np.ndarray) -> np.ndarray:
        calls.append(candidate)
        return expected.copy()

    monkeypatch.setattr(
        layered_meshing.kernels,
        "merge_boolean_rectangles",
        compiled_kernel,
    )

    actual = layered_meshing.merge_boolean_rectangles(mask)

    assert len(calls) == 1
    assert calls[0] is mask
    assert calls[0].flags.c_contiguous
    np.testing.assert_array_equal(actual, expected)


def test_compiled_rectangle_kernel_matches_reference_greedy_partition() -> None:
    kernel = layered_meshing.merge_boolean_rectangles
    rng = np.random.default_rng(585)

    for _ in range(512):
        rows = int(rng.integers(1, 12))
        columns = int(rng.integers(1, 40))
        density = float(rng.uniform(0.05, 0.8))
        mask = np.ascontiguousarray(
            rng.random((rows, columns)) < density,
            dtype=bool,
        )
        expected = np.asarray(
            reference._greedy_rectangles_python(mask),
            dtype=np.int32,
        ).reshape((-1, 4))

        actual = kernel(mask)

        np.testing.assert_array_equal(actual, expected)


def test_component_patch_extraction_skips_empty_coordinate_planes(
    monkeypatch,
) -> None:
    component = np.ones((1, 64, 64), dtype=bool)
    component[0, 32, 32] = False
    observed_nonempty: list[bool] = []
    monkeypatch.setattr(reference, "_NUMBA_AVAILABLE", False)
    real_append = reference._append_plane_patch_arrays

    def recording_append(*args, **kwargs) -> None:
        observed_nonempty.append(bool(np.any(kwargs["mask"])))
        real_append(*args, **kwargs)

    monkeypatch.setattr(
        reference,
        "_append_plane_patch_arrays",
        recording_append,
    )

    patches, _exposed_count = reference._component_patches(
        component,
        shell_id=1,
    )

    assert len(patches) > 0
    assert observed_nonempty == [True] * 10


def test_patch_edge_splitting_uses_the_compiled_exact_kernel(monkeypatch) -> None:
    edge_first = np.asarray([[0, 0, 0], [0, 0, 0]], dtype=np.int32)
    edge_second = np.asarray([[4, 0, 0], [2, 0, 0]], dtype=np.int32)
    edge_axis = np.zeros(2, dtype=np.int32)
    expected = (
        np.asarray([[0, 0, 0], [2, 0, 0]], dtype=np.int32),
        np.asarray([[2, 0, 0], [4, 0, 0]], dtype=np.int32),
        np.asarray([2, 1], dtype=np.int32),
    )
    calls: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []

    def compiled_kernel(first, second, axis, dense_budget):
        calls.append((first, second, axis))
        return expected

    monkeypatch.setattr(
        reference,
        "_split_patch_edges_numba",
        compiled_kernel,
    )

    actual = reference._split_patch_edges(
        edge_first,
        edge_second,
        edge_axis,
    )

    assert len(calls) == 1
    assert all(
        actual_array is expected_array
        for actual_array, expected_array in zip(
            calls[0],
            (edge_first, edge_second, edge_axis),
        )
    )
    for actual_array, expected_array in zip(actual, expected):
        np.testing.assert_array_equal(actual_array, expected_array)


def test_patch_edge_splitting_rejects_zero_length_edges_before_native_kernel(
    monkeypatch,
) -> None:
    def unexpected_kernel(*_args):
        raise AssertionError("native kernel must not receive a zero-length edge")

    monkeypatch.setattr(
        reference,
        "_split_patch_edges_numba",
        unexpected_kernel,
    )

    with pytest.raises(ValueError, match="zero-length edge"):
        reference._split_patch_edges(
            np.asarray([[4, 2, 1]], dtype=np.int32),
            np.asarray([[4, 2, 1]], dtype=np.int32),
            np.asarray([0], dtype=np.int32),
        )


def test_compiled_and_python_patch_edge_kernels_reject_zero_length_edges() -> None:
    compiled_kernel = reference._split_patch_edges_numba
    kernels = [compiled_kernel]
    python_kernel = getattr(compiled_kernel, "py_func", None)
    if python_kernel is not None:
        kernels.append(python_kernel)

    edge = np.asarray([[4, 2, 1]], dtype=np.int32)
    axis = np.asarray([0], dtype=np.int32)
    for kernel in kernels:
        with pytest.raises(ValueError, match="zero-length edge"):
            kernel(edge, edge.copy(), axis)


@pytest.mark.parametrize("dense_budget", [5, 4])  # Five bytes fit exactly, four force sparse.
def test_compiled_patch_edge_kernel_preserves_endpoint_order(dense_budget: int) -> None:
    kernel = getattr(reference, "_split_patch_edges_numba")
    edge_first = np.asarray(
        [
            [0, 0, 0],
            [0, 0, 0],
            [2, 0, 0],
            [4, 0, 0],
        ],
        dtype=np.int32,
    )
    edge_second = np.asarray(
        [
            [4, 0, 0],
            [2, 0, 0],
            [4, 0, 0],
            [0, 0, 0],
        ],
        dtype=np.int32,
    )
    edge_axis = np.zeros(4, dtype=np.int32)

    starts, ends, counts = kernel(edge_first, edge_second, edge_axis, dense_budget)

    np.testing.assert_array_equal(counts, [2, 1, 1, 2])
    np.testing.assert_array_equal(
        starts,
        [
            [0, 0, 0],
            [2, 0, 0],
            [0, 0, 0],
            [2, 0, 0],
            [4, 0, 0],
            [2, 0, 0],
        ],
    )
    np.testing.assert_array_equal(
        ends,
        [
            [2, 0, 0],
            [4, 0, 0],
            [2, 0, 0],
            [4, 0, 0],
            [2, 0, 0],
            [0, 0, 0],
        ],
    )


@pytest.mark.parametrize(
    "edge_lengths",
    [(1, 1, 1, 1), (2, 1, 2, 1), (3, 2, 4, 2)],
)
def test_split_rectangle_triangulation_is_minimal_and_preserves_its_boundary(
    edge_lengths: tuple[int, int, int, int],
) -> None:
    first, second, third, fourth = edge_lengths
    width = max(first, third)
    height = max(second, fourth)
    coordinates = np.asarray(
        [(index * width / first, 0.0) for index in range(first)]
        + [(float(width), index * height / second) for index in range(second)]
        + [
            (width - index * width / third, float(height))
            for index in range(third)
        ]
        + [
            (0.0, height - index * height / fourth)
            for index in range(fourth)
        ],
        dtype=np.float64,
    )

    faces = reference._rectangle_ring_triangle_offsets(
        np.asarray(edge_lengths, dtype=np.int32)
    )

    assert len(faces) == len(coordinates) - 2
    triangles = coordinates[faces]
    first_edges = triangles[:, 1] - triangles[:, 0]
    second_edges = triangles[:, 2] - triangles[:, 0]
    twice_area = (
        first_edges[:, 0] * second_edges[:, 1]
        - first_edges[:, 1] * second_edges[:, 0]
    )
    assert np.all(twice_area != 0.0)

    edges = np.concatenate(
        (faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]),
        axis=0,
    )
    edges.sort(axis=1)
    unique_edges, counts = np.unique(edges, axis=0, return_counts=True)
    boundary = {
        tuple(sorted((index, (index + 1) % len(coordinates))))
        for index in range(len(coordinates))
    }
    observed_boundary = {
        tuple(edge) for edge, count in zip(unique_edges, counts) if count == 1
    }
    assert observed_boundary == boundary
    assert np.all(np.isin(counts, [1, 2]))


def test_single_voxel_has_exact_box_bounds_and_twelve_triangles() -> None:
    labels = np.array([[[7]]], dtype=np.int16)

    mesh = build_labeled_surface_mesh(labels, material_id=7, height_px=1)

    assert mesh is not None
    np.testing.assert_array_equal(mesh.bounds, [[0, 0, 0], [1, 1, 1]])
    assert len(mesh.faces) == 12
    _assert_exact_closed_mesh(mesh, volume=1.0, shell_count=1)

    stats = mesh.metadata["layered_mesh_stats"]
    expected_lattice_bytes = 8 * 3 * 4 + 12 * 3 * 4
    expected_mesh_bytes = mesh.vertices.nbytes + mesh.faces.nbytes
    assert stats["lattice_float32_bytes"] == expected_lattice_bytes
    assert stats["materialized_bytes"] == expected_mesh_bytes
    assert stats["materialized_bytes"] > stats["lattice_float32_bytes"]


def test_face_adjacent_voxels_merge_into_one_rectangular_shell() -> None:
    labels = np.array([[[3, 3]]], dtype=np.int16)

    mesh = build_labeled_surface_mesh(labels, material_id=3, height_px=1)

    assert mesh is not None
    np.testing.assert_array_equal(mesh.bounds, [[0, 0, 0], [2, 1, 1]])
    assert len(mesh.faces) == 12
    assert mesh.metadata["layered_mesh_stats"]["exposed_unit_face_count"] == 10
    assert mesh.metadata["layered_mesh_stats"]["merged_patch_count"] == 6
    _assert_exact_closed_mesh(mesh, volume=2.0, shell_count=1)


@pytest.mark.parametrize(
    "occupied",
    [
        ((0, 0, 0), (0, 1, 1)),  # cubes share only one edge
        ((0, 0, 0), (1, 1, 1)),  # cubes share only one point
    ],
)
def test_edge_or_point_touching_voxels_keep_independent_index_domains(
    occupied: tuple[tuple[int, int, int], tuple[int, int, int]],
) -> None:
    labels = np.full((2, 2, 2), -1, dtype=np.int16)
    labels[occupied[0]] = 4
    labels[occupied[1]] = 4

    mesh = build_labeled_surface_mesh(labels, material_id=4, height_px=2)

    assert mesh is not None
    assert len(mesh.faces) == 24
    _assert_exact_closed_mesh(mesh, volume=2.0, shell_count=2)

    vertices = np.asarray(mesh.vertices)
    assert len(vertices) > len(np.unique(vertices, axis=0))
    ranges = get_mesh_export_part_ranges(mesh)
    assert len(ranges) == 2
    assert mesh_export_parts_are_conditional(mesh)
    for part in ranges:
        part_vertices = vertices[part.vertex_start : part.vertex_stop]
        part_faces = (
            np.asarray(mesh.faces[part.face_start : part.face_stop], dtype=np.int64)
            - part.vertex_start
        )
        leaf = trimesh.Trimesh(
            vertices=part_vertices,
            faces=part_faces,
            process=False,
        )
        assert leaf.is_watertight
        assert leaf.is_winding_consistent
        assert np.all(_edge_incidence(leaf) == 2)

    stats = mesh.metadata["layered_mesh_stats"]
    if occupied[0][0] == occupied[1][0]:
        assert stats["source_contact_edge_pair_count"] == 1
        assert stats["source_contact_point_pair_count"] == 0
    else:
        assert stats["source_contact_edge_pair_count"] == 0
        assert stats["source_contact_point_pair_count"] == 1


def test_enclosed_air_voxel_forms_a_closed_inward_cavity() -> None:
    labels = np.full((3, 3, 3), 2, dtype=np.int16)
    labels[1, 1, 1] = -1

    mesh = build_labeled_surface_mesh(labels, material_id=2, height_px=3)

    assert mesh is not None
    _assert_exact_closed_mesh(mesh, volume=26.0, shell_count=2)
    stats = mesh.metadata["layered_mesh_stats"]
    assert stats["merged_patch_count"] < stats["exposed_unit_face_count"]


def test_stepped_height_has_no_open_edge_or_t_junction() -> None:
    labels = np.full((2, 1, 2), -1, dtype=np.int16)
    labels[0, 0, :] = 5
    labels[1, 0, 0] = 5

    mesh = build_labeled_surface_mesh(labels, material_id=5, height_px=1)

    assert mesh is not None
    np.testing.assert_array_equal(mesh.bounds, [[0, 0, 0], [2, 1, 2]])
    _assert_exact_closed_mesh(mesh, volume=3.0, shell_count=1)
    assert len(mesh.vertices) == 14
    assert len(mesh.faces) == 24
    assert mesh.metadata["layered_mesh_stats"]["merged_patch_count"] < 14


def test_face_connected_shape_does_not_weld_a_local_diagonal_edge_contact() -> None:
    """A component may contain a separate edge contact elsewhere in its body."""

    labels = np.array(
        [
            [[6, -1], [6, 6]],
            [[6, 6], [-1, -1]],
        ],
        dtype=np.int16,
    )

    mesh = build_labeled_surface_mesh(labels, material_id=6, height_px=2)

    assert mesh is not None
    _assert_exact_closed_mesh(mesh, volume=5.0, shell_count=1)
    assert (
        mesh.metadata["layered_mesh_stats"][
            "source_contact_normalized_edge_count"
        ]
        == 0
    )


@pytest.mark.parametrize("validate", [False, True])
def test_diagonal_contact_is_normalized_only_when_validation_requires_it(validate: bool) -> None:
    labels = np.array(
        [
            [[6, -1, 6], [6, 6, 6]],
            [[6, 6, 6], [-1, -1, -1]],
        ],
        dtype=np.int16,
    )

    mesh = build_labeled_surface_mesh(
        labels, material_id=6, height_px=2,
        policy=layered_meshing.LayeredMeshPolicy(validate_output=validate),
    )

    assert mesh is not None
    _assert_exact_closed_mesh(mesh, volume=8.0, shell_count=1)
    assert (
        mesh.metadata["layered_mesh_stats"][
            "source_contact_normalized_edge_count"
        ]
        > 0
    )


def test_neighboring_materials_each_keep_a_closed_interface_surface() -> None:
    labels = np.array([[[1, 2]]], dtype=np.int16)

    left = build_labeled_surface_mesh(labels, material_id=1, height_px=1)
    right = build_labeled_surface_mesh(labels, material_id=2, height_px=1)

    assert left is not None and right is not None
    _assert_exact_closed_mesh(left, volume=1.0, shell_count=1)
    _assert_exact_closed_mesh(right, volume=1.0, shell_count=1)

    for mesh, expected_normal_x in ((left, 1.0), (right, -1.0)):
        centers = np.asarray(mesh.triangles_center)
        normals = np.asarray(mesh.face_normals)
        interface = np.isclose(centers[:, 0], 1.0)
        assert int(interface.sum()) == 2
        np.testing.assert_allclose(normals[interface, 0], expected_normal_x)


def test_face_connected_solid_does_not_report_diagonal_source_contacts() -> None:
    labels = np.ones((1, 2, 2), dtype=np.int16)

    mesh = build_labeled_surface_mesh(labels, material_id=1, height_px=2)

    assert mesh is not None
    stats = mesh.metadata["layered_mesh_stats"]
    assert stats["source_contact_edge_pair_count"] == 0
    assert stats["source_contact_point_pair_count"] == 0


def test_source_contact_counting_keeps_temporary_memory_bounded() -> None:
    component_labels = np.zeros((4, 1100, 1100), dtype=np.int32)
    component_labels[0, 0, 0] = 1
    component_labels[1, 0, 1] = 2
    component_labels[2, 1, 2] = 3
    selected = component_labels != 0
    widths = np.array([3, 2, 4, 1], dtype=np.int64)

    tracemalloc.start()
    try:
        baseline, _ = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        contacts = layered_meshing._count_source_contacts(selected, component_labels, widths)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert contacts == (1, 1)
    assert peak - baseline < selected.nbytes


def test_source_rows_are_flipped_into_y_up_world_coordinates() -> None:
    labels = np.array([[[8], [-1]]], dtype=np.int16)

    mesh = build_labeled_surface_mesh(labels, material_id=8, height_px=2)

    assert mesh is not None
    np.testing.assert_array_equal(mesh.bounds, [[0, 1, 0], [1, 2, 1]])


def test_missing_material_returns_none() -> None:
    labels = np.zeros((1, 2, 2), dtype=np.int16)

    assert build_labeled_surface_mesh(labels, material_id=9, height_px=2) is None


def test_component_counting_does_not_promote_the_complete_label_volume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A count pass must fit a bounded intp conversion, even for a solid."""

    labels = np.ones((2, 256, 256), dtype=np.int16)
    original_bincount = np.bincount
    counted_sizes: list[int] = []

    def bounded_bincount(values: np.ndarray, *args, **kwargs) -> np.ndarray:
        counted_sizes.append(values.size)
        if values.size > 65_536:
            raise MemoryError("component count would promote the complete volume")
        return original_bincount(values, *args, **kwargs)

    monkeypatch.setattr(layered_meshing.np, "bincount", bounded_bincount)
    monkeypatch.setattr(layered_meshing, "_COMPONENT_COUNT_BLOCK_VOXELS", 65_536)

    mesh = build_labeled_surface_mesh(labels, material_id=1, height_px=256)

    assert mesh is not None
    assert sum(counted_sizes) == labels.size
    _assert_exact_closed_mesh(mesh, volume=float(labels.size), shell_count=1)


def test_small_lattice_mesh_fits_compact_coordinate_allocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ordinary pixel coordinates need no full-sized int64 token buffer."""

    labels = np.asarray([[[1, 1]], [[1, -1]]], dtype=np.int16)
    original_empty = np.empty

    def compact_empty(shape, *args, **kwargs) -> np.ndarray:
        dtype = kwargs.get("dtype", args[0] if args else np.float64)
        if (
            isinstance(shape, tuple)
            and len(shape) == 2
            and shape[1] == 3
            and np.dtype(dtype) == np.dtype(np.int64)
        ):
            raise MemoryError("int64 coordinate buffer exceeds the lattice budget")
        return original_empty(shape, *args, **kwargs)

    monkeypatch.setattr(layered_meshing.np, "empty", compact_empty)

    mesh = build_labeled_surface_mesh(labels, material_id=1, height_px=1)

    assert mesh is not None
    _assert_exact_closed_mesh(mesh, volume=3.0, shell_count=1)


def test_component_counting_bounds_working_histograms_for_many_tiny_shells(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The count buffer must not scale with every shell once per block."""

    rows, columns = np.indices((64, 64))
    labels = np.where((rows + columns) % 2 == 0, 1, -1)[None, :, :]
    original_bincount = np.bincount

    def bounded_bincount(values: np.ndarray, *args, **kwargs) -> np.ndarray:
        histogram_size = max(int(values.max()) + 1, int(kwargs.get("minlength", 0)))
        if values.size > 1024 or histogram_size > 1024:
            raise MemoryError("component histogram exceeds the working budget")
        return original_bincount(values, *args, **kwargs)

    monkeypatch.setattr(layered_meshing, "_COMPONENT_COUNT_BLOCK_VOXELS", 1024)
    monkeypatch.setattr(layered_meshing.np, "bincount", bounded_bincount)

    mesh = build_labeled_surface_mesh(labels, material_id=1, height_px=64)

    assert mesh is not None
    assert mesh.is_watertight
    assert float(mesh.volume) == 2048.0
    assert mesh.metadata["layered_mesh_stats"]["component_count"] == 2048


@pytest.mark.parametrize("height_px", [2**24 + 1, 2**30])
def test_non_cuboid_large_world_coordinates_keep_the_float32_collision_guard(
    height_px: int,
) -> None:
    """Compact tokens must preserve the exact-coordinate rejection boundary."""

    labels = np.asarray([[[1, 1]], [[1, -1]]], dtype=np.int16)

    with pytest.raises(ValueError, match="lattice float32 collision"):
        build_labeled_surface_mesh(labels, material_id=1, height_px=height_px)


def test_sparse_cuboid_components_use_only_their_local_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    labels = np.full((3, 20, 30), -1, dtype=np.int16)
    labels[0, 1, 2] = 9
    labels[2, 18, 28] = 9
    observed_batches: list[tuple[np.ndarray, np.ndarray]] = []
    original = layered_meshing._cuboid_component_arrays

    def _record_bounds(origins: np.ndarray, ends: np.ndarray, **kwargs):
        observed_batches.append((origins.copy(), ends.copy()))
        return original(origins, ends, **kwargs)

    monkeypatch.setattr(
        layered_meshing,
        "_cuboid_component_arrays",
        _record_bounds,
    )

    mesh = build_labeled_surface_mesh(labels, material_id=9, height_px=20)

    assert mesh is not None
    assert len(observed_batches) == 1
    origins, ends = observed_batches[0]
    np.testing.assert_array_equal(origins, [[2, 1, 0], [28, 18, 2]])
    np.testing.assert_array_equal(ends, [[3, 2, 1], [29, 19, 3]])
    np.testing.assert_array_equal(mesh.bounds, [[2, 1, 0], [29, 19, 3]])
    _assert_exact_closed_mesh(mesh, volume=2.0, shell_count=2)


def test_checkerboard_cuboids_materialize_as_one_bounded_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    size = 128
    y, x = np.indices((size, size))
    labels = np.where((x + y) % 2 == 0, 11, -1).astype(np.int16)[None, :, :]
    def unexpected_patch_mesh(*args, **kwargs) -> None:
        pytest.fail("cuboids must bypass the patch mesher")

    monkeypatch.setattr(layered_meshing, "_mesh_component_group", unexpected_patch_mesh)

    mesh = build_labeled_surface_mesh(labels, material_id=11, height_px=size)

    assert mesh is not None
    stats = mesh.metadata["layered_mesh_stats"]
    assert stats["component_count"] == size * size // 2
    assert stats["component_chunk_count"] == 1
    assert stats["peak_component_patch_count"] == 6
    assert mesh.is_watertight
    assert float(mesh.volume) == pytest.approx(float(size * size // 2))


def test_repeated_small_non_cuboid_components_share_one_topology_template(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    size = 126
    labels = np.full((1, size, size), -1, dtype=np.int16)
    for row in range(0, size, 3):
        for column in range(0, size, 3):
            labels[0, row, column] = 12
            labels[0, row + 1, column : column + 2] = 12

    topology_calls = 0
    original = layered_meshing._mesh_component_group

    def _record_template(mask, *args, **kwargs):
        nonlocal topology_calls
        topology_calls += 1
        return original(mask, *args, **kwargs)

    monkeypatch.setattr(layered_meshing, "_mesh_component_group", _record_template)

    mesh = build_labeled_surface_mesh(labels, material_id=12, height_px=size)

    component_count = (size // 3) ** 2
    assert mesh is not None
    assert topology_calls == 1
    assert mesh.metadata["layered_mesh_stats"]["component_count"] == component_count
    assert mesh.metadata["layered_mesh_stats"]["component_chunk_count"] == 1
    _assert_exact_closed_mesh(
        mesh,
        volume=float(component_count * 3),
        shell_count=component_count,
    )


@pytest.mark.parametrize("island_size", [8, 9])
def test_repeated_component_templates_have_no_bbox_size_cliff(
    monkeypatch: pytest.MonkeyPatch,
    island_size: int,
) -> None:
    repetitions = 8
    stride = island_size + 1
    size = repetitions * stride
    labels = np.full((1, size, size), -1, dtype=np.int16)
    for row in range(0, size, stride):
        for column in range(0, size, stride):
            labels[0, row : row + island_size, column] = 13
            labels[0, row + island_size - 1, column : column + island_size] = 13

    topology_calls = 0
    original = layered_meshing._mesh_component_group

    def _record_template(mask, *args, **kwargs):
        nonlocal topology_calls
        topology_calls += 1
        return original(mask, *args, **kwargs)

    monkeypatch.setattr(layered_meshing, "_mesh_component_group", _record_template)

    mesh = build_labeled_surface_mesh(labels, material_id=13, height_px=size)

    assert mesh is not None
    assert topology_calls == 1
    assert mesh.metadata["layered_mesh_stats"]["component_chunk_count"] == 1
    assert mesh.is_watertight


def test_lattice_float32_rejects_new_coordinate_collisions() -> None:
    labels = np.ones((1, 1, 1), dtype=np.int16)

    with pytest.raises(ValueError, match="lattice float32 collision"):
        build_labeled_surface_mesh(
            labels,
            material_id=1,
            height_px=33_554_432,
        )


def test_lattice_float32_audit_includes_the_exact_boundary() -> None:
    exact = np.array(
        [[2**24, 0, 0], [2**24 + 1, 0, 0]],
        dtype=np.int64,
    )
    lattice_float32 = exact.astype(np.float32) * np.float32(0.5)
    audit = layered_meshing._LatticeFloat32Audit()

    with pytest.raises(ValueError, match="lattice float32 collision"):
        audit.observe(exact, lattice_float32)


@pytest.mark.skipif(sys.platform == "win32", reason="resource peak RSS is POSIX-only")
def test_large_connected_checkerboard_relief_stays_compact_in_a_subprocess() -> None:
    script = textwrap.dedent(
        """
        import json
        import resource
        import sys

        import numpy as np

        from core.layered_meshing import build_labeled_surface_mesh

        baseline_peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        size = 256
        y, x = np.indices((size, size))
        labels = np.full((2, size, size), -1, dtype=np.int16)
        labels[0] = 1
        labels[1] = np.where((x + y) % 2 == 0, 1, -1)
        mesh = build_labeled_surface_mesh(labels, material_id=1, height_px=size)
        peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform != "darwin":
            baseline_peak_rss *= 1024
            peak_rss *= 1024
        print(json.dumps({
            "vertices": len(mesh.vertices),
            "faces": len(mesh.faces),
            "volume": float(mesh.volume),
            "watertight": bool(mesh.is_watertight),
            "peak_rss": int(peak_rss),
            "peak_rss_increase": int(max(0, peak_rss - baseline_peak_rss)),
        }))
        """
    )
    environment = os.environ.copy()
    environment.update(KMP_DUPLICATE_LIB_OK="TRUE", OMP_NUM_THREADS="1")

    result = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )
    measured = json.loads(result.stdout.strip().splitlines()[-1])

    assert measured == {
        "vertices": 197_125,
        "faces": 394_246,
        "volume": 98_304.0,
        "watertight": True,
        "peak_rss": measured["peak_rss"],
        "peak_rss_increase": measured["peak_rss_increase"],
    }
    assert measured["peak_rss_increase"] < 350 * 1024 * 1024


@pytest.mark.skipif(sys.platform == "win32", reason="resource peak RSS is POSIX-only")
def test_large_direct_contact_normalization_stays_bounded() -> None:
    script = textwrap.dedent(
        """
        import json
        import resource
        import sys

        import numpy as np

        from core.layered_meshing import build_labeled_surface_mesh

        baseline_peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        size = 256
        y, x = np.indices((size, size))
        labels = np.full((2, size, size), -1, dtype=np.int16)
        labels[0] = np.where(
            (y % 2 == 1) | ((y % 2 == 0) & (x % 2 == 0)),
            1,
            -1,
        )
        labels[1] = np.where(y % 2 == 0, 1, -1)
        mesh = build_labeled_surface_mesh(labels, material_id=1, height_px=size)
        peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform != "darwin":
            baseline_peak_rss *= 1024
            peak_rss *= 1024
        stats = mesh.metadata["layered_mesh_stats"]
        print(json.dumps({
            "vertices": len(mesh.vertices),
            "faces": len(mesh.faces),
            "volume": float(mesh.volume),
            "watertight": bool(mesh.is_watertight),
            "normalized_edges": stats["source_contact_normalized_edge_count"],
            "peak_rss": int(peak_rss),
            "peak_rss_increase": int(max(0, peak_rss - baseline_peak_rss)),
        }))
        """
    )
    environment = os.environ.copy()
    environment.update(KMP_DUPLICATE_LIB_OK="TRUE", OMP_NUM_THREADS="1")

    result = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )
    measured = json.loads(result.stdout.strip().splitlines()[-1])

    assert measured == {
        "vertices": 197_889,
        "faces": 525_314,
        "volume": 81_920.0,
        "watertight": True,
        "normalized_edges": 32_640,
        "peak_rss": measured["peak_rss"],
        "peak_rss_increase": measured["peak_rss_increase"],
    }
    assert measured["peak_rss_increase"] < 350 * 1024 * 1024


@pytest.mark.skipif(sys.platform == "win32", reason="resource peak RSS is POSIX-only")
def test_large_volume_validation_accepts_only_roundoff_scale_drift() -> None:
    script = textwrap.dedent(
        """
        import json
        import resource
        import sys

        import numpy as np

        from core.layered_meshing import build_labeled_surface_mesh

        baseline_peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        size = 512
        y, x = np.indices((size, size))
        labels = np.full((2, size, size), -1, dtype=np.int16)
        labels[0] = 1
        labels[1] = np.where((x + y) % 2 == 0, 1, -1)
        mesh = build_labeled_surface_mesh(labels, material_id=1, height_px=size)
        peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform != "darwin":
            baseline_peak_rss *= 1024
            peak_rss *= 1024
        print(json.dumps({
            "vertices": len(mesh.vertices),
            "faces": len(mesh.faces),
            "volume": float(mesh.volume),
            "watertight": bool(mesh.is_watertight),
            "peak_rss": int(peak_rss),
            "peak_rss_increase": int(max(0, peak_rss - baseline_peak_rss)),
        }))
        """
    )
    environment = os.environ.copy()
    environment.update(KMP_DUPLICATE_LIB_OK="TRUE", OMP_NUM_THREADS="1")

    result = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )
    measured = json.loads(result.stdout.strip().splitlines()[-1])

    assert measured == {
        "vertices": 787_461,
        "faces": 1_574_918,
        "volume": 393_216.0,
        "watertight": True,
        "peak_rss": measured["peak_rss"],
        "peak_rss_increase": measured["peak_rss_increase"],
    }
    assert measured["peak_rss_increase"] < 1_100 * 1024 * 1024


@pytest.mark.parametrize("seed", [2, 9, 17])
def test_compiled_plane_batches_match_ordered_reference_corners(seed, monkeypatch):
    component = np.random.default_rng(seed).random((4, 7, 9)) < 0.55
    actual, exposed = reference._component_patches(component, shell_id=3, origin=(8, 3, 1))
    monkeypatch.setattr(reference, "_NUMBA_AVAILABLE", False)
    expected, expected_exposed = reference._component_patches(component, shell_id=3, origin=(8, 3, 1))
    assert exposed == expected_exposed
    for field in ("shell_ids", "normals", "corners"):
        np.testing.assert_array_equal(getattr(actual, field), getattr(expected, field))


def _topological_singularity(name: str) -> np.ndarray:
    """Hand-built voxel components that random Bernoulli volumes rarely hit."""
    if name == "checkerboard-3x3x3":
        # 14 voxels touching only along edges: 6-disconnected, 18-connected.
        z, y, x = np.indices((3, 3, 3))
        return (x + y + z) % 2 == 0
    if name == "pinched-columns":
        # Two 4-voxel columns sharing one vertical non-manifold edge.
        occupied = np.zeros((4, 2, 2), dtype=bool)
        occupied[:, 0, 0] = True
        occupied[:, 1, 1] = True
        return occupied
    if name == "l-shaped-cavity":
        # A fully enclosed air pocket bending across two layers.
        occupied = np.ones((4, 5, 5), dtype=bool)
        occupied[1:3, 2, 1:4] = False
        occupied[2, 1, 1] = False
        return occupied
    if name == "full-span-ridge-with-notch":
        # An 8-voxel collinear ridge broken by a single-voxel notch.
        occupied = np.zeros((2, 3, 8), dtype=bool)
        occupied[0] = True
        occupied[1, 1, :] = True
        occupied[1, 1, 4] = False
        return occupied
    raise AssertionError(name)


@pytest.mark.parametrize(
    "name, volume, shell_count, edge_pairs, point_pairs",
    [
        ("checkerboard-3x3x3", 14.0, 14, 36, 0),
        ("pinched-columns", 8.0, 2, 4, 6),
        ("l-shaped-cavity", 93.0, 2, 0, 0),
        ("full-span-ridge-with-notch", 31.0, 1, 0, 0),
    ],
)
def test_topological_singularities_mesh_closed_and_match_reference_paths(
    name, volume, shell_count, edge_pairs, point_pairs, monkeypatch,
):
    component = _topological_singularity(name)
    labels = np.where(component, 1, -1).astype(np.int16)

    mesh = build_labeled_surface_mesh(labels, material_id=1, height_px=labels.shape[1])

    assert mesh is not None
    _assert_exact_closed_mesh(mesh, volume=volume, shell_count=shell_count)
    assert mesh.is_winding_consistent
    stats = mesh.metadata["layered_mesh_stats"]
    assert stats["source_contact_edge_pair_count"] == edge_pairs
    assert stats["source_contact_point_pair_count"] == point_pairs

    monkeypatch.setattr(layered_meshing, "kernels", reference)
    monkeypatch.setattr(reference, "DENSE_SPLIT_TABLE_MAX_BYTES", 0)
    sparse = build_labeled_surface_mesh(labels, material_id=1, height_px=labels.shape[1])
    assert sparse.vertices.tobytes() == mesh.vertices.tobytes()
    assert sparse.faces.tobytes() == mesh.faces.tobytes()

    actual, exposed = reference._component_patches(component, shell_id=3, origin=(8, 3, 1))
    monkeypatch.setattr(reference, "_NUMBA_AVAILABLE", False)
    expected, expected_exposed = reference._component_patches(
        component, shell_id=3, origin=(8, 3, 1),
    )
    assert exposed == expected_exposed
    for field in ("shell_ids", "normals", "corners"):
        np.testing.assert_array_equal(getattr(actual, field), getattr(expected, field))


@pytest.mark.parametrize("depth", [50, 80])
def test_edge_split_ticket_span_has_bounded_peak_memory(depth: int) -> None:
    axis = np.array([0, 0], dtype=np.int32)
    first = np.array([[0, 0, 0], [669, 1190, depth - 1]], dtype=np.int32)
    second = first.copy()
    second[:, 0] += [1, -1]
    reference._split_patch_edges(first, second, axis)  # Warm the JIT.
    tracemalloc.start()
    try:
        starts, ends, counts = reference._split_patch_edges(first, second, axis)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    np.testing.assert_array_equal(starts, first)
    np.testing.assert_array_equal(ends, second)
    np.testing.assert_array_equal(counts, [1, 1])
    assert peak < 1024 ** 2, peak


@pytest.mark.parametrize("offset", [0, -100, 2_147_483_620])
def test_sparse_edge_splits_equal_dense_in_input_order(offset: int) -> None:
    rng = np.random.default_rng(958)
    # Overlaps, reversed duplicates, a T junction, and parallel lines on two levels.
    first = [[0, 0, 0], [8, 0, 0], [3, 0, 0], [4, 0, 0], [2, 0, 1]]
    second = [[8, 0, 0], [0, 0, 0], [6, 0, 0], [4, 5, 0], [9, 0, 1]]
    axes = [0, 0, 0, 1, 0]
    for _ in range(300):
        axis = int(rng.integers(3))
        start = rng.integers(0, 7, size=3)
        end = start.copy()
        end[axis] += rng.choice([-3, -1, 1, 5])
        first.append(start)
        second.append(end)
        axes.append(axis)
    args = (np.asarray(first, dtype=np.int32) + offset,
            np.asarray(second, dtype=np.int32) + offset, np.asarray(axes, dtype=np.int32))
    dense = reference._split_patch_edges_numba(*args, 8 * 1024 ** 2)
    sparse = reference._split_patch_edges_numba(*args, 0)
    for expected, actual in zip(dense, sparse, strict=True):
        np.testing.assert_array_equal(expected, actual, strict=True)


@pytest.mark.parametrize("seed", [958, 2310, 29])
def test_sparse_triangles_match_dense_for_twelve_optical_layers(seed: int, monkeypatch) -> None:
    rng = np.random.default_rng(seed)
    volume = np.zeros((50, 12, 16), dtype=np.int16)  # 38 backing layers at 0.08 mm
    volume[38:] = rng.integers(0, 2, size=(12, 12, 16))
    monkeypatch.setattr(layered_meshing, "kernels", reference)
    for material in (0, 1):
        monkeypatch.setattr(reference, "DENSE_SPLIT_TABLE_MAX_BYTES", 8 * 1024 ** 2)
        dense = build_labeled_surface_mesh(volume, material_id=material, height_px=12)
        monkeypatch.setattr(reference, "DENSE_SPLIT_TABLE_MAX_BYTES", 0)
        sparse = build_labeled_surface_mesh(volume, material_id=material, height_px=12)
        assert sparse.is_watertight and sparse.is_winding_consistent
        assert dense.vertices.tobytes() == sparse.vertices.tobytes()
        assert dense.faces.tobytes() == sparse.faces.tobytes()


def test_sparse_edge_split_handles_bounding_volume_larger_than_int64() -> None:
    low, high = np.iinfo(np.int32).min, np.iinfo(np.int32).max
    first = np.array([[low, low, low], [high, high, high]], dtype=np.int32)
    second = np.array([[high, low, low], [high, high, low]], dtype=np.int32)
    starts, ends, counts = reference._split_patch_edges(
        first, second, np.array([0, 2], dtype=np.int32),
    )
    np.testing.assert_array_equal(starts, first)
    np.testing.assert_array_equal(ends, second)
    np.testing.assert_array_equal(counts, [1, 1])


@pytest.mark.skipif(
    importlib.util.find_spec("numba") is None,
    reason="measures compiled Numba edge buffers",
)
def test_sparse_edge_split_peak_stays_below_dense_on_detailed_artwork() -> None:
    # A large edge count can make boxed per-endpoint records cost more than
    # the dense table. Exercise that tradeoff at the ticket's optical depth.
    edge_count = 600_000
    rng = np.random.default_rng(1234)
    first = rng.integers([0, 0, 0], [669, 1190, 12], size=(edge_count, 3), dtype=np.int32)
    axes = np.arange(edge_count, dtype=np.int32) % 3
    second = first.copy()
    second[np.arange(edge_count), axes] += 1
    kernel = reference._split_patch_edges_numba
    kernel(first[:1], second[:1], axes[:1], 0)  # Exclude compilation from both measurements.

    def peak_bytes(budget: int) -> int:
        tracemalloc.start()
        try:
            starts, ends, counts = kernel(first, second, axes, budget)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        np.testing.assert_array_equal(starts, first)
        np.testing.assert_array_equal(ends, second)
        assert np.all(counts == 1)
        return peak

    dense_peak = peak_bytes(32 * 1024 ** 2)
    assert peak_bytes(reference.DENSE_SPLIT_TABLE_MAX_BYTES) < dense_peak


@pytest.mark.parametrize("seed", [4, 71, 371])
def test_native_surface_matches_reference_by_index_and_part(
    seed: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    native = pytest.importorskip("lumina_kernels")
    assert layered_meshing.kernels is native
    rng = np.random.default_rng(seed)
    labels = rng.integers(0, 3, (4, 11, 17), dtype=np.int16)
    labels[:, 3:7, 4:8] = -1
    labels[:, :2, :2] = _topological_singularity("pinched-columns").astype(np.int16)
    edges = np.array([0, 2, 5, 6, 17], dtype=np.int64)
    for material in (0, 1, 2, 3):
        kwargs = dict(material_id=material, height_px=19, z_edges=edges,
                      policy=layered_meshing.LayeredMeshPolicy(validate_output=True))
        actual = build_labeled_surface_mesh(labels, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(layered_meshing, "kernels", reference)
            expected = build_labeled_surface_mesh(labels, **kwargs)
        if material == 3:
            assert actual is expected is None
            continue
        np.testing.assert_array_equal(actual.vertices, expected.vertices, strict=True)
        np.testing.assert_array_equal(actual.faces, expected.faces, strict=True)
        assert get_mesh_export_part_ranges(actual) == get_mesh_export_part_ranges(expected)
        assert actual.metadata == expected.metadata
        assert actual.is_watertight and actual.is_winding_consistent
        assert actual.volume == expected.volume == np.sum((labels == material) * np.diff(edges)[:, None, None])


def test_native_component_array_contract_and_ownership() -> None:
    native = pytest.importorskip("lumina_kernels")
    mask = _topological_singularity("full-span-ridge-with-notch")
    origins = np.array([[0, 0, 0], [10, 2, 3]], dtype=np.int64)
    arrays = native.mesh_components(mask, origins, 20, False)
    assert arrays[0].dtype == np.float32 and arrays[1].dtype == np.uint32
    for output, expected in zip(arrays, reference.mesh_components(mask, origins, 20, False), strict=True):
        assert output.flags.c_contiguous
        np.testing.assert_array_equal(output, expected, strict=True)
    with pytest.raises(TypeError):
        native.mesh_components(mask[:, :, ::-1], origins, 20, False)
    with pytest.raises(ValueError):
        native.mesh_components(mask, origins[:, :2].copy(), 20, False)


# ---------------------------------------------------------------------------
# Writer-domain duplicate detection must match np.unique bit for bit
# ---------------------------------------------------------------------------

_SHIFT_STEPS = (0.0001, 0.0002, 0.0004)


def _unique_duplicate_mask(vertices: np.ndarray) -> np.ndarray:
    if len(vertices) == 0:
        return np.zeros(0, dtype=bool)
    _unique, inverse, counts = np.unique(
        vertices, axis=0, return_inverse=True, return_counts=True,
    )
    return counts[np.ravel(inverse)] > 1


def _assert_mask_matches_unique(vertices: np.ndarray) -> np.ndarray:
    vertices = np.ascontiguousarray(vertices, dtype=np.float32)
    before = vertices.tobytes()
    mask = mesh_writer_domain._duplicate_vertex_mask(vertices)
    assert mask.dtype == np.bool_
    np.testing.assert_array_equal(mask, _unique_duplicate_mask(vertices))
    assert vertices.tobytes() == before
    return mask


def _grid_vertices(count: int, side: int, seed: int = 511) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(-side, side, size=(count, 3)).astype(np.float32) * np.float32(0.1)


@pytest.mark.parametrize(
    ("vertices", "expected"),
    [
        pytest.param(np.zeros((0, 3)), 0, id="empty"),
        pytest.param([[1.0, 2.0, 3.0]], 0, id="single"),
        pytest.param(np.arange(300).reshape(100, 3), 0, id="all-unique"),
        pytest.param(np.tile([[1.5, -2.0, 0.25]], (64, 1)), 64, id="all-duplicate"),
        pytest.param(
            [[0.0, 0.0, 0.0], [-0.0, 0.0, -0.0], [0.0, -0.0, 1.0], [-0.0, 0.0, 1.0],
             *np.arange(3, 63).reshape(20, 3).tolist()],
            4, id="signed-zero",
        ),
    ],
)
def test_duplicate_vertex_mask_matches_unique(vertices, expected: int) -> None:
    assert int(_assert_mask_matches_unique(vertices).sum()) == expected


@pytest.mark.parametrize("side", [200, 40, 12, 6, 2])
def test_duplicate_vertex_mask_matches_unique_across_densities(side: int) -> None:
    _assert_mask_matches_unique(_grid_vertices(20_000, side))


@pytest.mark.parametrize(
    "multipliers",
    [(0, 0, 0), (2654435761, 0, 0), (0, 2246822519, 0), (0, 0, 3266489917)],
)
def test_duplicate_vertex_mask_resolves_forced_hash_collisions(
    monkeypatch: pytest.MonkeyPatch, multipliers: tuple[int, int, int],
) -> None:
    monkeypatch.setattr(mesh_writer_domain, "_VERTEX_HASH_MULTIPLIERS", multipliers)
    vertices = _grid_vertices(2_000, 1_000)
    vertices[:60] = vertices[-60:]
    # Distinct rows that differ on a single axis share the forced bucket.
    vertices[100:300] = vertices[300]
    vertices[100:300, 0] = np.arange(200, dtype=np.float32) + 500
    vertices[400:600] = vertices[600]
    vertices[400:600, 2] = np.arange(200, dtype=np.float32) + 500
    assert _assert_mask_matches_unique(vertices).sum() >= 120


def _contact_shells(shells, static=()):
    """Build one-triangle shells; each contact vertex moves along ``direction`` in Z."""

    vertices, faces, ranges = [], [], []
    for index, (point, direction) in enumerate(shells):
        x, y, z = point
        start = len(vertices)
        # The inward shift opposes the outward normal.
        corners = [(x + 1.0 + index, y, z), (x, y + 1.0 + index, z)]
        if direction > 0:
            corners.reverse()
        vertices.extend([point, *corners])
        ranges.append(MeshExportPartRange(start, start + 3, index, index + 1))
        faces.append((start, start + 1, start + 2))
    vertices.extend(static)
    mesh = SimpleNamespace(
        vertices=np.asarray(vertices, dtype=np.float32),
        faces=np.asarray(faces, dtype=np.uint32),
    )
    return mesh, tuple(ranges)


def _shifted(value: float, direction: int, step: float) -> np.float32:
    return np.float32(np.float64(np.float32(value)) + direction * step)


def _assert_repair_step(shells, static, expected_step) -> None:
    mesh, ranges = _contact_shells(shells, static)
    prepare = mesh_writer_domain.prepare_indexed_shells_for_float32_export
    if expected_step is None:
        with pytest.raises(ValueError, match="exceed the bounded repair grid"):
            prepare(mesh, ranges)
        return
    prepared, faces = prepare(mesh, ranges)
    expected = mesh.vertices.copy()
    for index, (point, direction) in enumerate(shells):
        expected[index * 3, 2] = _shifted(point[2], direction, expected_step)
    assert prepared.tobytes() == expected.tobytes()
    assert faces.tobytes() == mesh.faces.tobytes()


@pytest.mark.parametrize("blocked", [0, 1, 2, 3])
def test_contact_repair_rejects_steps_that_hit_a_static_vertex(blocked: int) -> None:
    shells = [((0.0, 0.0, 0.0), 1), ((0.0, 0.0, 0.0), -1)]
    static = [(0.0, 0.0, _shifted(0.0, 1, step)) for step in _SHIFT_STEPS[:blocked]]
    expected = _SHIFT_STEPS[blocked] if blocked < 3 else None
    _assert_repair_step(shells, static, expected)


@pytest.mark.parametrize(
    ("height", "expected"),
    [(3000.0, 0.0002), (6000.0, 0.0004), (16384.0, None)],
)
def test_contact_repair_rejects_steps_lost_to_float32_rounding(height, expected) -> None:
    shells = [((0.0, 0.0, height), 1), ((0.0, 0.0, height), -1)]
    _assert_repair_step(shells, (), expected)


@pytest.mark.parametrize("blocked", [1, 2])
def test_contact_repair_rejects_steps_where_moved_vertices_meet(blocked: int) -> None:
    shells = []
    for index, step in enumerate(_SHIFT_STEPS[:blocked]):
        x, upper = 20.0 * index, float(np.float32(2 * step))
        assert _shifted(0.0, 1, step) == _shifted(upper, -1, step)
        shells += [
            ((x, 0.0, 0.0), 1), ((x, 0.0, 0.0), -1),
            ((x, 0.0, upper), -1), ((x, 0.0, upper), 1),
        ]
    _assert_repair_step(shells, (), _SHIFT_STEPS[blocked])


def test_contact_repair_keeps_negative_zero_bits() -> None:
    prepare = mesh_writer_domain.prepare_indexed_shells_for_float32_export
    mesh, ranges = _contact_shells([((-0.0, -0.0, -0.0), 1)])
    mesh.vertices.setflags(write=False)
    prepared, _faces = prepare(mesh, ranges)
    assert prepared.tobytes() == mesh.vertices.tobytes()
    assert np.all(prepared[0].view(np.uint32) == 0x80000000)

    mesh, ranges = _contact_shells(
        [((-0.0, 0.0, 0.0), 1), ((0.0, -0.0, -0.0), -1)], static=[(-0.0, 9.0, -0.0)],
    )
    prepared, _faces = prepare(mesh, ranges)
    assert prepared[-1].tobytes() == mesh.vertices[-1].tobytes()
    assert prepared[0, 2] == _shifted(0.0, 1, 0.0001)
    assert prepared[3, 2] == _shifted(0.0, -1, 0.0001)


def test_contact_repair_on_labeled_mesh_matches_unique_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rng = np.random.default_rng(511)
    labels = np.where(rng.random((4, 24, 24)) < 0.4, 3, -1).astype(np.int16)
    mesh = build_labeled_surface_mesh(labels, material_id=3, height_px=24)
    assert mesh is not None
    ranges = get_mesh_export_part_ranges(mesh)
    source = np.ascontiguousarray(mesh.vertices, dtype=np.float32)
    mask = _unique_duplicate_mask(source)
    assert mask.any()

    monkeypatch.setattr(mesh_writer_domain, "_FACE_CHUNK_SIZE", 97)
    prepare = mesh_writer_domain.prepare_indexed_shells_for_float32_export
    prepared, faces = prepare(mesh, ranges)

    moved, directions = mesh_writer_domain._duplicate_vertex_directions(
        source, np.asarray(mesh.vertices), faces, mask,
    )
    np.testing.assert_array_equal(moved, np.flatnonzero(mask))
    for step in _SHIFT_STEPS:
        expected = source.copy()
        expected[moved] = np.asarray(source[moved].astype(np.float64) + directions * step, dtype=np.float32)
        if len(np.unique(expected, axis=0)) == len(expected):
            break
    assert prepared.tobytes() == expected.tobytes()
    assert faces.tobytes() == np.asarray(mesh.faces, dtype=np.uint32).tobytes()
