"""Color-card publication must replace every grid owned by the active canvas."""

from __future__ import annotations

import io
import json
import logging
import pickle
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import AsyncMock
from zipfile import ZipFile

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from api.app import create_app
from api.dependencies import get_file_registry, get_session_store, get_worker_pool
from api.file_registry import FileRegistry
from api.preview_cache_artifacts import hydrate_preview_cache
from api.preview_response_payload import build_preview_response_palette
from api.routers.converter import preview, replace
from api.session_store import SessionStore
from config import ColorSystem
from core.converter import generate_segmented_glb
from core.pipeline import p04_cache_building
from core.pipeline.pipeline_utils import extract_color_palette


def _worker_cache(*, mapped_identity: bool = False) -> dict:
    colors = np.array(
        [(20 + i * 7, 30 + i * 5, 40 + i * 3) for i in range(30)], dtype=np.uint8,
    )
    if mapped_identity:
        colors[-1] = (255, 255, 255)
    rgb = np.broadcast_to(colors[np.arange(788) % 30, None], (788, 435, 3)).copy()
    identity = (
        np.broadcast_to(colors[29 - np.arange(788) % 30, None], rgb.shape).copy()
        if mapped_identity else rgb.copy()
    )
    matrix = np.broadcast_to(
        (np.arange(10) % 2).astype(np.int16), (788, 435, 10),
    ).copy()
    ctx = {
        "matched_rgb": rgb, "height_identity_rgb": identity,
        "original_matched_rgb": identity.copy(),
        "material_matrix": matrix, "original_material_matrix": matrix.copy(),
        "mask_solid": np.ones((788, 435), dtype=bool),
        "quantized_image": rgb.copy(), "original_quantized_image": identity.copy(),
        "target_w": 435, "target_h": 788, "target_width_mm": 45.0,
        "color_conf": ColorSystem.get("4-Color (RYBW)"), "color_mode": "4-Color (RYBW)",
        "color_layers": 10, "layer_height_mm": 0.08,
        "quantize_colors": 48, "modeling_mode": "color-card",
        "enable_relief": False,
    }
    p04_cache_building.run(ctx)
    cache = ctx["cache"]
    cache["color_palette"] = extract_color_palette(cache)
    return cache


