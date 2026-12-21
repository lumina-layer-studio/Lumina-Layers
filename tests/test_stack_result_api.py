"""Focused API tests for the Workshop 1.3.0 stack snapshot route."""

from __future__ import annotations

import asyncio
import base64
import io
import os
import struct
import threading
import time
import zlib
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin

from api.app import app
from api.dependencies import get_session_store
from api.preview_cache_artifacts import ARTIFACT_SCHEMA
from api.routers.converter import stack_result as stack_module
from api.session_store import SessionStore
from config import LUTMetadata, PaletteEntry

_test_store: SessionStore = SessionStore(ttl=1800)

_CONTRACT_ERROR_CODES = {
    "permission-denied",
    "rpc-payload-invalid",
    "rpc-binary-too-large",
    "rpc-rate-limited",
    "rpc-timeout",
    "stack-result-unavailable",
    "stack-result-uncommitted",
    "stack-snapshot-expired",
    "stack-snapshot-stale",
    "stack-result-capacity-exceeded",
}


client = TestClient(app)


@pytest.fixture(autouse=True)
def _stack_result_api_store():
    global _test_store
    original = dict(app.dependency_overrides)
    _test_store = SessionStore(ttl=1800)
    app.dependency_overrides[get_session_store] = lambda: _test_store
    stack_module.reset_stack_result_state_for_tests()
    try:
        yield
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original)


def _quadrant_arrays() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    rgb = np.zeros((16, 16, 3), dtype=np.uint8)
    mask = np.ones((16, 16), dtype=bool)
    matrix = np.zeros((16, 16, 3), dtype=np.int32)
    rgb[0:8, 0:8] = (10, 20, 30)
    matrix[0:8, 0:8] = (1, 2, 0)
    rgb[0:8, 8:16] = (40, 50, 60)
    matrix[0:8, 8:16] = (2, 1, 0)
    rgb[8:16, 0:8] = (70, 80, 90)
    matrix[8:16, 0:8] = (3, 3, 0)
    rgb[8:16, 8:16] = (100, 110, 120)
    matrix[8:16, 8:16] = (0, 0, 0)
    return rgb, mask, matrix


def _seed_session(tmp_path: Path, revision: int = 7) -> str:
    lut_path = tmp_path / "lut.npy"
    lut_path.write_bytes(b"placeholder")
    rgb, mask, matrix = _quadrant_arrays()
    session_id = _test_store.create()
    cache = {
        "matched_rgb": rgb,
        "mask_solid": mask,
        "material_matrix": matrix,
        "color_mode": "4-Color CMYW",
        "slot_names": ["White", "Cyan", "Magenta", "Yellow"],
        "preview_colors": {
            "White": (255, 255, 255, 255),
            "Cyan": (0, 134, 214, 255),
            "Magenta": (236, 0, 140, 255),
            "Yellow": (244, 238, 42, 255),
        },
        "color_conf": {
            "slots": ["White", "Cyan", "Magenta", "Yellow"],
            "preview": {
                0: (255, 255, 255, 255),
                1: (0, 134, 214, 255),
                2: (236, 0, 140, 255),
                3: (244, 238, 42, 255),
            },
        },
        "lut_metadata": None,
        "layer_height_mm": 0.08,
        "spacer_thick": 0.48,
        "target_width_mm": 20.0,
        "target_w": 16,
        "target_h": 16,
    }
    _test_store.put(session_id, "preview_cache", cache)
    _test_store.put(session_id, "lut_path", str(lut_path))
    _test_store.put(session_id, "material_source", "lut")
    _test_store.put(session_id, "color_mode", "4-Color CMYW")
    _test_store.put(session_id, "layer_height_mm", 0.08)
    _test_store.put(session_id, "spacer_thick", 0.48)
    _test_store.put(session_id, "target_width_mm", 20.0)
    _test_store.put(session_id, "image_path", "source.png")
    _test_store.put(session_id, "editor_content_revision", revision)
    return session_id


