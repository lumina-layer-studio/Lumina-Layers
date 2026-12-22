import numpy as np
import pytest

from core.pipeline.s06_voxel_building import run
from core.print_layers import resolve_export_plan, resolve_print_structure


@pytest.mark.parametrize("preference", [None, "down", "up"])
@pytest.mark.parametrize("double", [False, True])
@pytest.mark.parametrize("five", [False, True])
@pytest.mark.parametrize("relief", [False, True])
@pytest.mark.parametrize("cloisonne", [False, True])
def test_viewing_face_precedence(preference, double, five, relief, cloisonne):
    mode = "Double-sided" if double else "Single-sided"
    color = "5-Color Extended" if five else "4-Color"
    expected_face = "up" if five or cloisonne or relief else "double" if double else preference or "down"
    expected_mode = "单面" if five or cloisonne else mode
    assert resolve_print_structure(mode, color, "lut", face_orientation=preference,
                                   relief=relief, cloisonne=cloisonne) == (expected_mode, expected_face)
    plan = resolve_export_plan(dict(structure_mode=mode, color_mode=color, face_orientation=preference,
                                    enable_relief=relief, enable_cloisonne=cloisonne))
    assert plan.structure == (expected_mode, expected_face)
    assert plan.mirror_single_sided == (expected_face == "down")


@pytest.mark.parametrize("settings", [
    {"face_orientation": "up"},
    {"color_mode": "5-Color Extended"},
    {"enable_relief": True, "color_height_map": {}},
], ids=["single-face-up", "five-color", "flat-relief"])
def test_face_up_optical_order_and_sealed_magnet_pocket(settings):
    material = np.array([[[1, 2], [3, 1], [2, 3]]])
    ctx = run({
        "structure_mode": "Single-sided", **settings,
        "material_matrix": material, "mask_solid": np.ones((1, 3), bool),
        "matched_rgb": np.zeros((1, 3, 3), dtype=np.uint8),
        "spacer_thick": 1.6, "layer_height_mm": .1, "pixel_scale": 1.,
        "enable_fridge_magnet": True, "fridge_magnets": [
            {"shape": "round", "diameter_mm": 1., "thickness_mm": .8},
        ],
    })
    volume = np.repeat(ctx["full_matrix"], np.diff(ctx["voxel_z_edges"]), axis=0)
    assert ctx["bambu_face_orientation"] == "up"
    np.testing.assert_array_equal(volume[:4], 0)
    np.testing.assert_array_equal(volume[4:12, 0], np.tile([0, -1, 0], (8, 1)))
    np.testing.assert_array_equal(volume[12:16], 0)
    np.testing.assert_array_equal(volume[16:], material.transpose(2, 0, 1)[::-1])


def test_free_color_occupies_only_its_optical_voxels_when_face_up():
    material = np.array([[[1, -1], [0, 1]]])
    ctx = run({
        "structure_mode": "Single-sided", "face_orientation": "up",
        "material_matrix": material, "mask_solid": np.ones((1, 2), bool),
        "matched_rgb": np.array([[[17, 34, 51], [0, 0, 0]]]),
        "spacer_thick": .4, "layer_height_mm": .1, "pixel_scale": 1.,
        "slot_names": ["Base", "Red"], "preview_colors": {0: [0, 0, 0, 255]},
        "free_color_set": {"#112233"},
    })
    volume = np.repeat(ctx["full_matrix"], np.diff(ctx["voxel_z_edges"]), axis=0)
    np.testing.assert_array_equal(volume[:4], 0)
    np.testing.assert_array_equal(volume[4:, 0, :], [[-1, 1], [2, 0]])
    assert ctx["slot_names"][2] == "Free_112233"
    assert ctx["preview_colors"][2] == [17, 34, 51, 255]


@pytest.mark.parametrize(("base", "first"), [(1.44, .08), (1.60, .20)])
def test_face_up_first_layer_respects_embedded_magnet_planes(base, first):
    params = dict(structure_mode="Single-sided", face_orientation="up", spacer_thick=base,
                  enable_fridge_magnet=True, fridge_magnets=[{"thickness_mm": .8}])
    plan = resolve_export_plan(params)
    assert plan.backing_planes_mm == pytest.approx((.4, 1.2))
    assert plan.initial_layer_height_mm == pytest.approx(first)
    for height in (*plan.backing_planes_mm, plan.base_height_mm):
        assert height / first == pytest.approx(round(height / first))


@pytest.mark.parametrize("override", [{"backing_output": "separate_project"},
                                      {"enable_base_layer_height_modifier": False}])
def test_face_up_independent_plates_and_disabled_modifier_keep_optical_height(override):
    plan = resolve_export_plan(dict(structure_mode="Single-sided", face_orientation="up",
                                    spacer_thick=1.28, layer_height_mm=.08, **override))
    assert plan.initial_layer_height_mm == plan.layer_height_mm
    assert not plan.backing.layer_modifier


def test_model_surface_coating_keeps_first_layer_on_the_film():
    plan = resolve_export_plan(dict(
        surface_overlay_enabled=True,
        enable_coating=True,
        coating_height_mm=0.08,
        display_layer_heights_mm=(0.08, 0.08, 0.08, 0.08),
        structure_mode="Single-sided",
        color_mode="4-Color",
        spacer_thick=1.2,
        color_layers=5,
    ))
    assert plan.surface is True
    assert plan.coating_height_mm == pytest.approx(0.08)
    assert plan.layer_height_mm == pytest.approx(0.08)
    assert plan.initial_layer_height_mm == pytest.approx(0.08)
    settings = plan.layer_settings()
    assert settings["layer_height"] == "0.08"
    assert settings["initial_layer_height"] == "0.08"

    mismatched = resolve_export_plan(dict(
        surface_overlay_enabled=True,
        enable_coating=True,
        coating_height_mm=0.12,
        display_layer_heights_mm=(0.08, 0.08, 0.08, 0.12),
        structure_mode="Single-sided",
        color_mode="4-Color",
    ))
    assert mismatched.layer_height_mm == pytest.approx(0.08)
    assert mismatched.initial_layer_height_mm == pytest.approx(0.12)
    assert mismatched.layer_settings()["initial_layer_height"] == "0.12"
