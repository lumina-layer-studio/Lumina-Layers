import base64
import zlib

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.dependencies import get_session_store
from api.routers.converter import router
from api.session_store import SessionStore
from core.relief_preview_layers import build_relief_wall_layers


def _bytes(value: str) -> np.ndarray:
    return np.frombuffer(zlib.decompress(base64.b64decode(value)), dtype=np.uint8)


@pytest.fixture
def preview():
    store = SessionStore()
    sid = store.create()
    cache = {
        "material_matrix": np.array([[[1, -1, 0], [1, -1, 0]]], dtype=np.int16),
        "matched_rgb": np.full((1, 2, 3), [123, 53, 76], dtype=np.uint8),
        "mask_solid": np.ones((1, 2), dtype=bool),
        "slot_names": ["Blue", "Red", "Lime"],
        "preview_colors": {0: "#245eea", 1: "#fc4521", 2: "#a5cc21"},
        "material_source": "material_archive",
    }
    store.put(sid, "preview_cache", cache)
    store.put(sid, "material_layer_height_mm", 0.12)
    store.put(sid, "material_backing_material_index", 2)
    store.put(sid, "editor_content_revision", 4)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session_store] = lambda: store
    return TestClient(app), store, sid, cache


def test_committed_atlas_preserves_filament_order_air_and_backing(preview):
    client, store, sid, cache = preview
    response = client.get(f"/api/convert/relief-sidewall-layers/{sid}?editor_content_revision=4")
    assert response.status_code == 200, response.text
    data = response.json()
    assert (data["session_id"], data["editor_content_revision"]) == (sid, 4)
    assert (data["layer_height_mm"], data["layer_count"]) == (0.12, 3)
    assert data["optical_thickness_mm"] == pytest.approx(0.36)
    assert (data["backing_slot"], data["backing_rgba"]) == (2, [165, 204, 33, 255])
    assert data["recipe_colors"] == ["7b354c"]
    np.testing.assert_array_equal(_bytes(data["cell_indices"]), [0, 0])
    np.testing.assert_array_equal(_bytes(data["rgba"]).reshape(-1, 4),
                                  [[252, 69, 33, 255], [0, 0, 0, 0], [36, 94, 234, 255]])
    assert store.get(sid)["preview_cache"] is cache
    assert store.get(sid)["editor_content_revision"] == 4


def test_same_display_color_with_two_recipes_uses_spatial_layers(preview):
    client, _, sid, cache = preview
    cache["material_matrix"][0, 1] = [0, 1, 0]
    result = client.get(f"/api/convert/relief-sidewall-layers/{sid}?editor_content_revision=4")
    assert result.status_code == 200
    data = result.json()
    assert data.get("recipe_colors") is None
    assert data.get("cell_indices") is None
    pixels = _bytes(data["rgba"]).reshape(3, 1, 2, 4)
    assert pixels[0, 0].tolist() == [[252, 69, 33, 255], [36, 94, 234, 255]]
    assert pixels[1, 0, :, 3].tolist() == [0, 255]


def test_absent_session_and_stale_or_invalid_revision(preview):
    client, _, sid, _ = preview
    path = "/api/convert/relief-sidewall-layers/"
    assert client.get(path + "expired?editor_content_revision=0").status_code == 404
    for revision in [3, -1]:
        assert client.get(path + sid, params={"editor_content_revision": revision}).status_code == 422


def test_native_lut_backing_and_archive_live_backing_are_distinct(preview):
    client, _, sid, cache = preview
    path = f"/api/convert/relief-sidewall-layers/{sid}"
    changed = client.get(path, params={"editor_content_revision": 4, "backing_slot": 0}).json()
    assert changed["backing_rgba"] == [36, 94, 234, 255]
    assert client.get(path, params={"editor_content_revision": 4}).json()["backing_slot"] == 2
    cache.update(material_source="lut", backing_color_id=0,
                 lut_metadata={"source_kind": "predictive_package", "base_channel_idx": 1, "layer_height_mm": 0.16})
    native = build_relief_wall_layers(cache)
    assert native["backing_slot"] == 1
    assert native["layer_height_mm"] == 0.16