def _snapshot(session_id: str) -> dict:
    response = client.post(
        "/api/convert/stack-snapshot",
        json={
            "sessionId": session_id,
            "includePreviewPng": True,
            "includePixelMap": True,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _palette_metadata() -> LUTMetadata:
    return LUTMetadata(
        palette=[
            PaletteEntry(color="White", material="PLA", hex_color="#FFFFFF"),
            PaletteEntry(color="Cyan", material="PLA", hex_color="#00FFFF"),
            PaletteEntry(color="Magenta", material="PLA", hex_color="#FF00FF"),
            PaletteEntry(color="Yellow", material="PLA", hex_color="#FFFF00"),
        ],
        color_mode="4-Color CMYW",
        max_color_layers=3,
        layer_height_mm=0.08,
        base_channel_idx=0,
    )


def _seed_virtual_session(tmp_path: Path) -> str:
    """Seed a LUT session whose palette and matrix include one virtual material."""

    lut_path = tmp_path / "virtual-lut.npy"
    lut_path.write_bytes(b"placeholder")
    rgb = np.zeros((8, 8, 3), dtype=np.uint8)
    mask = np.ones((8, 8), dtype=bool)
    matrix = np.zeros((8, 8, 3), dtype=np.int32)
    rgb[0:4, 0:4] = (245, 245, 245)
    matrix[0:4, 0:4] = (0, 0, 0)
    rgb[0:4, 4:8] = (0, 255, 0)
    matrix[0:4, 4:8] = (4, 1, 0)
    rgb[4:8, :] = (10, 20, 30)
    matrix[4:8, :] = (1, 2, 0)
    session_id = _test_store.create()
    cache = {
        "matched_rgb": rgb,
        "mask_solid": mask,
        "material_matrix": matrix,
        "color_mode": "4-Color CMYW",
        "slot_names": ["White", "Cyan", "Magenta", "Yellow", "Glow"],
        "preview_colors": {
            0: (255, 255, 255, 255),
            1: (0, 255, 255, 255),
            2: (255, 0, 255, 255),
            3: (255, 255, 0, 255),
            "Glow": (0, 255, 0, 255),
        },
        "color_conf": {
            "slots": ["White", "Cyan", "Magenta", "Yellow", "Glow"],
            "preview": {
                0: (255, 255, 255, 255),
                1: (0, 255, 255, 255),
                2: (255, 0, 255, 255),
                3: (255, 255, 0, 255),
                4: (0, 255, 0, 255),
            },
        },
        "lut_metadata": _palette_metadata(),
        "layer_height_mm": 0.08,
        "spacer_thick": 0.48,
        "target_width_mm": 20.0,
        "target_w": 8,
        "target_h": 8,
    }
    _test_store.put(session_id, "preview_cache", cache)
    _test_store.put(session_id, "lut_path", str(lut_path))
    _test_store.put(session_id, "material_source", "lut")
    _test_store.put(session_id, "color_mode", "4-Color CMYW")
    _test_store.put(session_id, "layer_height_mm", 0.08)
    _test_store.put(session_id, "spacer_thick", 0.48)
    _test_store.put(session_id, "target_width_mm", 20.0)
    _test_store.put(session_id, "image_path", "source.png")
    _test_store.put(session_id, "editor_content_revision", 3)
    _test_store.put(
        session_id,
        "recipe_overrides",
        [
            {
                "region_id": "region-glow",
                "recipe": [4, 1, 0],
                "layer_order": "Top2Bottom",
                "virtual_materials": [{"name": "Glow", "hex": "#00FF00"}],
            }
        ],
    )
    return session_id


def _seed_dynamic_session(tmp_path: Path) -> str:
    """Seed a session whose Top2Bottom matrix contains an empty ``-1`` air slot."""

    lut_path = tmp_path / "dynamic-lut.npy"
    lut_path.write_bytes(b"placeholder")
    rgb = np.full((4, 4, 3), 10, dtype=np.uint8)
    mask = np.ones((4, 4), dtype=bool)
    matrix = np.zeros((4, 4, 4), dtype=np.int32)
    matrix[:, :] = (2, 2, 2, 1)
    rgb[0:2, 0:2] = (20, 20, 20)
    matrix[0:2, 0:2] = (-1, 2, 2, 1)
    session_id = _test_store.create()
    _test_store.put(
        session_id,
        "preview_cache",
        {
            "matched_rgb": rgb,
            "mask_solid": mask,
            "material_matrix": matrix,
            "color_mode": "4-Color CMYW",
            "slot_names": ["White", "Cyan", "Magenta", "Yellow"],
            "preview_colors": {
                0: (255, 255, 255, 255),
                1: (0, 255, 255, 255),
                2: (255, 0, 255, 255),
                3: (255, 255, 0, 255),
            },
            "lut_metadata": _palette_metadata(),
            "layer_height_mm": 0.08,
            "spacer_thick": 0.48,
            "target_width_mm": 20.0,
            "target_w": 4,
            "target_h": 4,
        },
    )
    _test_store.put(session_id, "lut_path", str(lut_path))
    _test_store.put(session_id, "material_source", "lut")
    _test_store.put(session_id, "layer_height_mm", 0.08)
    _test_store.put(session_id, "spacer_thick", 0.48)
    _test_store.put(session_id, "target_width_mm", 20.0)
    _test_store.put(session_id, "image_path", "source.png")
    _test_store.put(session_id, "editor_content_revision", 1)
    return session_id


def _seed_material_archive_session(tmp_path: Path) -> str:
    selected = ["White", "Cyan"]
    rgb = np.zeros((4, 4, 3), dtype=np.uint8)
    mask = np.ones((4, 4), dtype=bool)
    matrix = np.zeros((4, 4, 2), dtype=np.int32)
    rgb[0:2, :] = (250, 250, 250)
    matrix[0:2, :] = (0, 0)
    rgb[2:4, :] = (0, 255, 255)
    matrix[2:4, :] = (1, 1)
    session_id = _test_store.create()
    _test_store.put(
        session_id,
        "preview_cache",
        {
            "matched_rgb": rgb,
            "mask_solid": mask,
            "material_matrix": matrix,
            "color_mode": "2-Color",
            "slot_names": list(selected),
            "preview_colors": {
                0: (250, 250, 250, 255),
                1: (0, 255, 255, 255),
            },
            "lut_metadata": None,
            "layer_height_mm": 0.08,
            "spacer_thick": 0.48,
            "target_width_mm": 20.0,
            "target_w": 4,
            "target_h": 4,
        },
    )
    _test_store.put(session_id, "lut_path", "__material_archive__")
    _test_store.put(session_id, "material_source", "material_archive")
    _test_store.put(session_id, "selected_materials", list(selected))
    _test_store.put(session_id, "material_layer_count", 2)
    _test_store.put(session_id, "material_layer_height_mm", 0.08)
    _test_store.put(session_id, "material_grid_resolution", 4)
    _test_store.put(session_id, "material_backing_material_index", 0)
    _test_store.put(session_id, "material_min_layer_count", 1)
    _test_store.put(session_id, "material_max_layer_count", 2)
    _test_store.put(session_id, "layer_height_mm", 0.08)
    _test_store.put(session_id, "spacer_thick", 0.48)
    _test_store.put(session_id, "target_width_mm", 20.0)
    _test_store.put(session_id, "image_path", "source.png")
    _test_store.put(session_id, "editor_content_revision", 1)
    return session_id


def _seed_artifact_ref_session(tmp_path: Path) -> str:
    """Seed a session whose preview cache is the production artifact manifest shape."""

    rgb, mask, matrix = _quadrant_arrays()
    fields: dict[str, dict] = {}
    for name, array in (
        ("matched_rgb", rgb),
        ("mask_solid", mask),
        ("material_matrix", matrix),
    ):
        path = tmp_path / f"artifact-{name}.npy"
        np.save(path, array)
        fields[name] = {
            "path": str(path),
            "shape": [int(dim) for dim in array.shape],
            "dtype": str(array.dtype),
            "nbytes": int(array.nbytes),
            "revision": 1,
        }
    metadata = {
        "color_mode": "4-Color CMYW",
        "slot_names": ["White", "Cyan", "Magenta", "Yellow"],
        "preview_colors": {
            0: (255, 255, 255, 255),
            1: (0, 255, 255, 255),
            2: (255, 0, 255, 255),
            3: (255, 255, 0, 255),
        },
        "lut_metadata": _palette_metadata(),
        "layer_height_mm": 0.08,
        "spacer_thick": 0.48,
        "target_width_mm": 20.0,
        "target_w": 16,
        "target_h": 16,
    }
    ref = {
        "schema": ARTIFACT_SCHEMA,
        "manifest_revision": 1,
        "fields": fields,
        "metadata": metadata,
    }
    lut_path = tmp_path / "artifact-lut.npy"
    lut_path.write_bytes(b"placeholder")
    session_id = _test_store.create()
    _test_store.put(session_id, "preview_cache", ref)
    _test_store.put(session_id, "lut_path", str(lut_path))
    _test_store.put(session_id, "material_source", "lut")
    _test_store.put(session_id, "layer_height_mm", 0.08)
    _test_store.put(session_id, "spacer_thick", 0.48)
    _test_store.put(session_id, "target_width_mm", 20.0)
    _test_store.put(session_id, "image_path", "source.png")
    _test_store.put(session_id, "editor_content_revision", 4)
    return session_id


def _detail_code(response) -> str | None:  # noqa: ANN001
    detail = response.json().get("detail")
    if isinstance(detail, dict):
        return detail.get("code")
    return None


_OLD_SNAPSHOT_KEYS = {
    "snapshotId",
    "capturedAt",
    "expiresAt",
    "contentRevision",
    "sourceKind",
    "colorMode",
    "materialSource",
    "layerOrder",
    "maxLayerCount",
    "dynamicLayerCount",
    "layerHeightMm",
    "spacerThickMm",
    "dimensions",
    "filaments",
    "entries",
    "previewImage",
    "pixelMap",
}


def _rgba_gradient(
    width: int,
    height: int,
    *,
    start: int = 0,
    alpha: int = 255,
) -> np.ndarray:
    pixels = np.zeros((height, width, 4), dtype=np.uint8)
    for y in range(height):
        for x in range(width):
            pixels[y, x, 0] = (start + x * 37 + y * 11 + 5) % 256
            pixels[y, x, 1] = (start + x * 13 + y * 53 + 9) % 256
            pixels[y, x, 2] = (start + x * 71 + y * 17 + 3) % 256
            pixels[y, x, 3] = alpha
    return pixels


def _write_source_png(
    path: Path,
    pixels: np.ndarray,
    *,
    metadata_text: str | None = None,
) -> Path:
    image = Image.fromarray(np.asarray(pixels, dtype=np.uint8))
    if metadata_text is None:
        image.save(path, format="PNG")
    else:
        info = PngImagePlugin.PngInfo()
        info.add_text("Comment", metadata_text)
        image.save(path, format="PNG", pnginfo=info)
    return path


def _make_grid_arrays(
    width: int,
    height: int,
    *,
    mask: np.ndarray | None = None,
    matched_rgb: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if matched_rgb is None:
        rgb = np.zeros((height, width, 3), dtype=np.uint8)
        for y in range(height):
            for x in range(width):
                rgb[y, x] = (
                    (x * 17 + y * 3 + 11) % 256,
                    (y * 29 + x * 5 + 23) % 256,
                    (x * 7 + y * 13 + 31) % 256,
                )
    else:
        rgb = np.asarray(matched_rgb, dtype=np.uint8).copy()
    if mask is None:
        solid = np.ones((height, width), dtype=bool)
    else:
        solid = np.asarray(mask, dtype=bool).copy()
    matrix = np.zeros((height, width, 3), dtype=np.int32)
    matrix[..., 0] = 1
    matrix[..., 1] = 2
    matrix[..., 2] = 0
    return rgb, solid, matrix


def _seed_source_session(
    tmp_path: Path,
    *,
    source_pixels: np.ndarray | None = None,
    width: int,
    height: int,
    mask: np.ndarray | None = None,
    matched_rgb: np.ndarray | None = None,
    modeling_mode: str | None = "high-fidelity",
    revision: int = 11,
    artifact_cache: bool = False,
    register_source: bool = True,
    image_path_override: object | None = None,
    registered_path_override: str | None = None,
    session_extra: dict | None = None,
    cache_extra: dict | None = None,
    metadata_text: str | None = None,
    source_path: Path | None = None,
    source_name: str = "source.png",
) -> tuple[str, Path]:
    if source_path is None:
        if source_pixels is None:
            source_pixels = _rgba_gradient(width, height)
        source_path = tmp_path / source_name
        _write_source_png(source_path, source_pixels, metadata_text=metadata_text)
    rgb, solid, matrix = _make_grid_arrays(
        width,
        height,
        mask=mask,
        matched_rgb=matched_rgb,
    )
    cache: dict[str, object] = {
        "matched_rgb": rgb,
        "mask_solid": solid,
        "material_matrix": matrix,
        "color_mode": "4-Color CMYW",
        "slot_names": ["White", "Cyan", "Magenta", "Yellow"],
        "preview_colors": {
            "White": (255, 255, 255, 255),
            "Cyan": (0, 134, 214, 255),
            "Magenta": (236, 0, 140, 255),
            "Yellow": (244, 238, 42, 255),
        },
        "color_conf": {
            "slots": ["White", "Cyan", "Magenta", "Yellow"],
            "preview": {
                0: (255, 255, 255, 255),
                1: (0, 134, 214, 255),
                2: (236, 0, 140, 255),
                3: (244, 238, 42, 255),
            },
        },
        "lut_metadata": None,
        "layer_height_mm": 0.08,
        "spacer_thick": 0.48,
        "target_width_mm": 20.0,
        "target_w": width,
        "target_h": height,
    }
    if cache_extra:
        cache.update(cache_extra)
    session_id = _test_store.create()
    if artifact_cache:
        fields: dict[str, dict] = {}
        for name, array in (
            ("matched_rgb", rgb),
            ("mask_solid", solid),
            ("material_matrix", matrix),
        ):
            path = tmp_path / f"source-artifact-{name}-{session_id[:8]}.npy"
            np.save(path, array)
            fields[name] = {
                "path": str(path),
                "shape": [int(dim) for dim in array.shape],
                "dtype": str(array.dtype),
                "nbytes": int(array.nbytes),
                "revision": 1,
            }
        metadata = {
            key: value
            for key, value in cache.items()
            if key not in {"matched_rgb", "mask_solid", "material_matrix"}
        }
        _test_store.put(
            session_id,
            "preview_cache",
            {
                "schema": ARTIFACT_SCHEMA,
                "manifest_revision": 1,
                "fields": fields,
                "metadata": metadata,
            },
        )
    else:
        _test_store.put(session_id, "preview_cache", cache)
    _test_store.put(session_id, "lut_path", str(tmp_path / "source-lut.npy"))
    _test_store.put(session_id, "material_source", "lut")
    _test_store.put(session_id, "color_mode", "4-Color CMYW")
    _test_store.put(session_id, "layer_height_mm", 0.08)
    _test_store.put(session_id, "spacer_thick", 0.48)
    _test_store.put(session_id, "target_width_mm", 20.0)
    if modeling_mode is not None:
        _test_store.put(session_id, "modeling_mode", modeling_mode)
    _test_store.put(
        session_id,
        "image_path",
        image_path_override if image_path_override is not None else str(source_path),
    )
    _test_store.put(session_id, "editor_content_revision", revision)
    if register_source:
        registered = (
            registered_path_override
            if registered_path_override is not None
            else str(source_path)
        )
        _test_store.register_temp_file(session_id, registered)
    if session_extra:
        for key, value in session_extra.items():
            _test_store.put(session_id, key, value)
    return session_id, source_path


def _snapshot_payload(
    session_id: str,
    *,
    include_source: object = "omit",
    include_preview: bool = True,
    include_pixel: bool = True,
    expected_revision: int | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "sessionId": session_id,
        "includePreviewPng": include_preview,
        "includePixelMap": include_pixel,
    }
    if include_source != "omit":
        payload["includeSourceImage"] = include_source
    if expected_revision is not None:
        payload["expectedEditorContentRevision"] = expected_revision
    return payload


def _post_snapshot(
    session_id: str,
    *,
    include_source: object = "omit",
    include_preview: bool = True,
    include_pixel: bool = True,
    expected_revision: int | None = None,
):
    return client.post(
        "/api/convert/stack-snapshot",
        json=_snapshot_payload(
            session_id,
            include_source=include_source,
            include_preview=include_preview,
            include_pixel=include_pixel,
            expected_revision=expected_revision,
        ),
    )


def _snapshot_with_source(
    session_id: str,
    *,
    include_source: object = True,
    include_preview: bool = True,
    include_pixel: bool = True,
) -> dict:
    response = _post_snapshot(
        session_id,
        include_source=include_source,
        include_preview=include_preview,
        include_pixel=include_pixel,
    )
    assert response.status_code == 200, response.text
    return response.json()["snapshot"]


def _png_chunks(data: bytes) -> list[tuple[str, bytes]]:
    assert data[:8] == bytes([137, 80, 78, 71, 13, 10, 26, 10])
    chunks: list[tuple[str, bytes]] = []
    offset = 8
    while offset < len(data):
        length = struct.unpack(">I", data[offset : offset + 4])[0]
        kind = data[offset + 4 : offset + 8].decode("ascii")
        payload = data[offset + 8 : offset + 8 + length]
        chunks.append((kind, payload))
        offset += 12 + length
    assert offset == len(data)
    return chunks


def _png_rgba(data: bytes) -> np.ndarray:
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == "PNG"
        assert image.mode == "RGBA"
        return np.asarray(image.convert("RGBA"), dtype=np.uint8).copy()


def _decode_source_image(snapshot: dict) -> np.ndarray:
    source_image = snapshot["sourceImage"]
    return _png_rgba(base64.b64decode(source_image["pngBase64"]))


def _expected_source_rgba(
    source_pixels: np.ndarray,
    width: int,
    height: int,
    mask: np.ndarray,
) -> np.ndarray:
    resized = Image.fromarray(np.asarray(source_pixels, dtype=np.uint8)).resize(
        (width, height),
        Image.Resampling.NEAREST,
    )
    resized_rgba = np.asarray(resized.convert("RGBA"), dtype=np.uint8)
    solid = np.asarray(mask, dtype=bool)
    expected = np.zeros_like(resized_rgba)
    expected[solid] = resized_rgba[solid]
    return expected



def test_snapshot_extracts_unique_entries_and_pixel_map(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)

    body = _snapshot(session_id)

    assert body["available"] is True
    snapshot = body["snapshot"]
    assert snapshot["contentRevision"] == 7
    assert snapshot["layerOrder"] == "Top2Bottom"
    assert snapshot["materialSource"] == "lut"
    assert snapshot["dimensions"]["imageWidthPx"] == 16
    assert snapshot["dimensions"]["physicalWidthMm"] == pytest.approx(20.0)
    assert len(snapshot["entries"]) == 4
    assert len(snapshot["filaments"]) == 4
    assert snapshot["filaments"][0]["role"] == "backing"
    assert snapshot["snapshotId"].startswith("snap_")
    assert all(entry["matchedHex"].startswith("#") for entry in snapshot["entries"])
    assert all(entry["matchedHex"].isupper() for entry in snapshot["entries"])

    index_buffer = base64.b64decode(snapshot["pixelMap"]["indexBufferBase64"])
    index_map = np.frombuffer(index_buffer, dtype="<u2").reshape(16, 16)
    assert index_map.dtype == np.uint16
    assert int(index_map.min()) == 0
    assert int(index_map.max()) == 3
    assert snapshot["pixelMap"]["transparentSentinel"] == 65535

    preview_png = base64.b64decode(snapshot["previewImage"]["pngBase64"])
    assert preview_png.startswith(b"\x89PNG\r\n\x1a\n")


def test_snapshot_payload_carries_no_session_identifier(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)

    snapshot = _snapshot(session_id)["snapshot"]

    serialized = repr(snapshot)
    assert session_id not in serialized
    assert "sessionId" not in snapshot
    assert "session_id" not in snapshot


def test_snapshot_reports_unavailable_session() -> None:
    response = client.post(
        "/api/convert/stack-snapshot",
        json={"sessionId": "does-not-exist"},
    )
    assert response.status_code == 200
    assert response.json() == {
        "available": False,
        "reason": "no-active-session",
        "snapshot": None,
    }


def test_snapshot_reports_missing_committed_preview() -> None:
    session_id = _test_store.create()

    response = client.post(
        "/api/convert/stack-snapshot",
        json={"sessionId": session_id},
    )

    assert response.status_code == 200
    assert response.json() == {
        "available": False,
        "reason": "no-committed-preview",
        "snapshot": None,
    }


def test_snapshot_rejects_stale_expected_revision(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path, revision=7)

    response = client.post(
        "/api/convert/stack-snapshot",
        json={
            "sessionId": session_id,
            "expectedEditorContentRevision": 6,
        },
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "stack-snapshot-stale"


def test_snapshot_rejects_stack_depth_above_contract_limit(
    tmp_path: Path,
) -> None:
    session_id = _test_store.create()
    rgb = np.zeros((2, 2, 3), dtype=np.uint8)
    mask = np.ones((2, 2), dtype=bool)
    matrix = np.zeros((2, 2, 33), dtype=np.int32)
    _test_store.put(
        session_id,
        "preview_cache",
        {
            "matched_rgb": rgb,
            "mask_solid": mask,
            "material_matrix": matrix,
            "slot_names": ["White"],
            "lut_metadata": None,
        },
    )
    _test_store.put(session_id, "image_path", "source.png")

    response = client.post(
        "/api/convert/stack-snapshot",
        json={"sessionId": session_id},
    )

    assert response.status_code == 422
    assert _detail_code(response) == "stack-result-capacity-exceeded"
    assert _detail_code(response) in _CONTRACT_ERROR_CODES


def test_snapshot_flags_virtual_material_from_native_palette_length(
    tmp_path: Path,
) -> None:
    session_id = _seed_virtual_session(tmp_path)

    snapshot = _snapshot(session_id)["snapshot"]

    filaments = {slot["slotId"]: slot for slot in snapshot["filaments"]}
    assert set(filaments) == {0, 1, 2, 3, 4}
    assert filaments[4]["isVirtual"] is True
    assert filaments[4]["role"] == "virtual"
    assert filaments[4]["hex"] == "#00FF00"
    assert filaments[4]["displayName"] == "Glow"
    assert filaments[0]["isVirtual"] is False

    virtual_entries = [
        entry
        for entry in snapshot["entries"]
        if 4 in entry["layerStackTopToBottom"]
    ]
    assert virtual_entries
    assert all(entry["hasVirtualMaterial"] is True for entry in virtual_entries)


def test_snapshot_include_flags_can_disable_binary_payloads(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)

    response = client.post(
        "/api/convert/stack-snapshot",
        json={
            "sessionId": session_id,
            "includePreviewPng": False,
            "includePixelMap": False,
        },
    )

    assert response.status_code == 200, response.text
    snapshot = response.json()["snapshot"]
    assert snapshot["previewImage"] is None
    assert snapshot["pixelMap"] is None


def test_snapshot_hydrates_artifact_ref_preview_cache(tmp_path: Path) -> None:
    session_id = _seed_artifact_ref_session(tmp_path)

    body = _snapshot(session_id)

    snapshot = body["snapshot"]
    assert snapshot["dimensions"]["imageWidthPx"] == 16
    assert snapshot["dimensions"]["solidPixelCount"] == 256
    assert len(snapshot["entries"]) == 4


def test_dynamic_layer_minus_one_survives_snapshot(tmp_path: Path) -> None:
    session_id = _seed_dynamic_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]

    air_entries = [
        entry
        for entry in snapshot["entries"]
        if -1 in entry["layerStackTopToBottom"]
    ]
    assert air_entries
    assert air_entries[0]["effectiveLayerCount"] == 3
    assert air_entries[0]["layerStackTopToBottom"] == [-1, 2, 2, 1]


def test_material_archive_snapshot_metadata(tmp_path: Path) -> None:
    session_id = _seed_material_archive_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]

    assert snapshot["materialSource"] == "material_archive"
    filaments = {slot["slotId"]: slot for slot in snapshot["filaments"]}
    assert filaments[0]["role"] == "backing"
    assert filaments[1]["role"] == "color"


def test_snapshot_table_is_bounded_per_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stack_module, "MAX_SNAPSHOTS_PER_SESSION", 2)
    session_id = _seed_session(tmp_path)
    first = _snapshot(session_id)["snapshot"]
    _snapshot(session_id)
    _snapshot(session_id)

    assert first["snapshotId"] not in stack_module._SNAPSHOTS


@pytest.mark.parametrize(
    "bad_value",
    ["true", "false", 1, 0, None, [], {"include": True}],
)
def test_source_image_request_flag_is_strict_boolean(
    tmp_path: Path,
    bad_value: object,
) -> None:
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(2, 2),
        width=2,
        height=2,
    )

    response = client.post(
        "/api/convert/stack-snapshot",
        json={"sessionId": session_id, "includeSourceImage": bad_value},
    )

    assert response.status_code == 422


