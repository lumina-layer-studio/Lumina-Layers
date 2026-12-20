"""Unit tests for POST /api/convert/upload-heightmap endpoint.

Validates:
- Valid image upload returns 200 with color_height_map and thumbnail_url (Requirement 8.1, 8.2)
- Invalid file format returns 422 (Requirement 8.3)
- Aspect ratio mismatch produces warnings (Requirement 8.3)
- Missing session requires a new preview (409)
- Missing preview_cache returns 409
"""

from __future__ import annotations

import io
from pathlib import Path
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from api.app import app
from api.dependencies import get_session_store, get_file_registry
from api.preview_cache_artifacts import externalize_preview_cache
from api.session_store import SessionStore
from api.file_registry import FileRegistry

# Isolated store/registry per test module
_test_store: SessionStore = SessionStore(ttl=1800)
_test_registry: FileRegistry = FileRegistry()


def _apply_test_overrides() -> None:
    """Apply this module's dependency overrides to shared app."""
    app.dependency_overrides[get_session_store] = lambda: _test_store
    app.dependency_overrides[get_file_registry] = lambda: _test_registry


@pytest.fixture(autouse=True)
def _isolate_dependency_overrides():
    """Ensure per-test override isolation against cross-module pollution."""
    _apply_test_overrides()
    yield
    app.dependency_overrides.pop(get_session_store, None)
    app.dependency_overrides.pop(get_file_registry, None)


client: TestClient = TestClient(app)


