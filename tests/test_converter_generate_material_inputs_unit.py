"""Converter generate material inputs: recipe overrides and virtual materials,
material-archive backing and relief depth checks, dynamic material settings
and material-archive preview and artifact cache reuse.
"""

from __future__ import annotations

import os
import pickle
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np
from PIL import Image
import pytest

from api.preview_cache_artifacts import externalize_preview_cache
from api.routers.converter.generate import _recover_virtual_materials_from_preview_cache
from api.routers.converter.generate import _resolve_recipe_overrides
from api.schemas.converter import ConvertGenerateRequest
from config import ModelingMode as CoreModelingMode
from core.converter import _resolve_material_archive_backing_color_id, convert_image_to_3d
from tests.structured_error_assertions import expired_preview_message

from helpers_converter_generate import _mock_pool, _test_store, client

# pytest fixtures: imported so they are registered in this module.
from helpers_converter_generate import (  # noqa: F401
    _app_dependency_overrides,
    _inspect_submitted_files,
    _keep_generate_pool_timing_opt_in,
    _resolved_native_material_selection,
)


def test_resolve_recipe_overrides_uses_session_when_request_array_is_empty() -> None:
    request = ConvertGenerateRequest(
        lut_name="test-lut",
        recipe_overrides=[],
    )

    resolved = _resolve_recipe_overrides(
        {"recipe_overrides": [{"region_id": "region-1", "recipe": [1, 1, 1, 1, 1], "layer_order": "Top2Bottom"}]},
        request,
    )

    assert resolved == [
        {"region_id": "region-1", "recipe": [1, 1, 1, 1, 1], "layer_order": "Top2Bottom"}
    ]


def test_resolve_recipe_overrides_backfills_session_virtual_materials_when_request_omits_them() -> None:
    """Backend safety: session-persisted virtual_materials must survive when the
    request body's recipe_overrides (same region_id) forgets to send them.

    apply 端点会把用户声明的 virtual_materials 随 recipe_overrides 一起持久化
    到 session。前端旧版本 / 第三方调用方可能在 /generate 时只回传
    ``{region_id, recipe, layer_order}``——若 backend 简单用 request 覆盖 session，
    virtual_materials 就整条丢失，worker 无法扩展 ctx["slot_names"]，
    S07 只会给 LUT 原生通道生成 mesh，表现为 3MF 缺少自定义颜色对象、
    该通道像素无网格（看起来像"方块 / 透明失效"）。

    回归保证：当 request 的某个 region_id 没带 virtual_materials、session
    同一 region_id 有持久化的 virtuals 时，resolver 必须把它们合并回来。
    """
    session_data = {
        "recipe_overrides": [
            {
                "region_id": "region-1",
                "recipe": [4, 0, 0, 0, 0, 4],
                "layer_order": "Top2Bottom",
                "virtual_materials": [{"name": "Black", "hex": "#111111"}],
            }
        ]
    }
    request = ConvertGenerateRequest(
        lut_name="test-lut",
        recipe_overrides=[
            {
                "region_id": "region-1",
                "recipe": [4, 0, 0, 0, 0, 4],
                "layer_order": "Top2Bottom",
                # Intentionally no ``virtual_materials`` — old-client scenario.
            }
        ],
    )

    resolved = _resolve_recipe_overrides(session_data, request)

    assert resolved is not None
    assert len(resolved) == 1
    assert resolved[0]["region_id"] == "region-1"
    assert resolved[0]["recipe"] == [4, 0, 0, 0, 0, 4]
    assert resolved[0]["virtual_materials"] == [
        {"name": "Black", "hex": "#111111"}
    ]


def test_resolve_recipe_overrides_backfills_virtuals_from_preview_cache_when_session_item_lacks_them() -> None:
    """A stale frontend may send virtual material indices without virtuals.

    apply-recipe-override has already extended preview_cache slot_names and
    preview_colors, so generate can reconstruct the missing virtual_materials
    list from that cache instead of letting worker mesh generation see channel
    ids that do not exist in its palette.

    旧前端 / 陈旧状态可能只把虚拟通道索引发到 /generate，却漏掉
    virtual_materials。apply 端点已经把虚拟材料写进 preview_cache，
    generate 应从 cache 回补，避免 worker 只看到材料矩阵里的 N+1 通道，
    却没有对应调色板，最终 3MF 生成 500。
    """
    session_data = {
        "preview_cache": {
            "lut_metadata": SimpleNamespace(palette=[object(), object(), object(), object()]),
            "slot_names": ["White", "Cyan", "Magenta", "Yellow", "Black"],
            "preview_colors": {
                0: [245, 245, 245, 255],
                1: [0, 183, 235, 255],
                2: [230, 0, 126, 255],
                3: [255, 212, 0, 255],
                4: [17, 17, 17, 255],
            },
        },
        "recipe_overrides": [
            {
                "region_id": "region-1",
                "recipe": [4, 4, 4, 4, 4, 4, 4],
                "layer_order": "Top2Bottom",
                # Intentionally missing virtual_materials.
            }
        ],
    }
    request = ConvertGenerateRequest(
        lut_name="test-lut",
        recipe_overrides=[
            {
                "region_id": "region-1",
                "recipe": [4, 4, 4, 4, 4, 4, 4],
                "layer_order": "Top2Bottom",
            }
        ],
    )

    resolved = _resolve_recipe_overrides(session_data, request)

    assert resolved is not None
    assert resolved[0]["virtual_materials"] == [
        {"name": "Black", "hex": "#111111"}
    ]


