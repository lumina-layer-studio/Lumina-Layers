"""Converter generate route: request parameters reach the worker.

Covers parameter forwarding to the worker pool, viewing face, stale editor
revisions, immutable editor snapshots, embedded warnings, colour cards,
build plates, download naming and base-layer modifier compatibility.
"""

from __future__ import annotations

import json
import os
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
import numpy as np
from PIL import Image
import pytest

from api.preview_cache_artifacts import externalize_preview_cache
from api.routers.converter.generate import _validate_native_vector_relief_compatibility
from api.schemas.converter import ColorMode, ConvertGenerateRequest, ModelingMode, StructureMode
from api.schemas.system import UserSettings
from config import ModelingMode as CoreModelingMode
from tests.structured_error_assertions import assert_internal_error

from helpers_converter_generate import (
    _create_session_with_preview_and_files,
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


def test_generate_response_exposes_worker_pool_timing() -> None:
    sid = _create_session_with_preview_and_files(_test_store)
    worker_result = {
        "threemf_path": "/tmp/timed-out.3mf",
        "glb_path": None,
        "status_msg": "OK",
    }
    _mock_pool.submit_timed = AsyncMock(
        return_value=(
            worker_result,
            {
                "queue_wait_s": 0.2,
                "worker_execution_s": 0.8,
                "result_delivery_s": 0.03,
                "pool_roundtrip_s": 1.03,
            },
        )
    )
    payload = {
        "session_id": sid,
        "params": {
            "lut_name": "test_lut",
            "modeling_mode": "high-fidelity",
        },
    }

    with patch("os.path.exists", return_value=True):
        response = client.post("/api/convert/generate", json=payload)

    assert response.status_code == 200, response.text
    performance = response.json()["performance_timing"]
    assert performance["queue_wait_ms"] == 200.0
    assert performance["worker_execution_ms"] == 800.0
    assert performance["result_delivery_ms"] == 30.0
    assert performance["endpoint_post_worker_ms"] >= 0.0


@pytest.mark.parametrize(("extra", "expected"), [({}, "down"), ({"face_orientation": "up"}, "up")])
def test_generate_single_viewing_face_reaches_worker(extra, expected) -> None:
    from core.print_layers import resolve_export_plan

    sid = _create_session_with_preview_and_files(_test_store)
    _mock_pool.submit = AsyncMock(return_value={"threemf_path": "/tmp/out.3mf", "glb_path": None, "status_msg": "OK"})
    with patch("os.path.exists", return_value=True):
        response = client.post("/api/convert/generate", json={
            "session_id": sid, "params": {"lut_name": "test_lut", "structure_mode": "Single-sided", **extra},
        })
    assert response.status_code == 200, response.text
    assert resolve_export_plan(_mock_pool.submit.call_args.args[3]).structure.face == expected


def test_generate_invalid_viewing_face_is_rejected_before_work() -> None:
    response = client.post("/api/convert/generate", json={
        "session_id": "test", "params": {"lut_name": "test_lut", "face_orientation": "sideways"},
    })
    assert response.status_code == 422
    assert any(error["loc"][-1] == "face_orientation" for error in response.json()["detail"])


def test_generate_rejects_stale_editor_content_revision_before_worker() -> None:
    """Generation must not combine a stale editor snapshot with current cache."""

    sid = _create_session_with_preview_and_files(_test_store)
    _test_store.put(sid, "visible_region_cache_generation", 7)
    _mock_pool.submit = AsyncMock()
    payload = {
        "session_id": sid,
        "params": {
            "lut_name": "test_lut",
            "modeling_mode": "high-fidelity",
            "editor_content_revision": 6,
        },
    }

    with patch("os.path.exists", return_value=True):
        response = client.post("/api/convert/generate", json=payload)

    assert response.status_code == 409, response.text
    assert "Visible content changed" in response.json()["detail"]
    _mock_pool.submit.assert_not_called()


def test_generate_rejects_stale_selection_revision_before_worker() -> None:
    """Generation must bind both content and shared-selection revisions."""

    sid = _create_session_with_preview_and_files(_test_store)
    _test_store.put(sid, "editor_selection_revision", 3)
    _mock_pool.submit = AsyncMock()
    payload = {
        "session_id": sid,
        "params": {
            "lut_name": "test_lut",
            "modeling_mode": "high-fidelity",
            "selection_revision": 2,
        },
    }

    with patch("os.path.exists", return_value=True):
        response = client.post("/api/convert/generate", json=payload)

    assert response.status_code == 409, response.text
    assert "selection changed" in response.json()["detail"].lower()
    _mock_pool.submit.assert_not_called()


def test_generate_worker_receives_immutable_editor_snapshot_when_store_changes_after_assembly() -> None:
    """A store edit after input assembly cannot mutate the enqueued worker args."""

    sid = _create_session_with_preview_and_files(_test_store)
    old_regions = [
        {
            "selected_color": "#ff0000",
            "replacement_color": "#00ff00",
        }
    ]
    _test_store.put(sid, "replacement_regions", old_regions)
    _test_store.put(sid, "editor_content_revision", 1)
    worker_params_seen: dict[str, object] = {}

    async def submit_after_store_edit(*args: object, **kwargs: object) -> tuple[dict[str, object], dict[str, float]]:
        worker_params_seen.update(args[3])
        # Simulate a real edit arriving after generation assembled its
        # request but before the worker consumes it.
        _test_store.put(sid, "replacement_regions", [{"selected_color": "#0000ff"}])
        _test_store.put(sid, "editor_content_revision", 2)
        return (
            {
                "threemf_path": "/tmp/stale-generation.3mf",
                "glb_path": None,
                "status_msg": "OK",
            },
            {},
        )

    _mock_pool.submit_timed = AsyncMock(side_effect=submit_after_store_edit)
    payload = {
        "session_id": sid,
        "params": {
            "lut_name": "test_lut",
            "modeling_mode": "high-fidelity",
            "editor_content_revision": 1,
        },
    }

    with patch("os.path.exists", return_value=True):
        response = client.post("/api/convert/generate", json=payload)

    assert response.status_code == 409, response.text
    assert worker_params_seen["replacement_regions"] == old_regions
    assert "Editor content changed" in response.json()["detail"]


def test_generate_response_forwards_embedded_wipe_tower_warning() -> None:
    sid = _create_session_with_preview_and_files(_test_store)
    _mock_pool.submit = AsyncMock(
        return_value={
            "threemf_path": "/tmp/manual-adjustment.3mf",
            "glb_path": None,
            "status_msg": "OK",
        }
    )
    payload = {
        "session_id": sid,
        "params": {
            "lut_name": "test_lut",
            "modeling_mode": "high-fidelity",
        },
    }

    with (
        patch("os.path.exists", return_value=True),
        patch(
            "api.routers.converter.generate.read_export_warnings",
            return_value=["wipe_tower_manual_adjustment_required", "anycubic_save_copy_fine_layer_notice"],
        ),
    ):
        response = client.post("/api/convert/generate", json=payload)

    assert response.status_code == 200, response.text
    assert response.json()["warnings"] == [
        "wipe_tower_manual_adjustment_required", "anycubic_save_copy_fine_layer_notice",
    ]


def test_color_card_response_forwards_only_embedded_wipe_tower_warnings(
    tmp_path: Path,
) -> None:
    """Color-card responses expose the warning embedded in the final 3MF."""

    _test_store.clear_all()
    _test_registry.clear_all()
    warning_code = "wipe_tower_manual_adjustment_required"

    for case_name, requires_manual_adjustment, expected_warnings in (
        ("manual", True, [warning_code]),
        ("safe", False, []),
    ):
        output_path = tmp_path / f"color-card-{case_name}.3mf"
        with zipfile.ZipFile(output_path, "w") as package:
            package.writestr(
                "Metadata/lumina_wipe_tower_placement.json",
                json.dumps(
                    {
                        "requires_manual_adjustment": requires_manual_adjustment,
                        "warning_code": (
                            warning_code if requires_manual_adjustment else None
                        ),
                    }
                ),
            )

        lut_path = tmp_path / f"color-card-{case_name}.npy"
        np.save(lut_path, np.zeros((1, 3), dtype=np.uint8))
        svg_path = tmp_path / f"color-card-{case_name}.svg"
        svg_path.write_text("<svg/>", encoding="utf-8")
        sid = _test_store.create()
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "color_palette": [{"hex": "#ff0000"}],
                "color_mode": "4-Color (RYBW)",
            },
        )
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": str(output_path),
                "glb_path": None,
                "status_msg": "OK",
            },
        )

        try:
            with patch(
                "core.color_card.generate_color_card_svg",
                return_value=str(svg_path),
            ):
                response = client.post(
                    "/api/convert/color-card",
                    json={"session_id": sid},
                )

            assert response.status_code == 200, response.text
            assert response.json()["warnings"] == expected_warnings
            assert response.json()["warnings"].count(warning_code) <= 1
        finally:
            _test_store.close(sid)
            _test_registry.clear_all()


