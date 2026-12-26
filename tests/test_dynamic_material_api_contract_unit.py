"""API-boundary contracts for dynamic material layer counts.

动态耗材层数的 API 边界契约测试。
"""

from __future__ import annotations

import json
import math
import os
import pickle
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient


def test_shared_dynamic_material_validator_normalizes_and_rejects_conflicts() -> None:
    from api.routers.converter import common

    validator = getattr(common, "_validate_dynamic_material_settings")
    assert validator(
        material_source="material_archive",
        enabled=True,
        min_layer_count=5,
        max_layer_count=10,
        cam16_ucs_tolerance=0.5,
        hue_weight=0.0,
    ) == (True, 5, 10, 0.5)

    with pytest.raises(HTTPException) as exc_info:
        validator(
            material_source="lut",
            enabled=True,
            min_layer_count=5,
            max_layer_count=10,
            cam16_ucs_tolerance=0.5,
            hue_weight=0.0,
        )
    assert exc_info.value.status_code == 422

    assert validator(
        material_source="lut",
        enabled=False,
        min_layer_count=5,
        max_layer_count=10,
        cam16_ucs_tolerance=0.5,
        hue_weight=1.0,
    ) == (False, 5, 10, 0.5)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("min_layer_count", 4),
        ("min_layer_count", True),
        ("max_layer_count", 31),
        ("cam16_ucs_tolerance", -0.1),
        ("cam16_ucs_tolerance", 5.1),
        ("cam16_ucs_tolerance", math.nan),
    ],
)
def test_shared_dynamic_material_validator_rejects_invalid_ranges(
    field: str,
    value: object,
) -> None:
    from api.routers.converter.common import _validate_dynamic_material_settings

    kwargs = {
        "material_source": "material_archive",
        "enabled": True,
        "min_layer_count": 5,
        "max_layer_count": 10,
        "cam16_ucs_tolerance": 0.5,
        "hue_weight": 0.0,
    }
    kwargs[field] = value
    with pytest.raises(HTTPException) as exc_info:
        _validate_dynamic_material_settings(**kwargs)
    assert exc_info.value.status_code == 422


def test_shared_dynamic_material_validator_rejects_order_and_hue_but_allows_native_vector() -> None:
    from api.routers.converter.common import _validate_dynamic_material_settings

    base = {
        "material_source": "material_archive",
        "enabled": True,
        "min_layer_count": 5,
        "max_layer_count": 10,
        "cam16_ucs_tolerance": 0.5,
        "hue_weight": 0.0,
    }
    for changes in (
        {"min_layer_count": 8, "max_layer_count": 7},
        {"hue_weight": 0.01},
    ):
        with pytest.raises(HTTPException) as exc_info:
            _validate_dynamic_material_settings(**(base | changes))
        assert exc_info.value.status_code == 422

    assert _validate_dynamic_material_settings(
        **(base | {"native_svg_vector": True})
    ) == (True, 5, 10, 0.5)


def test_dynamic_candidate_error_is_pickle_safe_with_context() -> None:
    from core.material_dynamic_solver import DynamicMaterialCandidateError

    original = DynamicMaterialCandidateError(
        "no candidate",
        target_srgb=(12, 34, 56),
        layer_count=6,
        phase="exact_search",
    )

    restored = pickle.loads(pickle.dumps(original))

    assert isinstance(restored, DynamicMaterialCandidateError)
    assert restored.target_srgb == (12, 34, 56)
    assert restored.layer_count == 6
    assert restored.phase == "exact_search"
    assert str(restored) == str(original)


