from io import BytesIO
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageOps

from api.dependencies import get_file_registry, get_session_store
from api.file_registry import FileRegistry
from api.routers.converter import preview
from api.session_store import SessionStore
from core.cloisonne_wire_map import custom_wire_guide


@pytest.fixture
def upload_session(tmp_path, monkeypatch):
    store, registry = SessionStore(), FileRegistry()
    sid = store.create()
    store.put(sid, "preview_cache", {"target_w": 100, "target_h": 100})
    monkeypatch.setattr(preview, "TEMP_DIR", str(tmp_path))
    monkeypatch.setattr("api.file_registry.TEMP_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(preview.router)
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    with TestClient(app) as client:
        yield client, store, registry, sid
    store.close(sid, registry=registry)


def _png(image):
    data = BytesIO()
    image.save(data, format="PNG")
    return data.getvalue()


@pytest.mark.parametrize(("ext", "fmt"), [("jpg", "JPEG"), ("jpeg", "JPEG"), ("webp", "WEBP"), ("bmp", "BMP")])
def test_upload_uses_artwork_dimensions_when_preview_cache_is_absent(upload_session, tmp_path, ext, fmt):
    client, store, _, sid = upload_session
    artwork = tmp_path / "artwork.png"
    Image.new("RGB", (100, 100)).save(artwork)
    store.put(sid, "image_path", str(artwork))
    store.put(sid, "preview_cache", None)
    payload = BytesIO()
    guide = Image.new("RGB", (105, 100), "white")
    ImageDraw.Draw(guide).line((20, 0, 20, 99), fill="black", width=3)
    guide.save(payload, format=fmt)
    resp = client.post("/upload-cloisonne-wire-map", data={"session_id": sid},
                       files={"wire_map": (f"ink.{ext}", payload.getvalue())})
    assert resp.status_code == 200, resp.text
    assert resp.json()["warnings"] == []


@pytest.mark.parametrize("kind", ["raster", "alpha", "svg"])
def test_upload_guide_preview_clear_and_session_cleanup(upload_session, kind):
    client, store, registry, sid = upload_session
    img = Image.new("RGBA", (92, 100), "white" if kind == "raster" else (0, 0, 0, 0))
    ImageDraw.Draw(img).line((23, 0, 23, 100), fill="black", width=3)
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="92" height="100"><path d="M23 0V100" fill="none" stroke="black" stroke-width="3"/></svg>'
    upload = ("guide.svg", svg, "image/svg+xml") if kind == "svg" else ("guide.png", _png(img), "image/png")
    resp = client.post("/upload-cloisonne-wire-map", data={"session_id": sid}, files={"wire_map": upload})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kind"] == ("svg" if kind == "svg" else "raster")
    assert body["original_size"] == [92, 100] and "5%" in body["warnings"][0]
    thumb, _ = registry.resolve(body["thumbnail_url"].split("/")[-1])
    with Image.open(thumb) as thumbnail:
        assert thumbnail.format == "PNG"
    path = Path(store.get(sid)["cloisonne_wire_map_path"])
    params = {"cloisonne_wire_map_path": str(path)}
    left = custom_wire_guide({**params, "cloisonne_wire_map_box": (0, 0, .5, 1)}, (100, 46))
    right = custom_wire_guide({**params, "cloisonne_wire_map_box": (.5, 0, 1, 1)}, (100, 46))
    assert left[50, 23].max() < 10 and right.min() > 245
    assert client.delete(f"/cloisonne-wire-map/{sid}").status_code == 204
    assert not any(k.startswith("cloisonne_wire_map_") for k in store.get(sid))
    store.close(sid, registry=registry)
    registry.cleanup_session(sid)
    assert not path.exists() and not Path(thumb).exists()


@pytest.mark.parametrize(("filename","payload","code"), [
    ("guide.png", b"", "cloisonne_invalid_wire_map"),
    ("bad.svg", b"<svg", "cloisonne_invalid_wire_map"),
    ("bad.tif", b"unsupported", "cloisonne_invalid_wire_map"),
    ("../outside.png", b"bad", "cloisonne_invalid_wire_map"),
    ("large.png", _png(Image.new("1", (8193, 1))), "cloisonne_geometry_budget_exceeded"),
    ("large.svg", b'<svg xmlns="http://www.w3.org/2000/svg" width="4000" height="2100"/>', "cloisonne_geometry_budget_exceeded"),
])
def test_rejected_upload_does_not_publish_or_leave_tempfiles(upload_session, tmp_path, filename, payload, code):
    client, store, _, sid = upload_session
    reply = client.post("/upload-cloisonne-wire-map", data={"session_id": sid}, files={"wire_map": (filename, payload)})
    assert reply.status_code == 422 and reply.json()["detail"]["code"] == code
    assert not list(tmp_path.iterdir()) and not store.get(sid).get("cloisonne_wire_map_path")


def test_white_lines_can_be_inverted_without_turning_transparency_into_ink(tmp_path):
    dark = Image.new("RGBA", (64, 32), (255, 255, 255, 0))
    ImageDraw.Draw(dark).line((16, 0, 16, 31), "black", width=3)
    light = Image.merge("RGBA", (*ImageOps.invert(dark.convert("RGB")).split(), dark.getchannel("A")))
    dark.save(tmp_path/"black.png")
    light.save(tmp_path/"white.png")
    guide = custom_wire_guide({"cloisonne_wire_map_path": str(tmp_path/"black.png")}, (16, 64))
    inverted = custom_wire_guide({"cloisonne_wire_map_path": str(tmp_path/"white.png"),
                                  "cloisonne_wire_map_invert": True}, (16, 64))
    np.testing.assert_array_equal(guide, inverted)
    assert np.max(guide[:, 16]) == 0 and np.min(guide[:, 48]) == 255


def test_svg_segment_limit_precedes_raster_allocation(upload_session, monkeypatch):
    from core import cloisonne_svg_budget, cloisonne_wire_map

    monkeypatch.setattr(cloisonne_svg_budget, "MAX_SEGMENTS", 8)
    monkeypatch.setattr(cloisonne_wire_map, "rasterize_svg", lambda *a, **kw: pytest.fail("unexpected raster allocation"))
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><path d="M0 0L2 2L3 3L4 4L5 5L6 6"/></svg>'
    client, _, _, sid = upload_session
    resp = client.post("/upload-cloisonne-wire-map", data={"session_id": sid}, files={"wire_map": ("guide.svg", svg)})
    assert resp.status_code == 422 and resp.json()["detail"]["code"] == "cloisonne_geometry_budget_exceeded"
