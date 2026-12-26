"""Unit and contract tests for whole-plate multi-object export (/api/convert/generate-plate)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch
import xml.etree.ElementTree as ET
import zipfile

from fastapi.testclient import TestClient
import numpy as np
import pytest
import trimesh

from api.dependencies import get_file_registry, get_session_store
from api.schemas.responses import GenerateResponse
from api.app import app
from utils.bambu_3mf_writer import export_scene_with_slicer_metadata
from utils.merged_bambu_3mf_writer import (
    build_centered_layout_transform,
    read_layout_source_bounds_and_slots,
)


def _make_box_3mf(path: Path, *, width_mm: float, height_mm: float, depth_mm: float = 1.2) -> Path:
    mesh = trimesh.creation.box(extents=(width_mm, height_mm, depth_mm))
    mesh.apply_translation((width_mm * 0.5, height_mm * 0.5, depth_mm * 0.5))
    scene = trimesh.Scene()
    scene.add_geometry(mesh, node_name="White", geom_name="White")
    export_scene_with_slicer_metadata(
        scene=scene,
        output_path=str(path),
        slot_names=["White"],
        preview_colors={"White": (245, 245, 245, 255)},
        project_slot_names=["White", "Black", "Cyan", "Magenta"],
        color_mode="4-Color",
        printer_id="bambu-h2d",
        slicer="BambuStudio",
        nozzle_size="0.4",
        base_height_mm=0.8,
        color_height_mm=0.4,
        face_orientation="down",
    )
    return path


def test_build_centered_layout_transform_rotates_and_grounds_z() -> None:
    t = build_centered_layout_transform(
        min_x=0.0,
        max_x=40.0,
        min_y=0.0,
        max_y=20.0,
        min_z=0.5,
        x_mm=100.0,
        y_mm=80.0,
        rotation_deg=90.0,
        scale_x=1.0,
        scale_y=1.0,
    )
    assert len(t) == 12
    # Center (20, 10, 0.5) should map to (100, 80, 0.0)
    cx = t[0] * 20.0 + t[3] * 10.0 + t[9]
    cy = t[1] * 20.0 + t[4] * 10.0 + t[10]
    cz = t[8] * 0.5 + t[11]
    assert cx == pytest.approx(100.0, abs=1e-6)
    assert cy == pytest.approx(80.0, abs=1e-6)
    assert cz == pytest.approx(0.0, abs=1e-6)


def test_generate_plate_mixed_raster_and_svg_survives_session_cleanup(tmp_path: Path) -> None:
    png_path = tmp_path / "photo.png"
    svg_path = tmp_path / "logo.svg"
    lut_path = tmp_path / "dummy.npy"
    png_path.write_bytes(b"\x89PNG\r\n\x1a\n")
    svg_path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40"/>', encoding="utf-8")
    np.save(lut_path, np.zeros((32, 3), dtype=np.uint8))

    src_png_3mf = _make_box_3mf(tmp_path / "obj_png.3mf", width_mm=40.0, height_mm=30.0)
    src_svg_3mf = _make_box_3mf(tmp_path / "obj_svg.3mf", width_mm=35.0, height_mm=35.0)

    bounds, slots = read_layout_source_bounds_and_slots(src_png_3mf)
    assert bounds[1] - bounds[0] == pytest.approx(40.0, abs=1e-3)
    assert len(slots) >= 1

    store = get_session_store()
    registry = get_file_registry()
    s1 = f"plate-test-png-{tmp_path.name}"
    s2 = f"plate-test-svg-{tmp_path.name}"
    preview_cache = {
        "color_conf": {"slots": ["White", "Black", "Cyan", "Magenta"]},
        "material_matrix": np.zeros((4, 4, 5), dtype=np.int16),
        "mask_solid": np.ones((4, 4), dtype=bool),
        "target_w": 40,
        "target_h": 30,
        "target_width_mm": 40.0,
        "layer_height_mm": 0.08,
        "color_layers": 5,
    }
    store.put(s1, "image_path", str(png_path))
    store.put(s1, "lut_path", str(lut_path))
    store.put(s1, "material_source", "lut")
    store.put(s1, "preview_cache", preview_cache)
    store.put(s2, "image_path", str(svg_path))
    store.put(s2, "lut_path", str(lut_path))
    store.put(s2, "material_source", "lut")
    store.put(s2, "preview_cache", {**preview_cache, "target_w": 35, "target_h": 35, "target_width_mm": 35.0})

    observed_outline: dict[str, bool] = {}
    observed_inner: dict[str, tuple[bool | None, float]] = {}

    async def fake_convert_generate(body, *, store, registry, pool):
        observed_outline[body.session_id] = body.params.outline_through_backing
        observed_inner[body.session_id] = (body.params.enable_inner_outline, body.params.inner_outline_width)
        src = src_png_3mf if body.session_id == s1 else src_svg_3mf
        copy_path = tmp_path / f"gen_{body.session_id}.3mf"
        copy_path.write_bytes(src.read_bytes())
        fid = registry.register_path(body.session_id, str(copy_path), filename=copy_path.name)
        return GenerateResponse(
            status="ok",
            message="ok",
            download_url=f"/api/files/{fid}",
            preview_3d_url=None,
            threemf_disk_path=None,
            warnings=[],
            vector_diagnostics=[],
        )

    payload = {
        "plate_width_mm": 256.0,
        "plate_depth_mm": 256.0,
        "objects": [
            {
                "object_id": "obj-png",
                "name": "photo.png",
                "session_id": s1,
                "x_mm": 70.0,
                "y_mm": 120.0,
                "width_mm": 40.0,
                "height_mm": 30.0,
                "rotation_deg": 0.0,
                "params": {
                    "target_width_mm": 40.0,
                    "spacer_thick": 0.8,
                    "lut_name": "dummy.npy",
                    "color_mode": "4-Color (CMYW)",
                    "modeling_mode": "high-fidelity",
                    "separate_backing": True,
                    "enable_outline": True,
                    "printer_id": "bambu-h2d",
                    "slicer": "BambuStudio",
                    "nozzle_size": "0.4",
                },
            },
            {
                "object_id": "obj-svg",
                "name": "logo.svg",
                "session_id": s2,
                "x_mm": 160.0,
                "y_mm": 120.0,
                "width_mm": 35.0,
                "height_mm": 35.0,
                "rotation_deg": 90.0,
                "params": {
                    "target_width_mm": 35.0,
                    "spacer_thick": 0.8,
                    "lut_name": "dummy.npy",
                    "color_mode": "4-Color (CMYW)",
                    "modeling_mode": "vector",
                    "separate_backing": True,
                    "enable_outline": True,
                    "outline_through_backing": True,
                    "enable_inner_outline": True,
                    "inner_outline_width": 3.25,
                    "printer_id": "bambu-h2d",
                    "slicer": "BambuStudio",
                    "nozzle_size": "0.4",
                },
            },
        ],
    }

    with patch("api.routers.converter.plate.convert_generate", new=AsyncMock(side_effect=fake_convert_generate)):
        client = TestClient(app)
        res = client.post("/api/convert/generate-plate", json=payload)
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["status"] == "ok"
        assert observed_outline == {s1: False, s2: True}
        assert observed_inner == {s1: (None, 2.0), s2: (True, 3.25)}
        locked = client.post(
            "/api/convert/generate-plate",
            json={**payload, "plate_z_boundaries_um": [0, 80, 160, 360, 560, 760]},
        )
        assert locked.status_code == 422
        assert "incompatible with a locked plate Z plan" in locked.json()["detail"]
        inner_only_items = [
            {**item, "params": {**item["params"], "enable_outline": False,
                                "separate_backing": False, "outline_through_backing": False,
                                "enable_inner_outline": item["object_id"] == "obj-svg"}}
            for item in payload["objects"]
        ]
        locked_inner = client.post(
            "/api/convert/generate-plate",
            json={**payload, "objects": inner_only_items, "plate_z_boundaries_um": [0, 80, 160, 360, 560, 760]},
        )
        assert locked_inner.status_code == 422
        assert "enable_inner_outline" in locked_inner.json()["detail"]
        download_url = data["download_url"]
        assert download_url.startswith("/api/files/")

        # Close/clean up both source sessions; final plate 3MF download must still survive!
        store.close(s1)
        store.close(s2)
        registry.cleanup_session(s1)
        registry.cleanup_session(s2)

        dl = client.get(download_url)
        assert dl.status_code == 200
        merged_out = tmp_path / "downloaded_plate.3mf"
        merged_out.write_bytes(dl.content)
        with zipfile.ZipFile(merged_out, "r") as zf:
            names = set(zf.namelist())
            assert "3D/3dmodel.model" in names
            model = ET.fromstring(zf.read("3D/3dmodel.model"))
            build_items = model.findall("./{*}build/{*}item")
            assert len(build_items) == 2
            for item, source, expected_center, expected_rotation in zip(
                build_items,
                (src_png_3mf, src_svg_3mf),
                ((70.0, 120.0), (160.0, 120.0)),
                ((1.0, 0.0, 0.0, 1.0), (0.0, 1.0, -1.0, 0.0)),
            ):
                bounds, _ = read_layout_source_bounds_and_slots(source)
                center = [(bounds[0] + bounds[1]) / 2, (bounds[2] + bounds[3]) / 2]
                matrix = [float(value) for value in item.attrib["transform"].split()]
                actual_center = (
                    matrix[0] * center[0] + matrix[3] * center[1] + matrix[9],
                    matrix[1] * center[0] + matrix[4] * center[1] + matrix[10],
                )
                assert actual_center == pytest.approx(expected_center, abs=1e-5)
                assert (matrix[0], matrix[1], matrix[3], matrix[4]) == pytest.approx(
                    expected_rotation, abs=1e-5,
                )


def test_generate_plate_rejects_out_of_bounds_object() -> None:
    payload = {
        "plate_width_mm": 100.0,
        "plate_depth_mm": 100.0,
        "objects": [
            {
                "object_id": "obj-oob",
                "name": "oob.png",
                "session_id": "missing-session",
                "x_mm": 95.0,
                "y_mm": 50.0,
                "width_mm": 40.0,
                "height_mm": 30.0,
                "rotation_deg": 0.0,
                "params": {
                    "target_width_mm": 40.0,
                    "spacer_thick": 0.8,
                    "lut_name": "dummy.npy",
                    "color_mode": "4-Color (CMYW)",
                    "modeling_mode": "high-fidelity",
                    "printer_id": "bambu-h2d",
                    "slicer": "BambuStudio",
                    "nozzle_size": "0.4",
                },
            }
        ],
    }
    client = TestClient(app)
    res = client.post("/api/convert/generate-plate", json=payload)
    assert res.status_code == 422
    assert "outside the build plate" in res.text
