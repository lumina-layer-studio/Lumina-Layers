"""Focused API tests for the Workshop 1.3.0 stack snapshot and swatch export."""

from __future__ import annotations

import base64
import json
import os
import pickle
import tempfile
import zipfile
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from api.app import app
from api.dependencies import get_file_registry, get_session_store, get_worker_pool
from api.file_registry import FileRegistry
from api.preview_cache_artifacts import ARTIFACT_SCHEMA
from api.routers.converter import swatch_card as swatch_module
from api.session_store import SessionStore
from config import LUTMetadata, TEMP_DIR, PaletteEntry, ModelingMode as CoreModelingMode

_test_store: SessionStore = SessionStore(ttl=1800)
_test_registry: FileRegistry = FileRegistry()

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
    "swatch-card-capacity-exceeded",
    "swatch-card-entry-unknown",
    "swatch-card-busy",
    "swatch-card-export-failed",
    "swatch-card-download-expired",
}


class _FakeWorkerPool:
    """Deterministic substitute for the process-pool model generator."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.saved_arrays: dict[str, np.ndarray] | None = None
        self.recipe_masks: dict[str, np.ndarray] | None = None
        self.recipe_masks_path: str | None = None

    async def submit(self, fn, image_path, lut_path, params):  # noqa: ANN001
        self.saved_arrays = {
            "matched_rgb": np.load(params["matched_rgb_path"], allow_pickle=False),
            "mask_solid": np.load(params["mask_solid_path"], allow_pickle=False),
            "material_matrix": np.load(
                params["material_matrix_path"], allow_pickle=False
            ),
        }
        masks_path = params.get("recipe_override_masks_path")
        if masks_path:
            self.recipe_masks_path = str(masks_path)
            with open(masks_path, "rb") as handle:
                self.recipe_masks = pickle.load(handle)
        self.calls.append(
            {
                "fn": fn,
                "image_path": image_path,
                "lut_path": lut_path,
                "params": dict(params),
            }
        )
        fd, path = tempfile.mkstemp(suffix=".3mf", dir=TEMP_DIR)
        os.close(fd)
        Path(path).write_bytes(b"fake-3mf")
        return {"threemf_path": path, "glb_path": None, "status_msg": "ok"}


class _DirectWorkerPool:
    """Execute the real worker synchronously for one integration test."""

    async def submit(self, fn, image_path, lut_path, params):  # noqa: ANN001
        return fn(image_path, lut_path, params)


_fake_pool = _FakeWorkerPool()


def setup_module(module) -> None:  # noqa: ANN001
    app.dependency_overrides[get_session_store] = lambda: _test_store
    app.dependency_overrides[get_file_registry] = lambda: _test_registry
    app.dependency_overrides[get_worker_pool] = lambda: _fake_pool


def teardown_module(module) -> None:  # noqa: ANN001
    app.dependency_overrides.pop(get_session_store, None)
    app.dependency_overrides.pop(get_file_registry, None)
    app.dependency_overrides.pop(get_worker_pool, None)


setup_module(None)
client = TestClient(app)


def setup_function() -> None:
    global _test_store, _test_registry
    _test_store = SessionStore(ttl=1800)
    _test_registry = FileRegistry()
    app.dependency_overrides[get_session_store] = lambda: _test_store
    app.dependency_overrides[get_file_registry] = lambda: _test_registry
    swatch_module.reset_swatch_card_state_for_tests()
    _fake_pool.calls.clear()
    _fake_pool.saved_arrays = None
    _fake_pool.recipe_masks = None
    _fake_pool.recipe_masks_path = None


@pytest.fixture(autouse=True)
def _silence_wipe_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        swatch_module, "read_wipe_tower_placement_warnings", lambda _path: []
    )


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


def _layout() -> dict:
    return {
        "columns": 2,
        "swatchWidthMm": 8.0,
        "swatchHeightMm": 8.0,
        "gapMm": 1.0,
        "marginMm": 2.0,
        "includeOrientationNotch": True,
    }


def _layout_with(**overrides: object) -> dict:
    layout = _layout()
    layout.update(overrides)
    return layout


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


def _card_body(
    session_id: str,
    snapshot: dict,
    entry_ids: list[str],
    **overrides: object,
) -> dict:
    body: dict = {
        "sessionId": session_id,
        "snapshotId": snapshot["snapshotId"],
        "mode": "card",
        "entryIds": entry_ids,
        "layout": _layout(),
    }
    body.update(overrides)
    return body


def _temp_entries() -> set[str]:
    return set(os.listdir(TEMP_DIR))


def _detail_code(response) -> str | None:  # noqa: ANN001
    detail = response.json().get("detail")
    if isinstance(detail, dict):
        return detail.get("code")
    return None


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

    index_buffer = base64.b64decode(snapshot["pixelMap"]["indexBufferBase64"])
    index_map = np.frombuffer(index_buffer, dtype="<u2").reshape(16, 16)
    assert index_map.dtype == np.uint16
    assert int(index_map.min()) == 0
    assert int(index_map.max()) == 3
    assert snapshot["pixelMap"]["transparentSentinel"] == 65535

    preview_png = base64.b64decode(snapshot["previewImage"]["pngBase64"])
    assert preview_png.startswith(b"\x89PNG\r\n\x1a\n")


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


def test_single_card_export_uses_authoritative_reuse(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]

    response = client.post(
        "/api/convert/swatch-card",
        json={
            "sessionId": session_id,
            "snapshotId": snapshot["snapshotId"],
            "mode": "card",
            "cardIndex": 1,
            "totalCards": 1,
            "cardTitle": "Test card",
            "entryIds": entry_ids,
            "layout": _layout(),
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["kind"] == "card"
    artifact = body["artifact"]
    assert artifact["fileName"] == "swatch-card-CARD-01.3mf"
    assert artifact["mimeType"] == "model/3mf"
    assert artifact["entryCount"] == 4
    assert artifact["downloadToken"].startswith("dl_")
    assert artifact["expiresAt"]

    resolved = _test_registry.resolve(artifact["fileId"])
    assert resolved is not None
    assert os.path.exists(resolved[0])

    assert len(_fake_pool.calls) == 1
    params = _fake_pool.calls[0]["params"]
    assert params["reuse_preview_analysis"] == "required"
    assert params["final_material_matrix_is_authoritative"] is True
    assert params["modeling_mode"] == CoreModelingMode.PIXEL
    assert params["color_layers"] == snapshot["maxLayerCount"]

    arrays = _fake_pool.saved_arrays
    assert arrays is not None
    saved_matrix = arrays["material_matrix"]
    saved_rgb = arrays["matched_rgb"]
    assert saved_matrix.shape[2] == snapshot["maxLayerCount"]
    assert saved_rgb.shape[:2] == arrays["mask_solid"].shape

    recipes = {
        tuple(int(value) for value in row)
        for row in saved_matrix.reshape(-1, saved_matrix.shape[2])
    }
    for entry in snapshot["entries"]:
        assert tuple(entry["layerStackTopToBottom"]) in recipes

    rgb_values = {
        tuple(int(value) for value in row)
        for row in saved_rgb.reshape(-1, 3)
    }
    for entry in snapshot["entries"]:
        assert tuple(entry["matchedRgb"]) in rgb_values

    notch_pixels = int(np.count_nonzero(~arrays["mask_solid"]))
    assert notch_pixels > 0
    assert int(np.all(saved_matrix == -1, axis=2).sum()) == notch_pixels


def test_card_export_rejects_unknown_entry_id(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]

    response = client.post(
        "/api/convert/swatch-card",
        json={
            "sessionId": session_id,
            "snapshotId": snapshot["snapshotId"],
            "mode": "card",
            "entryIds": ["e_" + "0" * 16],
            "layout": _layout(),
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "swatch-card-entry-unknown"


def test_card_export_rejects_stale_snapshot_after_edit(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path, revision=7)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]
    _test_store.put(session_id, "editor_content_revision", 8)

    response = client.post(
        "/api/convert/swatch-card",
        json={
            "sessionId": session_id,
            "snapshotId": snapshot["snapshotId"],
            "mode": "card",
            "entryIds": entry_ids,
            "layout": _layout(),
        },
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "stack-snapshot-stale"


def test_bundle_packages_multiple_cards_and_survives_session_close(
    tmp_path: Path,
) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entries = snapshot["entries"]
    first_ids = [entry["entryId"] for entry in entries[:2]]
    second_ids = [entry["entryId"] for entry in entries[2:]]

    def _generate(card_index: int, ids: list[str]) -> dict:
        response = client.post(
            "/api/convert/swatch-card",
            json={
                "sessionId": session_id,
                "snapshotId": snapshot["snapshotId"],
                "mode": "card",
                "cardIndex": card_index,
                "totalCards": 2,
                "entryIds": ids,
                "layout": _layout(),
            },
        )
        assert response.status_code == 200, response.text
        return response.json()["artifact"]

    first = _generate(1, first_ids)
    second = _generate(2, second_ids)

    response = client.post(
        "/api/convert/swatch-card",
        json={
            "sessionId": session_id,
            "snapshotId": snapshot["snapshotId"],
            "mode": "bundle",
            "cardDownloadTokens": [first["downloadToken"], second["downloadToken"]],
        },
    )

    assert response.status_code == 200, response.text
    artifact = response.json()["artifact"]
    assert artifact["mimeType"] == "application/zip"
    assert artifact["fileName"].endswith(".zip")
    resolved = _test_registry.resolve(artifact["fileId"])
    assert resolved is not None
    with zipfile.ZipFile(resolved[0]) as archive:
        names = sorted(archive.namelist())
    assert names == [
        "swatch-card-CARD-01.3mf",
        "swatch-card-CARD-02.3mf",
    ]

    # Close the source converter session, then confirm the bundle is still
    # downloadable until its TTL expires.
    _test_store.close(session_id, registry=_test_registry)
    assert _test_store.get(session_id) is None
    assert _test_registry.resolve(artifact["fileId"]) is not None
    assert _test_registry.resolve(first["fileId"]) is not None


def test_bundle_rejects_expired_download_token(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]

    response = client.post(
        "/api/convert/swatch-card",
        json={
            "sessionId": session_id,
            "snapshotId": snapshot["snapshotId"],
            "mode": "bundle",
            "cardDownloadTokens": [
                "dl_" + "a" * 24,
                "dl_" + "b" * 24,
            ],
        },
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "swatch-card-download-expired"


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


def test_card_export_forwards_virtual_overrides_and_false_masks(
    tmp_path: Path,
) -> None:
    session_id = _seed_virtual_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]

    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(session_id, snapshot, entry_ids),
    )

    assert response.status_code == 200, response.text
    params = _fake_pool.calls[0]["params"]
    overrides = params["recipe_overrides"]
    assert isinstance(overrides, list) and overrides
    assert overrides[0]["region_id"] == "region-glow"
    assert overrides[0]["virtual_materials"] == [
        {"name": "Glow", "hex": "#00FF00"}
    ]

    masks = _fake_pool.recipe_masks
    assert isinstance(masks, dict)
    assert set(masks) == {"region-glow"}
    arrays = _fake_pool.saved_arrays
    assert arrays is not None
    mask = masks["region-glow"]
    assert mask.dtype == np.bool_
    assert mask.shape == arrays["mask_solid"].shape
    assert not mask.any()

    # The authoritative raster still carries the virtual channel verbatim.
    assert (arrays["material_matrix"] == 4).any()

    # The synthesized masks pickle is removed once the export finishes.
    assert _fake_pool.recipe_masks_path is not None
    assert not os.path.exists(_fake_pool.recipe_masks_path)


def test_card_export_forwards_non_default_device_target(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]

    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(
            session_id,
            snapshot,
            entry_ids,
            printerId="bambu-lab-x2d",
            slicer="OrcaSlicer",
            nozzleSize="0.6",
        ),
    )

    assert response.status_code == 200, response.text
    params = _fake_pool.calls[0]["params"]
    assert params["printer_id"] == "bambu-lab-x2d"
    assert params["slicer"] == "OrcaSlicer"
    assert params["nozzle_size"] == "0.6"


def test_card_export_forwards_registry_device_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every optional registry/template field reaches ``build_swatch_card``.

    Registry/profile validation has its own unit coverage; bypass it here so
    this test isolates the transport contract from the request schema to the
    worker params for non-null registry values.
    """
    monkeypatch.setattr(
        swatch_module, "validate_export_device_selection", lambda **_kwargs: None
    )
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]

    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(
            session_id,
            snapshot,
            entry_ids,
            printerId="bambu-lab-x2d",
            slicer="OrcaSlicer",
            nozzleSize="0.6",
            deviceProfileId="OrcaSlicer:bbl:bambu-lab-x2d:0.6",
            buildPlateId="Textured PEI Plate",
            custom3mfTemplateId="tpl-fixture-001",
            enableWipeTowerAutoPlacement=False,
        ),
    )

    assert response.status_code == 200, response.text
    params = _fake_pool.calls[0]["params"]
    assert params["device_profile_id"] == "OrcaSlicer:bbl:bambu-lab-x2d:0.6"
    assert params["build_plate_id"] == "Textured PEI Plate"
    assert params["custom_3mf_template_id"] == "tpl-fixture-001"
    assert params["enable_wipe_tower_auto_placement"] is False


