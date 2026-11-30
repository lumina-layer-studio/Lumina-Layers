"""Magnet cavities must retain their physical cuts with one plane per label run."""

from types import SimpleNamespace

import numpy as np
import pytest

from config import ModelingMode
from core.pipeline import s06_voxel_building as s06, s07_mesh_generation, s08_auxiliary_meshes


@pytest.mark.parametrize("layout", ["face_down", "double", "face_up", "relief", "cloisonne"])
def test_overlapping_cavities_store_exact_runs_at_original_depths(layout: str) -> None:
    solid = np.ones((7, 9), dtype=bool)
    solid[3, 7] = False  # Bare backing beneath an unpainted cell stays solid.
    material = np.tile(np.array([2, 2, 1, 2], dtype=np.int16), (*solid.shape, 1))
    material[~solid] = -1
    rgb = np.zeros((*solid.shape, 3), dtype=np.uint8)
    rgb[:, :4] = 255
    ctx = {
        "material_matrix": material, "mask_solid": solid, "backing_mask": np.ones_like(solid),
        "spacer_thick": 1.2, "layer_height_mm": 0.1, "pixel_scale": 1.0,
        "matched_rgb": rgb, "backing_color_id": 2,
        "color_mode": "5-Color Extended" if layout == "face_up" else "4-Color",
        "structure_mode": "Double-sided" if layout == "double" else "Single-sided",
        "enable_relief": layout == "relief", "color_height_map": {"#ffffff": 0.8, "#000000": 1.6},
        "enable_cloisonne": layout == "cloisonne", "wire_height_mm": 0.3,
        "processor": SimpleNamespace(_extract_wireframe_mask=lambda *_: rgb[..., 0] == 255),
    }
    plain = s06.run(dict(ctx))
    dense = plain["full_matrix"]
    if plain["voxel_z_edges"] is not None:
        dense = np.repeat(dense, np.diff(plain["voxel_z_edges"]), axis=0)
    expected = dense.copy()

    # The 2.2 mm circle covers five cell centers. The shallower rectangle
    # overlaps its center row. Both keep four 0.1 mm layers at the outer face.
    circle = np.zeros_like(solid)
    circle[3, 2:5] = True
    circle[2:5, 3] = True
    rectangle = np.zeros_like(solid)
    rectangle[3, 3:8] = True
    backing = plain["backing_metadata"]
    bottom, top = backing["backing_z_range"]
    for footprint, depth in ((circle, 5), (rectangle, 2)):
        start = 4 if bottom == 0 else top + 1 - 4 - depth
        for z in range(start, start + depth):
            covered = (backing["backing_z_min_map"] >= 0) & (backing["backing_z_max_map"] >= z)
            expected[z, solid & footprint & covered] = -1

    actual = s06.run(dict(ctx, enable_fridge_magnet=True, fridge_magnets=[
        {"shape": "round", "center_x_mm": -1, "diameter_mm": 2.2, "thickness_mm": 0.5},
        {"shape": "rect", "center_x_mm": 1, "width_mm": 5, "height_mm": 1, "thickness_mm": 0.2},
    ]))
    assert not actual.get("error")
    starts = np.r_[0, np.flatnonzero(np.any(expected[1:] != expected[:-1], axis=(1, 2))) + 1]
    np.testing.assert_array_equal(actual["voxel_z_edges"], np.r_[starts, len(expected)])
    np.testing.assert_array_equal(actual["full_matrix"], expected[starts])
    assert actual["total_layers"] == len(expected)
    assert actual["backing_metadata"]["backing_z_range"] == (bottom, top)


def test_separate_backing_mesh_has_blind_cavity_caps_at_physical_heights() -> None:
    solid = np.ones((8, 10), dtype=bool)
    ctx = s06.run({
        "material_matrix": np.full((*solid.shape, 3), 1, dtype=np.int8), "mask_solid": solid,
        "matched_rgb": np.zeros((*solid.shape, 3), dtype=np.uint8), "target_h": 8,
        "spacer_thick": 1.5, "layer_height_mm": 0.1, "pixel_scale": 0.25,
        "backing_color_id": -2, "separate_backing": True, "enable_fridge_magnet": True,
        "fridge_magnets": [{"shape": "rect", "width_mm": 1.0, "height_mm": 0.5, "thickness_mm": 0.6}],
        "modeling_mode": ModelingMode.HIGH_FIDELITY, "slot_names": ["White", "Red"],
        "preview_colors": {0: [255, 255, 255, 255], 1: [255, 0, 0, 255]},
    })
    scene = s08_auxiliary_meshes.run(s07_mesh_generation.run(ctx))["scene"]
    np.testing.assert_allclose(scene.geometry["Red"].bounds[:, 2], [0.0, 0.3])
    backing = scene.geometry["Backing"]
    assert backing.is_watertight
    assert backing.volume == pytest.approx(2.5 * 2.0 * 1.5 - 1.0 * 0.5 * 0.6)
    np.testing.assert_allclose(backing.bounds[:, 2], [0.3, 1.8])
    for z in (0.8, 1.4):
        cap_faces = np.all(np.isclose(backing.triangles[:, :, 2], z), axis=1)
        assert backing.area_faces[cap_faces].sum() == pytest.approx(0.5)
        cap_xy = backing.triangles[cap_faces, :, :2].reshape(-1, 2)
        np.testing.assert_allclose(cap_xy.min(axis=0), [0.75, 0.75])
        np.testing.assert_allclose(cap_xy.max(axis=0), [1.75, 1.25])
