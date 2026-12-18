"""Backend tests for color-replace architecture fix.
颜色替换架构修复后端测试。

Validates:
- region-replace endpoint returns preview_glb_url=None and no NameError (Requirement 1.1, 1.2)
- reset-replacements endpoint correctly restores original_matched_rgb (Requirement 4.3, 4.4)
"""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from api.app import app
from api.dependencies import get_session_store, get_file_registry
from api.file_registry import FileRegistry
from api.routers.converter import replace as replace_router
from api.session_store import SessionStore
from api.selection_state import persist_selection_mask
from api.visible_region_cache import build_visible_region_component_cache

# Isolated store/registry per test module
_test_store: SessionStore = SessionStore(ttl=1800)
_test_registry: FileRegistry = FileRegistry()


def setup_module(module) -> None:
    """Re-apply dependency overrides before this module's tests run.
    在本模块测试运行前重新设置依赖覆盖，确保跨文件测试隔离。
    """
    app.dependency_overrides[get_session_store] = lambda: _test_store
    app.dependency_overrides[get_file_registry] = lambda: _test_registry


def teardown_module(module) -> None:
    """Remove this module's dependency overrides after all tests complete.
    本模块所有测试完成后移除依赖覆盖。
    """
    app.dependency_overrides.pop(get_session_store, None)
    app.dependency_overrides.pop(get_file_registry, None)


client: TestClient = TestClient(app)


def _create_session_with_region() -> str:
    """Create a session with preview_cache and a selected region mask for region-replace testing.
    创建带有 preview_cache 和已选中区域掩码的 session，用于 region-replace 测试。

    Returns:
        str: Session ID. (会话 ID)
    """
    sid = _test_store.create()
    # 4x4 image: top-left 2x2 red, rest green
    matched = np.zeros((4, 4, 3), dtype=np.uint8)
    matched[:2, :2] = [255, 0, 0]   # red region
    matched[2:, :] = [0, 255, 0]    # green
    matched[:2, 2:] = [0, 255, 0]   # green

    # Also need quantized_image and mask_solid for generate_segmented_glb
    mask_solid = np.ones((4, 4), dtype=bool)

    _test_store.put(sid, "preview_cache", {
        "matched_rgb": matched,
        "quantized_image": matched.copy(),
        "mask_solid": mask_solid,
    })
    # Save pristine copy for reset
    _test_store.put(sid, "original_matched_rgb", matched.copy())
    _test_store.put(sid, "replacement_regions", [])
    _test_store.put(sid, "replacement_history", [])

    # Pre-select a region mask (top-left 2x2 red pixels)
    region_mask = np.zeros((4, 4), dtype=bool)
    region_mask[:2, :2] = True
    _test_store.put(sid, "selected_region_mask", region_mask)
    _test_store.put(sid, "selected_region_id", "test-region-id")

    return sid


# =========================================================================
# Task 5.8: region-replace returns preview_glb_url=None, no NameError
# =========================================================================


