"""Integration tests for converter generate router log canaries."""

from __future__ import annotations

import io
import json
import logging
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from api.dependencies import get_file_registry, get_session_store, get_worker_pool
from api.file_registry import FileRegistry
from api.routers.converter import generate as generate_router
from api.session_store import SessionStore
from api.worker_pool import WorkerPoolManager


@pytest.fixture()
def generate_harness(monkeypatch):
    """Create an isolated generate-router test client."""

    store = SessionStore(ttl=1800)
    registry = FileRegistry()
    pool = MagicMock(spec=WorkerPoolManager)
    pool.submit = AsyncMock()
    # These canary tests use sentinel worker output, not native file fixtures.
    monkeypatch.setattr(generate_router, "require_material_selection", lambda *args, **kwargs: {"materials": []})
    monkeypatch.setattr(generate_router, "read_wipe_tower_placement_warnings", lambda path: [])
    monkeypatch.setattr(generate_router, "_resolve_batch_plate_dimensions", lambda *args, **kwargs: (256.0, 256.0))

    test_app = FastAPI()
    test_app.include_router(generate_router.router, prefix="/api/convert")
    test_app.dependency_overrides[get_session_store] = lambda: store
    test_app.dependency_overrides[get_file_registry] = lambda: registry
    test_app.dependency_overrides[get_worker_pool] = lambda: pool

    with TestClient(test_app, raise_server_exceptions=False) as client:
        yield {"client": client, "store": store, "registry": registry, "pool": pool}

    store.clear_all()


def _capture_generate_logger(caplog: pytest.LogCaptureFixture) -> logging.Logger:
    logger = logging.getLogger("lumina.api.routers.converter.generate")
    logger.addHandler(caplog.handler)
    logger.propagate = False
    caplog.set_level(logging.INFO, logger=logger.name)
    return logger


def _seed_large_format_session(store: SessionStore, tmp_path) -> str:
    image_path = tmp_path / "poster.png"
    lut_path = tmp_path / "palette.npy"
    Image.fromarray(np.zeros((20, 20, 3), dtype=np.uint8)).save(image_path)
    np.save(lut_path, np.zeros((1,), dtype=np.uint8))

    session_id = store.create()
    store.put(
        session_id,
        "preview_cache",
        {
            "target_w": 20,
            "target_h": 20,
            "target_width_mm": 20.0,
        },
    )
    store.put(session_id, "image_path", str(image_path))
    store.put(session_id, "source_basename", "poster")
    store.put(session_id, "lut_path", str(lut_path))
    store.put(session_id, "replacement_regions", [])
    store.put(session_id, "free_color_set", set())
    return session_id


def _fake_3mf(tmp_path, name: str = "tile.3mf") -> str:
    path = tmp_path / name
    path.write_bytes(b"fake-3mf")
    return str(path)


def _fake_glb(tmp_path, name: str = "preview.glb") -> str:
    path = tmp_path / name
    path.write_bytes(b"fake-glb")
    return str(path)


