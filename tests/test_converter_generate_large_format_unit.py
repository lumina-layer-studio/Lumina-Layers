"""Large-format generate routing: dimensions, SVG native versus raster tiling,
SVG fallback tiles that match the full resvg viewport, and input validation
before any tile work starts.
"""

from __future__ import annotations

from concurrent.futures.process import BrokenProcessPool
import inspect
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
import numpy as np
from PIL import Image
import pytest

from api.file_registry import FileRegistry
from api.preview_cache_artifacts import externalize_preview_cache
from api.routers.converter.generate import _generate_large_format_raster
from api.routers.converter.generate import _rasterize_svg_fallback_tile
from api.routers.converter.generate import LARGE_FORMAT_GENERATION_FAILED_DETAIL
from api.routers.converter.generate import _normalize_recipe_overrides
from api.routers.converter.generate import _resolve_large_format_shared_params
from api.routers.converter.generate import _resolve_large_format_source_basename
from api.schemas.converter import LargeFormatConvertGenerateRequest, ModelingMode
from api.session_store import SessionStore
from api.worker_pool import WorkerPoolManager
from core.pipeline.processing_ops.svg_rasterizer import rasterize_svg
from tests.structured_error_assertions import assert_internal_error

from helpers_converter_generate import (
    _create_raster_large_format_session,
    _create_session_with_preview_and_files,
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


@pytest.mark.asyncio
@pytest.mark.parametrize("pixels, total, tile", [
    ((10, 10), (10.0, 10.0), (10.0, 10.0)),
    ((720, 1280), (148.0, 263.1), (150.0, 263.0)),
])
async def test_large_format_raster_forwards_embedded_tile_warning(tmp_path, pixels, total, tile) -> None:
    image_path = tmp_path / "source.png"
    lut_path = tmp_path / "source.npy"
    tile_path = tmp_path / "tile.3mf"
    source = Image.frombytes("L", pixels, bytes(i % 251 for i in range(pixels[0] * pixels[1])))
    source.save(image_path)
    lut_path.write_bytes(b"lut")
    tile_path.write_bytes(b"3mf")
    store = SessionStore(ttl=1800)
    registry = FileRegistry()
    pool = MagicMock(spec=WorkerPoolManager)
    async def generate_tile(worker, path, lut, params):
        with Image.open(path) as cropped:
            assert cropped.size == source.size
            assert cropped.tobytes() == source.tobytes()
        return {"threemf_path": str(tile_path), "glb_path": None, "status_msg": "ok"}

    pool.submit = AsyncMock(side_effect=generate_tile)
    request = LargeFormatConvertGenerateRequest(
        lut_name="test_lut",
        modeling_mode=ModelingMode.HIGH_FIDELITY,
    )
    warning_code = "wipe_tower_manual_adjustment_required"
    try:
        with patch(
            "api.routers.converter.generate.read_export_warnings",
            return_value=[warning_code],
        ):
            result = await _generate_large_format_raster(
                image_path=str(image_path),
                lut_path=str(lut_path),
                source_basename="source",
                recipe_overrides=None,
                recipe_override_masks_path=None,
                material_matrix_path=None,
                total_width_mm=total[0],
                total_height_mm=total[1],
                tile_width_mm=tile[0],
                tile_height_mm=tile[1],
                request=request,
                session_data={},
                sid="warning-session",
                store=store,
                registry=registry,
                pool=pool,
            )
        assert result["grid_cols"] == result["grid_rows"] == result["tile_count"] == 1
        assert result["warnings"] == [warning_code]
    finally:
        store.clear_all()
        registry.clear_all()


@pytest.mark.asyncio
async def test_large_format_raster_memory_error_cancels_pending_tiles(tmp_path) -> None:
    """A tile OOM keeps the original error and cancels unconsumed work."""

    class _Awaitable:
        def __init__(self, value=None, error: BaseException | None = None):
            self.value = value
            self.error = error
            self.cancelled = False

        def cancel(self):
            self.cancelled = True
            return True

        def __await__(self):
            async def _resolve():
                if self.error is not None:
                    raise self.error
                return self.value

            return _resolve().__await__()

    image_path = tmp_path / "source.png"
    lut_path = tmp_path / "source.npy"
    first_tile = tmp_path / "first.3mf"
    Image.fromarray(np.zeros((10, 30, 3), dtype=np.uint8)).save(image_path)
    lut_path.write_bytes(b"lut")
    first_tile.write_bytes(b"3mf")
    first = _Awaitable({"threemf_path": str(first_tile), "glb_path": None, "status_msg": "ok"})
    failing = _Awaitable(error=MemoryError("injected large-format OOM"))
    pending = _Awaitable({"threemf_path": None, "glb_path": None, "status_msg": "pending"})
    pool = MagicMock(spec=WorkerPoolManager)
    pool.submit = MagicMock(side_effect=[first, failing, pending])
    store = SessionStore(ttl=1800)
    registry = FileRegistry()
    request = LargeFormatConvertGenerateRequest(
        lut_name="test_lut",
        modeling_mode=ModelingMode.HIGH_FIDELITY,
    )
    try:
        with pytest.raises(MemoryError, match="injected large-format OOM"):
            await _generate_large_format_raster(
                image_path=str(image_path),
                lut_path=str(lut_path),
                source_basename="source",
                recipe_overrides=None,
                recipe_override_masks_path=None,
                material_matrix_path=None,
                total_width_mm=30.0,
                total_height_mm=10.0,
                tile_width_mm=10.0,
                tile_height_mm=10.0,
                request=request,
                session_data={},
                sid="oom-session",
                store=store,
                registry=registry,
                pool=pool,
            )
        assert pending.cancelled is True
        assert pool.submit.call_count == 3
        assert not first_tile.exists()
    finally:
        store.clear_all()
        registry.clear_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("enable_cloisonne", [False, True])
async def test_large_format_svg_uses_crisp_colors_without_changing_cloisonne(
    enable_cloisonne: bool,
) -> None:
    class RasterizationReached(Exception):
        pass

    request = SimpleNamespace(modeling_mode=ModelingMode.HIGH_FIDELITY,
                              svg_pixels_per_mm=20.0, enable_cloisonne=enable_cloisonne)
    with (
        patch("api.routers.converter.generate.rasterize_svg",
              side_effect=RasterizationReached) as ordinary,
        patch("core.cloisonne.rasterize_cloisonne_svg",
              side_effect=RasterizationReached) as cloisonne,
        pytest.raises(RasterizationReached),
    ):
        await _generate_large_format_raster(
            image_path="source.svg", lut_path="unused.npy", source_basename="source",
            recipe_overrides=None, recipe_override_masks_path=None,
            material_matrix_path=None, total_width_mm=300.0, total_height_mm=150.0,
            tile_width_mm=150.0, tile_height_mm=150.0, request=request,
            session_data={}, sid="unused", store=_test_store, registry=_test_registry,
            pool=_mock_pool,
        )
    if enable_cloisonne:
        ordinary.assert_not_called()
        cloisonne.assert_called_once_with("source.svg", 300.0, 20.0)
    else:
        cloisonne.assert_not_called()
        ordinary.assert_called_once_with(
            "source.svg", 300.0, pixels_per_mm=20.0, anti_alias=False, _cache_result=False,
        )


def test_svg_fallback_rasterizes_one_global_tile_without_full_canvas(tmp_path) -> None:
    svg_path = tmp_path / "source.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50" '
        'width="100" height="50"><rect width="100" height="50" fill="red"/></svg>',
        encoding="utf-8",
    )
    captured: dict[str, object] = {}

    def _fake_rasterize(path, target_width_mm, **kwargs):
        captured.update(path=path, target_width_mm=target_width_mm, kwargs=kwargs)
        return np.zeros((20, 40, 4), dtype=np.uint8)

    with patch(
        "api.routers.converter.generate.rasterize_svg",
        side_effect=_fake_rasterize,
    ):
        tile_path = _rasterize_svg_fallback_tile(
            svg_path=str(svg_path),
            total_width_mm=100.0,
            total_height_mm=50.0,
            x0_mm=50.0,
            y0_mm=0.0,
            x1_mm=100.0,
            y1_mm=50.0,
            pixels_per_mm=10.0,
        )

    try:
        assert captured["target_width_mm"] == 50.0
        assert captured["kwargs"]["crop_to_content"] is False
        assert captured["kwargs"]["anti_alias"] is False
        assert captured["kwargs"]["_cache_result"] is False
        with Image.open(tile_path) as rendered:
            assert rendered.size == (40, 20)
    finally:
        Path(tile_path).unlink(missing_ok=True)