def test_svg_preview_returns_the_dynamic_catalog_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.dependencies import get_worker_pool
    from api.routers.converter import preview
    from core import material_lut_synthesis
    from core.material_dynamic_solver import DynamicMaterialCandidateError
    from core.pipeline import vector_branch

    class InlinePool:
        async def submit_timed(self, worker, *args):
            return worker(*args), {}

    def unavailable_catalog(*_args, **_kwargs):
        raise DynamicMaterialCandidateError(
            "private storage path",
            layer_count=12,
            phase="dynamic_catalog_cache_lock",
        )

    monkeypatch.setattr(material_lut_synthesis, "MATERIALS_DIR", str(tmp_path))
    for name, reflectance in (("red", [0.6, 0.05, 0.05]), ("white", [0.95, 0.95, 0.95])):
        material = tmp_path / name
        material.mkdir()
        (material / "material.json").write_text(json.dumps({"material_name": name}), encoding="utf-8")
        (material / "stage_A_parameters.json").write_text(json.dumps({"parameters": {
            "channels": [{"E": reflectance, "k": [4.0, 4.0, 4.0]}],
            "substrates": [{"substrate_id": "white", "C0": [0.99, 0.98, 0.97]}],
        }}), encoding="utf-8")
    monkeypatch.setattr(vector_branch, "_build_vector_processor", unavailable_catalog)
    app = FastAPI()
    app.include_router(preview.router)
    app.dependency_overrides[get_worker_pool] = InlinePool
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">'
        '<rect width="20" height="20" fill="red"/></svg>'
    )
    with TestClient(app) as client:
        response = client.post(
            "/preview",
            data={
                "material_source": "material_archive",
                "selected_materials": ["red", "white"],
                "modeling_mode": "vector",
                "material_dynamic_layer_count_enabled": "true",
                "material_min_layer_count": "5",
                "material_max_layer_count": "12",
                "material_layer_height_mm": "0.08",
            },
            files={"image": ("source.svg", svg, "image/svg+xml")},
        )

    assert response.status_code == 503, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "dynamic_material_solver_unavailable"
    assert detail["stage"] == "dynamic_catalog_cache_lock"
    assert detail["layer_count"] == 12
    assert "private storage path" not in response.text


def test_preview_response_dynamic_fields_are_optional_for_old_clients() -> None:
    from api.schemas.responses import PreviewResponse

    recipes = PreviewResponse.model_fields["material_dynamic_recipes"]
    benefit = PreviewResponse.model_fields["material_layer_benefit_curve"]

    assert recipes.default is None
    assert benefit.default is None
    assert recipes.is_required() is False
    assert benefit.is_required() is False


def _valid_dynamic_recipe_payload() -> dict:
    return {
        "target_srgb": [10, 20, 30],
        "matched_srgb": [11, 22, 33],
        "actual_layer_count": 5,
        "padding_layer_count": 2,
        "actual_recipe_top_to_bottom": [0, 1, 2, 3, 0],
        "print_recipe_top_to_bottom": [0, 1, 2, 3, 0, 4, 4],
        "selected_cam16_ucs_distance": 0.2,
        "best_range_cam16_ucs_distance": 0.1,
        "fixed_max_cam16_ucs_distance": 0.3,
        "cam16_ucs_distance_sacrifice": 0.1,
        "layer_cap_options": [
            {
                "max_effective_layer_count": cap,
                "actual_layer_count": 5,
                "matched_srgb": [11, 22, 33],
                "actual_recipe_top_to_bottom": [0, 1, 2, 3, 0],
                "print_recipe_top_to_bottom": [0, 1, 2, 3, 0, 4, 4],
                "cam16_ucs_distance": 0.2,
            }
            for cap in (5, 6, 7)
        ],
    }


def test_dynamic_response_models_validate_nested_public_contract() -> None:
    from pydantic import ValidationError

    from api.schemas.dynamic_material import DynamicMaterialResultResponse

    payload = _valid_dynamic_recipe_payload()
    result = DynamicMaterialResultResponse.model_validate(
        {
            "material_dynamic_recipes": [payload],
                "material_layer_benefit_curve": [
                    {
                        "max_effective_layer_count": cap,
                        "weighted_mean_cam16_ucs_distance": 0.2,
                        "marginal_cam16_ucs_distance_reduction": 0.0,
                    }
                    for cap in (5, 6, 7)
                ],
        }
    )
    assert result.material_dynamic_recipes is not None
    assert result.material_dynamic_recipes[0].target_srgb == (10, 20, 30)

    invalid_rgb = dict(payload)
    invalid_rgb["target_srgb"] = [10, 20, 999]
    with pytest.raises(ValidationError):
        DynamicMaterialResultResponse.model_validate(
            {"material_dynamic_recipes": [invalid_rgb]}
        )

    invalid_length = dict(payload)
    invalid_length["actual_recipe_top_to_bottom"] = [0, 1]
    with pytest.raises(ValidationError):
        DynamicMaterialResultResponse.model_validate(
            {"material_dynamic_recipes": [invalid_length]}
        )