def _fake_batch_sidecar(tmp_path, name: str = "batch.json") -> str:
    path = tmp_path / name
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "source_filename": "batch.png",
                "xy_bbox_mm": {"width_mm": 30.0, "depth_mm": 20.0},
                "slots": [
                    {
                        "slot_id": 0,
                        "slot_name": "White",
                        "preview_color": "#ffffff",
                        "material_id": "GFL00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return str(path)


def _make_png_upload(name: str = "input.png") -> tuple[str, io.BytesIO, str]:
    image = Image.fromarray(np.zeros((10, 10, 3), dtype=np.uint8))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    return (name, buffer, "image/png")


class TestGenerateLargeFormatCanary:
    """Successful generate-large-format requests emit the structured done canary."""

    def test_generate_large_format_emits_contract_canary(
        self,
        generate_harness,
        tmp_path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        store: SessionStore = generate_harness["store"]
        pool: MagicMock = generate_harness["pool"]
        client: TestClient = generate_harness["client"]
        session_id = _seed_large_format_session(store, tmp_path)
        pool.submit = AsyncMock(
            return_value={
                "threemf_path": _fake_3mf(tmp_path),
                "glb_path": None,
                "status_msg": "ok",
            },
        )

        target_logger = _capture_generate_logger(caplog)
        try:
            response = client.post(
                "/api/convert/generate-large-format",
                json={
                    "session_id": session_id,
                    "params": {
                        "target_height_mm": 20.0,
                        "tile_width_mm": 20.0,
                        "tile_height_mm": 20.0,
                        "params": {
                            "lut_name": "test_lut",
                            "target_width_mm": 20.0,
                            "modeling_mode": "high-fidelity",
                            "color_mode": "4-Color (RYBW)",
                        },
                    },
                },
            )
        finally:
            target_logger.removeHandler(caplog.handler)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "ok"
        assert body["tile_count"] == 1

        records = [
            record
            for record in caplog.records
            if getattr(record, "event", None) == "converter_generate_large_format_done"
        ]
        assert len(records) == 1
        record = records[0]
        assert record.levelno == logging.INFO
        assert record.session_id == session_id
        assert record.total_width_mm == 20.0
        assert record.total_height_mm == 20.0
        assert record.tile_width_mm == 20.0
        assert record.tile_height_mm == 20.0
        assert record.is_svg_vector is False
        assert record.prefer_raster_svg is False
        assert record.recipe_override_count == 0
        assert record.warning_count == 0


class TestBatchCanary:
    """Batch endpoint canary verifies merged-artifact logging contract."""

    def test_batch_emits_sessionless_contract_canary(
        self,
        generate_harness,
        tmp_path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        pool: MagicMock = generate_harness["pool"]
        client: TestClient = generate_harness["client"]
        pool.submit = AsyncMock(
            return_value={
                "threemf_path": _fake_3mf(tmp_path, "batch.3mf"),
                "preview_glb_path": _fake_glb(tmp_path, "batch.glb"),
                "metadata_sidecar_path": _fake_batch_sidecar(tmp_path),
                "xy_bbox_mm": (30.0, 20.0),
                "status_msg": "ok",
            },
        )

        target_logger = _capture_generate_logger(caplog)
        try:
            with (
                patch(
                    "api.routers.converter.generate.LUTManager.get_lut_path",
                    return_value=str(tmp_path / "palette.npy"),
                ),
                patch(
                    "api.routers.converter.generate.ensure_png_tempfile",
                    new=AsyncMock(return_value=str(tmp_path / "uploaded.png")),
                ),
                patch(
                    "api.routers.converter.generate.MergedBambu3MFWriter.write",
                    side_effect=lambda _items, output_path, **_kwargs: output_path.write_bytes(
                        b"fake-merged-3mf"
                    ),
                ),
            ):
                response = client.post(
                    "/api/convert/batch",
                    files=[("images", _make_png_upload("batch.png"))],
                    data={
                        "lut_name": "test_lut",
                        "color_mode": "4-Color (RYBW)",
                        "modeling_mode": "high-fidelity",
                    },
                )
        finally:
            target_logger.removeHandler(caplog.handler)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "ok"
        assert body["results"][0]["status"] == "success"

        records = [
            record
            for record in caplog.records
            if getattr(record, "event", None) == "batch_merge_3mf_done"
        ]
        assert len(records) == 1
        record = records[0]
        assert record.levelno == logging.INFO
        assert isinstance(record.session_id, str)
        assert len(record.session_id) == 32
        assert record.model_count == 1
        assert record.success_count == 1
        assert record.failure_count == 0
        assert record.exceeds_plate is False


def test_cloisonne_native_svg_wire_requires_uploaded_svg(generate_harness, tmp_path):
    session_id = _seed_large_format_session(generate_harness["store"], tmp_path)
    response = generate_harness["client"].post("/api/convert/generate", json={
        "session_id": session_id,
        "params": {"lut_name": "test_lut", "enable_cloisonne": True, "cloisonne_wire_source": "svg"},
    })
    assert response.status_code == 422
    assert "requires an SVG" in response.json()["detail"]
    generate_harness["pool"].submit.assert_not_called()


@pytest.mark.parametrize("mode", ["vector", "high-fidelity"])
@pytest.mark.parametrize("route", ["generate-puzzle", "generate-large-format"])
def test_native_wire_tiling_fails_before_work_is_queued(generate_harness, route, mode):
    from api.routers.converter import puzzle

    app = generate_harness["client"].app
    app.include_router(puzzle.router, prefix="/api/convert")
    params = {"lut_name": "test_lut", "enable_cloisonne": True, "cloisonne_wire_source": "svg",
              "modeling_mode": mode, "target_width_mm": 40}
    tiling = ({"rows": 1, "cols": 2, "sizing_mode": "grid"} if route == "generate-puzzle"
              else {"tile_width_mm": 20, "tile_height_mm": 40})
    response = generate_harness["client"].post(f"/api/convert/{route}", json={
        "session_id": "not-queued", "params": {"params": params, "target_height_mm": 40, **tiling},
    })
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "cloisonne_svg_tiling_unsupported"
    generate_harness["pool"].submit.assert_not_awaited()


def test_cloisonne_worker_budget_error_reaches_the_generate_response(generate_harness, tmp_path):
    import pickle
    from core.errors import CloisonneBudgetError

    session_id = _seed_large_format_session(generate_harness["store"], tmp_path)
    failure = CloisonneBudgetError("Reduce the dimensions of the SVG guide.")
    generate_harness["pool"].submit_timed = AsyncMock(side_effect=pickle.loads(pickle.dumps(failure)))
    response = generate_harness["client"].post("/api/convert/generate", json={
        "session_id": session_id, "params": {"lut_name": "test_lut", "enable_cloisonne": True},
    })
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "cloisonne_geometry_budget_exceeded" and detail["recoverable"]
    assert failure.detail in detail["message"] and "采样密度" in detail["message"]



@pytest.mark.parametrize("source", ["structural", "lineart", "palette", "custom"])
def test_svg_vector_large_format_delivers_gold_wire_on_every_tile(generate_harness, tmp_path, source):
    from pathlib import Path
    from zipfile import ZipFile
    from xml.etree import ElementTree

    store = generate_harness["store"]
    session_id = _seed_large_format_session(store, tmp_path)
    svg = tmp_path / "iris.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40">'
                   '<rect width="40" height="40" fill="#f8e996"/>'
                   '<circle cx="20" cy="20" r="12" fill="#267590" stroke="black"/></svg>')
    store.put(session_id, "image_path", str(svg))
    store.put(session_id, "lut_path", str(Path(__file__).parent / "fixtures/lut_regression/bambulab_pla_basic_rybw.npy"))
    if source == "custom":
        guide = tmp_path / "separate.png"
        pixels = np.full((40, 40), 255, np.uint8)
        pixels[:, 8:11] = 0
        Image.fromarray(pixels).save(guide)
        store.put(session_id, "cloisonne_wire_map_path", str(guide))
    async def run_worker(fn, *args):
        return fn(*args)

    generate_harness["pool"].submit = run_worker
    response = generate_harness["client"].post("/api/convert/generate-large-format", json={
        "session_id": session_id, "params": {"tile_width_mm": 12, "tile_height_mm": 24, "target_height_mm": 24,
            "params": {"lut_name": "test_lut", "modeling_mode": "vector", "target_width_mm": 24,
                       "printer_id": "bambu-x1c", "enable_cloisonne": True, "cloisonne_wire_source": source}},
    })
    assert response.status_code == 200, response.text
    file_id = response.json()["download_url"].split("/")[-1]
    path, _ = generate_harness["registry"].resolve(file_id)
    with ZipFile(path) as archive:
        tiles = [name for name in archive.namelist() if name.endswith(".3mf")]
        assert len(tiles) == 2
        for name in tiles:
            with ZipFile(io.BytesIO(archive.read(name))) as tile:
                settings = json.loads(tile.read("Metadata/project_settings.config"))
                parts = ElementTree.fromstring(tile.read("Metadata/model_settings.config")).findall(".//part")
                slots = {part.find("metadata[@key='name']").get("value"):
                         int(part.find("metadata[@key='extruder']").get("value")) for part in parts}
                assert {"Backing", "Wire"} < slots.keys()
                assert settings["filament_colour"][slots["Wire"] - 1] == "#DAA520"


@pytest.mark.parametrize("route", ["generate", "batch", "generate-puzzle", "generate-large-format"])
def test_hole_compensation_conflict_precedes_worker_submission(generate_harness, tmp_path, route):
    from api.routers.converter import puzzle

    client = generate_harness["client"]
    client.app.include_router(puzzle.router, prefix="/api/convert")
    params = {"lut_name": "test_lut", "enable_cloisonne": True, "svg_hole_compensation_enabled": True}
    sid = _seed_large_format_session(generate_harness["store"], tmp_path)
    if route == "batch":
        response = client.post("/api/convert/batch", data=params, files=[("images", _make_png_upload())])
    else:
        if route != "generate":
            tile = ({"sizing_mode": "grid", "rows": 1, "cols": 2} if route == "generate-puzzle"
                    else {"tile_width_mm": 10, "tile_height_mm": 20})
            params = {"params": params, "target_height_mm": 20, **tile}
        response = client.post("/api/convert/" + route, json={"session_id": sid, "params": params})
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "cloisonne_svg_hole_compensation_conflict"
    assert "关闭" in detail["message"] and "Disable" in detail["message"]
    generate_harness["pool"].submit.assert_not_called()


@pytest.mark.parametrize("invalid", [
    {"cloisonne_wire_source": "svg"}, {"cloisonne_fill_mode": "unknown"},
    {"cloisonne_enamel_mode": "unknown"}, {"cloisonne_wire_profile": "unknown"},
    {"cloisonne_wire_width_mm": 1.3}, {"cloisonne_wire_height_mm": 0},
    {"cloisonne_wire_width_mm": "nan"}, {"cloisonne_wire_height_mm": "inf"},
])
def test_batch_rejects_invalid_wire_request_before_submission(generate_harness, invalid):
    response = generate_harness["client"].post("/api/convert/batch",
        data={"enable_cloisonne": True, **invalid},
        files=[("images", ("first.svg", b"<svg/>", "image/svg+xml")), ("images", _make_png_upload())])
    assert response.status_code == 422
    generate_harness["pool"].submit.assert_not_called()

@pytest.mark.parametrize("fill,source", [("empty", "lineart"), ("printed", "structural")])
def test_batch_preserves_wire_and_optical_roles_per_assembly(generate_harness, monkeypatch, fill, source):
    from pathlib import Path
    from xml.etree import ElementTree
    from zipfile import ZipFile

    lut = Path(__file__).parent / "fixtures/lut_regression/bambulab_pla_basic_rybw.npy"
    monkeypatch.setattr(generate_router.LUTManager, "get_lut_path", lambda *args, **kw: str(lut))
    async def run_worker(fn, *args):
        return fn(*args)

    generate_harness["pool"].submit = run_worker
    response = generate_harness["client"].post("/api/convert/batch",
        files=[("images", _make_png_upload(name)) for name in ("a.png", "b.png")],
        data={"lut_name": "test_lut", "printer_id": "bambu-x1c", "target_width_mm": 16,
              "enable_cloisonne": True, "cloisonne_wire_source": source, "cloisonne_fill_mode": fill,
              "cloisonne_enamel_mode": "optical", "cloisonne_wire_width_mm": 0.64})
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["results"]) == 2 and all(item["status"] == "success" for item in body["results"])
    path, _ = generate_harness["registry"].resolve(body["download_url"].split("/")[-1])
    with ZipFile(path) as batch:
        project = json.loads(batch.read("Metadata/project_settings.config"))
        objects = ElementTree.fromstring(batch.read("Metadata/model_settings.config")).findall("object")
        assert len(objects) == 2
        for obj in objects:
            parts = [{m.get("key"): m.get("value") for m in p.findall("metadata")} for p in obj.findall("part")]
            wire, = [p for p in parts if p["name"] == "Wire"]
            assert project["filament_colour"][int(wire["extruder"]) - 1] == "#DAA520"
            if fill == "empty":
                assert len(parts) == 2 and project["wall_generator"] == "classic"
            else:
                assert any(p.get("wall_loops") == "0" for p in parts)


@pytest.mark.parametrize("route", ["generate", "batch", "generate-puzzle", "generate-large-format"])
def test_custom_wire_map_is_required_before_queuing(generate_harness, tmp_path, route):
    from api.routers.converter import puzzle

    client = generate_harness["client"]
    client.app.include_router(puzzle.router, prefix="/api/convert")
    sid = _seed_large_format_session(generate_harness["store"], tmp_path)
    params = {"lut_name": "test_lut", "enable_cloisonne": True, "cloisonne_wire_source": "custom"}
    if route == "batch":
        response = client.post("/api/convert/batch", data=params, files=[("images", _make_png_upload())])
        code = "cloisonne_custom_wire_map_batch_unsupported"
    else:
        if route != "generate":
            tile = ({"sizing_mode": "grid", "rows": 1, "cols": 2} if route == "generate-puzzle"
                    else {"tile_width_mm": 10, "tile_height_mm": 20})
            params = {"params": params, "target_height_mm": 20, **tile}
        response = client.post("/api/convert/" + route, json={"session_id": sid, "params": params})
        code = "cloisonne_wire_map_required"
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == code
    generate_harness["pool"].submit.assert_not_called()


def test_cleanup_keeps_same_custom_guide_for_second_export(generate_harness, tmp_path):
    from pathlib import Path
    from api.routers.converter import cleanup, preview

    client, store = generate_harness["client"], generate_harness["store"]
    for module in (cleanup, preview):
        client.app.include_router(module.router, prefix="/api/convert")
    sid = _seed_large_format_session(store, tmp_path)
    lut = Path(__file__).parent / "fixtures/lut_regression/bambulab_pla_basic_rybw.npy"
    store.put(sid, "lut_path", str(lut))
    ink = np.full((20, 20), 255, np.uint8)
    ink[:, 5:7] = 0
    payload = io.BytesIO()
    Image.fromarray(ink).save(payload, format="PNG")
    uploaded = client.post("/api/convert/upload-cloisonne-wire-map", data={"session_id": sid},
                           files={"wire_map": ("vertical.png", payload.getvalue())})
    assert uploaded.status_code == 200, uploaded.text
    seen = []

    async def generate(fn, image, lut, params):
        seen.append((params["wire_height_mm"], Path(params["cloisonne_wire_map_path"]).read_bytes()))
        return fn(image, lut, params), {}

    generate_harness["pool"].submit_timed = generate
    for height in (.64, .72):
        response = client.post("/api/convert/generate", json={"session_id": sid, "params": {
            "lut_name": "test_lut", "target_width_mm": 24, "printer_id": "bambu-x1c",
            "enable_cloisonne": True, "cloisonne_wire_source": "custom", "cloisonne_fill_mode": "empty",
            "wire_width_mm": .64, "wire_height_mm": height,
        }})
        assert response.status_code == 200, response.text
        assert response.json()["preview_3d_url"]
        cleaned = client.post("/api/convert/cleanup-session-files", json={"session_id": sid})
        assert cleaned.status_code == 200
        thumb = generate_harness["registry"].resolve(uploaded.json()["thumbnail_url"].split("/")[-1])
        assert thumb and Path(thumb[0]).exists()
    assert seen == [(.64, payload.getvalue()), (.72, payload.getvalue())]


def test_export_input_copy_fallback_keeps_nested_relief_inputs(tmp_path, monkeypatch):
    import errno
    from api.routers.converter.export_inputs import ExportInputs

    owned = tmp_path / "session"
    owned.mkdir()
    workspace = tmp_path / "export"
    workspace.mkdir()
    heightmap = owned / "height.png"
    heightmap.write_bytes(b"heightmap")
    materials = owned / "materials"
    materials.mkdir()
    (materials / "material.json").write_text("{}")
    shared_lut = tmp_path / "shared.npy"
    shared_lut.touch()

    def cross_device(*_args):
        raise OSError(errno.EXDEV, "different filesystems")

    monkeypatch.setattr(os, "link", cross_device)
    inputs = ExportInputs(workspace, [str(owned)])
    params = inputs.worker_params({"heightmap_path": str(heightmap),
                                  "converter_params": {"heightmap_path": str(heightmap), "materials_dir": str(materials)}})
    assert inputs.pin(str(shared_lut), lut=True) == str(shared_lut)
    assert params["heightmap_path"] == params["converter_params"]["heightmap_path"]
    heightmap.unlink()
    (materials / "material.json").unlink()
    assert Path(params["heightmap_path"]).read_bytes() == b"heightmap"
    assert (Path(params["converter_params"]["materials_dir"]) / "material.json").read_text() == "{}"
