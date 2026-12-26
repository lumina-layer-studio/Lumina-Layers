"""Real-boundary lifecycle coverage for dynamic material layers.

动态耗材层数的真实边界生命周期覆盖。
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from api.app import create_app
from api.dependencies import get_file_registry, get_session_store, get_worker_pool
from api.file_registry import FileRegistry
from api.preview_cache_artifacts import hydrate_preview_cache
from api.session_store import SessionStore


_MATERIALS = [
    "white",
    "red",
    "blue",
    "yellow",
]
_FIXTURE_IMAGE = Path(__file__).parent / "fixtures" / "dynamic_material_lifecycle.ppm"
_FIXTURE_MATERIALS = Path(__file__).parent / "fixtures" / "dynamic_material_materials"


class _InlineWorkerPool:
    """Execute production worker entry points inline at their real file boundary."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def submit(self, function, *args, **kwargs):
        del kwargs
        self.calls.append(function.__name__)
        return function(*args)

    async def submit_timed(self, function, *args, timeout=None, **kwargs):
        del timeout, kwargs
        self.calls.append(function.__name__)
        return function(*args), {}


def _png_upload_from_fixture() -> tuple[str, io.BytesIO, str]:
    with Image.open(_FIXTURE_IMAGE) as fixture:
        buffer = io.BytesIO()
        fixture.convert("RGB").save(buffer, format="PNG")
    buffer.seek(0)
    return ("dynamic-material-lifecycle.png", buffer, "image/png")


def _hex(rgb: list[int]) -> str:
    return "#" + "".join(f"{int(channel):02x}" for channel in rgb)


def _assert_dynamic_quality_contract(
    recipes: list[dict],
    *,
    maximum: int,
    backing_index: int,
    tolerance: float,
) -> None:
    assert len({int(item["actual_layer_count"]) for item in recipes}) >= 2
    for item in recipes:
        actual_count = int(item["actual_layer_count"])
        padding_count = int(item["padding_layer_count"])
        actual = [int(value) for value in item["actual_recipe_top_to_bottom"]]
        printable = [int(value) for value in item["print_recipe_top_to_bottom"]]

        assert len(actual) == actual_count
        assert len(printable) == maximum
        assert padding_count == maximum - actual_count
        assert printable[:actual_count] == actual
        # Top-to-Bottom stores the viewing surface first, so backing padding
        # belongs only at the tail (the non-viewing side).
        assert printable[actual_count:] == [backing_index] * padding_count
        assert float(item["selected_cam16_ucs_distance"]) <= (
            float(item["best_range_cam16_ucs_distance"]) + tolerance + 1e-12
        )
        assert float(item["selected_cam16_ucs_distance"]) <= (
            float(item["fixed_max_cam16_ucs_distance"]) + tolerance + 1e-12
        )


