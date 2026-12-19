"""Converter generate reuse of preview work: native vector preview GLBs and
cached analysis for standard and large-format exports, including the checks
that force a new preview when cached semantics no longer match.
"""

from __future__ import annotations

import os
import pickle
from pathlib import Path
from unittest.mock import AsyncMock, patch

import numpy as np
from PIL import Image
import pytest

from api.preview_cache_artifacts import externalize_preview_cache
from api.routers.converter.generate import LARGE_FORMAT_CACHED_ANALYSIS_INVALID_DETAIL
from api.routers.converter.generate import _resolve_large_format_shared_params
from api.schemas.converter import (
    ConvertGenerateRequest,
    LargeFormatConvertGenerateRequest,
    ModelingMode,
)
from api.workers.converter_workers import LargeFormatCachedAnalysisError
from tests.structured_error_assertions import assert_internal_error, expired_preview_message

from helpers_converter_generate import (
    _create_raster_large_format_session,
    _create_svg_session,
    _large_format_payload,
    _large_format_success_response,
    _mock_pool,
    _test_registry,
    _test_store,
    client,
)

# pytest fixtures: imported so they are registered in this module.
from helpers_converter_generate import (  # noqa: F401
    _app_dependency_overrides,
    _inspect_submitted_files,
    _keep_generate_pool_timing_opt_in,
    _resolved_native_material_selection,
)


