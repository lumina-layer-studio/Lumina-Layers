"""Vector GLB v2 buffer sorting, quantization and shared-view safety."""

import numpy as np

from core.pipeline import vector_glb_preview


def test_v2_postprocessor_sorts_triangle_indices_for_gzip() -> None:
    original = np.asarray(
        [
            [5, 4, 3],
            [0, 2, 1],
            [2, 3, 0],
        ],
        dtype="<u2",
    )
    buffer_items = {0: original.reshape(-1).tobytes()}
    tree = {
        "accessors": {
            0: {
                "componentType": vector_glb_preview._GLTF_UINT16_COMPONENT_TYPE,
                "count": int(original.size),
                "bufferView": 0,
                "type": "SCALAR",
            }
        },
        "meshes": [
            {
                "primitives": [
                    {
                        "indices": 0,
                        "mode": 4,
                    }
                ]
            }
        ],
    }

    vector_glb_preview._sort_v2_triangle_index_buffers_for_gzip(buffer_items, tree)

    sorted_indices = np.frombuffer(buffer_items[0], dtype="<u2").reshape((-1, 3))
    expected = np.asarray(
        [
            [0, 2, 1],
            [2, 3, 0],
            [5, 4, 3],
        ],
        dtype=np.uint16,
    )
    np.testing.assert_array_equal(sorted_indices, expected)
    assert {tuple(row) for row in sorted_indices.tolist()} == {
        tuple(row) for row in original.tolist()
    }


def test_v2_postprocessor_sorts_quantized_positions_and_remaps_indices() -> None:
    positions = np.asarray(
        [
            [10, 0, 0],
            [0, 0, 0],
            [5, 0, 0],
        ],
        dtype="<u2",
    )
    indices = np.asarray([0, 1, 2], dtype="<u2")
    buffer_items = {
        0: indices.tobytes(),
        1: positions.reshape(-1).tobytes(),
    }
    tree = {
        "accessors": {
            0: {
                "componentType": vector_glb_preview._GLTF_UINT16_COMPONENT_TYPE,
                "count": int(indices.size),
                "bufferView": 0,
                "type": "SCALAR",
                "min": [0],
                "max": [2],
            },
            1: {
                "componentType": vector_glb_preview._GLTF_UINT16_COMPONENT_TYPE,
                "normalized": True,
                "count": int(len(positions)),
                "bufferView": 1,
                "type": "VEC3",
                "min": [0, 0, 0],
                "max": [10, 0, 0],
            },
        },
        "meshes": [
            {
                "primitives": [
                    {
                        "indices": 0,
                        "attributes": {"POSITION": 1},
                        "mode": 4,
                    }
                ]
            }
        ],
    }

    vector_glb_preview._sort_quantized_position_buffers_for_gzip(buffer_items, tree)

    sorted_positions = np.frombuffer(buffer_items[1], dtype="<u2").reshape((-1, 3))
    remapped_indices = np.frombuffer(buffer_items[0], dtype="<u2")
    np.testing.assert_array_equal(
        sorted_positions,
        np.asarray(
            [
                [0, 0, 0],
                [5, 0, 0],
                [10, 0, 0],
            ],
            dtype=np.uint16,
        ),
    )
    np.testing.assert_array_equal(remapped_indices, np.asarray([2, 0, 1], dtype=np.uint16))
    assert tree["accessors"][0]["min"] == [0]
    assert tree["accessors"][0]["max"] == [2]