def test_recover_virtual_materials_from_material_archive_preview_cache() -> None:
    """Material-archive sessions have no LUT metadata during generation.

    Recovery must use ``selected_materials`` as the native palette length so a
    stale generate request carrying recipe indices can still rebuild virtual
    material declarations from the preview cache.
    """
    session_data = {
        "material_source": "material_archive",
        "selected_materials": ["mat-red", "mat-blue", "mat-white"],
        "preview_cache": {
            "slot_names": ["Red", "Blue", "White", "Black"],
            "preview_colors": {
                0: [153, 13, 13, 255],
                1: [13, 26, 153, 255],
                2: [242, 242, 242, 255],
                3: [17, 17, 17, 255],
            },
        },
    }

    recovered = _recover_virtual_materials_from_preview_cache(
        session_data,
        [3, 3, 3, 3, 3],
    )

    assert recovered == [{"name": "Black", "hex": "#111111"}]


def test_material_archive_backing_color_id_uses_requested_index() -> None:
    assert _resolve_material_archive_backing_color_id(["mat-a", "mat-b", "mat-c"], 2) == 2
    assert _resolve_material_archive_backing_color_id(["mat-a"], None) == 0
    assert _resolve_material_archive_backing_color_id(["mat-green", "mat-white"], None) == 1
    assert _resolve_material_archive_backing_color_id(["brand/PLA 绿", "brand/PLA 白"], None) == 1
    with pytest.raises(ValueError, match="outside selected_materials"):
        _resolve_material_archive_backing_color_id(["mat-a"], 1)


def test_direct_converter_uses_requested_material_archive_backing_index() -> None:
    captured_ctx: dict = {}

    def _capture_pipeline_ctx(ctx: dict) -> dict:
        captured_ctx.update(ctx)
        return {
            **ctx,
            "result_tuple": (None, None, None, "captured", None),
        }

    with patch(
        "core.converter.run_raster_pipeline",
        side_effect=_capture_pipeline_ctx,
    ):
        convert_image_to_3d(
            image_path="input.png",
            lut_path="__material_archive__",
            target_width_mm=70.0,
            spacer_thick=1.2,
            structure_mode="Single-sided",
            color_mode="4-Color (RYBW)",
            add_loop=False,
            loop_width=4.0,
            loop_length=8.0,
            loop_hole=2.5,
            loop_pos=None,
            modeling_mode=CoreModelingMode.HIGH_FIDELITY,
            material_source="material_archive",
            selected_materials=["brand/yellow", "brand/white"],
            material_backing_material_index=1,
        )

    assert captured_ctx["backing_color_id"] == 1
    assert captured_ctx["separate_backing_color_id"] == 1
    assert captured_ctx["separate_backing"] is False


@pytest.mark.parametrize("independent", [False, True])
def test_generate_route_resolves_material_archive_white_backing(tmp_path, independent: bool) -> None:
    _test_store.clear_all()
    image_path = tmp_path / "input.png"
    out_path = tmp_path / "out.3mf"
    Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
    out_path.write_bytes(b"3mf")

    session_id = _test_store.create()
    _test_store.put(session_id, "image_path", str(image_path))
    _test_store.put(session_id, "lut_path", "__material_archive__")
    _test_store.put(session_id, "material_source", "material_archive")
    _test_store.put(
        session_id,
        "selected_materials",
        ["brand/pla-green", "brand/pla-yellow"] + ([] if independent else ["brand/pla-white"]),
    )
    if independent:
        _test_store.put(session_id, "material_backing_material_dir_name", "brand/pla-white")
        _test_store.put(session_id, "material_backing_material_index", 2)
    _test_store.put(session_id, "material_layer_count", 7)
    _test_store.put(session_id, "material_layer_height_mm", 0.08)
    _test_store.put(session_id, "replacement_regions", [])
    _test_store.put(session_id, "free_color_set", set())
    _test_store.put(
        session_id,
        "preview_cache",
        {
            "target_w": 4,
            "target_h": 4,
            "target_width_mm": 40.0,
            "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": np.zeros((4, 4, 7), dtype=np.uint8),
        },
    )

    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": str(out_path),
            "glb_path": None,
            "status_msg": "OK",
        }
    )

    response = client.post(
        "/api/convert/generate",
        json={"session_id": session_id, "params": {"lut_name": "__material_archive__"}},
    )

    assert response.status_code == 200, response.text
    submitted_params = _mock_pool.submit.call_args.args[3]
    assert submitted_params["material_backing_material_index"] == 2
    if independent:
        assert submitted_params["selected_materials"] == ["brand/pla-green", "brand/pla-yellow"]
        assert submitted_params["material_backing_material_dir_name"] == "brand/pla-white"


def test_generate_route_inherits_dynamic_settings_and_maps_typed_error(
    tmp_path,
) -> None:
    from core.material_dynamic_solver import DynamicMaterialCandidateError

    _test_store.clear_all()
    image_path = tmp_path / "input.png"
    Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
    sid = _test_store.create()
    _test_store.put(sid, "image_path", str(image_path))
    _test_store.put(sid, "lut_path", "__material_archive__")
    _test_store.put(sid, "material_source", "material_archive")
    _test_store.put(sid, "selected_materials", ["mat-a", "mat-b"])
    _test_store.put(sid, "material_layer_count", 10)
    _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
    _test_store.put(sid, "material_min_layer_count", 6)
    _test_store.put(sid, "material_max_layer_count", 8)
    _test_store.put(sid, "material_delta_e00_tolerance", 0.4)
    _test_store.put(sid, "replacement_regions", [])
    _test_store.put(sid, "free_color_set", set())
    _test_store.put(
        sid,
        "preview_cache",
        {
            "target_w": 4,
            "target_h": 4,
            "target_width_mm": 40.0,
            "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": np.zeros((4, 4, 8), dtype=np.uint8),
        },
    )
    captured: dict[str, object] = {}

    async def _raise_typed(_worker, _image, _lut, params):
        captured.update(params)
        raise DynamicMaterialCandidateError(
            "no candidate",
            target_srgb=(12, 34, 56),
            layer_count=6,
            phase="exact_search",
        )

    _mock_pool.submit = AsyncMock(side_effect=_raise_typed)

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": sid,
            "params": {"lut_name": "__material_archive__"},
        },
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "dynamic_material_no_candidate"
    assert captured["material_dynamic_layer_count_enabled"] is True
    assert captured["material_min_layer_count"] == 6
    assert captured["material_max_layer_count"] == 8
    assert captured["material_delta_e00_tolerance"] == 0.4