def test_svg_fallback_preserves_percentage_viewport_across_tiles(tmp_path) -> None:
    """The real resvg path crops a full SVG viewport, not a re-laid-out root."""

    svg_path = tmp_path / "percentage-layout.svg"
    svg_path.write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">
  <defs><filter id="blur"><feGaussianBlur stdDeviation="0.1"/></filter></defs>
  <g filter="url(#blur)">
    <rect width="100%" height="100%" fill="red"/>
    <rect x="50%" width="50%" height="100%" fill="blue"/>
  </g>
</svg>""",
        encoding="utf-8",
    )

    tile_paths: list[str] = []
    try:
        for x0_mm, x1_mm in ((0.0, 50.0), (50.0, 100.0)):
            tile_path = _rasterize_svg_fallback_tile(
                svg_path=str(svg_path),
                total_width_mm=100.0,
                total_height_mm=100.0,
                x0_mm=x0_mm,
                y0_mm=0.0,
                x1_mm=x1_mm,
                y1_mm=100.0,
                pixels_per_mm=4.0,
            )
            tile_paths.append(tile_path)

        with Image.open(tile_paths[0]) as left_image, Image.open(tile_paths[1]) as right_image:
            left_rgb = np.asarray(left_image.convert("RGB"), dtype=np.float32).mean(axis=(0, 1))
            right_rgb = np.asarray(right_image.convert("RGB"), dtype=np.float32).mean(axis=(0, 1))

        assert left_rgb[0] > 240 and left_rgb[2] < 10
        assert right_rgb[2] > 240 and right_rgb[0] < 10
    finally:
        for tile_path in tile_paths:
            Path(tile_path).unlink(missing_ok=True)


@pytest.mark.parametrize(
    ("viewport_width", "viewport_height", "preserve_aspect_ratio"),
    ((100, 100, None), (200, 100, None), (200, 100, "none")),
)
def test_svg_fallback_tiles_match_full_resvg_viewport_crop(
    tmp_path,
    viewport_width: int,
    viewport_height: int,
    preserve_aspect_ratio: str | None,
) -> None:
    """Windowed fallback pixels match cropping the same full resvg canvas."""

    preserve_attribute = (
        f' preserveAspectRatio="{preserve_aspect_ratio}"'
        if preserve_aspect_ratio is not None
        else ""
    )
    svg_path = tmp_path / "viewport-reference.svg"
    svg_path.write_text(
        f'''<svg xmlns="http://www.w3.org/2000/svg" width="{viewport_width}"
height="{viewport_height}" viewBox="0 0 100 100"{preserve_attribute}>
  <defs><clipPath id="canvas"><rect width="100" height="100"/></clipPath></defs>
  <g clip-path="url(#canvas)">
    <rect width="100%" height="100%" fill="red"/>
    <rect x="50%" width="50%" height="100%" fill="blue"/>
  </g>
</svg>''',
        encoding="utf-8",
    )
    density = 4.0
    full = rasterize_svg(
        str(svg_path),
        float(viewport_width),
        pixels_per_mm=density,
        crop_to_content=False,
        anti_alias=False,
        _min_quality_px=1,
        _cache_result=False,
    )

    tile_paths: list[str] = []
    try:
        tile_width_mm = viewport_width / 2.0
        for x0_mm, x1_mm in ((0.0, tile_width_mm), (tile_width_mm, viewport_width)):
            tile_path = _rasterize_svg_fallback_tile(
                svg_path=str(svg_path),
                total_width_mm=float(viewport_width),
                total_height_mm=float(viewport_height),
                x0_mm=x0_mm,
                y0_mm=0.0,
                x1_mm=x1_mm,
                y1_mm=float(viewport_height),
                pixels_per_mm=density,
            )
            tile_paths.append(tile_path)

            with Image.open(tile_path) as tile_image:
                actual = np.asarray(tile_image.convert("RGBA"))
            px_x0 = int(round(x0_mm / viewport_width * full.shape[1]))
            px_x1 = int(round(x1_mm / viewport_width * full.shape[1]))
            expected = full[:, px_x0:px_x1]
            np.testing.assert_array_equal(actual, expected)
    finally:
        for tile_path in tile_paths:
            Path(tile_path).unlink(missing_ok=True)


def test_svg_fallback_physical_units_match_full_resvg_viewport_crop(tmp_path) -> None:
    """Physical SVG lengths use the same CSS-pixel viewport as the full render."""

    svg_path = tmp_path / "physical-unit-fallback.svg"
    svg_path.write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="100mm">
  <defs><filter id="blur"><feGaussianBlur stdDeviation="0.1"/></filter></defs>
  <g filter="url(#blur)">
    <rect width="100%" height="100%" fill="red"/>
    <rect x="50mm" width="50mm" height="100mm" fill="blue"/>
  </g>
</svg>""",
        encoding="utf-8",
    )
    full = rasterize_svg(
        str(svg_path),
        100.0,
        pixels_per_mm=4.0,
        crop_to_content=False,
        anti_alias=False,
        _min_quality_px=1,
        _cache_result=False,
    )
    tile_paths: list[str] = []
    try:
        for x0_mm, x1_mm in ((0.0, 50.0), (50.0, 100.0)):
            tile_path = _rasterize_svg_fallback_tile(
                svg_path=str(svg_path),
                total_width_mm=100.0,
                total_height_mm=100.0,
                x0_mm=x0_mm,
                y0_mm=0.0,
                x1_mm=x1_mm,
                y1_mm=100.0,
                pixels_per_mm=4.0,
            )
            tile_paths.append(tile_path)
            with Image.open(tile_path) as tile_image:
                actual = np.asarray(tile_image.convert("RGBA"))
            px_x0 = int(round(x0_mm / 100.0 * full.shape[1]))
            px_x1 = int(round(x1_mm / 100.0 * full.shape[1]))
            expected = full[:, px_x0:px_x1]
            # Physical-unit conversion can round one CSS pixel differently
            # between the full and windowed resvg calls; geometry and color
            # must still match within that one-channel rounding unit.
            assert np.max(np.abs(actual.astype(np.int16) - expected.astype(np.int16))) <= 1
    finally:
        for tile_path in tile_paths:
            Path(tile_path).unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_svg_fallback_heightmap_uses_independent_global_y_coordinates(tmp_path) -> None:
    """Fallback tiles must receive the corresponding upper/lower heightmap rows."""

    class _Completed:
        def __init__(self, value: dict[str, object]) -> None:
            self.value = value

        def __await__(self):
            async def _resolve():
                return self.value

            return _resolve().__await__()

    svg_path = tmp_path / "heightmap-source.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" '
        'viewBox="0 0 100 100"><rect width="100%" height="100%" fill="red"/></svg>',
        encoding="utf-8",
    )
    lut_path = tmp_path / "lut.npy"
    lut_path.write_bytes(b"lut")
    heightmap = np.zeros((100, 100), dtype=np.uint8)
    heightmap[:50, :] = 64
    heightmap[50:, :] = 192

    sampled: list[tuple[tuple[int, int], float]] = []
    tile_paths: list[Path] = []

    def _submit(_worker, _image_path, _lut_path, tile_params):
        with Image.open(tile_params["heightmap_path"]) as tile_heightmap:
            sampled.append(
                (
                    tile_heightmap.size,
                    float(np.asarray(tile_heightmap).mean()),
                )
            )
        output_path = tmp_path / f"tile-{len(tile_paths)}.3mf"
        output_path.write_bytes(b"3mf")
        tile_paths.append(output_path)
        return _Completed(
            {
                "threemf_path": str(output_path),
                "glb_path": None,
                "status_msg": "ok",
            }
        )

    pool = MagicMock(spec=WorkerPoolManager)
    pool.submit = MagicMock(side_effect=_submit)
    store = SessionStore(ttl=1800)
    registry = FileRegistry()
    request = LargeFormatConvertGenerateRequest(
        lut_name="test_lut",
        modeling_mode=ModelingMode.HIGH_FIDELITY,
        enable_relief=True,
        height_mode="heightmap",
    )

    try:
        result = await _generate_large_format_raster(
            image_path=None,
            svg_fallback_path=str(svg_path),
            lut_path=str(lut_path),
            source_basename="heightmap-source",
            recipe_overrides=None,
            recipe_override_masks_path=None,
            material_matrix_path=None,
            total_width_mm=100.0,
            total_height_mm=100.0,
            tile_width_mm=100.0,
            tile_height_mm=50.0,
            request=request,
            session_data={"heightmap_grayscale": heightmap},
            sid="heightmap-fallback-session",
            store=store,
            registry=registry,
            pool=pool,
        )

        assert result["tile_count"] == 2
        assert sampled == [((100, 50), 64.0), ((100, 50), 192.0)]
    finally:
        registry.clear_all()
        store.clear_all()
        for output_path in tile_paths:
            output_path.unlink(missing_ok=True)