def test_spatial_downsampling_uses_centres_and_ignores_bare_backing(preview):
    _, _, _, cache = preview
    cache["material_matrix"] = np.broadcast_to(np.arange(320) % 2, (2, 320))[..., None]
    cache["matched_rgb"] = np.zeros((2, 320, 3), dtype=np.uint8)
    cache["mask_solid"] = np.ones((2, 320), dtype=bool)
    cache["mask_solid"][:, :2] = False
    data = build_relief_wall_layers(cache)
    assert (data["grid_width"], data["grid_height"]) == (160, 1)
    samples = _bytes(data["rgba"]).reshape(160, 4)
    assert samples[0].tolist() == [0, 0, 0, 0]
    np.testing.assert_array_equal(samples[1:], np.tile([252, 69, 33, 255], (159, 1)))


@pytest.mark.parametrize("same_display_color", [False, True])
def test_thin_painted_islands_keep_their_recipe_beside_bare_backing(preview, same_display_color):
    _, _, _, cache = preview
    cache["material_matrix"] = np.zeros((1, 320, 1), dtype=np.int16)
    cache["material_matrix"][0, 0, 0] = 1
    cache["matched_rgb"] = np.zeros((1, 320, 3), dtype=np.uint8)
    if not same_display_color:
        cache["matched_rgb"][0, 0, 0] = 192
    cache["mask_solid"] = np.zeros((1, 320), dtype=bool)
    cache["mask_solid"][0, [0, 4]] = True
    data = build_relief_wall_layers(cache)
    rgba = _bytes(data["rgba"]).reshape(-1, 4)
    if same_display_color:
        assert "recipe_colors" not in data
        assert rgba[:3].tolist() == [[252, 69, 33, 255], [0, 0, 0, 0], [36, 94, 234, 255]]
    else:
        indices = _bytes(data["cell_indices"])
        assert indices[:3].tolist() == [1, 255, 0]
        assert rgba[indices[0]].tolist() == [252, 69, 33, 255]


def test_atlas_matches_printed_double_sided_voxels_from_either_face(preview):
    from core.pipeline.s06_voxel_building import _build_voxel_matrix

    _, _, _, cache = preview
    matrix = cache["material_matrix"]
    # One asymmetrical three-layer recipe, two backing layers, then its reflection.
    voxels, _ = _build_voxel_matrix(
        matrix, cache["mask_solid"], 0.24, "Double-sided", backing_color_id=2, layer_height_mm=0.12,
    )
    assert voxels[:, 0, 0].tolist() == [1, -1, 0, 2, 2, 0, -1, 1]
    layers = build_relief_wall_layers(cache, session_layer_height=0.12, backing_slot=2)
    rgba = _bytes(layers["rgba"]).reshape(3, 4)
    by_slot = {-1: [0, 0, 0, 0], 0: [36, 94, 234, 255], 1: [252, 69, 33, 255]}
    for outer in (voxels[:3, 0, 0], voxels[:-4:-1, 0, 0]):
        assert rgba.tolist() == [by_slot[slot] for slot in outer]


def test_endpoint_rechecks_revision_after_encoding(preview, monkeypatch):
    from api.routers.converter import relief

    client, store, sid, _ = preview
    def commit_during_read(*args, **kwargs):
        store.put(sid, "editor_content_revision", 5)
        return build_relief_wall_layers(*args, **kwargs)
    monkeypatch.setattr(relief, "build_relief_wall_layers", commit_during_read)
    assert client.get(f"/api/convert/relief-sidewall-layers/{sid}?editor_content_revision=4").status_code == 422