def test_source_image_default_and_false_skip_source_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id, source_path = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(4, 3),
        width=4,
        height=3,
    )
    calls: list[str] = []

    async def _forbidden_resolver(
        *args: object,
        **kwargs: object,
    ) -> object:
        calls.append("resolver")
        raise AssertionError("source resolver must not run")

    def _forbidden_builder(
        *args: object,
        **kwargs: object,
    ) -> object:
        calls.append("builder")
        raise AssertionError("source builder must not run")

    opened: list[object] = []
    original_open = stack_module.Image.open

    def _tracking_open(*args: object, **kwargs: object) -> object:
        opened.append(args[0] if args else kwargs.get("fp"))
        return original_open(*args, **kwargs)

    monkeypatch.setattr(stack_module, "_resolve_source_image", _forbidden_resolver)
    monkeypatch.setattr(stack_module, "_build_source_image", _forbidden_builder)
    monkeypatch.setattr(stack_module.Image, "open", _tracking_open)

    snapshots: list[dict] = []
    for payload in (
        {"sessionId": session_id},
        {"sessionId": session_id, "includeSourceImage": False},
    ):
        response = client.post("/api/convert/stack-snapshot", json=payload)
        assert response.status_code == 200, response.text
        snapshot = response.json()["snapshot"]
        assert "sourceImage" not in snapshot
        assert set(snapshot) == _OLD_SNAPSHOT_KEYS
        snapshots.append(
            {
                key: value
                for key, value in snapshot.items()
                if key not in {"snapshotId", "capturedAt", "expiresAt"}
            }
        )

    assert snapshots[0] == snapshots[1]
    assert calls == []
    assert opened == []
    assert source_path.exists()