def test_large_format_rejects_keychain_loop_before_dispatch() -> None:
    sid = _create_session_with_preview_and_files(_test_store)
    payload = _large_format_payload(
        sid,
        modeling_mode="high-fidelity",
        use_cached_matched_rgb=False,
        target_width_mm=60.0,
        target_height_mm=40.0,
        request_overrides={"add_loop": True},
    )
    try:
        with (
            patch("os.path.exists", return_value=True),
            patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value={
                    "status": "ok", "message": "generated", "tile_count": 1,
                    "grid_cols": 1, "grid_rows": 1, "download_url": "/api/files/tiles.zip",
                },
            ) as generate_tiles,
        ):
            response = client.post("/api/convert/generate-large-format", json=payload)

        assert response.status_code == 422, response.text
        detail = response.json()["detail"]
        assert "大画幅分块模式下不支持挂件环" in detail
        assert "does not support keychain loops" in detail
        assert "download_url" not in response.json()
        generate_tiles.assert_not_called()
    finally:
        _test_store.close(sid)


class TestLargeFormatFridgeMagnetValidation:
    """Verify unsupported fridge-magnet combinations fail deterministically."""

    def test_large_format_rejects_fridge_magnet_mode(self) -> None:
        sid: str = _create_session_with_preview_and_files(_test_store)

        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 80.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "test_lut",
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
                            "center_x_mm": 0.0,
                            "center_y_mm": 0.0,
                        }
                    ],
                },
            },
        }

        response = client.post("/api/convert/generate-large-format", json=payload)

        assert response.status_code == 422
        assert "fridge magnet" in response.json()["detail"].lower()