class TestNativeVectorPreviewGlbReuse:
    """Native planar SVG generation reuses only the current session preview."""

    @staticmethod
    def _seed_ready_vector_preview(
        tmp_path,
        *,
        preview_owner: str | None = None,
        preview_ttl_seconds: int | None = None,
    ) -> tuple[str, str, str, str, str]:
        _test_store.clear_all()
        _test_registry.clear_all()

        image_path = tmp_path / "input.svg"
        lut_path = tmp_path / "source.npy"
        out_path = tmp_path / "out.3mf"
        preview_glb_path = tmp_path / "segmented-preview.glb"
        image_path.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4">'
            '<rect width="4" height="4" fill="#ff0000"/></svg>',
            encoding="utf-8",
        )
        lut_path.write_bytes(b"lut")
        out_path.write_bytes(b"3mf")
        preview_glb_path.write_bytes(b"segmented-glb")

        sid = _test_store.create()
        owner = preview_owner or sid
        preview_glb_id = _test_registry.register_path(
            owner,
            str(preview_glb_path),
            ttl_seconds=preview_ttl_seconds,
        )
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "color_mode": "4-Color (RYBW)",
                "modeling_mode": "vector",
                "color_layers": 5,
                "layer_height_mm": 0.08,
                "quantize_colors": 48,
                "enable_cleanup": True,
                "hue_weight": 0.0,
                "chroma_gate": 15.0,
                "use_lut_constrained": False,
                "auto_dynamic_range": False,
                "model_enable": False,
                "model_only": False,
                "model_threshold": None,
                "model_margin": None,
                "svg_pixels_per_mm": 10.0,
                "material_source": "lut",
                "high_precision_3d_preview": False,
                "glb_url": f"/api/files/{preview_glb_id}",
                "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
                "mask_solid": np.ones((4, 4), dtype=bool),
                "material_matrix": np.zeros((4, 4, 5), dtype=np.uint8),
            },
            root_dir=tmp_path,
        )
        _test_store.put(sid, "preview_cache", cache_ref)
        _test_store.put(sid, "image_path", str(image_path))
        _test_store.put(sid, "source_basename", "input")
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "color_mode", "4-Color (RYBW)")
        _test_store.put(sid, "modeling_mode", "vector")
        _test_store.put(sid, "color_layers", 5)
        _test_store.put(sid, "layer_height_mm", 0.08)
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())
        _test_store.put(sid, "material_source", "lut")
        return (
            sid,
            str(out_path),
            str(preview_glb_path),
            preview_glb_id,
            str(image_path),
        )

    @staticmethod
    def _payload(sid: str, **overrides: object) -> dict[str, object]:
        return {
            "session_id": sid,
            "params": {
                "lut_name": "test_lut",
                "target_width_mm": 40.0,
                "color_mode": "4-Color (RYBW)",
                "modeling_mode": "vector",
                "color_layers": 5,
                "layer_height_mm": 0.08,
                "quantize_colors": 48,
                "enable_cleanup": True,
                "svg_pixels_per_mm": 10.0,
                "high_precision_3d_preview": False,
                **overrides,
            },
        }

    def test_native_vector_generate_reuses_ready_preview_glb_without_reregistering(
        self,
        tmp_path,
    ) -> None:
        sid, out_path, preview_path, preview_id, _image_path = (
            self._seed_ready_vector_preview(tmp_path)
        )
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": out_path,
                "glb_path": preview_path,
                "status_msg": "OK",
            }
        )

        response = client.post(
            "/api/convert/generate",
            json=self._payload(sid),
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["reuse_preview_analysis"] is False
        assert Path(submitted_params["preview_glb_path"]).read_bytes() == Path(preview_path).read_bytes()
        assert response.json()["preview_3d_url"] == f"/api/files/{preview_id}"
        assert set(_test_registry.get_session_entries(sid)) == {preview_id}
        assert os.path.exists(preview_path)

        download_url = response.json()["download_url"]
        close_response = client.post(
            "/api/session/close",
            json={"session_id": sid},
        )

        assert close_response.status_code == 200
        assert client.get(f"/api/files/{preview_id}").status_code == 404
        download_response = client.get(download_url)
        assert download_response.status_code == 200
        assert download_response.content == b"3mf"

    def test_native_vector_generate_does_not_return_preview_superseded_in_flight(
        self,
        tmp_path,
    ) -> None:
        sid, out_path, preview_path, _preview_id, _image_path = (
            self._seed_ready_vector_preview(tmp_path)
        )

        async def finish_after_preview_is_invalidated(*_args, **_kwargs):
            session_data = _test_store.get(sid)
            assert session_data is not None
            cache_ref = dict(session_data["preview_cache"])
            metadata = dict(cache_ref["metadata"])
            metadata["glb_url"] = None
            metadata["glb_job_token"] = "replacement-job"
            cache_ref["metadata"] = metadata
            _test_store.put(sid, "preview_cache", cache_ref)
            return {
                "threemf_path": out_path,
                "glb_path": preview_path,
                "status_msg": "OK",
            }

        _mock_pool.submit = AsyncMock(side_effect=finish_after_preview_is_invalidated)

        response = client.post(
            "/api/convert/generate",
            json=self._payload(sid),
        )

        assert response.status_code == 200, response.text
        assert response.json()["preview_3d_url"] is None
        assert os.path.exists(preview_path)

    def test_native_vector_missing_3mf_preserves_reused_preview_glb(
        self,
        tmp_path,
    ) -> None:
        sid, _out_path, preview_path, preview_id, _image_path = (
            self._seed_ready_vector_preview(tmp_path)
        )
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": None,
                "glb_path": preview_path,
                "status_msg": "worker returned no 3MF",
            }
        )

        response = client.post(
            "/api/convert/generate",
            json=self._payload(sid),
        )

        assert response.status_code == 500
        assert_internal_error(response.json()["detail"], "export")
        assert os.path.exists(preview_path)
        assert set(_test_registry.get_session_entries(sid)) == {preview_id}

    @pytest.mark.parametrize(
        "request_overrides",
        [
            {
                "enable_relief": True,
                "height_mode": "color",
                "color_height_map": {"#ff0000": 2.0},
                "structure_mode": "Single-sided",
            },
            {"enable_coating": True, "coating_height_mm": 0.08},
            {"add_loop": True},
            {
                "enable_fridge_magnet": True,
                "fridge_magnets": [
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
                    }
                ],
            },
            {"enable_outline": True, "outline_width": 2.0},
        ],
        ids=[
            "relief",
            "coating",
            "keychain-loop",
            "fridge-magnet",
            "outline",
        ],
    )
    def test_native_vector_generate_reuses_preview_glb_for_live_settings(
        self,
        tmp_path,
        request_overrides: dict[str, object],
    ) -> None:
        sid, out_path, preview_path, preview_id, _image_path = (
            self._seed_ready_vector_preview(tmp_path)
        )
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": out_path,
                "glb_path": preview_path,
                "status_msg": "OK",
            }
        )

        response = client.post(
            "/api/convert/generate",
            json=self._payload(sid, **request_overrides),
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert Path(submitted_params["preview_glb_path"]).read_bytes() == Path(preview_path).read_bytes()
        assert response.json()["preview_3d_url"] == f"/api/files/{preview_id}"
        assert set(_test_registry.get_session_entries(sid)) == {preview_id}

    def test_generated_cloisonne_preview_survives_source_close(self, tmp_path):
        sid, out_path, quick_path, preview_id, _ = self._seed_ready_vector_preview(tmp_path)
        generated = tmp_path / "generated.glb"
        generated.write_bytes(b"new wire preview")
        _mock_pool.submit = AsyncMock(return_value={
            "threemf_path": out_path, "glb_path": str(generated), "status_msg": "OK",
        })
        response = client.post("/api/convert/generate", json=self._payload(sid, enable_cloisonne=True))
        assert response.status_code == 200
        assert _mock_pool.submit.call_args.args[3]["preview_glb_path"] is None
        url = response.json()["preview_3d_url"]
        assert url != f"/api/files/{preview_id}"
        assert client.post("/api/session/close", json={"session_id": sid}).status_code == 200
        assert client.get(url).content == generated.read_bytes()
        assert client.get(response.json()["download_url"]).status_code == 200

    def test_native_vector_generate_rejects_parameter_mismatch_for_preview_glb(
        self,
        tmp_path,
    ) -> None:
        sid, out_path, _preview_path, _preview_id, _image_path = (
            self._seed_ready_vector_preview(tmp_path)
        )
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": out_path,
                "glb_path": None,
                "status_msg": "OK",
            }
        )

        response = client.post(
            "/api/convert/generate",
            json=self._payload(sid, target_width_mm=41.0),
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["preview_glb_path"] is None
        assert response.json()["preview_3d_url"] is None

    @pytest.mark.parametrize(
        "request_overrides",
        [
            {
                "replacement_regions": [
                    {
                        "quantized_hex": "#ff0000",
                        "matched_hex": "#ff0000",
                        "replacement_hex": "#00ff00",
                    }
                ]
            },
            {
                "recipe_overrides": [
                    {
                        "region_id": "region-1",
                        "recipe": [0, 0, 0, 0, 0],
                        "layer_order": "Top2Bottom",
                    }
                ]
            },
            {"free_color_set": ["#00ff00"]},
        ],
        ids=["replacement-regions", "recipe-overrides", "free-color-set"],
    )
    def test_native_vector_generate_rejects_preview_glb_for_new_edit_state(
        self,
        tmp_path,
        request_overrides: dict[str, object],
    ) -> None:
        sid, out_path, _preview_path, _preview_id, _image_path = (
            self._seed_ready_vector_preview(tmp_path)
        )
        if "recipe_overrides" in request_overrides:
            _test_store.put(
                sid,
                "selected_region_masks",
                {"region-1": np.ones((4, 4), dtype=bool)},
            )
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": out_path,
                "glb_path": None,
                "status_msg": "OK",
            }
        )

        response = client.post(
            "/api/convert/generate",
            json=self._payload(sid, **request_overrides),
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["preview_glb_path"] is None
        assert response.json()["preview_3d_url"] is None

    def test_native_vector_generate_reuses_preview_glb_for_matching_edit_state(
        self,
        tmp_path,
    ) -> None:
        sid, out_path, preview_path, preview_id, _image_path = (
            self._seed_ready_vector_preview(tmp_path)
        )
        replacement_regions = [
            {
                "quantized_hex": "#ff0000",
                "matched_hex": "#ff0000",
                "replacement_hex": "#00ff00",
            }
        ]
        recipe_overrides = [
            {
                "region_id": "region-1",
                "recipe": [0, 0, 0, 0, 0],
                "layer_order": "Top2Bottom",
            }
        ]
        _test_store.put(sid, "replacement_regions", replacement_regions)
        _test_store.put(sid, "recipe_overrides", recipe_overrides)
        _test_store.put(sid, "free_color_set", {"00ff00"})
        _test_store.put(
            sid,
            "selected_region_masks",
            {"region-1": np.ones((4, 4), dtype=bool)},
        )
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": out_path,
                "glb_path": preview_path,
                "status_msg": "OK",
            }
        )

        response = client.post(
            "/api/convert/generate",
            json=self._payload(
                sid,
                replacement_regions=replacement_regions,
                recipe_overrides=recipe_overrides,
                free_color_set=["#00FF00"],
            ),
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert Path(submitted_params["preview_glb_path"]).read_bytes() == Path(preview_path).read_bytes()
        assert response.json()["preview_3d_url"] == f"/api/files/{preview_id}"

    def test_native_vector_generate_reuses_preview_glb_for_equivalent_legacy_replacement_record(
        self,
        tmp_path,
    ) -> None:
        sid, out_path, preview_path, preview_id, _image_path = (
            self._seed_ready_vector_preview(tmp_path)
        )
        _test_store.put(
            sid,
            "replacement_regions",
            [
                {
                    "selected_color": "#aabbcc",
                    "replacement_color": "#00ff00",
                }
            ],
        )
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": out_path,
                "glb_path": preview_path,
                "status_msg": "OK",
            }
        )

        response = client.post(
            "/api/convert/generate",
            json=self._payload(
                sid,
                replacement_regions=[
                    {
                        "quantized_hex": "#112233",
                        "matched_hex": "#AABBCC",
                        "replacement_hex": "#00FF00",
                    }
                ],
            ),
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert Path(submitted_params["preview_glb_path"]).read_bytes() == Path(preview_path).read_bytes()
        assert response.json()["preview_3d_url"] == f"/api/files/{preview_id}"

    def test_native_vector_generate_rejects_expired_preview_glb(
        self,
        tmp_path,
    ) -> None:
        sid, out_path, preview_path, _preview_id, _image_path = (
            self._seed_ready_vector_preview(
                tmp_path,
                preview_ttl_seconds=0,
            )
        )
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": out_path,
                "glb_path": None,
                "status_msg": "OK",
            }
        )

        response = client.post(
            "/api/convert/generate",
            json=self._payload(sid),
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["preview_glb_path"] is None
        assert response.json()["preview_3d_url"] is None
        assert not os.path.exists(preview_path)

    def test_native_vector_generate_rejects_foreign_session_preview_glb(
        self,
        tmp_path,
    ) -> None:
        foreign_sid = _test_store.create()
        sid, out_path, _preview_path, _preview_id, _image_path = (
            self._seed_ready_vector_preview(
                tmp_path,
                preview_owner=foreign_sid,
            )
        )
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": out_path,
                "glb_path": None,
                "status_msg": "OK",
            }
        )

        response = client.post(
            "/api/convert/generate",
            json=self._payload(sid),
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["preview_glb_path"] is None
        assert response.json()["preview_3d_url"] is None

    def test_native_vector_generate_rejects_model_surface_preview_glb(
        self,
        tmp_path,
    ) -> None:
        sid, out_path, _preview_path, _preview_id, _image_path = (
            self._seed_ready_vector_preview(tmp_path)
        )
        surface_path = tmp_path / "surface.stl"
        surface_path.write_bytes(b"surface")
        _test_store.put(sid, "surface_overlay_enabled", True)
        _test_store.put(sid, "surface_model_path", str(surface_path))
        _test_store.put(sid, "surface_footprint", {"width_mm": 40.0})
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": out_path,
                "glb_path": None,
                "status_msg": "OK",
            }
        )

        response = client.post(
            "/api/convert/generate",
            json=self._payload(sid),
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["converter_params"]["preview_glb_path"] is None
        assert response.json()["preview_3d_url"] is None

    def test_vector_mode_raster_source_does_not_enter_native_svg_reuse(
        self,
        tmp_path,
    ) -> None:
        sid, out_path, _preview_path, _preview_id, image_path = (
            self._seed_ready_vector_preview(tmp_path)
        )
        raster_path = Path(image_path).with_suffix(".png")
        raster_path.write_bytes(b"raster-source")
        _test_store.put(sid, "image_path", str(raster_path))
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": out_path,
                "glb_path": None,
                "status_msg": "OK",
            }
        )

        response = client.post(
            "/api/convert/generate",
            json=self._payload(sid),
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["preview_glb_path"] is None
        assert response.json()["preview_3d_url"] is None


class TestStandardCachedAnalysisRouting:
    """Explicit standard-generation cache reuse must fail closed."""

    _INVALID_DETAIL = (
        "Cached preview data is unavailable or invalid. "
        "Re-run preview and try again."
    )

    @staticmethod
    def _semantic_cache_metadata(
        request: ConvertGenerateRequest,
        *,
        material_source: str,
    ) -> dict[str, object]:
        """Return analysis metadata matching one standard generate request."""

        return {
            "target_width_mm": request.target_width_mm,
            "color_mode": request.color_mode.value,
            "modeling_mode": request.modeling_mode.value,
            "color_layers": request.color_layers,
            "layer_height_mm": request.layer_height_mm,
            "quantize_colors": request.quantize_colors,
            "enable_cleanup": request.enable_cleanup,
            "hue_weight": request.hue_weight,
            "chroma_gate": request.chroma_gate,
            "use_lut_constrained": request.use_lut_constrained,
            "auto_dynamic_range": request.auto_dynamic_range,
            "model_enable": request.model_enable,
            "model_only": request.model_only,
            "model_threshold": request.model_threshold,
            "model_margin": request.model_margin,
            "svg_pixels_per_mm": request.svg_pixels_per_mm,
            "material_source": material_source,
        }

    def _create_session(
        self,
        tmp_path,
        *,
        modeling_mode: ModelingMode,
        material_source: str = "lut",
        color_layers: int | None = 5,
        layer_height_mm: float | None = 0.08,
        matched_rgb: object | None = None,
        mask_solid: object | None = None,
        material_matrix: object | None = None,
        quantized_image: object | None = None,
        cache_overrides: dict[str, object] | None = None,
    ) -> tuple[str, dict[str, object]]:
        """Create one route-isolated standard cached-generation session."""

        image_path = tmp_path / (
            "source.svg" if modeling_mode == ModelingMode.VECTOR else "source.png"
        )
        if modeling_mode == ModelingMode.VECTOR:
            image_path.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40">'
                '<rect width="40" height="40" fill="#fff"/></svg>',
                encoding="utf-8",
            )
        else:
            Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)

        lut_path = tmp_path / "source.npy"
        lut_path.write_bytes(b"lut")
        out_path = tmp_path / "out.3mf"
        out_path.write_bytes(b"3mf")

        request = ConvertGenerateRequest(
            lut_name=(
                "__material_archive__"
                if material_source == "material_archive"
                else "test_lut"
            ),
            modeling_mode=modeling_mode,
            target_width_mm=40.0,
            color_layers=color_layers,
            layer_height_mm=layer_height_mm,
            use_cached_matched_rgb=True,
        )
        cache = {
            "target_w": 4,
            "target_h": 4,
            **self._semantic_cache_metadata(
                request,
                material_source=material_source,
            ),
            "matched_rgb": (
                np.zeros((4, 4, 3), dtype=np.uint8)
                if matched_rgb is None
                else matched_rgb
            ),
            "mask_solid": (
                np.ones((4, 4), dtype=bool)
                if mask_solid is None
                else mask_solid
            ),
            "material_matrix": (
                np.zeros((4, 4, 5), dtype=np.int16)
                if material_matrix is None
                else material_matrix
            ),
            "quantized_image": (
                np.zeros((4, 4, 3), dtype=np.uint8)
                if quantized_image is None
                else quantized_image
            ),
            **(cache_overrides or {}),
        }

        sid = _test_store.create()
        _test_store.put(sid, "preview_cache", cache)
        _test_store.put(sid, "image_path", str(image_path))
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "material_source", material_source)
        _test_store.put(sid, "color_layers", color_layers)
        _test_store.put(sid, "layer_height_mm", layer_height_mm)
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())
        if material_source == "material_archive":
            _test_store.put(sid, "selected_materials", [])

        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": str(out_path),
                "glb_path": None,
                "status_msg": "OK",
            }
        )
        return sid, {
            "session_id": sid,
            "params": request.model_dump(mode="json"),
        }

    def test_generate_explicit_cache_accepts_matching_omitted_layer_defaults(
        self,
        tmp_path,
    ) -> None:
        """Fresh preview/generate requests may both omit optional layer values."""

        from core.preview_analysis_cache import REQUIRED_PREVIEW_ANALYSIS_REUSE

        sid, payload = self._create_session(
            tmp_path,
            modeling_mode=ModelingMode.VECTOR,
            color_layers=None,
            layer_height_mm=None,
        )
        try:
            response = client.post("/api/convert/generate", json=payload)

            assert response.status_code == 200, response.text
            submitted_params = _mock_pool.submit.call_args.args[3]
            assert (
                submitted_params["reuse_preview_analysis"]
                == REQUIRED_PREVIEW_ANALYSIS_REUSE
            )
        finally:
            _test_store.close(sid)

    def test_generate_explicit_cache_inherits_preview_layer_settings(
        self,
        tmp_path,
    ) -> None:
        """An omitted generate value inherits the explicit preview setting."""

        from core.preview_analysis_cache import REQUIRED_PREVIEW_ANALYSIS_REUSE

        sid, payload = self._create_session(
            tmp_path,
            modeling_mode=ModelingMode.VECTOR,
            color_layers=6,
            layer_height_mm=0.12,
        )
        payload["params"]["color_layers"] = None
        payload["params"]["layer_height_mm"] = None
        try:
            response = client.post("/api/convert/generate", json=payload)

            assert response.status_code == 200, response.text
            submitted_params = _mock_pool.submit.call_args.args[3]
            assert (
                submitted_params["reuse_preview_analysis"]
                == REQUIRED_PREVIEW_ANALYSIS_REUSE
            )
            assert submitted_params["color_layers"] == 6
            assert submitted_params["layer_height_mm"] == pytest.approx(0.12)
        finally:
            _test_store.close(sid)

    @pytest.mark.parametrize(
        ("dynamic_enabled", "matching_edits", "use_cached_rgb", "expect_replay"),
        [
            (True, False, True, False),
            (False, False, True, True),
            (False, True, True, False),
            (False, True, False, False),
        ],
        ids=("dynamic-final-cache", "new-fixed-edit", "fixed-final-cache", "fixed-forwarded-cache"),
    )
    def test_generate_replays_only_edits_not_already_confirmed_in_cache(
        self,
        tmp_path,
        dynamic_enabled: bool,
        matching_edits: bool,
        use_cached_rgb: bool,
        expect_replay: bool,
    ) -> None:
        """Final RGB/recipe pairs must not be changed by replaying saved edits."""

        from core.preview_analysis_cache import REQUIRED_PREVIEW_ANALYSIS_REUSE

        max_layer_count = 6
        sid, payload = self._create_session(
            tmp_path,
            modeling_mode=ModelingMode.HIGH_FIDELITY,
            material_source="material_archive",
            color_layers=max_layer_count,
            material_matrix=np.zeros(
                (4, 4, max_layer_count),
                dtype=np.int32,
            ),
        )
        dynamic_settings = {
            "material_dynamic_layer_count_enabled": dynamic_enabled,
            "material_min_layer_count": 5,
            "material_max_layer_count": max_layer_count,
            "material_delta_e00_tolerance": 0.5,
        }
        for key, value in dynamic_settings.items():
            _test_store.put(sid, key, value)
        _test_store.put(sid, "selected_materials", ["mat-a", "mat-b"])
        _test_store.put(
            sid,
            "replacement_regions",
            [
                {
                    "selected_color": "#445566" if matching_edits else "#112233",
                    "replacement_color": "#778899",
                }
            ],
        )
        payload["params"].update(dynamic_settings)
        requested_replacements = [
            {
                "quantized_hex": "#112233",
                "matched_hex": "#445566",
                "replacement_hex": "#778899",
            }
        ]
        payload["params"]["replacement_regions"] = requested_replacements
        payload["params"]["use_cached_matched_rgb"] = use_cached_rgb

        try:
            response = client.post("/api/convert/generate", json=payload)

            assert response.status_code == 200, response.text
            submitted_params = _mock_pool.submit.call_args.args[3]
            if use_cached_rgb:
                assert submitted_params["reuse_preview_analysis"] == REQUIRED_PREVIEW_ANALYSIS_REUSE
            assert submitted_params["replacement_regions"] == (
                requested_replacements if expect_replay else None
            )
            assert submitted_params["matched_rgb_path"] is not None
            assert submitted_params["mask_solid_path"] is not None
            assert submitted_params["material_matrix_path"] is not None
            assert (
                submitted_params["quantized_image_path"] is not None
            ) is dynamic_enabled
        finally:
            _test_store.close(sid)

    @pytest.mark.parametrize(
        "quantized_image",
        [
            None,
            np.zeros((4, 4, 3), dtype=np.int16),
            np.zeros((3, 4, 3), dtype=np.uint8),
        ],
        ids=("missing", "wrong-dtype", "wrong-grid"),
    )
    def test_generate_dynamic_cached_analysis_requires_quantized_image(
        self,
        tmp_path,
        quantized_image: np.ndarray | None,
    ) -> None:
        """Dynamic P03 reuse rejects an incomplete or invalid four-asset cache."""

        max_layer_count = 6
        sid, payload = self._create_session(
            tmp_path,
            modeling_mode=ModelingMode.HIGH_FIDELITY,
            material_source="material_archive",
            color_layers=max_layer_count,
            material_matrix=np.zeros(
                (4, 4, max_layer_count),
                dtype=np.int32,
            ),
            cache_overrides={"quantized_image": quantized_image},
        )
        dynamic_settings = {
            "material_dynamic_layer_count_enabled": True,
            "material_min_layer_count": 5,
            "material_max_layer_count": max_layer_count,
            "material_delta_e00_tolerance": 0.5,
        }
        for key, value in dynamic_settings.items():
            _test_store.put(sid, key, value)
        _test_store.put(sid, "selected_materials", ["mat-a", "mat-b"])
        payload["params"].update(dynamic_settings)

        try:
            response = client.post("/api/convert/generate", json=payload)

            assert response.status_code == 409, response.text
            assert expired_preview_message(response.json()["detail"]) == self._INVALID_DETAIL
            _mock_pool.submit.assert_not_called()
        finally:
            _test_store.close(sid)

    @pytest.mark.parametrize(
        ("modeling_mode", "material_source", "invalid_arrays"),
        [
            (
                ModelingMode.HIGH_FIDELITY,
                "lut",
                {"matched_rgb": np.zeros((4, 4), dtype=np.uint8)},
            ),
            (
                ModelingMode.VECTOR,
                "lut",
                {"mask_solid": np.ones((4, 4), dtype=np.uint8)},
            ),
            (
                ModelingMode.HIGH_FIDELITY,
                "material_archive",
                {"material_matrix": np.zeros((4, 4, 5), dtype=np.float32)},
            ),
        ],
    )
    def test_generate_explicit_cache_rejects_malformed_trio_before_worker(
        self,
        tmp_path,
        modeling_mode: ModelingMode,
        material_source: str,
        invalid_arrays: dict[str, np.ndarray],
    ) -> None:
        """Raster, vector, and archive paths must reject malformed arrays."""

        sid, payload = self._create_session(
            tmp_path,
            modeling_mode=modeling_mode,
            material_source=material_source,
            **invalid_arrays,
        )
        try:
            response = client.post("/api/convert/generate", json=payload)

            assert response.status_code == 409, response.text
            assert expired_preview_message(response.json()["detail"]) == self._INVALID_DETAIL
            _mock_pool.submit.assert_not_called()
        finally:
            _test_store.close(sid)

    def test_generate_explicit_cache_rejects_semantic_mismatch_before_worker(
        self,
        tmp_path,
    ) -> None:
        """Explicit reuse must not forward arrays created with stale params."""

        sid, payload = self._create_session(
            tmp_path,
            modeling_mode=ModelingMode.HIGH_FIDELITY,
            cache_overrides={"enable_cleanup": False},
        )
        try:
            response = client.post("/api/convert/generate", json=payload)

            assert response.status_code == 409, response.text
            assert expired_preview_message(response.json()["detail"]) == self._INVALID_DETAIL
            _mock_pool.submit.assert_not_called()
        finally:
            _test_store.close(sid)

    @pytest.mark.parametrize(
        "modeling_mode",
        [ModelingMode.VECTOR, ModelingMode.HIGH_FIDELITY],
    )
    def test_generate_dimension_change_replays_edits_on_fresh_analysis(
        self,
        tmp_path,
        modeling_mode: ModelingMode,
    ) -> None:
        """A size change forwards edit deltas but never reuses the old grid."""

        pristine_rgb = np.zeros((4, 4, 3), dtype=np.uint8)
        edited_rgb = pristine_rgb.copy()
        edited_rgb[:2, :2] = [220, 30, 40]
        pristine_material = np.zeros((4, 4, 5), dtype=np.int16)
        edited_material = pristine_material.copy()
        edited_material[:2, :2] = 1
        sid, payload = self._create_session(
            tmp_path,
            modeling_mode=modeling_mode,
            matched_rgb=edited_rgb,
            material_matrix=edited_material,
            cache_overrides={
                "original_matched_rgb": pristine_rgb,
                "original_material_matrix": pristine_material,
            },
        )
        payload["params"]["target_width_mm"] = 80.0
        try:
            response = client.post("/api/convert/generate", json=payload)

            assert response.status_code == 200, response.text
            submitted = _mock_pool.submit.call_args.args[3]
            assert submitted["reuse_preview_analysis"] is False
            assert submitted["edit_projection"] == {
                "mode": "delta",
                "source_shape": [4, 4],
            }
            assert submitted["original_matched_rgb_path"] is not None
            assert submitted["original_material_matrix_path"] is not None
            np.testing.assert_array_equal(
                np.load(submitted["original_matched_rgb_path"]),
                pristine_rgb,
            )
            np.testing.assert_array_equal(
                np.load(submitted["original_material_matrix_path"]),
                pristine_material,
            )
            assert submitted["preview_glb_path"] is None
        finally:
            _test_store.close(sid)

    def test_generate_dimension_change_rejects_missing_pristine_edit_artifacts(
        self,
        tmp_path,
    ) -> None:
        """A stale cache cannot masquerade as an edit delta after resizing."""

        sid, payload = self._create_session(
            tmp_path,
            modeling_mode=ModelingMode.VECTOR,
        )
        payload["params"]["target_width_mm"] = 80.0
        try:
            response = client.post("/api/convert/generate", json=payload)

            assert response.status_code == 409, response.text
            assert expired_preview_message(response.json()["detail"]) == self._INVALID_DETAIL
            _mock_pool.submit.assert_not_called()
        finally:
            _test_store.close(sid)

    def test_generate_dimension_change_without_edits_needs_no_replay_artifacts(
        self,
        tmp_path,
    ) -> None:
        """A plain size change runs fresh analysis without old-grid artifacts."""

        sid, payload = self._create_session(
            tmp_path,
            modeling_mode=ModelingMode.VECTOR,
        )
        payload["params"]["target_width_mm"] = 80.0
        payload["params"]["use_cached_matched_rgb"] = False
        try:
            response = client.post("/api/convert/generate", json=payload)

            assert response.status_code == 200, response.text
            submitted = _mock_pool.submit.call_args.args[3]
            assert submitted["reuse_preview_analysis"] is False
            assert submitted["edit_projection"] is None
            assert submitted["matched_rgb_path"] is None
            assert submitted["material_matrix_path"] is None
        finally:
            _test_store.close(sid)

    def test_generate_dimension_change_projects_recipe_only_edits(
        self,
        tmp_path,
    ) -> None:
        """A custom recipe footprint also activates fresh-size edit replay."""

        pristine_rgb = np.zeros((4, 4, 3), dtype=np.uint8)
        pristine_material = np.zeros((4, 4, 5), dtype=np.int16)
        sid, payload = self._create_session(
            tmp_path,
            modeling_mode=ModelingMode.VECTOR,
            cache_overrides={
                "original_matched_rgb": pristine_rgb.copy(),
                "original_material_matrix": pristine_material.copy(),
            },
        )
        payload["params"].update(
            {
                "target_width_mm": 80.0,
                "use_cached_matched_rgb": False,
                "recipe_overrides": [
                    {
                        "region_id": "region-A",
                        "recipe": [1, 1, 1, 1, 1],
                        "layer_order": "Top2Bottom",
                    }
                ],
            }
        )
        try:
            with patch(
                "api.routers.converter.generate._prepare_recipe_override_worker_inputs",
                return_value=(None, str(tmp_path / "masks.pkl")),
            ):
                response = client.post("/api/convert/generate", json=payload)

            assert response.status_code == 200, response.text
            submitted = _mock_pool.submit.call_args.args[3]
            assert submitted["edit_projection"] == {
                "mode": "recipe_masks",
                "source_shape": [4, 4],
            }
            assert submitted["reuse_preview_analysis"] is False
            assert submitted["original_matched_rgb_path"] is None
            assert submitted["original_material_matrix_path"] is None
            assert submitted["recipe_override_masks_path"].endswith("masks.pkl")
        finally:
            _test_store.close(sid)

    @pytest.mark.parametrize("large_format", [False, True])
    @pytest.mark.parametrize("preview_changes", [
        {"svg_hole_compensation_enabled": False},
        {"svg_hole_max_area_mm2": 0.1},
        {"target_width_mm": 60.0},
        {},
    ])
    def test_recipe_region_masks_require_matching_compensated_geometry(
        self, tmp_path, large_format, preview_changes,
    ) -> None:
        sid, payload = self._create_session(tmp_path, modeling_mode=ModelingMode.VECTOR)
        settings = {
            "svg_hole_compensation_enabled": True,
            "svg_hole_max_area_mm2": 0.5, "svg_hole_max_width_mm": 0.1,
        }
        cache = _test_store.get(sid)["preview_cache"]
        cache.update({**settings, **preview_changes})
        mask = np.zeros((4, 4), dtype=bool)
        mask[1:3, 1:3] = True
        _test_store.put(sid, "selected_region_masks", {"region-A": mask})
        payload["params"].update({
            **settings, "use_cached_matched_rgb": False,
            "recipe_overrides": [{
                "region_id": "region-A", "recipe": [1] * 5,
                "layer_order": "Top2Bottom",
            }],
        })
        if large_format:
            payload = {
                "session_id": sid,
                "params": {
                    "target_height_mm": 40.0,
                    "tile_width_mm": 20.0, "tile_height_mm": 20.0,
                    "params": payload["params"],
                },
            }
        route = "/api/convert/generate-large-format" if large_format else "/api/convert/generate"
        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_svg_native",
                return_value=_large_format_success_response("native"),
            ) as native_tiles:
                response = client.post(route, json=payload)
                if preview_changes:
                    assert response.status_code == 409, response.text
                    _mock_pool.submit.assert_not_called()
                    native_tiles.assert_not_called()
                else:
                    assert response.status_code == 200, response.text
                    params = native_tiles.call_args.kwargs if large_format else _mock_pool.submit.call_args.args[3]
                    assert params["material_matrix_path"] is not None
                    with open(params["recipe_override_masks_path"], "rb") as stream:
                        saved = pickle.load(stream)
                    np.testing.assert_array_equal(saved["region-A"], mask)
        finally:
            _test_store.close(sid)

    @pytest.mark.parametrize("compensation_enabled, artwork_width", [
        (False, 40.0), (True, 40.0), (True, 60.0),
    ])
    def test_model_surface_uses_artwork_width_for_edit_grid_identity(
        self,
        tmp_path,
        compensation_enabled,
        artwork_width,
    ) -> None:
        """The outer model size must not invalidate unchanged surface artwork."""

        sid, payload = self._create_session(
            tmp_path,
            modeling_mode=ModelingMode.VECTOR,
        )
        settings = {
            "svg_hole_compensation_enabled": compensation_enabled,
            "svg_hole_max_area_mm2": 0.5,
            "svg_hole_max_width_mm": 0.1,
        }
        payload["params"].update(settings)
        _test_store.get(sid)["preview_cache"].update(settings)
        model_path = tmp_path / "surface-model.stl"
        model_path.write_bytes(b"solid surface\nendsolid surface\n")
        _test_store.put(sid, "surface_overlay_enabled", True)
        _test_store.put(sid, "surface_model_path", str(model_path))
        _test_store.put(sid, "surface_target_width_mm", artwork_width)
        _test_store.put(
            sid,
            "surface_footprint",
            {
                "frame": {
                    "origin": [0.0, 0.0, 0.0],
                    "normal": [0.0, 0.0, 1.0],
                    "u_axis": [1.0, 0.0, 0.0],
                    "v_axis": [0.0, 1.0, 0.0],
                },
                "outer": [[0.0, 0.0], [40.0, 0.0], [40.0, 40.0]],
                "holes": [],
                "bounds_width_mm": 40.0,
                "bounds_height_mm": 40.0,
            },
        )
        payload["params"]["target_width_mm"] = 80.0
        try:
            response = client.post("/api/convert/generate", json=payload)

            if compensation_enabled and artwork_width != 40.0:
                assert response.status_code == 409, response.text
                _mock_pool.submit.assert_not_called()
                return
            assert response.status_code == 200, response.text
            submitted = _mock_pool.submit.call_args.args[3]
            converter_params = submitted["converter_params"]
            assert converter_params["target_width_mm"] == pytest.approx(40.0)
            assert converter_params["edit_projection"] is None
            assert converter_params["original_matched_rgb_path"] is None
            assert converter_params["original_material_matrix_path"] is None
        finally:
            _test_store.close(sid)

    def test_generate_explicit_cache_rejects_deleted_artifact_before_worker(
        self,
        tmp_path,
    ) -> None:
        """An artifact removed after preview must require a fresh preview."""

        sid, payload = self._create_session(
            tmp_path,
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        cache = _test_store.get(sid)["preview_cache"]
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            cache,
            root_dir=tmp_path / "cache",
        )
        _test_store.put(sid, "preview_cache", cache_ref)
        os.unlink(cache_ref["fields"]["mask_solid"]["path"])
        try:
            response = client.post("/api/convert/generate", json=payload)

            assert response.status_code == 409, response.text
            assert expired_preview_message(response.json()["detail"]) == self._INVALID_DETAIL
            _mock_pool.submit.assert_not_called()
        finally:
            _test_store.close(sid)

    def test_generate_required_cache_worker_error_returns_safe_409(
        self,
        tmp_path,
    ) -> None:
        """A post-validation worker failure must request a new preview."""

        from core.errors import CachedPreviewAnalysisError

        sid, payload = self._create_session(
            tmp_path,
            modeling_mode=ModelingMode.VECTOR,
        )
        private_path = "/Users/min/private/deleted-preview-cache.npy"
        _mock_pool.submit = AsyncMock(
            side_effect=CachedPreviewAnalysisError(
                f"cannot read {private_path}"
            )
        )
        try:
            response = client.post("/api/convert/generate", json=payload)

            assert response.status_code == 409, response.text
            assert expired_preview_message(response.json()["detail"]) == self._INVALID_DETAIL
            assert private_path not in response.text
        finally:
            _test_store.close(sid)