@pytest.mark.parametrize("include_preview", [True, False])
@pytest.mark.parametrize("include_pixel", [True, False])
@pytest.mark.parametrize("include_source", [True, False])
def test_source_image_flag_combinations_preserve_wire_shape(
    tmp_path: Path,
    include_preview: bool,
    include_pixel: bool,
    include_source: bool,
) -> None:
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(4, 3),
        width=4,
        height=3,
    )

    snapshot = _snapshot_with_source(
        session_id,
        include_source=include_source,
        include_preview=include_preview,
        include_pixel=include_pixel,
    )

    assert "previewImage" in snapshot
    assert "pixelMap" in snapshot
    if include_preview:
        assert snapshot["previewImage"]["mimeType"] == "image/png"
        assert snapshot["previewImage"]["widthPx"] == 4
        assert snapshot["previewImage"]["heightPx"] == 3
    else:
        assert snapshot["previewImage"] is None
    if include_pixel:
        assert snapshot["pixelMap"]["widthPx"] == 4
        assert snapshot["pixelMap"]["heightPx"] == 3
    else:
        assert snapshot["pixelMap"] is None
    if include_source:
        assert set(snapshot) == _OLD_SNAPSHOT_KEYS | {"sourceImage"}
        source_image = snapshot["sourceImage"]
        assert source_image["mimeType"] == "image/png"
        assert source_image["widthPx"] == 4
        assert source_image["heightPx"] == 3
        decoded = _png_rgba(base64.b64decode(source_image["pngBase64"]))
        assert decoded.shape == (3, 4, 4)
    else:
        assert "sourceImage" not in snapshot
        assert set(snapshot) == _OLD_SNAPSHOT_KEYS
    assert snapshot["dimensions"]["imageWidthPx"] == 4
    assert snapshot["dimensions"]["imageHeightPx"] == 3


def test_source_image_reconstructs_asymmetric_masked_rgba(
    tmp_path: Path,
) -> None:
    source = np.zeros((6, 8, 4), dtype=np.uint8)
    for y in range(6):
        for x in range(8):
            alpha = 255
            if (x + y) % 5 == 0:
                alpha = 128
            elif (x * 2 + y) % 7 == 0:
                alpha = 64
            source[y, x] = (
                (x * 31 + y * 7 + 5) % 256,
                (x * 11 + y * 43 + 9) % 256,
                (x * 53 + y * 19 + 3) % 256,
                alpha,
            )
    mask = np.array(
        [
            [True, False, True, True],
            [False, True, False, True],
            [True, True, True, False],
        ],
        dtype=bool,
    )
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=4,
        height=3,
        mask=mask,
    )

    snapshot = _snapshot_with_source(session_id)
    decoded = _decode_source_image(snapshot)
    expected = _expected_source_rgba(source, 4, 3, mask)

    assert decoded.dtype == np.uint8
    assert decoded.shape == (3, 4, 4)
    assert np.array_equal(decoded, expected)
    assert np.all(decoded[~mask] == 0)
    assert any(
        1 <= int(decoded[y, x, 3]) < 255
        for y, x in zip(*np.where(mask))
    )
    solid_rgb = decoded[mask]
    assert not np.all(solid_rgb[..., 3] == 255)

    source_png = base64.b64decode(snapshot["sourceImage"]["pngBase64"])
    ihdr = dict(_png_chunks(source_png))["IHDR"]
    width, height, bit_depth, color_type, compression, filter_method, interlace = (
        struct.unpack(">IIBBBBB", ihdr)
    )
    assert (width, height, bit_depth, color_type) == (4, 3, 8, 6)
    assert (compression, filter_method, interlace) == (0, 0, 0)

    pixel_map = base64.b64decode(snapshot["pixelMap"]["indexBufferBase64"])
    index_map = np.frombuffer(pixel_map, dtype="<u2").reshape(3, 4)
    assert np.array_equal(index_map == 65535, ~mask)
    assert snapshot["pixelMap"]["widthPx"] == 4
    assert snapshot["pixelMap"]["heightPx"] == 3
    assert snapshot["dimensions"]["solidPixelCount"] == int(mask.sum())