def test_edit_responses_share_typed_dynamic_result_fields() -> None:
    from api.schemas.converter import RegionReplaceResponse
    from api.schemas.responses import (
        ColorReplaceResponse,
        RecipeOverrideApplyResponse,
        ResetReplacementsResponse,
    )

    for model_type in (
        ColorReplaceResponse,
        RegionReplaceResponse,
        RecipeOverrideApplyResponse,
        ResetReplacementsResponse,
    ):
        assert "material_dynamic_recipes" in model_type.model_fields
        assert "material_layer_benefit_curve" in model_type.model_fields


def test_request_schema_defaults_and_dynamic_hue_validation() -> None:
    from pydantic import ValidationError

    from api.schemas.converter import ConvertGenerateRequest, ConvertPreviewRequest

    for model_type in (ConvertPreviewRequest, ConvertGenerateRequest):
        fields = model_type.model_fields
        assert fields["material_dynamic_layer_count_enabled"].default is False
        assert fields["material_min_layer_count"].default == 5
        assert fields["material_max_layer_count"].default == 10
        assert fields["material_cam16_ucs_tolerance"].default == pytest.approx(0.5)

        with pytest.raises(ValidationError):
            model_type.model_validate(
                {
                    "material_dynamic_layer_count_enabled": True,
                    "hue_weight": 0.5,
                }
            )


def test_generate_request_inherits_dynamic_settings_from_preview_session() -> None:
    from api.routers.converter.common import (
        _resolve_session_dynamic_material_settings,
    )
    from api.schemas.converter import ConvertGenerateRequest

    request = ConvertGenerateRequest.model_validate({"lut_name": "test-lut"})
    session_data = {
        "material_dynamic_layer_count_enabled": True,
        "material_min_layer_count": 6,
        "material_max_layer_count": 9,
        "material_cam16_ucs_tolerance": 0.4,
    }

    resolved = _resolve_session_dynamic_material_settings(
        session_data=session_data,
        request=request,
        material_source="material_archive",
    )

    assert resolved == (True, 6, 9, pytest.approx(0.4))