def test_card_export_accepts_cleared_device_without_dangling_plate(
    tmp_path: Path,
) -> None:
    """A cleared device profile with a null plate must export, not 422.

    Switching to OrcaSlicer clears ``deviceProfileId`` but the settings store
    keeps the previous ``buildPlateId``; the host normalizes that dangling plate
    to ``null``. ``validate_export_device_selection`` raises 422 for a plate
    without a profile, so this pins the null/null combination to a real 3MF.
    切到 OrcaSlicer 后设备配置被清空、板型归一为 null，必须 200 产出 3MF。
    """
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]

    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(
            session_id,
            snapshot,
            entry_ids,
            cardIndex=1,
            totalCards=1,
            cardTitle="Card 1",
            printerId="bambu-lab-x2d",
            slicer="OrcaSlicer",
            nozzleSize="0.6",
            deviceProfileId=None,
            buildPlateId=None,
        ),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["kind"] == "card"
    artifact = body["artifact"]
    assert artifact["fileName"] == "swatch-card-CARD-01.3mf"
    assert artifact["mimeType"] == "model/3mf"
    assert artifact["entryCount"] == 4

    params = _fake_pool.calls[0]["params"]
    assert params["device_profile_id"] is None
    assert params["build_plate_id"] is None


def test_card_export_falls_back_to_default_device_target(tmp_path: Path) -> None:
    from config import DEFAULT_PRINTER_ID, DEFAULT_SLICER_ID

    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]

    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(session_id, snapshot, entry_ids),
    )

    assert response.status_code == 200, response.text
    params = _fake_pool.calls[0]["params"]
    assert params["printer_id"] == DEFAULT_PRINTER_ID
    assert params["slicer"] == DEFAULT_SLICER_ID
    assert params["nozzle_size"] == "0.4"