def test_endpoint_reads_material_matrix_artifact_without_opening_unrelated_fields(preview, tmp_path):
    from api.preview_cache_artifacts import ARTIFACT_SCHEMA

    client, store, sid, cache = preview
    fields = {}
    for name in ("mask_solid", "matched_rgb", "material_matrix"):
        path = tmp_path / f"{name}.npy"
        np.save(path, cache[name])
        fields[name] = {"path": str(path)}
    store.put(sid, "preview_cache", {
        "schema": ARTIFACT_SCHEMA,
        "metadata": {key: value for key, value in cache.items() if key not in fields},
        "fields": {**fields, "preview_rgba": {"path": str(tmp_path / "unrelated.npy")}},
    })
    result = client.get(f"/api/convert/relief-sidewall-layers/{sid}?editor_content_revision=4")
    assert result.status_code == 200, result.text
    assert result.json()["layer_count"] == 3


@pytest.mark.parametrize("vector", [False, True])
def test_frame_uses_one_unit_ring_and_committed_recipe_runs(preview, vector):
    import shapely
    client, store, sid, cache = preview
    cache["pixel_scale"] = 1.
    if vector:
        cache["keychain_vector_body"] = np.frombuffer(shapely.to_wkb(shapely.box(0, 0, 2, 1)), dtype=np.uint8)
        cache["keychain_vector_mm_per_unit"] = 1.
    store.put(sid, "preview_cache", cache)
    path = f"/api/convert/outline-frame/{sid}"
    spec = dict(editor_content_revision=4, width=1., pitch=.08, backing=1.2, optical=.4,
                face="double", scale_x=1., scale_y=1.)
    result = client.post(path, json=spec)
    assert result.status_code == 200, result.text
    frame = result.json()
    assert frame["bands"] == [
        {"start": 0, "stop": 5, "owner": "outline"},
        {"start": 5, "stop": 20, "owner": "backing"},
        {"start": 20, "stop": 25, "owner": "outline"},
    ]
    vertices = np.asarray(frame["positions"]).reshape(-1, 3)
    np.testing.assert_allclose(vertices.min(axis=0), [-2, -1.5, 0])
    np.testing.assert_allclose(vertices.max(axis=0), [2, 1.5, 1])
    relief = client.post(path, json={**spec, "face": "up", "heights": {"#7b354c": 1.04}}).json()
    assert relief["positions"] == frame["positions"]
    assert [(b["start"], b["stop"]) for b in relief["bands"] if b["owner"] == "outline"] == [(10, 11), (12, 13)]
    store.put(sid, "editor_content_revision", 5)
    assert client.post(path, json=spec).status_code == 422


def test_native_outline_follows_intermediate_heightmap_pixels(preview):
    client, store, sid, cache = preview
    cache.update(
        pixel_scale=1., target_width_mm=8.,
        vector_relief_points=np.array([[.125, .5], [.875, .5]]),
        material_matrix=np.ones((4, 8, 3), dtype=np.int16),
        matched_rgb=np.zeros((4, 8, 3), dtype=np.uint8),
        mask_solid=np.ones((4, 8), dtype=bool),
    )
    gray = np.tile(np.array([0, 0, 32, 64, 96, 128, 255, 255], dtype=np.uint8), (4, 1))
    store.put(sid, "heightmap_grayscale", gray)
    result = client.post(f"/api/convert/outline-frame/{sid}", json=dict(
        editor_content_revision=4, width=1., pitch=.08, backing=.8, optical=.24,
        face="up", scale_x=1., scale_y=1., heightmap_max=1.6,
    ))
    assert result.status_code == 200, result.text
    outline = [(b["start"], b["stop"]) for b in result.json()["bands"] if b["owner"] == "outline"]
    assert outline[0][0] == 7 and outline[-1][1] == 20
    assert outline[0][1] > 10