def test_generate_route_accepts_dynamic_native_svg_cached_analysis(tmp_path) -> None:
    """Regular native SVG generation projects the authoritative vector cache."""

    _test_store.clear_all()
    svg_path = tmp_path / "native.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4">'
        '<path d="M0,0 L4,0 L4,4 Z" fill="#ff0000"/>'
        "</svg>",
        encoding="utf-8",
    )
    out_path = tmp_path / "native.3mf"
    out_path.write_bytes(b"3mf")
    sid = _test_store.create()
    _test_store.put(sid, "image_path", str(svg_path))
    _test_store.put(sid, "lut_path", "__material_archive__")
    _test_store.put(sid, "material_source", "material_archive")
    _test_store.put(sid, "selected_materials", ["brand/base", "brand/red"])
    _test_store.put(sid, "color_layers", 7)
    _test_store.put(sid, "layer_height_mm", 0.08)
    _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
    _test_store.put(sid, "material_min_layer_count", 5)
    _test_store.put(sid, "material_max_layer_count", 7)
    _test_store.put(sid, "material_delta_e00_tolerance", 0.5)
    _test_store.put(sid, "replacement_regions", [])
    _test_store.put(sid, "free_color_set", set())
    _test_store.put(
        sid,
        "preview_cache",
        {
            "target_w": 40,
            "target_h": 40,
            "target_width_mm": 40.0,
            "color_mode": "4-Color (RYBW)",
            "modeling_mode": "vector",
            "color_layers": 7,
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
            "material_source": "material_archive",
            "matched_rgb": np.zeros((40, 40, 3), dtype=np.uint8),
            "mask_solid": np.ones((40, 40), dtype=bool),
            "material_matrix": np.zeros((40, 40, 7), dtype=np.int32),
            "material_dynamic_layer_info": {
                "enabled": True,
                "max_layer_count": 7,
                "colors": [],
            },
        },
    )
    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": str(out_path),
            "glb_path": None,
            "status_msg": "ok",
        }
    )

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": sid,
            "params": {
                "lut_name": "__material_archive__",
                "modeling_mode": "vector",
                "target_width_mm": 40.0,
                "color_layers": 7,
                "material_dynamic_layer_count_enabled": True,
                "material_min_layer_count": 5,
                "material_max_layer_count": 7,
                "material_delta_e00_tolerance": 0.5,
                "use_cached_matched_rgb": True,
            },
        },
    )

    assert response.status_code == 200, response.text
    submitted_params = _mock_pool.submit.call_args.args[3]
    assert submitted_params["material_dynamic_layer_count_enabled"] is True
    assert submitted_params["material_matrix_path"] is not None
    assert submitted_params["quantized_image_path"] is None
    assert submitted_params["reuse_preview_analysis"] == "required"


def test_generate_route_rejects_material_archive_relief_color_height_below_optical_depth(tmp_path) -> None:
    _test_store.clear_all()
    image_path = tmp_path / "input.png"
    Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)

    session_id = _test_store.create()
    _test_store.put(session_id, "image_path", str(image_path))
    _test_store.put(session_id, "lut_path", "__material_archive__")
    _test_store.put(session_id, "material_source", "material_archive")
    _test_store.put(session_id, "selected_materials", ["mat-a", "mat-b"])
    _test_store.put(session_id, "material_layer_count", 10)
    _test_store.put(session_id, "material_layer_height_mm", 0.08)
    _test_store.put(session_id, "replacement_regions", [])
    _test_store.put(session_id, "free_color_set", set())
    _test_store.put(
        session_id,
        "preview_cache",
        {
            "target_w": 4,
            "target_h": 4,
            "target_width_mm": 40.0,
            "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": np.zeros((4, 4, 10), dtype=np.uint8),
        },
    )
    _mock_pool.submit = AsyncMock()

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": session_id,
            "params": {
                "lut_name": "__material_archive__",
                "enable_relief": True,
                "height_mode": "color",
                "color_height_map": {"#111111": 0.6},
                "heightmap_max_height": 0.6,
            },
        },
    )

    assert response.status_code == 422, response.text
    assert "0.88 mm" in response.json()["detail"]
    _mock_pool.submit.assert_not_called()


def test_generate_route_rejects_material_archive_relief_height_below_override_depth(tmp_path) -> None:
    _test_store.clear_all()
    image_path = tmp_path / "input.png"
    Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)

    session_id = _test_store.create()
    _test_store.put(session_id, "image_path", str(image_path))
    _test_store.put(session_id, "lut_path", "__material_archive__")
    _test_store.put(session_id, "material_source", "material_archive")
    _test_store.put(session_id, "selected_materials", ["mat-a", "mat-b"])
    _test_store.put(session_id, "material_layer_count", 5)
    _test_store.put(session_id, "material_layer_height_mm", 0.08)
    _test_store.put(session_id, "replacement_regions", [])
    _test_store.put(session_id, "free_color_set", set())
    _test_store.put(session_id, "selected_region_masks", {"region-1": np.ones((4, 4), dtype=bool)})
    _test_store.put(
        session_id,
        "preview_cache",
        {
            "target_w": 4,
            "target_h": 4,
            "target_width_mm": 40.0,
            "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": np.zeros((4, 4, 5), dtype=np.uint8),
        },
    )
    _mock_pool.submit = AsyncMock()

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": session_id,
            "params": {
                "lut_name": "__material_archive__",
                "color_layers": 10,
                "enable_relief": True,
                "height_mode": "color",
                "color_height_map": {"#111111": 0.6},
                "heightmap_max_height": 0.6,
                "recipe_overrides": [
                    {
                        "region_id": "region-1",
                        "recipe": [1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
                        "layer_order": "Top2Bottom",
                    },
                ],
            },
        },
    )

    assert response.status_code == 422, response.text
    assert "0.88 mm" in response.json()["detail"]
    _mock_pool.submit.assert_not_called()