@pytest.mark.parametrize(
    "source,mapped_identity",
    [("lut", False), ("material_archive", False), ("lut", True)],
)
def test_color_card_ticket_grid_survives_publication_and_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    source: str, mapped_identity: bool,
) -> None:
    cache = _worker_cache(mapped_identity=mapped_identity)
    cache["material_source"] = source
    source_palette = cache["color_palette"]
    lut_path = tmp_path / "lut.npz"
    np.savez(
        lut_path,
        rgb=np.array(
            [entry["color"] for entry in source_palette] + [(255, 0, 0)],
            dtype=np.uint8,
        ),
        stacks=np.ones((31, 10), dtype=np.int16),
    )
    materials_dir = tmp_path / "materials"
    for name, reflectance in [("white", 0.95), ("black", 0.01)]:
        material_dir = materials_dir / name
        material_dir.mkdir(parents=True)
        (material_dir / "material.json").write_text(
            json.dumps({"material_name": name, "material_type": "PLA"}),
            encoding="utf-8",
        )
        (material_dir / "stage_A_parameters.json").write_text(
            json.dumps({"parameters": {
                "channels": [{"E": [reflectance] * 3, "k": [4.0] * 3}],
                "substrates": [{"substrate_id": "white", "C0": [1.0] * 3}],
            }}),
            encoding="utf-8",
        )
    monkeypatch.setattr("core.material_lut_synthesis.MATERIALS_DIR", str(materials_dir))
    monkeypatch.setenv("LUMINA_RUNTIME_CACHE_DIR", str(tmp_path / "solver-cache"))
    png_path, cache_path = tmp_path / "worker.png", tmp_path / "worker.pkl"
    Image.fromarray(cache["preview_rgba"]).save(png_path)
    cache_path.write_bytes(pickle.dumps(cache))
    pool = AsyncMock()
    pool.submit_timed.return_value = ({
        "status_msg": "Preview OK", "preview_png_path": str(png_path),
        "cache_data_path": str(cache_path),
    }, {})
    store, registry = SessionStore(ttl=600), FileRegistry()
    app = create_app()
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    app.dependency_overrides[get_worker_pool] = lambda: pool
    monkeypatch.setattr(preview.LUTManager, "get_lut_path", lambda *_args: str(lut_path))

    # Run the real GLB builder synchronously so warnings and output belong to
    # this request, while the expensive optical solve is supplied as worker output.
    def build_glb(data: dict, *, output_path: str) -> str | None:
        return generate_segmented_glb(hydrate_preview_cache(data), output_path=output_path)

    monkeypatch.setattr(preview, "generate_segmented_glb", build_glb)

    # Exercise the real builder after every edit, without racing session cleanup.
    def build_edited_glb(
        session_id: str, _store: SessionStore, _registry: FileRegistry, data: dict,
    ) -> str:
        glb_path = tmp_path / f"edited-{session_id}.glb"
        build_glb(data, output_path=str(glb_path))
        assert glb_path.read_bytes()[:4] == b"glTF"
        return "completed-inline"

    monkeypatch.setattr(replace, "schedule_glb_build", build_edited_glb)
    for logger_name in (
        "lumina.core.pipeline.s11_glb_preview", "lumina.api.routers.converter.replace",
    ):
        monkeypatch.setattr(logging.getLogger(logger_name), "propagate", True)
    caplog.set_level(logging.WARNING)
    upload = io.BytesIO()
    Image.new("RGB", (3, 2), "red").save(upload, format="PNG")
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post(
        "/api/convert/preview",
        files={"image": ("source.png", upload.getvalue(), "image/png")},
        data={
            "lut_name": "fixture", "color_mode": "4-Color (RYBW)",
            "modeling_mode": "color-card", "material_source": source,
            "selected_materials": '["white", "black"]',
            "material_layer_count": "10", "material_layer_height_mm": "0.08",
            "target_width_mm": "45", "enable_relief": "false", "quantize_colors": "48",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    sid = body["session_id"]
    try:
        assert len(body["palette"]) == 30
        expected_palette = [entry["hex"] for entry in source_palette]
        assert [entry["matched_hex"] for entry in body["palette"]] == expected_palette
        assert [entry["quantized_hex"] for entry in body["palette"]] == expected_palette
        assert body["dimensions"]["width"] == 1700
        assert body["dimensions"]["height"] == 524
        with Image.open(io.BytesIO(client.get(body["preview_url"]).content)) as image:
            assert image.size == (1700, 524)
        assert body["preview_glb_url"]
        assert client.get(body["preview_glb_url"]).content[:4] == b"glTF"
        active = hydrate_preview_cache(store.get(sid)["preview_cache"])
        assert active["pixel_scale"] == pytest.approx(45.0 / 1700)
        grid_fields = (
            "matched_rgb", "mask_solid", "material_matrix", "preview_rgba",
            "quantized_image", "height_identity_rgb", "original_matched_rgb",
            "original_material_matrix", "original_quantized_image",
        )
        for name in grid_fields:
            assert active[name].shape[:2] == (524, 1700), name
        for live, original in [
            ("matched_rgb", "original_matched_rgb"),
            ("material_matrix", "original_material_matrix"),
            ("quantized_image", "original_quantized_image"),
        ]:
            np.testing.assert_array_equal(active[live], active[original])
        for entry in source_palette:
            source_mask = np.all(cache["matched_rgb"] == entry["color"], axis=-1)
            card_mask = np.all(active["matched_rgb"] == entry["color"], axis=-1)
            recipe = cache["material_matrix"][source_mask][0]
            assert np.all(active["material_matrix"][card_mask] == recipe)
        if mapped_identity:
            for entry in body["palette"]:
                color = [int(entry["matched_hex"][i:i + 2], 16) for i in (1, 3, 5)]
                source_mask = np.all(cache["matched_rgb"] == color, axis=-1)
                identity = cache["height_identity_rgb"][source_mask][0]
                identity_hex = "{:02x}{:02x}{:02x}".format(*identity)
                expected_counts = {identity_hex: 120 * 120}
                if entry["matched_hex"] == "#ffffff":
                    expected_counts["ffffff"] = 524 * 1700 - 30 * 120 * 120
                assert entry["height_key_counts"] == expected_counts
        else:
            np.testing.assert_array_equal(
                active["height_identity_rgb"], active["matched_rgb"],
            )
        edited = client.post("/api/convert/replace-color", json={
            "session_id": sid, "selected_color": source_palette[0]["hex"],
            "replacement_color": "#ff0000",
        })
        assert edited.status_code == 200, edited.text
        changed = hydrate_preview_cache(store.get(sid)["preview_cache"])
        assert not np.array_equal(changed["matched_rgb"], active["matched_rgb"])
        assert not np.array_equal(changed["material_matrix"], active["material_matrix"])
        np.testing.assert_array_equal(
            changed["height_identity_rgb"], active["height_identity_rgb"],
        )
        reset = client.post("/api/convert/reset-replacements", json={"session_id": sid})
        assert reset.status_code == 200, reset.text
        restored = hydrate_preview_cache(store.get(sid)["preview_cache"])
        for name in grid_fields:
            np.testing.assert_array_equal(restored[name], active[name], err_msg=name)
        with Image.open(io.BytesIO(client.get(reset.json()["preview_url"]).content)) as image:
            np.testing.assert_array_equal(np.asarray(image), active["preview_rgba"])
        assert not any(
            getattr(record, "event", "") in {
                "segmented_glb_height_identity_shape_mismatch", "converter_glb_schedule_failed",
            }
            for record in caplog.records
        )

        if not mapped_identity:
            async def run_worker(fn, *args, **_kwargs):
                return fn(*args), {}

            pool.submit_timed.side_effect = run_worker
            generated = client.post("/api/convert/generate", json={"session_id": sid, "params": {
                "lut_name": "fixture", "material_source": source,
                "selected_materials": ["white", "black"],
                "material_layer_count": 10, "material_layer_height_mm": 0.08,
                "modeling_mode": "color-card", "color_mode": "4-Color (RYBW)",
                "target_width_mm": 45,
                "color_layers": 10, "layer_height_mm": 0.08, "spacer_thick": 0.24,
                "enable_wipe_tower_auto_placement": False,
            }})
            assert generated.status_code == 200, generated.text
            download_url = generated.json()["download_url"]
            download = client.get(download_url)
            assert download.status_code == 200
            with ZipFile(io.BytesIO(download.content)) as archive:
                assert archive.testzip() is None
                assert "3D/3dmodel.model" in archive.namelist()
                assert "Metadata/project_settings.config" in archive.namelist()
                vertices = [
                    [float(vertex.attrib[axis]) for axis in ("x", "y", "z")]
                    for name in archive.namelist() if name.endswith(".model")
                    for vertex in ET.fromstring(archive.read(name)).iter(
                        "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}vertex"
                    )
                ]
                extents = np.ptp(np.asarray(vertices), axis=0)
                assert extents[0] == pytest.approx(45.0, abs=0.05)
                assert extents[1] == pytest.approx(45.0 * 524 / 1700, abs=0.05)
            store.close(sid, registry=registry)
            assert client.get(download_url).content == download.content
    finally:
        store.close(sid, registry=registry)
        registry.clear_all()
        client.close()


@pytest.mark.parametrize("shape", [(788, 435, 3), (2, 3), (2, 3, 4)])
def test_legacy_height_identity_shape_falls_back_to_display_colors(
    shape: tuple[int, ...],
) -> None:
    rgb = np.full((2, 3, 3), (10, 20, 30), dtype=np.uint8)
    palette = build_preview_response_palette({
        "color_palette": [{"hex": "#0a141e", "count": 6, "percentage": 100.0}],
        "matched_rgb": rgb, "mask_solid": np.ones((2, 3), dtype=bool),
        "height_identity_rgb": np.zeros(shape, dtype=np.uint8),
    })
    assert palette == [{
        "quantized_hex": "#0a141e", "matched_hex": "#0a141e",
        "pixel_count": 6, "percentage": 100.0,
    }]
