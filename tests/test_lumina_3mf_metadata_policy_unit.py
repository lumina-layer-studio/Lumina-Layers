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

import hashlib
import io
import json
import shutil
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
from core.single_stage import material_library, material_package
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
