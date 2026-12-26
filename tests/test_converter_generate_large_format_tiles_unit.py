"""Large-format raster tiles: grid cropping of spatial arrays, recipe-authority
slicing, sanitized tile failures and cleanup of tile outputs.
"""

from __future__ import annotations

import asyncio
import os
import pickle
import tempfile
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
import numpy as np
from PIL import Image
import pytest

from api.file_registry import FileRegistry
from api.routers.converter.generate import _generate_large_format_raster
from api.routers.converter.generate import LARGE_FORMAT_CACHED_ANALYSIS_INVALID_DETAIL
from api.schemas.converter import LargeFormatConvertGenerateRequest, ModelingMode
from api.session_store import SessionStore
from api.worker_pool import WorkerPoolManager
from tests.structured_error_assertions import assert_internal_error, expired_preview_message

from helpers_converter_generate import (
    _create_session_with_preview_and_files,
    _create_svg_session,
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


class TestLargeFormatRasterTiles:
    """Large-format raster tiling: tile grids, recipe authority, sanitized errors and cleanup."""

    def test_large_format_raster_helper_writes_sanitized_zip_entry_names(self) -> None:
        fd_img, image_path = tempfile.mkstemp(suffix=".png")
        os.close(fd_img)
        fd_lut, lut_path = tempfile.mkstemp(suffix=".npy")
        os.close(fd_lut)
        fd_3mf, threemf_path = tempfile.mkstemp(suffix=".3mf")
        os.close(fd_3mf)

        Image.fromarray(np.zeros((10, 10, 3), dtype=np.uint8)).save(image_path)
        with open(lut_path, "wb") as lut_file:
            lut_file.write(b"lut")
        with open(threemf_path, "wb") as threemf_file:
            threemf_file.write(b"3mf")

        store = SessionStore(ttl=1800)
        registry = FileRegistry()
        sid = store.create()
        mock_pool = MagicMock(spec=WorkerPoolManager)
        mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": threemf_path,
                "status_msg": "ok",
            }
        )
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )

        try:
            result = asyncio.run(
                _generate_large_format_raster(
                    image_path=image_path,
                    lut_path=lut_path,
                    source_basename=" bad:name* ",
                    recipe_overrides=None,
                    recipe_override_masks_path=None,
                    material_matrix_path=None,
                    total_width_mm=40.0,
                    total_height_mm=40.0,
                    tile_width_mm=40.0,
                    tile_height_mm=40.0,
                    request=request,
                    session_data={},
                    sid=sid,
                    store=store,
                    registry=registry,
                    pool=mock_pool,
                )
            )

            download_id = result["download_url"].rsplit("/", 1)[-1]
            zip_path, _filename = registry.resolve(download_id)
            with zipfile.ZipFile(zip_path, "r") as archive:
                assert archive.namelist() == ["bad_name_R1C1.3mf"]
        finally:
            store.clear_all()
            for path in (image_path, lut_path, threemf_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_material_archive_raster_params_stay_generate_compatible(self) -> None:
        fd_img, image_path = tempfile.mkstemp(suffix=".png")
        os.close(fd_img)
        fd_3mf, threemf_path = tempfile.mkstemp(suffix=".3mf")
        os.close(fd_3mf)

        Image.fromarray(np.zeros((10, 10, 3), dtype=np.uint8)).save(image_path)
        with open(threemf_path, "wb") as threemf_file:
            threemf_file.write(b"3mf")

        store = SessionStore(ttl=1800)
        registry = FileRegistry()
        sid = store.create()
        mock_pool = MagicMock(spec=WorkerPoolManager)
        captured_params: dict = {}

        async def _mock_submit(_fn, _tile_path, _lut_path, tile_params):
            if "backing_color_id" in tile_params:
                raise TypeError("generate_final_model() got an unexpected keyword argument 'backing_color_id'")
            captured_params.update(tile_params)
            return {
                "threemf_path": threemf_path,
                "status_msg": "ok",
            }

        mock_pool.submit = AsyncMock(side_effect=_mock_submit)
        request = LargeFormatConvertGenerateRequest(
            lut_name="__material_archive__",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )

        try:
            result = asyncio.run(
                _generate_large_format_raster(
                    image_path=image_path,
                    lut_path="__material_archive__",
                    source_basename="poster",
                    recipe_overrides=None,
                    recipe_override_masks_path=None,
                    material_matrix_path=None,
                    total_width_mm=40.0,
                    total_height_mm=40.0,
                    tile_width_mm=40.0,
                    tile_height_mm=40.0,
                    request=request,
                    session_data={
                        "material_source": "material_archive",
                        "selected_materials": ["mat-a", "mat-b"],
                        "material_layer_count": 5,
                        "material_layer_height_mm": 0.08,
                        "material_grid_resolution": 64,
                        "material_backing_material_index": 1,
                    },
                    sid=sid,
                    store=store,
                    registry=registry,
                    pool=mock_pool,
                )
            )

            assert result["status"] == "ok"
            assert captured_params["material_source"] == "material_archive"
            assert captured_params["selected_materials"] == ["mat-a", "mat-b"]
            assert captured_params["material_backing_material_index"] == 1
            assert "backing_color_id" not in captured_params
        finally:
            store.clear_all()
            for path in (image_path, threemf_path):
                if os.path.exists(path):
                    os.unlink(path)

    @pytest.mark.parametrize(
        (
            "source_size",
            "cache_size",
            "total_width_mm",
            "tile_width_mm",
        ),
        [
            ((20, 20), (2, 2), 10.0, 1.0),
            ((100, 100), (2, 100), 10.1, 5.0),
        ],
        ids=("cache-grid-too-small", "rounded-cache-tail-collapses"),
    )
    @pytest.mark.asyncio
    async def test_large_format_cached_raster_rejects_collapsed_tile_bounds_before_submit(
        self,
        tmp_path,
        source_size: tuple[int, int],
        cache_size: tuple[int, int],
        total_width_mm: float,
        tile_width_mm: float,
    ) -> None:
        """Every physical tile must occupy source and cache pixels."""

        source_width, source_height = source_size
        cache_width, cache_height = cache_size
        image_path = tmp_path / "source.png"
        lut_path = tmp_path / "lut.npy"
        matched_path = tmp_path / "matched.npy"
        mask_path = tmp_path / "mask.npy"
        material_path = tmp_path / "material.npy"
        Image.fromarray(
            np.zeros((source_height, source_width, 3), dtype=np.uint8)
        ).save(image_path)
        lut_path.write_bytes(b"lut")
        np.save(
            matched_path,
            np.zeros((cache_height, cache_width, 3), dtype=np.uint8),
        )
        np.save(mask_path, np.ones((cache_height, cache_width), dtype=bool))
        np.save(
            material_path,
            np.zeros((cache_height, cache_width, 5), dtype=np.int16),
        )

        worker_output = tmp_path / "unexpected-tile.3mf"
        worker_output.write_bytes(b"3mf")
        mock_pool = SimpleNamespace(
            submit=AsyncMock(
                return_value={
                    "threemf_path": str(worker_output),
                    "status_msg": "ok",
                }
            )
        )
        registry = MagicMock(spec=FileRegistry)
        registry.register_path.return_value = "unexpected-download"
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        created_temp_paths: list[str] = []
        original_mkstemp = tempfile.mkstemp

        def _record_mkstemp(*args: object, **kwargs: object):
            fd, path = original_mkstemp(*args, **kwargs)
            created_temp_paths.append(path)
            return fd, path

        try:
            with (
                patch(
                    "api.routers.converter.generate.tempfile.mkstemp",
                    side_effect=_record_mkstemp,
                ),
                pytest.raises(HTTPException) as exc_info,
            ):
                await _generate_large_format_raster(
                    image_path=str(image_path),
                    lut_path=str(lut_path),
                    source_basename="poster",
                    recipe_overrides=None,
                    recipe_override_masks_path=None,
                    matched_rgb_path=str(matched_path),
                    mask_solid_path=str(mask_path),
                    material_matrix_path=str(material_path),
                    total_width_mm=total_width_mm,
                    total_height_mm=10.0,
                    tile_width_mm=tile_width_mm,
                    tile_height_mm=10.0,
                    request=request,
                    session_data={},
                    sid="collapsed-grid-session",
                    store=SessionStore(ttl=1800),
                    registry=registry,
                    pool=mock_pool,
                )

            assert exc_info.value.status_code == 409
            assert (
                expired_preview_message(exc_info.value.detail)
                == LARGE_FORMAT_CACHED_ANALYSIS_INVALID_DETAIL
            )
            mock_pool.submit.assert_not_called()
            registry.register_path.assert_not_called()
            assert created_temp_paths == []
            assert matched_path.exists()
            assert mask_path.exists()
            assert material_path.exists()
        finally:
            for path in created_temp_paths:
                if os.path.exists(path):
                    os.unlink(path)

    @pytest.mark.asyncio
    async def test_large_format_cached_raster_keeps_nonempty_259_by_400_grid(
        self,
        tmp_path,
    ) -> None:
        """A normal 259×400 grid tiled at 210 mm must keep all four tiles."""

        image_path = tmp_path / "source.jpg"
        lut_path = tmp_path / "lut.npy"
        matched_path = tmp_path / "matched.npy"
        mask_path = tmp_path / "mask.npy"
        material_path = tmp_path / "material.npy"
        Image.fromarray(np.zeros((400, 259, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")
        np.save(matched_path, np.zeros((400, 259, 3), dtype=np.uint8))
        np.save(mask_path, np.ones((400, 259), dtype=bool))
        np.save(material_path, np.zeros((400, 259, 5), dtype=np.int16))

        captured_shapes: list[
            tuple[tuple[int, int], tuple[int, int]]
        ] = []

        async def _submit(
            _fn,
            tile_path,
            _lut_path,
            tile_params,
        ):
            with Image.open(tile_path) as tile_image:
                source_shape = (tile_image.height, tile_image.width)
            cache_shape = np.load(tile_params["material_matrix_path"]).shape[:2]
            captured_shapes.append((source_shape, cache_shape))
            output_path = tmp_path / f"tile-{len(captured_shapes)}.3mf"
            output_path.write_bytes(b"3mf")
            return {"threemf_path": str(output_path), "status_msg": "ok"}

        registry = FileRegistry()
        mock_pool = SimpleNamespace(submit=AsyncMock(side_effect=_submit))
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.VECTOR,
        )
        download_id: str | None = None
        try:
            result = await _generate_large_format_raster(
                image_path=str(image_path),
                lut_path=str(lut_path),
                source_basename="poster",
                recipe_overrides=None,
                recipe_override_masks_path=None,
                matched_rgb_path=str(matched_path),
                mask_solid_path=str(mask_path),
                material_matrix_path=str(material_path),
                total_width_mm=259.0,
                total_height_mm=400.0,
                tile_width_mm=210.0,
                tile_height_mm=210.0,
                request=request,
                session_data={},
                sid="normal-grid-session",
                store=SessionStore(ttl=1800),
                registry=registry,
                pool=mock_pool,
            )

            download_id = result["download_url"].rsplit("/", 1)[-1]
            expected_shapes = [
                ((210, 210), (210, 210)),
                ((210, 49), (210, 49)),
                ((190, 210), (190, 210)),
                ((190, 49), (190, 49)),
            ]
            assert result["tile_count"] == 4
            assert result["grid_cols"] == 2
            assert result["grid_rows"] == 2
            assert captured_shapes == expected_shapes
            assert mock_pool.submit.call_count == 4
        finally:
            if download_id is not None:
                registry.cleanup_file(download_id)

    @pytest.mark.asyncio
    async def test_large_format_cached_raster_crops_spatial_arrays_by_physical_grid(
        self,
        tmp_path,
    ) -> None:
        image_path = tmp_path / "source.png"
        lut_path = tmp_path / "lut.npy"
        Image.fromarray(np.zeros((13, 19, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")

        yy, xx = np.indices((8, 10))
        matched_rgb = np.stack(
            [yy.astype(np.uint8), xx.astype(np.uint8), (yy * 10 + xx).astype(np.uint8)],
            axis=-1,
        )
        mask_solid = ((yy + xx) % 2 == 0)
        material_matrix = np.stack(
            [yy * 100 + xx, yy * 100 + xx + 1000, yy * 100 + xx + 2000],
            axis=-1,
        ).astype(np.int16)
        matched_path = tmp_path / "matched.npy"
        mask_path = tmp_path / "mask.npy"
        material_path = tmp_path / "material.npy"
        np.save(matched_path, matched_rgb)
        np.save(mask_path, mask_solid)
        np.save(material_path, material_matrix)

        captured: list[dict[str, object]] = []
        route_local_paths: list[str] = []

        async def _submit(_fn, tile_path, _lut_path, tile_params):
            assert os.path.exists(tile_path)
            paths = [
                tile_params["matched_rgb_path"],
                tile_params["mask_solid_path"],
                tile_params["material_matrix_path"],
            ]
            assert all(path and os.path.exists(path) for path in paths)
            route_local_paths.extend([tile_path, *paths])
            captured.append(
                {
                    "matched": np.load(paths[0]),
                    "mask": np.load(paths[1]),
                    "material": np.load(paths[2]),
                    "reuse": tile_params["reuse_preview_analysis"],
                    "recipe_masks": tile_params["recipe_override_masks_path"],
                }
            )
            tile_output = tmp_path / f"tile-{len(captured)}.3mf"
            tile_output.write_bytes(b"3mf")
            return {"threemf_path": str(tile_output), "status_msg": "ok"}

        store = SessionStore(ttl=1800)
        registry = FileRegistry()
        sid = store.create()
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        download_id: str | None = None
        try:
            result = await _generate_large_format_raster(
                image_path=str(image_path),
                lut_path=str(lut_path),
                source_basename="poster",
                recipe_overrides=None,
                recipe_override_masks_path=None,
                matched_rgb_path=str(matched_path),
                mask_solid_path=str(mask_path),
                material_matrix_path=str(material_path),
                total_width_mm=100.0,
                total_height_mm=80.0,
                tile_width_mm=50.0,
                tile_height_mm=40.0,
                request=request,
                session_data={},
                sid=sid,
                store=store,
                registry=registry,
                pool=SimpleNamespace(submit=AsyncMock(side_effect=_submit)),
            )

            download_id = result["download_url"].rsplit("/", 1)[-1]
            expected_bounds = [
                (slice(0, 4), slice(0, 5)),
                (slice(0, 4), slice(5, 10)),
                (slice(4, 8), slice(0, 5)),
                (slice(4, 8), slice(5, 10)),
            ]
            assert len(captured) == 4
            for tile, (ys, xs) in zip(captured, expected_bounds):
                assert tile["matched"].shape[:2] == tile["mask"].shape
                assert tile["matched"].shape[:2] == tile["material"].shape[:2]
                assert np.array_equal(tile["matched"], matched_rgb[ys, xs])
                assert np.array_equal(tile["mask"], mask_solid[ys, xs])
                assert np.array_equal(tile["material"], material_matrix[ys, xs])
                assert tile["reuse"] is True
                assert tile["recipe_masks"] is None
            assert route_local_paths
            assert all(not os.path.exists(path) for path in route_local_paths)
            assert matched_path.exists()
            assert mask_path.exists()
            assert material_path.exists()
        finally:
            if download_id is not None:
                registry.cleanup_file(download_id)
            store.clear_all()

    @pytest.mark.asyncio
    async def test_large_format_cached_raster_cleans_spatial_tile_paths_on_failure(
        self,
        tmp_path,
    ) -> None:
        image_path = tmp_path / "source.png"
        lut_path = tmp_path / "lut.npy"
        Image.fromarray(np.zeros((9, 13, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")
        matched_path = tmp_path / "matched.npy"
        mask_path = tmp_path / "mask.npy"
        material_path = tmp_path / "material.npy"
        np.save(matched_path, np.zeros((6, 8, 3), dtype=np.uint8))
        np.save(mask_path, np.ones((6, 8), dtype=bool))
        np.save(material_path, np.zeros((6, 8, 5), dtype=np.int16))
        route_local_paths: list[str] = []

        async def _fail(_fn, tile_path, _lut_path, tile_params):
            paths = [
                tile_params["matched_rgb_path"],
                tile_params["mask_solid_path"],
                tile_params["material_matrix_path"],
            ]
            assert all(path and os.path.exists(path) for path in paths)
            route_local_paths.extend([tile_path, *paths])
            raise RuntimeError("worker failed")

        store = SessionStore(ttl=1800)
        sid = store.create()
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        try:
            with pytest.raises(HTTPException) as exc_info:
                await _generate_large_format_raster(
                    image_path=str(image_path),
                    lut_path=str(lut_path),
                    source_basename="poster",
                    recipe_overrides=None,
                    recipe_override_masks_path=None,
                    matched_rgb_path=str(matched_path),
                    mask_solid_path=str(mask_path),
                    material_matrix_path=str(material_path),
                    total_width_mm=80.0,
                    total_height_mm=60.0,
                    tile_width_mm=80.0,
                    tile_height_mm=60.0,
                    request=request,
                    session_data={},
                    sid=sid,
                    store=store,
                    registry=FileRegistry(),
                    pool=SimpleNamespace(submit=AsyncMock(side_effect=_fail)),
                )

            assert exc_info.value.status_code == 500
            assert route_local_paths
            assert all(not os.path.exists(path) for path in route_local_paths)
            assert matched_path.exists()
            assert mask_path.exists()
            assert material_path.exists()
        finally:
            store.clear_all()


    @pytest.mark.asyncio
    async def test_large_format_cached_raster_uses_final_recipe_matrix_once(
        self,
        tmp_path,
    ) -> None:
        image_path = tmp_path / "source.png"
        lut_path = tmp_path / "lut.npy"
        Image.fromarray(np.zeros((11, 17, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")
        matched_rgb = np.full((4, 8, 3), [255, 0, 0], dtype=np.uint8)
        mask_solid = np.ones((4, 8), dtype=bool)
        final_material_matrix = np.full((4, 8, 5), 1, dtype=np.int16)
        final_material_matrix[:, 4:, :] = 2
        override_mask = np.zeros((4, 8), dtype=bool)
        override_mask[:2, 2:6] = True
        final_material_matrix[override_mask, :] = np.array(
            [3, 1, 3, 1, 3],
            dtype=np.int16,
        )

        matched_path = tmp_path / "matched.npy"
        mask_path = tmp_path / "mask.npy"
        material_path = tmp_path / "final-material.npy"
        recipe_masks_path = tmp_path / "recipe-masks.pkl"
        np.save(matched_path, matched_rgb)
        np.save(mask_path, mask_solid)
        np.save(material_path, final_material_matrix)
        with open(recipe_masks_path, "wb") as handle:
            pickle.dump({"region-1": override_mask}, handle)

        captured_matrices: list[np.ndarray] = []
        captured_masks_paths: list[str | None] = []

        async def _submit(_fn, _tile_path, _lut_path, tile_params):
            matched_tile = np.load(tile_params["matched_rgb_path"])
            mask_tile = np.load(tile_params["mask_solid_path"])
            material_tile = np.load(tile_params["material_matrix_path"])
            assert matched_tile.shape[:2] == mask_tile.shape == material_tile.shape[:2]
            captured_matrices.append(material_tile)
            captured_masks_paths.append(tile_params["recipe_override_masks_path"])
            output_path = tmp_path / f"recipe-tile-{len(captured_matrices)}.3mf"
            output_path.write_bytes(b"3mf")
            return {"threemf_path": str(output_path), "status_msg": "ok"}

        store = SessionStore(ttl=1800)
        registry = FileRegistry()
        sid = store.create()
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        download_id: str | None = None
        try:
            result = await _generate_large_format_raster(
                image_path=str(image_path),
                lut_path=str(lut_path),
                source_basename="poster",
                recipe_overrides=[
                    {
                        "region_id": "region-1",
                        "recipe": [3, 1, 3, 1, 3],
                        "layer_order": "Top2Bottom",
                    }
                ],
                recipe_override_masks_path=str(recipe_masks_path),
                matched_rgb_path=str(matched_path),
                mask_solid_path=str(mask_path),
                material_matrix_path=str(material_path),
                total_width_mm=80.0,
                total_height_mm=40.0,
                tile_width_mm=40.0,
                tile_height_mm=40.0,
                request=request,
                session_data={},
                sid=sid,
                store=store,
                registry=registry,
                pool=SimpleNamespace(submit=AsyncMock(side_effect=_submit)),
            )

            download_id = result["download_url"].rsplit("/", 1)[-1]
            assert len(captured_matrices) == 2
            assert np.array_equal(captured_matrices[0], final_material_matrix[:, :4])
            assert np.array_equal(captured_matrices[1], final_material_matrix[:, 4:])
            assert np.all(captured_matrices[0][0, 0] == 1)
            assert np.array_equal(
                captured_matrices[0][0, 2],
                np.array([3, 1, 3, 1, 3]),
            )
            assert np.all(captured_matrices[1][3, 3] == 2)
            assert captured_masks_paths == [None, None]
        finally:
            if download_id is not None:
                registry.cleanup_file(download_id)
            store.clear_all()

    @pytest.mark.asyncio
    async def test_large_format_cached_dynamic_material_raster_keeps_spatial_inputs(
        self,
        tmp_path,
    ) -> None:
        image_path = tmp_path / "source.png"
        Image.fromarray(np.zeros((15, 21, 4), dtype=np.uint8)).save(image_path)
        matched_rgb = np.arange(6 * 10 * 3, dtype=np.uint8).reshape(6, 10, 3)
        mask_solid = np.ones((6, 10), dtype=bool)
        material_matrix = np.arange(6 * 10 * 6, dtype=np.int32).reshape(6, 10, 6)
        quantized_image = np.flip(matched_rgb, axis=2).copy()
        matched_path = tmp_path / "matched.npy"
        mask_path = tmp_path / "mask.npy"
        material_path = tmp_path / "material.npy"
        quantized_path = tmp_path / "quantized.npy"
        np.save(matched_path, matched_rgb)
        np.save(mask_path, mask_solid)
        np.save(material_path, material_matrix)
        np.save(quantized_path, quantized_image)
        captured: list[dict[str, object]] = []

        async def _submit(_fn, _tile_path, _lut_path, tile_params):
            assert _fn.__name__ == "worker_generate_model"
            arrays = [
                np.load(tile_params["matched_rgb_path"]),
                np.load(tile_params["mask_solid_path"]),
                np.load(tile_params["material_matrix_path"]),
                np.load(tile_params["quantized_image_path"]),
            ]
            assert (
                arrays[0].shape[:2]
                == arrays[1].shape
                == arrays[2].shape[:2]
                == arrays[3].shape[:2]
            )
            captured.append(
                {
                    "arrays": arrays,
                    "material_source": tile_params["material_source"],
                    "reuse": tile_params["reuse_preview_analysis"],
                    "dynamic_enabled": tile_params[
                        "material_dynamic_layer_count_enabled"
                    ],
                    "dynamic_max": tile_params["material_max_layer_count"],
                }
            )
            output_path = tmp_path / f"archive-tile-{len(captured)}.3mf"
            output_path.write_bytes(b"3mf")
            return {"threemf_path": str(output_path), "status_msg": "ok"}

        store = SessionStore(ttl=1800)
        registry = FileRegistry()
        sid = store.create()
        request = LargeFormatConvertGenerateRequest(
            lut_name="__material_archive__",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        download_id: str | None = None
        try:
            result = await _generate_large_format_raster(
                image_path=str(image_path),
                lut_path="__material_archive__",
                source_basename="poster",
                recipe_overrides=None,
                recipe_override_masks_path=None,
                matched_rgb_path=str(matched_path),
                mask_solid_path=str(mask_path),
                material_matrix_path=str(material_path),
                quantized_image_path=str(quantized_path),
                total_width_mm=100.0,
                total_height_mm=60.0,
                tile_width_mm=50.0,
                tile_height_mm=30.0,
                request=request,
                session_data={
                    "material_source": "material_archive",
                    "selected_materials": ["mat-a", "mat-b"],
                    "material_layer_count": 6,
                    "material_layer_height_mm": 0.08,
                    "material_grid_resolution": 64,
                    "material_backing_material_index": 1,
                },
                sid=sid,
                store=store,
                registry=registry,
                pool=SimpleNamespace(submit=AsyncMock(side_effect=_submit)),
                dynamic_material_settings=(True, 5, 6, 0.5),
            )

            download_id = result["download_url"].rsplit("/", 1)[-1]
            assert len(captured) == 4
            assert all(item["material_source"] == "material_archive" for item in captured)
            assert all(item["reuse"] is True for item in captured)
            assert all(item["dynamic_enabled"] is True for item in captured)
            assert all(item["dynamic_max"] == 6 for item in captured)
            expected_quantized_tiles = [
                quantized_image[:3, :5],
                quantized_image[:3, 5:],
                quantized_image[3:, :5],
                quantized_image[3:, 5:],
            ]
            assert all(
                np.array_equal(item["arrays"][3], expected)
                for item, expected in zip(captured, expected_quantized_tiles)
            )
        finally:
            if download_id is not None:
                registry.cleanup_file(download_id)
            store.clear_all()

    @pytest.mark.asyncio
    async def test_large_format_dynamic_cached_analysis_requires_quantized_image(
        self,
        tmp_path,
    ) -> None:
        """Dynamic raster tiling rejects an incomplete cache before submitting tiles."""

        image_path = tmp_path / "source.png"
        Image.fromarray(np.zeros((6, 10, 3), dtype=np.uint8)).save(image_path)
        lut_path = tmp_path / "source.npy"
        lut_path.write_bytes(b"lut")
        matched_path = tmp_path / "matched.npy"
        mask_path = tmp_path / "mask.npy"
        material_path = tmp_path / "material.npy"
        np.save(matched_path, np.zeros((6, 10, 3), dtype=np.uint8))
        np.save(mask_path, np.ones((6, 10), dtype=bool))
        np.save(material_path, np.zeros((6, 10, 6), dtype=np.int32))

        store = SessionStore(ttl=1800)
        registry = FileRegistry()
        sid = store.create()
        pool = SimpleNamespace(submit=AsyncMock())
        request = LargeFormatConvertGenerateRequest(
            lut_name="__material_archive__",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        try:
            with pytest.raises(HTTPException) as exc_info:
                await _generate_large_format_raster(
                    image_path=str(image_path),
                    lut_path="__material_archive__",
                    source_basename="poster",
                    recipe_overrides=None,
                    recipe_override_masks_path=None,
                    matched_rgb_path=str(matched_path),
                    mask_solid_path=str(mask_path),
                    material_matrix_path=str(material_path),
                    total_width_mm=100.0,
                    total_height_mm=60.0,
                    tile_width_mm=50.0,
                    tile_height_mm=30.0,
                    request=request,
                    session_data={"material_source": "material_archive"},
                    sid=sid,
                    store=store,
                    registry=registry,
                    pool=pool,
                    dynamic_material_settings=(True, 5, 6, 0.5),
                )

            assert exc_info.value.status_code == 409
            assert (
                expired_preview_message(exc_info.value.detail)
                == LARGE_FORMAT_CACHED_ANALYSIS_INVALID_DETAIL
            )
            pool.submit.assert_not_called()
        finally:
            store.clear_all()

    def test_large_format_raster_recipe_override_only_slices_final_matrix_once(self) -> None:
        fd_img, image_path = tempfile.mkstemp(suffix=".png")
        os.close(fd_img)
        fd_lut, lut_path = tempfile.mkstemp(suffix=".npy")
        os.close(fd_lut)
        fd_mm, material_matrix_path = tempfile.mkstemp(suffix=".npy")
        os.close(fd_mm)
        fd_masks, recipe_override_masks_path = tempfile.mkstemp(suffix=".pkl")
        os.close(fd_masks)
        fd_3mf, threemf_path = tempfile.mkstemp(suffix=".3mf")
        os.close(fd_3mf)

        Image.fromarray(np.zeros((20, 20, 3), dtype=np.uint8)).save(image_path)
        with open(lut_path, "wb") as lut_file:
            lut_file.write(b"lut")
        np.save(material_matrix_path, np.zeros((4, 8, 5), dtype=np.uint8))
        authority_mask = np.zeros((4, 8), dtype=bool)
        authority_mask[:2, 2:6] = True
        with open(recipe_override_masks_path, "wb") as mask_file:
            pickle.dump({"region-1": authority_mask}, mask_file)
        with open(threemf_path, "wb") as threemf_file:
            threemf_file.write(b"3mf")

        store = SessionStore(ttl=1800)
        registry = FileRegistry()
        sid = store.create()
        store.put(sid, "preview_cache", {"target_w": 8, "target_h": 4})
        store.put(sid, "heightmap_grayscale", np.arange(20 * 20, dtype=np.uint8).reshape(20, 20))
        mock_pool = MagicMock(spec=WorkerPoolManager)
        captured_paths: list[str] = []
        captured_shapes: dict[str, tuple[int, ...]] = {}
        captured_recipe_mask_paths: list[str | None] = []
        captured_authority_masks: list[np.ndarray] = []
        captured_reuse_flags: list[bool] = []

        async def _mock_submit(_fn, _tile_path, _lut_path, tile_params):
            matrix_path = tile_params["material_matrix_path"]
            masks_path = tile_params["recipe_override_masks_path"]
            authority_mask_path = tile_params[
                "final_material_matrix_authority_mask_path"
            ]
            heightmap_path = tile_params["heightmap_path"]
            captured_paths.extend(
                [
                    _tile_path,
                    heightmap_path,
                    matrix_path,
                    authority_mask_path,
                ]
            )
            captured_shapes["matrix"] = tuple(np.load(matrix_path).shape)
            captured_recipe_mask_paths.append(masks_path)
            captured_authority_masks.append(np.load(authority_mask_path))
            captured_reuse_flags.append(bool(tile_params["reuse_preview_analysis"]))
            assert tile_params["final_material_matrix_is_authoritative"] is True
            assert tile_params["matched_rgb_path"] is None
            assert tile_params["mask_solid_path"] is None
            with Image.open(heightmap_path) as hm_img:
                captured_shapes["heightmap"] = hm_img.size
            with Image.open(_tile_path) as tile_img:
                captured_shapes["tile"] = tile_img.size
            return {
                "threemf_path": threemf_path,
                "status_msg": "ok",
            }

        mock_pool.submit = AsyncMock(side_effect=_mock_submit)
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
            enable_relief=True,
            height_mode="heightmap",
        )

        try:
            result = asyncio.run(
                _generate_large_format_raster(
                    image_path=image_path,
                    lut_path=lut_path,
                    source_basename="poster",
                    recipe_overrides=[
                        {
                            "region_id": "region-1",
                            "recipe": [1, 1, 1, 1, 1],
                            "layer_order": "Top2Bottom",
                        }
                    ],
                    recipe_override_masks_path=recipe_override_masks_path,
                    material_matrix_path=material_matrix_path,
                    final_material_matrix_is_authoritative=True,
                    total_width_mm=80.0,
                    total_height_mm=40.0,
                    tile_width_mm=40.0,
                    tile_height_mm=40.0,
                    request=request,
                    session_data={
                        "preview_cache": {"target_w": 8, "target_h": 4},
                        "heightmap_grayscale": np.arange(20 * 20, dtype=np.uint8).reshape(20, 20),
                    },
                    sid=sid,
                    store=store,
                    registry=registry,
                    pool=mock_pool,
                )
            )

            download_id = result["download_url"].rsplit("/", 1)[-1]
            zip_path, _filename = registry.resolve(download_id)
            assert os.path.exists(zip_path)
            assert captured_shapes["matrix"] == (4, 4, 5)
            assert captured_shapes["tile"] == (10, 20)
            assert captured_shapes["heightmap"] == (10, 20)
            assert captured_recipe_mask_paths == [None, None]
            assert np.array_equal(captured_authority_masks[0], authority_mask[:, :4])
            assert np.array_equal(captured_authority_masks[1], authority_mask[:, 4:])
            assert captured_reuse_flags == [False, False]
            assert captured_paths
            assert all(not os.path.exists(path) for path in captured_paths)
            entry = registry.get_entry(download_id)
            assert entry is not None
            assert entry["lifecycle"] == "ephemeral"
            assert zip_path not in set(store.get_temp_file_paths(sid))
        finally:
            store.clear_all()
            for path in (image_path, lut_path, material_matrix_path, recipe_override_masks_path, threemf_path):
                if os.path.exists(path):
                    os.unlink(path)

    @pytest.mark.asyncio
    async def test_recipe_authority_survives_non_divisible_route_and_fresh_s02_grids(
        self,
        tmp_path,
        monkeypatch,
    ) -> None:
        """Four physical tiles align recipe authority to each fresh S02 grid.

        LUT and material-archive entry points have equivalent direct S02→S03
        coverage in ``test_pipeline_step_modules_unit.py``. This route-level
        test exercises their shared recipe-authority alignment after the real
        19×13 source and 100×68 recipe cache are cropped into four tiles.
        """

        from core.image_processing import (
            LuminaImageProcessor as RealLuminaImageProcessor,
        )
        from core.pipeline import s02_image_processing
        from core.pipeline import s03_color_replacement

        image_path = tmp_path / "source.png"
        lut_path = tmp_path / "lut.npy"
        material_matrix_path = tmp_path / "final-material.npy"
        recipe_masks_path = tmp_path / "recipe-masks.pkl"
        Image.fromarray(np.zeros((13, 19, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")

        final_material_matrix = np.ones((68, 100, 5), dtype=np.int16)
        authority_mask = np.zeros((68, 100), dtype=bool)
        authority_mask[5:35, 5:45] = True
        authority_mask[5:35, 55:95] = True
        authority_mask[43:65, 5:45] = True
        authority_mask[43:65, 55:95] = True
        final_material_matrix[authority_mask] = 7
        np.save(material_matrix_path, final_material_matrix)
        with open(recipe_masks_path, "wb") as handle:
            pickle.dump({"region-1": authority_mask}, handle)

        class _FakeTree:
            @staticmethod
            def query(_values):
                return np.array([0.0]), np.array([1])

        class _GridOnlyProcessor:
            def __init__(self, *_args, **_kwargs) -> None:
                self.enable_cleanup = True
                self.last_match_info = None
                self.ucs_tree = _FakeTree()
                self.ref_stacks = np.array(
                    [[1, 1, 1, 1, 1], [2, 2, 2, 2, 2]],
                    dtype=np.int16,
                )
                self.lut_rgb = np.array(
                    [[255, 0, 0], [0, 255, 0]],
                    dtype=np.uint8,
                )

            @staticmethod
            def _rgb_to_lab(values: np.ndarray) -> np.ndarray:
                return np.asarray(values, dtype=np.float64)

            def process_image(
                self,
                *,
                image_path: str,
                target_width_mm: float,
                modeling_mode,
                **_kwargs,
            ) -> dict:
                with Image.open(image_path) as tile_image:
                    target_w, target_h, pixel_scale = (
                        RealLuminaImageProcessor._calc_dimensions(
                            self,
                            tile_image,
                            target_width_mm,
                            modeling_mode,
                        )
                    )
                return {
                    "matched_rgb": np.full(
                        (target_h, target_w, 3),
                        [255, 0, 0],
                        dtype=np.uint8,
                    ),
                    "material_matrix": np.ones(
                        (target_h, target_w, 5),
                        dtype=np.int16,
                    ),
                    "mask_solid": np.ones((target_h, target_w), dtype=bool),
                    "dimensions": (target_w, target_h),
                    "pixel_scale": pixel_scale,
                    "mode_info": {"mode": modeling_mode},
                }

        monkeypatch.setattr(s02_image_processing, "LUTManager", None)
        monkeypatch.setattr(
            s02_image_processing,
            "LuminaImageProcessor",
            _GridOnlyProcessor,
        )

        observed: list[dict[str, tuple[int, int]]] = []
        worker_outputs: list[str] = []

        async def _submit(_fn, tile_path, worker_lut_path, tile_params):
            with Image.open(tile_path) as tile_image:
                source_shape = (tile_image.height, tile_image.width)
            matrix_crop = np.load(
                tile_params["material_matrix_path"],
                allow_pickle=False,
            )
            authority_crop = np.load(
                tile_params["final_material_matrix_authority_mask_path"],
                allow_pickle=False,
            )
            ctx = dict(tile_params)
            ctx.update(
                {
                    "actual_lut_path": worker_lut_path,
                    "image_path": tile_path,
                }
            )
            after_s02 = s02_image_processing.run(ctx)
            after_s03 = s03_color_replacement.run(after_s02)

            target_shape = after_s03["material_matrix"].shape[:2]
            expected_authority = np.asarray(
                Image.fromarray(authority_crop.astype(np.uint8)).resize(
                    (target_shape[1], target_shape[0]),
                    resample=Image.Resampling.NEAREST,
                ),
                dtype=bool,
            )
            assert np.any(expected_authority)
            assert np.any(~expected_authority)
            assert np.all(
                after_s03["material_matrix"][expected_authority] == 7
            )
            assert np.all(
                after_s03["material_matrix"][~expected_authority] == 2
            )
            observed.append(
                {
                    "source": source_shape,
                    "cache": matrix_crop.shape[:2],
                    "fresh": target_shape,
                }
            )
            output_path = tmp_path / f"tile-{len(observed)}.3mf"
            output_path.write_bytes(b"3mf")
            worker_outputs.append(str(output_path))
            return {"threemf_path": str(output_path), "status_msg": "ok"}

        store = SessionStore(ttl=1800)
        registry = FileRegistry()
        sid = store.create()
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        download_id: str | None = None
        try:
            result = await _generate_large_format_raster(
                image_path=str(image_path),
                lut_path=str(lut_path),
                source_basename="poster",
                recipe_overrides=[
                    {
                        "region_id": "region-1",
                        "recipe": [7, 7, 7, 7, 7],
                        "layer_order": "Top2Bottom",
                    }
                ],
                recipe_override_masks_path=str(recipe_masks_path),
                material_matrix_path=str(material_matrix_path),
                final_material_matrix_is_authoritative=True,
                total_width_mm=10.0,
                total_height_mm=6.8,
                tile_width_mm=5.0,
                tile_height_mm=4.0,
                request=request,
                session_data={
                    "replacement_regions": [
                        {
                            "quantized_hex": "#ff0000",
                            "matched_hex": "#ff0000",
                            "replacement_hex": "#00ff00",
                        }
                    ]
                },
                sid=sid,
                store=store,
                registry=registry,
                pool=SimpleNamespace(submit=AsyncMock(side_effect=_submit)),
            )

            download_id = result["download_url"].rsplit("/", 1)[-1]
            assert observed == [
                {"source": (8, 10), "cache": (40, 50), "fresh": (40, 50)},
                {"source": (8, 9), "cache": (40, 50), "fresh": (44, 50)},
                {"source": (5, 10), "cache": (28, 50), "fresh": (25, 50)},
                {"source": (5, 9), "cache": (28, 50), "fresh": (27, 50)},
            ]
        finally:
            if download_id is not None:
                registry.cleanup_file(download_id)
            store.clear_all()
            for output_path in worker_outputs:
                if os.path.exists(output_path):
                    os.unlink(output_path)

    @pytest.mark.asyncio
    async def test_large_format_recipe_authority_mask_tile_path_cleans_on_failure(
        self,
        tmp_path,
    ) -> None:
        image_path = tmp_path / "source.png"
        lut_path = tmp_path / "lut.npy"
        material_matrix_path = tmp_path / "final-material.npy"
        recipe_masks_path = tmp_path / "recipe-masks.pkl"
        Image.fromarray(np.zeros((20, 20, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")
        np.save(
            material_matrix_path,
            np.zeros((4, 4, 5), dtype=np.int16),
        )
        with open(recipe_masks_path, "wb") as handle:
            pickle.dump(
                {"region-1": np.eye(4, dtype=bool)},
                handle,
            )

        route_local_paths: list[str] = []

        async def _fail(_fn, tile_path, _lut_path, tile_params):
            paths = [
                tile_path,
                tile_params["material_matrix_path"],
                tile_params["final_material_matrix_authority_mask_path"],
            ]
            assert all(path and os.path.exists(path) for path in paths)
            route_local_paths.extend(paths)
            raise RuntimeError("worker failed")

        store = SessionStore(ttl=1800)
        sid = store.create()
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )
        try:
            with pytest.raises(HTTPException) as exc_info:
                await _generate_large_format_raster(
                    image_path=str(image_path),
                    lut_path=str(lut_path),
                    source_basename="poster",
                    recipe_overrides=[
                        {
                            "region_id": "region-1",
                            "recipe": [1, 1, 1, 1, 1],
                            "layer_order": "Top2Bottom",
                        }
                    ],
                    recipe_override_masks_path=str(recipe_masks_path),
                    material_matrix_path=str(material_matrix_path),
                    final_material_matrix_is_authoritative=True,
                    total_width_mm=40.0,
                    total_height_mm=40.0,
                    tile_width_mm=40.0,
                    tile_height_mm=40.0,
                    request=request,
                    session_data={},
                    sid=sid,
                    store=store,
                    registry=FileRegistry(),
                    pool=SimpleNamespace(submit=AsyncMock(side_effect=_fail)),
                )

            assert exc_info.value.status_code == 500
            assert route_local_paths
            assert all(not os.path.exists(path) for path in route_local_paths)
            assert material_matrix_path.exists()
            assert recipe_masks_path.exists()
        finally:
            store.clear_all()


    def test_large_format_raster_all_tile_failure_sanitizes_status_message(self) -> None:
        fd_img, image_path = tempfile.mkstemp(suffix=".png")
        os.close(fd_img)
        fd_lut, lut_path = tempfile.mkstemp(suffix=".npy")
        os.close(fd_lut)
        private_path = "/Users/min/private/tile-R1C1.3mf"
        log_calls: list[tuple[str, str, dict[str, object]]] = []

        def _capturing_safe_log(level: str, event: str, **fields: object) -> None:
            log_calls.append((level, event, fields))

        Image.fromarray(np.zeros((10, 10, 3), dtype=np.uint8)).save(image_path)
        with open(lut_path, "wb") as lut_file:
            lut_file.write(b"lut")

        store = SessionStore(ttl=1800)
        registry = FileRegistry()
        sid = store.create()
        mock_pool = MagicMock(spec=WorkerPoolManager)
        mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": None,
                "status_msg": f"cannot write {private_path}: Permission denied",
            }
        )
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )

        try:
            with (
                patch(
                    "api.routers.converter.generate._safe_log",
                    side_effect=_capturing_safe_log,
                ),
                pytest.raises(HTTPException) as exc_info,
            ):
                asyncio.run(
                    _generate_large_format_raster(
                        image_path=image_path,
                        lut_path=lut_path,
                        source_basename="poster",
                        recipe_overrides=None,
                        recipe_override_masks_path=None,
                        material_matrix_path=None,
                        total_width_mm=40.0,
                        total_height_mm=40.0,
                        tile_width_mm=40.0,
                        tile_height_mm=40.0,
                        request=request,
                        session_data={},
                        sid=sid,
                        store=store,
                        registry=registry,
                        pool=mock_pool,
                    )
                )

            assert exc_info.value.status_code == 500
            detail = exc_info.value.detail
            assert detail["stage"] == 'large_format'
            assert detail["recoverable"] is False
            detail = str(exc_info.value.detail)
            assert private_path in str(detail)
            assert "Permission denied" in str(detail)
            assert "All tiles failed" not in str(detail)
            failure_logs = [
                (level, fields)
                for level, event, fields in log_calls
                if event == "converter_large_format_failed"
            ]
            assert len(failure_logs) == 1
            level, fields = failure_logs[0]
            assert level == "error"
            assert fields["session_id"] == sid
            assert fields["failure_kind"] == "tile_failed"
            assert fields["error_type"] == "LargeFormatTileFailure"
            assert private_path in str(fields["error_message"])
            assert "Permission denied" in str(fields["error_message"])
        finally:
            store.clear_all()
            for path in (image_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_recipe_override_matrix_load_failure_is_sanitized(self) -> None:
        fd_img, image_path = tempfile.mkstemp(suffix=".png")
        os.close(fd_img)
        fd_lut, lut_path = tempfile.mkstemp(suffix=".npy")
        os.close(fd_lut)
        private_path = "/Users/min/private/material-matrix.npy"
        log_calls: list[tuple[str, str, dict[str, object]]] = []

        def _capturing_safe_log(level: str, event: str, **fields: object) -> None:
            log_calls.append((level, event, fields))

        Image.fromarray(np.zeros((10, 10, 3), dtype=np.uint8)).save(image_path)
        with open(lut_path, "wb") as lut_file:
            lut_file.write(b"lut")

        store = SessionStore(ttl=1800)
        registry = FileRegistry()
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )

        try:
            with (
                patch(
                    "api.routers.converter.generate.np.load",
                    side_effect=OSError(
                        f"cannot load {private_path}: Permission denied"
                    ),
                ),
                patch(
                    "api.routers.converter.generate._safe_log",
                    side_effect=_capturing_safe_log,
                ),
                pytest.raises(HTTPException) as exc_info,
            ):
                asyncio.run(
                    _generate_large_format_raster(
                        image_path=image_path,
                        lut_path=lut_path,
                        source_basename="poster",
                        recipe_overrides=[
                            {"region_id": "r1", "recipe": [1, 1, 1, 1, 1]},
                        ],
                        recipe_override_masks_path=None,
                        material_matrix_path=private_path,
                        total_width_mm=40.0,
                        total_height_mm=40.0,
                        tile_width_mm=40.0,
                        tile_height_mm=40.0,
                        request=request,
                        session_data={},
                        sid="large-format-session",
                        store=store,
                        registry=registry,
                        pool=MagicMock(spec=WorkerPoolManager),
                    )
                )

            assert exc_info.value.status_code == 409
            assert expired_preview_message(exc_info.value.detail) == (
                "Large-format recipe override data could not be loaded. Re-run preview and try again."
            )
            detail = str(exc_info.value.detail)
            assert private_path not in str(detail)
            assert "Permission denied" not in str(detail)
            failure_logs = [
                (level, fields)
                for level, event, fields in log_calls
                if event == "converter_large_format_failed"
            ]
            assert len(failure_logs) == 1
            level, fields = failure_logs[0]
            assert level == "error"
            assert fields["session_id"] == "large-format-session"
            assert fields["failure_kind"] == "recipe_override_matrix"
            assert fields["error_type"] == "OSError"
            assert fields["artifact_role"] == "material_matrix"
            assert fields["path"] == private_path
            assert private_path in str(fields["error_message"])
            assert "Permission denied" in str(fields["error_message"])
        finally:
            store.clear_all()
            for path in (image_path, lut_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_recipe_override_masks_load_failure_is_sanitized(self) -> None:
        fd_img, image_path = tempfile.mkstemp(suffix=".png")
        os.close(fd_img)
        fd_lut, lut_path = tempfile.mkstemp(suffix=".npy")
        os.close(fd_lut)
        fd_masks, masks_path = tempfile.mkstemp(suffix=".pkl")
        os.close(fd_masks)
        private_path = "/Users/min/private/recipe-masks.pkl"
        log_calls: list[tuple[str, str, dict[str, object]]] = []

        def _capturing_safe_log(level: str, event: str, **fields: object) -> None:
            log_calls.append((level, event, fields))

        Image.fromarray(np.zeros((10, 10, 3), dtype=np.uint8)).save(image_path)
        with open(lut_path, "wb") as lut_file:
            lut_file.write(b"lut")

        store = SessionStore(ttl=1800)
        registry = FileRegistry()
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )

        try:
            with (
                patch(
                    "api.routers.converter.generate.np.load",
                    return_value=np.zeros((10, 10, 5), dtype=np.int16),
                ),
                patch(
                    "api.routers.converter.generate.pickle.load",
                    side_effect=pickle.UnpicklingError(
                        f"cannot load {private_path}: Permission denied"
                    ),
                ),
                patch(
                    "api.routers.converter.generate._safe_log",
                    side_effect=_capturing_safe_log,
                ),
                pytest.raises(HTTPException) as exc_info,
            ):
                asyncio.run(
                    _generate_large_format_raster(
                        image_path=image_path,
                        lut_path=lut_path,
                        source_basename="poster",
                        recipe_overrides=[
                            {"region_id": "r1", "recipe": [1, 1, 1, 1, 1]},
                        ],
                        recipe_override_masks_path=masks_path,
                        material_matrix_path="/tmp/material-matrix.npy",
                        total_width_mm=40.0,
                        total_height_mm=40.0,
                        tile_width_mm=40.0,
                        tile_height_mm=40.0,
                        request=request,
                        session_data={},
                        sid="large-format-session",
                        store=store,
                        registry=registry,
                        pool=MagicMock(spec=WorkerPoolManager),
                    )
                )

            assert exc_info.value.status_code == 409
            assert expired_preview_message(exc_info.value.detail) == (
                "Large-format recipe override data could not be loaded. Re-run preview and try again."
            )
            detail = str(exc_info.value.detail)
            assert private_path not in str(detail)
            assert "Permission denied" not in str(detail)
            failure_logs = [
                (level, fields)
                for level, event, fields in log_calls
                if event == "converter_large_format_failed"
            ]
            assert len(failure_logs) == 1
            level, fields = failure_logs[0]
            assert level == "error"
            assert fields["session_id"] == "large-format-session"
            assert fields["failure_kind"] == "recipe_override_masks"
            assert fields["error_type"] == "UnpicklingError"
            assert fields["artifact_role"] == "recipe_override_masks"
            assert fields["path"] == masks_path
            assert private_path in str(fields["error_message"])
            assert "Permission denied" in str(fields["error_message"])
        finally:
            store.clear_all()
            for path in (image_path, lut_path, masks_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_svg_fallback_success_cleans_route_local_png(self) -> None:
        sid, _svg_path, _lut_path = _create_svg_session(_test_store, native_tiling_supported=False)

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

        raster_response = {
            "status": "ok",
            "message": "raster",
            "download_url": "/api/files/raster",
            "tile_count": 4,
            "grid_cols": 2,
            "grid_rows": 2,
            "warnings": ["Raster fallback was used for this large-format SVG request."],
        }
        captured = {"image_path": "unset", "svg_fallback_path": "unset"}

        def _fake_raster_helper(**kwargs):
            captured["image_path"] = kwargs["image_path"]
            captured["svg_fallback_path"] = kwargs["svg_fallback_path"]
            return raster_response

        with patch(
            "api.routers.converter.generate._generate_large_format_raster",
            side_effect=_fake_raster_helper,
        ):
            response = client.post("/api/convert/generate-large-format", json=payload)

        assert response.status_code == 200
        assert captured["image_path"] is None
        assert captured["svg_fallback_path"] == _svg_path

    def test_large_format_raster_helper_deletes_tile_3mf_and_glb_after_packaging(self) -> None:
        fd_img, image_path = tempfile.mkstemp(suffix=".png")
        os.close(fd_img)
        fd_lut, lut_path = tempfile.mkstemp(suffix=".npy")
        os.close(fd_lut)
        fd_3mf, threemf_path = tempfile.mkstemp(suffix=".3mf")
        os.close(fd_3mf)
        fd_glb, glb_path = tempfile.mkstemp(suffix=".glb")
        os.close(fd_glb)

        Image.fromarray(np.zeros((10, 10, 3), dtype=np.uint8)).save(image_path)
        with open(lut_path, "wb") as lut_file:
            lut_file.write(b"lut")
        with open(threemf_path, "wb") as threemf_file:
            threemf_file.write(b"3mf")
        with open(glb_path, "wb") as glb_file:
            glb_file.write(b"glb")

        store = SessionStore(ttl=1800)
        registry = FileRegistry()
        sid = store.create()
        mock_pool = MagicMock(spec=WorkerPoolManager)
        mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": threemf_path,
                "glb_path": glb_path,
                "status_msg": "ok",
            }
        )
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )

        try:
            result = asyncio.run(
                _generate_large_format_raster(
                    image_path=image_path,
                    lut_path=lut_path,
                    source_basename="poster",
                    recipe_overrides=None,
                    recipe_override_masks_path=None,
                    material_matrix_path=None,
                    total_width_mm=40.0,
                    total_height_mm=40.0,
                    tile_width_mm=40.0,
                    tile_height_mm=40.0,
                    request=request,
                    session_data={},
                    sid=sid,
                    store=store,
                    registry=registry,
                    pool=mock_pool,
                )
            )

            download_id = result["download_url"].rsplit("/", 1)[-1]
            zip_path, _filename = registry.resolve(download_id)
            assert os.path.exists(zip_path)
            assert not os.path.exists(threemf_path)
            assert not os.path.exists(glb_path)
        finally:
            store.clear_all()
            for path in (image_path, lut_path, threemf_path, glb_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_raster_helper_cleans_collected_outputs_when_zip_creation_fails(self) -> None:
        fd_img, image_path = tempfile.mkstemp(suffix=".png")
        os.close(fd_img)
        fd_lut, lut_path = tempfile.mkstemp(suffix=".npy")
        os.close(fd_lut)
        fd_3mf, threemf_path = tempfile.mkstemp(suffix=".3mf")
        os.close(fd_3mf)
        fd_glb, glb_path = tempfile.mkstemp(suffix=".glb")
        os.close(fd_glb)

        Image.fromarray(np.zeros((10, 10, 3), dtype=np.uint8)).save(image_path)
        with open(lut_path, "wb") as lut_file:
            lut_file.write(b"lut")
        with open(threemf_path, "wb") as threemf_file:
            threemf_file.write(b"3mf")
        with open(glb_path, "wb") as glb_file:
            glb_file.write(b"glb")

        store = SessionStore(ttl=1800)
        registry = FileRegistry()
        sid = store.create()
        mock_pool = MagicMock(spec=WorkerPoolManager)
        mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": threemf_path,
                "glb_path": glb_path,
                "status_msg": "ok",
            }
        )
        request = LargeFormatConvertGenerateRequest(
            lut_name="test_lut",
            modeling_mode=ModelingMode.HIGH_FIDELITY,
        )

        try:
            with patch("api.routers.converter.generate.zipfile.ZipFile", side_effect=RuntimeError("zip failed")):
                with pytest.raises(RuntimeError, match="zip failed"):
                    asyncio.run(
                        _generate_large_format_raster(
                            image_path=image_path,
                            lut_path=lut_path,
                            source_basename="poster",
                            recipe_overrides=None,
                            recipe_override_masks_path=None,
                            material_matrix_path=None,
                            total_width_mm=40.0,
                            total_height_mm=40.0,
                            tile_width_mm=40.0,
                            tile_height_mm=40.0,
                            request=request,
                            session_data={},
                            sid=sid,
                            store=store,
                            registry=registry,
                            pool=mock_pool,
                        )
                    )

            assert not os.path.exists(threemf_path)
            assert not os.path.exists(glb_path)
        finally:
            store.clear_all()
            for path in (image_path, lut_path, threemf_path, glb_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_large_format_rejects_fridge_magnet_flag_even_with_empty_list(self) -> None:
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
                    "fridge_magnets": [],
                },
            },
        }

        response = client.post("/api/convert/generate-large-format", json=payload)

        assert response.status_code == 422
        assert "fridge magnet" in response.json()["detail"].lower()