def test_v2_postprocessor_sorts_vertex_attributes_with_quantized_positions() -> None:
    positions = np.asarray(
        [
            [10, 0, 0],
            [0, 0, 0],
            [5, 0, 0],
        ],
        dtype="<u2",
    )
    normals = np.asarray(
        [
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
        ],
        dtype="<f4",
    )
    indices = np.asarray([0, 1, 2], dtype="<u2")
    buffer_items = {
        0: indices.tobytes(),
        1: positions.reshape(-1).tobytes(),
        2: normals.reshape(-1).tobytes(),
    }
    tree = {
        "accessors": {
            0: {
                "componentType": vector_glb_preview._GLTF_UINT16_COMPONENT_TYPE,
                "count": int(indices.size),
                "bufferView": 0,
                "type": "SCALAR",
                "min": [0],
                "max": [2],
            },
            1: {
                "componentType": vector_glb_preview._GLTF_UINT16_COMPONENT_TYPE,
                "normalized": True,
                "count": int(len(positions)),
                "bufferView": 1,
                "type": "VEC3",
                "min": [0, 0, 0],
                "max": [10, 0, 0],
            },
            2: {
                "componentType": vector_glb_preview._GLTF_FLOAT_COMPONENT_TYPE,
                "count": int(len(normals)),
                "bufferView": 2,
                "type": "VEC3",
            },
        },
        "meshes": [
            {
                "primitives": [
                    {
                        "indices": 0,
                        "attributes": {"POSITION": 1, "NORMAL": 2},
                        "mode": 4,
                    }
                ]
            }
        ],
    }

    vector_glb_preview._sort_quantized_position_buffers_for_gzip(buffer_items, tree)

    sorted_normals = np.frombuffer(buffer_items[2], dtype="<f4").reshape((-1, 3))
    np.testing.assert_array_equal(
        sorted_normals,
        np.asarray(
            [
                [0.0, 1.0, 0.0],
                [0.0, 0.0, 1.0],
                [1.0, 0.0, 0.0],
            ],
            dtype=np.float32,
        ),
    )


