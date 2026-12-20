"""Outlines must survive batch and large-format conversion to real 3MF."""

from __future__ import annotations

import io
import json
from collections.abc import Callable, Iterator
from pathlib import Path
import xml.etree.ElementTree as ET
import zipfile

from fastapi.testclient import TestClient
from PIL import Image
import pytest
import trimesh

from api.session_store import SessionStore
from config import PrinterConfig


@pytest.fixture
def batch_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, SessionStore]]:
    from api.app import create_app
    from api.dependencies import get_file_registry, get_session_store, get_worker_pool
    from api.file_registry import FileRegistry
    from core import material_lut_provider, material_lut_synthesis
    from core.pipeline import s09_export_3mf, s11_glb_preview
    from utils.lut_manager import LUTManager

    # Resolve the catalog RYBW name to the repository's 4-colour LUT fixture.
    rybw_lut = Path(__file__).parent / "fixtures/frozen_assets/luts/4c/Aliz&PLA&4色RYBW&20260211.npy"
    get_lut_path = LUTManager.get_lut_path
    monkeypatch.setattr(LUTManager, "get_lut_path", classmethod(
        lambda cls, name: str(rybw_lut) if name == "bambulab - bambulab_pla_basic_rybw" else get_lut_path(name)
    ))
    for name in ("MODELS_DIR", "OUTPUT_DIR", "TEMP_DIR"):
        monkeypatch.setattr(f"config.{name}", str(tmp_path))
    monkeypatch.setattr(s09_export_3mf, "MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(s11_glb_preview, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("LUMINA_RUNTIME_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(material_lut_provider, "MATERIALS_DIR", str(tmp_path))
    monkeypatch.setattr(material_lut_synthesis, "MATERIALS_DIR", str(tmp_path))
    for name, level in (("White", 1.0), ("Black", 0.01)):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "material.json").write_text(json.dumps({
            "material_name": name, "material_type": "PLA",
        }), encoding="utf-8")
        (directory / "stage_A_parameters.json").write_text(json.dumps({
            "parameters": {
                "channels": [{"E": [level] * 3, "k": [1.0] * 3}],
                "substrates": [{"substrate_id": "white", "C0": [1.0] * 3}],
            },
        }), encoding="utf-8")

    class InlinePool:
        """Keep generation and export real; replace process scheduling only."""
        max_workers = 1
        is_alive = True

        async def submit(self, function: Callable[..., dict], *args: object) -> dict:
            return function(*args)

        async def submit_timed(self, function: Callable[..., dict], *args: object) -> tuple[dict, dict]:
            return await self.submit(function, *args), {}

    app = create_app()
    registry, store = FileRegistry(), SessionStore()
    app.dependency_overrides[get_worker_pool] = lambda: InlinePool()
    app.dependency_overrides[get_file_registry] = lambda: registry
    app.dependency_overrides[get_session_store] = lambda: store
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, store