def test_real_preview_replace_manual_generate_and_close_download_lifecycle(monkeypatch, tmp_path) -> None:
    """Exercise real solver/workers across the converter HTTP lifecycle.

    预览与最终 3MF 调用真实生产 worker；替换在路由同步路径中复用同一份
    精确求解逻辑。仅禁用异步 GLB 副产物，以免与本测试验证的主下载生命周期
    产生无关后台竞争。
    """

    # The real solver writes dynamic catalogs; keep them out of the repo materials/ tree.
    monkeypatch.setenv("LUMINA_RUNTIME_CACHE_DIR", str(tmp_path / "cache"))
    app = create_app()
    store = SessionStore(ttl=1800)
    registry = FileRegistry()
    pool = _InlineWorkerPool()
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    app.dependency_overrides[get_worker_pool] = lambda: pool
    client = TestClient(app, raise_server_exceptions=False)

    try:
        with (
            patch(
                "api.routers.converter.replace.schedule_glb_build",
                return_value=None,
            ),
            patch(
                "api.routers.converter.generate._record_material_archive_usage_safe",
                return_value=None,
            ),
            patch(
                "core.material_lut_synthesis.MATERIALS_DIR",
                str(_FIXTURE_MATERIALS),
            ),
        ):
            preview_response = client.post(
                "/api/convert/preview",
                files={"image": _png_upload_from_fixture()},
                data={
                    "target_width_mm": "10",
                    "modeling_mode": "high-fidelity",
                    "quantize_colors": "8",
                    "enable_cleanup": "false",
                    "material_source": "material_archive",
                    "selected_materials": json.dumps(
                        _MATERIALS,
                        ensure_ascii=False,
                    ),
                    "material_layer_height_mm": "0.08",
                    "material_backing_material_index": "0",
                    "material_dynamic_layer_count_enabled": "true",
                    "material_min_layer_count": "5",
                    "material_max_layer_count": "7",
                    "material_cam16_ucs_tolerance": "0.5",
                    "hue_weight": "0",
                },
            )

            assert preview_response.status_code == 200, preview_response.text
            preview = preview_response.json()
            session_id = preview["session_id"]
            recipes = preview["material_dynamic_recipes"]
            curve = preview["material_layer_benefit_curve"]
            assert recipes
            assert curve
            _assert_dynamic_quality_contract(
                recipes,
                maximum=7,
                backing_index=0,
                tolerance=0.5,
            )

            session_data = store.get(session_id)
            cache = hydrate_preview_cache(session_data["preview_cache"])
            initial_matrix = np.asarray(cache["material_matrix"]).copy()
            initial_target_map = np.asarray(cache["quantized_image"]).copy()
            target_map = np.asarray(cache["quantized_image"], dtype=np.uint8)
            solid = np.asarray(cache["mask_solid"], dtype=bool)
            weighted_selected = 0.0
            weighted_fixed = 0.0
            weighted_pixels = 0
            for item in recipes:
                target = np.asarray(item["target_srgb"], dtype=np.uint8)
                count = int(np.count_nonzero(np.all(target_map == target, axis=-1) & solid))
                weighted_selected += count * float(item["selected_cam16_ucs_distance"])
                weighted_fixed += count * float(item["fixed_max_cam16_ucs_distance"])
                weighted_pixels += count
            assert weighted_pixels == int(np.count_nonzero(solid))
            assert weighted_selected / weighted_pixels <= (
                weighted_fixed / weighted_pixels + 0.5 + 1e-12
            )

            selected_recipe = recipes[0]
            selected_hex = _hex(selected_recipe["matched_srgb"])
            replacement_response = client.post(
                "/api/convert/replace-color",
                json={
                    "session_id": session_id,
                    "selected_color": selected_hex,
                    "replacement_color": "#787878",
                },
            )
            assert replacement_response.status_code == 200, replacement_response.text
            replacement = replacement_response.json()
            assert replacement["material_dynamic_recipes"]
            assert replacement["material_layer_benefit_curve"]

            replaced_cache = hydrate_preview_cache(
                store.get(session_id)["preview_cache"],
            )
            np.testing.assert_equal(
                replacement["material_dynamic_recipes"],
                replaced_cache["material_dynamic_layer_info"]["colors"],
            )
            np.testing.assert_equal(
                replacement["material_layer_benefit_curve"],
                replaced_cache["material_dynamic_layer_info"]["benefit_curve"],
            )

            region_response = client.post(
                "/api/convert/region-detect",
                json={"session_id": session_id, "x": 1, "y": 1},
            )
            assert region_response.status_code == 200, region_response.text
            region_id = region_response.json()["region_id"]
            manual_recipe = replacement["material_dynamic_recipes"][0][
                "actual_recipe_top_to_bottom"
            ]
            manual_response = client.post(
                "/api/convert/apply-recipe-override",
                json={
                    "session_id": session_id,
                    "region_ids": [region_id],
                    "recipe": manual_recipe,
                    "layer_order": "Top2Bottom",
                    "color_layers": len(manual_recipe),
                    "layer_height_mm": 0.08,
                },
            )
            assert manual_response.status_code == 200, manual_response.text
            persisted_override = store.get(session_id)["recipe_overrides"][-1]
            assert persisted_override["actual_recipe_top_to_bottom"] == manual_recipe
            assert len(persisted_override["print_recipe_top_to_bottom"]) == 7
            assert persisted_override["print_recipe_top_to_bottom"][len(manual_recipe):] == (
                [0] * (7 - len(manual_recipe))
            )

            def reselect_manual_region() -> list[str]:
                for operation in ("clear", "point-toggle"):
                    state = store.get(session_id)
                    response = client.post(
                        "/api/convert/selection/mutate",
                        json={
                            "session_id": session_id,
                            "operation": operation,
                            "base_selection_revision": state.get("editor_selection_revision", 0),
                            "content_revision": state.get("visible_region_cache_generation", 0),
                            "x": 1,
                            "y": 1,
                        },
                    )
                    assert response.status_code == 200, response.text
                return response.json()["region_ids"]

            def assert_selected_recipe(ids: list[str], expected: list[int]) -> None:
                response = client.post(
                    "/api/convert/region-recipe",
                    json={"session_id": session_id, "region_ids": ids},
                )
                assert response.status_code == 200, response.text
                assert response.json()["recipes"][0]["recipe"] == expected

            # A new gesture creates a different synthetic ID for the same
            # pixels. Reads must retain the saved actual depth across edits
            # and history restoration, including real backing-colour layers.
            reselected_ids = reselect_manual_region()
            assert reselected_ids != [region_id]
            assert_selected_recipe(reselected_ids, manual_recipe)
            second_recipe = [2, 1, 0, 1, 0, 0]
            second_apply = client.post(
                "/api/convert/apply-recipe-override",
                json={
                    "session_id": session_id,
                    "region_ids": reselected_ids,
                    "recipe": second_recipe,
                    "layer_order": "Top2Bottom",
                    "color_layers": len(second_recipe),
                    "layer_height_mm": 0.08,
                },
            )
            assert second_apply.status_code == 200, second_apply.text
            for action, expected in (("undo", manual_recipe), ("redo", second_recipe)):
                restored = client.post(
                    "/api/convert/replacement-history",
                    json={"session_id": session_id, "action": action},
                )
                assert restored.status_code == 200, restored.text
                assert_selected_recipe(restored.json()["selection"]["region_ids"], expected)
            assert_selected_recipe(reselect_manual_region(), second_recipe)

            reset_response = client.post(
                "/api/convert/reset-replacements",
                json={"session_id": session_id},
            )
            assert reset_response.status_code == 200, reset_response.text
            reset = reset_response.json()
            assert reset["material_dynamic_recipes"] == recipes
            assert reset["material_layer_benefit_curve"] == curve
            assert reset["material_layer_benefit_scope"] == "all_printable_pixels"
            assert reset["material_layer_benefit_pixel_count"] == weighted_pixels
            reset_session = store.get(session_id)
            assert reset_session["recipe_overrides"] == []
            assert reset_session["recipe_override_count"] == 0
            reset_cache = hydrate_preview_cache(reset_session["preview_cache"])
            np.testing.assert_array_equal(
                reset_cache["material_matrix"], initial_matrix
            )
            np.testing.assert_array_equal(
                reset_cache["quantized_image"], initial_target_map
            )

            # A subsequent automatic edit must operate on the restored
            # preview authority, not retain the reset manual override.
            follow_up_response = client.post(
                "/api/convert/replace-color",
                json={
                    "session_id": session_id,
                    "selected_color": selected_hex,
                    "replacement_color": "#686868",
                },
            )
            assert follow_up_response.status_code == 200, follow_up_response.text
            follow_up = follow_up_response.json()
            assert follow_up["material_dynamic_recipes"]
            assert follow_up["material_layer_benefit_curve"]
            assert follow_up["material_layer_benefit_scope"] == "all_printable_pixels"

            generate_response = client.post(
                "/api/convert/generate",
                json={
                    "session_id": session_id,
                    "params": {
                        "lut_name": "__material_archive__",
                        "target_width_mm": 10,
                        "modeling_mode": "high-fidelity",
                        "quantize_colors": 8,
                        "enable_cleanup": False,
                        "color_layers": 7,
                        "layer_height_mm": 0.08,
                        "material_backing_material_index": 0,
                        "material_dynamic_layer_count_enabled": True,
                        "material_min_layer_count": 5,
                        "material_max_layer_count": 7,
                        "material_cam16_ucs_tolerance": 0.5,
                        "hue_weight": 0,
                    },
                },
            )
            assert generate_response.status_code == 200, generate_response.text
            download_url = generate_response.json()["download_url"]

            close_response = client.post(
                "/api/session/close",
                json={"session_id": session_id},
            )
            assert close_response.status_code == 200, close_response.text
            assert store.get(session_id) is None

            download_response = client.get(download_url)
            assert download_response.status_code == 200, download_response.text
            assert download_response.content.startswith(b"PK")

        assert pool.calls.count("worker_generate_preview") == 1
        assert pool.calls.count("worker_rebuild_dynamic_material_replacement") == 0
        assert pool.calls.count("worker_generate_model") == 1
    finally:
        client.close()
        store.clear_all()
        registry.clear_all()
        app.dependency_overrides.clear()

