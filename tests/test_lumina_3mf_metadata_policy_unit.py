"""Unit and end-to-end policy/denial propagation regressions for Lumina 3MF metadata v2 (R11).

Covers the 3 Astra 6.3 R10 P0 findings:
1. Invalid explicit revision_id (leading/trailing/both whitespace) must never eject a valid
   (or whitespace-padded) material_id from cross-directory/cross-revision monotonic denial
   aggregation at load time or pre-write live refresh.
2. First-time registry download install (``catalog`` path) must preserve and monotonically
   merge catalog policy/denial flags (``allow_3mf_profile_export=False``, ``visibility="private"``,
   ``channel="private"``, ``public=False``, ``profile_export_denied=True``) identically to
   ``registry_adopted``.
3. Registry refresh hitting an already-installed revision (skipping download) must
   monotonically sync remote catalog policy tightening into both ``installed`` and
   ``revisions`` in ``_sync/index.json``, never whitewashing already-denied records, and
   leaving pure public unchanged refreshes unaffected.
"""

from __future__ import annotations

import errno
import hashlib
import inspect
import io
import json
import shutil
import threading
import zipfile
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient
from PIL import Image

from api.app import app
from api.dependencies import get_worker_pool
from core import material_lut_provider as provider
from core.lumina_3mf_metadata import (
    MaterialExportIdentity,
    read_lumina_materials_from_3mf_bytes,
)
from core.material_lut_synthesis import (
    build_material_export_identities,
    load_material_params,
    refresh_material_export_identity_live,
)
from core.single_stage import (
    material_files,
    material_library,
    material_package,
    material_registry_client,
    material_sync,
)
from core.single_stage.material_registry_client import (
    install_material_registry_package,
    refresh_material_sync_from_registry,
)
from utils.bambu_3mf_writer import export_scene_with_bambu_metadata