@pytest.mark.parametrize("source", ["lut", "material_archive"])
@pytest.mark.parametrize(("extension", "mode", "transparent"), [
    ("png", "high-fidelity", False), ("png", "high-fidelity", True),
    ("png", "pixel", False), ("svg", "high-fidelity", False), ("svg", "vector", False),
])
@pytest.mark.parametrize("enabled", [False, True])
def test_batch_outline_matches_preview_and_download(
    batch_client: tuple[TestClient, SessionStore], tmp_path: Path,
    source: str, extension: str, mode: str, transparent: bool, enabled: bool,
) -> None:
    client, store = batch_client
    if extension == "svg":
        content_type = "image/svg+xml"
        image = b'<svg xmlns="http://www.w3.org/2000/svg" width="40" height="30"><rect width="40" height="30" fill="white"/></svg>'
    else:
        content_type = "image/png"
        buffer = io.BytesIO()
        artwork = Image.new(
            "RGBA" if transparent else "RGB", (40, 30),
            (0, 0, 0, 0) if transparent else "white",
        )
        if transparent:
            # Asymmetric silhouette with transparent margins, not a canvas rectangle.
            artwork.paste("white", (10, 5, 20, 25))
            artwork.paste("white", (10, 15, 35, 25))
        artwork.save(buffer, format="PNG")
        image = buffer.getvalue()
    data = {
        "lut_name": "bambulab - bambulab_pla_basic_rybw",
        "target_width_mm": "20", "spacer_thick": "1.2", "modeling_mode": mode,
        "structure_mode": "Single-sided", "enable_cleanup": "false",
        "enable_wipe_tower_auto_placement": "false",
        "native_filament_profiles": json.dumps({
            name: "Bambu PLA Basic @BBL H2D" for name in ("White", "Red", "Yellow", "Blue", "Black")
        }),
    }
    outline_width = 1.5 if transparent else 2.0
    # Omitting both fields exercises compatibility with existing batch clients.
    if enabled:
        data.update(enable_outline="true", outline_width=str(outline_width))
        if extension == "svg" and mode == "high-fidelity":
            data.update(enable_coating="true", coating_height_mm="0.08")
    if source == "material_archive":
        data.update(material_source=source, selected_materials=json.dumps(["Black", "White"]),
                    material_backing_material_index="1")
    files = [("images", (f"image-{i}.{extension}", image, content_type)) for i in range(2)]
    session_id = store.create()

    response = client.post("/api/convert/batch", data=data, files=files)

    assert response.status_code == 200, response.text
    payload = response.json()
    assert [item["status"] for item in payload["results"]] == ["success", "success"], payload
    expected_xy = [12.5, 10] if transparent else [20, 15]
    outline_expansion = 2 * outline_width
    if mode == "pixel" and source == "lut":
        # Pixel models and outline widths snap to the nozzle pitch.
        pitch = PrinterConfig.NOZZLE_WIDTH
        pixel_width = int(20 / pitch)
        expected_xy = [pixel_width * pitch, int(pixel_width * 30 / 40) * pitch]
        outline_expansion = 2 * round(outline_width / pitch) * pitch
    if enabled:
        expected_xy = [dimension + outline_expansion for dimension in expected_xy]
    # The native vector pipeline has no generated GLB without a reusable
    # session preview. Batch uploads currently have no such session.
    assert len(payload["preview_items"]) == (0 if mode == "vector" else 2)
    for item in payload["preview_items"]:
        assert [item["width_mm"], item["depth_mm"]] == pytest.approx(expected_xy, abs=0.1)
        preview = client.get(item["url"])
        assert preview.status_code == 200
        scene = trimesh.load_scene(io.BytesIO(preview.content), file_type="glb", process=False)
        # The viewer excludes this invisible alignment anchor from model bounds.
        for node in list(scene.graph.nodes_geometry):
            if node == "preview_canvas_bounds":
                scene.delete_geometry(scene.graph[node][1])
        assert scene.extents[:2] == pytest.approx(expected_xy, abs=0.1)
        assert ("Outline" in scene.geometry) is enabled
    if payload["preview_items"]:
        first, second = payload["preview_items"]
        assert second["tx_mm"] - first["tx_mm"] == pytest.approx(first["width_mm"] + 2)

    downloaded = client.get(payload["download_url"])
    assert downloaded.status_code == 200
    artifact = tmp_path / "downloaded.3mf"
    artifact.write_bytes(downloaded.content)
    merged = trimesh.load_scene(artifact, process=False)
    # Native SVG meshing includes a sub-0.1 mm expansion on each side.
    tolerance = 0.35 if mode == "vector" else 0.2
    assert merged.extents[:2] == pytest.approx([2 * expected_xy[0] + 2, expected_xy[1]], abs=tolerance)
    with zipfile.ZipFile(artifact) as archive:
        settings = ET.fromstring(archive.read("Metadata/model_settings.config"))
        project = json.loads(archive.read("Metadata/project_settings.config"))
    outlines = [part for part in settings.findall(".//part") if any(
        meta.get("key") == "name" and meta.get("value") == "Outline" for meta in part.findall("metadata")
    )]
    assert len(outlines) == (2 if enabled else 0)
    for part in outlines:
        extruder = next(meta.get("value") for meta in part.findall("metadata") if meta.get("key") == "extruder")
        # Native exporters may deduplicate or add material slots. Check the
        # selected material identity, not a hard-coded extruder number.
        index = int(extruder) - 1
        assert project["filament_colour"][index].upper() == "#FFFFFF"
        assert project["filament_settings_id"][index] == "Bambu PLA Basic @BBL H2D"

    assert client.post("/api/session/close", json={"session_id": session_id}).status_code == 200
    assert client.get(payload["download_url"]).content == downloaded.content