def _generate_card(
    session_id: str, snapshot: dict, card_index: int, ids: list[str]
) -> dict:
    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(
            session_id,
            snapshot,
            ids,
            cardIndex=card_index,
            totalCards=2,
        ),
    )
    assert response.status_code == 200, response.text
    return response.json()["artifact"]


def test_bundle_accepts_contract_bundle_title_and_tokens(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entries = snapshot["entries"]
    first = _generate_card(session_id, snapshot, 1, [entries[0]["entryId"]])
    second = _generate_card(session_id, snapshot, 2, [entries[1]["entryId"]])

    response = client.post(
        "/api/convert/swatch-card",
        json={
            "sessionId": session_id,
            "snapshotId": snapshot["snapshotId"],
            "mode": "bundle",
            "bundleTitle": "Swatch Cards Set",
            "cardDownloadTokens": [
                first["downloadToken"],
                second["downloadToken"],
            ],
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["kind"] == "bundle"
    artifact = body["artifact"]
    assert artifact["fileName"].startswith("Swatch-Cards-Set-")
    assert artifact["fileName"].endswith(".zip")
    assert artifact["mimeType"] == "application/zip"


def test_bundle_rejects_foreign_snapshot_or_bundle_tokens(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)
    first_snapshot = _snapshot(session_id)["snapshot"]
    entries = first_snapshot["entries"]
    first = _generate_card(
        session_id, first_snapshot, 1, [entries[0]["entryId"]]
    )
    second = _generate_card(
        session_id, first_snapshot, 2, [entries[1]["entryId"]]
    )
    bundle_response = client.post(
        "/api/convert/swatch-card",
        json={
            "sessionId": session_id,
            "snapshotId": first_snapshot["snapshotId"],
            "mode": "bundle",
            "bundleTitle": "First set",
            "cardDownloadTokens": [
                first["downloadToken"],
                second["downloadToken"],
            ],
        },
    )
    assert bundle_response.status_code == 200, bundle_response.text
    bundle_artifact = bundle_response.json()["artifact"]

    # A bundle token is not a single-card artifact.
    mixed = client.post(
        "/api/convert/swatch-card",
        json={
            "sessionId": session_id,
            "snapshotId": first_snapshot["snapshotId"],
            "mode": "bundle",
            "bundleTitle": "Mixed set",
            "cardDownloadTokens": [
                first["downloadToken"],
                bundle_artifact["downloadToken"],
            ],
        },
    )
    assert mixed.status_code == 422
    assert mixed.json()["detail"]["code"] == "rpc-payload-invalid"

    # Tokens must belong to the snapshot named in the bundle request.
    second_snapshot = _snapshot(session_id)["snapshot"]
    foreign = client.post(
        "/api/convert/swatch-card",
        json={
            "sessionId": session_id,
            "snapshotId": second_snapshot["snapshotId"],
            "mode": "bundle",
            "bundleTitle": "Foreign set",
            "cardDownloadTokens": [
                first["downloadToken"],
                second["downloadToken"],
            ],
        },
    )
    assert foreign.status_code == 422
    assert foreign.json()["detail"]["code"] == "rpc-payload-invalid"


def test_bundle_deduplicates_arcnames(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entries = snapshot["entries"]
    first = _generate_card(session_id, snapshot, 1, [entries[0]["entryId"]])
    second = _generate_card(session_id, snapshot, 1, [entries[1]["entryId"]])

    response = client.post(
        "/api/convert/swatch-card",
        json={
            "sessionId": session_id,
            "snapshotId": snapshot["snapshotId"],
            "mode": "bundle",
            "bundleTitle": "Duplicate cards",
            "cardDownloadTokens": [
                first["downloadToken"],
                second["downloadToken"],
            ],
        },
    )

    assert response.status_code == 200, response.text
    artifact = response.json()["artifact"]
    resolved = _test_registry.resolve(artifact["fileId"])
    assert resolved is not None
    with zipfile.ZipFile(resolved[0]) as archive:
        names = archive.namelist()
    assert len(names) == 2
    assert len(set(names)) == 2


def test_business_error_codes_are_contract_enumerated(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path, revision=7)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]

    responses = []
    responses.append(
        client.post(
            "/api/convert/swatch-card",
            json=_card_body(session_id, snapshot, ["e_" + "0" * 16]),
        )
    )
    responses.append(
        client.post(
            "/api/convert/swatch-card",
            json={
                "sessionId": session_id,
                "snapshotId": "snap_" + "z" * 24,
                "mode": "card",
                "entryIds": entry_ids,
                "layout": _layout(),
            },
        )
    )
    other_session = _test_store.create()
    responses.append(
        client.post(
            "/api/convert/swatch-card",
            json=_card_body(other_session, snapshot, entry_ids),
        )
    )
    responses.append(
        client.post(
            "/api/convert/swatch-card",
            json={
                "sessionId": session_id,
                "snapshotId": snapshot["snapshotId"],
                "mode": "bundle",
                "bundleTitle": "Unknown",
                "cardDownloadTokens": [
                    "dl_" + "a" * 24,
                    "dl_" + "b" * 24,
                ],
            },
        )
    )
    _test_store.put(session_id, "editor_content_revision", 8)
    responses.append(
        client.post(
            "/api/convert/swatch-card",
            json=_card_body(session_id, snapshot, entry_ids),
        )
    )
    _test_store.put(session_id, "editor_content_revision", 7)

    session_lock = swatch_module._session_lock(session_id)
    session_lock.acquire()
    try:
        responses.append(
            client.post(
                "/api/convert/swatch-card",
                json=_card_body(session_id, snapshot, entry_ids),
            )
        )
    finally:
        session_lock.release()

    seen: set[str] = set()
    for response in responses:
        assert response.status_code >= 400, response.text
        code = _detail_code(response)
        assert code in _CONTRACT_ERROR_CODES, (response.status_code, response.text)
        seen.add(code)
    assert {
        "swatch-card-entry-unknown",
        "stack-snapshot-expired",
        "permission-denied",
        "swatch-card-download-expired",
        "stack-snapshot-stale",
        "swatch-card-busy",
    } <= seen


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


def test_dynamic_layer_minus_one_survives_snapshot_and_export(tmp_path: Path) -> None:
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

    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(
            session_id,
            snapshot,
            [entry["entryId"] for entry in snapshot["entries"]],
        ),
    )
    assert response.status_code == 200, response.text
    arrays = _fake_pool.saved_arrays
    assert arrays is not None
    assert (arrays["material_matrix"] == -1).any()
    recipes = {
        tuple(int(value) for value in row)
        for row in arrays["material_matrix"].reshape(
            -1, arrays["material_matrix"].shape[2]
        )
    }
    assert (-1, 2, 2, 1) in recipes


def test_material_archive_snapshot_and_export_metadata(tmp_path: Path) -> None:
    session_id = _seed_material_archive_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]

    assert snapshot["materialSource"] == "material_archive"
    filaments = {slot["slotId"]: slot for slot in snapshot["filaments"]}
    assert filaments[0]["role"] == "backing"

    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(
            session_id,
            snapshot,
            [entry["entryId"] for entry in snapshot["entries"]],
        ),
    )
    assert response.status_code == 200, response.text
    call = _fake_pool.calls[0]
    assert call["lut_path"] == "__material_archive__"
    params = call["params"]
    assert params["material_source"] == "material_archive"
    assert params["selected_materials"] == ["White", "Cyan"]
    assert params["material_backing_material_index"] == 0