def test_generate_rejects_unsupported_build_plate_before_worker() -> None:
    sid = _create_session_with_preview_and_files(_test_store)
    _mock_pool.submit = AsyncMock()
    payload = {
        "session_id": sid,
        "params": {
            "lut_name": "test_lut",
            "printer_id": "bambu-h2d",
            "slicer": "BambuStudio",
            "nozzle_size": "0.4",
            "device_profile_id": "BambuStudio:bbl:bambu-lab-h2d:0.4",
            "build_plate_id": "cool-plate",
        },
    }

    with patch("os.path.exists", return_value=True):
        response = client.post("/api/convert/generate", json=payload)

    assert response.status_code == 422
    assert "Unsupported build plate" in response.json()["detail"]
    _mock_pool.submit.assert_not_called()


# =========================================================================
# 4. Parameter completeness via worker pool - Requirement 1.2, 2.1, 2.4
# =========================================================================


class TestGenerateParameterCompleteness:
    """Verify all parameters are correctly collected and passed to worker_generate_model via pool.submit."""

    def test_generate_passes_all_advanced_params(self) -> None:
        sid: str = _create_session_with_preview_and_files(_test_store)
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

        payload = {
            "session_id": sid,
            "params": {
                "lut_name": "test_lut",
                "target_width_mm": 80.0,
                "spacer_thick": 1.5,
                "structure_mode": "Single-sided",
                "color_mode": "4-Color (RYBW)",
                "modeling_mode": "high-fidelity",
                "model_enable": True,
                "model_only": False,
                "model_threshold": 6.5,
                "model_margin": 0.9,
                "quantize_colors": 64,
                "enable_cleanup": False,
                "separate_backing": True,
                "add_loop": True,
                "loop_width": 5.0,
                "loop_length": 10.0,
                "loop_hole": 3.0,
                "loop_pos": [50.0, 50.0],
                "enable_fridge_magnet": True,
                "fridge_magnets": expected_fridge_magnets,
                "enable_relief": True,
                "color_height_map": {"#ff0000": 2.0},
                "heightmap_max_height": 8.0,
                "enable_outline": True,
                "outline_width": 3.0,
                "enable_cloisonne": True,
                "wire_width_mm": 0.6,
                "wire_height_mm": 0.5,
                "enable_coating": True,
                "coating_height_mm": 0.1,
                "printer_id": "bambu-p1s",
                "slicer": "OrcaSlicer",
                "nozzle_size": "0.2",
                "device_profile_id": "OrcaSlicer:bbl:bambu-lab-p1s:0.2",
            },
        }

        # Mock pool.submit to return worker-style dict result
        worker_result = {
            "threemf_path": "/tmp/out.3mf",
            "glb_path": "/tmp/out.glb",
            "status_msg": "OK",
        }
        _mock_pool.submit = AsyncMock(return_value=worker_result)

        with patch("os.path.exists", return_value=True):
            response = client.post("/api/convert/generate", json=payload)

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert body["download_url"].startswith("/api/files/")
        assert body["preview_3d_url"] is None
        assert body["threemf_disk_path"] is not None
        assert "/tmp/out.3mf" in response.text

        # Verify pool.submit was called exactly once
        _mock_pool.submit.assert_called_once()

        # Extract positional args: (worker_fn, image_path, lut_path, params_dict)
        call_args = _mock_pool.submit.call_args
        worker_fn = call_args.args[0]
        submitted_image_path = call_args.args[1]
        submitted_lut_path = call_args.args[2]
        submitted_params = call_args.args[3]

        # Verify worker function identity
        from api.workers.converter_workers import worker_generate_model
        assert worker_fn is worker_generate_model

        # Verify file paths from session
        assert submitted_image_path == "/tmp/test_image.png"
        assert submitted_lut_path == "/tmp/test_lut.npy"

        # Verify params dict contains all scalar parameters
        assert submitted_params["target_width_mm"] == 80.0
        assert submitted_params["spacer_thick"] == 2.96
        assert submitted_params["structure_mode"] == "Single-sided"
        assert submitted_params["color_mode"] == "4-Color (RYBW)"
        assert submitted_params["model_enable"] is True
        assert submitted_params["model_only"] is False
        assert submitted_params["model_threshold"] == 6.5
        assert submitted_params["model_margin"] == 0.9
        assert submitted_params["quantize_colors"] == 64
        assert submitted_params["enable_cleanup"] is False
        assert submitted_params["separate_backing"] is True
        assert submitted_params["nozzle_size"] == "0.2"
        assert submitted_params["device_profile_id"] == "OrcaSlicer:bbl:bambu-lab-p1s:0.2"

        # Verify modeling_mode is converted to core enum
        assert submitted_params["modeling_mode"] == CoreModelingMode("high-fidelity")

        # Verify keychain loop parameters
        assert submitted_params["add_loop"] is True
        assert submitted_params["loop_width"] == 5.0
        assert submitted_params["loop_length"] == 10.0
        assert submitted_params["loop_hole"] == 3.0
        assert submitted_params["loop_pos"] == (50.0, 50.0)
        assert submitted_params["enable_fridge_magnet"] is True
        assert submitted_params["fridge_magnets"] == expected_fridge_magnets

        # Verify relief parameters
        assert submitted_params["enable_relief"] is True
        assert submitted_params["color_height_map"] == {"#ff0000": 2.0}
        assert submitted_params["heightmap_max_height"] == 8.0

        # Verify outline parameters
        assert submitted_params["enable_outline"] is True
        assert submitted_params["outline_width"] == 3.0

        # Verify cloisonne parameters
        assert submitted_params["enable_cloisonne"] is True
        assert submitted_params["wire_width_mm"] == 0.6
        assert submitted_params["wire_height_mm"] == 0.5

        # Verify coating parameters
        assert submitted_params["enable_coating"] is True
        assert submitted_params["coating_height_mm"] == 0.1

        # Verify session-derived parameters (empty → None)
        assert submitted_params["replacement_regions"] is None
        assert submitted_params["free_color_set"] is None
        assert submitted_params["enable_base_layer_height_modifier"] is True

    def test_vector_generate_forwards_parse_clip_cache_path(self, tmp_path) -> None:
        sid: str = _create_session_with_preview_and_files(_test_store)
        source_path = tmp_path / "source.svg"
        source_path.write_bytes(b"x" * (2 * 1024**2))
        parse_cache_path = tmp_path / "vector-parse-cache.pkl"
        parse_cache_path.write_bytes(b"x" * (3 * 1024**2 // 2))
        lut_path = tmp_path / "test-lut.npy"
        np.save(lut_path, np.zeros((1, 3), dtype=np.uint8))
        _test_store.put(sid, "image_path", str(source_path))
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 120,
                "target_h": 80,
                "target_width_mm": 60.0,
                "vector_parse_clip_cache_path": str(parse_cache_path),
            },
        )
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": "/tmp/out.3mf",
                "glb_path": None,
                "status_msg": "OK",
            },
        )
        payload = {
            "session_id": sid,
            "params": {
                "lut_name": "test_lut",
                "modeling_mode": "vector",
            },
        }

        with patch("os.path.exists", return_value=True):
            response = client.post("/api/convert/generate", json=payload)

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["vector_parse_clip_cache_path"] == str(
            parse_cache_path
        )

    def test_color_card_generate_uses_source_palette(self, tmp_path) -> None:
        sid: str = _create_session_with_preview_and_files(_test_store)
        lut_path = tmp_path / "test-lut.npy"
        np.save(lut_path, np.zeros((1, 3), dtype=np.uint8))
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 120,
                "target_h": 80,
                "target_width_mm": 60.0,
                "color_palette": [
                    {"hex": "#ffffff", "count": 1000, "percentage": 80.0},
                    {"hex": "#ff0000", "count": 100, "percentage": 10.0},
                    {"hex": "#00ff00", "count": 100, "percentage": 10.0},
                ],
                "color_card_source_palette": [
                    {"hex": "#ff0000", "count": 100, "percentage": 50.0},
                    {"hex": "#00ff00", "count": 100, "percentage": 50.0},
                ],
                "vector_parse_clip_cache_path": "/tmp/old-vector-parse-cache.pkl",
            },
        )
        captured: dict[str, object] = {}

        def _fake_generate_color_card_svg(hex_colors, **_kwargs):
            fd, svg_path = tempfile.mkstemp(suffix=".svg")
            os.close(fd)
            with open(svg_path, "w", encoding="utf-8") as svg_file:
                svg_file.write("<svg></svg>")
            captured["hex_colors"] = list(hex_colors)
            captured["svg_path"] = svg_path
            return svg_path

        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": "/tmp/out.3mf",
                "glb_path": None,
                "status_msg": "OK",
            },
        )
        payload = {
            "session_id": sid,
            "params": {
                "lut_name": "test_lut",
                "modeling_mode": "color-card",
            },
        }

        with (
            patch("core.color_card.generate_color_card_svg", _fake_generate_color_card_svg),
            patch("os.path.exists", return_value=True),
        ):
            response = client.post("/api/convert/generate", json=payload)

        assert response.status_code == 200, response.text
        assert captured["hex_colors"] == ["#ff0000", "#00ff00"]
        submitted_image_path = _mock_pool.submit.call_args.args[1]
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert Path(submitted_image_path).read_bytes() == Path(captured["svg_path"]).read_bytes()
        assert submitted_params["modeling_mode"] == CoreModelingMode.VECTOR
        assert submitted_params["vector_parse_clip_cache_path"] is None


    def test_dynamic_color_card_rejects_before_svg_or_session_mutation(
        self,
        tmp_path,
    ) -> None:
        _test_store.clear_all()
        image_path = tmp_path / "input.png"
        Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
        sid = _test_store.create()
        _test_store.put(sid, "image_path", str(image_path))
        _test_store.put(sid, "lut_path", "__material_archive__")
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "selected_materials", ["mat-a", "mat-b"])
        _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
        _test_store.put(sid, "material_min_layer_count", 5)
        _test_store.put(sid, "material_max_layer_count", 8)
        _test_store.put(sid, "material_delta_e00_tolerance", 0.5)
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "color_palette": [{"hex": "#ff0000"}],
                "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
                "mask_solid": np.ones((4, 4), dtype=bool),
                "material_matrix": np.zeros((4, 4, 8), dtype=np.uint8),
            },
        )
        _mock_pool.submit = AsyncMock()

        with (
            patch("core.color_card.generate_color_card_svg") as generate_svg,
            patch.object(_test_store, "register_temp_file") as register_temp,
        ):
            generate_svg.return_value = str(tmp_path / "card.svg")
            response = client.post(
                "/api/convert/generate",
                json={
                    "session_id": sid,
                    "params": {
                        "lut_name": "__material_archive__",
                        "modeling_mode": "color-card",
                    },
                },
            )

        assert response.status_code == 422
        generate_svg.assert_not_called()
        register_temp.assert_not_called()
        _mock_pool.submit.assert_not_called()

    def test_color_card_endpoint_rejects_dynamic_session_before_svg(
        self,
    ) -> None:
        _test_store.clear_all()
        sid = _test_store.create()
        _test_store.put(sid, "lut_path", "__material_archive__")
        _test_store.put(sid, "material_source", "material_archive")
        _test_store.put(sid, "material_dynamic_layer_count_enabled", True)
        _test_store.put(sid, "material_min_layer_count", 5)
        _test_store.put(sid, "material_max_layer_count", 8)
        _test_store.put(sid, "material_delta_e00_tolerance", 0.5)
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "color_palette": [{"hex": "#ff0000"}],
            },
        )
        _mock_pool.submit = AsyncMock()

        with (
            patch("core.color_card.generate_color_card_svg") as generate_svg,
            patch.object(_test_store, "register_temp_file") as register_temp,
        ):
            response = client.post(
                "/api/convert/color-card",
                json={"session_id": sid},
            )

        assert response.status_code == 422
        generate_svg.assert_not_called()
        register_temp.assert_not_called()
        _mock_pool.submit.assert_not_called()

    def test_color_card_endpoint_reads_artifact_metadata_without_hydrating(
        self,
        tmp_path,
    ) -> None:
        _test_store.clear_all()
        lut_path = tmp_path / "source.npy"
        out_path = tmp_path / "card.3mf"
        lut_path.write_bytes(b"lut")
        out_path.write_bytes(b"3mf")

        sid = _test_store.create()
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
                "mask_solid": np.ones((4, 4), dtype=bool),
                "material_matrix": np.zeros((4, 4, 5), dtype=np.uint8),
                "color_palette": [
                    {"hex": "#ff0000"},
                    {"hex": "#00ff00"},
                ],
                "color_mode": "4-Color (RYBW)",
                "color_conf": {"layer_count": 5},
            },
            root_dir=tmp_path,
        )
        _test_store.put(sid, "preview_cache", cache_ref)
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "material_source", "lut")

        captured: dict[str, object] = {}

        def _fake_generate_color_card_svg(hex_colors, **_kwargs):
            svg_path = tmp_path / "card.svg"
            svg_path.write_text("<svg></svg>", encoding="utf-8")
            captured["hex_colors"] = list(hex_colors)
            captured["svg_path"] = str(svg_path)
            return str(svg_path)

        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": str(out_path),
                "glb_path": None,
                "status_msg": "OK",
            },
        )

        with (
            patch(
                "api.routers.converter.common.hydrate_preview_cache",
                side_effect=AssertionError("color-card must not hydrate artifact arrays"),
            ),
            patch("core.color_card.generate_color_card_svg", _fake_generate_color_card_svg),
        ):
            response = client.post(
                "/api/convert/color-card",
                json={
                    "session_id": sid,
                    "printer_id": "bambu-p1s",
                    "slicer": "OrcaSlicer",
                    "nozzle_size": "0.2",
                    "device_profile_id": "OrcaSlicer:bbl:bambu-lab-p1s:0.2",
                    "build_plate_id": "smooth-high-temp-plate",
                },
            )

        assert response.status_code == 200, response.text
        assert captured["hex_colors"] == ["#ff0000", "#00ff00"]
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["color_layers"] == 5
        assert submitted_params["printer_id"] == "bambu-p1s"
        assert submitted_params["slicer"] == "OrcaSlicer"
        assert submitted_params["nozzle_size"] == "0.2"
        assert submitted_params["device_profile_id"] == (
            "OrcaSlicer:bbl:bambu-lab-p1s:0.2"
        )
        assert submitted_params["build_plate_id"] == "smooth-high-temp-plate"

    def test_color_card_endpoint_rejects_unsupported_plate_before_svg(
        self,
        tmp_path,
    ) -> None:
        _test_store.clear_all()
        lut_path = tmp_path / "source.npy"
        lut_path.write_bytes(b"lut")
        sid = _test_store.create()
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "color_palette": [{"hex": "#ff0000"}],
            },
        )
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "material_source", "lut")
        _mock_pool.submit = AsyncMock()

        with patch("core.color_card.generate_color_card_svg") as generate_svg:
            response = client.post(
                "/api/convert/color-card",
                json={
                    "session_id": sid,
                    "printer_id": "bambu-h2d",
                    "slicer": "BambuStudio",
                    "nozzle_size": "0.4",
                    "device_profile_id": "BambuStudio:bbl:bambu-lab-h2d:0.4",
                    "build_plate_id": "cool-plate",
                },
            )

        assert response.status_code == 422
        assert "Unsupported build plate" in response.json()["detail"]
        generate_svg.assert_not_called()
        _mock_pool.submit.assert_not_called()

    def test_color_card_worker_exception_uses_public_error_language(
        self,
        tmp_path,
    ) -> None:
        lut_path = tmp_path / "source.npy"
        lut_path.write_bytes(b"lut")
        private_path = "/Users/min/private/color-card.svg"

        sid = _test_store.create()
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "color_palette": [{"hex": "#ff0000"}, {"hex": "#00ff00"}],
            },
        )
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "material_source", "lut")

        def _fake_generate_color_card_svg(hex_colors, **_kwargs):
            svg_path = tmp_path / "card.svg"
            svg_path.write_text("<svg></svg>", encoding="utf-8")
            return str(svg_path)

        _mock_pool.submit = AsyncMock(
            side_effect=RuntimeError(f"cannot open {private_path}: invalid vector")
        )

        try:
            with patch("core.color_card.generate_color_card_svg", _fake_generate_color_card_svg):
                response = client.post(
                    "/api/convert/color-card",
                    json={"session_id": sid},
                )

            assert response.status_code == 500
            detail = response.json()["detail"]
            assert detail["stage"] == 'export'
            assert detail["recoverable"] is False
            assert private_path in response.text
            assert "invalid vector" in response.text
        finally:
            _test_store.close(sid)

    def test_color_card_missing_worker_output_uses_public_error_language(
        self,
        tmp_path,
    ) -> None:
        lut_path = tmp_path / "source.npy"
        lut_path.write_bytes(b"lut")
        private_path = "/Users/min/private/card.3mf"

        sid = _test_store.create()
        _test_store.put(
            sid,
            "preview_cache",
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "color_palette": [{"hex": "#ff0000"}, {"hex": "#00ff00"}],
            },
        )
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "material_source", "lut")

        def _fake_generate_color_card_svg(hex_colors, **_kwargs):
            svg_path = tmp_path / "card.svg"
            svg_path.write_text("<svg></svg>", encoding="utf-8")
            return str(svg_path)

        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": private_path,
                "glb_path": None,
                "status_msg": f"cannot write {private_path}: permission denied",
            }
        )

        try:
            with patch("core.color_card.generate_color_card_svg", _fake_generate_color_card_svg):
                response = client.post(
                    "/api/convert/color-card",
                    json={"session_id": sid},
                )

            assert response.status_code == 500
            detail = response.json()["detail"]
            assert detail["stage"] == 'export'
            assert detail["recoverable"] is False
            assert private_path in response.text
            assert "permission denied" in response.text
        finally:
            _test_store.close(sid)

    def test_material_archive_vector_forwards_cached_material_matrix_without_region_replace(self) -> None:
        sid: str = _create_session_with_preview_and_files(_test_store)
        preview_cache = _test_store.get(sid)["preview_cache"]
        preview_cache["matched_rgb"] = np.zeros((4, 4, 3), dtype=np.uint8)
        preview_cache["height_identity_rgb"] = np.full(
            (4, 4, 3), [190, 230, 248], dtype=np.uint8
        )
        preview_cache["mask_solid"] = np.ones((4, 4), dtype=bool)
        preview_cache["material_matrix"] = np.ones((4, 4, 5), dtype=np.int32)
        _test_store.put(sid, "preview_cache", preview_cache)
        _test_store.put(sid, "material_source", "material_archive")

        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": "/tmp/out.3mf",
                "glb_path": "/tmp/out.glb",
                "status_msg": "OK",
            }
        )
        payload = {
            "session_id": sid,
            "params": {
                "lut_name": "__material_archive__",
                "modeling_mode": "vector",
                "use_cached_matched_rgb": False,
            },
        }

        with patch("os.path.exists", return_value=True):
            response = client.post("/api/convert/generate", json=payload)

        assert response.status_code == 200
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["matched_rgb_path"] is not None
        assert submitted_params["height_identity_rgb_path"] is not None
        assert submitted_params["mask_solid_path"] is not None
        assert submitted_params["material_matrix_path"] is not None
        np.testing.assert_array_equal(
            np.load(submitted_params["material_matrix_path"]),
            preview_cache["material_matrix"],
        )
        np.testing.assert_array_equal(
            np.load(submitted_params["height_identity_rgb_path"]),
            preview_cache["height_identity_rgb"],
        )

    @pytest.mark.parametrize("preview_changes, enabled", [
        ({"svg_hole_compensation_enabled": False}, True),
        ({"svg_hole_max_area_mm2": 0.1}, True),
        ({"svg_hole_max_width_mm": 0.05}, True),
        ({"target_width_mm": 100.0}, True),
        ({"svg_hole_compensation_enabled": True}, False),
        ({}, True),
    ])
    def test_material_archive_compensation_requires_matching_preview(
        self, tmp_path, preview_changes, enabled,
    ) -> None:
        source = tmp_path / "source.svg"
        source.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
        sid = _create_session_with_preview_and_files(_test_store)
        request = ConvertGenerateRequest(
            lut_name="__material_archive__", modeling_mode="vector",
            target_width_mm=220.0, use_cached_matched_rgb=False,
            svg_hole_compensation_enabled=enabled,
            svg_hole_max_area_mm2=0.75, svg_hole_max_width_mm=0.12,
        )
        cache = {
            **request.model_dump(), "material_source": "material_archive",
            "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": np.ones((4, 4, 5), dtype=np.int32),
            **preview_changes,
        }
        _test_store.put(sid, "preview_cache", cache)
        _test_store.put(sid, "image_path", str(source))
        _test_store.put(sid, "material_source", "material_archive")
        _mock_pool.submit = AsyncMock(return_value={
            "threemf_path": "/tmp/out.3mf", "glb_path": None, "status_msg": "OK",
        })
        try:
            with patch("os.path.exists", return_value=True):
                response = client.post("/api/convert/generate", json={
                    "session_id": sid, "params": request.model_dump(mode="json"),
                })
            if preview_changes:
                assert response.status_code == 409, response.text
                _mock_pool.submit.assert_not_called()
            else:
                assert response.status_code == 200, response.text
                params = _mock_pool.submit.call_args.args[3]
                assert params["svg_hole_compensation_enabled"] is True
                assert params["material_matrix_path"] is not None
        finally:
            _test_store.close(sid)

    def test_generate_artifact_cache_forwards_field_paths_without_hydrating(
        self,
        tmp_path,
    ) -> None:
        """Artifact-backed generate must not hydrate arrays in the main process."""
        _test_store.clear_all()
        image_path = tmp_path / "input.png"
        lut_path = tmp_path / "source.npy"
        out_path = tmp_path / "out.3mf"
        Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")
        out_path.write_bytes(b"3mf")

        sid = _test_store.create()
        request = ConvertGenerateRequest(
            lut_name="test_lut",
            target_width_mm=40.0,
            use_cached_matched_rgb=True,
        )
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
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
                "material_source": "lut",
                "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
                "height_identity_rgb": np.full(
                    (4, 4, 3), [190, 230, 248], dtype=np.uint8
                ),
                "mask_solid": np.ones((4, 4), dtype=bool),
                "material_matrix": np.zeros((4, 4, 5), dtype=np.uint8),
            },
            root_dir=tmp_path,
        )
        _test_store.put(sid, "preview_cache", cache_ref)
        _test_store.put(sid, "image_path", str(image_path))
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": str(out_path),
                "glb_path": None,
                "status_msg": "OK",
            },
        )

        with patch(
            "api.routers.converter.common.hydrate_preview_cache",
            side_effect=AssertionError("generate must not fully hydrate artifact cache"),
        ):
            response = client.post(
                "/api/convert/generate",
                json={
                    "session_id": sid,
                    "params": request.model_dump(mode="json"),
                },
            )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert Path(submitted_params["matched_rgb_path"]).read_bytes() == Path(cache_ref["fields"]["matched_rgb"]["path"]).read_bytes()
        assert Path(submitted_params["height_identity_rgb_path"]).read_bytes() == Path(cache_ref["fields"]["height_identity_rgb"]["path"]).read_bytes()
        assert Path(submitted_params["mask_solid_path"]).read_bytes() == Path(cache_ref["fields"]["mask_solid"]["path"]).read_bytes()
        assert Path(submitted_params["material_matrix_path"]).read_bytes() == Path(cache_ref["fields"]["material_matrix"]["path"]).read_bytes()

    def test_generate_artifact_cache_rejects_relief_height_below_manifest_depth(
        self,
        tmp_path,
    ) -> None:
        _test_store.clear_all()
        image_path = tmp_path / "input.png"
        out_path = tmp_path / "out.3mf"
        Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
        out_path.write_bytes(b"3mf")

        sid = _test_store.create()
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
                "mask_solid": np.ones((4, 4), dtype=bool),
                "material_matrix": np.zeros((4, 4, 10), dtype=np.uint8),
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
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": str(out_path),
                "glb_path": None,
                "status_msg": "OK",
            },
        )

        response = client.post(
            "/api/convert/generate",
            json={
                "session_id": sid,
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

    def test_generate_reuses_artifact_preview_analysis_when_params_match(
        self,
        tmp_path,
    ) -> None:
        """Default raster generate should reuse matching preview analysis artifacts."""
        _test_store.clear_all()
        image_path = tmp_path / "input.png"
        lut_path = tmp_path / "source.npy"
        out_path = tmp_path / "out.3mf"
        Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")
        out_path.write_bytes(b"3mf")

        sid = _test_store.create()
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "color_mode": "4-Color (RYBW)",
                "modeling_mode": "high-fidelity",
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
                "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
                "mask_solid": np.ones((4, 4), dtype=bool),
                "material_matrix": np.zeros((4, 4, 5), dtype=np.uint8),
            },
            root_dir=tmp_path,
        )
        _test_store.put(sid, "preview_cache", cache_ref)
        _test_store.put(sid, "image_path", str(image_path))
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "color_mode", "4-Color (RYBW)")
        _test_store.put(sid, "modeling_mode", "high-fidelity")
        _test_store.put(sid, "color_layers", 5)
        _test_store.put(sid, "layer_height_mm", 0.08)
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())
        _test_store.put(sid, "material_source", "lut")
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": str(out_path),
                "glb_path": None,
                "status_msg": "OK",
            },
        )

        response = client.post(
            "/api/convert/generate",
            json={
                "session_id": sid,
                "params": {
                    "lut_name": "test_lut",
                    "target_width_mm": 40.0,
                    "color_mode": "4-Color (RYBW)",
                    "modeling_mode": "high-fidelity",
                    "color_layers": 5,
                    "layer_height_mm": 0.08,
                    "quantize_colors": 48,
                    "enable_cleanup": True,
                    "svg_pixels_per_mm": 10.0,
                },
            },
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["reuse_preview_analysis"] is True
        assert Path(submitted_params["matched_rgb_path"]).read_bytes() == Path(cache_ref["fields"]["matched_rgb"]["path"]).read_bytes()
        assert Path(submitted_params["mask_solid_path"]).read_bytes() == Path(cache_ref["fields"]["mask_solid"]["path"]).read_bytes()
        assert Path(submitted_params["material_matrix_path"]).read_bytes() == Path(cache_ref["fields"]["material_matrix"]["path"]).read_bytes()
        assert submitted_params["color_layers"] == 5
        assert submitted_params["layer_height_mm"] == pytest.approx(0.08)

    def test_generate_forwards_ready_preview_glb_when_analysis_params_match(
        self,
        tmp_path,
    ) -> None:
        """Default raster generate should reuse the already-built preview GLB."""
        _test_store.clear_all()
        _test_registry.clear_all()
        image_path = tmp_path / "input.png"
        lut_path = tmp_path / "source.npy"
        out_path = tmp_path / "out.3mf"
        preview_glb_path = tmp_path / "preview.glb"
        Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")
        out_path.write_bytes(b"3mf")
        preview_glb_path.write_bytes(b"glb")

        sid = _test_store.create()
        preview_glb_id = _test_registry.register_path(sid, str(preview_glb_path))
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "color_mode": "4-Color (RYBW)",
                "modeling_mode": "high-fidelity",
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
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "color_mode", "4-Color (RYBW)")
        _test_store.put(sid, "modeling_mode", "high-fidelity")
        _test_store.put(sid, "color_layers", 5)
        _test_store.put(sid, "layer_height_mm", 0.08)
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())
        _test_store.put(sid, "material_source", "lut")
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": str(out_path),
                "glb_path": None,
                "status_msg": "OK",
            },
        )

        response = client.post(
            "/api/convert/generate",
            json={
                "session_id": sid,
                "params": {
                    "lut_name": "test_lut",
                    "target_width_mm": 40.0,
                    "color_mode": "4-Color (RYBW)",
                    "modeling_mode": "high-fidelity",
                    "color_layers": 5,
                    "layer_height_mm": 0.08,
                    "quantize_colors": 48,
                    "enable_cleanup": True,
                    "svg_pixels_per_mm": 10.0,
                    "high_precision_3d_preview": False,
                },
            },
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["reuse_preview_analysis"] is True
        assert Path(submitted_params["preview_glb_path"]).read_bytes() == Path(str(preview_glb_path)).read_bytes()

        loop_response = client.post(
            "/api/convert/generate",
            json={
                "session_id": sid,
                "params": {
                    "lut_name": "test_lut",
                    "target_width_mm": 40.0,
                    "color_mode": "4-Color (RYBW)",
                    "modeling_mode": "high-fidelity",
                    "color_layers": 5,
                    "layer_height_mm": 0.08,
                    "quantize_colors": 48,
                    "enable_cleanup": True,
                    "svg_pixels_per_mm": 10.0,
                    "high_precision_3d_preview": False,
                    "add_loop": True,
                },
            },
        )

        assert loop_response.status_code == 200, loop_response.text
        loop_params = _mock_pool.submit.call_args.args[3]
        assert loop_params["reuse_preview_analysis"] is False
        assert loop_params["preview_glb_path"] is None

    def test_generate_reuses_preview_analysis_when_optional_layer_defaults_match(
        self,
        tmp_path,
    ) -> None:
        """Omitted layer settings should match preview-derived LUT defaults."""
        _test_store.clear_all()
        image_path = tmp_path / "input.png"
        lut_path = tmp_path / "source.npy"
        out_path = tmp_path / "out.3mf"
        Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")
        out_path.write_bytes(b"3mf")

        sid = _test_store.create()
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "color_mode": "4-Color (RYBW)",
                "modeling_mode": "high-fidelity",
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
                "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
                "mask_solid": np.ones((4, 4), dtype=bool),
                "material_matrix": np.zeros((4, 4, 5), dtype=np.uint8),
            },
            root_dir=tmp_path,
        )
        _test_store.put(sid, "preview_cache", cache_ref)
        _test_store.put(sid, "image_path", str(image_path))
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "color_mode", "4-Color (RYBW)")
        _test_store.put(sid, "modeling_mode", "high-fidelity")
        _test_store.put(sid, "color_layers", None)
        _test_store.put(sid, "layer_height_mm", None)
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())
        _test_store.put(sid, "material_source", "lut")
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": str(out_path),
                "glb_path": None,
                "status_msg": "OK",
            },
        )

        response = client.post(
            "/api/convert/generate",
            json={
                "session_id": sid,
                "params": {
                    "lut_name": "test_lut",
                    "target_width_mm": 40.0,
                    "color_mode": "4-Color (RYBW)",
                    "modeling_mode": "high-fidelity",
                    "quantize_colors": 48,
                    "enable_cleanup": True,
                    "svg_pixels_per_mm": 10.0,
                },
            },
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["reuse_preview_analysis"] is True
        assert Path(submitted_params["matched_rgb_path"]).read_bytes() == Path(cache_ref["fields"]["matched_rgb"]["path"]).read_bytes()
        assert Path(submitted_params["mask_solid_path"]).read_bytes() == Path(cache_ref["fields"]["mask_solid"]["path"]).read_bytes()
        assert Path(submitted_params["material_matrix_path"]).read_bytes() == Path(cache_ref["fields"]["material_matrix"]["path"]).read_bytes()

    def test_generate_does_not_reuse_preview_analysis_when_params_mismatch(
        self,
        tmp_path,
    ) -> None:
        """A mismatched preview-analysis parameter must fall back to full S02."""
        _test_store.clear_all()
        image_path = tmp_path / "input.png"
        lut_path = tmp_path / "source.npy"
        out_path = tmp_path / "out.3mf"
        Image.fromarray(np.zeros((4, 4, 3), dtype=np.uint8)).save(image_path)
        lut_path.write_bytes(b"lut")
        out_path.write_bytes(b"3mf")

        sid = _test_store.create()
        cache_ref = externalize_preview_cache(
            sid,
            _test_store,
            {
                "target_w": 4,
                "target_h": 4,
                "target_width_mm": 40.0,
                "color_mode": "4-Color (RYBW)",
                "modeling_mode": "high-fidelity",
                "color_layers": 5,
                "layer_height_mm": 0.08,
                "quantize_colors": 48,
                "enable_cleanup": False,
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
                "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
                "mask_solid": np.ones((4, 4), dtype=bool),
                "material_matrix": np.zeros((4, 4, 5), dtype=np.uint8),
            },
            root_dir=tmp_path,
        )
        _test_store.put(sid, "preview_cache", cache_ref)
        _test_store.put(sid, "image_path", str(image_path))
        _test_store.put(sid, "lut_path", str(lut_path))
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())
        _test_store.put(sid, "material_source", "lut")
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": str(out_path),
                "glb_path": None,
                "status_msg": "OK",
            },
        )

        response = client.post(
            "/api/convert/generate",
            json={
                "session_id": sid,
                "params": {
                    "lut_name": "test_lut",
                    "target_width_mm": 40.0,
                    "color_mode": "4-Color (RYBW)",
                    "modeling_mode": "high-fidelity",
                    "color_layers": 5,
                    "layer_height_mm": 0.08,
                    "quantize_colors": 48,
                    "enable_cleanup": True,
                    "svg_pixels_per_mm": 10.0,
                },
            },
        )

        assert response.status_code == 200, response.text
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["reuse_preview_analysis"] is False
        assert submitted_params["matched_rgb_path"] is None
        assert submitted_params["mask_solid_path"] is None
        assert submitted_params["material_matrix_path"] is None

    def test_generate_heightmap_mode_rejects_missing_session_heightmap(self) -> None:
        sid: str = _create_session_with_preview_and_files(_test_store)
        payload = {
            "session_id": sid,
            "params": {
                "lut_name": "test_lut",
                "enable_relief": True,
                "height_mode": "heightmap",
                "color_height_map": {"#ff0000": 2.88},
                "heightmap_max_height": 2.88,
            },
        }
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": "/tmp/out.3mf",
                "glb_path": "/tmp/out.glb",
                "status_msg": "OK",
            }
        )

        with patch("os.path.exists", return_value=True):
            response = client.post("/api/convert/generate", json=payload)

        assert response.status_code == 409
        assert "heightmap" in response.json()["detail"].lower()
        _mock_pool.submit.assert_not_called()

    def test_generate_passes_replacement_regions_from_request(self) -> None:
        """Verify replacement_regions from request body override session data."""
        sid: str = _create_session_with_preview_and_files(_test_store)

        payload = {
            "session_id": sid,
            "params": {
                "lut_name": "test_lut",
                "replacement_regions": [
                    {
                        "quantized_hex": "#ff0000",
                        "matched_hex": "#ee0000",
                        "replacement_hex": "#00ff00",
                    }
                ],
            },
        }

        worker_result = {
            "threemf_path": "/tmp/out.3mf",
            "glb_path": "/tmp/out.glb",
            "status_msg": "OK",
        }
        _mock_pool.submit = AsyncMock(return_value=worker_result)

        with patch("os.path.exists", return_value=True):
            response = client.post("/api/convert/generate", json=payload)

        assert response.status_code == 200
        submitted_params = _mock_pool.submit.call_args.args[3]
        regions = submitted_params["replacement_regions"]
        assert len(regions) == 1
        assert regions[0]["quantized_hex"] == "#ff0000"
        assert regions[0]["matched_hex"] == "#ee0000"
        assert regions[0]["replacement_hex"] == "#00ff00"

    def test_generate_passes_enable_base_layer_modifier_false(self) -> None:
        sid: str = _create_session_with_preview_and_files(_test_store)

        payload = {
            "session_id": sid,
            "params": {
                "lut_name": "test_lut",
                "enable_base_layer_height_modifier": False,
                "enable_wipe_tower_auto_placement": False,
            },
        }

        worker_result = {
            "threemf_path": "/tmp/out.3mf",
            "glb_path": "/tmp/out.glb",
            "status_msg": "OK",
        }
        _mock_pool.submit = AsyncMock(return_value=worker_result)

        with patch("os.path.exists", return_value=True):
            response = client.post("/api/convert/generate", json=payload)

        assert response.status_code == 200
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["enable_base_layer_height_modifier"] is False
        assert submitted_params["enable_wipe_tower_auto_placement"] is False

    def test_generated_download_survives_source_session_close(self) -> None:
        fd_img, image_path = tempfile.mkstemp(suffix=".png")
        fd_lut, lut_path = tempfile.mkstemp(suffix=".npy")
        fd_out, out_path = tempfile.mkstemp(suffix=".3mf")
        try:
            os.write(fd_img, b"image")
            os.write(fd_lut, b"lut")
            os.write(fd_out, b"3mf payload")
        finally:
            os.close(fd_img)
            os.close(fd_lut)
            os.close(fd_out)

        sid = _test_store.create()
        _test_store.put(sid, "preview_cache", {"some": "data", "target_w": 10, "target_h": 10})
        _test_store.put(sid, "image_path", image_path)
        _test_store.put(sid, "source_basename", "海报.final")
        _test_store.put(sid, "lut_path", lut_path)
        _test_store.put(sid, "replacement_regions", [])
        _test_store.put(sid, "free_color_set", set())

        payload = {
            "session_id": sid,
            "preserve_upload_filename_for_3mf": True,
            "params": {"lut_name": "test_lut"},
        }
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": out_path,
                "glb_path": None,
                "status_msg": "OK",
            }
        )

        try:
            response = client.post("/api/convert/generate", json=payload)
            assert response.status_code == 200
            download_url = response.json()["download_url"]
            download_file_id = download_url.rsplit("/", 1)[-1]
            entry = _test_registry.get_entry(download_file_id)
            assert entry is not None
            assert entry["filename"] == "海报.final.3mf"
            assert entry["path"] == out_path
            assert entry["lifecycle"] == "ephemeral"
            assert entry["session_id"] != sid

            close_response = client.post("/api/session/close", json={"session_id": sid})
            assert close_response.status_code == 200

            download_response = client.get(download_url)
            assert download_response.status_code == 200
            assert download_response.content == b"3mf payload"
            assert download_response.headers["content-disposition"] == (
                "attachment; filename*=utf-8''%E6%B5%B7%E6%8A%A5.final.3mf"
            )
        finally:
            for path in (image_path, lut_path, out_path):
                if os.path.exists(path):
                    os.unlink(path)

    def test_generated_download_keeps_worker_filename_by_default(self) -> None:
        sid: str = _create_session_with_preview_and_files(_test_store)
        _test_store.put(sid, "source_basename", "海报.final")
        worker_path = "/tmp/descriptive_Lumina_HiFi_4C_20260813_123456.3mf"
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": worker_path,
                "glb_path": None,
                "status_msg": "OK",
            }
        )

        with patch("os.path.exists", return_value=True):
            response = client.post(
                "/api/convert/generate",
                json={"session_id": sid, "params": {"lut_name": "test_lut"}},
            )

        assert response.status_code == 200, response.text
        file_id = response.json()["download_url"].rsplit("/", 1)[-1]
        entry = _test_registry.get_entry(file_id)
        assert entry is not None
        assert entry["filename"] == os.path.basename(worker_path)

    def test_preserve_upload_filename_requires_strict_boolean(self) -> None:
        sid: str = _create_session_with_preview_and_files(_test_store)
        _mock_pool.submit.reset_mock()

        response = client.post(
            "/api/convert/generate",
            json={
                "session_id": sid,
                "preserve_upload_filename_for_3mf": "true",
                "params": {"lut_name": "test_lut"},
            },
        )

        assert response.status_code == 422
        _mock_pool.submit.assert_not_called()

    def test_preserve_upload_filename_does_not_rename_generated_color_card(
        self,
        tmp_path: Path,
    ) -> None:
        sid: str = _create_session_with_preview_and_files(_test_store)
        _test_store.put(sid, "source_basename", "poster")
        session_data = _test_store.get(sid)
        assert session_data is not None
        preview_cache = dict(session_data["preview_cache"])
        preview_cache["color_palette"] = [
            {"hex": "#ff0000"},
            {"hex": "#00ff00"},
        ]
        _test_store.put(sid, "preview_cache", preview_cache)
        worker_path = "/tmp/Lumina_ColorCard_20260813_123456.3mf"
        _mock_pool.submit = AsyncMock(
            return_value={
                "threemf_path": worker_path,
                "glb_path": None,
                "status_msg": "OK",
            }
        )

        card = tmp_path / "generated-color-card.svg"
        card.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        with (
            patch("os.path.exists", return_value=True),
            patch(
                "core.color_card.generate_color_card_svg",
                return_value=str(card),
            ),
        ):
            response = client.post(
                "/api/convert/generate",
                json={
                    "session_id": sid,
                    "preserve_upload_filename_for_3mf": True,
                    "params": {
                        "lut_name": "test_lut",
                        "modeling_mode": "color-card",
                    },
                },
            )

        assert response.status_code == 200, response.text
        file_id = response.json()["download_url"].rsplit("/", 1)[-1]
        entry = _test_registry.get_entry(file_id)
        assert entry is not None
        assert entry["filename"] == os.path.basename(worker_path)

    def test_generate_defaults_enable_base_layer_modifier_true_when_field_missing(self) -> None:
        sid: str = _create_session_with_preview_and_files(_test_store)

        payload = {
            "session_id": sid,
            "params": {
                "lut_name": "test_lut",
            },
        }

        worker_result = {
            "threemf_path": "/tmp/out.3mf",
            "glb_path": "/tmp/out.glb",
            "status_msg": "OK",
        }
        _mock_pool.submit = AsyncMock(return_value=worker_result)

        with patch("os.path.exists", return_value=True):
            response = client.post("/api/convert/generate", json=payload)

        assert response.status_code == 200
        submitted_params = _mock_pool.submit.call_args.args[3]
        assert submitted_params["enable_base_layer_height_modifier"] is True
        assert submitted_params["enable_wipe_tower_auto_placement"] is True


