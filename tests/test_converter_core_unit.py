"""Unit tests for thin wrapper behavior in core.converter."""

from __future__ import annotations

import inspect
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from config import ModelingMode
from core.converter import convert_image_to_3d, generate_final_model, generate_preview_cached


@pytest.mark.parametrize("entry", [convert_image_to_3d, generate_preview_cached])
@pytest.mark.parametrize("use_defaults", [False, True])
@pytest.mark.parametrize("positional", [False, True])
def test_entry_context_preserves_arguments_and_object_identity(
    entry, use_defaults: bool, positional: bool, tmp_path: Path,
) -> None:
    """Forward public inputs while decoding masks and copying profile mappings."""
    signature = inspect.signature(entry)
    supplied = {
        "image_path": str(tmp_path / "image.png"),
        "lut_path": str(tmp_path / "colours.npy"),
        "target_width_mm": 80.0,
        "color_mode": "4-Color (RYBW)",
    }
    if entry is convert_image_to_3d:
        supplied.update(spacer_thick=1.2, structure_mode="Single-sided",
                        add_loop=False, loop_width=6.0, loop_length=8.0,
                        loop_hole=2.5, loop_pos=None)
    backing_mask = np.array([[True, False], [False, True]])
    if not use_defaults:
        supplied.update(
            modeling_mode=ModelingMode.HIGH_FIDELITY,
            material_source="lut",
            selected_materials=["white", "red"],
            replacement_regions=[{"mask": np.ones((2, 2), dtype=bool)}],
        )
        if entry is convert_image_to_3d:
            mask_path = tmp_path / "backing.npy"
            np.save(mask_path, backing_mask)
            supplied.update(
                backing_mask_path=str(mask_path),
                native_filament_profiles={"White": "Bambu PLA Basic @BBL P1S"},
                recipe_overrides=[{"recipe": [0, 1, 0]}],
            )
    bound = signature.bind(**supplied)
    bound.apply_defaults()
    expected = dict(bound.arguments)
    pipeline = "build_image_model_context" if entry is convert_image_to_3d else "run_preview_pipeline"

    with (
        patch(f"core.converter.{pipeline}", return_value={}) as run,
        patch("core.converter._resolve_converter_separate_backing_color_id", side_effect=lambda *args: args[-1]),
    ):
        if positional:
            entry(*bound.args, **bound.kwargs)
        else:
            entry(**bound.arguments)

    received = run.call_args.kwargs if entry is convert_image_to_3d else run.call_args.args[0]
    if entry is convert_image_to_3d:
        mask_path = expected.pop("backing_mask_path")
        profiles = expected.pop("native_filament_profiles")
        if mask_path is None:
            assert received["backing_mask"] is None
        else:
            np.testing.assert_array_equal(received["backing_mask"], backing_mask)
        assert received["native_filament_profiles"] == (profiles or {})
        if profiles is not None:
            received["native_filament_profiles"]["White"] = "different preset"
            assert profiles == {"White": "Bambu PLA Basic @BBL P1S"}
    for name, value in expected.items():
        assert received[name] is value, name


def test_height_identity_path_preserves_legacy_positional_bindings() -> None:
    """New height identity input must not shift either public positional API."""

    for public_api in (convert_image_to_3d, generate_final_model):
        signature = inspect.signature(public_api)
        positional_names = [
            name
            for name, parameter in signature.parameters.items()
            if parameter.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
        matched_index = positional_names.index("matched_rgb_path")
        assert positional_names[matched_index : matched_index + 5] == [
            "matched_rgb_path",
            "mask_solid_path",
            "quantized_image_path",
            "material_matrix_path",
            "reuse_preview_analysis",
        ]
        for keyword_only_name in (
            "height_identity_rgb_path",
            "original_matched_rgb_path",
            "original_material_matrix_path",
            "edit_projection",
        ):
            assert (
                signature.parameters[keyword_only_name].kind
                is inspect.Parameter.KEYWORD_ONLY
            )

        sentinels = [object() for _ in positional_names]
        bound = signature.bind(*sentinels)
        for name, sentinel in zip(positional_names, sentinels):
            assert bound.arguments[name] is sentinel
        assert "height_identity_rgb_path" not in bound.arguments


def test_generate_final_model_forwards_fridge_magnet_kwargs_intact() -> None:
    """generate_final_model should pass fridge-magnet kwargs through unchanged."""

    expected_fridge_magnets = [
        {
            "id": "magnet-round",
            "shape": "round",
            "preset_key": "round-18",
            "diameter_mm": 18.0,
            "width_mm": None,
            "height_mm": None,
            "thickness_mm": 2.0,
            "center_x_mm": 20.0,
            "center_y_mm": 25.0,
        },
        {
            "id": "magnet-rect",
            "shape": "rect",
            "preset_key": "rect-20x10",
            "diameter_mm": None,
            "width_mm": 20.0,
            "height_mm": 10.0,
            "thickness_mm": 2.5,
            "center_x_mm": 40.0,
            "center_y_mm": 15.0,
        },
    ]

    with patch(
        "core.converter.convert_image_to_3d",
        return_value=("out.3mf", "out.glb", None, "OK", None),
    ) as convert_image_to_3d_mock:
        result = generate_final_model(
            image_path="image.png",
            lut_path="lut.npy",
            target_width_mm=80.0,
            spacer_thick=1.5,
            structure_mode="Single-sided",
            color_mode="4-Color (RYBW)",
            add_loop=True,
            loop_width=5.0,
            loop_length=10.0,
            loop_hole=3.0,
            loop_pos=(50.0, 50.0),
            modeling_mode=ModelingMode.HIGH_FIDELITY,
            quantize_colors=64,
            enable_fridge_magnet=True,
            fridge_magnets=expected_fridge_magnets,
        )

    assert result == ("out.3mf", "out.glb", None, "OK", None)
    assert convert_image_to_3d_mock.call_args.kwargs["enable_fridge_magnet"] is True
    assert convert_image_to_3d_mock.call_args.kwargs["fridge_magnets"] == expected_fridge_magnets


def test_generate_final_model_forwards_device_profile_id() -> None:
    """generate_final_model should forward registry device profile selection."""

    with patch(
        "core.converter.convert_image_to_3d",
        return_value=("out.3mf", "out.glb", None, "OK", None),
    ) as convert_image_to_3d_mock:
        result = generate_final_model(
            image_path="image.png",
            lut_path="lut.npy",
            target_width_mm=80.0,
            spacer_thick=1.5,
            structure_mode="Single-sided",
            color_mode="4-Color (RYBW)",
            add_loop=False,
            loop_width=4.0,
            loop_length=8.0,
            loop_hole=2.5,
            loop_pos=None,
            modeling_mode=ModelingMode.HIGH_FIDELITY,
            quantize_colors=64,
            device_profile_id="BambuStudio:bbl:bambu-lab-h2d:0.4",
        )

    assert result == ("out.3mf", "out.glb", None, "OK", None)
    assert (
        convert_image_to_3d_mock.call_args.kwargs["device_profile_id"]
        == "BambuStudio:bbl:bambu-lab-h2d:0.4"
    )