def test_double_frame_uses_export_grid_for_off_step_backing(preview):
    from core.print_layers import resolve_export_plan

    client, store, sid, cache = preview
    cache["pixel_scale"] = 1.
    store.put(sid, "preview_cache", cache)
    spec = dict(editor_content_revision=4, width=1., pitch=.1, backing=.96, optical=.5,
                face="double", scale_x=1., scale_y=1.)
    response = client.post(f"/api/convert/outline-frame/{sid}", json=spec)
    assert response.status_code == 200, response.text
    frame = response.json()
    assert [(b["start"], b["stop"]) for b in frame["bands"]] == [(0, 5), (5, 15), (15, 20)]
    plan = resolve_export_plan(dict(structure_mode="Double-sided", spacer_thick=.96, color_layers=5,
                                    material_source="material_archive", material_layer_height_mm=.1))
    assert plan.base_height_mm == 1.
    assert frame["total"] * frame["pitch"] == plan.base_height_mm + 2 * plan.color_height_mm


@pytest.mark.parametrize(
    ("requested", "pitch", "expected_mm", "expected_layers"),
    [
        (0.24, 0.10, 0.20, 2),
        (0.20, 0.10, 0.20, 2),
        (0.20, 0.08, 0.24, 3),
        (0.96, 0.10, 1.00, 10),
        (1.06, 0.10, 1.10, 11),
    ],
)
def test_backing_quantization_preserves_minimum_floor_across_layer_pitches(
    requested: float,
    pitch: float,
    expected_mm: float,
    expected_layers: int,
):
    from core.print_layers import backing_layers, backing_thickness_mm, resolve_export_plan

    assert backing_layers(requested, pitch) == expected_layers
    assert backing_thickness_mm(requested, pitch) == pytest.approx(expected_mm)
    plan = resolve_export_plan(
        {
            "spacer_thick": requested,
            "material_source": "material_archive",
            "material_layer_height_mm": pitch,
        }
    )
    assert plan.base_height_mm == pytest.approx(expected_mm)


def test_relief_outline_preview_and_s06_share_quantized_backing_base(preview):
    from core.pipeline.s06_voxel_building import relief_columns
    from core.print_layers import backing_thickness_mm

    client, store, sid, cache = preview
    cache.update(
        pixel_scale=0.1,
        target_width_mm=0.2,
        material_matrix=np.ones((2, 2, 5), dtype=np.int16),
        matched_rgb=np.full((2, 2, 3), [0xE8, 0x4C, 0x73], dtype=np.uint8),
        mask_solid=np.ones((2, 2), dtype=bool),
        slot_names=["White", "Pink"],
    )
    store.put(sid, "preview_cache", cache)

    pitch = 0.10
    quantized_backing = backing_thickness_mm(0.96, pitch)
    assert quantized_backing == pytest.approx(1.00)
    absolute_height = round(quantized_backing + 0.32, 8)
    assert absolute_height == pytest.approx(1.32)

    resp = client.post(
        f"/api/convert/outline-frame/{sid}",
        json={
            "editor_content_revision": 4,
            "face": "down",
            "width": 1.0,
            "pitch": pitch,
            "backing": quantized_backing,
            "optical": 0.50,
            "scale_x": 1.0,
            "scale_y": 1.0,
            "heights": {"e84c73": absolute_height},
        },
    )
    assert resp.status_code == 200, resp.text
    frame = resp.json()
    assert frame["total"] == 14
    assert frame["bands"] == [
        {"start": 0, "stop": 9, "owner": "backing"},
        {"start": 9, "stop": 14, "owner": "outline"},
    ]

    start_z, _, _, total_layers, _ = relief_columns(
        cache["matched_rgb"],
        cache["material_matrix"],
        cache["mask_solid"],
        {"#e84c73": absolute_height},
        quantized_backing,
        pitch,
        minimum_backing_layers=1,
    )
    assert int(start_z[0, 0]) == 9
    assert int(total_layers) == 14