def _write_test_material_archive(
    root: Path,
    directory_name: str,
    *,
    material_name: str,
    e_vec: list[float] | None = None,
    k_vec: list[float] | None = None,
    white_c0: list[float] | None = None,
    black_c0: list[float] | None = None,
    extra_archive_fields: dict[str, Any] | None = None,
) -> Path:
    material_dir = root / directory_name
    material_dir.mkdir(parents=True, exist_ok=True)
    archive: dict[str, Any] = {
        "schema_version": 1,
        "material_name": material_name,
        "brand": "R11TestBrand",
        "material_type": "PLA",
        "stage_a_params_file": "stage_A_parameters.json",
    }
    if extra_archive_fields:
        archive.update(extra_archive_fields)
    (material_dir / "material.json").write_text(
        json.dumps(archive, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    stage_a: dict[str, Any] = {
        "parameters": {
            "channels": [
                {
                    "E": e_vec if e_vec is not None else [0.8, 0.15, 0.1],
                    "k": k_vec if k_vec is not None else [12.0, 40.0, 50.0],
                }
            ],
            "substrates": [
                {"substrate_id": "white", "C0": white_c0 if white_c0 is not None else [0.95, 0.95, 0.95]},
                {"substrate_id": "black", "C0": black_c0 if black_c0 is not None else [0.02, 0.02, 0.02]},
            ],
        }
    }
    (material_dir / "stage_A_parameters.json").write_text(
        json.dumps(stage_a, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return material_dir


def _make_simple_scene(slot_names: list[str]) -> trimesh.Scene:
    scene = trimesh.Scene()
    for idx, name in enumerate(slot_names):
        mesh = trimesh.creation.box(extents=(2.0, 2.0, 0.4))
        mesh.apply_translation((idx * 3.0, 0.0, 0.0))
        scene.add_geometry(mesh, node_name=name, geom_name=name)
    return scene


def _run_http_preview_generate_download(
    monkeypatch: pytest.MonkeyPatch,
    lib: Path,
    selected_materials: list[str],
) -> Any:
    class _InlinePool:
        async def submit(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
            return fn(*args, **kwargs)

        async def submit_timed(self, fn: Any, *args: Any, **kwargs: Any) -> tuple[Any, dict[str, float]]:
            return fn(*args, **kwargs), {"worker_pool_wait_ms": 0.0, "worker_exec_ms": 0.0}

    img_buf = io.BytesIO()
    Image.new("RGB", (16, 16), (220, 40, 30)).save(img_buf, format="PNG")
    img_bytes = img_buf.getvalue()

    provider.clear_memo_caches()
    monkeypatch.setattr("config.MATERIALS_DIR", str(lib))
    monkeypatch.setattr("core.material_lut_synthesis.MATERIALS_DIR", str(lib))
    monkeypatch.setattr("core.material_lut_provider.MATERIALS_DIR", str(lib))
    monkeypatch.setattr("core.single_stage.material_files.MATERIALS_DIR", str(lib))
    inline_pool = _InlinePool()
    app.dependency_overrides[get_worker_pool] = lambda: inline_pool
    try:
        client = TestClient(app)
        prev_resp = client.post(
            "/api/convert/preview",
            files={"image": ("r11_policy.png", img_bytes, "image/png")},
            data={
                "material_source": "material_archive",
                "selected_materials": json.dumps(selected_materials),
                "target_width_mm": "10",
                "material_layer_count": "5",
                "material_layer_height_mm": "0.08",
                "color_mode": "4-Color",
                "modeling_mode": "high-fidelity",
            },
        )
        assert prev_resp.status_code == 200, prev_resp.text
        gen_resp = client.post(
            "/api/convert/generate",
            json={
                "session_id": prev_resp.json()["session_id"],
                "params": {
                    "lut_name": "__material_archive__",
                    "target_width_mm": 10.0,
                    "spacer_thick": 0.4,
                    "structure_mode": "Single-sided",
                    "color_mode": "4-Color (CMYW)",
                    "modeling_mode": "high-fidelity",
                },
            },
        )
        assert gen_resp.status_code == 200, gen_resp.text
        dl_resp = client.get(gen_resp.json()["download_url"])
        assert dl_resp.status_code == 200
        parsed = read_lumina_materials_from_3mf_bytes(dl_resp.content)
        assert parsed is not None and parsed.document is not None
        return parsed.document
    finally:
        app.dependency_overrides.pop(get_worker_pool, None)
        provider.clear_memo_caches()


def _build_seed_style_public_package(
    tmp_path: Path,
    *,
    dir_name: str = "BrandMango/PLA_AC2010_Mango",
    material_name: str = "PLA AC2010 Mango",
    material_id: str = "mat_mango_seed",
    revision_id: str = "rev_mango_v1",
) -> tuple[bytes, str, str, dict[str, Any]]:
    """Build a valid versioned material bundle ZIP matching public seed bundle format."""
    src_root = tmp_path / f"src_{material_id}_{revision_id}"
    _write_test_material_archive(
        src_root,
        dir_name,
        material_name=material_name,
        e_vec=[0.85, 0.62, 0.12],
        k_vec=[10.0, 18.0, 48.0],
        white_c0=[0.96, 0.96, 0.96],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={
            "material_id": material_id,
            "revision_id": revision_id,
        },
    )
    export_res = material_library.export_saved_stage_a_material_archives(
        directory_names=[dir_name],
        materials_dir=str(src_root),
    )
    zip_path = Path(export_res.archive_path)
    manifest_name = material_package._MATERIAL_BUNDLE_MANIFEST_FILENAME
    repacked = io.BytesIO()
    with zipfile.ZipFile(zip_path, "r") as zin, zipfile.ZipFile(
        repacked, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        bundle_manifest = json.loads(zin.read(manifest_name).decode("utf-8"))
        bundle_manifest["packages"][0]["channel"] = "official"
        bundle_manifest["packages"][0]["visibility"] = "public"
        for item in zin.infolist():
            if item.filename == manifest_name:
                zout.writestr(
                    manifest_name,
                    json.dumps(bundle_manifest, ensure_ascii=False, indent=2),
                )
            else:
                zout.writestr(item, zin.read(item.filename))
    zip_bytes = repacked.getvalue()
    pkg_sha = hashlib.sha256(zip_bytes).hexdigest()
    pkg_manifest = bundle_manifest["packages"][0]
    actual_mat_id = str(pkg_manifest["material_id"])
    actual_rev_id = str(pkg_manifest["revision_id"])
    content_hash = str(pkg_manifest["content_hash"])
    actual_dir = str(pkg_manifest["local_directory"])
    catalog_entry: dict[str, Any] = {
        "material_id": actual_mat_id,
        "revision_id": actual_rev_id,
        "content_hash": content_hash,
        "channel": "official",
        "local_directory": actual_dir,
        "display": {"brand": "R11TestBrand", "material_name": material_name},
        "package_url": f"/v1/packages/{actual_mat_id}_{actual_rev_id}.zip",
        "package_sha256": pkg_sha,
    }
    return zip_bytes, pkg_sha, content_hash, catalog_entry


# ---------------------------------------------------------------------------
# R10 P0-1: Invalid revision_id must never eject valid material_id from
# cross-directory monotonic denial aggregation (HTTP x3 + writer False/True x6)
# ---------------------------------------------------------------------------


def test_r11_p0_1_invalid_revision_id_keeps_valid_material_id_for_denial_aggregation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for label, raw_rev_id in (
        ("leading_space", " rev_red"),
        ("trailing_space", "rev_red "),
        ("both_spaces", " rev_red "),
    ):
        lib = tmp_path / f"r11_p01_{label}"
        _write_test_material_archive(
            lib,
            "red",
            material_name="R11 P01 Red",
            e_vec=[0.8, 0.15, 0.1],
            k_vec=[12.0, 40.0, 50.0],
            white_c0=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={
                "material_id": "mat_red",
                "revision_id": raw_rev_id,
                "public": True,
                "allow_3mf_profile_export": True,
            },
        )
        _write_test_material_archive(
            lib,
            "old_red",
            material_name="R11 P01 Red",
            e_vec=[0.8, 0.15, 0.1],
            k_vec=[12.0, 40.0, 50.0],
            white_c0=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={
                "material_id": "mat_red",
                "revision_id": "rev_red",
                "public": True,
                "allow_3mf_profile_export": True,
            },
        )
        _write_test_material_archive(
            lib,
            "white",
            material_name="R11 P01 White",
            e_vec=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={
                "material_id": "mat_white",
                "revision_id": "rev_white",
                "public": True,
                "allow_3mf_profile_export": True,
            },
        )
        old_red_hash = material_package._local_material_content_hash(
            lib / "old_red",
            json.loads((lib / "old_red" / "material.json").read_text(encoding="utf-8")),
        )
        red_hash = material_package._local_material_content_hash(
            lib / "red",
            json.loads((lib / "red" / "material.json").read_text(encoding="utf-8")),
        )
        assert old_red_hash is not None and red_hash is not None

        # Adopt private revision on old_red via real MockTransport refresh.
        def _adopt_private_old_red(
            request: httpx.Request,
            rhash: str = old_red_hash,
        ) -> httpx.Response:
            if request.url.path == "/v1/materials/catalog":
                return httpx.Response(
                    200,
                    json={
                        "schema_version": "1.0",
                        "materials": [
                            {
                                "material_id": "mat_red",
                                "revision_id": "rev_private_old",
                                "content_hash": rhash,
                                "channel": "private",
                                "visibility": "private",
                                "local_directory": "old_red",
                                "display": {"material_name": "R11 P01 Red"},
                                "package_url": "/v1/packages/rev_private_old.zip",
                                "package_sha256": "a" * 64,
                            }
                        ],
                    },
                )
            return httpx.Response(404)

        res = refresh_material_sync_from_registry(
            registry_url="https://registry.test/v1",
            materials_dir=str(lib),
            transport=httpx.MockTransport(_adopt_private_old_red),
        )
        assert res["failed_count"] == 0

        # 1. Load-time check: red MUST be denied AND still omit invalid ref.
        loaded_red = load_material_params("red", materials_dir=str(lib))
        loaded_white = load_material_params("white", materials_dir=str(lib))
        assert loaded_red.export_identity is not None
        assert loaded_red.export_identity.material_id is None
        assert loaded_red.export_identity.revision_id is None
        assert loaded_red.export_identity.profile_export_denied is True
        assert loaded_red.export_identity.allow_profile_export is False

        # 2. Pre-write live check on synthetic permissive identity (material_id=None)
        # MUST read live material.json policy_material_ids ("mat_red") and flip to denied.
        synth_permissive = MaterialExportIdentity(
            material_id=None,
            revision_id=None,
            content_hash=red_hash,
            profile=loaded_red.export_identity.profile,
            display_label="R11 P01 Red",
            allow_profile_export=True,
            profile_export_denied=False,
            source_slot_key="red",
        )
        refreshed = refresh_material_export_identity_live(
            synth_permissive,
            materials_dir=str(lib),
        )
        assert refreshed.profile_export_denied is True
        assert refreshed.allow_profile_export is False
        assert refreshed.profile is None
        assert refreshed.material_id is None
        assert refreshed.revision_id is None

        # 3. Direct writer with BOTH include_private_material_profiles=False and True (6 total).
        monkeypatch.setattr("core.material_lut_synthesis.MATERIALS_DIR", str(lib))
        slot_names = [loaded_red.name, loaded_white.name]
        export_ids = build_material_export_identities(
            slot_names,
            [loaded_red, loaded_white],
        )
        for include_private in (False, True):
            out_path = tmp_path / f"writer_{label}_{include_private}.3mf"
            export_scene_with_bambu_metadata(
                scene=_make_simple_scene(slot_names),
                output_path=str(out_path),
                slot_names=slot_names,
                preview_colors={0: [220, 40, 30, 255], 1: [245, 245, 245, 255]},
                project_slot_names=slot_names,
                material_export_identities=export_ids,
                include_private_material_profiles=include_private,
            )
            parsed_w = read_lumina_materials_from_3mf_bytes(out_path.read_bytes())
            assert parsed_w is not None and parsed_w.document is not None
            slots_w = {s.slot_1based: s for s in parsed_w.document.slots}
            # Slot 1 (red) has neither valid ref nor profile, so it is omitted or has both None.
            if 1 in slots_w:
                assert slots_w[1].ref is None
                assert slots_w[1].profile is None
            assert 2 in slots_w and slots_w[2].ref is not None

        # 4. Full HTTP TestClient preview/generate/download (3 total).
        doc_http = _run_http_preview_generate_download(monkeypatch, lib, ["red", "white"])
        slots_h = {s.slot_1based: s for s in doc_http.slots}
        if 1 in slots_h:
            assert slots_h[1].ref is None
            assert slots_h[1].profile is None
        assert 2 in slots_h and slots_h[2].ref is not None


# ---------------------------------------------------------------------------
# R10 P0-2: First-time download install (catalog) vs registry_adopted parity
# ---------------------------------------------------------------------------


def test_r11_p0_2_catalog_first_download_preserves_denial_flags_identically_to_adopted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    zip_bytes, pkg_sha, content_hash, base_entry = _build_seed_style_public_package(tmp_path)
    dir_name = base_entry["local_directory"]
    mat_id = base_entry["material_id"]
    rev_id = base_entry["revision_id"]

    denied_catalog_entry = {
        **base_entry,
        "allow_3mf_profile_export": False,
    }

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/materials/catalog":
            return httpx.Response(
                200,
                json={"schema_version": "1.0", "materials": [denied_catalog_entry]},
            )
        if request.url.path == base_entry["package_url"]:
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    # Path A: First-time download install ("catalog").
    lib_catalog = tmp_path / "r11_p02_catalog"
    _write_test_material_archive(
        lib_catalog,
        "white",
        material_name="R11 P02 White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
    )
    res_cat = refresh_material_sync_from_registry(
        registry_url="https://registry.test/v1",
        materials_dir=str(lib_catalog),
        transport=httpx.MockTransport(_mock_handler),
    )
    assert res_cat["failed_count"] == 0
    assert res_cat["installed_count"] == 1

    # Path B: Local same-content adoption ("registry_adopted").
    lib_adopted = tmp_path / "r11_p02_adopted"
    shutil.copytree(lib_catalog / dir_name, lib_adopted / dir_name)
    _write_test_material_archive(
        lib_adopted,
        "white",
        material_name="R11 P02 White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
    )
    res_adopt = refresh_material_sync_from_registry(
        registry_url="https://registry.test/v1",
        materials_dir=str(lib_adopted),
        transport=httpx.MockTransport(_mock_handler),
    )
    assert res_adopt["failed_count"] == 0
    assert res_adopt["skipped_count"] == 1

    # Path C: Single-package install_material_registry_package with policy forwarding.
    lib_single = tmp_path / "r11_p02_single"
    _write_test_material_archive(
        lib_single,
        "white",
        material_name="R11 P02 White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
    )
    res_single = install_material_registry_package(
        package_url=base_entry["package_url"],
        package_sha256=pkg_sha,
        material_id=mat_id,
        revision_id=rev_id,
        registry_url="https://registry.test/v1",
        materials_dir=str(lib_single),
        transport=httpx.MockTransport(_mock_handler),
        display=base_entry["display"],
        channel="official",
        policy={"allow_3mf_profile_export": False},
    )
    assert res_single["installed_count"] == 1

    for expected_source, lib in (
        ("catalog", lib_catalog),
        ("registry_adopted", lib_adopted),
        ("catalog", lib_single),
    ):
        sync_idx = json.loads((lib / "_sync" / "index.json").read_text(encoding="utf-8"))
        inst_entry = sync_idx["installed"][mat_id]
        rev_entry = sync_idx["revisions"][mat_id][rev_id]
        assert inst_entry["source"] == expected_source
        assert inst_entry.get("allow_3mf_profile_export") is False
        assert rev_entry.get("allow_3mf_profile_export") is False

        loaded = load_material_params(dir_name, materials_dir=str(lib))
        assert loaded.export_identity is not None
        assert loaded.export_identity.material_id == mat_id
        assert loaded.export_identity.revision_id == rev_id
        assert loaded.export_identity.profile_export_denied is True
        assert loaded.export_identity.allow_profile_export is False

        doc = _run_http_preview_generate_download(monkeypatch, lib, [dir_name, "white"])
        slots = {s.slot_1based: s for s in doc.slots}
        assert 1 in slots
        assert slots[1].ref is not None
        assert slots[1].ref.material_id == mat_id
        assert slots[1].ref.revision_id == rev_id
        assert slots[1].profile is None


# ---------------------------------------------------------------------------
# R10 P0-3: Already-installed same revision skips download BUT syncs remote
# policy tightening monotonically, without breaking pure public refreshes
# ---------------------------------------------------------------------------


def test_r11_p0_3_installed_same_revision_syncs_remote_policy_tightening_monotonically(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    zip_bytes, pkg_sha, content_hash, base_entry = _build_seed_style_public_package(
        tmp_path,
        dir_name="BrandMango/PLA_AC2010_Tighten",
        material_name="PLA AC2010 Tighten",
        material_id="mat_mango_tighten",
        revision_id="rev_mango_tighten_v1",
    )
    dir_name = base_entry["local_directory"]
    mat_id = base_entry["material_id"]
    rev_id = base_entry["revision_id"]

    tightening_cases = (
        ("deny_export_flag", {"allow_3mf_profile_export": False}),
        ("visibility_private", {"visibility": "private"}),
        ("dual_private", {"channel": "private", "visibility": "private"}),
    )

    for case_name, tightened_fields in tightening_cases:
        lib = tmp_path / f"r11_p03_{case_name}"
        _write_test_material_archive(
            lib,
            "white",
            material_name="R11 P03 White",
            e_vec=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
        )

        # Step 1: Initial public catalog install.
        def _public_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/materials/catalog":
                return httpx.Response(
                    200,
                    json={"schema_version": "1.0", "materials": [dict(base_entry)]},
                )
            if request.url.path == base_entry["package_url"]:
                return httpx.Response(200, content=zip_bytes)
            return httpx.Response(404)

        res1 = refresh_material_sync_from_registry(
            registry_url="https://registry.test/v1",
            materials_dir=str(lib),
            transport=httpx.MockTransport(_public_handler),
        )
        assert res1["failed_count"] == 0
        assert res1["installed_count"] == 1

        # Confirm initially public -> allows profile export.
        loaded_before = load_material_params(dir_name, materials_dir=str(lib))
        assert loaded_before.export_identity is not None
        assert loaded_before.export_identity.allow_profile_export is True
        assert loaded_before.export_identity.profile_export_denied is False

        # Step 2: Second refresh with SAME (material_id, revision_id, content_hash, package_sha256)
        # but tightened policy. Download endpoint is intentionally 404 to prove skip path ran.
        tightened_entry = {**base_entry, **tightened_fields}

        def _tightened_handler(
            request: httpx.Request,
            entry_payload: dict[str, Any] = tightened_entry,
        ) -> httpx.Response:
            if request.url.path == "/v1/materials/catalog":
                return httpx.Response(
                    200,
                    json={"schema_version": "1.0", "materials": [entry_payload]},
                )
            return httpx.Response(404)

        res2 = refresh_material_sync_from_registry(
            registry_url="https://registry.test/v1",
            materials_dir=str(lib),
            transport=httpx.MockTransport(_tightened_handler),
        )
        assert res2["failed_count"] == 0
        assert res2["checked_count"] == 1
        assert res2["skipped_count"] == 1

        sync_idx = json.loads((lib / "_sync" / "index.json").read_text(encoding="utf-8"))
        inst_entry = sync_idx["installed"][mat_id]
        rev_entry = sync_idx["revisions"][mat_id][rev_id]
        for key, expected_val in tightened_fields.items():
            assert inst_entry.get(key) == expected_val
            assert rev_entry.get(key) == expected_val

        # Load-time and pre-write live check must both deny now.
        loaded_after = load_material_params(dir_name, materials_dir=str(lib))
        assert loaded_after.export_identity is not None
        assert loaded_after.export_identity.profile_export_denied is True
        assert loaded_after.export_identity.allow_profile_export is False

        refreshed_live = refresh_material_export_identity_live(
            loaded_before.export_identity,
            materials_dir=str(lib),
        )
        assert refreshed_live.profile_export_denied is True
        assert refreshed_live.allow_profile_export is False
        assert refreshed_live.profile is None

        # HTTP preview/generate/download: 200, slot 1 has ref only, NO profile.
        doc = _run_http_preview_generate_download(monkeypatch, lib, [dir_name, "white"])
        slots = {s.slot_1based: s for s in doc.slots}
        assert 1 in slots
        assert slots[1].ref is not None
        assert slots[1].ref.material_id == mat_id
        assert slots[1].ref.revision_id == rev_id
        assert slots[1].profile is None

        # Step 3: Monotonicity check — a subsequent relaxed/public response for the same
        # revision MUST NOT whitewash the denial back to allowed!
        relaxed_entry = {
            **base_entry,
            "channel": "official",
            "visibility": "public",
            "public": True,
            "allow_3mf_profile_export": True,
        }

        def _relaxed_handler(
            request: httpx.Request,
            entry_payload: dict[str, Any] = relaxed_entry,
        ) -> httpx.Response:
            if request.url.path == "/v1/materials/catalog":
                return httpx.Response(
                    200,
                    json={"schema_version": "1.0", "materials": [entry_payload]},
                )
            return httpx.Response(404)

        res3 = refresh_material_sync_from_registry(
            registry_url="https://registry.test/v1",
            materials_dir=str(lib),
            transport=httpx.MockTransport(_relaxed_handler),
        )
        assert res3["failed_count"] == 0
        loaded_still_denied = load_material_params(dir_name, materials_dir=str(lib))
        assert loaded_still_denied.export_identity is not None
        assert loaded_still_denied.export_identity.profile_export_denied is True
        assert loaded_still_denied.export_identity.allow_profile_export is False

    # Pure public unchanged refresh control: must NOT harm normal public materials.
    pub_lib = tmp_path / "r11_p03_pure_public_control"
    _write_test_material_archive(
        pub_lib,
        "white",
        material_name="R11 P03 Public White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
    )

    def _pure_public_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/materials/catalog":
            return httpx.Response(
                200,
                json={"schema_version": "1.0", "materials": [dict(base_entry)]},
            )
        if request.url.path == base_entry["package_url"]:
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    r_pub1 = refresh_material_sync_from_registry(
        registry_url="https://registry.test/v1",
        materials_dir=str(pub_lib),
        transport=httpx.MockTransport(_pure_public_handler),
    )
    assert r_pub1["failed_count"] == 0 and r_pub1["installed_count"] == 1

    r_pub2 = refresh_material_sync_from_registry(
        registry_url="https://registry.test/v1",
        materials_dir=str(pub_lib),
        transport=httpx.MockTransport(_pure_public_handler),
    )
    assert r_pub2["failed_count"] == 0 and r_pub2["skipped_count"] == 1

    loaded_pub = load_material_params(dir_name, materials_dir=str(pub_lib))
    assert loaded_pub.export_identity is not None
    assert loaded_pub.export_identity.profile_export_denied is False
    assert loaded_pub.export_identity.allow_profile_export is True

    doc_pub = _run_http_preview_generate_download(monkeypatch, pub_lib, [dir_name, "white"])
    slots_pub = {s.slot_1based: s for s in doc_pub.slots}
    assert 1 in slots_pub
    assert slots_pub[1].ref is not None
    assert slots_pub[1].ref.material_id == mat_id
    assert slots_pub[1].ref.revision_id == rev_id
    assert slots_pub[1].profile is not None


def test_r12_p0_1_refresh_vs_install_concurrency_syncs_policy_and_guards_etag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R11 P0-1a & P0-1b: Concurrent public install + tightened refresh (racing at catalog wait
    or package download wait) must monotonically persist denial flags on every skip branch,
    keep denial across subsequent 304 conditional refreshes, and omit 3MF profile on download.
    """
    zip_bytes, pkg_sha, _content_hash, base_entry = _build_seed_style_public_package(tmp_path)
    dir_name = base_entry["local_directory"]
    mat_id = base_entry["material_id"]
    rev_id = base_entry["revision_id"]
    tightened_entry: dict[str, Any] = {
        **base_entry,
        "allow_3mf_profile_export": False,
    }

    for timing_case in ("catalog_wait", "download_wait"):
        lib = tmp_path / f"r12_p01_{timing_case}"
        _write_test_material_archive(
            lib,
            "white",
            material_name="R12 P01 White",
            e_vec=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
        )

        install_in_download = threading.Event()
        release_install_download = threading.Event()
        refresh_at_barrier = threading.Event()
        release_refresh_barrier = threading.Event()
        etag_value = f'"r12-{timing_case}-tight"'

        def _install_transport_handler(
            request: httpx.Request,
            in_dl: threading.Event = install_in_download,
            rel_dl: threading.Event = release_install_download,
        ) -> httpx.Response:
            if request.url.path == base_entry["package_url"]:
                in_dl.set()
                assert rel_dl.wait(timeout=10.0), "Timed out waiting to release install download"
                return httpx.Response(200, content=zip_bytes)
            return httpx.Response(404)

        def _refresh_transport_handler(
            request: httpx.Request,
            mode: str = timing_case,
            at_bar: threading.Event = refresh_at_barrier,
            rel_bar: threading.Event = release_refresh_barrier,
            etag: str = etag_value,
        ) -> httpx.Response:
            if request.url.path == "/v1/materials/catalog":
                if request.headers.get("if-none-match") == etag:
                    return httpx.Response(304, headers={"ETag": etag})
                if mode == "catalog_wait":
                    at_bar.set()
                    assert rel_bar.wait(timeout=10.0), "Timed out waiting to release refresh catalog"
                return httpx.Response(
                    200,
                    headers={"ETag": etag},
                    json={"schema_version": "1.0", "materials": [dict(tightened_entry)]},
                )
            if request.url.path == base_entry["package_url"]:
                if mode == "download_wait":
                    at_bar.set()
                    assert rel_bar.wait(timeout=10.0), "Timed out waiting to release refresh download"
                return httpx.Response(200, content=zip_bytes)
            return httpx.Response(404)

        install_result: dict[str, Any] = {}
        refresh_result: dict[str, Any] = {}
        errors: list[BaseException] = []

        def _run_install() -> None:
            try:
                install_result["res"] = install_material_registry_package(
                    package_url=base_entry["package_url"],
                    package_sha256=pkg_sha,
                    material_id=mat_id,
                    revision_id=rev_id,
                    registry_url="https://registry.test/v1",
                    materials_dir=str(lib),
                    transport=httpx.MockTransport(_install_transport_handler),
                    channel="official",
                )
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        def _run_refresh() -> None:
            try:
                refresh_result["res"] = refresh_material_sync_from_registry(
                    registry_url="https://registry.test/v1",
                    materials_dir=str(lib),
                    transport=httpx.MockTransport(_refresh_transport_handler),
                )
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        t_install = threading.Thread(target=_run_install)
        t_refresh = threading.Thread(target=_run_refresh)

        t_install.start()
        assert install_in_download.wait(timeout=10.0)

        t_refresh.start()
        assert refresh_at_barrier.wait(timeout=10.0)

        # Let public install finish completely before refresh resumes!
        release_install_download.set()
        t_install.join(timeout=10.0)
        assert not t_install.is_alive()

        # Now resume refresh so it hits the concurrent-skip branch.
        release_refresh_barrier.set()
        t_refresh.join(timeout=10.0)
        assert not t_refresh.is_alive()
        assert not errors, f"Concurrent error in {timing_case}: {errors}"

        assert install_result["res"]["installed_count"] == 1
        assert refresh_result["res"]["failed_count"] == 0
        assert refresh_result["res"]["checked_count"] == 1
        assert refresh_result["res"]["skipped_count"] == 1

        # Both installed and revisions MUST have allow_3mf_profile_export=False.
        sync_idx = json.loads((lib / "_sync" / "index.json").read_text(encoding="utf-8"))
        assert sync_idx["installed"][mat_id].get("allow_3mf_profile_export") is False
        assert sync_idx["revisions"][mat_id][rev_id].get("allow_3mf_profile_export") is False

        # Two subsequent conditional refreshes must hit 304 and preserve denial.
        def _cond_handler(
            request: httpx.Request,
            etag: str = etag_value,
        ) -> httpx.Response:
            if request.url.path == "/v1/materials/catalog":
                if request.headers.get("if-none-match") == etag:
                    return httpx.Response(304, headers={"ETag": etag})
                return httpx.Response(
                    200,
                    headers={"ETag": etag},
                    json={"schema_version": "1.0", "materials": [dict(tightened_entry)]},
                )
            return httpx.Response(404)

        for _ in range(2):
            r_304 = refresh_material_sync_from_registry(
                registry_url="https://registry.test/v1",
                materials_dir=str(lib),
                transport=httpx.MockTransport(_cond_handler),
            )
            assert r_304["catalog_not_modified"] is True
            assert r_304["failed_count"] == 0

        sync_idx_after = json.loads((lib / "_sync" / "index.json").read_text(encoding="utf-8"))
        assert sync_idx_after["installed"][mat_id].get("allow_3mf_profile_export") is False
        assert sync_idx_after["revisions"][mat_id][rev_id].get("allow_3mf_profile_export") is False

        loaded = load_material_params(dir_name, materials_dir=str(lib))
        assert loaded.export_identity is not None
        assert loaded.export_identity.profile_export_denied is True
        assert loaded.export_identity.allow_profile_export is False

        live = refresh_material_export_identity_live(
            loaded.export_identity,
            materials_dir=str(lib),
        )
        assert live.profile_export_denied is True
        assert live.allow_profile_export is False
        assert live.profile is None

        doc = _run_http_preview_generate_download(monkeypatch, lib, [dir_name, "white"])
        slots = {s.slot_1based: s for s in doc.slots}
        assert 1 in slots
        assert slots[1].ref is not None
        assert slots[1].ref.material_id == mat_id
        assert slots[1].ref.revision_id == rev_id
        assert slots[1].profile is None


def test_r12_p0_1_etag_not_saved_when_denial_policy_not_persisted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ETag convergence guard: if an explicit catalog denial flag is NOT persisted in
    _sync/index.json (installed & revisions), refresh MUST NOT store the new ETag.
    """
    zip_bytes, pkg_sha, _content_hash, base_entry = _build_seed_style_public_package(tmp_path)
    mat_id = base_entry["material_id"]
    rev_id = base_entry["revision_id"]
    tightened_entry = {**base_entry, "allow_3mf_profile_export": False}

    lib = tmp_path / "r12_etag_lib"
    # Install publicly first.
    res_inst = install_material_registry_package(
        package_url=base_entry["package_url"],
        package_sha256=pkg_sha,
        material_id=mat_id,
        revision_id=rev_id,
        registry_url="https://registry.test/v1",
        materials_dir=str(lib),
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=zip_bytes)),
        channel="official",
    )
    assert res_inst["installed_count"] == 1

    # Simulate policy sync being skipped/failing to persist.
    monkeypatch.setattr(
        material_sync,
        "_sync_installed_revision_policy",
        lambda **kwargs: False,
    )

    unconverged_etag = '"r12-unconverged-etag"'

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/materials/catalog":
            return httpx.Response(
                200,
                headers={"ETag": unconverged_etag},
                json={"schema_version": "1.0", "materials": [dict(tightened_entry)]},
            )
        return httpx.Response(404)

    res_ref = refresh_material_sync_from_registry(
        registry_url="https://registry.test/v1",
        materials_dir=str(lib),
        transport=httpx.MockTransport(_handler),
    )
    assert res_ref["failed_count"] == 0
    assert (
        material_registry_client._material_registry_catalog_is_locally_converged(
            target_root=lib,
            catalog_entries=[tightened_entry],
        )
        is False
    )
    sync_idx = json.loads((lib / "_sync" / "index.json").read_text(encoding="utf-8"))
    validators = sync_idx.get("catalog_validators", {})
    assert not validators.get("https://registry.test/v1"), (
        f"Unconverged ETag must not be saved when denial policy is missing: {validators}"
    )


def test_r12_p0_2_single_flight_install_coalescing_preserves_follower_tightened_policy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R11 P0-2: Concurrent single-package install coalescing (public leader paused during
    download -> /catalog?refresh=true tightens to allow_3mf_profile_export=False -> follower
    joins single-flight -> download resumes) must download once, return 200 to both, persist
    allow_3mf_profile_export=False in installed & revisions, and omit 3MF profile on download.
    """
    zip_bytes, pkg_sha, _content_hash, base_entry = _build_seed_style_public_package(tmp_path)
    dir_name = base_entry["local_directory"]
    mat_id = base_entry["material_id"]
    rev_id = base_entry["revision_id"]

    lib = tmp_path / "r12_p02_lib"
    _write_test_material_archive(
        lib,
        "white",
        material_name="R12 P02 White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
    )

    state = {"tightened": False, "download_count": 0}
    leader_in_download = threading.Event()
    release_download = threading.Event()

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/materials/catalog":
            catalog_entry = {
                **base_entry,
                "visibility": "public",
                "package_bytes": len(zip_bytes),
            }
            if state["tightened"]:
                catalog_entry["allow_3mf_profile_export"] = False
            return httpx.Response(
                200,
                json={"schema_version": "1.0", "materials": [catalog_entry]},
            )
        if request.url.path == base_entry["package_url"]:
            state["download_count"] += 1
            leader_in_download.set()
            assert release_download.wait(timeout=10.0), "Timed out waiting to release download"
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    shared_transport = httpx.MockTransport(_mock_handler)
    real_http_client = material_registry_client.registry_http_client

    def _patched_http_client(**kwargs: Any) -> Any:
        kwargs.setdefault("transport", shared_transport)
        return real_http_client(**kwargs)

    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_URL", "https://registry.test/v1")
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_CHANNELS", "official")
    monkeypatch.setattr(material_files, "MATERIALS_DIR", str(lib))
    monkeypatch.setattr(material_registry_client, "registry_http_client", _patched_http_client)
    with material_registry_client._MATERIAL_REGISTRY_REMOTE_CATALOG_CACHE_LOCK:
        material_registry_client._MATERIAL_REGISTRY_REMOTE_CATALOG_CACHE.clear()

    leader_resp: dict[str, Any] = {}
    follower_resp: dict[str, Any] = {}
    errors: list[BaseException] = []

    def _call_install(out: dict[str, Any]) -> None:
        try:
            client = TestClient(app)
            resp = client.post(
                "/api/material-sync/install-from-registry",
                json={
                    "material_id": mat_id,
                    "revision_id": rev_id,
                    "package_url": base_entry["package_url"],
                    "package_sha256": pkg_sha,
                },
            )
            out["status_code"] = resp.status_code
            out["body"] = resp.json()
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    # 1. Start leader under public catalog; pause during download.
    t_leader = threading.Thread(target=_call_install, args=(leader_resp,))
    t_follower = threading.Thread(target=_call_install, args=(follower_resp,))
    t_leader.start()
    try:
        assert leader_in_download.wait(timeout=10.0)

        # 2. Tighten remote catalog and refresh catalog endpoint.
        state["tightened"] = True
        cat_client = TestClient(app)
        cat_resp = cat_client.get("/api/material-sync/catalog?refresh=true")
        assert cat_resp.status_code == 200

        # 3. Start follower concurrently so it coalesces onto leader's single-flight.
        t_follower.start()

        # Wait until follower has merged its tightened policy into the in-flight state.
        deadline = threading.Event()
        flight_key = (
            material_registry_client.os.path.normcase(str(lib.resolve())),
            mat_id,
            rev_id,
        )
        merged_in_flight = False
        for _ in range(200):
            with material_registry_client._INSTALL_FLIGHTS_LOCK:
                flight = material_registry_client._INSTALL_FLIGHTS.get(flight_key)
                if flight is not None and flight.policy.get("allow_3mf_profile_export") is False:
                    merged_in_flight = True
                    break
            deadline.wait(0.02)
        assert merged_in_flight, "Follower failed to coalesce and merge tightened policy into flight"
    finally:
        # 4. Always release leader download so threads never hang on failure.
        release_download.set()
        t_leader.join(timeout=10.0)
        if t_follower.ident is not None:
            t_follower.join(timeout=10.0)
    assert not t_leader.is_alive() and not t_follower.is_alive()
    assert not errors, f"Single-flight error: {errors}"

    assert leader_resp["status_code"] == 200
    assert follower_resp["status_code"] == 200
    assert leader_resp["body"]["installed_count"] == 1
    assert follower_resp["body"]["installed_count"] == 1
    assert state["download_count"] == 1

    sync_idx = json.loads((lib / "_sync" / "index.json").read_text(encoding="utf-8"))
    assert sync_idx["installed"][mat_id].get("allow_3mf_profile_export") is False
    assert sync_idx["revisions"][mat_id][rev_id].get("allow_3mf_profile_export") is False

    # Verify Layer 3 monotonic anti-overwrite: writing a stale permissive snapshot
    # MUST NOT wipe out the on-disk denial flag.
    stale_snapshot = json.loads((lib / "_sync" / "index.json").read_text(encoding="utf-8"))
    stale_snapshot["installed"][mat_id].pop("allow_3mf_profile_export", None)
    stale_snapshot["revisions"][mat_id][rev_id].pop("allow_3mf_profile_export", None)
    material_sync._write_material_sync_index(lib, stale_snapshot)
    after_stale = json.loads((lib / "_sync" / "index.json").read_text(encoding="utf-8"))
    assert after_stale["installed"][mat_id].get("allow_3mf_profile_export") is False
    assert after_stale["revisions"][mat_id][rev_id].get("allow_3mf_profile_export") is False

    loaded = load_material_params(dir_name, materials_dir=str(lib))
    assert loaded.export_identity is not None
    assert loaded.export_identity.profile_export_denied is True
    assert loaded.export_identity.allow_profile_export is False

    live = refresh_material_export_identity_live(
        loaded.export_identity,
        materials_dir=str(lib),
    )
    assert live.profile_export_denied is True
    assert live.allow_profile_export is False
    assert live.profile is None

    doc = _run_http_preview_generate_download(monkeypatch, lib, [dir_name, "white"])
    slots = {s.slot_1based: s for s in doc.slots}
    assert 1 in slots
    assert slots[1].ref is not None
    assert slots[1].ref.material_id == mat_id
    assert slots[1].ref.revision_id == rev_id
    assert slots[1].profile is None


def test_r13_p0_1_refresh_200_index_read_eio_aborts_without_overwriting_denial(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R12 P0 fault regression #1 (catalog 200 refresh + EIO reading _sync/index.json):
    Injecting a single OSError(EIO) when _record_material_registry_refresh reads
    _sync/index.json MUST abort the write, preserve the on-disk denied installed &
    revisions entries intact without saving the ETag, fail the refresh request, and
    keep 3MF slot 1 profile omitted even after a paused public install resumes.
    """
    zip_bytes, pkg_sha, _content_hash, base_entry = _build_seed_style_public_package(tmp_path)
    mat_id = base_entry["material_id"]
    rev_id = base_entry["revision_id"]

    lib = tmp_path / "r13_eio_200_lib"
    _write_test_material_archive(
        lib,
        "white",
        material_name="R13 EIO 200 White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
    )

    etag_value = '"r13-eio-200-etag"'
    state = {"tightened": False}
    public_download_paused = threading.Event()
    release_public_download = threading.Event()
    download_seq = {"n": 0}
    download_lock = threading.Lock()

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/materials/catalog":
            entry = {
                **base_entry,
                "visibility": "public",
                "package_bytes": len(zip_bytes),
            }
            if state["tightened"]:
                entry["allow_3mf_profile_export"] = False
            return httpx.Response(
                200,
                headers={"ETag": etag_value},
                json={"schema_version": "1.0", "materials": [entry]},
            )
        if request.url.path == base_entry["package_url"]:
            with download_lock:
                download_seq["n"] += 1
                seq = download_seq["n"]
            if seq == 1:
                public_download_paused.set()
                assert release_public_download.wait(timeout=10.0), "Timed out waiting to release public download"
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    shared_transport = httpx.MockTransport(_mock_handler)
    real_http_client = material_registry_client.registry_http_client

    def _patched_http_client(**kwargs: Any) -> Any:
        kwargs.setdefault("transport", shared_transport)
        return real_http_client(**kwargs)

    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_URL", "https://registry.test/v1")
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_CHANNELS", "official")
    monkeypatch.setattr(material_files, "MATERIALS_DIR", str(lib))
    monkeypatch.setattr(material_registry_client, "registry_http_client", _patched_http_client)
    with material_registry_client._MATERIAL_REGISTRY_REMOTE_CATALOG_CACHE_LOCK:
        material_registry_client._MATERIAL_REGISTRY_REMOTE_CATALOG_CACHE.clear()

    public_install_out: dict[str, Any] = {}
    errors: list[BaseException] = []

    def _run_public_install() -> None:
        try:
            resp = TestClient(app).post(
                "/api/material-sync/install-from-registry",
                json={
                    "material_id": mat_id,
                    "revision_id": rev_id,
                    "package_url": base_entry["package_url"],
                    "package_sha256": pkg_sha,
                },
            )
            public_install_out["status_code"] = resp.status_code
            public_install_out["body"] = resp.json()
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    t_pub = threading.Thread(target=_run_public_install)
    t_pub.start()
    index_path = (lib / "_sync" / "index.json").resolve()
    orig_read_bytes = Path.read_bytes
    eio_state = {"injected": 0}

    def _faulty_read_bytes(self: Path) -> bytes:
        if (
            eio_state["injected"] == 0
            and self.resolve() == index_path
            and any(
                frame.function == "_record_material_registry_refresh"
                for frame in inspect.stack()
            )
        ):
            eio_state["injected"] += 1
            raise OSError(errno.EIO, "Simulated EIO reading _sync/index.json on 200 refresh")
        return orig_read_bytes(self)

    try:
        assert public_download_paused.wait(timeout=10.0)
        state["tightened"] = True
        monkeypatch.setattr(Path, "read_bytes", _faulty_read_bytes)

        refresh_resp = TestClient(app).post("/api/material-sync/refresh")
        assert eio_state["injected"] == 1
        assert refresh_resp.status_code == 500

        monkeypatch.setattr(Path, "read_bytes", orig_read_bytes)

        sync_idx = json.loads(index_path.read_text(encoding="utf-8"))
        assert sync_idx["installed"][mat_id].get("allow_3mf_profile_export") is False
        assert sync_idx["revisions"][mat_id][rev_id].get("allow_3mf_profile_export") is False
        assert not sync_idx.get("catalog_validators", {}).get("https://registry.test/v1")
    finally:
        monkeypatch.setattr(Path, "read_bytes", orig_read_bytes)
        release_public_download.set()
        t_pub.join(timeout=10.0)

    assert not t_pub.is_alive()
    assert not errors, f"Public install thread error: {errors}"
    assert public_install_out["status_code"] == 200

    sync_idx_after = json.loads(index_path.read_text(encoding="utf-8"))
    assert sync_idx_after["installed"][mat_id].get("allow_3mf_profile_export") is False
    assert sync_idx_after["revisions"][mat_id][rev_id].get("allow_3mf_profile_export") is False
    current_dir = str(sync_idx_after["installed"][mat_id]["local_directory"])

    doc = _run_http_preview_generate_download(monkeypatch, lib, [current_dir, "white"])
    slots = {s.slot_1based: s for s in doc.slots}
    assert 1 in slots
    assert slots[1].ref is not None
    assert slots[1].ref.material_id == mat_id
    assert slots[1].ref.revision_id == rev_id
    assert slots[1].profile is None


def test_r13_p0_2_refresh_304_index_read_eio_aborts_without_overwriting_denial(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R12 P0 fault regression #2 (conditional 304 refresh + EIO reading _sync/index.json):
    After an initial tightened refresh saves ETag, injecting a single OSError(EIO) on the
    follow-up 304 refresh MUST abort without overwriting _sync/index.json, preserve the
    existing denial flags intact, and keep 3MF slot 1 profile omitted after resuming the
    paused public install.
    """
    zip_bytes, pkg_sha, _content_hash, base_entry = _build_seed_style_public_package(tmp_path)
    mat_id = base_entry["material_id"]
    rev_id = base_entry["revision_id"]

    lib = tmp_path / "r13_eio_304_lib"
    _write_test_material_archive(
        lib,
        "white",
        material_name="R13 EIO 304 White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
    )

    etag_value = '"r13-eio-304-etag"'
    state = {"tightened": False}
    public_download_paused = threading.Event()
    release_public_download = threading.Event()
    download_seq = {"n": 0}
    download_lock = threading.Lock()

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/materials/catalog":
            if state["tightened"] and request.headers.get("if-none-match") == etag_value:
                return httpx.Response(304, headers={"ETag": etag_value})
            entry = {
                **base_entry,
                "visibility": "public",
                "package_bytes": len(zip_bytes),
            }
            if state["tightened"]:
                entry["allow_3mf_profile_export"] = False
            return httpx.Response(
                200,
                headers={"ETag": etag_value},
                json={"schema_version": "1.0", "materials": [entry]},
            )
        if request.url.path == base_entry["package_url"]:
            with download_lock:
                download_seq["n"] += 1
                seq = download_seq["n"]
            if seq == 1:
                public_download_paused.set()
                assert release_public_download.wait(timeout=10.0), "Timed out waiting to release public download"
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    shared_transport = httpx.MockTransport(_mock_handler)
    real_http_client = material_registry_client.registry_http_client

    def _patched_http_client(**kwargs: Any) -> Any:
        kwargs.setdefault("transport", shared_transport)
        return real_http_client(**kwargs)

    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_URL", "https://registry.test/v1")
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_CHANNELS", "official")
    monkeypatch.setattr(material_files, "MATERIALS_DIR", str(lib))
    monkeypatch.setattr(material_registry_client, "registry_http_client", _patched_http_client)
    with material_registry_client._MATERIAL_REGISTRY_REMOTE_CATALOG_CACHE_LOCK:
        material_registry_client._MATERIAL_REGISTRY_REMOTE_CATALOG_CACHE.clear()

    public_install_out: dict[str, Any] = {}
    errors: list[BaseException] = []

    def _run_public_install() -> None:
        try:
            resp = TestClient(app).post(
                "/api/material-sync/install-from-registry",
                json={
                    "material_id": mat_id,
                    "revision_id": rev_id,
                    "package_url": base_entry["package_url"],
                    "package_sha256": pkg_sha,
                },
            )
            public_install_out["status_code"] = resp.status_code
            public_install_out["body"] = resp.json()
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    t_pub = threading.Thread(target=_run_public_install)
    t_pub.start()
    index_path = (lib / "_sync" / "index.json").resolve()
    orig_read_bytes = Path.read_bytes
    eio_state = {"injected": 0}

    def _faulty_304_read_bytes(self: Path) -> bytes:
        if (
            eio_state["injected"] == 0
            and self.resolve() == index_path
            and any(
                frame.function == "_record_material_registry_refresh"
                for frame in inspect.stack()
            )
        ):
            eio_state["injected"] += 1
            raise OSError(errno.EIO, "Simulated EIO reading _sync/index.json on 304 refresh")
        return orig_read_bytes(self)

    try:
        assert public_download_paused.wait(timeout=10.0)
        state["tightened"] = True

        # First refresh (200) succeeds and persists denial + ETag.
        first_refresh = TestClient(app).post("/api/material-sync/refresh")
        assert first_refresh.status_code == 200
        assert first_refresh.json()["failed_count"] == 0
        raw_before_304 = index_path.read_bytes()
        idx_before_304 = json.loads(raw_before_304.decode("utf-8"))
        assert idx_before_304["installed"][mat_id].get("allow_3mf_profile_export") is False
        assert idx_before_304["revisions"][mat_id][rev_id].get("allow_3mf_profile_export") is False

        # Second refresh hits 304; inject EIO during _record_material_registry_refresh.
        monkeypatch.setattr(Path, "read_bytes", _faulty_304_read_bytes)
        second_refresh = TestClient(app).post("/api/material-sync/refresh")
        assert eio_state["injected"] == 1
        assert second_refresh.status_code == 500

        monkeypatch.setattr(Path, "read_bytes", orig_read_bytes)
        assert index_path.read_bytes() == raw_before_304
    finally:
        monkeypatch.setattr(Path, "read_bytes", orig_read_bytes)
        release_public_download.set()
        t_pub.join(timeout=10.0)

    assert not t_pub.is_alive()
    assert not errors, f"Public install thread error: {errors}"
    assert public_install_out["status_code"] == 200

    sync_idx_after = json.loads(index_path.read_text(encoding="utf-8"))
    assert sync_idx_after["installed"][mat_id].get("allow_3mf_profile_export") is False
    assert sync_idx_after["revisions"][mat_id][rev_id].get("allow_3mf_profile_export") is False
    current_dir = str(sync_idx_after["installed"][mat_id]["local_directory"])

    doc = _run_http_preview_generate_download(monkeypatch, lib, [current_dir, "white"])
    slots = {s.slot_1based: s for s in doc.slots}
    assert 1 in slots
    assert slots[1].ref is not None
    assert slots[1].ref.material_id == mat_id
    assert slots[1].ref.revision_id == rev_id
    assert slots[1].profile is None


def test_r13_p0_3_stale_pre_install_snapshot_write_preserves_denied_installed_and_revisions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R12 stale pre-install snapshot regression #3:
    Writing back a snapshot captured BEFORE a denied material was installed (missing the
    new material in both installed and revisions) MUST preserve both the on-disk denied
    installed record and revisions history, while explicit removal via removed_installed_ids
    removes installed without losing revisions history, and an EIO during write aborts
    without touching disk.
    """
    zip_bytes, _pkg_sha, _content_hash, base_entry = _build_seed_style_public_package(tmp_path)
    mat_id = base_entry["material_id"]
    rev_id = base_entry["revision_id"]
    tightened_entry = {**base_entry, "allow_3mf_profile_export": False}

    lib = tmp_path / "r13_stale_snapshot_lib"
    lib.mkdir(parents=True, exist_ok=True)

    # Capture pre-install snapshot before the denied material exists in _sync/index.json.
    pre_install_snapshot = material_sync._load_material_sync_index(lib)
    assert mat_id not in pre_install_snapshot.get("installed", {})
    assert mat_id not in pre_install_snapshot.get("revisions", {})

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/materials/catalog":
            return httpx.Response(
                200,
                headers={"ETag": '"r13-stale-etag"'},
                json={"schema_version": "1.0", "materials": [dict(tightened_entry)]},
            )
        if request.url.path == base_entry["package_url"]:
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    res_ref = refresh_material_sync_from_registry(
        registry_url="https://registry.test/v1",
        materials_dir=str(lib),
        transport=httpx.MockTransport(_handler),
    )
    assert res_ref["failed_count"] == 0
    assert res_ref["installed_count"] == 1

    index_path = (lib / "_sync" / "index.json").resolve()
    installed_before = json.loads(index_path.read_text(encoding="utf-8"))
    assert installed_before["installed"][mat_id].get("allow_3mf_profile_export") is False
    assert installed_before["revisions"][mat_id][rev_id].get("allow_3mf_profile_export") is False

    # Write back the stale pre-install snapshot (completely missing mat_id).
    material_sync._write_material_sync_index(lib, pre_install_snapshot)

    after_stale = json.loads(index_path.read_text(encoding="utf-8"))
    assert mat_id in after_stale["installed"]
    assert after_stale["installed"][mat_id].get("allow_3mf_profile_export") is False
    assert mat_id in after_stale["revisions"]
    assert rev_id in after_stale["revisions"][mat_id]
    assert after_stale["revisions"][mat_id][rev_id].get("allow_3mf_profile_export") is False

    # Verify EIO on _write_material_sync_index aborts without overwriting disk.
    raw_before_eio = index_path.read_bytes()
    orig_read_bytes = Path.read_bytes

    def _always_eio(self: Path) -> bytes:
        if self.resolve() == index_path:
            raise OSError(errno.EIO, "Simulated EIO during _write_material_sync_index")
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _always_eio)
    with pytest.raises(OSError):
        material_sync._write_material_sync_index(lib, pre_install_snapshot)
    monkeypatch.setattr(Path, "read_bytes", orig_read_bytes)
    assert index_path.read_bytes() == raw_before_eio

    # Verify explicit uninstall (removed_installed_ids) removes installed but retains revisions history.
    material_sync._write_material_sync_index(
        lib,
        pre_install_snapshot,
        removed_installed_ids=(mat_id,),
    )
    after_uninstall = json.loads(index_path.read_text(encoding="utf-8"))
    assert mat_id not in after_uninstall.get("installed", {})
    assert after_uninstall["revisions"][mat_id][rev_id].get("allow_3mf_profile_export") is False