def test_generate_request_rejects_explicit_dynamic_preview_mismatch() -> None:
    from api.routers.converter.common import (
        _resolve_session_dynamic_material_settings,
    )
    from api.schemas.converter import ConvertGenerateRequest

    request = ConvertGenerateRequest.model_validate(
        {
            "lut_name": "test-lut",
            "material_dynamic_layer_count_enabled": False,
        }
    )
    session_data = {
        "material_dynamic_layer_count_enabled": True,
        "material_min_layer_count": 5,
        "material_max_layer_count": 10,
        "material_cam16_ucs_tolerance": 0.5,
    }

    with pytest.raises(HTTPException) as exc_info:
        _resolve_session_dynamic_material_settings(
            session_data=session_data,
            request=request,
            material_source="material_archive",
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["code"] == "dynamic_material_preview_mismatch"
    assert exc_info.value.detail["fields"] == [
        "material_dynamic_layer_count_enabled"
    ]


def test_generate_request_rejects_dynamic_backing_mismatch_with_field_name() -> None:
    """A cached dynamic matrix cannot be reused with another backing slot."""

    from api.routers.converter.common import (
        _resolve_session_dynamic_material_settings,
    )
    from api.schemas.converter import ConvertGenerateRequest

    request = ConvertGenerateRequest.model_validate(
        {
            "lut_name": "test-lut",
            "material_backing_material_index": 1,
        }
    )
    session_data = {
        "selected_materials": ["base", "red"],
        "material_backing_material_index": 0,
        "material_dynamic_layer_count_enabled": True,
        "material_min_layer_count": 5,
        "material_max_layer_count": 7,
        "material_cam16_ucs_tolerance": 0.5,
    }

    with pytest.raises(HTTPException) as exc_info:
        _resolve_session_dynamic_material_settings(
            session_data=session_data,
            request=request,
            material_source="material_archive",
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["code"] == "dynamic_material_preview_mismatch"
    assert exc_info.value.detail["fields"] == [
        "material_backing_material_index"
    ]


def test_dynamic_material_selection_rejects_duplicate_cache_identities() -> None:
    from api.routers.converter.common import _validate_unique_dynamic_material_selection

    _validate_unique_dynamic_material_selection(["brand/base", "brand/red"])

    with pytest.raises(HTTPException) as exc_info:
        _validate_unique_dynamic_material_selection(
            ["Brand/Base", " brand/base "]
        )

    assert exc_info.value.status_code == 422
    assert "duplicate" in str(exc_info.value.detail).lower()


def test_generate_request_allows_dynamic_native_svg_derived_flow() -> None:
    from api.routers.converter.common import (
        _resolve_session_dynamic_material_settings,
    )
    from api.schemas.converter import ConvertGenerateRequest

    request = ConvertGenerateRequest.model_validate({"lut_name": "test-lut"})

    assert _resolve_session_dynamic_material_settings(
        session_data={"material_dynamic_layer_count_enabled": True},
        request=request,
        material_source="material_archive",
        native_svg_vector=True,
    ) == (True, 5, 10, 0.5)


@pytest.mark.parametrize(("override", "expected"), [(0, 6), (8, 8)])
def test_dynamic_relief_depth_ignores_legacy_fixed_layer_count(override, expected) -> None:
    from api.routers.converter.common import (
        _resolve_material_archive_optical_layer_count,
    )

    resolved = _resolve_material_archive_optical_layer_count(
        session_data={
            "material_dynamic_layer_count_enabled": True,
            "material_min_layer_count": 5,
            "material_max_layer_count": 6,
            "material_layer_count": 10,
        },
        material_layer_count=10,
        recipe_overrides=[{"recipe": [0] * override}],
    )

    assert resolved == expected


@pytest.mark.parametrize(
    ("phase", "expected_status", "expected_code"),
    [
        ("exact_search", 409, "dynamic_material_no_candidate"),
        ("fixed_max_baseline", 409, "dynamic_material_no_candidate"),
        ("runtime_load", 503, "dynamic_material_solver_unavailable"),
        ("full_stack_simulation", 503, "dynamic_material_solver_unavailable"),
    ],
)
def test_dynamic_candidate_error_maps_to_structured_http_detail(
    phase: str,
    expected_status: int,
    expected_code: str,
) -> None:
    from api.errors import to_http_exception
    from core.material_dynamic_solver import DynamicMaterialCandidateError

    error = DynamicMaterialCandidateError(
        "local details must not leak",
        target_srgb=(12, 34, 56),
        layer_count=6,
        phase=phase,
    )

    mapped = to_http_exception(error, "preview")

    assert mapped.status_code == expected_status
    assert mapped.detail == {
        "code": expected_code,
        "recoverable": True,
        "message": (
            "No exact dynamic material candidate is available for this target."
            if expected_status == 409
            else "The exact dynamic material solver is temporarily unavailable."
        ),
        "target_srgb": [12, 34, 56],
        "layer_count": 6,
        "stage": phase,
    }


def test_dynamic_solver_error_maps_to_structured_503() -> None:
    from api.errors import to_http_exception
    from core.material_dynamic_solver import DynamicMaterialSolverError

    mapped = to_http_exception(
        DynamicMaterialSolverError("engine internals"),
        "preview",
    )

    assert mapped.status_code == 503
    assert mapped.detail["code"] == "dynamic_material_solver_unavailable"
    assert "engine internals" not in mapped.detail["message"]


def test_core_wrapper_reraises_original_typed_dynamic_failure() -> None:
    from core import converter
    from core.material_dynamic_solver import DynamicMaterialCandidateError

    failure = DynamicMaterialCandidateError(
        "no candidate",
        target_srgb=(12, 34, 56),
        layer_count=6,
        phase="exact_search",
    )
    ctx = {
        "error": "generic pipeline status",
        "material_dynamic_layer_error": {"exception": failure},
    }

    reraise = getattr(converter, "_raise_dynamic_material_pipeline_error")
    with pytest.raises(DynamicMaterialCandidateError) as exc_info:
        reraise(ctx)
    assert exc_info.value is failure


def test_preview_worker_forwards_dynamic_settings_to_core(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.workers.converter_workers import worker_generate_preview
    from core import converter

    captured: dict[str, object] = {}

    def fake_generate_preview_cached(**kwargs: object):
        captured.update(kwargs)
        return np.zeros((2, 2, 3), dtype=np.uint8), {}, "ok"

    monkeypatch.setattr(
        converter,
        "generate_preview_cached",
        fake_generate_preview_cached,
    )

    result = worker_generate_preview(
        "input.png",
        "__material_archive__",
        60.0,
        "4-Color (RYBW)",
        "high-fidelity",
        None,
        None,
        48,
        True,
        material_source="material_archive",
        selected_materials=["base", "red"],
        material_backing_material_index=1,
        material_dynamic_layer_count_enabled=True,
        material_min_layer_count=6,
        material_max_layer_count=9,
        material_cam16_ucs_tolerance=0.4,
    )
    try:
        assert captured["material_backing_material_index"] == 1
        assert captured["material_dynamic_layer_count_enabled"] is True
        assert captured["material_min_layer_count"] == 6
        assert captured["material_max_layer_count"] == 9
        assert captured["material_cam16_ucs_tolerance"] == pytest.approx(0.4)
    finally:
        for key in (
            "preview_png_path",
            "raw_preview_png_path",
            "cache_data_path",
            "vector_parse_clip_cache_path",
            "gradient_region_id_map_path",
        ):
            path = result.get(key)
            if isinstance(path, str) and os.path.exists(path):
                os.unlink(path)


def test_batch_worker_forwards_dynamic_settings_to_core(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.workers.converter_workers import worker_batch_convert_item
    from core import converter

    captured: dict[str, object] = {}

    def fake_convert_image_to_3d(**kwargs: object):
        captured.update(kwargs)
        return None, None, None, "expected test stop", None

    monkeypatch.setattr(converter, "convert_image_to_3d", fake_convert_image_to_3d)

    result = worker_batch_convert_item(
        "input.png",
        "__material_archive__",
        60.0,
        0.8,
        "Double-sided",
        "4-Color (RYBW)",
        "high-fidelity",
        None,
        None,
        48,
        True,
        "batch-contract-",
        material_source="material_archive",
        selected_materials=["base", "red"],
        material_backing_material_index=1,
        material_dynamic_layer_count_enabled=True,
        material_min_layer_count=6,
        material_max_layer_count=9,
        material_cam16_ucs_tolerance=0.4,
    )

    assert result["threemf_path"] is None
    assert captured["material_backing_material_index"] == 1
    assert captured["material_dynamic_layer_count_enabled"] is True
    assert captured["material_min_layer_count"] == 6
    assert captured["material_max_layer_count"] == 9
    assert captured["material_cam16_ucs_tolerance"] == pytest.approx(0.4)


def test_tolerance_dual_read_preserves_explicit_zero_omission_and_rejects_conflict() -> None:
    """JSON and Form tolerance paths distinguish omission, zero, and 409 conflict."""
    from api.dynamic_material_compatibility import resolve_material_cam16_ucs_tolerance
    from api.routers.converter.common import _resolve_session_dynamic_material_settings
    from api.schemas.converter import ConvertGenerateRequest, ConvertPreviewRequest

    for model_type in (ConvertPreviewRequest, ConvertGenerateRequest):
        omitted = model_type.model_validate({"lut_name": "test-lut"})
        assert "material_cam16_ucs_tolerance" not in omitted.model_fields_set

        legacy_zero = model_type.model_validate(
            {"lut_name": "test-lut", "material_delta_e00_tolerance": 0.0}
        )
        assert legacy_zero.material_cam16_ucs_tolerance == 0.0
        assert "material_cam16_ucs_tolerance" in legacy_zero.model_fields_set

        equal_dup = model_type.model_validate(
            {
                "lut_name": "test-lut",
                "material_delta_e00_tolerance": 0,
                "material_cam16_ucs_tolerance": 0.0,
            }
        )
        assert equal_dup.material_cam16_ucs_tolerance == 0.0

        with pytest.raises(HTTPException) as exc_info:
            model_type.model_validate(
                {
                    "lut_name": "test-lut",
                    "material_delta_e00_tolerance": 0.4,
                    "material_cam16_ucs_tolerance": 0.8,
                }
            )
        assert exc_info.value.status_code == 409

    # Legacy session dict passed directly to generate resolver inherits zero cleanly.
    omitted_gen = ConvertGenerateRequest.model_validate({"lut_name": "test-lut"})
    assert _resolve_session_dynamic_material_settings(
        session_data={
            "material_dynamic_layer_count_enabled": True,
            "material_min_layer_count": 5,
            "material_max_layer_count": 7,
            "material_delta_e00_tolerance": 0.0,
        },
        request=omitted_gen,
        material_source="material_archive",
    ) == (True, 5, 7, 0.0)

    # Form helper preserves omission -> default 0.5 vs explicit 0.0 and 409 conflict.
    assert resolve_material_cam16_ucs_tolerance(None, None) == pytest.approx(0.5)
    assert resolve_material_cam16_ucs_tolerance(0.0, None) == 0.0
    assert resolve_material_cam16_ucs_tolerance(None, 0.0) == 0.0
    assert resolve_material_cam16_ucs_tolerance(0.0, 0) == 0.0
    with pytest.raises(HTTPException) as form_exc:
        resolve_material_cam16_ucs_tolerance(0.0, 0.5)
    assert form_exc.value.status_code == 409


def test_dynamic_material_aliases_normalize_and_reject_nested_conflict() -> None:
    """Strict response schemas accept legacy keys and reject disagreeing duplicates."""
    from api.dynamic_material_compatibility import normalize_dynamic_material_request
    from api.schemas.dynamic_material import DynamicMaterialResultResponse

    legacy_recipe = {
        "target_srgb": [10, 20, 30],
        "matched_srgb": [11, 22, 33],
        "actual_layer_count": 5,
        "padding_layer_count": 2,
        "actual_recipe_top_to_bottom": [0, 1, 2, 3, 0],
        "print_recipe_top_to_bottom": [0, 1, 2, 3, 0, 4, 4],
        "selected_delta_e00": 0.2,
        "best_range_delta_e00": 0.1,
        "fixed_max_delta_e00": 0.3,
        "delta_e00_sacrifice": 0.1,
        "layer_cap_options": [
            {
                "max_effective_layer_count": cap,
                "actual_layer_count": 5,
                "matched_srgb": [11, 22, 33],
                "actual_recipe_top_to_bottom": [0, 1, 2, 3, 0],
                "print_recipe_top_to_bottom": [0, 1, 2, 3, 0, 4, 4],
                "delta_e00": 0.2,
            }
            for cap in (5, 6, 7)
        ],
    }
    parsed = DynamicMaterialResultResponse.model_validate(
        {
            "material_dynamic_recipes": [legacy_recipe],
            "material_layer_benefit_curve": [
                {
                    "max_effective_layer_count": cap,
                    "weighted_mean_delta_e00": 0.2,
                    "marginal_delta_e00_reduction": 0.0,
                }
                for cap in (5, 6, 7)
            ],
        }
    )
    assert parsed.material_dynamic_recipes[0].selected_cam16_ucs_distance == 0.2
    assert parsed.material_dynamic_recipes[0].layer_cap_options[0].cam16_ucs_distance == 0.2
    assert "delta_e00" not in parsed.model_dump_json()

    conflicting = dict(legacy_recipe)
    conflicting["selected_cam16_ucs_distance"] = 0.9
    with pytest.raises(HTTPException) as exc_info:
        normalize_dynamic_material_request({"recipes": [conflicting]})
    assert exc_info.value.status_code == 409


def test_require_session_cold_read_migrates_legacy_tolerance_and_cache() -> None:
    """Cold reads rewrite legacy tolerance and dynamic cache info and reject conflicts."""
    from api.preview_cache_artifacts import ARTIFACT_SCHEMA
    from api.routers.converter.common import _require_session
    from api.session_store import SessionStore

    store = SessionStore()
    session_id = store.create()
    store.put(session_id, "material_delta_e00_tolerance", 0.0)
    store.put(
        session_id,
        "preview_cache",
        {
            "schema": ARTIFACT_SCHEMA,
            "manifest_revision": 1,
            "fields": {},
            "metadata": {
                "material_dynamic_layer_info": {
                    "delta_e00_tolerance": 0.0,
                    "colors": [],
                },
                "original_material_dynamic_layer_info": {"selected_delta_e00": 0.3},
                "material_solver_info": {"dynamic_delta_e00_tolerance": 0.0},
                "original_material_solver_info": {"dynamic_delta_e00_tolerance": 0.1},
            },
        },
    )
    store.put(
        session_id,
        "nested_historical_log",
        {"material_delta_e00_tolerance": 0.3, "material_cam16_ucs_tolerance": 0.9},
    )

    data = _require_session(store, session_id)
    assert data["material_cam16_ucs_tolerance"] == 0.0
    assert "material_delta_e00_tolerance" not in data
    assert (
        data["preview_cache"]["metadata"]["material_dynamic_layer_info"][
            "cam16_ucs_tolerance"
        ]
        == 0.0
    )
    assert (
        "delta_e00_tolerance"
        not in data["preview_cache"]["metadata"]["material_dynamic_layer_info"]
    )
    metadata = data["preview_cache"]["metadata"]
    assert metadata["original_material_dynamic_layer_info"] == {"selected_cam16_ucs_distance": 0.3}
    assert metadata["material_solver_info"] == {"dynamic_cam16_ucs_tolerance": 0.0}
    assert metadata["original_material_solver_info"] == {"dynamic_cam16_ucs_tolerance": 0.1}
    # Shallow top-level normalization leaves unrelated nested dicts untouched.
    assert data["nested_historical_log"]["material_delta_e00_tolerance"] == 0.3
    stored = store.get(session_id)
    assert stored is not None
    assert stored["material_cam16_ucs_tolerance"] == 0.0
    assert "material_delta_e00_tolerance" not in stored

    conflict_session = store.create()
    store.put(conflict_session, "material_delta_e00_tolerance", 0.2)
    store.put(conflict_session, "material_cam16_ucs_tolerance", 0.8)
    with pytest.raises(HTTPException) as exc_info:
        _require_session(store, conflict_session)
    assert exc_info.value.status_code == 409


def test_cold_read_cannot_overwrite_concurrent_editor_publication(monkeypatch: pytest.MonkeyPatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from api.replacement_history import replacement_history_lock
    from api.routers.converter.common import _require_session
    from api.session_store import SessionStore

    store = SessionStore()
    sid = store.create()
    store.put(sid, "preview_cache", {
        "revision": 1,
        "material_dynamic_layer_info": {"selected_delta_e00": 0.1},
    })
    first_read = Event()
    published = Event()
    get = store.get

    def delayed_get(session_id: str) -> dict:
        # A detached first read also models a database-backed session.
        snapshot = dict(get(session_id))
        if not first_read.is_set():
            first_read.set()
            assert published.wait(5)
        return snapshot

    monkeypatch.setattr(store, "get", delayed_get)
    pixels = np.array([2], dtype=np.uint8)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reader = pool.submit(_require_session, store, sid)
        try:
            assert first_read.wait(5)
            with replacement_history_lock(sid):
                current = _require_session(store, sid)
                store.put(sid, "preview_cache", {
                    **current["preview_cache"], "revision": 2, "matched_rgb": pixels,
                })
                store.put(sid, "editor_content_revision", 2)
                store.put(sid, "replacement_undo_stack", [{"label": "edit"}])
        finally:
            published.set()
        for state in (reader.result(timeout=5), get(sid)):
            assert state["preview_cache"]["revision"] == state["editor_content_revision"] == 2
            assert state["preview_cache"]["matched_rgb"] is pixels
            assert state["replacement_undo_stack"] == [{"label": "edit"}]


def test_cold_read_retries_when_cache_revision_changes_outside_editor_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.routers.converter.common import _require_session
    from api.session_store import SessionStore

    store = SessionStore()
    sid = store.create()
    store.put(sid, "preview_cache", {
        "preview_cache_revision": "old",
        "material_dynamic_layer_info": {"selected_delta_e00": 0.1},
    })
    compare_and_set = store.compare_and_set

    def publish_first(*args: object, **kwargs: object) -> bool:
        store.put(sid, "preview_cache", {
            "preview_cache_revision": "new",
            "material_dynamic_layer_info": {"selected_cam16_ucs_distance": 0.9},
        })
        return compare_and_set(*args, **kwargs)

    monkeypatch.setattr(store, "compare_and_set", publish_first)
    session = _require_session(store, sid)
    assert session["preview_cache"]["preview_cache_revision"] == "new"
    assert session["preview_cache"]["material_dynamic_layer_info"] == {
        "selected_cam16_ucs_distance": 0.9,
    }


def test_undo_migrates_legacy_snapshot_and_rejects_conflict_before_popping() -> None:
    from api.replacement_history import restore_from_history
    from api.session_store import SessionStore

    store = SessionStore()
    sid = store.create()
    info = {"dynamic_delta_e00_tolerance": 0.0, "dynamic_cam16_ucs_tolerance": 0.2}
    checkpoint = {"preview_cache_arrays": {"material_solver_info": info}}
    store.put(sid, "replacement_undo_stack", [checkpoint])
    data = store.get(sid)
    with pytest.raises(HTTPException) as exc:
        restore_from_history(sid, store, data, action="undo")
    assert exc.value.status_code == 409
    assert data["replacement_undo_stack"] == [checkpoint]
    assert "preview_cache" not in data
    del info["dynamic_cam16_ucs_tolerance"]
    restore_from_history(sid, store, data, action="undo")
    assert data["preview_cache"]["material_solver_info"] == {"dynamic_cam16_ucs_tolerance": 0.0}


def test_editor_status_projects_legacy_dynamic_receipts_and_rejects_conflicts() -> None:
    from api.routers.converter.replace import get_editor_commit_status
    from api.session_store import SessionStore

    store = SessionStore()
    sid = store.create()
    recipe = {"selected_delta_e00": 0.3, "layer_cap_options": [{"delta_e00": 0.2}]}
    point = {"weighted_mean_delta_e00": 0.23, "marginal_delta_e00_reduction": 0.0}
    result = {"material_dynamic_recipes": [recipe], "material_layer_benefit_curve": [point]}
    store.put(sid, "editor_commit_receipts", {"op": {"status": "committed", "result": result}})
    projected = get_editor_commit_status(sid, "op", store).result
    assert projected.material_dynamic_recipes == [{
        "selected_cam16_ucs_distance": 0.3,
        "layer_cap_options": [{"cam16_ucs_distance": 0.2}],
    }]
    assert projected.material_layer_benefit_curve == [{
        "weighted_mean_cam16_ucs_distance": 0.23, "marginal_cam16_ucs_distance_reduction": 0.0,
    }]
    for item, key in ((recipe, "selected_cam16_ucs_distance"), (point, "weighted_mean_cam16_ucs_distance")):
        item[key] = 0.99
        with pytest.raises(HTTPException) as exc:
            get_editor_commit_status(sid, "op", store)
        assert exc.value.status_code == 409
        del item[key]