def test_convert_generate_request_accepts_native_bundle_source() -> None:
    """ConvertGenerateRequest should support native-bundle source selection fields."""

    request = ConvertGenerateRequest(
        source_kind="native_bundle",
        material_type="PLA",
        vendor="BambuLab",
        db_names=["RYBW_008_5L"],
    )

    assert request.source_kind == "native_bundle"
    assert request.material_type == "PLA"
    assert request.vendor == "BambuLab"
    assert request.db_names == ["RYBW_008_5L"]
    assert request.nozzle_size == "0.4"


@pytest.mark.parametrize(
    ("structure_mode", "color_mode"),
    [
        (StructureMode.DOUBLE_SIDED, ColorMode.FOUR_COLOR_RYBW),
        (StructureMode.SINGLE_SIDED, ColorMode.FIVE_COLOR_EXT),
    ],
)
def test_native_vector_relief_validation_rejects_flat_export_branches(
    structure_mode: StructureMode,
    color_mode: ColorMode,
) -> None:
    request = ConvertGenerateRequest(
        lut_name="test-lut",
        modeling_mode=ModelingMode.VECTOR,
        structure_mode=structure_mode,
        color_mode=color_mode,
        enable_relief=True,
        height_mode="color",
        color_height_map={"#ff0000": 2.0},
    )

    with pytest.raises(HTTPException) as exc_info:
        _validate_native_vector_relief_compatibility(request)

    assert exc_info.value.status_code == 422
    assert "Native SVG relief supports only" in str(exc_info.value.detail)