def test_concurrent_export_returns_busy(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]

    session_lock = swatch_module._session_lock(session_id)
    session_lock.acquire()
    try:
        response = client.post(
            "/api/convert/swatch-card",
            json=_card_body(session_id, snapshot, entry_ids),
        )
    finally:
        session_lock.release()

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "swatch-card-busy"


def test_export_after_session_close_reports_unavailable(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]
    _test_store.close(session_id, registry=_test_registry)

    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(session_id, snapshot, entry_ids),
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "stack-result-unavailable"
    assert session_id not in swatch_module._SESSION_LOCKS


def test_snapshot_table_is_bounded_per_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(swatch_module, "MAX_SNAPSHOTS_PER_SESSION", 2)
    session_id = _seed_session(tmp_path)
    first = _snapshot(session_id)["snapshot"]
    _snapshot(session_id)
    _snapshot(session_id)

    assert first["snapshotId"] not in swatch_module._SNAPSHOTS
    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(
            session_id,
            first,
            [entry["entryId"] for entry in first["entries"]],
        ),
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "stack-snapshot-expired"


def test_bundle_zip_write_failure_maps_to_contract_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entries = snapshot["entries"]
    first = _generate_card(session_id, snapshot, 1, [entries[0]["entryId"]])
    second = _generate_card(session_id, snapshot, 2, [entries[1]["entryId"]])
    before = _temp_entries()

    def _fail_write(self, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        raise OSError("disk full")

    monkeypatch.setattr(swatch_module.zipfile.ZipFile, "write", _fail_write)
    response = client.post(
        "/api/convert/swatch-card",
        json={
            "sessionId": session_id,
            "snapshotId": snapshot["snapshotId"],
            "mode": "bundle",
            "bundleTitle": "Failing set",
            "cardDownloadTokens": [
                first["downloadToken"],
                second["downloadToken"],
            ],
        },
    )

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "swatch-card-export-failed"
    assert _temp_entries() - before == set()


def test_card_temp_write_failure_leaves_no_temp_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]
    before = _temp_entries()

    def _fail_png(*args, **kwargs):  # noqa: ANN002, ANN003
        raise OSError("disk full")

    monkeypatch.setattr(swatch_module, "_write_temp_card_png", _fail_png)
    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(session_id, snapshot, entry_ids),
    )

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "swatch-card-export-failed"
    assert _temp_entries() - before == set()