def test_source_image_separates_same_matched_color_from_source_pixels(
    tmp_path: Path,
) -> None:
    source = np.array(
        [
            [[11, 22, 33, 255], [44, 55, 66, 255], [77, 88, 99, 255]],
            [[111, 122, 133, 255], [144, 155, 166, 255], [177, 188, 199, 255]],
        ],
        dtype=np.uint8,
    )
    matched = np.zeros((2, 3, 3), dtype=np.uint8)
    matched[:, :] = (99, 88, 77)
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=3,
        height=2,
        matched_rgb=matched,
    )

    snapshot = _snapshot_with_source(session_id)
    decoded = _decode_source_image(snapshot)
    preview = _png_rgba(
        base64.b64decode(snapshot["previewImage"]["pngBase64"])
    )

    assert len(snapshot["entries"]) == 1
    assert snapshot["entries"][0]["matchedRgb"] == [99, 88, 77]
    assert np.array_equal(decoded, source)
    assert np.all(preview[..., :3] == np.array([99, 88, 77], dtype=np.uint8))
    assert not np.array_equal(decoded, preview)


def test_source_image_clears_hidden_rgb_outside_solid_mask(
    tmp_path: Path,
) -> None:
    source = np.array(
        [
            [[200, 10, 20, 255], [30, 210, 40, 255]],
            [[50, 60, 220, 255], [230, 240, 250, 255]],
        ],
        dtype=np.uint8,
    )
    mask = np.array([[True, False], [False, True]], dtype=bool)
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=2,
        height=2,
        mask=mask,
    )

    snapshot = _snapshot_with_source(session_id)
    decoded = _decode_source_image(snapshot)

    assert np.array_equal(decoded[mask], source[mask])
    assert np.all(decoded[~mask] == 0)
    assert decoded[0, 1].tolist() == [0, 0, 0, 0]
    assert decoded[1, 0].tolist() == [0, 0, 0, 0]


def test_source_image_reconstructs_from_artifact_cache(tmp_path: Path) -> None:
    source = _rgba_gradient(4, 3, start=17)
    mask = np.array(
        [
            [True, False, True, True],
            [False, True, False, True],
            [True, True, True, False],
        ],
        dtype=bool,
    )
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=4,
        height=3,
        mask=mask,
        artifact_cache=True,
    )

    snapshot = _snapshot_with_source(session_id)
    decoded = _decode_source_image(snapshot)
    expected = _expected_source_rgba(source, 4, 3, mask)

    assert snapshot["dimensions"]["imageWidthPx"] == 4
    assert snapshot["dimensions"]["imageHeightPx"] == 3
    assert np.array_equal(decoded, expected)


@pytest.mark.parametrize(
    ("alpha", "expected_present"),
    [(10, True), (9, False)],
)
def test_source_image_preserves_fractional_alpha_and_checks_printable_threshold(
    tmp_path: Path,
    alpha: int,
    expected_present: bool,
) -> None:
    source = np.array([[[200, 100, 50, alpha]]], dtype=np.uint8)
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=1,
        height=1,
    )

    snapshot = _snapshot_with_source(session_id)

    assert snapshot["dimensions"]["solidPixelCount"] == 1
    if expected_present:
        decoded = _decode_source_image(snapshot)
        assert decoded[0, 0].tolist() == [200, 100, 50, alpha]
    else:
        assert "sourceImage" not in snapshot
        assert snapshot["previewImage"] is not None


def test_source_image_aspect_rounding_matches_pipeline(tmp_path: Path) -> None:
    source = _rgba_gradient(5, 3, start=9)
    rounded_session, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=4,
        height=2,
        source_name="rounded-source.png",
    )
    rounded = _snapshot_with_source(rounded_session)
    assert "sourceImage" in rounded
    assert _decode_source_image(rounded).shape == (2, 4, 4)

    narrow_session, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=1,
        height=1,
        source_name="narrow-source.png",
    )
    narrow = _snapshot_with_source(narrow_session)
    assert "sourceImage" in narrow
    assert _decode_source_image(narrow).shape == (1, 1, 4)

    mismatched_session, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=4,
        height=3,
        source_name="mismatch-source.png",
    )
    mismatched = _snapshot_with_source(mismatched_session)
    assert "sourceImage" not in mismatched
    assert mismatched["dimensions"]["imageHeightPx"] == 3


@pytest.mark.parametrize(
    "cache_extra",
    [
        {"target_w": 5},
        {"target_h": 2},
        {"target_w": "invalid"},
        {"target_h": True},
    ],
)
def test_source_image_cache_dimension_mismatch_is_omitted(
    tmp_path: Path,
    cache_extra: dict,
) -> None:
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(4, 3),
        width=4,
        height=3,
        cache_extra=cache_extra,
    )

    snapshot = _snapshot_with_source(session_id)

    assert "sourceImage" not in snapshot
    assert snapshot["dimensions"]["imageWidthPx"] == 4
    assert snapshot["previewImage"] is not None
    assert snapshot["pixelMap"] is not None


@pytest.mark.parametrize("modeling_mode", ["pixel", "high-fidelity"])
def test_source_image_supports_pixel_and_high_fidelity_modes(
    tmp_path: Path,
    modeling_mode: str,
) -> None:
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(3, 2),
        width=3,
        height=2,
        modeling_mode=modeling_mode,
        source_name=f"mode-{modeling_mode}.png",
    )

    snapshot = _snapshot_with_source(session_id)

    assert "sourceImage" in snapshot
    assert _decode_source_image(snapshot).shape == (2, 3, 4)


def test_source_image_requires_registered_session_owned_path(
    tmp_path: Path,
) -> None:
    source = _rgba_gradient(3, 2)

    unregistered_session, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=3,
        height=2,
        register_source=False,
        source_name="unregistered.png",
    )
    unregistered = _snapshot_with_source(unregistered_session)
    assert "sourceImage" not in unregistered
    assert unregistered["previewImage"] is not None
    assert unregistered["pixelMap"] is not None

    other_owner_session, other_path = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=3,
        height=2,
        register_source=False,
        source_name="other-owner.png",
    )
    other_session = _test_store.create()
    _test_store.register_temp_file(other_session, str(other_path))
    other_owner = _snapshot_with_source(other_owner_session)
    assert "sourceImage" not in other_owner

    tampered_session, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=3,
        height=2,
        source_name="tampered.png",
    )
    _test_store.put(tampered_session, "image_path", str(other_path))
    tampered = _snapshot_with_source(tampered_session)
    assert "sourceImage" not in tampered

    missing_session, missing_path = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=3,
        height=2,
        source_name="missing.png",
    )
    missing_path.unlink()
    missing = _snapshot_with_source(missing_session)
    assert "sourceImage" not in missing
    assert missing["dimensions"]["imageWidthPx"] == 3

    relative_session, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=3,
        height=2,
        image_path_override="relative.png",
        registered_path_override="relative.png",
        source_name="relative-source.png",
    )
    relative = _snapshot_with_source(relative_session)
    assert "sourceImage" not in relative


