"""Exercise both native config contracts through the vectorize HTTP endpoint."""

import asyncio
import io
import json
import re
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import numpy as np
import pytest
import shapely
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient
from PIL import Image, UnidentifiedImageError

import config
from api.dependencies import get_file_registry, get_worker_pool
from api.file_registry import FileRegistry
from api.routers.vectorizer import router, vectorize_image
from api.schemas.vectorizer import VectorizeParams
from api.workers.vectorizer_workers import worker_vectorize


V3_OPTIONS = {
    "mode": "illustration",
    "method": "overlapping",
    "seam_strategy": "micro_overlap",
    "palette": "limited",
    "max_colors": 8,
    "color_detail": 77.0,
    "threshold": 92,
    "path_fidelity": 41.0,
    "corners": 23.0,
    "noise_min_area": 3,
    "detect_gradients": True,
    "detect_shapes": True,
    "snap_curves_to_lines": True,
    "create_fills": True,
    "create_strokes": True,
    "max_stroke_width": 4.5,
    "preserve_alpha": False,
    "ignore_background": True,
    "auto_grouping": False,
    "analytic_polish": False,
    "refine_face_colors": False,
    "max_working_dim": 256,
    "max_threads": 1,
    "compute_quality": True,
    "max_anchors": 10000,
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "TEMP_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(router)
    registry = FileRegistry()

    class InlinePool:
        async def submit(self, fn, *args, **kwargs):
            return fn(*args)

    app.dependency_overrides[get_worker_pool] = InlinePool
    app.dependency_overrides[get_file_registry] = lambda: registry
    with TestClient(app) as test_client:
        yield test_client


def _post(client, params):
    with io.BytesIO() as stream:
        Image.new("RGB", (32, 32), "red").save(stream, format="PNG")
        return client.post(
            "/api/vectorize", data={"params": json.dumps(params)},
            files={"image": ("input.png", stream.getvalue(), "image/png")},
        )


def test_corrupt_png_returns_reexport_guidance(client, tmp_path):
    stream = io.BytesIO()
    Image.new("RGB", (64, 64), "red").save(stream, format="PNG")
    data = bytearray(stream.getvalue())
    data[data.index(b"IDAT") + 5] ^= 0xFF  # Break the zlib header and chunk CRC.
    response = client.post("/api/vectorize", files={"image": ("broken.png", bytes(data), "image/png")})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "vectorizer_image_decode_failed"
    assert detail["recoverable"] is True
    assert "重新导出" in detail["message"] and "re-export" in detail["message"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("failure", "status"), [
    (UnidentifiedImageError("private.png"), 422),
    (OSError("unrecognized data stream contents when reading image file"), 422),
    (ValueError("failed to decode image buffer"), 422),
    (ValueError("failed to decode GIF image buffer"), 422),
    (ValueError("empty image buffer"), 422),
    (ValueError("invalid encoded image size"), 422),
    (RuntimeError("OpenCV: pixels <= CV_IO_MAX_IMAGE_PIXELS"), 422),
    (ValueError("encoded image exceeds decoder size limit"), 422),
    (Image.DecompressionBombError("Image size exceeds limit of 178956970 pixels, could be decompression bomb DOS attack."), 422),
    (ValueError("image width and height must be positive"), 422),
    (SyntaxError("broken PNG file (bad header checksum in b'IDAT')"), 422),
    (zlib.error("Error -3 while decompressing data: incorrect data check"), 422),
    (RuntimeError("vectorization failed"), 500),
    (OSError("could not write output"), 500),
    (ValueError("invalid worker output"), 500),
])
def test_only_input_decode_errors_return_422(client, monkeypatch, failure, status):
    def fail(*args):
        raise failure

    monkeypatch.setattr("neroued_vectorizer.vectorize", fail)
    response = _post(client, {})
    assert response.status_code == status
    assert str(failure) not in response.text


@pytest.fixture
def v3_binding(monkeypatch):
    captured = []
    summary = {
        "resolved_mode": "illustration", "resolved_method": "overlapping",
        "num_regions": 3, "elapsed_ms": 2.25,
    }
    result = SimpleNamespace(
        svg="<svg/>", palette_hex=["#123abc"], width=32, height=32, num_shapes=2,
        resolved_num_colors=1, palette=[SimpleNamespace(r=18, g=58, b=188)],
        to_dict=lambda: summary,
    )

    class V3Config:
        method = None
        seam_strategy = None

        def __init__(self, **options):
            self.options = options

        def to_dict(self):
            return self.options

    def vectorize(_image, cfg):
        captured.append(cfg.options)
        return result

    monkeypatch.setitem(
        sys.modules, "neroued_vectorizer",
        SimpleNamespace(VectorizerConfig=V3Config, vectorize=vectorize),
    )
    return captured, result, summary


def test_v3_native_fields_win_over_legacy_and_metadata_reaches_http(client, v3_binding):
    options, _, summary = v3_binding
    response = _post(client, VectorizeParams(num_colors=4, smoothness=0.0).model_dump() | V3_OPTIONS)
    assert response.status_code == 200, response.text
    assert options == [V3_OPTIONS]
    assert response.json()["metadata"].items() >= summary.items()
    assert response.json()["palette"] == ["#123abc"]
    assert response.json()["num_shapes"] == 2


def test_v3_legacy_controls_and_print_defaults(client, v3_binding):
    options, result, _ = v3_binding
    del result.palette_hex
    assert _post(client, VectorizeParams().model_dump()).status_code == 200
    response = _post(client, VectorizeParams(
        num_colors=9, smoothness=0.25, detail_level=0.75,
        min_region_area=17, max_working_pixels=490000,
    ).model_dump())
    assert response.status_code == 200, response.text
    assert options[0]["method"] == "abutting"
    assert options[0]["seam_strategy"] == "none"
    assert options[0]["detect_gradients"] is False
    assert options[1]["palette"] == "limited"
    assert options[1]["max_colors"] == 9
    assert options[1]["path_fidelity"] > options[0].get("path_fidelity", 60)
    assert options[1]["noise_min_area"] == 17
    assert options[1]["max_working_dim"] == 700
    assert response.json()["palette"] == ["#123abc"]


def test_v3_accepts_all_panel_controls_together(client, v3_binding):
    options, _, _ = v3_binding
    response = _post(client, {
        "num_colors": 8, "smoothness": 0.25, "detail_level": 0.75,
        "max_working_pixels": 4000000, "curve_fit_error": 1.3,
        "contour_simplify": 0.7, "min_region_area": 25,
    })
    assert response.status_code == 200, response.text
    assert options == [{
        "method": "abutting", "seam_strategy": "none", "detect_gradients": False,
        "palette": "limited", "max_colors": 8, "path_fidelity": 80,
        "max_working_dim": 2000, "noise_min_area": 25,
    }]


def test_v3_names_unsupported_legacy_controls_before_tracing(client, v3_binding):
    options, _, _ = v3_binding
    legacy = {
        "svg_enable_stroke": False, "svg_stroke_width": 1, "thin_line_max_radius": 3,
        "enable_coverage_fix": False, "min_coverage_ratio": 0.9,
        "smoothing_spatial": 12, "smoothing_color": 20, "slic_region_size": 12,
        "edge_sensitivity": 0.5, "refine_passes": 2, "enable_antialias_detect": True,
        "aa_tolerance": 4, "merge_segment_tolerance": 0.1, "max_merge_color_dist": 30,
        "min_contour_area": 8, "min_hole_area": 2,
    }
    response = _post(client, legacy)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert all(field in detail for field in legacy)
    assert "恢复默认值" in detail and "Reset" in detail
    assert options == []


def test_v3_legacy_curve_knobs_steer_fidelity(client, v3_binding):
    options, _, _ = v3_binding
    assert _post(client, {"curve_fit_error": 0.3, "contour_simplify": 0.2}).status_code == 200
    assert _post(client, {"curve_fit_error": 1.3, "contour_simplify": 0.7}).status_code == 200
    assert options[0]["path_fidelity"] > 60 > options[1]["path_fidelity"]


@pytest.mark.parametrize("worker_failed", [False, True], ids=["result", "error"])
async def test_cancelled_route_reclaims_worker_files_without_removing_worker_input(
    tmp_path, monkeypatch, worker_failed,
):
    monkeypatch.setattr(config, "TEMP_DIR", str(tmp_path))
    started = asyncio.Event()
    release = asyncio.Event()
    delivered = asyncio.Event()
    registry = FileRegistry()
    svg_path = tmp_path / "late.svg"
    handoff = tmp_path / "handoff.png"

    class PausedPool:
        async def submit(self, fn, image_path, params, **kwargs):
            started.set()
            await release.wait()
            assert Path(image_path).read_bytes() == b"source"
            handoff.write_bytes(b"native input")
            delivered.set()
            if worker_failed:
                error = RuntimeError("native failure")
                error._pending_cleanup_paths = [str(handoff)]
                raise error
            svg_path.write_text("<svg/>", encoding="utf-8")
            return {"svg_path": str(svg_path), "_pending_cleanup_paths": [str(handoff)]}

    upload = UploadFile(io.BytesIO(b"source"), filename="source.png")
    request = asyncio.create_task(vectorize_image(upload, "{}", PausedPool(), registry))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request

        release.set()
        await asyncio.wait_for(delivered.wait(), timeout=5)
        await asyncio.sleep(0)  # Let the completion callback run.
        assert list(tmp_path.iterdir()) == []
    finally:
        release.set()
        await upload.close()


def test_legacy_config_and_response_remain_compatible(client, monkeypatch):
    defaults = VectorizeParams().model_dump()
    seen = []

    def vectorize(_image, cfg):
        seen.append(vars(cfg))
        return SimpleNamespace(
            svg_content="<svg/>", width=32, height=32, num_shapes=1,
            resolved_num_colors=1, palette=[SimpleNamespace(to_rgb255=lambda: (9, 8, 7))],
        )

    monkeypatch.setitem(sys.modules, "neroued_vectorizer", SimpleNamespace(
        VectorizerConfig=lambda: SimpleNamespace(**defaults), vectorize=vectorize,
    ))
    response = _post(client, {"num_colors": 5, "detail_level": 0.33})
    assert response.status_code == 200, response.text
    assert seen == [defaults | {"num_colors": 5, "detail_level": 0.33}]
    assert response.json()["palette"] == ["#090807"]
    assert "metadata" not in response.json()
    assert client.get("/api/vectorize/defaults").json() == {"defaults": defaults}

    unsupported = _post(client, {"method": "abutting"})
    assert unsupported.status_code == 422, unsupported.text
    assert "method" in unsupported.text and "0.3" in unsupported.text
    assert len(seen) == 1


@pytest.mark.parametrize("params,field", [
    ({"mode": "pixel"}, "mode"), ({"method": "layered"}, "method"),
    ({"seam_strategy": "stroke"}, "seam_strategy"), ({"palette": "fixed"}, "palette"),
    ({"max_colors": 1}, "max_colors"), ({"max_colors": 257}, "max_colors"),
    ({"threshold": 256}, "threshold"), ({"color_detail": 101}, "color_detail"),
    ({"path_fidelity": -1}, "path_fidelity"), ({"corners": 101}, "corners"),
    ({"noise_min_area": -1}, "noise_min_area"), ({"max_threads": -1}, "max_threads"),
    ({"max_stroke_width": -0.1}, "max_stroke_width"), ({"max_anchors": 0}, "max_anchors"),
    ({"max_working_dim": 2**31}, "max_working_dim"),
    ({"create_fills": False}, "create_fills"),
])
def test_invalid_v3_option_returns_named_422(client, v3_binding, params, field):
    options, _, _ = v3_binding
    response = _post(client, params)
    assert response.status_code == 422, response.text
    assert field in response.text
    assert options == []


def test_real_v3_wheel_traces_flat_shapes_into_native_svg_geometry(tmp_path, monkeypatch):
    import neroued_vectorizer as nv
    from core.native_svg_adapter import NativeSvgGeometry, analyze_native_svg

    monkeypatch.setattr(config, "TEMP_DIR", str(tmp_path))
    upload = tmp_path / "flag.png"
    image = Image.new("RGB", (90, 60), "#e40026")
    image.paste("#2334ff", (30, 0, 60, 60))
    image.paste("#faf176", (60, 0, 90, 60))
    image.save(upload)
    result = worker_vectorize(str(upload), V3_OPTIONS | {
        "mode": "flat_graphic", "method": "abutting", "seam_strategy": "none",
        "detect_gradients": False, "create_strokes": False, "ignore_background": False,
        "snap_curves_to_lines": False, "detect_shapes": False, "preserve_alpha": True,
    })
    svg_path = result["svg_path"]
    assert not upload.exists()
    assert (result["width"], result["height"]) == (90, 60)
    assert len(result["palette"]) == 3
    assert all(re.fullmatch(r"#[a-fA-F0-9]{6}", color) for color in result["palette"])
    assert result["metadata"]["resolved_mode"] == "flat_graphic"
    assert result["metadata"]["resolved_method"] == "abutting"
    assert result["metadata"]["quality"]["computed"]
    assert "data-lumina-origin=" in Path(svg_path).read_text(encoding="utf-8")
    outcome = analyze_native_svg(svg_path, 90.0, 0.02, expand_stroke_to_fill=True)
    assert isinstance(outcome, NativeSvgGeometry), outcome
    assert {s["color"] for s in outcome.shape_data} == {(228, 0, 38), (35, 52, 255), (250, 241, 118)}
    visible = [s["geometry"] for s in outcome.clipped_shapes]
    assert sum(s.area for s in visible) == pytest.approx(shapely.union_all(visible).area, abs=0.01)
    assert shapely.union_all(visible).area == pytest.approx(
        outcome.image_vectorizer_bounds.area, rel=1e-6,
    )

    from api.workers.converter_workers import worker_generate_model

    monkeypatch.setattr(config, "MODELS_DIR", str(tmp_path))
    lut_path = tmp_path / "RYBW.npz"
    np.savez(
        lut_path,
        rgb=np.array([[228, 0, 38], [250, 241, 118], [35, 52, 255], [255, 255, 255]], dtype=np.uint8),
        stacks=np.repeat(np.arange(4)[:, None], 5, axis=1).astype(np.int16),
    )
    model = worker_generate_model(str(svg_path), str(lut_path), {
        "target_width_mm": 90.0,
        "spacer_thick": 1.2,
        "structure_mode": "Single-sided",
        "color_mode": "4-Color (RYBW)",
        "add_loop": False, "loop_width": 4.0, "loop_length": 8.0, "loop_hole": 2.5, "loop_pos": None,
        "modeling_mode": config.ModelingMode.VECTOR,
    })
    assert model["threemf_path"], model["status_msg"]
    with ZipFile(model["threemf_path"]) as archive:
        assert archive.testzip() is None
        assert "3D/3dmodel.model" in archive.namelist()


def _encode_image(image: Image.Image, fmt: str, **kwargs: object) -> bytes:
    stream = io.BytesIO()
    image.save(stream, format=fmt, **kwargs)
    return stream.getvalue()


def _banded_rgb() -> Image.Image:
    image = Image.new("RGB", (96, 64), (255, 255, 255))
    image.paste((220, 20, 60), (0, 16, 96, 32))
    image.paste((255, 230, 0), (0, 32, 96, 48))
    image.paste((0, 102, 255), (48, 48, 96, 64))
    return image


@pytest.mark.parametrize(("filename", "payload", "content_type"), [
    ("cmyk.jpg", None, "image/jpeg"),
    ("gray16.png", None, "image/png"),
    ("la.png", None, "image/png"),
    ("palette.png", None, "image/png"),
])
def test_compatible_edge_bitmaps_vectorize(client, filename, payload, content_type):
    image = _banded_rgb()
    if filename == "cmyk.jpg":
        payload = _encode_image(image.convert("CMYK"), "JPEG", quality=90)
    elif filename == "gray16.png":
        samples = np.linspace(0, 65535, 96 * 64, dtype=np.uint16).reshape(64, 96)
        payload = _encode_image(
            Image.frombytes("I;16", (96, 64), samples.astype("<u2").tobytes()), "PNG",
        )
    elif filename == "la.png":
        gray = image.convert("LA")
        payload = _encode_image(gray, "PNG")
    else:
        rgba = image.convert("RGBA")
        palette = rgba.convert("P")
        payload = _encode_image(palette, "PNG", transparency=0)

    response = client.post(
        "/api/vectorize",
        files={"image": (filename, payload, content_type)},
        data={"params": "{}"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["num_shapes"] > 0
    assert body["svg_url"].startswith("/api/files/")


def test_empty_and_truncated_gif_uploads_return_decode_422(client, tmp_path):
    empty = client.post("/api/vectorize", files={"image": ("empty.png", b"", "image/png")})
    assert empty.status_code == 422, empty.text
    assert empty.json()["detail"]["code"] == "vectorizer_image_decode_failed"

    gif = bytearray(_encode_image(_banded_rgb().convert("P"), "GIF"))
    truncated = client.post(
        "/api/vectorize", files={"image": ("broken.gif", bytes(gif[:20]), "image/gif")},
    )
    assert truncated.status_code == 422, truncated.text
    detail = truncated.json()["detail"]
    assert detail["code"] == "vectorizer_image_decode_failed"
    assert "重新导出" in detail["message"] and "re-export" in detail["message"]
    assert list(tmp_path.iterdir()) == []


def test_fully_transparent_png_returns_empty_content_422(client, tmp_path):
    payload = _encode_image(Image.new("RGBA", (64, 64), (0, 0, 0, 0)), "PNG")
    response = client.post(
        "/api/vectorize", files={"image": ("blank.png", payload, "image/png")},
    )
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "vectorizer_empty_content"
    assert "全透明" in detail["message"] and "transparent" in detail["message"]
    assert "滤斑" in detail["message"] and "speckle" in detail["message"]
    assert list(tmp_path.iterdir()) == []


def test_oversized_png_header_returns_too_large_422(client, tmp_path):
    ihdr = (65535).to_bytes(4, "big") + (65535).to_bytes(4, "big") + bytes([8, 2, 0, 0, 0])

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            len(payload).to_bytes(4, "big") + kind + payload
            + (zlib.crc32(kind + payload) & 0xFFFFFFFF).to_bytes(4, "big")
        )

    payload = (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(b"\x00" * 16)) + chunk(b"IEND", b"")
    )
    response = client.post(
        "/api/vectorize", files={"image": ("huge.png", payload, "image/png")},
    )
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "vectorizer_image_too_large"
    assert "缩小" in detail["message"] and "Reduce" in detail["message"]
    assert list(tmp_path.iterdir()) == []


def test_native_unreadable_jpeg2000_named_jpg_falls_back_to_pillow(client):
    try:
        payload = _encode_image(_banded_rgb(), "JPEG2000")
    except (OSError, ValueError, KeyError):
        pytest.skip("Pillow JPEG2000 support is unavailable")
    response = client.post(
        "/api/vectorize", files={"image": ("photo.jpg", payload, "image/jpeg")},
    )
    assert response.status_code == 200, response.text
    assert response.json()["num_shapes"] > 0