def test_real_worker_export_includes_virtual_material_in_3mf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.pipeline import s09_export_3mf, s11_glb_preview
    from utils.lut_manager import LUTManager
    import config as config_module
    import core.converter as converter_module

    for name in ("MODELS_DIR", "OUTPUT_DIR", "TEMP_DIR"):
        monkeypatch.setattr(config_module, name, str(tmp_path))
    monkeypatch.setattr(s09_export_3mf, "MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(s11_glb_preview, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(converter_module, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(swatch_module, "TEMP_DIR", str(tmp_path))
    monkeypatch.setenv("LUMINA_RUNTIME_CACHE_DIR", str(tmp_path / "cache"))

    lut_path = tmp_path / "virtual-lut.npz"
    LUTManager.save_npz_with_metadata(
        str(lut_path),
        np.array(
            [
                [255, 255, 255],
                [0, 255, 255],
                [255, 0, 255],
                [255, 255, 0],
            ],
            dtype=np.uint8,
        ),
        np.array(
            [
                [0, 0, 0],
                [1, 1, 0],
                [2, 2, 0],
                [3, 3, 0],
            ],
            dtype=np.int32,
        ),
        _palette_metadata(),
    )

    rgb = np.zeros((8, 8, 3), dtype=np.uint8)
    mask = np.ones((8, 8), dtype=bool)
    matrix = np.zeros((8, 8, 3), dtype=np.int32)
    rgb[0:4, 0:4] = (245, 245, 245)
    matrix[0:4, 0:4] = (0, 0, 0)
    rgb[0:4, 4:8] = (0, 255, 0)
    matrix[0:4, 4:8] = (4, 1, 0)
    rgb[4:8, :] = (245, 245, 245)
    matrix[4:8, :] = (0, 0, 0)

    session_id = _test_store.create()
    _test_store.put(
        session_id,
        "preview_cache",
        {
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
                4: (0, 255, 0, 255),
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
        },
    )
    _test_store.put(session_id, "lut_path", str(lut_path))
    _test_store.put(session_id, "material_source", "lut")
    _test_store.put(session_id, "color_mode", "4-Color CMYW")
    _test_store.put(session_id, "layer_height_mm", 0.08)
    _test_store.put(session_id, "spacer_thick", 0.48)
    _test_store.put(session_id, "target_width_mm", 20.0)
    _test_store.put(session_id, "image_path", "source.png")
    _test_store.put(session_id, "editor_content_revision", 1)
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

    snapshot = _snapshot(session_id)["snapshot"]
    virtual_entry = next(
        entry
        for entry in snapshot["entries"]
        if 4 in entry["layerStackTopToBottom"]
    )
    app.dependency_overrides[get_worker_pool] = lambda: _DirectWorkerPool()
    try:
        response = client.post(
            "/api/convert/swatch-card",
            json=_card_body(
                session_id,
                snapshot,
                [virtual_entry["entryId"]],
                layout={
                    "columns": 1,
                    "swatchWidthMm": 10.0,
                    "swatchHeightMm": 10.0,
                    "gapMm": 1.0,
                    "marginMm": 2.0,
                    "includeOrientationNotch": True,
                },
            ),
        )
    finally:
        app.dependency_overrides[get_worker_pool] = lambda: _fake_pool

    assert response.status_code == 200, response.text
    artifact = response.json()["artifact"]
    resolved = _test_registry.resolve(artifact["fileId"])
    assert resolved is not None
    with zipfile.ZipFile(resolved[0]) as package:
        settings = json.loads(
            package.read("Metadata/project_settings.config").decode("utf-8")
        )
    colours = [str(colour).upper() for colour in settings.get("filament_colour", [])]
    assert len(colours) == 5
    assert colours[4] == "#00FF00"


def test_card_export_defaults_keep_patch_h001_worker_params(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]

    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(session_id, snapshot, entry_ids),
    )

    assert response.status_code == 200, response.text
    artifact = response.json()["artifact"]
    params = _fake_pool.calls[0]["params"]
    assert params["separate_backing"] is False
    assert params["backing_output"] == "same_project"
    assert params["enable_coating"] is False
    assert params["coating_height_mm"] == 0.08
    assert artifact["totalThicknessMm"] == pytest.approx(0.72, abs=1e-6)