def test_source_image_rejects_untrusted_session_provenance(
    tmp_path: Path,
) -> None:
    source = _rgba_gradient(2, 2)
    cases: list[tuple[dict | None, dict | None]] = [
        ({"modeling_mode": None}, None),
        ({"modeling_mode": "vector"}, None),
        ({"modeling_mode": "color-card"}, None),
        ({"modeling_mode": "high-fidelity"}, {"source_kind": "svg"}),
        ({"modeling_mode": "high-fidelity"}, {"color_card_source_palette": [{"hex": "#FFFFFF"}]}),
        ({"modeling_mode": "high-fidelity", "surface_overlay_enabled": True}, None),
        ({"modeling_mode": "high-fidelity", "surface_model_file_id": "model-1"}, None),
        ({"modeling_mode": "high-fidelity", "surface_source_image_path": "original.png"}, None),
        ({"modeling_mode": "high-fidelity", "source_kind": "native_bundle"}, None),
    ]
    for index, (session_extra, cache_extra) in enumerate(cases):
        modeling_mode = "high-fidelity"
        if session_extra and "modeling_mode" in session_extra:
            raw_mode = session_extra["modeling_mode"]
            modeling_mode = raw_mode  # type: ignore[assignment]
            cleaned = {
                key: value
                for key, value in session_extra.items()
                if key != "modeling_mode"
            }
            session_extra = cleaned or None
        session_id, _ = _seed_source_session(
            tmp_path,
            source_pixels=source,
            width=2,
            height=2,
            modeling_mode=modeling_mode,
            session_extra=session_extra,
            cache_extra=cache_extra,
            source_name=f"untrusted-{index}.png",
        )
        snapshot = _snapshot_with_source(session_id)
        assert "sourceImage" not in snapshot, (session_extra, cache_extra)
        assert snapshot["previewImage"] is not None

    svg_name_session, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=2,
        height=2,
        source_name="vector.SVG",
    )
    assert "sourceImage" not in _snapshot_with_source(svg_name_session)


def test_source_image_rejects_urls_and_non_regular_paths(
    tmp_path: Path,
) -> None:
    source = _rgba_gradient(2, 2)
    path_cases = (
        ("https://example.com/source.png", "url-source.png"),
        ("file:///C:/temp/source.png", "file-url-source.png"),
        ("//server/share/source.png", "unc-source.png"),
    )
    for override, name in path_cases:
        session_id, _ = _seed_source_session(
            tmp_path,
            source_pixels=source,
            width=2,
            height=2,
            image_path_override=override,
            source_name=name,
        )
        _test_store.register_temp_file(session_id, override)
        snapshot = _snapshot_with_source(session_id)
        assert "sourceImage" not in snapshot, override

    directory_session, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=2,
        height=2,
        source_name="directory-source.png",
    )
    directory = tmp_path / "source-dir.png"
    directory.mkdir(exist_ok=True)
    _test_store.put(directory_session, "image_path", str(directory))
    _test_store.register_temp_file(directory_session, str(directory))
    directory_snapshot = _snapshot_with_source(directory_session)
    assert "sourceImage" not in directory_snapshot


def test_source_image_rejects_symlink_source(tmp_path: Path) -> None:
    source = _rgba_gradient(2, 2)
    real_path = tmp_path / "real-source.png"
    _write_source_png(real_path, source)
    link_path = tmp_path / "link-source.png"
    try:
        os.symlink(real_path, link_path)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable")

    session_id, _ = _seed_source_session(
        tmp_path,
        width=2,
        height=2,
        source_path=link_path,
        source_name="link-source.png",
    )

    snapshot = _snapshot_with_source(session_id)

    assert "sourceImage" not in snapshot
    assert snapshot["previewImage"] is not None


def test_source_image_omits_corrupt_and_unsupported_inputs(
    tmp_path: Path,
) -> None:
    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"not an image payload")
    empty = tmp_path / "empty.png"
    empty.write_bytes(b"")
    animated = tmp_path / "animated.gif"
    frame_a = Image.new("RGB", (2, 2), (255, 0, 0))
    frame_b = Image.new("RGB", (2, 2), (0, 255, 0))
    frame_a.save(
        animated,
        format="GIF",
        save_all=True,
        append_images=[frame_b],
    )
    svg = tmp_path / "vector.svg"
    svg.write_text(
        "<svg xmlns='http://www.w3.org/2000/svg' width='2' height='2'></svg>",
        encoding="utf-8",
    )
    svg_as_png = tmp_path / "svg-as.png"
    svg_as_png.write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'></svg>",
        encoding="utf-8",
    )
    cases = (
        ("corrupt.png", corrupt),
        ("empty.png", empty),
        ("animated.gif", animated),
        ("vector.svg", svg),
        ("svg-as.png", svg_as_png),
    )
    for name, path in cases:
        session_id, _ = _seed_source_session(
            tmp_path,
            width=2,
            height=2,
            source_path=path,
            source_name=name,
        )
        response = _post_snapshot(session_id, include_source=True)
        assert response.status_code == 200, (name, response.text)
        snapshot = response.json()["snapshot"]
        assert "sourceImage" not in snapshot, name
        assert snapshot["dimensions"]["imageWidthPx"] == 2
        assert snapshot["previewImage"] is not None
        assert snapshot["pixelMap"] is not None
        assert name not in response.text
        assert session_id not in response.text
        assert str(path) not in response.text
        assert "Traceback" not in response.text


def _png_header_only(width: int, height: int) -> bytes:
    def _chunk(kind: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", crc)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        bytes([137, 80, 78, 71, 13, 10, 26, 10])
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IEND", b"")
    )


def test_source_image_omits_oversized_source_and_output_pixels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert stack_module._SOURCE_IMAGE_MAX_PIXELS == 16_777_216
    assert stack_module.STACK_SNAPSHOT_BINARY_BUDGET_BYTES == 67_108_864

    huge = tmp_path / "huge-header.png"
    huge.write_bytes(_png_header_only(5000, 5000))
    huge_session, _ = _seed_source_session(
        tmp_path,
        width=2,
        height=2,
        source_path=huge,
        source_name="huge-header.png",
    )
    huge_snapshot = _snapshot_with_source(huge_session)
    assert "sourceImage" not in huge_snapshot
    assert huge_snapshot["previewImage"] is not None

    monkeypatch.setattr(stack_module, "_SOURCE_IMAGE_MAX_PIXELS", 4)
    accepted_source_session, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(4, 1),
        width=1,
        height=1,
        source_name="pixel-limit-accepted.png",
    )
    assert "sourceImage" in _snapshot_with_source(accepted_source_session)

    monkeypatch.setattr(stack_module, "_SOURCE_IMAGE_MAX_PIXELS", 3)
    rejected_source_session, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(4, 1),
        width=1,
        height=1,
        source_name="pixel-limit-rejected.png",
    )
    assert "sourceImage" not in _snapshot_with_source(rejected_source_session)

    monkeypatch.setattr(stack_module, "_SOURCE_IMAGE_MAX_PIXELS", 4)
    accepted_output_session, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(1, 1),
        width=2,
        height=2,
        source_name="output-limit-accepted.png",
    )
    assert "sourceImage" in _snapshot_with_source(accepted_output_session)

    monkeypatch.setattr(stack_module, "_SOURCE_IMAGE_MAX_PIXELS", 3)
    rejected_output_session, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(1, 1),
        width=2,
        height=2,
        source_name="output-limit-rejected.png",
    )
    assert "sourceImage" not in _snapshot_with_source(rejected_output_session)


def test_source_image_input_byte_cap_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id, source_path = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(2, 2),
        width=2,
        height=2,
        source_name="byte-cap.png",
    )
    exact_bytes = source_path.stat().st_size

    monkeypatch.setattr(
        stack_module,
        "_SOURCE_IMAGE_MAX_INPUT_BYTES",
        exact_bytes,
    )
    accepted = _snapshot_with_source(session_id)
    assert "sourceImage" in accepted

    monkeypatch.setattr(
        stack_module,
        "_SOURCE_IMAGE_MAX_INPUT_BYTES",
        exact_bytes - 1,
    )
    rejected = _snapshot_with_source(session_id)
    assert "sourceImage" not in rejected
    assert rejected["previewImage"] is not None


@pytest.mark.parametrize("changed_call", [3, 4, 5])
def test_source_image_omits_when_file_identity_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    changed_call: int,
) -> None:
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(3, 2),
        width=3,
        height=2,
        source_name=f"identity-{changed_call}.png",
    )
    original_identity = stack_module._regular_file_identity
    calls = {"count": 0}

    def _drifting_identity(st: os.stat_result):
        result = original_identity(st)
        calls["count"] += 1
        if calls["count"] == changed_call and result is not None:
            return (result[0], result[1], result[2], result[3] + 1)
        return result

    monkeypatch.setattr(
        stack_module,
        "_regular_file_identity",
        _drifting_identity,
    )

    snapshot = _snapshot_with_source(session_id)

    assert "sourceImage" not in snapshot
    assert snapshot["previewImage"] is not None
    assert snapshot["pixelMap"] is not None