def _make_grayscale_png(width: int = 100, height: int = 100) -> io.BytesIO:
    """Create a grayscale PNG image buffer with a gradient."""
    arr = np.linspace(0, 255, width * height, dtype=np.uint8).reshape(height, width)
    img = Image.fromarray(arr, mode="L")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _make_rgb_png(width: int = 100, height: int = 100) -> io.BytesIO:
    """Create a simple RGB PNG image buffer."""
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    arr[:, :, 0] = 128  # red channel
    img = Image.fromarray(arr, mode="RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _make_text_file() -> io.BytesIO:
    """Create a plain text file buffer (invalid image format)."""
    buf = io.BytesIO(b"this is not an image file at all")
    buf.seek(0)
    return buf


def _setup_session_with_preview(
    store: SessionStore,
    target_w: int = 100,
    target_h: int = 100,
) -> str:
    """Create a session with preview_cache containing matched_rgb and palette."""
    session_id = store.create()

    matched_rgb = np.zeros((target_h, target_w, 3), dtype=np.uint8)
    # Top half red, bottom half green
    matched_rgb[: target_h // 2, :, :] = [255, 0, 0]
    matched_rgb[target_h // 2 :, :, :] = [0, 255, 0]

    mask_solid = np.ones((target_h, target_w), dtype=bool)

    red_count = (target_h // 2) * target_w
    green_count = (target_h - target_h // 2) * target_w
    total = red_count + green_count

    palette = [
        {
            "hex": "#ff0000",
            "color": (255, 0, 0),
            "count": red_count,
            "percentage": round(red_count / total * 100, 1),
        },
        {
            "hex": "#00ff00",
            "color": (0, 255, 0),
            "count": green_count,
            "percentage": round(green_count / total * 100, 1),
        },
    ]

    cache = {
        "target_w": target_w,
        "target_h": target_h,
        "target_width_mm": 60.0,
        "matched_rgb": matched_rgb,
        "mask_solid": mask_solid,
        "color_palette": palette,
    }
    store.put(session_id, "preview_cache", cache)
    return session_id


def _delete_externalized_preview_cache_field(
    store: SessionStore,
    session_id: str,
    tmp_path: Path,
    field_name: str,
) -> Path:
    session_data = store.get(session_id)
    cache_ref = externalize_preview_cache(
        session_id,
        store,
        session_data["preview_cache"],
        root_dir=tmp_path,
    )
    store.put(session_id, "preview_cache", cache_ref)
    field_path = Path(cache_ref["fields"][field_name]["path"])
    assert field_path.exists()
    field_path.unlink()
    assert not field_path.exists()
    return field_path


# =========================================================================
# 1. Valid grayscale PNG upload returns 200 - Requirement 8.1, 8.2
# =========================================================================


class TestValidHeightmapUpload:
    """Verify valid heightmap upload returns 200 with expected fields."""

    @pytest.mark.parametrize("step", [0.04, 0.08])
    def test_transparent_pixels_and_absent_colors_do_not_raise_relief(self, step: float) -> None:
        session_id = _setup_session_with_preview(_test_store, 2, 2)
        _test_store.put(session_id, "material_source", "material_archive")
        _test_store.put(session_id, "material_layer_height_mm", step)
        cache = _test_store.get(session_id)["preview_cache"]
        cache["mask_solid"][0, 1] = False
        cache["color_palette"].append({"hex": "#FFFFFF", "color": (255, 255, 255)})
        pixels = np.array([[0, 255], [255, 255]], dtype=np.uint8)
        buf = io.BytesIO()
        Image.fromarray(pixels).save(buf, format="PNG")

        response = client.post(
            "/api/convert/upload-heightmap",
            files={"heightmap": ("heightmap.png", buf.getvalue(), "image/png")},
            data={"session_id": session_id, "max_relief_height": "2.0"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["color_height_map"] == {
            "ff0000": step, "00ff00": 2.0, "ffffff": step,
        }
        assert _test_store.get(session_id)["heightmap_color_height_map"] == (
            response.json()["color_height_map"]
        )

    def test_uint16_png_preserves_thumbnail_cache_and_color_heights(self) -> None:
        session_id = _setup_session_with_preview(_test_store)
        pixels = np.empty((100, 100), dtype=np.uint16)
        pixels[:50] = 16384
        pixels[50:] = 49152
        buf = io.BytesIO()
        Image.fromarray(pixels).save(buf, format="PNG")
        response = client.post(
            "/api/convert/upload-heightmap",
            files={"heightmap": ("heightmap16.png", buf.getvalue(), "image/png")},
            data={"session_id": session_id, "max_relief_height": "3.0"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["color_height_map"]["ff0000"] == pytest.approx(
            0.08 + 64 / 255 * 2.92, abs=1e-4,
        )
        assert body["color_height_map"]["00ff00"] == pytest.approx(
            0.08 + 191 / 255 * 2.92, abs=1e-4,
        )
        expected = np.where(pixels < 32768, 64, 191).astype(np.uint8)
        np.testing.assert_array_equal(
            _test_store.get(session_id)["heightmap_grayscale"], expected,
        )
        thumbnail = client.get(body["thumbnail_url"])
        assert thumbnail.status_code == 200
        np.testing.assert_array_equal(
            np.array(Image.open(io.BytesIO(thumbnail.content))), expected,
        )

    def test_valid_grayscale_png_returns_200(self) -> None:
        session_id = _setup_session_with_preview(_test_store)
        buf = _make_grayscale_png(100, 100)

        response = client.post(
            "/api/convert/upload-heightmap",
            files={"heightmap": ("heightmap.png", buf, "image/png")},
            data={"session_id": session_id, "max_relief_height": "2.0"},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert "color_height_map" in body
        assert isinstance(body["color_height_map"], dict)
        assert len(body["color_height_map"]) == 2
        assert "ff0000" in body["color_height_map"]
        assert "00ff00" in body["color_height_map"]

        # Heights must be within [LAYER_HEIGHT, max_relief_height]
        for hex_key, height in body["color_height_map"].items():
            assert 0.08 <= height <= 2.0, f"Height {height} out of range for {hex_key}"

        # The heightmap runs from black at the top to white at the bottom.
        # White must therefore produce the higher relief region.
        assert body["color_height_map"]["ff0000"] < body["color_height_map"]["00ff00"]

        assert "thumbnail_url" in body
        assert "original_size" in body
        assert body["original_size"] == [100, 100]

    def test_valid_rgb_png_returns_200(self) -> None:
        """RGB images should also be accepted (converted to grayscale internally)."""
        session_id = _setup_session_with_preview(_test_store)
        buf = _make_rgb_png(100, 100)

        response = client.post(
            "/api/convert/upload-heightmap",
            files={"heightmap": ("heightmap.png", buf, "image/png")},
            data={"session_id": session_id},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert len(body["color_height_map"]) == 2

    def test_artifact_preview_cache_avoids_common_full_hydrate(self, tmp_path) -> None:
        session_id = _setup_session_with_preview(_test_store)
        session_data = _test_store.get(session_id)
        cache_ref = externalize_preview_cache(
            session_id,
            _test_store,
            session_data["preview_cache"],
            root_dir=tmp_path,
        )
        _test_store.put(session_id, "preview_cache", cache_ref)
        buf = _make_grayscale_png(100, 100)

        from unittest.mock import patch

        with patch(
            "api.routers.converter.common.hydrate_preview_cache",
            side_effect=AssertionError("heightmap must not fully hydrate artifact cache"),
        ):
            response = client.post(
                "/api/convert/upload-heightmap",
                files={"heightmap": ("heightmap.png", buf, "image/png")},
                data={"session_id": session_id, "max_relief_height": "2.0"},
            )

        assert response.status_code == 200, response.text
        assert set(response.json()["color_height_map"]) == {"ff0000", "00ff00"}

    def test_stale_artifact_preview_cache_returns_repreview_error(
        self,
        tmp_path: Path,
    ) -> None:
        session_id = _setup_session_with_preview(_test_store)
        stale_path = _delete_externalized_preview_cache_field(
            _test_store,
            session_id,
            tmp_path,
            "matched_rgb",
        )
        buf = _make_grayscale_png(100, 100)

        response = client.post(
            "/api/convert/upload-heightmap",
            files={"heightmap": ("heightmap.png", buf, "image/png")},
            data={"session_id": session_id, "max_relief_height": "2.0"},
        )

        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["code"] == "preview_session_expired"
        assert detail["action"] == "rerun_preview"
        assert detail["recoverable"] is True
        assert str(stale_path) not in str(detail)
        session_data = _test_store.get(session_id)
        assert "heightmap_grayscale" not in session_data
        assert "heightmap_original_size" not in session_data
        assert "heightmap_color_height_map" not in session_data


# =========================================================================
# 2. Invalid file format returns 422 - Requirement 8.3
# =========================================================================


class TestInvalidFormatReturns422:
    """Verify non-image file upload returns HTTP 422."""

    def test_text_file_returns_422(self) -> None:
        session_id = _setup_session_with_preview(_test_store)
        buf = _make_text_file()

        response = client.post(
            "/api/convert/upload-heightmap",
            files={"heightmap": ("notes.txt", buf, "text/plain")},
            data={"session_id": session_id},
        )

        assert response.status_code == 422
        body = response.json()
        assert "detail" in body


# =========================================================================
# 3. Aspect ratio mismatch warning - Requirement 8.3
# =========================================================================


class TestAspectRatioWarning:
    """Verify aspect ratio mismatch produces warnings in response."""

    def test_mismatched_aspect_ratio_returns_warning(self) -> None:
        """Upload 200x100 heightmap for 100x100 target -> >20% deviation."""
        session_id = _setup_session_with_preview(_test_store, target_w=100, target_h=100)
        # Heightmap is 200x100 (ratio 2.0), target is 100x100 (ratio 1.0)
        buf = _make_grayscale_png(width=200, height=100)

        response = client.post(
            "/api/convert/upload-heightmap",
            files={"heightmap": ("wide.png", buf, "image/png")},
            data={"session_id": session_id},
        )

        assert response.status_code == 200
        body = response.json()
        assert len(body["warnings"]) > 0
        # Warning should mention aspect ratio deviation
        assert any(isinstance(w, str) and w for w in body["warnings"])

    def test_matching_aspect_ratio_no_warning(self) -> None:
        """Upload 100x100 heightmap for 100x100 target -> no warning."""
        session_id = _setup_session_with_preview(_test_store, target_w=100, target_h=100)
        buf = _make_grayscale_png(width=100, height=100)

        response = client.post(
            "/api/convert/upload-heightmap",
            files={"heightmap": ("square.png", buf, "image/png")},
            data={"session_id": session_id},
        )

        assert response.status_code == 200
        body = response.json()
        assert len(body["warnings"]) == 0


# =========================================================================
# 4. Missing session requires a new preview (409)
# =========================================================================


class TestExpiredPreviewSession:
    """An unknown session requires a fresh preview."""

    def test_unknown_session_requires_preview(self) -> None:
        buf = _make_grayscale_png()

        response = client.post(
            "/api/convert/upload-heightmap",
            files={"heightmap": ("hm.png", buf, "image/png")},
            data={"session_id": "nonexistent-session-id"},
        )

        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "preview_session_expired"
        assert response.json()["detail"]["action"] == "rerun_preview"


# =========================================================================
# 5. Missing preview_cache returns 409
# =========================================================================


class TestMissingPreviewCacheReturns409:
    """Verify session without preview_cache returns HTTP 409."""

    def test_no_preview_cache_returns_409(self) -> None:
        # Create session but do NOT add preview_cache
        session_id = _test_store.create()
        buf = _make_grayscale_png()

        response = client.post(
            "/api/convert/upload-heightmap",
            files={"heightmap": ("hm.png", buf, "image/png")},
            data={"session_id": session_id},
        )

        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "preview_session_expired"


class TestDependencyOverrideIsolation:
    """Regression: external override tampering should not break this module."""

    def test_upload_still_works_after_override_tamper(self) -> None:
        # Simulate another module mutating shared app overrides.
        app.dependency_overrides[get_session_store] = lambda: SessionStore(ttl=1)
        app.dependency_overrides[get_file_registry] = lambda: FileRegistry()

        # Re-apply this module's contract and verify endpoint remains reachable.
        _apply_test_overrides()
        session_id = _setup_session_with_preview(_test_store)
        buf = _make_grayscale_png(100, 100)

        response = client.post(
            "/api/convert/upload-heightmap",
            files={"heightmap": ("heightmap.png", buf, "image/png")},
            data={"session_id": session_id},
        )

        assert response.status_code == 200, response.text
        # The result landed in this module's store, not the tampered one.
        assert _test_store.get(session_id)["heightmap_color_height_map"] == (
            response.json()["color_height_map"]
        )