@pytest.mark.parametrize("step", [0.04, 0.08])
def test_fixed_archive_exports_color_and_grayscale_relief_with_a_longer_region_recipe(step, monkeypatch, tmp_path):
    monkeypatch.setattr("core.naming._get_timestamp", lambda: "20010101_020304")
    monkeypatch.setenv("LUMINA_RUNTIME_CACHE_DIR", str(tmp_path / "cache"))
    app, store, registry = create_app(), SessionStore(), FileRegistry()
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    app.dependency_overrides[get_worker_pool] = _InlineWorkerPool
    monkeypatch.setattr("core.material_lut_synthesis.MATERIALS_DIR", str(_FIXTURE_MATERIALS))
    monkeypatch.setattr("api.routers.converter.replace.schedule_glb_build", lambda *a, **kw: None)
    monkeypatch.setattr("api.routers.converter.generate._record_material_archive_usage_safe", lambda *a, **kw: None)
    client = TestClient(app, raise_server_exceptions=False)
    try:
        common = {"target_width_mm": 10, "modeling_mode": "high-fidelity", "quantize_colors": 8,
                  "enable_cleanup": False, "material_source": "material_archive", "material_backing_material_index": 0}
        preview = client.post("/api/convert/preview", files={"image": _png_upload_from_fixture()},
            data={**common, "selected_materials": json.dumps(_MATERIALS), "material_layer_count": 8,
                  "material_layer_height_mm": step})
        assert preview.status_code == 200, preview.text
        sid = preview.json()["session_id"]
        region = client.post("/api/convert/region-detect", json={"session_id": sid, "x": 1, "y": 1})
        assert region.status_code == 200, region.text
        region_id = region.json()["region_id"]
        recipe = {"region_id": region_id, "recipe": [1, 2] * 5, "layer_order": "Top2Bottom"}
        edit = client.post("/api/convert/apply-recipe-override", json={
            "session_id": sid, "region_ids": [region_id], "recipe": recipe["recipe"],
            "layer_order": "Top2Bottom", "color_layers": 10, "layer_height_mm": step,
        })
        assert edit.status_code == 200, edit.text
        assert store.get(sid)["recipe_overrides"][-1]["recipe"] == recipe["recipe"]
        total = round(11 * step, 2)
        params = {**common, "lut_name": "__material_archive__", "layer_height_mm": step, "color_layers": 10,
                  "spacer_thick": 0.32, "enable_relief": True, "heightmap_max_height": total,
                  "structure_mode": "Single-sided", "recipe_overrides": [recipe],
                  "color_height_map": {row["matched_hex"]: total for row in preview.json()["palette"]}}
        downloads = []
        for mode in ("color", "heightmap"):
            if mode == "heightmap":
                uploaded = client.post("/api/convert/upload-heightmap", files={"heightmap": _png_upload_from_fixture()},
                                       data={"session_id": sid, "max_relief_height": total})
                assert uploaded.status_code == 200, uploaded.text
            generated = client.post("/api/convert/generate", json={"session_id": sid, "params": {**params, "height_mode": mode}})
            assert generated.status_code == 200, generated.text
            url = generated.json()["download_url"]
            download = client.get(url)
            assert download.status_code == 200
            assert "_Lumina_" in download.headers["content-disposition"]
            downloads.append((url, download.content, download.headers["content-disposition"]))
        assert downloads[0][0] != downloads[1][0]
        assert downloads[0][2] == downloads[1][2]
        assert client.post("/api/session/close", json={"session_id": sid}).status_code == 200
        for url, original_bytes, _ in downloads:
            response = client.get(url)
            assert response.status_code == 200
            assert response.content == original_bytes
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                assert archive.testzip() is None and "3D/3dmodel.model" in archive.namelist()
    finally:
        registry.clear_all()
        store.clear_all(registry=registry)
        client.close()