def test_source_image_png_has_no_metadata_and_matches_ihdr(
    tmp_path: Path,
) -> None:
    secret_text = "private-metadata-marker-98765"
    source = _rgba_gradient(3, 2, start=4)
    session_id, source_path = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=3,
        height=2,
        metadata_text=secret_text,
        source_name="meta-source.png",
    )

    response = _post_snapshot(session_id, include_source=True)
    assert response.status_code == 200, response.text
    snapshot = response.json()["snapshot"]
    assert "sourceImage" in snapshot
    assert snapshot["sourceImage"]["mimeType"] == "image/png"
    png_bytes = base64.b64decode(snapshot["sourceImage"]["pngBase64"])
    chunks = _png_chunks(png_bytes)
    kinds = [kind for kind, _ in chunks]
    assert set(kinds) <= {"IHDR", "IDAT", "IEND"}
    assert "IDAT" in kinds
    ihdr = dict(chunks)["IHDR"]
    width, height, bit_depth, color_type, compression, filter_method, interlace = (
        struct.unpack(">IIBBBBB", ihdr)
    )
    assert (width, height) == (3, 2)
    assert (bit_depth, color_type) == (8, 6)
    assert (compression, filter_method, interlace) == (0, 0, 0)
    with Image.open(io.BytesIO(png_bytes)) as decoded:
        assert decoded.info == {}
        assert len(decoded.getexif()) == 0
    for forbidden in (
        secret_text,
        "tEXt",
        "iTXt",
        "zTXt",
        "eXIf",
        "iCCP",
        "pHYs",
    ):
        assert forbidden.encode("utf-8") not in png_bytes
    assert source_path.name not in response.text
    assert session_id not in response.text
    assert snapshot["sourceImage"]["widthPx"] == 3
    assert snapshot["sourceImage"]["heightPx"] == 2
    assert snapshot["sourceImage"]["widthPx"] == snapshot["dimensions"]["imageWidthPx"]
    assert snapshot["sourceImage"]["heightPx"] == snapshot["dimensions"]["imageHeightPx"]


def _raw_payload_lengths(snapshot: dict) -> tuple[int, int, int]:
    preview = snapshot.get("previewImage")
    pixel_map = snapshot.get("pixelMap")
    source_image = snapshot.get("sourceImage")
    preview_length = (
        len(base64.b64decode(preview["pngBase64"])) if preview else 0
    )
    index_length = (
        len(base64.b64decode(pixel_map["indexBufferBase64"]))
        if pixel_map
        else 0
    )
    source_length = (
        len(base64.b64decode(source_image["pngBase64"]))
        if source_image
        else 0
    )
    return preview_length, index_length, source_length


def test_source_image_budget_exact_and_one_byte_over(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(4, 3),
        width=4,
        height=3,
    )
    baseline = _snapshot_with_source(session_id)
    assert "sourceImage" in baseline
    preview_length, index_length, source_length = _raw_payload_lengths(baseline)
    total = preview_length + index_length + source_length

    monkeypatch.setattr(
        stack_module,
        "STACK_SNAPSHOT_BINARY_BUDGET_BYTES",
        total,
    )
    exact = _snapshot_with_source(session_id)
    assert "sourceImage" in exact
    assert (
        len(base64.b64decode(exact["sourceImage"]["pngBase64"]))
        == source_length
    )

    monkeypatch.setattr(
        stack_module,
        "STACK_SNAPSHOT_BINARY_BUDGET_BYTES",
        total - 1,
    )
    over = _snapshot_with_source(session_id)
    assert "sourceImage" not in over
    assert over["previewImage"] is not None
    assert over["pixelMap"] is not None

    monkeypatch.setattr(
        stack_module,
        "STACK_SNAPSHOT_BINARY_BUDGET_BYTES",
        source_length,
    )
    source_only_exact = _snapshot_with_source(
        session_id,
        include_preview=False,
        include_pixel=False,
    )
    assert "sourceImage" in source_only_exact
    assert source_only_exact["previewImage"] is None
    assert source_only_exact["pixelMap"] is None

    monkeypatch.setattr(
        stack_module,
        "STACK_SNAPSHOT_BINARY_BUDGET_BYTES",
        source_length - 1,
    )
    source_only_over = _snapshot_with_source(
        session_id,
        include_preview=False,
        include_pixel=False,
    )
    assert "sourceImage" not in source_only_over
    assert source_only_over["previewImage"] is None
    assert source_only_over["pixelMap"] is None


def test_source_image_skips_io_when_remaining_budget_exhausted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(3, 2),
        width=3,
        height=2,
    )
    baseline = _snapshot_with_source(session_id, include_source=False)
    preview_length, index_length, _ = _raw_payload_lengths(baseline)
    calls: list[str] = []

    def _forbidden_builder(*args: object, **kwargs: object) -> object:
        calls.append("builder")
        raise AssertionError("source builder must not run")

    opened: list[object] = []
    original_open = stack_module.Image.open

    def _tracking_open(*args: object, **kwargs: object) -> object:
        opened.append(args[0] if args else kwargs.get("fp"))
        return original_open(*args, **kwargs)

    monkeypatch.setattr(stack_module, "_build_source_image", _forbidden_builder)
    monkeypatch.setattr(stack_module.Image, "open", _tracking_open)

    for budget in (
        preview_length + index_length,
        preview_length + index_length - 1,
    ):
        monkeypatch.setattr(
            stack_module,
            "STACK_SNAPSHOT_BINARY_BUDGET_BYTES",
            budget,
        )
        snapshot = _snapshot_with_source(
            session_id,
            include_preview=True,
            include_pixel=True,
        )
        assert "sourceImage" not in snapshot
        assert snapshot["previewImage"] is not None
        assert snapshot["pixelMap"] is not None
    assert calls == []
    assert opened == []


def test_source_image_busy_omits_without_source_io(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(2, 2),
        width=2,
        height=2,
    )
    calls: list[str] = []

    def _forbidden_builder(*args: object, **kwargs: object) -> object:
        calls.append("builder")
        raise AssertionError("busy slot must omit source work")

    monkeypatch.setattr(stack_module, "_build_source_image", _forbidden_builder)
    acquired = stack_module._SOURCE_IMAGE_BUSY_LOCK.acquire(blocking=False)
    assert acquired
    try:
        snapshot = _snapshot_with_source(session_id)
    finally:
        stack_module._SOURCE_IMAGE_BUSY_LOCK.release()
    assert "sourceImage" not in snapshot
    assert snapshot["previewImage"] is not None
    assert calls == []


def test_source_image_stale_revision_mismatch_skips_source_io(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(2, 2),
        width=2,
        height=2,
        revision=11,
    )
    calls: list[str] = []

    def _forbidden_builder(*args: object, **kwargs: object) -> object:
        calls.append("builder")
        raise AssertionError("stale request must not read source")

    monkeypatch.setattr(stack_module, "_build_source_image", _forbidden_builder)

    response = _post_snapshot(
        session_id,
        include_source=True,
        expected_revision=10,
    )

    assert response.status_code == 409
    assert _detail_code(response) == "stack-snapshot-stale"
    assert calls == []
    assert session_id not in response.text


def test_source_image_stale_when_session_changes_during_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(2, 2),
        width=2,
        height=2,
        revision=5,
    )
    original_builder = stack_module._build_source_image

    def _mutating_builder(job, mask_solid, store):
        result = original_builder(job, mask_solid, store)
        _test_store.put(session_id, "editor_content_revision", 6)
        return result

    monkeypatch.setattr(stack_module, "_build_source_image", _mutating_builder)

    response = _post_snapshot(session_id, include_source=True)

    assert response.status_code == 409
    assert _detail_code(response) == "stack-snapshot-stale"
    assert "pngBase64" not in response.text
    assert session_id not in response.text
    assert stack_module._SNAPSHOTS == {}


@pytest.mark.parametrize("lifecycle_action", ["close", "expired"])
def test_source_image_expired_or_cancelled_session_during_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lifecycle_action: str,
) -> None:
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(2, 2),
        width=2,
        height=2,
    )
    original_builder = stack_module._build_source_image

    def _lifecycle_builder(job, mask_solid, store):
        result = original_builder(job, mask_solid, store)
        if lifecycle_action == "close":
            _test_store.close(session_id)
        else:
            _test_store._timestamps[session_id] = 0.0
            _test_store.cleanup_expired()
        return result

    monkeypatch.setattr(stack_module, "_build_source_image", _lifecycle_builder)

    response = _post_snapshot(session_id, include_source=True)

    assert response.status_code == 409
    assert _detail_code(response) == "preview_session_expired"
    assert "pngBase64" not in response.text
    assert session_id not in response.text
    assert stack_module._SNAPSHOTS == {}