class TestLargeFormatDimensionsAndRouting:
    """Verify large-format ratio resolution and SVG routing behavior."""

    def test_large_format_source_basename_falls_back_to_image_path_when_session_value_missing(self) -> None:
        resolved = _resolve_large_format_source_basename({}, "/tmp/tmpabcd1234_poster-art.png")

        assert resolved == "poster-art"

    def test_large_format_source_basename_re_normalizes_unsafe_session_value(self) -> None:
        resolved = _resolve_large_format_source_basename(
            {"source_basename": " bad:name* "},
            "/tmp/ignored.png",
        )

        assert resolved == "bad_name"

    def test_large_format_inherits_dynamic_settings_before_helper(self) -> None:
        sid, _image_path, _lut_path = _create_raster_large_format_session(
            _test_store
        )
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "selected_materials", ["mat-a", "mat-b"])
        _test_store.put(sid, "material_layer_count", 10)
        _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
        _test_store.put(sid, "material_min_layer_count", 6)
        _test_store.put(sid, "material_max_layer_count", 8)
        _test_store.put(sid, "material_delta_e00_tolerance", 0.4)
        _test_store.put(sid, "recipe_overrides", [])

        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 60.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "__material_archive__",
                    "modeling_mode": "high-fidelity",
                    "target_width_mm": 90.0,
                },
            },
        }
        raster_response = {
            "status": "ok",
            "message": "raster",
            "download_url": "/api/files/raster",
            "tile_count": 4,
            "grid_cols": 2,
            "grid_rows": 2,
            "warnings": [],
        }

        with patch(
            "api.routers.converter.generate._generate_large_format_raster",
            return_value=raster_response,
        ) as raster_helper:
            response = client.post(
                "/api/convert/generate-large-format",
                json=payload,
            )

        assert response.status_code == 200, response.text
        assert raster_helper.call_args.kwargs["dynamic_material_settings"] == (
            True,
            6,
            8,
            0.4,
        )

    @pytest.mark.parametrize("surface_overlay_enabled", [True, False])
    def test_large_format_rejects_model_surface_overlay_before_tiling(
        self,
        surface_overlay_enabled: bool,
    ) -> None:
        """Overlay sessions must not be tiled as flat artwork at the ordinary width."""

        sid, image_path, lut_path = _create_raster_large_format_session(_test_store)
        _test_store.put(sid, "recipe_overrides", [])
        _test_store.put(sid, "selected_region_masks", {})
        if surface_overlay_enabled:
            _test_store.put(sid, "surface_overlay_enabled", True)
            _test_store.put(sid, "surface_model_path", image_path)
            _test_store.put(
                sid,
                "surface_footprint",
                {"bounds_width_mm": 960.0, "bounds_height_mm": 480.0},
            )
        payload = _large_format_payload(
            sid,
            modeling_mode="high-fidelity",
            use_cached_matched_rgb=False,
            target_width_mm=60.0,
            target_height_mm=40.0,
        )
        material_selection = MagicMock(return_value={"ready": True})

        try:
            with patch(
                "api.routers.converter.generate.require_material_selection",
                material_selection,
            ), patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=_large_format_success_response("raster"),
            ) as raster_helper, patch(
                "api.routers.converter.generate._generate_large_format_svg_native",
                return_value=_large_format_success_response("svg"),
            ) as svg_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=payload,
                )

            if surface_overlay_enabled:
                assert response.status_code == 422, response.text
                detail = response.json()["detail"]
                assert "model surface overlay" in detail
                assert "Turn off large-format mode or model surface overlay" in detail
                material_selection.assert_not_called()
                raster_helper.assert_not_called()
                svg_helper.assert_not_called()
            else:
                assert response.status_code == 200, response.text
                raster_helper.assert_called_once()
                assert raster_helper.call_args.kwargs["total_width_mm"] == 60.0
        finally:
            _test_store.close(sid)
            for path in (image_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_dynamic_mismatch_rejects_before_temp_preparation(
        self,
    ) -> None:
        from api.routers.converter.common import (
            _resolve_session_dynamic_material_settings,
        )

        sid, _image_path, _lut_path = _create_raster_large_format_session(
            _test_store
        )
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "selected_materials", ["mat-a", "mat-b"])
        _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
        _test_store.put(sid, "material_min_layer_count", 5)
        _test_store.put(sid, "material_max_layer_count", 8)
        _test_store.put(sid, "material_delta_e00_tolerance", 0.5)

        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 60.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "__material_archive__",
                    "modeling_mode": "high-fidelity",
                    "target_width_mm": 90.0,
                    "material_max_layer_count": 9,
                },
            },
        }

        async def _late_validate(**kwargs):
            _resolve_session_dynamic_material_settings(
                session_data=kwargs["session_data"],
                request=kwargs["request"],
                material_source="material_archive",
            )
            raise AssertionError("mismatch validation did not run")

        with (
            patch(
                "api.routers.converter.generate._prepare_recipe_override_worker_inputs",
                return_value=(None, None),
            ) as prepare_inputs,
            patch(
                "api.routers.converter.generate._generate_large_format_raster",
                side_effect=_late_validate,
            ) as raster_helper,
        ):
            response = client.post(
                "/api/convert/generate-large-format",
                json=payload,
            )

        assert response.status_code == 409
        assert response.json()["detail"]["code"] == (
            "dynamic_material_preview_mismatch"
        )
        prepare_inputs.assert_not_called()
        raster_helper.assert_not_called()

    def test_large_format_dynamic_mismatch_rejects_before_svg_rasterization(
        self,
    ) -> None:
        sid, _svg_path, _lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "selected_materials", ["mat-a", "mat-b"])
        _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
        _test_store.put(sid, "material_min_layer_count", 5)
        _test_store.put(sid, "material_max_layer_count", 8)
        _test_store.put(sid, "material_delta_e00_tolerance", 0.5)
        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 60.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "__material_archive__",
                    "modeling_mode": "vector",
                    "target_width_mm": 90.0,
                    "material_max_layer_count": 9,
                },
            },
        }

        with (
            patch.object(_test_store, "register_temp_file") as register_temp,
            patch.object(_test_store, "put") as store_put,
        ):
            response = client.post(
                "/api/convert/generate-large-format",
                json=payload,
            )

        assert response.status_code == 409
        register_temp.assert_not_called()
        store_put.assert_not_called()

    def test_large_format_maps_typed_dynamic_worker_error(self) -> None:
        from core.material_dynamic_solver import DynamicMaterialCandidateError

        sid, _image_path, _lut_path = _create_raster_large_format_session(
            _test_store
        )
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "selected_materials", ["mat-a", "mat-b"])
        _test_store.put(sid, "material_layer_count", 10)
        _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
        _test_store.put(sid, "material_min_layer_count", 6)
        _test_store.put(sid, "material_max_layer_count", 8)
        _test_store.put(sid, "material_delta_e00_tolerance", 0.4)
        _test_store.put(sid, "recipe_overrides", [])
        _mock_pool.submit = AsyncMock(
            side_effect=DynamicMaterialCandidateError(
                "no candidate",
                target_srgb=(12, 34, 56),
                layer_count=6,
                phase="exact_search",
            )
        )
        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 60.0,
                "tile_width_mm": 90.0,
                "tile_height_mm": 60.0,
                "params": {
                    "lut_name": "__material_archive__",
                    "modeling_mode": "high-fidelity",
                    "target_width_mm": 90.0,
                },
            },
        }

        response = client.post(
            "/api/convert/generate-large-format",
            json=payload,
        )

        assert response.status_code == 409
        assert response.json()["detail"]["code"] == (
            "dynamic_material_no_candidate"
        )

    def test_large_format_svg_width_only_derives_height_and_uses_native_path(self) -> None:
        sid, svg_path, lut_path = _create_svg_session(_test_store, native_tiling_supported=True)

        payload = {
            "session_id": sid,
            "params": {
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "test_lut",
                    "modeling_mode": "vector",
                    "target_width_mm": 90.0,
                },
            },
        }

        native_response = {
            "status": "ok",
            "message": "native",
            "download_url": "/api/files/native",
            "tile_count": 4,
            "grid_cols": 2,
            "grid_rows": 2,
            "warnings": [],
        }

        with (
            patch("api.routers.converter.generate.Image.open", side_effect=AssertionError("raster path should not open SVG")),
            patch("api.routers.converter.generate._generate_large_format_svg_native", return_value=native_response) as native_helper,
        ):
            response = client.post("/api/convert/generate-large-format", json=payload)

        assert response.status_code == 200
        assert response.json()["warnings"] == []
        native_helper.assert_called_once()
        assert native_helper.call_args.kwargs["image_path"] == svg_path
        assert native_helper.call_args.kwargs["lut_path"] == lut_path
        assert native_helper.call_args.kwargs["source_basename"] == "source-artwork"
        assert native_helper.call_args.kwargs["total_width_mm"] == 90.0
        assert native_helper.call_args.kwargs["total_height_mm"] == 60.0

    def test_large_format_high_fidelity_svg_sends_raster_tiles(self, tmp_path) -> None:
        sid, svg_path, lut_path = _create_svg_session(_test_store, native_tiling_supported=True)
        received_tiles = []

        async def generate_tile(_worker, image_path, _lut, params):
            with Image.open(image_path) as tile:
                assert tile.format == "PNG"
                assert tile.convert("RGBA").getpixel((tile.width // 2, tile.height // 2)) == (255, 0, 0, 255)
                received_tiles.append((tile.size, params["target_width_mm"]))
            output = tmp_path / f"tile-{len(received_tiles)}.3mf"
            with zipfile.ZipFile(output, "w") as archive:
                archive.writestr("3D/3dmodel.model", "<model/>")
            return {"threemf_path": str(output)}

        try:
            with patch.object(_mock_pool, "submit", side_effect=generate_tile):
                response = client.post(
                    "/api/convert/generate-large-format",
                    json={
                        "session_id": sid,
                        "params": {
                            "tile_width_mm": 30,
                            "tile_height_mm": 60,
                            "params": {
                                "lut_name": "test_lut",
                                "modeling_mode": "high-fidelity",
                                "target_width_mm": 60,
                                "svg_pixels_per_mm": 10,
                            },
                        },
                    },
                )
            assert response.status_code == 200, response.text
            assert response.json()["tile_count"] == 2
            assert received_tiles == [((300, 400), 30.0)] * 2
        finally:
            _test_store.close(sid)
            Path(svg_path).unlink(missing_ok=True)
            Path(lut_path).unlink(missing_ok=True)

    def test_large_format_svg_height_only_derives_width(self) -> None:
        sid, _svg_path, _lut_path = _create_svg_session(_test_store, native_tiling_supported=True)

        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 100.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "test_lut",
                    "modeling_mode": "vector",
                },
            },
        }

        native_response = {
            "status": "ok",
            "message": "native",
            "download_url": "/api/files/native",
            "tile_count": 6,
            "grid_cols": 3,
            "grid_rows": 2,
            "warnings": [],
        }

        with patch(
            "api.routers.converter.generate._generate_large_format_svg_native",
            return_value=native_response,
        ) as native_helper:
            response = client.post("/api/convert/generate-large-format", json=payload)

        assert response.status_code == 200
        assert native_helper.call_args.kwargs["source_basename"] == "source-artwork"
        assert native_helper.call_args.kwargs["total_width_mm"] == 150.0
        assert native_helper.call_args.kwargs["total_height_mm"] == 100.0

    def test_large_format_rejects_missing_both_dimensions(self) -> None:
        sid, _svg_path, _lut_path = _create_svg_session(_test_store, native_tiling_supported=True)

        payload = {
            "session_id": sid,
            "params": {
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "test_lut",
                    "modeling_mode": "vector",
                },
            },
        }

        response = client.post("/api/convert/generate-large-format", json=payload)

        assert response.status_code == 422
        assert "width" in response.json()["detail"].lower()
        assert "height" in response.json()["detail"].lower()

    def test_large_format_rejects_dimensions_inconsistent_with_preview_ratio(self) -> None:
        sid, _svg_path, _lut_path = _create_svg_session(_test_store, native_tiling_supported=True)

        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 90.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "test_lut",
                    "modeling_mode": "vector",
                    "target_width_mm": 100.0,
                },
            },
        }

        with patch("api.routers.converter.generate._generate_large_format_svg_native") as native_helper:
            response = client.post("/api/convert/generate-large-format", json=payload)

        assert response.status_code == 422
        assert "aspect ratio" in response.json()["detail"].lower()
        native_helper.assert_not_called()

    def test_large_format_svg_unsupported_falls_back_to_raster_with_warning(self) -> None:
        sid, _svg_path, _lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=False,
            warnings=["Native vector large-format is unavailable because the SVG uses text elements."],
        )

        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 60.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "test_lut",
                    "modeling_mode": "vector",
                    "target_width_mm": 90.0,
                },
            },
        }

        fallback_response = {
            "status": "ok",
            "message": "fallback",
            "download_url": "/api/files/raster",
            "tile_count": 4,
            "grid_cols": 2,
            "grid_rows": 2,
            "warnings": [
                "Native vector large-format is unavailable because the SVG uses text elements.",
                "Raster fallback was used for this large-format SVG request.",
            ],
        }

        with (
            patch(
                "api.routers.converter.generate._generate_large_format_svg_native",
            ) as native_helper,
            patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=fallback_response,
            ) as raster_helper,
            patch("api.routers.converter.generate.log.info") as log_info,
        ):
            response = client.post("/api/convert/generate-large-format", json=payload)

        assert response.status_code == 200
        body = response.json()
        assert native_helper.call_count == 0
        raster_helper.assert_called_once()
        assert raster_helper.call_args.kwargs["source_basename"] == "source-artwork"
        assert any("raster fallback" in warning.lower() for warning in body["warnings"])
        done_fields = next(
            call.kwargs["extra"]
            for call in log_info.call_args_list
            if call.kwargs.get("extra", {}).get("event")
            == "converter_generate_large_format_done"
        )
        assert done_fields["fallback_reason"] == "unsupported_svg_feature"

    def test_dynamic_large_format_svg_unsupported_native_tiling_returns_422_without_raster_fallback(
        self,
    ) -> None:
        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=False,
            warnings=["Native vector large-format is unavailable because the SVG uses text elements."],
        )
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "selected_materials", ["brand/base", "brand/red"])
        _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
        _test_store.put(sid, "material_min_layer_count", 5)
        _test_store.put(sid, "material_max_layer_count", 7)
        _test_store.put(sid, "material_delta_e00_tolerance", 0.5)

        try:
            with (
                patch("api.routers.converter.generate._generate_large_format_svg_native") as native_helper,
                patch("api.routers.converter.generate._generate_large_format_raster") as raster_helper,
            ):
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="vector",
                        use_cached_matched_rgb=False,
                    ),
                )

            assert response.status_code == 422, response.text
            assert "native svg large-format" in response.json()["detail"].lower()
            native_helper.assert_not_called()
            raster_helper.assert_not_called()
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_dynamic_large_format_svg_native_failure_returns_422_without_raster_fallback(
        self,
    ) -> None:
        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "selected_materials", ["brand/base", "brand/red"])
        _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
        _test_store.put(sid, "material_min_layer_count", 5)
        _test_store.put(sid, "material_max_layer_count", 7)
        _test_store.put(sid, "material_delta_e00_tolerance", 0.5)

        try:
            with (
                patch(
                    "api.routers.converter.generate._generate_large_format_svg_native",
                    side_effect=HTTPException(
                        status_code=500,
                        detail=LARGE_FORMAT_GENERATION_FAILED_DETAIL,
                    ),
                ) as native_helper,
                patch("api.routers.converter.generate._generate_large_format_raster") as raster_helper,
            ):
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="vector",
                        use_cached_matched_rgb=False,
                    ),
                )

            assert response.status_code == 422, response.text
            assert "native vector generation could not complete" in response.json()["detail"].lower()
            native_helper.assert_called_once()
            raster_helper.assert_not_called()
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_route_passes_recipe_override_artifacts_to_raster_helper(self) -> None:
        sid, image_path, lut_path = _create_raster_large_format_session(_test_store)

        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 60.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "test_lut",
                    "modeling_mode": "high-fidelity",
                    "target_width_mm": 90.0,
                    "recipe_overrides": [
                        {
                            "region_id": "region-1",
                            "recipe": [1, 1, 1, 1, 1],
                            "layer_order": "Top2Bottom",
                        }
                    ],
                },
            },
        }

        raster_response = {
            "status": "ok",
            "message": "raster",
            "download_url": "/api/files/raster",
            "tile_count": 4,
            "grid_cols": 2,
            "grid_rows": 2,
            "warnings": [],
        }

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=raster_response,
            ) as raster_helper:
                response = client.post("/api/convert/generate-large-format", json=payload)

            assert response.status_code == 200
            raster_helper.assert_called_once()
            kwargs = raster_helper.call_args.kwargs
            assert kwargs["image_path"] == image_path
            assert kwargs["lut_path"] == lut_path
            assert kwargs["recipe_overrides"] == [
                {
                    "region_id": "region-1",
                    "recipe": [1, 1, 1, 1, 1],
                    "layer_order": "Top2Bottom",
                }
            ]
            assert kwargs["material_matrix_path"] is not None
            assert os.path.exists(kwargs["material_matrix_path"])
            assert kwargs["recipe_override_masks_path"] is not None
            assert os.path.exists(kwargs["recipe_override_masks_path"])
        finally:
            _test_store.clear_all()

    def test_large_format_recipe_only_route_marks_final_matrix_authoritative(
        self,
    ) -> None:
        """Recipe-only generation must not depend on the cached-trio flag."""

        sid, image_path, lut_path = _create_raster_large_format_session(_test_store)
        _test_store.put(
            sid,
            "replacement_regions",
            [
                {
                    "quantized_hex": "#ff0000",
                    "matched_hex": "#ff0000",
                    "replacement_hex": "#00ff00",
                }
            ],
        )
        payload = _large_format_payload(
            sid,
            modeling_mode="high-fidelity",
            use_cached_matched_rgb=False,
            target_width_mm=90.0,
            target_height_mm=60.0,
        )

        try:
            with patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=_large_format_success_response("raster"),
            ) as raster_helper:
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=payload,
                )

            assert response.status_code == 200, response.text
            kwargs = raster_helper.call_args.kwargs
            assert kwargs["matched_rgb_path"] is None
            assert kwargs["mask_solid_path"] is None
            assert kwargs["material_matrix_path"] is not None
            assert os.path.exists(kwargs["material_matrix_path"])
            assert kwargs["final_material_matrix_is_authoritative"] is True
        finally:
            _test_store.close(sid)
            for path in (image_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    @pytest.mark.parametrize(
        (
            "cached_analysis_is_final",
            "final_material_matrix_is_authoritative",
        ),
        [(False, False), (False, True), (True, True)],
        ids=("ordinary", "recipe-only", "complete-trio"),
    )
    def test_large_format_shared_params_separate_rgb_and_matrix_finality(
        self,
        cached_analysis_is_final: bool,
        final_material_matrix_is_authoritative: bool,
    ) -> None:
        """Final recipes keep global RGB mapping unless the full trio is final."""

        assert "final_material_matrix_is_authoritative" in inspect.signature(
            _resolve_large_format_shared_params
        ).parameters
        assert "final_material_matrix_authority_mask_path" in inspect.signature(
            _resolve_large_format_shared_params
        ).parameters
        replacement_regions = [
            {
                "quantized_hex": "#ff0000",
                "matched_hex": "#ff0000",
                "replacement_hex": "#00ff00",
            }
        ]
        params = _resolve_large_format_shared_params(
            {"material_source": "lut", "replacement_regions": replacement_regions},
            LargeFormatConvertGenerateRequest(
                lut_name="test_lut",
                modeling_mode=ModelingMode.HIGH_FIDELITY,
            ),
            None,
            material_matrix_path=(
                "final-material.npy"
                if final_material_matrix_is_authoritative
                else None
            ),
            cached_analysis_is_final=cached_analysis_is_final,
            final_material_matrix_is_authoritative=(
                final_material_matrix_is_authoritative
            ),
            final_material_matrix_authority_mask_path=(
                "recipe-authority-mask.npy"
                if final_material_matrix_is_authoritative
                and not cached_analysis_is_final
                else None
            ),
        )

        assert params["final_material_matrix_is_authoritative"] is (
            final_material_matrix_is_authoritative
        )
        assert params["replacement_regions"] == (
            None if cached_analysis_is_final else replacement_regions
        )
        assert params["final_material_matrix_authority_mask_path"] == (
            "recipe-authority-mask.npy"
            if final_material_matrix_is_authoritative
            and not cached_analysis_is_final
            else None
        )

    def test_large_format_artifact_cache_uses_metadata_without_hydrating(
        self,
        tmp_path,
    ) -> None:
        _test_store.clear_all()
        image_path = tmp_path / "input.png"
        lut_path = tmp_path / "source.npy"
        Image.fromarray(np.zeros((8, 12, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")

        sid = _test_store.create()
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            {
                "target_w": 12,
                "target_h": 8,
                "target_width_mm": 60.0,
                "matched_rgb": np.zeros((8, 12, 3), dtype=np.uint8),
                "mask_solid": np.ones((8, 12), dtype=bool),
                "material_matrix": np.zeros((8, 12, 5), dtype=np.uint8),
            },
            root_dir=tmp_path,
        )
        _test_store.put(sid, "preview_cache", cache_ref)
        _test_store.put(sid, "image_path", str(image_path))
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())

        raster_response = {
            "status": "ok",
            "message": "raster",
            "download_url": "/api/files/raster",
            "tile_count": 1,
            "grid_cols": 1,
            "grid_rows": 1,
            "warnings": [],
        }

        with (
            patch(
                "api.routers.converter.common.hydrate_preview_cache",
                side_effect=AssertionError("large-format must not fully hydrate artifact cache"),
            ),
            patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=raster_response,
            ) as raster_helper,
        ):
            response = client.post(
                "/api/convert/generate-large-format",
                json={
                    "session_id": sid,
                    "params": {
                        "target_height_mm": 80.0,
                        "tile_width_mm": 40.0,
                        "tile_height_mm": 40.0,
                        "params": {
                            "lut_name": "test_lut",
                            "modeling_mode": "high-fidelity",
                            "target_width_mm": 120.0,
                        },
                    },
                },
            )

        assert response.status_code == 200, response.text
        raster_helper.assert_called_once()
        assert raster_helper.call_args.kwargs["material_matrix_path"] is None

    def test_large_format_artifact_cache_rejects_relief_height_below_manifest_depth(
        self,
        tmp_path,
    ) -> None:
        _test_store.clear_all()
        image_path = tmp_path / "input.png"
        Image.fromarray(np.zeros((8, 12, 3), dtype=np.uint8)).save(image_path)

        sid = _test_store.create()
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            {
                "target_w": 12,
                "target_h": 8,
                "target_width_mm": 60.0,
                "matched_rgb": np.zeros((8, 12, 3), dtype=np.uint8),
                "mask_solid": np.ones((8, 12), dtype=bool),
                "material_matrix": np.zeros((8, 12, 10), dtype=np.uint8),
            },
            root_dir=tmp_path,
        )
        _test_store.put(sid, "preview_cache", cache_ref)
        _test_store.put(sid, "image_path", str(image_path))
        _test_store.put(sid, "lut_path", "__material_archive__")
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "selected_materials", ["mat-a", "mat-b"])
        _test_store.put(sid, "material_layer_count", 5)
        _test_store.put(sid, "material_layer_height_mm", 0.08)
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())

        with patch("api.routers.converter.generate._generate_large_format_raster") as raster_helper:
            response = client.post(
                "/api/convert/generate-large-format",
                json={
                    "session_id": sid,
                    "params": {
                        "target_height_mm": 80.0,
                        "tile_width_mm": 40.0,
                        "tile_height_mm": 40.0,
                        "params": {
                            "lut_name": "__material_archive__",
                            "modeling_mode": "high-fidelity",
                            "target_width_mm": 120.0,
                            "enable_relief": True,
                            "height_mode": "color",
                            "color_height_map": {"#111111": 0.6},
                            "heightmap_max_height": 0.6,
                        },
                    },
                },
            )

        assert response.status_code == 422, response.text
        assert "0.88 mm" in response.json()["detail"]
        raster_helper.assert_not_called()

    def test_large_format_rejects_relief_height_below_override_depth(
        self,
        tmp_path,
    ) -> None:
        _test_store.clear_all()
        image_path = tmp_path / "input.png"
        Image.fromarray(np.zeros((8, 12, 3), dtype=np.uint8)).save(image_path)

        sid = _test_store.create()
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            {
                "target_w": 12,
                "target_h": 8,
                "target_width_mm": 60.0,
                "matched_rgb": np.zeros((8, 12, 3), dtype=np.uint8),
                "mask_solid": np.ones((8, 12), dtype=bool),
                "material_matrix": np.zeros((8, 12, 5), dtype=np.uint8),
            },
            root_dir=tmp_path,
        )
        _test_store.put(sid, "preview_cache", cache_ref)
        _test_store.put(sid, "image_path", str(image_path))
        _test_store.put(sid, "lut_path", "__material_archive__")
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "selected_materials", ["mat-a", "mat-b"])
        _test_store.put(sid, "material_layer_count", 5)
        _test_store.put(sid, "material_layer_height_mm", 0.08)
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())
        _test_store.put(sid, "selected_region_masks", {"region-1": np.ones((8, 12), dtype=bool)})

        with patch("api.routers.converter.generate._generate_large_format_raster") as raster_helper:
            response = client.post(
                "/api/convert/generate-large-format",
                json={
                    "session_id": sid,
                    "params": {
                        "target_height_mm": 80.0,
                        "tile_width_mm": 40.0,
                        "tile_height_mm": 40.0,
                        "params": {
                            "lut_name": "__material_archive__",
                            "modeling_mode": "high-fidelity",
                            "target_width_mm": 120.0,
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
                },
            )

        assert response.status_code == 422, response.text
        assert "0.88 mm" in response.json()["detail"]
        raster_helper.assert_not_called()

    def test_large_format_heightmap_mode_rejects_missing_session_heightmap(self) -> None:
        sid, image_path, lut_path = _create_raster_large_format_session(_test_store)
        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 60.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "test_lut",
                    "modeling_mode": "high-fidelity",
                    "target_width_mm": 90.0,
                    "enable_relief": True,
                    "height_mode": "heightmap",
                    "color_height_map": {"#ff0000": 2.88},
                    "heightmap_max_height": 2.88,
                },
            },
        }

        try:
            with patch("api.routers.converter.generate._generate_large_format_raster") as raster_helper:
                response = client.post("/api/convert/generate-large-format", json=payload)

            assert response.status_code == 409
            assert "heightmap" in response.json()["detail"].lower()
            raster_helper.assert_not_called()
        finally:
            _test_store.clear_all()
            for path in (image_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_svg_with_recipe_overrides_uses_native_path_when_supported(self) -> None:
        sid, _svg_path, _lut_path = _create_svg_session(_test_store, native_tiling_supported=True)
        session_data = _test_store.get(sid)
        assert session_data is not None
        session_data["preview_cache"]["material_matrix"] = np.zeros((4, 4, 5), dtype=np.uint8)
        session_data["preview_cache"]["lut_metadata"] = SimpleNamespace(
            layer_order="Top2Bottom",
            base_channel_idx=2,
        )
        session_data["selected_region_masks"] = {"region-1": np.ones((4, 4), dtype=bool)}

        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 60.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "test_lut",
                    "modeling_mode": "vector",
                    "target_width_mm": 90.0,
                    "recipe_overrides": [
                        {
                            "region_id": "region-1",
                            "recipe": [1, 1, 1, 1, 1],
                            "layer_order": "Top2Bottom",
                        }
                    ],
                },
            },
        }

        native_response = {
            "status": "ok",
            "message": "native",
            "download_url": "/api/files/native",
            "tile_count": 4,
            "grid_cols": 2,
            "grid_rows": 2,
            "warnings": [],
        }

        with (
            patch(
                "api.routers.converter.generate._generate_large_format_svg_native",
                return_value=native_response,
            ) as native_helper,
            patch(
                "api.routers.converter.generate._generate_large_format_raster",
            ) as raster_helper,
        ):
            response = client.post("/api/convert/generate-large-format", json=payload)

        assert response.status_code == 200
        native_helper.assert_called_once()
        raster_helper.assert_not_called()
        kwargs = native_helper.call_args.kwargs
        assert kwargs["recipe_overrides"] == [
            {
                "region_id": "region-1",
                "recipe": [1, 1, 1, 1, 1],
                "layer_order": "Top2Bottom",
            }
        ]
        assert kwargs["recipe_override_masks_path"] is not None
        assert os.path.exists(kwargs["recipe_override_masks_path"])
        assert kwargs["material_matrix_path"] is not None
        assert os.path.exists(kwargs["material_matrix_path"])
        assert kwargs["base_channel_idx"] == 2
        assert response.json()["warnings"] == []

    def test_large_format_svg_material_archive_uses_native_path_when_supported(self) -> None:
        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(
            sid,
            "selected_materials",
            ["brand/red", "brand/blue", "brand/white"],
        )
        _test_store.put(sid, "material_layer_count", 7)
        _test_store.put(sid, "material_layer_height_mm", 0.12)
        _test_store.put(sid, "material_grid_resolution", 64)
        _test_store.put(sid, "material_backing_material_index", 2)

        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 60.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "__material_archive__",
                    "modeling_mode": "vector",
                    "target_width_mm": 90.0,
                    "color_layers": 7,
                    "layer_height_mm": 0.12,
                    "material_backing_material_index": 2,
                },
            },
        }

        with (
            patch(
                "api.routers.converter.generate._generate_large_format_svg_native",
                return_value=_large_format_success_response("native-archive"),
            ) as native_helper,
            patch(
                "api.routers.converter.generate._generate_large_format_raster",
            ) as raster_helper,
        ):
            response = client.post("/api/convert/generate-large-format", json=payload)

        try:
            assert response.status_code == 200, response.text
            native_helper.assert_called_once()
            raster_helper.assert_not_called()
            kwargs = native_helper.call_args.kwargs
            assert kwargs["lut_path"] == "__material_archive__"
            assert kwargs["session_data"]["selected_materials"] == [
                "brand/red",
                "brand/blue",
                "brand/white",
            ]
            assert kwargs["session_data"]["material_backing_material_index"] == 2
            assert response.json()["warnings"] == []
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    @pytest.mark.parametrize(
        ("native_error", "expected_error_type"),
        [
            (
                HTTPException(
                    status_code=500,
                    detail=LARGE_FORMAT_GENERATION_FAILED_DETAIL,
                ),
                "HTTPException",
            ),
            (AssertionError("native tile invariant failed"), "AssertionError"),
        ],
    )
    def test_large_format_svg_native_failure_falls_back_to_raster(
        self,
        native_error: Exception,
        expected_error_type: str,
    ) -> None:
        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )

        async def _fallback_response(**kwargs: object) -> dict[str, object]:
            return {
                **_large_format_success_response("raster-fallback"),
                "warnings": list(kwargs["warnings"]),
            }

        try:
            with (
                patch(
                    "api.routers.converter.generate._generate_large_format_svg_native",
                    side_effect=native_error,
                ) as native_helper,
                patch(
                    "api.routers.converter.generate._generate_large_format_raster",
                    side_effect=_fallback_response,
                ) as raster_helper,
                patch("api.routers.converter.generate.log.warning") as log_warning,
            ):
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="vector",
                        use_cached_matched_rgb=False,
                    ),
                )

            assert response.status_code == 200, response.text
            native_helper.assert_called_once()
            raster_helper.assert_called_once()
            warnings = response.json()["warnings"]
            assert any("native vector generation failed" in item.lower() for item in warnings)
            assert any("raster fallback" in item.lower() for item in warnings)
            fallback_fields = next(
                call.kwargs["extra"]
                for call in log_warning.call_args_list
                if call.kwargs.get("extra", {}).get("event")
                == "converter_large_format_svg_fallback"
            )
            assert fallback_fields["fallback_reason"] == "native_vector_failure"
            assert fallback_fields["error_type"] == expected_error_type
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)



    def test_large_format_svg_broken_worker_never_starts_raster_fallback(
        self,
    ) -> None:
        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )

        try:
            with (
                patch(
                    "api.routers.converter.generate._generate_large_format_svg_native",
                    side_effect=BrokenProcessPool("native worker was killed"),
                ) as native_helper,
                patch(
                    "api.routers.converter.generate._generate_large_format_raster",
                ) as raster_helper,
            ):
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="vector",
                        use_cached_matched_rgb=False,
                    ),
                )

            assert response.status_code == 503
            native_helper.assert_called_once()
            raster_helper.assert_not_called()
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_svg_fallback_failure_returns_bounded_error(self) -> None:
        sid, svg_path, lut_path = _create_svg_session(
            _test_store,
            native_tiling_supported=True,
        )
        expected_error_message = "fallback archive write failed"

        try:
            with (
                patch(
                    "api.routers.converter.generate._generate_large_format_svg_native",
                    side_effect=AssertionError("native tile invariant failed"),
                ) as native_helper,
                patch(
                    "api.routers.converter.generate._generate_large_format_raster",
                    side_effect=OSError("fallback archive write failed"),
                ) as raster_helper,
                patch(
                    "api.routers.converter.generate._log_large_format_failure",
                ) as failure_log,
            ):
                response = client.post(
                    "/api/convert/generate-large-format",
                    json=_large_format_payload(
                        sid,
                        modeling_mode="vector",
                        use_cached_matched_rgb=False,
                    ),
                )

            assert response.status_code == 500
            assert_internal_error(response.json()["detail"], "large_format")
            native_helper.assert_called_once()
            raster_helper.assert_called_once()
            failure_log.assert_called_once_with(
                session_id=sid,
                failure_kind="raster_fallback_failed",
                error_type="OSError",
                error_message=expected_error_message,
            )
        finally:
            _test_store.close(sid)
            for path in (svg_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_reinspects_unmarked_svg_policy_before_using_native_path(self) -> None:
        sid, _svg_path, _lut_path = _create_svg_session(_test_store, native_tiling_supported=True)
        session_data = _test_store.get(sid)
        assert session_data is not None
        session_data["svg_large_format_policy"] = {
            "native_tiling_supported": True,
            "warnings": [],
            "unsupported_features": [],
        }

        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 60.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "test_lut",
                    "modeling_mode": "vector",
                    "target_width_mm": 90.0,
                },
            },
        }

        fallback_response = {
            "status": "ok",
            "message": "fallback",
            "download_url": "/api/files/raster",
            "tile_count": 4,
            "grid_cols": 2,
            "grid_rows": 2,
            "warnings": [
                "Native vector large-format is unavailable for this SVG; large-format generation will fall back to raster tiling. Unsupported features: text.",
                "Raster fallback was used for this large-format SVG request.",
            ],
        }

        with (
            patch(
                "api.routers.converter.generate.inspect_svg_large_format_support",
                return_value={
                    "native_tiling_supported": False,
                    "warnings": [
                        "Native vector large-format is unavailable for this SVG; large-format generation will fall back to raster tiling. Unsupported features: text."
                    ],
                    "unsupported_features": ["text"],
                },
            ) as inspect_helper,
            patch(
                "api.routers.converter.generate._generate_large_format_svg_native",
            ) as native_helper,
            patch(
                "api.routers.converter.generate._generate_large_format_raster",
                return_value=fallback_response,
            ) as raster_helper,
        ):
            response = client.post("/api/convert/generate-large-format", json=payload)

        assert response.status_code == 200
        inspect_helper.assert_called_once()
        native_helper.assert_not_called()
        raster_helper.assert_called_once()
        assert raster_helper.call_args.kwargs["source_basename"] == "source-artwork"
        updated_policy = _test_store.get(sid)["svg_large_format_policy"]
        assert updated_policy["inspection_source"] == "generate-large-format"
        assert updated_policy["native_tiling_supported"] is False

    def test_large_format_reuses_preview_svg_policy_without_reinspection(self) -> None:
        sid, _svg_path, _lut_path = _create_svg_session(_test_store, native_tiling_supported=True)

        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 60.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "test_lut",
                    "modeling_mode": "vector",
                    "target_width_mm": 90.0,
                },
            },
        }

        native_response = {
            "status": "ok",
            "message": "native",
            "download_url": "/api/files/native",
            "tile_count": 4,
            "grid_cols": 2,
            "grid_rows": 2,
            "warnings": [],
        }

        with (
            patch(
                "api.routers.converter.generate.inspect_svg_large_format_support",
                side_effect=AssertionError("stored preview policy should be reused"),
            ),
            patch(
                "api.routers.converter.generate._generate_large_format_svg_native",
                return_value=native_response,
            ) as native_helper,
        ):
            response = client.post("/api/convert/generate-large-format", json=payload)

        assert response.status_code == 200
        native_helper.assert_called_once()


    def test_large_format_svg_native_worker_error_returns_500(self) -> None:
        sid, _svg_path, _lut_path = _create_svg_session(_test_store, native_tiling_supported=True)
        private_path = "/Users/min/private/source.svg"
        raw_error_message = f"cannot read {private_path}: Permission denied"
        log_calls: list[tuple[str, str, dict[str, object]]] = []
        _mock_pool.submit = AsyncMock(side_effect=ValueError(raw_error_message))

        def _capturing_safe_log(level: str, event: str, **fields: object) -> None:
            log_calls.append((level, event, fields))

        payload = {
            "session_id": sid,
            "params": {
                "target_height_mm": 60.0,
                "tile_width_mm": 40.0,
                "tile_height_mm": 40.0,
                "params": {
                    "lut_name": "test_lut",
                    "modeling_mode": "vector",
                    "target_width_mm": 90.0,
                },
            },
        }

        with patch(
            "api.routers.converter.generate._safe_log",
            side_effect=_capturing_safe_log,
        ):
            response = client.post("/api/convert/generate-large-format", json=payload)

        assert response.status_code == 500
        detail = response.json()["detail"]
        assert detail["stage"] == 'large_format'
        assert detail["recoverable"] is False
        assert private_path in response.text
        assert "Permission denied" in response.text
        assert "Large-format SVG generation failed" not in response.text
        failure_logs = [
            (level, fields)
            for level, event, fields in log_calls
            if event == "converter_large_format_failed"
        ]
        assert len(failure_logs) == 2
        failures_by_kind = {
            str(fields["failure_kind"]): (level, fields)
            for level, fields in failure_logs
        }
        level, fields = failures_by_kind["svg_native_worker"]
        assert level == "error"
        assert fields["session_id"] == sid
        assert fields["error_type"] == "ValueError"
        assert private_path in str(fields["error_message"])
        assert "Permission denied" in str(fields["error_message"])
        fallback_level, fallback_fields = failures_by_kind[
            "raster_fallback_failed"
        ]
        assert fallback_level == "error"
        assert fallback_fields["session_id"] == sid
        assert fallback_fields["error_type"] == "HTTPException"
        assert fallback_fields["error_message"].endswith(response.json()["detail"]["message"])


def test_large_format_worker_params_preserve_normalized_dynamic_recipe_metadata() -> None:
    raw_overrides = [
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
    normalized = _normalize_recipe_overrides(raw_overrides)
    request = LargeFormatConvertGenerateRequest(
        lut_name="test_lut",
        color_layers=7,
    )

    worker_params = _resolve_large_format_shared_params(
        {"replacement_regions": [], "free_color_set": set()},
        request,
        None,
        recipe_overrides=normalized,
    )

    assert worker_params["recipe_overrides"] == raw_overrides