@pytest.mark.parametrize("backing,index", [(None, 0), ("red", 0), ("blue", 1), ("white", 2)])
def test_embedded_backing_preview_to_download(backing: str | None, index: int) -> None:
    from core.projects.materials import pack_material_source

    archive = pack_material_source(["red", "blue", "white"], materials_dir=str(_FIXTURE_MATERIALS))
    app = create_app()
    store, registry, pool = SessionStore(ttl=1800), FileRegistry(), _InlineWorkerPool()
    pool.max_workers = 1
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    app.dependency_overrides[get_worker_pool] = lambda: pool
    client = TestClient(app)
    params = {
        "material_source": "material_archive", "selected_materials": ["red", "blue"],
        "material_layer_height_mm": 0.08, "material_dynamic_layer_count_enabled": True,
        "material_min_layer_count": 5, "material_max_layer_count": 7,
    }
    if backing:
        params["material_backing_material_index"] = index
    if index == 2:
        params["material_backing_material_dir_name"] = backing
    files = {"project_materials": ("materials.zip", archive)}
    try:
        response = client.post("/api/convert/prepare-material-catalog", files=files, data=params)
        assert response.status_code == 200, response.text
        response = client.post("/api/convert/preview", files={**files, "image": _png_upload_from_fixture()},
                               data={**params, "target_width_mm": 10, "modeling_mode": "high-fidelity"})
        assert response.status_code == 200, response.text
        preview = response.json()
        sid = preview["session_id"]
        session = store.get(sid)
        assert session["selected_materials"] == ["red", "blue"]
        assert session["material_backing_material_index"] == index
        recipes = preview["material_dynamic_recipes"]
        assert recipes
        for item in recipes:
            assert set(item["actual_recipe_top_to_bottom"]) <= {0, 1}
            assert item["print_recipe_top_to_bottom"][item["actual_layer_count"]:] == [index] * item["padding_layer_count"]
        if index == 2:
            replacement = client.post("/api/convert/replace-color", json={
                "session_id": sid, "selected_color": _hex(recipes[0]["matched_srgb"]), "replacement_color": "#787878",
            })
            assert replacement.status_code == 200, replacement.text
            assert all(set(item["actual_recipe_top_to_bottom"]) <= {0, 1}
                       for item in replacement.json()["material_dynamic_recipes"])
        response = client.post("/api/convert/generate", json={"session_id": sid, "params": {
            **params, "lut_name": "__material_archive__", "target_width_mm": 10,
            "modeling_mode": "high-fidelity", "color_layers": 7, "layer_height_mm": 0.08,
        }})
        assert response.status_code == 200, response.text
        download = client.get(response.json()["download_url"])
        assert download.status_code == 200
        with zipfile.ZipFile(io.BytesIO(download.content)) as model:
            assert model.testzip() is None
            assert "3D/3dmodel.model" in model.namelist()
        if index == 2:
            batch = client.post("/api/convert/batch", files={**files, "images": _png_upload_from_fixture()},
                                data={**params, "material_dynamic_layer_count_enabled": False,
                                      "material_layer_count": 5, "target_width_mm": 10,
                                      "modeling_mode": "high-fidelity", "printer_id": "bambu-x1c"})
            assert batch.status_code == 200, batch.text
            assert batch.json()["results"][0]["status"] == "success", batch.text
            with zipfile.ZipFile(io.BytesIO(client.get(batch.json()["download_url"]).content)) as model:
                assert b"fixture-white" in model.read("Metadata/model_settings.config")
    finally:
        client.close()
        store.clear_all()
        registry.clear_all()
        app.dependency_overrides.clear()