def test_generate_route_rejects_material_archive_heightmap_below_optical_depth(tmp_path) -> None:
    _test_store.clear_all()
    image_path = tmp_path / "input.png"
    Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)

    session_id = _test_store.create()
    _test_store.put(session_id, "image_path", str(image_path))
    _test_store.put(session_id, "lut_path", "__material_archive__")
    _test_store.put(session_id, "material_source", "material_archive")
    _test_store.put(session_id, "selected_materials", ["mat-a", "mat-b"])
    _test_store.put(session_id, "material_layer_count", 10)
    _test_store.put(session_id, "material_layer_height_mm", 0.08)
    _test_store.put(session_id, "replacement_regions", [])
    _test_store.put(session_id, "free_color_set", set())
    _test_store.put(session_id, "heightmap_grayscale", np.zeros((4, 4), dtype=np.uint8))
    _test_store.put(
        session_id,
        "preview_cache",
        {
            "target_w": 4,
            "target_h": 4,
            "target_width_mm": 40.0,
            "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": np.zeros((4, 4, 10), dtype=np.uint8),
        },
    )
    _mock_pool.submit = AsyncMock()

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": session_id,
            "params": {
                "lut_name": "__material_archive__",
                "enable_relief": True,
                "height_mode": "heightmap",
                "heightmap_max_height": 0.6,
            },
        },
    )

    assert response.status_code == 422, response.text
    assert "heightmap_max_height" in response.json()["detail"]
    assert "0.88 mm" in response.json()["detail"]
    _mock_pool.submit.assert_not_called()


def test_generate_route_forwards_material_archive_backing_index(tmp_path) -> None:
    _test_store.clear_all()
    image_path = tmp_path / "input.png"
    out_path = tmp_path / "out.3mf"
    Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
    out_path.write_bytes(b"3mf")

    session_id = _test_store.create()
    _test_store.put(session_id, "image_path", str(image_path))
    _test_store.put(session_id, "lut_path", "__material_archive__")
    _test_store.put(session_id, "material_source", "material_archive")
    _test_store.put(session_id, "selected_materials", ["mat-a", "mat-b", "mat-c"])
    _test_store.put(session_id, "material_layer_count", 5)
    _test_store.put(session_id, "material_layer_height_mm", 0.08)
    _test_store.put(session_id, "material_grid_resolution", 64)
    _test_store.put(session_id, "material_backing_material_index", 1)
    _test_store.put(session_id, "replacement_regions", [])
    _test_store.put(session_id, "free_color_set", set())
    _test_store.put(
        session_id,
        "preview_cache",
        {
            "target_w": 4,
            "target_h": 4,
            "target_width_mm": 40.0,
            "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": np.zeros((4, 4, 5), dtype=np.uint8),
        },
    )

    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": str(out_path),
            "glb_path": None,
            "status_msg": "OK",
        }
    )

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": session_id,
            "params": {
                "lut_name": "__material_archive__",
                "material_backing_material_index": 2,
            },
        },
    )

    assert response.status_code == 200, response.text
    submitted_params = _mock_pool.submit.call_args.args[3]
    assert submitted_params["material_source"] == "material_archive"
    assert submitted_params["selected_materials"] == ["mat-a", "mat-b", "mat-c"]
    assert submitted_params["material_backing_material_index"] == 2


def _create_material_archive_artifact_generate_session(tmp_path):
    _test_store.clear_all()
    image_path = tmp_path / "input.png"
    out_path = tmp_path / "out.3mf"
    Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
    out_path.write_bytes(b"3mf")

    matched_rgb = np.zeros((4, 4, 3), dtype=np.uint8)
    matched_rgb[:, :, 1] = 66
    mask_solid = np.ones((4, 4), dtype=bool)
    material_matrix = np.zeros((4, 4, 5), dtype=np.uint8)
    material_matrix[:, :, :] = np.array([0, 1, 2, 1, 0], dtype=np.uint8)

    session_id = _test_store.create()
    cache_ref = externalize_preview_cache(
        session_id,
        _test_store,
        {
            "target_w": 4,
            "target_h": 4,
            "target_width_mm": 40.0,
            "matched_rgb": matched_rgb,
            "mask_solid": mask_solid,
            "material_matrix": material_matrix,
        },
        root_dir=tmp_path,
    )
    _test_store.put(session_id, "image_path", str(image_path))
    _test_store.put(session_id, "lut_path", "__material_archive__")
    _test_store.put(session_id, "material_source", "material_archive")
    _test_store.put(
        session_id,
        "selected_materials",
        ["mat-red", "mat-blue", "mat-white"],
    )
    _test_store.put(session_id, "material_layer_count", 5)
    _test_store.put(session_id, "material_layer_height_mm", 0.08)
    _test_store.put(session_id, "replacement_regions", [])
    _test_store.put(session_id, "free_color_set", set())
    _test_store.put(session_id, "preview_cache", cache_ref)

    return session_id, cache_ref, out_path