def test_source_image_request_cancellation_propagates_and_releases_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.schemas.stack_result import StackSnapshotRequest

    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(2, 2),
        width=2,
        height=2,
    )
    started = threading.Event()
    release = threading.Event()
    original_builder = stack_module._build_source_image

    def _blocking_builder(job, mask_solid, store):
        started.set()
        release.wait(timeout=15)
        return original_builder(job, mask_solid, store)

    monkeypatch.setattr(stack_module, "_build_source_image", _blocking_builder)

    async def _scenario() -> None:
        body = StackSnapshotRequest(sessionId=session_id, includeSourceImage=True)
        task = asyncio.create_task(stack_module.stack_snapshot(body, _test_store))
        started_ok = await asyncio.to_thread(started.wait, 15)
        assert started_ok
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        for _ in range(500):
            if not stack_module._SOURCE_IMAGE_BUSY_LOCK.locked():
                break
            await asyncio.sleep(0.01)
        assert not stack_module._SOURCE_IMAGE_BUSY_LOCK.locked()

    try:
        asyncio.run(_scenario())
    finally:
        release.set()
        for _ in range(500):
            if not stack_module._SOURCE_IMAGE_BUSY_LOCK.locked():
                break
            time.sleep(0.01)


def test_source_image_is_not_persisted_and_followup_without_flag_omits(
    tmp_path: Path,
) -> None:
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=_rgba_gradient(3, 2),
        width=3,
        height=2,
    )

    first = _snapshot_with_source(session_id, include_source=True)

    assert "sourceImage" in first
    source_payload = first["sourceImage"]["pngBase64"]
    session_data = _test_store.get(session_id)
    assert session_data is not None
    assert "sourceImage" not in session_data
    assert "source_image" not in session_data
    assert "pngBase64" not in session_data
    cache = session_data["preview_cache"]
    assert "sourceImage" not in cache
    assert "source_image" not in cache
    assert "pngBase64" not in repr(cache.keys())
    assert source_payload[:40] not in repr(session_data.keys())
    record = next(iter(stack_module._SNAPSHOTS.values()))
    assert "source_image" not in record.__dataclass_fields__
    assert "sourceImage" not in record.__dataclass_fields__
    assert source_payload[:40] not in repr(record)

    second = _snapshot_with_source(session_id, include_source=False)

    assert "sourceImage" not in second
    assert set(second) == _OLD_SNAPSHOT_KEYS
    volatile = {"snapshotId", "capturedAt", "expiresAt", "sourceImage"}
    first_base = {
        key: value for key, value in first.items() if key not in volatile
    }
    second_base = {
        key: value for key, value in second.items() if key not in volatile
    }
    assert first_base == second_base


def test_source_image_omission_logs_only_reason_and_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corrupt_path = tmp_path / "private-filename.png"
    corrupt_path.write_bytes(b"not an image secret-body")
    session_id, _ = _seed_source_session(
        tmp_path,
        width=2,
        height=2,
        source_path=corrupt_path,
        source_name="private-filename.png",
    )
    debug_calls: list[tuple[str, dict]] = []

    class _CaptureLog:
        def debug(self, message: str, **kwargs: object) -> None:
            debug_calls.append((message, kwargs))

    monkeypatch.setattr(stack_module, "log", _CaptureLog())

    response = _post_snapshot(session_id, include_source=True)

    assert response.status_code == 200
    assert "sourceImage" not in response.json()["snapshot"]
    calls = [
        (message, kwargs)
        for message, kwargs in debug_calls
        if kwargs.get("extra", {}).get("event")
        == "stack_snapshot_source_image_omitted"
    ]
    assert calls
    message, kwargs = calls[-1]
    extra = kwargs["extra"]
    assert extra["reason"] == "source_decode_failed"
    assert extra["width_px"] == 2
    assert extra["height_px"] == 2
    rendered = message + repr(kwargs)
    assert session_id not in rendered
    assert "private-filename.png" not in rendered
    assert str(corrupt_path) not in rendered
    assert "secret-body" not in rendered
    assert "Traceback" not in rendered
    assert "UnidentifiedImageError" not in rendered


def test_source_image_does_not_weaken_unavailable_or_base_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def _forbidden_resolver(
        *args: object,
        **kwargs: object,
    ) -> object:
        calls.append("resolver")
        raise AssertionError("base failure must not enter source work")

    monkeypatch.setattr(stack_module, "_resolve_source_image", _forbidden_resolver)

    missing_response = _post_snapshot("missing-session", include_source=True)
    assert missing_response.status_code == 200
    assert missing_response.json() == {
        "available": False,
        "reason": "no-active-session",
        "snapshot": None,
    }

    empty_session = _test_store.create()
    empty_response = _post_snapshot(empty_session, include_source=True)
    assert empty_response.status_code == 200
    assert empty_response.json() == {
        "available": False,
        "reason": "no-committed-preview",
        "snapshot": None,
    }

    capacity_session = _test_store.create()
    rgb = np.zeros((2, 2, 3), dtype=np.uint8)
    mask = np.ones((2, 2), dtype=bool)
    matrix = np.zeros((2, 2, 33), dtype=np.int32)
    _test_store.put(
        capacity_session,
        "preview_cache",
        {
            "matched_rgb": rgb,
            "mask_solid": mask,
            "material_matrix": matrix,
            "slot_names": ["White"],
            "lut_metadata": None,
            "target_w": 2,
            "target_h": 2,
        },
    )
    _test_store.put(capacity_session, "modeling_mode", "high-fidelity")
    _test_store.put(capacity_session, "image_path", str(tmp_path / "capacity.png"))
    _test_store.put(capacity_session, "editor_content_revision", 1)
    capacity_response = _post_snapshot(capacity_session, include_source=True)
    assert capacity_response.status_code == 422
    assert _detail_code(capacity_response) == "stack-result-capacity-exceeded"
    assert calls == []


def test_source_image_rejects_symlink_and_reparse_modes() -> None:
    import stat as stat_module
    from types import SimpleNamespace

    symlink_stat = SimpleNamespace(
        st_mode=stat_module.S_IFLNK | 0o777,
        st_dev=1,
        st_ino=2,
        st_size=3,
        st_mtime_ns=4,
        st_file_attributes=0,
    )
    assert stack_module._regular_file_identity(symlink_stat) is None
    reparse_flag = getattr(stat_module, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if reparse_flag:
        reparse_stat = SimpleNamespace(
            st_mode=stat_module.S_IFREG | 0o666,
            st_dev=1,
            st_ino=2,
            st_size=3,
            st_mtime_ns=4,
            st_file_attributes=reparse_flag,
        )
        assert stack_module._regular_file_identity(reparse_stat) is None


def test_source_image_applies_mask_without_pixel_map_or_preview(
    tmp_path: Path,
) -> None:
    source = np.array(
        [
            [[10, 20, 30, 255], [40, 50, 60, 255], [70, 80, 90, 255]],
            [[110, 120, 130, 255], [140, 150, 160, 255], [170, 180, 190, 255]],
        ],
        dtype=np.uint8,
    )
    mask = np.array([[True, False, True], [False, True, False]], dtype=bool)
    session_id, _ = _seed_source_session(
        tmp_path,
        source_pixels=source,
        width=3,
        height=2,
        mask=mask,
        source_name="mask-without-pixel-map.png",
    )

    snapshot = _snapshot_with_source(
        session_id,
        include_preview=False,
        include_pixel=False,
    )

    assert snapshot["previewImage"] is None
    assert snapshot["pixelMap"] is None
    decoded = _decode_source_image(snapshot)
    assert np.array_equal(decoded, _expected_source_rgba(source, 3, 2, mask))
    assert np.all(decoded[~mask] == 0)


def test_source_image_selector_rejects_out_of_range_geometry(
    tmp_path: Path,
) -> None:
    session_data = {
        "image_path": str(tmp_path / "geometry.png"),
        "modeling_mode": "high-fidelity",
    }
    cache_meta = {"target_w": 16385, "target_h": 1}

    path, reason = stack_module._select_source_image_path(
        session_data,
        cache_meta,
        width_px=16385,
        height_px=1,
    )

    assert path is None
    assert reason == "geometry_out_of_range"