@pytest.mark.parametrize(("outer", "inner"), [(True, False), (False, True), (True, True)])
def test_transparent_frame_has_independent_borders_in_batch_preview_and_3mf(
    batch_client: tuple[TestClient, SessionStore], tmp_path: Path, outer: bool, inner: bool,
) -> None:
    client, _ = batch_client
    artwork = Image.new("RGBA", (40, 40), "white")
    artwork.paste((0, 0, 0, 0), (10, 10, 30, 30))
    buffer = io.BytesIO()
    artwork.save(buffer, format="PNG")
    response = client.post("/api/convert/batch", data={
        "lut_name": "bambulab - bambulab_pla_basic_rybw",
        "target_width_mm": "20", "modeling_mode": "high-fidelity",
        "structure_mode": "Single-sided", "enable_cleanup": "false",
        "enable_outline": str(outer), "outline_width": "1.0",
        "enable_inner_outline": str(inner), "inner_outline_width": "1.5",
        "enable_wipe_tower_auto_placement": "false",
    }, files=[("images", ("frame.png", buffer.getvalue(), "image/png"))])
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["results"][0]["status"] == "success", payload
    preview = client.get(payload["preview_items"][0]["url"])
    glb = trimesh.load_scene(io.BytesIO(preview.content), file_type="glb", process=False)
    artifact = tmp_path / "frame.3mf"
    artifact.write_bytes(client.get(payload["download_url"]).content)
    model = trimesh.load_scene(artifact, process=False)
    expected = ([22] if outer else []) + ([10] if inner else [])
    for scene in (glb, model):
        outlines = [mesh for name, mesh in scene.geometry.items() if "Outline" in name]
        assert outlines, list(scene.geometry)
        parts = [part for mesh in outlines for part in mesh.split(only_watertight=False)]
        parts.sort(key=lambda part: part.extents[0], reverse=True)
        assert [p.extents[0] for p in parts] == pytest.approx(expected, abs=0.25)
        for part, span in zip(parts, expected, strict=True):
            # Measure the empty square remaining inside the ring from the printed volume.
            side = part.extents[0]
            remaining = (side**2 - abs(part.volume) / part.extents[2]) ** 0.5
            assert (side - remaining) / 2 == pytest.approx(1 if span == 22 else 1.5, abs=0.12)


def test_native_svg_inner_only_export(batch_client: tuple[TestClient, SessionStore], tmp_path: Path) -> None:
    client, _ = batch_client
    svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40">'
        b'<path fill="white" fill-rule="evenodd" d="M0 0H40V40H0Z M10 10H30V30H10Z"/></svg>'
    )
    response = client.post("/api/convert/batch", data={
        "lut_name": "bambulab - bambulab_pla_basic_rybw",
        "target_width_mm": "20", "modeling_mode": "vector",
        "structure_mode": "Single-sided", "enable_cleanup": "false",
        "enable_outline": "false", "enable_inner_outline": "true", "inner_outline_width": "0.8",
        "enable_wipe_tower_auto_placement": "false",
    }, files=[("images", ("frame.svg", svg, "image/svg+xml"))])
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["results"][0]["status"] == "success", payload
    artifact = tmp_path / "inner.3mf"
    artifact.write_bytes(client.get(payload["download_url"]).content)
    scene = trimesh.load_scene(artifact, process=False)
    assert scene.extents[:2] == pytest.approx([20, 20], abs=0.35)
    outlines = [mesh for name, mesh in scene.geometry.items() if "Outline" in name]
    assert len(outlines) == 1
    assert outlines[0].extents[:2] == pytest.approx([10, 10], abs=0.35)