def test_card_export_forwards_separate_backing_on_a_single_plate(
    tmp_path: Path,
) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]

    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(
            session_id,
            snapshot,
            entry_ids,
            layout=_layout_with(separateBacking=True),
        ),
    )

    assert response.status_code == 200, response.text
    artifact = response.json()["artifact"]
    params = _fake_pool.calls[0]["params"]
    assert params["separate_backing"] is True
    # The independent Backing part must stay in the same single-plate .3mf;
    # the route never switches to a separate_project ZIP.
    assert params["backing_output"] == "same_project"
    assert artifact["mimeType"] == "model/3mf"
    assert artifact["fileName"].endswith(".3mf")
    assert artifact["totalThicknessMm"] == pytest.approx(0.72, abs=1e-6)


def test_card_export_forwards_coating_and_snaps_its_height(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]

    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(
            session_id,
            snapshot,
            entry_ids,
            layout=_layout_with(enableCoating=True, coatingHeightMm=0.05),
        ),
    )

    assert response.status_code == 200, response.text
    artifact = response.json()["artifact"]
    params = _fake_pool.calls[0]["params"]
    assert params["enable_coating"] is True
    assert params["coating_height_mm"] == pytest.approx(0.06)
    # 3 colour layers * 0.08 + 0.48 spacer + 0.06 snapped coating.
    assert artifact["totalThicknessMm"] == pytest.approx(0.78, abs=1e-6)