def test_generate_route_reuses_material_archive_preview_cache_for_hifi(tmp_path) -> None:
    """Material-archive high-fidelity generation must reuse preview analysis.

    The material solver can choose a different stack on a second pass. Final
    3MF generation therefore needs the same matched RGB and material matrix
    that powered the accepted preview, not a fresh solve.
    """
    _test_store.clear_all()
    image_path = tmp_path / "input.png"
    out_path = tmp_path / "out.3mf"
    Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
    out_path.write_bytes(b"3mf")

    matched_rgb = np.zeros((4, 4, 3), dtype=np.uint8)
    matched_rgb[:, :, 0] = 33
    mask_solid = np.ones((4, 4), dtype=bool)
    material_matrix = np.zeros((4, 4, 5), dtype=np.uint8)
    material_matrix[:, :, :] = np.array([0, 1, 2, 1, 0], dtype=np.uint8)

    session_id = _test_store.create()
    _test_store.put(session_id, "image_path", str(image_path))
    _test_store.put(session_id, "lut_path", "__material_archive__")
    _test_store.put(session_id, "material_source", "material_archive")
    _test_store.put(
        session_id,
        "selected_materials",
        ["mat-red", "mat-blue", "mat-white"],
    )
    _test_store.put(session_id, "material_layer_count", 5)
    _test_store.put(session_id, "material_layer_height_mm", 0.08)
    _test_store.put(session_id, "replacement_regions", [])
    _test_store.put(session_id, "free_color_set", set())
    _test_store.put(
        session_id,
        "preview_cache",
        {
            "target_w": 4,
            "target_h": 4,
            "target_width_mm": 40.0,
            "matched_rgb": matched_rgb,
            "mask_solid": mask_solid,
            "material_matrix": material_matrix,
        },
    )

    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": str(out_path),
            "glb_path": None,
            "status_msg": "OK",
        }
    )

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": session_id,
            "params": {
                "lut_name": "__material_archive__",
                "modeling_mode": "high-fidelity",
            },
        },
    )

    assert response.status_code == 200, response.text
    submitted_params = _mock_pool.submit.call_args.args[3]
    assert submitted_params["matched_rgb_path"] is not None
    assert submitted_params["mask_solid_path"] is not None
    assert submitted_params["material_matrix_path"] is not None
    np.testing.assert_array_equal(
        np.load(submitted_params["matched_rgb_path"]),
        matched_rgb,
    )
    np.testing.assert_array_equal(
        np.load(submitted_params["mask_solid_path"]),
        mask_solid,
    )
    np.testing.assert_array_equal(
        np.load(submitted_params["material_matrix_path"]),
        material_matrix,
    )


def test_generate_route_reuses_material_archive_artifact_cache_for_hifi(tmp_path) -> None:
    session_id, cache_ref, out_path = _create_material_archive_artifact_generate_session(tmp_path)

    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": str(out_path),
            "glb_path": None,
            "status_msg": "OK",
        }
    )

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": session_id,
            "params": {
                "lut_name": "__material_archive__",
                "modeling_mode": "high-fidelity",
            },
        },
    )

    assert response.status_code == 200, response.text
    submitted_params = _mock_pool.submit.call_args.args[3]
    assert Path(submitted_params["matched_rgb_path"]).read_bytes() == Path(cache_ref["fields"]["matched_rgb"]["path"]).read_bytes()
    assert Path(submitted_params["mask_solid_path"]).read_bytes() == Path(cache_ref["fields"]["mask_solid"]["path"]).read_bytes()
    assert Path(submitted_params["material_matrix_path"]).read_bytes() == Path(cache_ref["fields"]["material_matrix"]["path"]).read_bytes()


def test_generate_route_rejects_material_archive_missing_artifact_field(tmp_path) -> None:
    session_id, cache_ref, out_path = _create_material_archive_artifact_generate_session(tmp_path)
    cache_ref["fields"].pop("mask_solid")
    _test_store.put(session_id, "preview_cache", cache_ref)
    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": str(out_path),
            "glb_path": None,
            "status_msg": "OK",
        }
    )

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": session_id,
            "params": {
                "lut_name": "__material_archive__",
                "modeling_mode": "high-fidelity",
            },
        },
    )

    assert response.status_code == 409
    assert "mask_solid" in expired_preview_message(response.json()["detail"])
    assert "Re-run preview" in expired_preview_message(response.json()["detail"])
    _mock_pool.submit.assert_not_called()


def test_generate_route_rejects_material_archive_missing_artifact_file(tmp_path) -> None:
    session_id, cache_ref, out_path = _create_material_archive_artifact_generate_session(tmp_path)
    os.remove(cache_ref["fields"]["matched_rgb"]["path"])
    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": str(out_path),
            "glb_path": None,
            "status_msg": "OK",
        }
    )

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": session_id,
            "params": {
                "lut_name": "__material_archive__",
                "modeling_mode": "high-fidelity",
            },
        },
    )

    assert response.status_code == 409
    assert "matched_rgb artifact" in expired_preview_message(response.json()["detail"])
    assert "Re-run preview" in expired_preview_message(response.json()["detail"])
    _mock_pool.submit.assert_not_called()


def test_generate_route_rejects_material_archive_corrupt_artifact_file(tmp_path) -> None:
    session_id, cache_ref, out_path = _create_material_archive_artifact_generate_session(tmp_path)
    with open(cache_ref["fields"]["material_matrix"]["path"], "w", encoding="utf-8") as f:
        f.write("not a numpy array")
    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": str(out_path),
            "glb_path": None,
            "status_msg": "OK",
        }
    )

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": session_id,
            "params": {
                "lut_name": "__material_archive__",
                "modeling_mode": "high-fidelity",
            },
        },
    )

    assert response.status_code == 409
    assert "material_matrix artifact" in expired_preview_message(response.json()["detail"])
    assert "Re-run preview" in expired_preview_message(response.json()["detail"])
    _mock_pool.submit.assert_not_called()