def test_sort_quantized_positions_skips_shared_attribute_views_without_corrupting_normals() -> None:
    pos_a = np.asarray(
        [[10, 0, 0], [0, 0, 0], [5, 0, 0]],
        dtype="<u2",
    )
    pos_b = np.asarray(
        [[0, 0, 0], [5, 0, 0], [10, 0, 0]],
        dtype="<u2",
    )
    shared_normals = np.asarray(
        [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
        dtype="<f4",
    )
    idx_a = np.asarray([0, 1, 2], dtype="<u2")
    idx_b = np.asarray([0, 1, 2], dtype="<u2")
    buffer_items = {
        0: pos_a.tobytes(),
        1: pos_b.tobytes(),
        2: shared_normals.tobytes(),
        3: idx_a.tobytes(),
        4: idx_b.tobytes(),
    }
    tree = {
        "accessors": {
            0: {"componentType": 5123, "normalized": True, "type": "VEC3", "count": 3, "bufferView": 0},
            1: {"componentType": 5123, "normalized": True, "type": "VEC3", "count": 3, "bufferView": 1},
            2: {"componentType": 5126, "type": "VEC3", "count": 3, "bufferView": 2},
            3: {"componentType": 5123, "type": "SCALAR", "count": 3, "bufferView": 3},
            4: {"componentType": 5123, "type": "SCALAR", "count": 3, "bufferView": 4},
        },
        "meshes": [
            {"primitives": [{"attributes": {"POSITION": 0, "NORMAL": 2}, "indices": 3, "mode": 4}]},
            {"primitives": [{"attributes": {"POSITION": 1, "NORMAL": 2}, "indices": 4, "mode": 4}]},
        ],
    }

    vector_glb_preview._sort_quantized_position_buffers_for_gzip(buffer_items, tree)

    out_pos_a = np.frombuffer(buffer_items[0], dtype="<u2").reshape((3, 3))
    out_pos_b = np.frombuffer(buffer_items[1], dtype="<u2").reshape((3, 3))
    out_normals = np.frombuffer(buffer_items[2], dtype="<f4").reshape((3, 3))
    out_idx_a = np.frombuffer(buffer_items[3], dtype="<u2")
    out_idx_b = np.frombuffer(buffer_items[4], dtype="<u2")
    np.testing.assert_array_equal(out_pos_a[out_idx_a], pos_a[idx_a])
    np.testing.assert_array_equal(out_normals[out_idx_a], shared_normals[idx_a])
    np.testing.assert_array_equal(out_pos_b[out_idx_b], pos_b[idx_b])
    np.testing.assert_array_equal(out_normals[out_idx_b], shared_normals[idx_b])


def test_quantize_v2_positions_skips_position_buffer_shared_across_distinct_meshes() -> None:
    positions = np.asarray(
        [[1.0, 2.0, 0.0], [11.0, 2.0, 0.0], [1.0, 12.0, 0.0]],
        dtype="<f4",
    )
    buffer_items = {0: positions.tobytes()}
    tree = {
        "accessors": {
            0: {"componentType": 5126, "type": "VEC3", "count": 3, "bufferView": 0},
        },
        "meshes": [
            {"name": "color_a", "primitives": [{"attributes": {"POSITION": 0}, "mode": 4}]},
            {"name": "color_b", "primitives": [{"attributes": {"POSITION": 0}, "mode": 4}]},
        ],
        "nodes": [
            {"mesh": 0},
            {"mesh": 1},
        ],
    }

    vector_glb_preview._quantize_v2_position_buffers_to_uint16(buffer_items, tree)

    assert tree["accessors"][0]["componentType"] == 5126
    assert "translation" not in tree["nodes"][0]
    assert "translation" not in tree["nodes"][1]
    np.testing.assert_array_equal(
        np.frombuffer(buffer_items[0], dtype="<f4").reshape((3, 3)),
        positions,
    )


def test_sort_quantized_positions_skips_shared_index_views_without_corrupting_triangles() -> None:
    pos_a = np.asarray(
        [[0, 0, 0], [10, 65535, 0], [65535, 65535, 0], [65535, 0, 0]],
        dtype="<u2",
    )
    pos_b = np.asarray(
        [[10, 0, 0], [0, 65535, 0], [65535, 65535, 0], [65535, 0, 0]],
        dtype="<u2",
    )
    shared_indices = np.asarray([0, 2, 1, 0, 3, 2], dtype="<u2")
    buffer_items = {
        0: pos_a.tobytes(),
        1: pos_b.tobytes(),
        2: shared_indices.tobytes(),
    }
    tree = {
        "accessors": {
            0: {"componentType": 5123, "normalized": True, "type": "VEC3", "count": 4, "bufferView": 0},
            1: {"componentType": 5123, "normalized": True, "type": "VEC3", "count": 4, "bufferView": 1},
            2: {"componentType": 5123, "type": "SCALAR", "count": 6, "bufferView": 2},
        },
        "meshes": [
            {"primitives": [{"attributes": {"POSITION": 0}, "indices": 2, "mode": 4}]},
            {"primitives": [{"attributes": {"POSITION": 1}, "indices": 2, "mode": 4}]},
        ],
    }

    expected_a = pos_a[shared_indices.reshape((-1, 3))].copy()
    expected_b = pos_b[shared_indices.reshape((-1, 3))].copy()

    vector_glb_preview._sort_quantized_position_buffers_for_gzip(buffer_items, tree)

    out_a = np.frombuffer(buffer_items[0], dtype="<u2").reshape((4, 3))
    out_b = np.frombuffer(buffer_items[1], dtype="<u2").reshape((4, 3))
    out_idx = np.frombuffer(buffer_items[2], dtype="<u2").reshape((-1, 3))
    np.testing.assert_array_equal(out_a[out_idx], expected_a)
    np.testing.assert_array_equal(out_b[out_idx], expected_b)


def test_sort_quantized_positions_handles_uint8_indices_and_preserves_triangles() -> None:
    positions = np.asarray(
        [[65535, 0, 0], [0, 65535, 0], [0, 0, 0], [65535, 65535, 0]],
        dtype="<u2",
    )
    indices = np.asarray([2, 0, 3, 2, 3, 1], dtype="<u1")
    buffer_items = {0: positions.tobytes(), 1: indices.tobytes()}
    tree = {
        "accessors": {
            0: {"componentType": 5123, "normalized": True, "type": "VEC3", "count": 4, "bufferView": 0},
            1: {"componentType": 5121, "type": "SCALAR", "count": 6, "bufferView": 1},
        },
        "meshes": [
            {"primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "mode": 4}]},
        ],
    }
    expected = positions[indices.reshape((-1, 3))].copy()

    vector_glb_preview._sort_quantized_position_buffers_for_gzip(buffer_items, tree)

    out_pos = np.frombuffer(buffer_items[0], dtype="<u2").reshape((4, 3))
    out_idx = np.frombuffer(buffer_items[1], dtype="<u1").reshape((-1, 3))
    np.testing.assert_array_equal(out_pos[out_idx], expected)