def test_card_export_combines_backing_coating_and_orientation_notch(
    tmp_path: Path,
) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]

    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(
            session_id,
            snapshot,
            entry_ids,
            layout=_layout_with(
                separateBacking=True,
                enableCoating=True,
                coatingHeightMm=0.11,
                includeOrientationNotch=True,
            ),
        ),
    )

    assert response.status_code == 200, response.text
    artifact = response.json()["artifact"]
    params = _fake_pool.calls[0]["params"]
    assert params["separate_backing"] is True
    assert params["backing_output"] == "same_project"
    assert params["enable_coating"] is True
    assert params["coating_height_mm"] == pytest.approx(0.12)

    # The A1 orientation notch still carves the mask and stays transparent.
    arrays = _fake_pool.saved_arrays
    assert arrays is not None
    notch_pixels = int(np.count_nonzero(~arrays["mask_solid"]))
    assert notch_pixels > 0
    assert int(np.all(arrays["material_matrix"] == -1, axis=2).sum()) == notch_pixels
    assert artifact["totalThicknessMm"] == pytest.approx(0.84, abs=1e-6)


@pytest.mark.parametrize("value", [0.0, 0.03, 0.13])
def test_card_export_rejects_out_of_range_coating_height(
    tmp_path: Path, value: float
) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entry_ids = [entry["entryId"] for entry in snapshot["entries"]]

    response = client.post(
        "/api/convert/swatch-card",
        json=_card_body(
            session_id,
            snapshot,
            entry_ids,
            layout=_layout_with(enableCoating=True, coatingHeightMm=value),
        ),
    )

    assert response.status_code == 422
    assert "coatingHeightMm" in response.text
    assert not _fake_pool.calls