@pytest.mark.parametrize("dynamic", [False, True], ids=["virtual-black", "petg-preflight"])
def test_independent_backing_after_library_removal(tmp_path, dynamic):
    import shutil
    from xml.etree import ElementTree
    from core.projects.materials import pack_material_source

    library = tmp_path / "library"
    shutil.copytree(_FIXTURE_MATERIALS, library)
    if dynamic:
        white = library / "white/material.json"
        white.write_text(json.dumps({**json.loads(white.read_text()), "material_type": "PETG"}))
    archive = pack_material_source(["red", "blue", "white"], materials_dir=str(library))
    missing = pack_material_source(["red", "blue"], materials_dir=str(library))
    shutil.rmtree(library)
    app = create_app()
    store, registry, pool = SessionStore(ttl=1800), FileRegistry(), _InlineWorkerPool()
    pool.max_workers = 1
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    app.dependency_overrides[get_worker_pool] = lambda: pool
    client = TestClient(app)
    params = {
        "material_source": "material_archive", "selected_materials": ["red", "blue"],
        "material_layer_height_mm": 0.08, "material_dynamic_layer_count_enabled": dynamic,
        "material_min_layer_count": 5, "material_max_layer_count": 7, "material_layer_count": 5,
        "material_backing_material_index": 2, "material_backing_material_dir_name": "white",
        "target_width_mm": 10, "modeling_mode": "high-fidelity", "printer_id": "bambu-x1c",
        "color_layers": 7 if dynamic else 5, "layer_height_mm": 0.08, "structure_mode": "Single-sided",
        "lut_name": "__material_archive__",
    }

    def preview():
        upload = _png_upload_from_fixture()
        if not dynamic:
            # The light gray band now matches pure red in CAM16-UCS. Use the
            # predicted RGB of a mixed five-layer recipe to exercise both
            # physical filaments after the two darker bands become virtual.
            with Image.open(upload[1]) as image:
                image.paste((99, 78, 101), (0, 2, image.width, 3))
                buffer = io.BytesIO()
                image.save(buffer, format="PNG")
            buffer.seek(0)
            upload = (upload[0], buffer, upload[2])
        response = client.post("/api/convert/preview", data=params, files={
            "image": upload, "project_materials": ("materials.zip", archive),
        })
        assert response.status_code == 200, response.text
        return response.json()["session_id"]

    def project_preflight(data):
        return client.post("/api/convert/project-export-materials", data={"request_json": json.dumps({"params": params})},
                           files={"project_materials": ("materials.zip", data)})

    try:
        sid = preview()
        if dynamic:
            error = project_preflight(missing)
            assert error.status_code == 422
            assert error.json()["detail"] == {"stage": "project_material", "code": "material_not_in_project"}
            project = project_preflight(archive)
            assert project.status_code == 200, project.text
            session = client.post("/api/convert/export-materials", json={"session_id": sid, "params": params})
            assert session.status_code == 200, session.text
            assert project.json()["materials"] == session.json()["materials"]
            backing = session.json()["materials"][2]
            assert backing["material_type"] == "PETG"
            first = backing["profiles"][0]
            assert first["available"] and first["material_type"] == "PETG"
            params["native_filament_profiles"] = {backing["name"]: first["name"]}
        else:
            virtuals = [{"name": "Black", "hex": "#111111"}]
            recipe = {"session_id": sid, "recipe": [2] * 5, "virtual_materials": virtuals,
                      "layer_order": "Top2Bottom", "color_layers": 5, "layer_height_mm": 0.08}
            prediction = client.post("/api/convert/predict-recipe", json=recipe)
            assert prediction.json()["rgb"] == [17, 17, 17]
            region = client.post("/api/convert/region-detect", json={"session_id": sid, "x": 1, "y": 1})
            applied = client.post("/api/convert/apply-recipe-override", json={
                **recipe, "region_ids": [region.json()["region_id"]],
            })
            assert applied.status_code == 200, applied.text
            names = ["fixture-red", "fixture-blue", "fixture-white", "Black"]
            before = hydrate_preview_cache(store.get(sid)["preview_cache"])
            from api.recipe_override_resolution import _recover_virtual_materials_from_preview_cache

            assert _recover_virtual_materials_from_preview_cache(store.get(sid), [2] * 5) == virtuals
            assert before["slot_names"] == names
            assert np.count_nonzero(np.all(before["material_matrix"] == 3, axis=2)) == 3300
            saved = client.get(f"/api/convert/editor-project/{sid}")
            assert saved.status_code == 200, saved.text
            sid = preview()
            restored = client.post(f"/api/convert/editor-project/{sid}/restore", data={"operation_id": "restore"},
                                   files={"file": ("checkpoint", saved.content)})
            assert restored.status_code == 200, restored.text
            after = hydrate_preview_cache(store.get(sid)["preview_cache"])
            assert after["slot_names"] == names
            np.testing.assert_array_equal(before["material_matrix"], after["material_matrix"])
            region = client.post("/api/convert/region-detect", json={"session_id": sid, "x": 1, "y": 1})
            sampled = client.post("/api/convert/region-recipe", json={
                "session_id": sid, "region_ids": [region.json()["region_id"]], "layer_order": "Top2Bottom",
            }).json()["recipes"][0]
            assert sampled["recipe"] == [2] * 5 and sampled["virtual_materials"] == virtuals

        response = client.post("/api/convert/generate", json={"session_id": sid, "params": params})
        assert response.status_code == 200, response.text
        download = client.get(response.json()["download_url"])
        assert download.status_code == 200
        with zipfile.ZipFile(io.BytesIO(download.content)) as model:
            assert model.testzip() is None
            settings = json.loads(model.read("Metadata/project_settings.config"))
            if dynamic:
                assert settings["filament_type"] == ["PLA", "PLA", "PETG"]
                assert settings["filament_settings_id"][2] == first["name"]
                return
            assert settings["filament_colour"] == ["#BE444C", "#33539A", "#DBE0E5", "#111111"]
            parts = ElementTree.fromstring(model.read("Metadata/model_settings.config")).findall(".//part")
            mesh = ElementTree.fromstring(model.read("3D/Objects/object_1.model"))
            bounds = {}
            for part in parts:
                meta = {entry.get("key"): entry.get("value") for entry in part.findall("metadata")}
                assert names[int(meta["extruder"]) - 1] == meta["name"]
                obj = mesh.find(f".//{{*}}object[@id='{part.get('id')}']")
                xyz = np.array([[float(v.get(axis)) for axis in "xyz"] for v in obj.findall(".//{*}vertex")])
                bounds[meta["name"]] = (*np.ptp(xyz[:, :2], axis=0), xyz[:, 2].min(), xyz[:, 2].max())
            assert set(bounds) == set(names)
            assert bounds["fixture-white"] == pytest.approx((10, 5, .4, 1.6), abs=1e-5)
            assert bounds["Black"] == pytest.approx((10, 3.3, 0, .4), abs=1e-5)
    finally:
        client.close()
        store.clear_all()
        registry.clear_all()
        app.dependency_overrides.clear()