class TestRegionReplaceNoNameError:
    """Verify region-replace endpoint returns 200 with preview_glb_url=None.
    验证 region-replace 端点返回 200 且 preview_glb_url 为 None。

    **Validates: Requirements 1.1, 1.2**
    """

    def test_region_replace_returns_undoable_png_preview_without_glb(self) -> None:
        """Endpoint returns 200, a downloadable PNG preview and no GLB URL.
        端点返回 200、可下载的 PNG 预览，且 preview_glb_url 为 null。
        """
        sid = _create_session_with_region()
        response = client.post(
            "/api/convert/region-replace",
            json={
                "session_id": sid,
                "replacement_color": "#0000ff",
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["preview_glb_url"] is None
        assert body["preview_url"].startswith("/api/files/")
        assert body["can_undo"] is True
        assert body["can_redo"] is False

        preview = client.get(body["preview_url"])
        assert preview.status_code == 200
        assert preview.content.startswith(b"\x89PNG\r\n\x1a\n")

    def test_region_replace_updates_matched_rgb(self) -> None:
        """Region replacement modifies cache matched_rgb within the mask.
        区域替换修改了掩码范围内的 cache matched_rgb。
        """
        sid = _create_session_with_region()
        response = client.post(
            "/api/convert/region-replace",
            json={
                "session_id": sid,
                "replacement_color": "#0000ff",
            },
        )
        assert response.status_code == 200, response.text
        data = _test_store.get(sid)
        cache = data["preview_cache"]
        matched = cache["matched_rgb"]
        # Top-left 2x2 should now be blue (0, 0, 255)
        expected_blue = np.full((2, 2, 3), [0, 0, 255], dtype=np.uint8)
        np.testing.assert_array_equal(matched[:2, :2], expected_blue)
        # Rest should remain green
        expected_green = np.full((2, 4, 3), [0, 255, 0], dtype=np.uint8)
        np.testing.assert_array_equal(matched[2:, :], expected_green)

    def test_region_replace_selection_response_carries_authoritative_content_revision(self) -> None:
        sid = _create_session_with_region()
        data = _test_store.get(sid)
        assert data is not None
        cache = data["preview_cache"]
        cache["target_w"] = 4
        cache["target_width_mm"] = 40.0
        data["visible_region_cache_generation"] = 3
        component_cache = build_visible_region_component_cache(cache, generation=3)
        _test_store.put(sid, "visible_region_component_cache", component_cache)
        selection_mask = np.zeros((4, 4), dtype=bool)
        selection_mask[:2, :2] = True
        persist_selection_mask(sid, _test_store, data, selection_mask, content_generation=3)

        response = client.post(
            "/api/convert/region-replace",
            json={
                "session_id": sid,
                "replacement_color": "#0000ff",
                "selection_revision": 1,
            },
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["selection"]["selection_revision"] == 1
        assert body["selection"]["content_revision"] == data["visible_region_cache_generation"]
        assert body["selection"]["selected_pixel_count"] == 4
        assert body["selection"]["selected_color_hexes"] == ["#0000ff"]

    def test_region_replace_no_region_returns_409(self) -> None:
        """Calling region-replace without prior region-detect returns 409.
        未先调用 region-detect 就调用 region-replace 返回 409。
        """
        sid = _test_store.create()
        matched = np.zeros((4, 4, 3), dtype=np.uint8)
        matched[:] = [255, 0, 0]
        _test_store.put(sid, "preview_cache", {"matched_rgb": matched})
        # No selected_region_mask set

        response = client.post(
            "/api/convert/region-replace",
            json={
                "session_id": sid,
                "replacement_color": "#0000ff",
            },
        )
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert "POST" not in detail
        assert "/api/convert" not in detail
        assert "region-detect" not in detail
        assert "region" in detail.lower()


# =========================================================================
# Task 5.9: reset-replacements restores original_matched_rgb
# =========================================================================


class TestResetReplacementsRestoresOriginal:
    """Verify reset-replacements endpoint restores matched_rgb from original.
    验证 reset-replacements 端点从 original_matched_rgb 恢复 matched_rgb。

    **Validates: Requirements 4.3, 4.4**
    """

    @pytest.fixture(autouse=True)
    def _disable_async_glb(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Prevent background GLB tasks from racing the immediate reset call."""
        monkeypatch.setattr(replace_router, "schedule_glb_build", lambda *args, **kwargs: None)

    def test_reset_restores_matched_rgb(self) -> None:
        """After region-replace + reset, matched_rgb equals original.
        执行 region-replace 后再 reset，matched_rgb 恢复为原始值。
        """
        sid = _create_session_with_region()
        original = _test_store.get(sid)["original_matched_rgb"].copy()

        # Perform a region replacement (modifies matched_rgb)
        client.post(
            "/api/convert/region-replace",
            json={
                "session_id": sid,
                "replacement_color": "#0000ff",
            },
        )

        # Verify matched_rgb was modified
        data = _test_store.get(sid)
        cache = data["preview_cache"]
        assert not np.array_equal(cache["matched_rgb"], original)

        # Reset replacements
        response = client.post(
            "/api/convert/reset-replacements",
            json={"session_id": sid},
        )
        assert response.status_code == 200

        # Verify matched_rgb is restored to original
        data = _test_store.get(sid)
        cache = data["preview_cache"]
        np.testing.assert_array_equal(cache["matched_rgb"], original)

    def test_reset_returns_preview_url(self) -> None:
        """Reset response contains a valid preview_url.
        重置响应包含有效的 preview_url。
        """
        sid = _create_session_with_region()
        response = client.post(
            "/api/convert/reset-replacements",
            json={"session_id": sid},
        )
        body = response.json()
        assert body["status"] == "ok"
        assert body["preview_url"].startswith("/api/files/")

    def test_reset_clears_replacement_regions(self) -> None:
        """Reset clears replacement_regions to empty list.
        重置后 replacement_regions 清空为空列表。
        """
        sid = _create_session_with_region()

        # Add a replacement via replace-color
        replace_resp = client.post(
            "/api/convert/replace-color",
            json={
                "session_id": sid,
                "selected_color": "#ff0000",
                "replacement_color": "#0000ff",
            },
        )
        assert replace_resp.status_code == 200, replace_resp.text
        data = _test_store.get(sid)
        assert len(data["replacement_regions"]) > 0

        # Reset
        reset_resp = client.post(
            "/api/convert/reset-replacements",
            json={"session_id": sid},
        )
        assert reset_resp.status_code == 200, reset_resp.text
        data = _test_store.get(sid)
        assert data["replacement_regions"] == []

    def test_reset_clears_replacement_history(self) -> None:
        """Reset clears replacement_history to empty list.
        重置后 replacement_history 清空为空列表。
        """
        sid = _create_session_with_region()

        # Add a replacement to create history
        replace_resp = client.post(
            "/api/convert/replace-color",
            json={
                "session_id": sid,
                "selected_color": "#ff0000",
                "replacement_color": "#0000ff",
            },
        )
        assert replace_resp.status_code == 200, replace_resp.text
        data = _test_store.get(sid)
        # The unified replacement history lives in undo/redo checkpoint stacks,
        # not a legacy linear "replacement_history" field. The undo stack must
        # grow after the replace.
        assert len(data.get("replacement_undo_stack", [])) > 0

        # Reset
        reset_resp = client.post(
            "/api/convert/reset-replacements",
            json={"session_id": sid},
        )
        assert reset_resp.status_code == 200, reset_resp.text
        data = _test_store.get(sid)
        # Reset itself is checkpointed, so the undo stack is still non-empty —
        # "clear replacements" is a reversible content action, not a wipe.
        assert len(data.get("replacement_undo_stack", [])) > 0
        assert data["replacement_regions"] == []

    def test_reset_clears_recipe_overrides_and_global_replacement_base(self) -> None:
        """Clear remaps is a full replacement reset, including recipes.
        清空替换会完整清理颜色替换、自定义配方和全局换色基线。
        """
        sid = _create_session_with_region()
        matched = _test_store.get(sid)["preview_cache"]["matched_rgb"]
        _test_store.put(sid, "recipe_overrides", [{"region_id": "r1", "recipe": [0]}])
        _test_store.put(sid, "recipe_override_count", 1)
        _test_store.put(sid, "global_replacement_base_matched_rgb", matched.copy())
        _test_store.put(
            sid,
            "global_replacement_base_material_matrix",
            np.zeros((*matched.shape[:2], 2), dtype=np.int16),
        )

        response = client.post(
            "/api/convert/reset-replacements",
            json={"session_id": sid},
        )

        assert response.status_code == 200, response.text
        data = _test_store.get(sid)
        assert data["recipe_overrides"] == []
        assert data["recipe_override_count"] == 0
        assert data["global_replacement_base_matched_rgb"] is None
        assert data["global_replacement_base_material_matrix"] is None

    def test_reset_without_original_uses_current(self) -> None:
        """When no original_matched_rgb saved, reset uses current cache.
        当没有保存 original_matched_rgb 时，重置使用当前缓存。
        """
        sid = _test_store.create()
        matched = np.zeros((4, 4, 3), dtype=np.uint8)
        matched[:] = [128, 128, 128]
        _test_store.put(sid, "preview_cache", {
            "matched_rgb": matched,
            "quantized_image": matched.copy(),
            "mask_solid": np.ones((4, 4), dtype=bool),
        })
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "replacement_history", [])
        # Intentionally NOT setting original_matched_rgb

        response = client.post(
            "/api/convert/reset-replacements",
            json={"session_id": sid},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