def test_generate_route_forwards_cache_recovered_virtual_materials(tmp_path) -> None:
    """The actual /generate route must pass recovered virtuals to the worker."""
    _test_store.clear_all()
    image_path = tmp_path / "input.png"
    lut_path = tmp_path / "source.msgpack"
    out_path = tmp_path / "out.3mf"
    Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
    lut_path.write_bytes(b"lut")
    out_path.write_bytes(b"3mf")

    session_id = _test_store.create()
    mask = np.zeros((4, 4), dtype=bool)
    mask[1:3, 1:3] = True
    _test_store.put(session_id, "image_path", str(image_path))
    _test_store.put(session_id, "lut_path", str(lut_path))
    _test_store.put(session_id, "replacement_regions", [])
    _test_store.put(session_id, "free_color_set", set())
    _test_store.put(session_id, "selected_region_masks", {"region-1": mask})
    _test_store.put(
        session_id,
        "preview_cache",
        {
            "target_w": 4,
            "target_h": 4,
            "target_width_mm": 40.0,
            "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": np.zeros((4, 4, 5), dtype=np.uint8),
            "lut_metadata": SimpleNamespace(
                layer_order="Top2Bottom",
                base_channel_idx=0,
                palette=[object(), object(), object(), object()],
            ),
            "slot_names": ["White", "Cyan", "Magenta", "Yellow", "Black"],
            "preview_colors": {
                0: [245, 245, 245, 255],
                1: [0, 183, 235, 255],
                2: [230, 0, 126, 255],
                3: [255, 212, 0, 255],
                4: [17, 17, 17, 255],
            },
        },
    )

    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": str(out_path),
            "glb_path": None,
            "status_msg": "OK",
        }
    )

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": session_id,
            "params": {
                "lut_name": "test_lut",
                "color_layers": 7,
                "recipe_overrides": [
                    {
                        "region_id": "region-1",
                        "recipe": [4, 4, 4, 4, 4, 4, 4],
                        "layer_order": "Top2Bottom",
                    }
                ],
            },
        },
    )

    assert response.status_code == 200, response.text
    submitted_params = _mock_pool.submit.call_args.args[3]
    assert submitted_params["recipe_overrides"] == [
        {
            "region_id": "region-1",
            "recipe": [4, 4, 4, 4, 4, 4, 4],
            "layer_order": "Top2Bottom",
            "virtual_materials": [{"name": "Black", "hex": "#111111"}],
        }
    ]
    assert submitted_params["material_matrix_path"] is not None
    material_matrix = np.load(submitted_params["material_matrix_path"])
    assert material_matrix.shape == (4, 4, 7)
    assert np.all(material_matrix[mask] == np.array([4, 4, 4, 4, 4, 4, 4]))


def test_generate_route_recovers_select_all_recipe_override_mask(tmp_path) -> None:
    """Select-all recipe overrides must not require a pre-persisted region mask."""
    _test_store.clear_all()
    image_path = tmp_path / "input.png"
    out_path = tmp_path / "out.3mf"
    Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
    out_path.write_bytes(b"3mf")

    session_id = _test_store.create()
    target_rgb = np.array([0x89, 0x47, 0x35], dtype=np.uint8)
    matched_rgb = np.zeros((4, 4, 3), dtype=np.uint8)
    matched_rgb[0, 0] = target_rgb
    matched_rgb[1, 1] = target_rgb
    matched_rgb[2, 2] = np.array([0x20, 0x20, 0x20], dtype=np.uint8)
    expected_mask = np.zeros((4, 4), dtype=bool)
    expected_mask[0, 0] = True
    expected_mask[1, 1] = True

    _test_store.put(session_id, "image_path", str(image_path))
    _test_store.put(session_id, "lut_path", "__material_archive__")
    _test_store.put(session_id, "material_source", "material_archive")
    _test_store.put(
        session_id,
        "selected_materials",
        ["mat-black", "mat-cyan", "mat-yellow", "mat-white", "mat-red"],
    )
    _test_store.put(session_id, "material_layer_count", 7)
    _test_store.put(session_id, "material_layer_height_mm", 0.08)
    _test_store.put(session_id, "replacement_regions", [])
    _test_store.put(session_id, "free_color_set", set())
    _test_store.put(
        session_id,
        "preview_cache",
        {
            "target_w": 4,
            "target_h": 4,
            "target_width_mm": 40.0,
            "matched_rgb": matched_rgb,
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": np.zeros((4, 4, 7), dtype=np.uint8),
            "slot_names": ["Black", "Cyan", "Yellow", "White", "Red"],
            "preview_colors": {
                0: [16, 16, 16, 255],
                1: [0, 183, 235, 255],
                2: [255, 212, 0, 255],
                3: [245, 245, 245, 255],
                4: [220, 20, 60, 255],
            },
        },
    )

    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": str(out_path),
            "glb_path": None,
            "status_msg": "OK",
        }
    )

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": session_id,
            "params": {
                "lut_name": "__material_archive__",
                "modeling_mode": "vector",
                "target_width_mm": 113,
                "spacer_thick": 0.24,
                "structure_mode": "Single-sided",
                "color_layers": 7,
                "layer_height_mm": 0.08,
                "separate_backing": True,
                "recipe_overrides": [
                    {
                        "region_id": "__select_all_color__:894735",
                        "recipe": [4, 4, 4, 4, 4, 4, 4],
                        "layer_order": "Top2Bottom",
                    }
                ],
            },
        },
    )

    assert response.status_code == 200, response.text
    submitted_params = _mock_pool.submit.call_args.args[3]
    assert submitted_params["recipe_override_masks_path"] is not None
    with open(submitted_params["recipe_override_masks_path"], "rb") as f:
        masks = pickle.load(f)
    assert masks.keys() == {"__select_all_color__:894735"}
    assert np.array_equal(masks["__select_all_color__:894735"], expected_mask)

    material_matrix = np.load(submitted_params["material_matrix_path"])
    assert np.all(material_matrix[expected_mask] == np.array([4, 4, 4, 4, 4, 4, 4]))
    assert np.all(material_matrix[2, 2] == np.zeros(7, dtype=np.uint8))


