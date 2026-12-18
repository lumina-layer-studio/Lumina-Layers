"""Focused API tests for the Workshop 1.3.0 stack snapshot route."""

from __future__ import annotations

import base64
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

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


def setup_module(module) -> None:  # noqa: ANN001
    app.dependency_overrides[get_session_store] = lambda: _test_store


def teardown_module(module) -> None:  # noqa: ANN001
    app.dependency_overrides.pop(get_session_store, None)


setup_module(None)
client = TestClient(app)


def setup_function() -> None:
    global _test_store
    _test_store = SessionStore(ttl=1800)
    app.dependency_overrides[get_session_store] = lambda: _test_store
    stack_module.reset_stack_result_state_for_tests()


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