def test_bundle_keeps_zip_aggregation_for_h002_cards(tmp_path: Path) -> None:
    session_id = _seed_session(tmp_path)
    snapshot = _snapshot(session_id)["snapshot"]
    entries = snapshot["entries"]

    artifacts: list[dict] = []
    for card_index in (1, 2):
        response = client.post(
            "/api/convert/swatch-card",
            json=_card_body(
                session_id,
                snapshot,
                [entries[card_index - 1]["entryId"]],
                cardIndex=card_index,
                totalCards=2,
                layout=_layout_with(separateBacking=True, enableCoating=True),
            ),
        )
        assert response.status_code == 200, response.text
        artifacts.append(response.json()["artifact"])

    response = client.post(
        "/api/convert/swatch-card",
        json={
            "sessionId": session_id,
            "snapshotId": snapshot["snapshotId"],
            "mode": "bundle",
            "bundleTitle": "H002 Set",
            "cardDownloadTokens": [item["downloadToken"] for item in artifacts],
        },
    )

    assert response.status_code == 200, response.text
    artifact = response.json()["artifact"]
    assert artifact["mimeType"] == "application/zip"
    assert artifact["fileName"].endswith(".zip")
    resolved = _test_registry.resolve(artifact["fileId"])
    assert resolved is not None
    with zipfile.ZipFile(resolved[0]) as package:
        assert len(package.namelist()) == 2