def test_generate_route_recovers_select_all_recipe_override_mask_from_artifact_cache(tmp_path) -> None:
    _test_store.clear_all()
    image_path = tmp_path / "input.png"
    out_path = tmp_path / "out.3mf"
    Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
    out_path.write_bytes(b"3mf")

    session_id = _test_store.create()
    target_rgb = np.array([0x89, 0x47, 0x35], dtype=np.uint8)
    matched_rgb = np.zeros((4, 4, 3), dtype=np.uint8)
    matched_rgb[0, 0] = target_rgb
    matched_rgb[1, 1] = target_rgb
    expected_mask = np.zeros((4, 4), dtype=bool)
    expected_mask[0, 0] = True
    expected_mask[1, 1] = True
    cache_ref = externalize_preview_cache(
        session_id,
        _test_store,
        {
            "target_w": 4,
            "target_h": 4,
            "target_width_mm": 40.0,
            "matched_rgb": matched_rgb,
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": np.zeros((4, 4, 7), dtype=np.uint8),
            "slot_names": ["Black", "Cyan", "Yellow", "White", "Red"],
            "preview_colors": {
                0: [16, 16, 16, 255],
                1: [0, 183, 235, 255],
                2: [255, 212, 0, 255],
                3: [245, 245, 245, 255],
                4: [220, 20, 60, 255],
            },
        },
        root_dir=tmp_path,
    )

    _test_store.put(session_id, "image_path", str(image_path))
    _test_store.put(session_id, "lut_path", "__material_archive__")
    _test_store.put(session_id, "material_source", "material_archive")
    _test_store.put(
        session_id,
        "selected_materials",
        ["mat-black", "mat-cyan", "mat-yellow", "mat-white", "mat-red"],
    )
    _test_store.put(session_id, "material_layer_count", 7)
    _test_store.put(session_id, "material_layer_height_mm", 0.08)
    _test_store.put(session_id, "replacement_regions", [])
    _test_store.put(session_id, "free_color_set", set())
    _test_store.put(session_id, "preview_cache", cache_ref)

    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": str(out_path),
            "glb_path": None,
            "status_msg": "OK",
        }
    )

    from api.preview_cache_artifacts import hydrate_preview_cache as real_hydrate_preview_cache

    hydrate_fields: list[frozenset[str]] = []

    def _tracking_hydrate(cache_ref_arg, *, fields=None, mmap_mode=None):
        hydrate_fields.append(frozenset(fields or ()))
        return real_hydrate_preview_cache(cache_ref_arg, fields=fields, mmap_mode=mmap_mode)

    with patch("api.routers.converter.generate.hydrate_preview_cache", side_effect=_tracking_hydrate):
        response = client.post(
            "/api/convert/generate",
            json={
                "session_id": session_id,
                "params": {
                    "lut_name": "__material_archive__",
                    "modeling_mode": "vector",
                    "target_width_mm": 113,
                    "spacer_thick": 0.24,
                    "structure_mode": "Single-sided",
                    "color_layers": 7,
                    "layer_height_mm": 0.08,
                    "separate_backing": True,
                    "recipe_overrides": [
                        {
                            "region_id": "__select_all_color__:894735",
                            "recipe": [4, 4, 4, 4, 4, 4, 4],
                            "layer_order": "Top2Bottom",
                        }
                    ],
                },
            },
        )

    assert response.status_code == 200, response.text
    assert frozenset({"material_matrix"}) in hydrate_fields
    assert frozenset({"matched_rgb"}) in hydrate_fields
    assert frozenset({"mask_solid"}) in hydrate_fields
    assert frozenset() not in hydrate_fields

    submitted_params = _mock_pool.submit.call_args.args[3]
    with open(submitted_params["recipe_override_masks_path"], "rb") as f:
        masks = pickle.load(f)
    assert np.array_equal(masks["__select_all_color__:894735"], expected_mask)


def test_generate_route_rejects_stale_recipe_override_artifact_cache(tmp_path) -> None:
    _test_store.clear_all()
    image_path = tmp_path / "input.png"
    lut_path = tmp_path / "source.msgpack"
    out_path = tmp_path / "out.3mf"
    Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
    lut_path.write_bytes(b"lut")
    out_path.write_bytes(b"3mf")

    session_id = _test_store.create()
    mask = np.zeros((4, 4), dtype=bool)
    mask[1:3, 1:3] = True
    cache_ref = externalize_preview_cache(
        session_id,
        _test_store,
        {
            "target_w": 4,
            "target_h": 4,
            "target_width_mm": 40.0,
            "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": np.zeros((4, 4, 5), dtype=np.uint8),
            "lut_metadata": SimpleNamespace(
                layer_order="Top2Bottom",
                base_channel_idx=0,
                palette=[object(), object(), object(), object()],
            ),
        },
        root_dir=tmp_path,
    )
    stale_material_matrix_path = cache_ref["fields"]["material_matrix"]["path"]
    os.remove(stale_material_matrix_path)

    _test_store.put(session_id, "image_path", str(image_path))
    _test_store.put(session_id, "lut_path", str(lut_path))
    _test_store.put(session_id, "replacement_regions", [])
    _test_store.put(session_id, "free_color_set", set())
    _test_store.put(session_id, "selected_region_masks", {"region-1": mask})
    _test_store.put(session_id, "preview_cache", cache_ref)
    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": str(out_path),
            "glb_path": None,
            "status_msg": "OK",
        }
    )

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": session_id,
            "params": {
                "lut_name": "test_lut",
                "color_layers": 5,
                "recipe_overrides": [
                    {
                        "region_id": "region-1",
                        "recipe": [1, 1, 1, 1, 1],
                        "layer_order": "Top2Bottom",
                    }
                ],
            },
        },
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "material_matrix artifact" in expired_preview_message(detail)
    assert "Re-run preview" in expired_preview_message(detail)
    assert stale_material_matrix_path not in str(detail)
    _mock_pool.submit.assert_not_called()


