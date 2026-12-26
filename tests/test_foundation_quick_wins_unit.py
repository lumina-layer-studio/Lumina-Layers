"""Focused regression tests for Item #493 foundation quick wins (serial hello & super-unit reflectance)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from core.material_candidate_cache import _predict_candidate_linear
from core.material_color_solver import (
    MAX_OPTICAL_REFLECTANCE,
    MaterialParams,
    beer_lambert_layer,
    find_white_material_index,
    forward_batch_model,
)
from core.material_inverse_refinement import (
    MaterialInverseRefinementConfig,
    refine_material_matches,
    required_bottom_color_mask,
)
from core.material_layer_dp import _LayerDpState
from core.material_lut_synthesis import validate_stage_a_solver_parameters
from core.single_stage import material_calibration, material_runs
from core.workshop.serial_hello import HELLO_PROTOCOL, HelloStreamDecoder


def test_serial_hello_decoder_skips_ch340_reset_noise_and_rejects_malformed_hello() -> None:
    challenge = "c" * 32
    ack = json.dumps(
        {
            "protocol": HELLO_PROTOCOL,
            "version": 1,
            "type": "hello_ack",
            "challenge": challenge,
            "device_model": "lumina.box-v1",
            "plugin_id": "lumina.box",
        }
    ).encode("utf-8")

    decoder = HelloStreamDecoder(challenge)
    assert decoder.feed(b"\xff\xfe\x80\r\n\n\xf0\x7b\x99\n").status == "pending"
    inline_noise_plus_ack = b"\xff\x00\xfe" + ack + b"\nREADY\n"
    outcome = decoder.feed(inline_noise_plus_ack)
    assert outcome.status == "identified"
    assert outcome.identity is not None
    assert outcome.identity.device_model == "lumina.box-v1"
    assert outcome.identity.plugin_id_hint == "lumina.box"
    assert outcome.trailing_bytes == b"READY\n"

    bad_hello = (
        b"\xff\xfe"
        + f'{{"protocol":"{HELLO_PROTOCOL}","version":2,"type":"hello_ack","challenge":"{challenge}","device_model":"lumina.box-v1"}}\n'.encode(
            "utf-8"
        )
    )
    bad_outcome = HelloStreamDecoder(challenge).feed(bad_hello)
    assert bad_outcome.status == "error"
    assert bad_outcome.error_code == "invalid_protocol"


def test_super_unit_reflectance_1_30_preserved_and_unit_range_bit_identical() -> None:
    assert MAX_OPTICAL_REFLECTANCE == 2.5

    thickness = np.array([0.0, 0.08, 0.16, 0.32, 0.64, 1.28, 2.00], dtype=np.float64)
    true_e_super = 1.30
    true_k_super = 4.2
    c0_w_super = 1.26
    c0_b_super = 0.04
    white_super = true_e_super + (c0_w_super - true_e_super) * np.exp(-true_k_super * thickness)
    black_super = true_e_super + (c0_b_super - true_e_super) * np.exp(-true_k_super * thickness)

    e_fit, k_fit, c0_w_fit, c0_b_fit, rmse = material_calibration._fit_component(
        thickness, white_super, black_super
    )
    assert abs(e_fit - 1.30) < 1e-4
    assert abs(k_fit - 4.2) < 1e-3
    assert abs(c0_w_fit - 1.26) < 1e-9
    assert abs(c0_b_fit - 0.04) < 1e-9
    assert rmse < 1e-6

    # Bit-for-bit check on [0, 1] observations against the exact legacy [0, 1] least_squares bounds.
    from scipy.optimize import least_squares

    white_unit = 0.88 + (0.94 - 0.88) * np.exp(-3.5 * thickness)
    black_unit = 0.88 + (0.03 - 0.88) * np.exp(-3.5 * thickness)
    e_u, k_u, c0_wu, c0_bu, rmse_u = material_calibration._fit_component(
        thickness, white_unit, black_unit
    )
    c0_w_ref = float(np.clip(white_unit[0], 0.0, 1.0))
    c0_b_ref = float(np.clip(black_unit[0], 0.0, 1.0))
    e_init_ref = float(np.clip(0.5 * (white_unit[-1] + black_unit[-1]), 0.0, 1.0))
    ratio_ref = (white_unit[1:] - e_init_ref) / (c0_w_ref - e_init_ref)
    k_init_ref = float(np.median(-np.log(ratio_ref) / thickness[1:]))
    ref_res = least_squares(
        lambda x: np.concatenate(
            [
                x[0] + (c0_w_ref - x[0]) * np.exp(-x[1] * thickness) - white_unit,
                x[0] + (c0_b_ref - x[0]) * np.exp(-x[1] * thickness) - black_unit,
            ]
        ),
        np.array([e_init_ref, k_init_ref]),
        bounds=(np.array([0.0, 1e-6]), np.array([1.0, 200.0])),
        method="trf",
        max_nfev=2000,
    )
    assert e_u == float(ref_res.x[0])
    assert k_u == float(ref_res.x[1])
    assert c0_wu == c0_w_ref
    assert c0_bu == c0_b_ref
    assert rmse_u >= 0.0

    # Stage A validation preserves 1.30 and rejects > 2.5.
    stage_a_ok = {
        "parameters": {
            "channels": [{"E": [1.28, 1.30, 1.34], "k": [4.0, 4.1, 4.2]}],
            "substrates": [{"substrate_id": "white", "C0": [1.23, 1.25, 1.27]}],
        }
    }
    e_vec, k_vec, c0_vec = validate_stage_a_solver_parameters(
        stage_a_ok, material_label="Liushuo_SuperWhite"
    )
    np.testing.assert_allclose(e_vec, [1.28, 1.30, 1.34])
    np.testing.assert_allclose(k_vec, [4.0, 4.1, 4.2])
    np.testing.assert_allclose(c0_vec, [1.23, 1.25, 1.27])

    stage_a_too_high = {
        "parameters": {
            "channels": [{"E": [1.30, 2.55, 1.30], "k": [4.0, 4.1, 4.2]}],
            "substrates": [{"substrate_id": "white", "C0": [1.0, 1.0, 1.0]}],
        }
    }
    with pytest.raises(ValueError, match="<= 2.5"):
        validate_stage_a_solver_parameters(stage_a_too_high, material_label="OutOfRange")

    # Measured gradient preview accepts 1.30 observations and rejects > 2.5.
    archive_super = {
        "material_summary": {
            "fit_samples": {
                "thickness_mm": [0.0, 0.16, 0.64],
                "black_linear": [[0.03, 0.03, 0.03], [0.70, 0.70, 0.70], [1.30, 1.30, 1.30]],
                "white_linear": [[1.24, 1.24, 1.24], [1.28, 1.28, 1.28], [1.30, 1.30, 1.30]],
            }
        }
    }
    assert "preview_swatches" in material_runs.measured_gradient_preview(archive_super)
    archive_over = {
        "material_summary": {
            "fit_samples": {
                "thickness_mm": [0.0, 0.16],
                "black_linear": [[0.03, 0.03, 0.03], [2.6, 2.6, 2.6]],
                "white_linear": [[1.0, 1.0, 1.0], [2.6, 2.6, 2.6]],
            }
        }
    }
    assert material_runs.measured_gradient_preview(archive_over) == {}

    # Solver white detection, candidate linear cache, layer DP, and inverse refinement preserve 1.30.
    super_white = MaterialParams(
        name="SuperWhite",
        directory_name="SuperWhite",
        E=np.array([1.30, 1.30, 1.30], dtype=np.float64),
        k=np.array([6.0, 6.0, 6.0], dtype=np.float64),
        C0_white=np.array([1.25, 1.25, 1.25], dtype=np.float64),
        estimated_rgb=(255, 255, 255),
    )
    black_mat = MaterialParams(
        name="Black",
        directory_name="Black",
        E=np.array([0.02, 0.02, 0.02], dtype=np.float64),
        k=np.array([12.0, 12.0, 12.0], dtype=np.float64),
        C0_white=np.array([1.0, 1.0, 1.0], dtype=np.float64),
        estimated_rgb=(18, 18, 18),
    )
    chromatic_neon = MaterialParams(
        name="NeonBlue",
        directory_name="NeonBlue",
        E=np.array([0.90, 0.95, 2.20], dtype=np.float64),
        k=np.array([5.0, 5.0, 5.0], dtype=np.float64),
        C0_white=np.array([1.0, 1.0, 1.0], dtype=np.float64),
        estimated_rgb=(220, 230, 255),
    )
    assert find_white_material_index([black_mat, chromatic_neon, super_white]) == 2
    assert find_white_material_index([black_mat, chromatic_neon]) is None

    recipes = np.zeros((1, 5), dtype=np.int32)
    cand_linear = _predict_candidate_linear(
        recipes=recipes,
        materials=[super_white, black_mat],
        layer_height_mm=0.08,
        substrate="white",
        batch_recipe_count=1024,
    )
    assert float(np.min(cand_linear)) > 1.20

    dp_res = _LayerDpState(
        colors=np.array([[1.30, 1.30, 1.30]], dtype=np.float64),
        recipes=recipes,
        switches=np.zeros(1, dtype=np.int32),
        cell=0.5,
        states_per_layer=(1,),
    ).result()
    np.testing.assert_allclose(dp_res.linear_rgb, [[1.30, 1.30, 1.30]])

    mask = required_bottom_color_mask(
        np.array([[1.30, 1.30, 1.30], [2.70, 1.0, 1.0]], dtype=np.float64),
        tolerance=0.05,
        upper_bound=1.30,
    )
    assert mask.tolist() == [True, False]

    # Bit-for-bit forward_batch_model & beer_lambert_layer equivalence on [0, 1] palette.
    unit_white = MaterialParams(
        name="White",
        directory_name="White",
        E=np.array([0.95, 0.95, 0.95], dtype=np.float64),
        k=np.array([5.5, 5.5, 5.5], dtype=np.float64),
        C0_white=np.array([0.98, 0.98, 0.98], dtype=np.float64),
        estimated_rgb=(248, 248, 248),
    )
    unit_recipes = np.array([[0, 1, 0, 0, 1], [1, 1, 0, 0, 0]], dtype=np.int32)
    batch_pred = forward_batch_model(unit_recipes, [unit_white, black_mat], 0.08)
    cand_unit_pred = _predict_candidate_linear(
        recipes=unit_recipes,
        materials=[unit_white, black_mat],
        layer_height_mm=0.08,
        substrate="white",
        batch_recipe_count=1024,
    )
    for row_idx, recipe_row in enumerate(unit_recipes):
        c = np.ones(3, dtype=np.float64)
        for mat_idx in recipe_row:
            mat = [unit_white, black_mat][int(mat_idx)]
            c = beer_lambert_layer(c, mat.E, mat.k, 0.08)
        assert np.array_equal(batch_pred[row_idx], c)
        assert np.array_equal(cand_unit_pred[row_idx], np.clip(cand_unit_pred[row_idx], 0.0, 1.0))
        np.testing.assert_allclose(cand_unit_pred[row_idx], c, rtol=0.0, atol=1e-15)

    refined = refine_material_matches(
        target_srgb=np.array([[255, 255, 255]], dtype=np.uint8),
        baseline_matched_srgb=np.array([[18, 18, 18]], dtype=np.uint8),
        baseline_recipes=np.array([[1, 1, 1, 1, 1]], dtype=np.int32),
        baseline_delta_e=np.array([90.0], dtype=np.float64),
        materials=[super_white, black_mat],
        layer_count=5,
        layer_height_mm=0.08,
        substrate="white",
        config=MaterialInverseRefinementConfig(enabled=True),
    )
    assert refined.matched_srgb.shape == (1, 3)
    assert refined.recipes.shape == (1, 5)
    assert float(refined.delta_e[0]) < 90.0


def test_workshop_v3_materials_accepts_1_30_and_rejects_above_2_5(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(tmp_path / "workshop-data"))
    client = TestClient(create_app())
    ok_resp = client.post(
        "/api/workshop/v1/v3/materials/liushuo-super-white",
        json={"name": "六朔超白", "reflectance": [1.24, 1.30, 1.34]},
    )
    assert ok_resp.status_code == 200

    bad_resp = client.post(
        "/api/workshop/v1/v3/materials/out-of-bounds",
        json={"name": "非法超界", "reflectance": [1.30, 2.51, 1.30]},
    )
    assert bad_resp.status_code == 422