class TestUserSettingsBaseLayerModifierCompatibility:
    """Verify persisted user settings keep the new base-layer flag compatible."""

    def test_user_settings_default_enables_base_layer_modifier(self) -> None:
        settings = UserSettings()

        assert settings.enable_base_layer_height_modifier is True

    def test_user_settings_accepts_missing_base_layer_modifier_key(self) -> None:
        settings = UserSettings(
            **{
                "printer_model": "bambu-h2d",
                "slicer_software": "BambuStudio",
                "nozzle_size": "0.4",
            }
        )

        assert settings.enable_base_layer_height_modifier is True

    def test_user_settings_roundtrip_preserves_base_layer_modifier_false(self, tmp_path) -> None:
        payload = {
            "last_lut": "",
            "last_modeling_mode": "high-fidelity",
            "last_color_mode": "4-Color (RYBW)",
            "last_slicer": "",
            "palette_mode": "swatch",
            "enable_crop_modal": True,
            "printer_model": "bambu-h2d",
            "slicer_software": "BambuStudio",
            "nozzle_size": "0.4",
            "enable_base_layer_height_modifier": False,
        }
        settings_file = tmp_path / "user_settings.json"
        settings_file.write_text(json.dumps(payload), encoding="utf-8")
        with patch("api.routers.system.SETTINGS_FILE", settings_file):
            post_response = client.post("/api/system/settings", json=payload)
            get_response = client.get("/api/system/settings")

        assert post_response.status_code == 200
        written_payload = json.loads(settings_file.read_text(encoding="utf-8"))
        assert written_payload["enable_base_layer_height_modifier"] is False
        assert get_response.status_code == 200
        assert get_response.json()["settings"]["enable_base_layer_height_modifier"] is False