def test_generate_route_preserves_session_recipe_overrides_when_request_is_empty(tmp_path) -> None:
    """A stale empty request must not erase an already-applied recipe.

    ``/apply-recipe-override`` persists the effective overrides in the
    session before generation. The frontend can still send an empty local
    array when that state is stale; generation must keep the session override
    so the worker receives a material_matrix_path and exports the edited 3MF.

    ``/apply-recipe-override`` 已经把生效配方写入 session；前端局部状态
    陈旧时仍可能发空数组。生成端必须继续使用 session 里的覆盖，否则
    3MF 会悄悄回到原始配方。
    """
    _test_store.clear_all()
    image_path = tmp_path / "input.png"
    lut_path = tmp_path / "source.msgpack"
    out_path = tmp_path / "out.3mf"
    Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
    lut_path.write_bytes(b"lut")
    out_path.write_bytes(b"3mf")

    session_id = _test_store.create()
    mask = np.zeros((4, 4), dtype=bool)
    mask[1:3, 1:3] = True
    _test_store.put(session_id, "image_path", str(image_path))
    _test_store.put(session_id, "lut_path", str(lut_path))
    _test_store.put(session_id, "replacement_regions", [])
    _test_store.put(session_id, "free_color_set", set())
    _test_store.put(session_id, "selected_region_masks", {"region-1": mask})
    _test_store.put(
        session_id,
        "recipe_overrides",
        [
            {
                "region_id": "region-1",
                "recipe": [1, 1, 1, 1, 1],
                "layer_order": "Top2Bottom",
                "color_layers": 5,
                "actual_recipe_top_to_bottom": [1, 1, 1, 1, 1],
                "print_recipe_top_to_bottom": [1, 1, 1, 1, 1, 2, 2],
                "actual_layer_count": 5,
                "padding_layer_count": 2,
            }
        ],
    )
    material_matrix = np.zeros((4, 4, 7), dtype=np.uint8)
    material_matrix[mask] = np.asarray([1, 1, 1, 1, 1, 2, 2], dtype=np.uint8)
    _test_store.put(
        session_id,
        "preview_cache",
        {
            "target_w": 4,
            "target_h": 4,
            "target_width_mm": 40.0,
            "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": material_matrix,
            "lut_metadata": SimpleNamespace(
                layer_order="Top2Bottom",
                base_channel_idx=0,
                palette=[object(), object(), object(), object()],
            ),
        },
    )

    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": str(out_path),
            "glb_path": None,
            "status_msg": "OK",
        }
    )

    response = client.post(
        "/api/convert/generate",
        json={
            "session_id": session_id,
            "params": {
                "lut_name": "test_lut",
                "color_layers": 7,
                "recipe_overrides": [],
            },
        },
    )

    assert response.status_code == 200, response.text
    submitted_params = _mock_pool.submit.call_args.args[3]
    assert submitted_params["recipe_overrides"] == [
        {
            "region_id": "region-1",
            "recipe": [1, 1, 1, 1, 1],
            "layer_order": "Top2Bottom",
            "color_layers": 5,
            "actual_recipe_top_to_bottom": [1, 1, 1, 1, 1],
            "print_recipe_top_to_bottom": [1, 1, 1, 1, 1, 2, 2],
            "actual_layer_count": 5,
            "padding_layer_count": 2,
        }
    ]
    material_matrix = np.load(submitted_params["material_matrix_path"])
    assert material_matrix.shape == (4, 4, 7)


def test_resolve_recipe_overrides_prefers_request_virtual_materials_when_provided() -> None:
    """When both request and session carry virtuals for the same region, request wins.

    新前端会在 apply 后把 virtual_materials 一起存进 store，generate 时随
    recipe_overrides 再发一遍。此时请求体是事实来源，resolver 不得用 session
    的版本覆盖掉用户最新的虚拟耗材声明。
    """
    session_data = {
        "recipe_overrides": [
            {
                "region_id": "region-1",
                "recipe": [4, 0, 0, 0, 0, 4],
                "layer_order": "Top2Bottom",
                "virtual_materials": [{"name": "Black", "hex": "#000000"}],
            }
        ]
    }
    request = ConvertGenerateRequest(
        lut_name="test-lut",
        recipe_overrides=[
            {
                "region_id": "region-1",
                "recipe": [4, 0, 0, 0, 0, 4],
                "layer_order": "Top2Bottom",
                "virtual_materials": [{"name": "Crimson", "hex": "#DC143C"}],
            }
        ],
    )

    resolved = _resolve_recipe_overrides(session_data, request)

    assert resolved is not None
    assert resolved[0]["virtual_materials"] == [
        {"name": "Crimson", "hex": "#DC143C"}
    ]


def test_resolve_recipe_overrides_keeps_other_region_virtuals_untouched() -> None:
    """Backfill must be scoped by region_id, not applied globally.

    region-1 带了 virtuals、region-2 没带时，resolver 只应为 region-2 从 session
    回补对应的 virtuals；不应把 region-1 的 virtuals 覆盖或跨 region 乱涂。
    """
    session_data = {
        "recipe_overrides": [
            {
                "region_id": "region-1",
                "recipe": [4, 0, 0, 0, 0, 4],
                "layer_order": "Top2Bottom",
                "virtual_materials": [{"name": "Black", "hex": "#000000"}],
            },
            {
                "region_id": "region-2",
                "recipe": [5, 0, 0, 0, 0, 5],
                "layer_order": "Top2Bottom",
                "virtual_materials": [{"name": "Red", "hex": "#FF0000"}],
            },
        ]
    }
    request = ConvertGenerateRequest(
        lut_name="test-lut",
        recipe_overrides=[
            {
                "region_id": "region-1",
                "recipe": [4, 0, 0, 0, 0, 4],
                "layer_order": "Top2Bottom",
                "virtual_materials": [{"name": "Black", "hex": "#111111"}],
            },
            {
                "region_id": "region-2",
                "recipe": [5, 0, 0, 0, 0, 5],
                "layer_order": "Top2Bottom",
                # Missing virtuals — must be backfilled from session["region-2"].
            },
        ],
    )

    resolved = _resolve_recipe_overrides(session_data, request)

    assert resolved is not None
    by_region = {item["region_id"]: item for item in resolved}
    assert by_region["region-1"]["virtual_materials"] == [
        {"name": "Black", "hex": "#111111"}
    ]
    assert by_region["region-2"]["virtual_materials"] == [
        {"name": "Red", "hex": "#FF0000"}
    ]