@pytest.mark.parametrize(("outer", "inner", "budget_limited"), [
    (False, True, False),
    (True, False, False),
    (False, True, True),
    (True, True, True),
])
def test_large_format_clip_path_fallback_keeps_global_outline(
    batch_client: tuple[TestClient, SessionStore], monkeypatch: pytest.MonkeyPatch,
    outer: bool, inner: bool, budget_limited: bool,
) -> None:
    from api.routers.converter import generate
    from core.vector_large_format import SVG_LARGE_FORMAT_GENERATE_FALLBACK_WARNING

    client, _ = batch_client
    svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80" viewBox="0 0 80 80">'
        b'<defs><clipPath id="canvas"><rect width="80" height="80"/></clipPath></defs>'
        b'<path clip-path="url(#canvas)" fill="white" fill-rule="evenodd" '
        b'd="M0 0H80V80H0Z M20 20H60V60H20Z"/></svg>'
    )
    if budget_limited:
        monkeypatch.setattr(generate, "_MAX_SVG_FALLBACK_TOPOLOGY_PIXELS", 100)
    preview = client.post("/api/convert/preview", data={
        "lut_name": "bambulab - bambulab_pla_basic_rybw",
        "color_mode": "4-Color (RYBW)", "target_width_mm": "40",
        "modeling_mode": "vector", "large_format_enabled": "true",
    }, files={"image": ("frame.svg", svg, "image/svg+xml")})
    assert preview.status_code == 200, preview.text
    response = client.post("/api/convert/generate-large-format", json={
        "session_id": preview.json()["session_id"],
        "params": {
            "target_height_mm": 40, "tile_width_mm": 20, "tile_height_mm": 50,
            "params": {
                "modeling_mode": "vector", "target_width_mm": 40,
                "lut_name": "bambulab - bambulab_pla_basic_rybw",
                "color_mode": "4-Color (RYBW)", "spacer_thick": 1.2,
                "structure_mode": "Single-sided", "enable_cleanup": False,
                "enable_outline": outer, "outline_width": 2,
                "enable_inner_outline": inner, "inner_outline_width": 2,
                "printer_id": "bambu-a1", "enable_wipe_tower_auto_placement": False,
            },
        },
    })
    if budget_limited and outer != inner:
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "svg_fallback_outline_canvas_too_large"
        return

    assert response.status_code == 200, response.text
    result = response.json()
    assert SVG_LARGE_FORMAT_GENERATE_FALLBACK_WARNING in result["warnings"]
    assert result["tile_count"] == 2 and not result["failed_tiles"]
    download = client.get(result["download_url"])
    assert download.status_code == 200, download.text
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        tiles = [name for name in archive.namelist() if name.endswith(".3mf")]
        assert len(tiles) == 2
        for name in tiles:
            scene = trimesh.load_scene(io.BytesIO(archive.read(name)), file_type="3mf", process=False)
            outlines = [mesh for key, mesh in scene.geometry.items() if "Outline" in key]
            assert len(outlines) == 1, (name, list(scene.geometry))
            outline, = outlines
            assert outline.is_volume
            # Each tile owns half the inner 20 mm or outer 40 mm ring,
            # with no new frame on the seam. Allow the fallback renderer's
            # pixel-grid quantization (one or two 0.1 mm rows).
            expected_area = (72 if inner else 0) + (168 if outer else 0)
            assert outline.volume / outline.extents[2] == pytest.approx(expected_area, abs=3)
            assert sorted(outline.extents[:2]) == pytest.approx(
                [22, 44] if outer else [10, 20], abs=0.25,
            )