class TestLargeFormatCachedAnalysisRouting:
    """Verify large-format routes preserve validated spatial preview edits."""

    @staticmethod
    def _analysis_arrays() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        matched_rgb = np.arange(8 * 12 * 3, dtype=np.uint8).reshape(8, 12, 3)
        mask_solid = (np.arange(8 * 12).reshape(8, 12) % 3) != 0
        material_matrix = np.arange(8 * 12 * 5, dtype=np.int16).reshape(8, 12, 5)
        return matched_rgb, mask_solid, material_matrix

    @staticmethod
    def _semantic_cache_metadata(
        *,
        modeling_mode: ModelingMode,
        target_width_mm: float = 120.0,
        material_source: str = "lut",
    ) -> dict[str, object]:
        """Return the canonical preview-analysis parameters for one request."""

        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=modeling_mode,
            target_width_mm=target_width_mm,
        )
        return {
            "target_width_mm": target_width_mm,
            "color_mode": request.color_mode.value,
            "modeling_mode": request.modeling_mode.value,
            "color_layers": 5,
            "layer_height_mm": 0.08,
            "quantize_colors": request.quantize_colors,
            "enable_cleanup": request.enable_cleanup,
            "hue_weight": request.hue_weight,
            "chroma_gate": request.chroma_gate,
            "use_lut_constrained": request.use_lut_constrained,
            "auto_dynamic_range": request.auto_dynamic_range,
            "model_enable": request.model_enable,
            "model_only": request.model_only,
            "model_threshold": request.model_threshold,
            "model_margin": request.model_margin,
            "svg_pixels_per_mm": request.svg_pixels_per_mm,
            "material_source": material_source,
        }

    @staticmethod
    def _put_legacy_cache(
        sid: str,
        *,
        matched_rgb: object,
        mask_solid: object,
        material_matrix: object,
        target_w: object = 12,
        target_h: object = 8,
        modeling_mode: ModelingMode = ModelingMode.VECTOR,
    ) -> None:
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": target_w,
                "target_h": target_h,
                **TestLargeFormatCachedAnalysisRouting._semantic_cache_metadata(
                    modeling_mode=modeling_mode,
                ),
                "matched_rgb": matched_rgb,
                "mask_solid": mask_solid,
                "material_matrix": material_matrix,
            },
        )

    def test_large_format_cached_native_svg_forwards_legacy_arrays(self) -> None:
        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )
        matched_rgb, mask_solid, material_matrix = self._analysis_arrays()
        self._put_legacy_cache(
            sid,
            matched_rgb=matched_rgb,
            mask_solid=mask_solid,
            material_matrix=material_matrix,
        )

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_svg_native",
                return_value=_large_format_success_response("native"),
            ) as native_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="vector",
                        use_cached_matched_rgb=True,
                    ),
                )

            assert response.status_code == 200, response.text
            kwargs = native_helper.call_args.kwargs
            for key in ("matched_rgb_path", "mask_solid_path", "material_matrix_path"):
                assert kwargs[key] is not None
                assert os.path.isfile(kwargs[key])
            assert np.array_equal(np.load(kwargs["matched_rgb_path"]), matched_rgb)
            assert np.array_equal(np.load(kwargs["mask_solid_path"]), mask_solid)
            assert np.array_equal(np.load(kwargs["material_matrix_path"]), material_matrix)
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_dynamic_native_svg_reuses_int32_matrix_without_quantized_asset(
        self,
    ) -> None:
        """Native SVG keeps its three vector cache assets; P03 quantized data is raster-only."""

        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )
        matched_rgb = np.zeros((8, 12, 3), dtype=np.uint8)
        mask_solid = np.ones((8, 12), dtype=bool)
        material_matrix = np.zeros((8, 12, 7), dtype=np.int32)
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 12,
                "target_h": 8,
                **self._semantic_cache_metadata(
                    modeling_mode=ModelingMode.VECTOR,
                    material_source="material_archive",
                ),
                "color_layers": 7,
                "matched_rgb": matched_rgb,
                "mask_solid": mask_solid,
                "material_matrix": material_matrix,
                "material_dynamic_layer_info": {
                    "enabled": True,
                    "max_layer_count": 7,
                },
            },
        )
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "selected_materials", ["brand/base", "brand/red"])
        _test_store.put(sid, "color_layers", 7)
        _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
        _test_store.put(sid, "material_min_layer_count", 5)
        _test_store.put(sid, "material_max_layer_count", 7)
        _test_store.put(sid, "material_delta_e00_tolerance", 0.5)

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_svg_native",
                return_value=_large_format_success_response("native-dynamic"),
            ) as native_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="vector",
                        use_cached_matched_rgb=True,
                        request_overrides={
                            "lut_name": "__material_archive__",
                            "color_layers": 7,
                            "material_dynamic_layer_count_enabled": True,
                            "material_min_layer_count": 5,
                            "material_max_layer_count": 7,
                            "material_delta_e00_tolerance": 0.5,
                        },
                    ),
                )

            assert response.status_code == 200, response.text
            kwargs = native_helper.call_args.kwargs
            assert kwargs["dynamic_material_settings"] == (True, 5, 7, 0.5)
            for field_name in (
                "matched_rgb_path",
                "mask_solid_path",
                "material_matrix_path",
            ):
                assert kwargs[field_name] is not None
            assert "quantized_image_path" not in kwargs
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_dynamic_native_svg_rejects_non_int32_matrix(self) -> None:
        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 12,
                "target_h": 8,
                **self._semantic_cache_metadata(
                    modeling_mode=ModelingMode.VECTOR,
                    material_source="material_archive",
                ),
                "color_layers": 7,
                "matched_rgb": np.zeros((8, 12, 3), dtype=np.uint8),
                "mask_solid": np.ones((8, 12), dtype=bool),
                "material_matrix": np.zeros((8, 12, 7), dtype=np.int16),
                "material_dynamic_layer_info": {"enabled": True},
            },
        )
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "selected_materials", ["brand/base", "brand/red"])
        _test_store.put(sid, "color_layers", 7)
        _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
        _test_store.put(sid, "material_min_layer_count", 5)
        _test_store.put(sid, "material_max_layer_count", 7)
        _test_store.put(sid, "material_delta_e00_tolerance", 0.5)

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_svg_native"
            ) as native_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="vector",
                        use_cached_matched_rgb=True,
                        request_overrides={
                            "lut_name": "__material_archive__",
                            "color_layers": 7,
                            "material_dynamic_layer_count_enabled": True,
                            "material_min_layer_count": 5,
                            "material_max_layer_count": 7,
                            "material_delta_e00_tolerance": 0.5,
                        },
                    ),
                )

            assert response.status_code == 409, response.text
            assert expired_preview_message(response.json()["detail"]) == LARGE_FORMAT_CACHED_ANALYSIS_INVALID_DETAIL
            native_helper.assert_not_called()
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_cached_native_worker_error_returns_sanitized_409(
        self,
    ) -> None:
        """A post-validation cache failure must not leak its private path."""

        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )
        matched_rgb, mask_solid, material_matrix = self._analysis_arrays()
        self._put_legacy_cache(
            sid,
            matched_rgb=matched_rgb,
            mask_solid=mask_solid,
            material_matrix=material_matrix,
        )
        private_path = "/Users/min/private/deleted-preview-cache.npy"
        _mock_pool.submit = AsyncMock(
            side_effect=LargeFormatCachedAnalysisError(
                f"cannot read {private_path}: file disappeared"
            )
        )

        try:
            response = client.post(
                "/api/convert/generate-large-format",
                json=_large_format_payload(
                    sid,
                    modeling_mode="vector",
                    use_cached_matched_rgb=True,
                ),
            )

            assert response.status_code == 409, response.text
            assert (
                expired_preview_message(response.json()["detail"])
                == LARGE_FORMAT_CACHED_ANALYSIS_INVALID_DETAIL
            )
            assert private_path not in response.text
            assert "file disappeared" not in response.text
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_cached_native_svg_forwards_artifact_paths_without_hydration(
        self,
        tmp_path,
    ) -> None:
        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )
        matched_rgb, mask_solid, material_matrix = self._analysis_arrays()
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            {
                "target_w": 12,
                "target_h": 8,
                **self._semantic_cache_metadata(modeling_mode=ModelingMode.VECTOR),
                "matched_rgb": matched_rgb,
                "mask_solid": mask_solid,
                "material_matrix": material_matrix,
            },
            root_dir=tmp_path,
        )
        _test_store.put(sid, "preview_cache", cache_ref)

        try:
            with (
                patch(
                    "api.routers.converter.generate.hydrate_preview_cache",
                    side_effect=AssertionError("large-format cache must not hydrate arrays"),
                ),
                patch(
                    "api.routers.converter.generate._generate_large_format_svg_native",
                    return_value=_large_format_success_response("native"),
                ) as native_helper,
            ):
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="vector",
                        use_cached_matched_rgb=True,
                    ),
                )

            assert response.status_code == 200, response.text
            kwargs = native_helper.call_args.kwargs
            assert Path(kwargs["matched_rgb_path"]).read_bytes() == Path(cache_ref["fields"]["matched_rgb"]["path"]).read_bytes()
            assert Path(kwargs["mask_solid_path"]).read_bytes() == Path(cache_ref["fields"]["mask_solid"]["path"]).read_bytes()
            assert Path(kwargs["material_matrix_path"]).read_bytes() == Path(cache_ref["fields"]["material_matrix"]["path"]).read_bytes()
            assert np.array_equal(np.load(kwargs["matched_rgb_path"]), matched_rgb)
            assert np.array_equal(np.load(kwargs["mask_solid_path"]), mask_solid)
            assert np.array_equal(np.load(kwargs["material_matrix_path"]), material_matrix)
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_cached_raster_forwards_validated_paths(self) -> None:
        sid, image_path, lut_path = _create_raster_large_format_session(_test_store)
        matched_rgb, mask_solid, material_matrix = self._analysis_arrays()
        self._put_legacy_cache(
            sid,
            matched_rgb=matched_rgb,
            mask_solid=mask_solid,
            material_matrix=material_matrix,
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        _test_store.put(sid, "recipe_overrides", [])
        _test_store.put(sid, "selected_region_masks", {})

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=_large_format_success_response("raster"),
            ) as raster_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="high-fidelity",
                        use_cached_matched_rgb=True,
                    ),
                )

            assert response.status_code == 200, response.text
            kwargs = raster_helper.call_args.kwargs
            assert np.array_equal(np.load(kwargs["matched_rgb_path"]), matched_rgb)
            assert np.array_equal(np.load(kwargs["mask_solid_path"]), mask_solid)
            assert np.array_equal(np.load(kwargs["material_matrix_path"]), material_matrix)
        finally:
            _test_store.close(sid)
            for path in (image_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_dynamic_cached_raster_forwards_quantized_image(
        self,
    ) -> None:
        """The dynamic large-format route passes the fourth P03 asset to tiling."""

        sid, image_path, lut_path = _create_raster_large_format_session(_test_store)
        matched_rgb = np.arange(8 * 12 * 3, dtype=np.uint8).reshape(8, 12, 3)
        mask_solid = np.ones((8, 12), dtype=bool)
        quantized_image = np.flip(matched_rgb, axis=2).copy()
        material_matrix = np.zeros((8, 12, 6), dtype=np.int32)
        cache = {
            "target_w": 12,
            "target_h": 8,
            **self._semantic_cache_metadata(
                modeling_mode=ModelingMode.HIGH_FIDELITY,
                material_source="material_archive",
            ),
            "color_layers": 6,
            "matched_rgb": matched_rgb,
            "mask_solid": mask_solid,
            "quantized_image": quantized_image,
            "material_matrix": material_matrix,
        }
        _test_store.put(sid, "preview_cache", cache)
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "selected_materials", ["mat-a", "mat-b"])
        _test_store.put(sid, "material_layer_count", 6)
        _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
        _test_store.put(sid, "material_min_layer_count", 5)
        _test_store.put(sid, "material_max_layer_count", 6)
        _test_store.put(sid, "material_delta_e00_tolerance", 0.5)
        _test_store.put(sid, "recipe_overrides", [])
        _test_store.put(sid, "selected_region_masks", {})

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=_large_format_success_response("raster"),
            ) as raster_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="high-fidelity",
                        use_cached_matched_rgb=True,
                        request_overrides={
                            "lut_name": "__material_archive__",
                            "color_layers": 6,
                            "material_dynamic_layer_count_enabled": True,
                            "material_min_layer_count": 5,
                            "material_max_layer_count": 6,
                            "material_delta_e00_tolerance": 0.5,
                        },
                    ),
                )

            assert response.status_code == 200, response.text
            quantized_path = raster_helper.call_args.kwargs[
                "quantized_image_path"
            ]
            assert quantized_path is not None
            assert np.array_equal(np.load(quantized_path), quantized_image)
        finally:
            _test_store.close(sid)
            for path in (image_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_dynamic_cached_raster_rejects_missing_quantized_image(
        self,
    ) -> None:
        """A stale dynamic cache must fail before the large-format helper runs."""

        sid, image_path, lut_path = _create_raster_large_format_session(_test_store)
        matched_rgb = np.zeros((8, 12, 3), dtype=np.uint8)
        mask_solid = np.ones((8, 12), dtype=bool)
        material_matrix = np.zeros((8, 12, 6), dtype=np.int32)
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 12,
                "target_h": 8,
                **self._semantic_cache_metadata(
                    modeling_mode=ModelingMode.HIGH_FIDELITY,
                    material_source="material_archive",
                ),
                "color_layers": 6,
                "matched_rgb": matched_rgb,
                "mask_solid": mask_solid,
                "material_matrix": material_matrix,
            },
        )
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "selected_materials", ["mat-a", "mat-b"])
        _test_store.put(sid, "material_layer_count", 6)
        _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
        _test_store.put(sid, "material_min_layer_count", 5)
        _test_store.put(sid, "material_max_layer_count", 6)
        _test_store.put(sid, "material_delta_e00_tolerance", 0.5)

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=_large_format_success_response("raster"),
            ) as raster_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="high-fidelity",
                        use_cached_matched_rgb=True,
                        request_overrides={
                            "lut_name": "__material_archive__",
                            "color_layers": 6,
                            "material_dynamic_layer_count_enabled": True,
                            "material_min_layer_count": 5,
                            "material_max_layer_count": 6,
                            "material_delta_e00_tolerance": 0.5,
                        },
                    ),
                )

            assert response.status_code == 409, response.text
            assert (
                expired_preview_message(response.json()["detail"])
                == LARGE_FORMAT_CACHED_ANALYSIS_INVALID_DETAIL
            )
            raster_helper.assert_not_called()
        finally:
            _test_store.close(sid)
            for path in (image_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_cached_request_inherits_preview_layer_settings(self) -> None:
        sid, image_path, lut_path = _create_raster_large_format_session(_test_store)
        matched_rgb, mask_solid, material_matrix = self._analysis_arrays()
        self._put_legacy_cache(
            sid,
            matched_rgb=matched_rgb,
            mask_solid=mask_solid,
            material_matrix=material_matrix,
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        session_data = _test_store.get(sid)
        cache = session_data["preview_cache"]
        cache["color_layers"] = 6
        cache["layer_height_mm"] = 0.12
        _test_store.put(sid, "preview_cache", cache)
        _test_store.put(sid, "color_layers", 6)
        _test_store.put(sid, "layer_height_mm", 0.12)
        _test_store.put(sid, "recipe_overrides", [])
        _test_store.put(sid, "selected_region_masks", {})

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=_large_format_success_response("raster"),
            ) as raster_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="high-fidelity",
                        use_cached_matched_rgb=True,
                    ),
                )

            assert response.status_code == 200, response.text
            effective_request = raster_helper.call_args.kwargs["request"]
            assert effective_request.color_layers == 6
            assert effective_request.layer_height_mm == pytest.approx(0.12)
        finally:
            _test_store.close(sid)
            for path in (image_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    @pytest.mark.parametrize(
        ("request_overrides", "target_width_mm"),
        [
            ({"target_width_mm": 121.0}, 120.0),
            ({"color_mode": "8-Color Max"}, 120.0),
            ({"modeling_mode": "pixel"}, 120.0),
            ({"color_layers": 8}, 120.0),
            ({"layer_height_mm": 0.12}, 120.0),
            ({"quantize_colors": 64}, 120.0),
            ({"enable_cleanup": False}, 120.0),
            ({"hue_weight": 0.5}, 120.0),
            ({"chroma_gate": 10.0}, 120.0),
            ({"use_lut_constrained": True}, 120.0),
            ({"auto_dynamic_range": True}, 120.0),
            ({"model_enable": True}, 120.0),
            ({"model_only": True}, 120.0),
            ({"model_threshold": 0.25}, 120.0),
            ({"model_margin": 0.05}, 120.0),
            ({"svg_pixels_per_mm": 8.0}, 120.0),
        ],
    )
    def test_large_format_cached_semantic_mismatch_requires_new_preview(
        self,
        request_overrides: dict[str, object],
        target_width_mm: float,
    ) -> None:
        """Every analysis-affecting request change must reject stale arrays."""

        sid, image_path, lut_path = _create_raster_large_format_session(_test_store)
        matched_rgb, mask_solid, material_matrix = self._analysis_arrays()
        self._put_legacy_cache(
            sid,
            matched_rgb=matched_rgb,
            mask_solid=mask_solid,
            material_matrix=material_matrix,
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        _mock_pool.submit = AsyncMock()

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=_large_format_success_response("raster"),
            ) as raster_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="high-fidelity",
                        use_cached_matched_rgb=True,
                        target_width_mm=target_width_mm,
                        request_overrides=request_overrides,
                    ),
                )

            assert response.status_code == 409, response.text
            assert expired_preview_message(response.json()["detail"]) == LARGE_FORMAT_CACHED_ANALYSIS_INVALID_DETAIL
            raster_helper.assert_not_called()
            _mock_pool.submit.assert_not_called()
        finally:
            _test_store.close(sid)
            for path in (image_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_cached_material_source_mismatch_requires_new_preview(
        self,
    ) -> None:
        sid, image_path, lut_path = _create_raster_large_format_session(_test_store)
        matched_rgb, mask_solid, material_matrix = self._analysis_arrays()
        self._put_legacy_cache(
            sid,
            matched_rgb=matched_rgb,
            mask_solid=mask_solid,
            material_matrix=material_matrix,
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        _test_store.put(sid, "material_source", "material_archive")
        _mock_pool.submit = AsyncMock()

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=_large_format_success_response("raster"),
            ) as raster_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="high-fidelity",
                        use_cached_matched_rgb=True,
                    ),
                )

            assert response.status_code == 409, response.text
            assert expired_preview_message(response.json()["detail"]) == LARGE_FORMAT_CACHED_ANALYSIS_INVALID_DETAIL
            raster_helper.assert_not_called()
            _mock_pool.submit.assert_not_called()
        finally:
            _test_store.close(sid)
            for path in (image_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_cached_old_metadata_requires_new_preview(self) -> None:
        """Old caches without semantic fields are unsafe for explicit reuse."""

        sid, image_path, lut_path = _create_raster_large_format_session(_test_store)
        matched_rgb, mask_solid, material_matrix = self._analysis_arrays()
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 12,
                "target_h": 8,
                "target_width_mm": 120.0,
                "matched_rgb": matched_rgb,
                "mask_solid": mask_solid,
                "material_matrix": material_matrix,
            },
        )

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=_large_format_success_response("raster"),
            ) as raster_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="high-fidelity",
                        use_cached_matched_rgb=True,
                    ),
                )

            assert response.status_code == 409, response.text
            assert expired_preview_message(response.json()["detail"]) == LARGE_FORMAT_CACHED_ANALYSIS_INVALID_DETAIL
            raster_helper.assert_not_called()
        finally:
            _test_store.close(sid)
            for path in (image_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_semantic_mismatch_is_ignored_when_cache_flag_false(
        self,
    ) -> None:
        """Ordinary generation must not validate or consume stale analysis."""

        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )
        matched_rgb, mask_solid, material_matrix = self._analysis_arrays()
        self._put_legacy_cache(
            sid,
            matched_rgb=matched_rgb,
            mask_solid=mask_solid,
            material_matrix=material_matrix,
            modeling_mode=ModelingMode.VECTOR,
        )

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=_large_format_success_response("raster"),
            ) as raster_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="vector",
                        use_cached_matched_rgb=False,
                        request_overrides={
                            "color_mode": "8-Color Max",
                            "modeling_mode": "pixel",
                            "color_layers": 8,
                        },
                    ),
                )

            assert response.status_code == 200, response.text
            kwargs = raster_helper.call_args.kwargs
            assert kwargs["matched_rgb_path"] is None
            assert kwargs["mask_solid_path"] is None
            assert kwargs["material_matrix_path"] is None
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    @pytest.mark.parametrize(
        ("cached_analysis_is_final", "expected_replacements"),
        [
            (True, None),
            (
                False,
                [
                    {
                        "quantized_hex": "#ff0000",
                        "matched_hex": "#ff0000",
                        "replacement_hex": "#0000ff",
                    }
                ],
            ),
        ],
    )
    def test_large_format_native_shared_params_apply_global_mapping_at_most_once(
        self,
        cached_analysis_is_final: bool,
        expected_replacements: list[dict[str, str]] | None,
    ) -> None:
        """A complete final cache must override native SVG global mappings."""

        replacement_regions = [
            {
                "quantized_hex": "#ff0000",
                "matched_hex": "#ff0000",
                "replacement_hex": "#0000ff",
            }
        ]
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.VECTOR,
            backing_infill_density_percent=25,
        )

        params = _resolve_large_format_shared_params(
            {
                "material_source": "lut",
                "replacement_regions": replacement_regions,
            },
            request,
            None,
            matched_rgb_path="matched.npy",
            mask_solid_path="mask.npy",
            material_matrix_path="material.npy",
            cached_analysis_is_final=cached_analysis_is_final,
        )

        assert params["replacement_regions"] == expected_replacements
        assert params["backing_infill_density_percent"] == 25

    @pytest.mark.parametrize(
        "malformed_case",
        [
            "missing",
            "unreadable",
            "matched_wrong_rank",
            "matched_wrong_dtype",
            "mask_wrong_rank",
            "mask_wrong_dtype",
            "material_wrong_rank",
            "material_wrong_dtype",
            "material_empty_channels",
            "spatial_mismatch",
            "metadata_mismatch",
            "target_w_non_numeric",
            "target_h_non_numeric",
            "missing_metadata",
            "corrupt_zip_artifact",
        ],
    )
    def test_large_format_cached_malformed_cache_returns_safe_409(
        self,
        malformed_case: str,
        tmp_path,
    ) -> None:
        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )
        matched_rgb, mask_solid, material_matrix = self._analysis_arrays()
        local_secret_path: str | None = None
        target_w = 12
        target_h = 8
        cache_already_stored = False

        if malformed_case == "missing":
            material_matrix = None
        elif malformed_case == "unreadable":
            cache_ref = externalize_preview_cache(
                sid,
                _test_store,
                {
                    "target_w": target_w,
                    "target_h": target_h,
                    "target_width_mm": 60.0,
                    "matched_rgb": matched_rgb,
                    "mask_solid": mask_solid,
                    "material_matrix": material_matrix,
                },
                root_dir=tmp_path,
            )
            unreadable_path = tmp_path / "private-cache-mask.npy"
            unreadable_path.write_bytes(b"not-a-numpy-array")
            cache_ref["fields"]["mask_solid"]["path"] = str(unreadable_path)
            local_secret_path = str(unreadable_path)
            _test_store.put(sid, "preview_cache", cache_ref)
            cache_already_stored = True
        elif malformed_case == "matched_wrong_rank":
            matched_rgb = matched_rgb[..., 0]
        elif malformed_case == "matched_wrong_dtype":
            matched_rgb = matched_rgb.astype(np.int16)
        elif malformed_case == "mask_wrong_rank":
            mask_solid = mask_solid[..., None]
        elif malformed_case == "mask_wrong_dtype":
            mask_solid = mask_solid.astype(np.uint8)
        elif malformed_case == "material_wrong_rank":
            material_matrix = material_matrix[..., 0]
        elif malformed_case == "material_wrong_dtype":
            material_matrix = material_matrix.astype(np.float32)
        elif malformed_case == "material_empty_channels":
            material_matrix = material_matrix[..., :0]
        elif malformed_case == "spatial_mismatch":
            material_matrix = material_matrix[:-1, :, :]
        elif malformed_case == "metadata_mismatch":
            target_h = 7
        elif malformed_case == "target_w_non_numeric":
            target_w = "bad"
        elif malformed_case == "target_h_non_numeric":
            target_h = "bad"
        elif malformed_case == "missing_metadata":
            _test_store.put(
                sid,
                "preview_cache",
                {
                    "target_width_mm": 60.0,
                    "matched_rgb": matched_rgb,
                    "mask_solid": mask_solid,
                    "material_matrix": material_matrix,
                },
            )
            cache_already_stored = True
        elif malformed_case == "corrupt_zip_artifact":
            cache_ref = externalize_preview_cache(
                sid,
                _test_store,
                {
                    "target_w": target_w,
                    "target_h": target_h,
                    "target_width_mm": 60.0,
                    "matched_rgb": matched_rgb,
                    "mask_solid": mask_solid,
                    "material_matrix": material_matrix,
                },
                root_dir=tmp_path,
            )
            corrupt_path = tmp_path / "private-corrupt-cache.npz"
            corrupt_path.write_bytes(b"PK\x03\x04truncated-private-archive")
            cache_ref["fields"]["material_matrix"]["path"] = str(corrupt_path)
            local_secret_path = str(corrupt_path)
            _test_store.put(sid, "preview_cache", cache_ref)
            cache_already_stored = True

        if not cache_already_stored:
            self._put_legacy_cache(
                sid,
                matched_rgb=matched_rgb,
                mask_solid=mask_solid,
                material_matrix=material_matrix,
                target_w=target_w,
                target_h=target_h,
            )

        target_height_mm = 70.0 if malformed_case == "metadata_mismatch" else 80.0
        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_svg_native",
                return_value=_large_format_success_response("native"),
            ) as native_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="vector",
                        use_cached_matched_rgb=True,
                        target_height_mm=target_height_mm,
                    ),
                )

            assert response.status_code == 409, response.text
            detail = response.json()["detail"]
            assert expired_preview_message(detail) == LARGE_FORMAT_CACHED_ANALYSIS_INVALID_DETAIL
            assert "re-run preview" in expired_preview_message(detail).lower()
            if local_secret_path is not None:
                assert local_secret_path not in str(detail)
            native_helper.assert_not_called()
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_cached_flag_false_ignores_malformed_cache(self) -> None:
        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )
        matched_rgb, mask_solid, material_matrix = self._analysis_arrays()
        self._put_legacy_cache(
            sid,
            matched_rgb=matched_rgb.astype(np.float32),
            mask_solid=mask_solid[..., None],
            material_matrix=material_matrix[:-1, :, :],
        )

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_svg_native",
                return_value=_large_format_success_response("native"),
            ) as native_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="vector",
                        use_cached_matched_rgb=False,
                    ),
                )

            assert response.status_code == 200, response.text
            kwargs = native_helper.call_args.kwargs
            assert kwargs["matched_rgb_path"] is None
            assert kwargs["mask_solid_path"] is None
            assert kwargs["material_matrix_path"] is None
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_cached_flag_false_ignores_corrupt_analysis_artifact(
        self,
        tmp_path,
    ) -> None:
        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )
        matched_rgb, mask_solid, material_matrix = self._analysis_arrays()
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            {
                "target_w": 12,
                "target_h": 8,
                "target_width_mm": 60.0,
                "matched_rgb": matched_rgb,
                "mask_solid": mask_solid,
                "material_matrix": material_matrix,
            },
            root_dir=tmp_path,
        )
        corrupt_path = tmp_path / "ignored-corrupt-cache.npz"
        corrupt_path.write_bytes(b"PK\x03\x04truncated-private-archive")
        cache_ref["fields"]["matched_rgb"]["path"] = str(corrupt_path)
        _test_store.put(sid, "preview_cache", cache_ref)

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_svg_native",
                return_value=_large_format_success_response("native"),
            ) as native_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="vector",
                        use_cached_matched_rgb=False,
                    ),
                )

            assert response.status_code == 200, response.text
            kwargs = native_helper.call_args.kwargs
            assert kwargs["matched_rgb_path"] is None
            assert kwargs["mask_solid_path"] is None
            assert kwargs["material_matrix_path"] is None
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)