class TestConverterEntryAcceptsBaseLayerModifierKwarg:
    """Contract tests: the ctx key plumbed by the /api/convert/generate router
    must be accepted by every downstream entry point that is called via
    ``**kwargs`` with the router ``params`` dict, otherwise the worker process
    raises ``TypeError`` and the API returns a generic 500.

    契约测试：/api/convert/generate 路由组装的 ctx 键必须被每一个通过 ``**kwargs``
    消费 params 字典的下游入口接受，否则 worker 进程抛 ``TypeError``，API 返回 500。
    """

    def test_generate_final_model_signature_accepts_enable_base_layer_modifier(self) -> None:
        import inspect

        from core.converter import generate_final_model

        params = inspect.signature(generate_final_model).parameters
        assert "enable_base_layer_height_modifier" in params
        assert params["enable_base_layer_height_modifier"].default is True

    def test_convert_image_to_3d_signature_accepts_enable_base_layer_modifier(self) -> None:
        import inspect

        from core.converter import convert_image_to_3d

        params = inspect.signature(convert_image_to_3d).parameters
        assert "enable_base_layer_height_modifier" in params
        assert params["enable_base_layer_height_modifier"].default is True

    def test_converter_signatures_accept_wipe_tower_auto_placement(self) -> None:
        import inspect

        from core.converter import convert_image_to_3d, generate_final_model

        for entry_point in (convert_image_to_3d, generate_final_model):
            params = inspect.signature(entry_point).parameters
            assert "enable_wipe_tower_auto_placement" in params
            assert params["enable_wipe_tower_auto_placement"].default is True

    def test_convert_image_to_3d_signature_accepts_material_backing_index(self) -> None:
        import inspect

        from core.converter import convert_image_to_3d

        params = inspect.signature(convert_image_to_3d).parameters
        assert "material_backing_material_index" in params
        assert params["material_backing_material_index"].default is None