def test_clamped_minimum_backing_produces_identical_relief_layer_bands(preview):
    from core.pipeline.s06_voxel_building import relief_columns
    from core.print_layers import backing_thickness_mm, resolve_export_plan

    zero_plan = resolve_export_plan(
        {
            "spacer_thick": 0.0,
            "color_mode": "4-Color",
            "structure_mode": "单面",
            "color_layers": 5,
        }
    )
    assert zero_plan.base_height_mm == pytest.approx(0.08)

    client, store, sid, cache = preview
    cache.update(
        pixel_scale=0.1,
        target_width_mm=0.2,
        material_matrix=np.ones((2, 2, 5), dtype=np.int16),
        matched_rgb=np.full((2, 2, 3), [0xE8, 0x4C, 0x73], dtype=np.uint8),
        mask_solid=np.ones((2, 2), dtype=bool),
        slot_names=["White", "Pink"],
    )
    store.put(sid, "preview_cache", cache)

    pitch = 0.08
    results = []
    for raw_backing in (0.20, 0.24):
        quantized = backing_thickness_mm(raw_backing, pitch)
        assert quantized == pytest.approx(0.24)
        absolute_height = round(quantized + 0.32, 8)
        assert absolute_height == pytest.approx(0.56)
        resp = client.post(
            f"/api/convert/outline-frame/{sid}",
            json={
                "editor_content_revision": 4,
                "face": "down",
                "width": 1.0,
                "pitch": pitch,
                "backing": quantized,
                "optical": 0.40,
                "scale_x": 1.0,
                "scale_y": 1.0,
                "heights": {"e84c73": absolute_height},
            },
        )
        assert resp.status_code == 200, resp.text
        frame = resp.json()
        start_z, _, _, total_layers, _ = relief_columns(
            cache["matched_rgb"],
            cache["material_matrix"],
            cache["mask_solid"],
            {"#e84c73": absolute_height},
            quantized,
            pitch,
            minimum_backing_layers=1,
        )
        results.append((frame["total"], frame["bands"], int(start_z[0, 0]), int(total_layers)))

    assert results[0] == results[1] == (
        7,
        [
            {"start": 0, "stop": 2, "owner": "backing"},
            {"start": 2, "stop": 7, "owner": "outline"},
        ],
        2,
        7,
    )


@pytest.mark.parametrize("kind", ["raster", "vector", "native"])
def test_relief_frame_preview_follows_local_edge_height(preview, kind):
    import shapely
    client, store, sid, cache = preview
    rgb = np.zeros((10, 20, 3), dtype=np.uint8)
    rgb[:, 10:] = 255
    cache.update(pixel_scale=1., target_width_mm=20., material_matrix=np.ones((10, 20, 3), dtype=np.int16),
                 matched_rgb=rgb, mask_solid=np.ones((10, 20), dtype=bool))
    if kind != "raster":
        cache["keychain_vector_body"] = np.frombuffer(shapely.to_wkb(shapely.box(0, 0, 20, 10)), dtype=np.uint8)
        cache["keychain_vector_mm_per_unit"] = 1.
    if kind == "native":
        cache["vector_relief_points"] = np.array([[.25, .5], [.75, .5]])
    store.put(sid, "preview_cache", cache)
    result = client.post(f"/api/convert/outline-frame/{sid}", json=dict(
        editor_content_revision=4, width=2., pitch=.08, backing=.8, optical=.24,
        face="up", scale_x=1., scale_y=1., heights={"#000000": 1.6, "#ffffff": 3.2},
    ))
    assert result.status_code == 200, result.text
    frame = result.json()
    assert frame["stepped"] and frame["total"] == 40
    xyz = np.asarray(frame["positions"]).reshape(-1, 3)
    assert xyz[xyz[:, 0] < -5, 2].max() == pytest.approx(.5)
    assert xyz[xyz[:, 0] > 5, 2].max() == pytest.approx(1.)
