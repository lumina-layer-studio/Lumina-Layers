"""Visibility revocation, private channel denial, and history tests for lumina_3mf_metadata v2."""

from __future__ import annotations

import ast
import io
import json
import math
from pathlib import Path
from xml.etree import ElementTree
import zipfile

import pytest
import trimesh

from core.lumina_3mf_metadata import (
    LUMINA_MATERIALS_PART_PATH,
    LUMINA_MATERIALS_SCHEMA,
    LUMINA_MATERIALS_SCHEMA_VERSION,
    LUMINA_MATERIALS_V2_JSON_SCHEMA,
    MaterialExportIdentity,
    MaterialIdentityConflictError,
    MaterialRef,
    NativeSlotFields,
    SlotMetadata,
    StageALayer,
    StageAOpticalProfile,
    ValidationError,
    build_lumina_materials_v2_bytes,
    evaluate_stage_a_stack,
    linear_to_display_rgb,
    parse_lumina_materials_bytes,
    read_lumina_materials_from_3mf_bytes,
    validate_v2_document_dict,
)
from core.material_lut_synthesis import load_material_params
from utils.bambu_3mf_writer import (
    _attach_lumina_materials_metadata_part,
    export_scene_with_bambu_metadata,
)
from tests.helpers_lumina_3mf_metadata import (
    _VALID_CONTENT_HASH,
    _VALID_SHA256,
    _export_and_repack_bundle_with_overrides,
    _make_simple_scene,
    _valid_stage_a_dict,
    _valid_v2_doc_dict,
    _write_test_material_archive,
)


def test_p0_private_channel_explicit_deny_and_sync_visibility_revocation(tmp_path: Path) -> None:
    from core.material_lut_provider import load_materials
    from core.single_stage import material_package, material_sync

    # 1. Private channel with explicit deny flags must never allow profile export.
    mat_dir = _write_test_material_archive(
        tmp_path,
        "priv/cal_red",
        material_name="Private Cal Red",
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"public": False, "allow_3mf_profile_export": False},
    )
    archive = json.loads((mat_dir / "material.json").read_text(encoding="utf-8"))
    ch = material_package._local_material_content_hash(mat_dir, archive)
    assert ch is not None

    # Record via _record_material_sync_entries with channel="private" and visibility="private"
    material_sync._record_material_sync_entries(
        target_root=tmp_path,
        installed_packages=[
            (
                {
                    "material_id": "mat_priv_01",
                    "revision_id": "rev_priv_01",
                    "content_hash": ch,
                    "channel": "private",
                    "visibility": "private",
                    "display": {"material_name": "Private Cal Red"},
                },
                mat_dir,
            )
        ],
        source="package",
    )
    # Sync index must preserve visibility="private"
    sync_index = material_sync._load_material_sync_index(tmp_path)
    assert sync_index["installed"]["mat_priv_01"]["visibility"] == "private"

    loaded_priv = load_material_params("priv/cal_red", materials_dir=str(tmp_path))
    assert loaded_priv.export_identity is not None
    assert loaded_priv.export_identity.allow_profile_export is False

    # Export 3MF -> profile must NOT be written
    scene = _make_simple_scene(["Private Cal Red"])
    out_priv = tmp_path / "priv.3mf"
    export_scene_with_bambu_metadata(
        scene=scene,
        output_path=str(out_priv),
        slot_names=["Private Cal Red"],
        preview_colors={0: [200, 30, 20, 255]},
        project_slot_names=["Private Cal Red"],
        material_export_identities=[("Private Cal Red", loaded_priv.export_identity)],
    )
    parsed_priv = read_lumina_materials_from_3mf_bytes(out_priv.read_bytes())
    assert parsed_priv is not None and parsed_priv.document is not None
    assert parsed_priv.document.slots[0].ref is not None
    assert parsed_priv.document.slots[0].profile is None

    # 2. Public official catalog -> allowed initially, then revoked in _sync/index.json -> hot-load & export immediately omit profile!
    pub_dir = _write_test_material_archive(
        tmp_path,
        "pub/official_red",
        material_name="Official Red",
        black_c0=[0.02, 0.02, 0.02],
    )
    pub_archive = json.loads((pub_dir / "material.json").read_text(encoding="utf-8"))
    pub_ch = material_package._local_material_content_hash(pub_dir, pub_archive)
    material_sync._record_material_sync_entries(
        target_root=tmp_path,
        installed_packages=[
            (
                {
                    "material_id": "mat_pub_01",
                    "revision_id": "rev_pub_01",
                    "content_hash": pub_ch,
                    "channel": "official",
                    "visibility": "official",
                    "display": {"material_name": "Official Red"},
                },
                pub_dir,
            )
        ],
        source="catalog",
    )
    hot_before = load_materials(["pub/official_red"], materials_dir=str(tmp_path), use_cache=True)
    assert hot_before[0].export_identity is not None
    assert hot_before[0].export_identity.allow_profile_export is True

    # Revoke permission in _sync/index.json
    index_path = tmp_path / "_sync" / "index.json"
    idx_data = json.loads(index_path.read_text(encoding="utf-8"))
    idx_data["installed"]["mat_pub_01"]["visibility"] = "private"
    idx_data["revisions"]["mat_pub_01"]["rev_pub_01"]["visibility"] = "private"
    index_path.write_text(json.dumps(idx_data), encoding="utf-8")

    # Hot load MUST invalidate cache via _sync/index.json fingerprint and immediately disable profile export!
    hot_after = load_materials(["pub/official_red"], materials_dir=str(tmp_path), use_cache=True)
    assert hot_after[0].export_identity is not None
    assert hot_after[0].export_identity.allow_profile_export is False

    out_revoked = tmp_path / "revoked.3mf"
    export_scene_with_bambu_metadata(
        scene=_make_simple_scene(["Official Red"]),
        output_path=str(out_revoked),
        slot_names=["Official Red"],
        preview_colors={0: [200, 30, 20, 255]},
        project_slot_names=["Official Red"],
        material_export_identities=[("Official Red", hot_after[0].export_identity)],
    )
    parsed_revoked = read_lumina_materials_from_3mf_bytes(out_revoked.read_bytes())
    assert parsed_revoked is not None and parsed_revoked.document is not None
    assert parsed_revoked.document.slots[0].profile is None


def test_r3_p0_explicit_denial_untrusted_source_and_live_s09_revocation(tmp_path: Path) -> None:
    from PIL import Image
    from core.converter import convert_image_to_3d
    from core.single_stage import material_package, material_sync
    from core.single_stage.material_library import import_saved_stage_a_material_archives

    # Case A: channel=private (no visibility) + archive public=True & allow_3mf_profile_export=True
    src_a = tmp_path / "src_a"
    _write_test_material_archive(
        src_a,
        "red_priv_ch",
        material_name="Red Private Channel",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"public": True, "allow_3mf_profile_export": True},
    )
    zip_a = _export_and_repack_bundle_with_overrides(
        src_a, "red_priv_ch", tmp_path / "bundle_a.zip", {"channel": "private"}
    )
    dst_a = tmp_path / "dst_a"
    import_saved_stage_a_material_archives(archive_path=str(zip_a), materials_dir=str(dst_a))
    mat_a = load_material_params("red_priv_ch", materials_dir=str(dst_a))
    assert mat_a.export_identity is not None
    assert mat_a.export_identity.profile_export_denied is True
    assert mat_a.export_identity.allow_profile_export is False

    # Even direct writer call with include_private_material_profiles=True MUST NOT override explicit denial!
    out_a = tmp_path / "out_a.3mf"
    export_scene_with_bambu_metadata(
        scene=_make_simple_scene(["Red Private Channel"]),
        output_path=str(out_a),
        slot_names=["Red Private Channel"],
        preview_colors={0: [200, 40, 25, 255]},
        project_slot_names=["Red Private Channel"],
        material_export_identities=[("Red Private Channel", mat_a.export_identity)],
        include_private_material_profiles=True,
    )
    parsed_a = read_lumina_materials_from_3mf_bytes(out_a.read_bytes())
    assert parsed_a is not None and parsed_a.document is not None
    assert parsed_a.document.slots[0].profile is None

    # Case B: Ordinary import self-claiming catalog_source=catalog, channel=official, visibility=public (no archive allow)
    src_b = tmp_path / "src_b"
    _write_test_material_archive(
        src_b,
        "red_spoof_pub",
        material_name="Red Spoof Public",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
    )
    zip_b = _export_and_repack_bundle_with_overrides(
        src_b,
        "red_spoof_pub",
        tmp_path / "bundle_b.zip",
        {"catalog_source": "catalog", "channel": "official", "visibility": "public"},
    )
    dst_b = tmp_path / "dst_b"
    import_saved_stage_a_material_archives(archive_path=str(zip_b), materials_dir=str(dst_b))
    mat_b = load_material_params("red_spoof_pub", materials_dir=str(dst_b))
    assert mat_b.export_identity is not None
    assert mat_b.export_identity.allow_profile_export is False

    # Case C & D: Single-flag package denials (allow_3mf_profile_export=False, public=False) override archive public=True
    for tag, deny_override in (
        ("deny_allow_flag", {"allow_3mf_profile_export": False, "channel": "official"}),
        ("deny_public_flag", {"public": False, "channel": "official"}),
    ):
        src_d = tmp_path / f"src_{tag}"
        _write_test_material_archive(
            src_d,
            tag,
            material_name=f"Mat {tag}",
            e_vec=[0.8, 0.15, 0.1],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={"public": True},
        )
        zip_d = _export_and_repack_bundle_with_overrides(
            src_d, tag, tmp_path / f"{tag}.zip", deny_override
        )
        dst_d = tmp_path / f"dst_{tag}"
        import_saved_stage_a_material_archives(archive_path=str(zip_d), materials_dir=str(dst_d))
        mat_d = load_material_params(tag, materials_dir=str(dst_d))
        assert mat_d.export_identity is not None
        assert mat_d.export_identity.profile_export_denied is True
        assert mat_d.export_identity.allow_profile_export is False

        out_d = tmp_path / f"out_{tag}.3mf"
        export_scene_with_bambu_metadata(
            scene=_make_simple_scene([f"Mat {tag}"]),
            output_path=str(out_d),
            slot_names=[f"Mat {tag}"],
            preview_colors={0: [200, 40, 25, 255]},
            project_slot_names=[f"Mat {tag}"],
            material_export_identities=[(f"Mat {tag}", mat_d.export_identity)],
            include_private_material_profiles=True,
        )
        parsed_d = read_lumina_materials_from_3mf_bytes(out_d.read_bytes())
        assert parsed_d is not None and parsed_d.document is not None
        assert parsed_d.document.slots[0].profile is None

    # Case E: Live revocation during S09 progress callback strips profile from THIS very 3MF export!
    live_root = tmp_path / "live_revoke"
    red_dir = _write_test_material_archive(
        live_root,
        "red_live",
        material_name="Red Live",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
    )
    white_dir = _write_test_material_archive(
        live_root,
        "white_live",
        material_name="White Live",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
    )
    ch_red = material_package._local_material_content_hash(
        red_dir, json.loads((red_dir / "material.json").read_text(encoding="utf-8"))
    )
    ch_white = material_package._local_material_content_hash(
        white_dir, json.loads((white_dir / "material.json").read_text(encoding="utf-8"))
    )
    material_sync._record_material_sync_entries(
        target_root=live_root,
        installed_packages=[
            (
                {
                    "material_id": "mat_red_live",
                    "revision_id": "rev_live_1",
                    "content_hash": ch_red,
                    "channel": "official",
                    "visibility": "public",
                    "display": {"material_name": "Red Live"},
                },
                red_dir,
            ),
            (
                {
                    "material_id": "mat_white_live",
                    "revision_id": "rev_white_1",
                    "content_hash": ch_white,
                    "channel": "official",
                    "visibility": "public",
                    "display": {"material_name": "White Live"},
                },
                white_dir,
            ),
        ],
        source="catalog",
        verified_public_catalog=True,
    )
    img_path = tmp_path / "live_10mm.png"
    Image.new("RGB", (16, 16), (220, 40, 30)).save(img_path)

    revoked_flag = {"done": False}

    def _on_progress(fraction: float, desc: str = "") -> None:
        if not revoked_flag["done"] and ("3mf" in str(desc).lower() or "export" in str(desc).lower() or fraction >= 0.8):
            idx_path = live_root / "_sync" / "index.json"
            idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
            idx_data["installed"]["mat_red_live"]["visibility"] = "private"
            idx_data["revisions"]["mat_red_live"]["rev_live_1"]["visibility"] = "private"
            idx_path.write_text(json.dumps(idx_data), encoding="utf-8")
            revoked_flag["done"] = True

    from config import ModelingMode

    out_3mf, _glb, _prev, status_msg, _recipe = convert_image_to_3d(
        image_path=str(img_path),
        lut_path="__material_archive__",
        target_width_mm=10.0,
        spacer_thick=0.4,
        structure_mode="Single-sided",
        color_mode="4-Color",
        add_loop=False,
        loop_width=0,
        loop_length=0,
        loop_hole=0,
        loop_pos=None,
        modeling_mode=ModelingMode.HIGH_FIDELITY,
        material_source="material_archive",
        materials_dir=str(live_root),
        selected_materials=["red_live", "white_live"],
        material_layer_count=5,
        material_layer_height_mm=0.08,
        progress=_on_progress,
    )
    assert revoked_flag["done"] is True
    assert out_3mf and Path(out_3mf).is_file(), status_msg
    parsed_live = read_lumina_materials_from_3mf_bytes(Path(out_3mf).read_bytes())
    assert parsed_live is not None and parsed_live.document is not None
    red_slots = [s for s in parsed_live.document.slots if s.ref and s.ref.material_id == "mat_red_live"]
    assert len(red_slots) == 1
    assert red_slots[0].profile is None  # Revoked during S09 -> omitted in THIS export!


def test_r4_p0_legacy_index_archive_channel_private_and_merged_revision_denial(tmp_path: Path) -> None:
    from core.material_lut_synthesis import refresh_material_export_identity_live
    from core.single_stage import material_package

    # 1. Legacy index (missing verified_public_catalog) claiming source=catalog/channel=official/visibility=public
    # MUST NOT be trusted as verified public catalog; omit optical profile and keep ref only.
    legacy_root = tmp_path / "legacy_lib"
    _write_test_material_archive(
        legacy_root,
        "legacy_red",
        material_name="Legacy Red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
    )
    legacy_archive = json.loads((legacy_root / "legacy_red" / "material.json").read_text(encoding="utf-8"))
    legacy_hash = material_package._local_material_content_hash(legacy_root / "legacy_red", legacy_archive)
    assert legacy_hash is not None
    (legacy_root / "_sync").mkdir(parents=True, exist_ok=True)
    legacy_entry = {
        "revision_id": "rev_legacy_1",
        "content_hash": legacy_hash,
        "channel": "official",
        "visibility": "public",
        "source": "catalog",
        "local_directory": "legacy_red",
    }
    (legacy_root / "_sync" / "index.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "installed": {"mat_legacy": legacy_entry},
                "revisions": {"mat_legacy": {"rev_legacy_1": legacy_entry}},
            }
        ),
        encoding="utf-8",
    )
    loaded_legacy = load_material_params("legacy_red", materials_dir=str(legacy_root))
    assert loaded_legacy.export_identity is not None
    assert loaded_legacy.export_identity.material_id == "mat_legacy"
    assert loaded_legacy.export_identity.allow_profile_export is False
    out_legacy = tmp_path / "legacy_out.3mf"
    export_scene_with_bambu_metadata(
        scene=_make_simple_scene(["Legacy Red"]),
        output_path=str(out_legacy),
        slot_names=["Legacy Red"],
        preview_colors={0: [204, 38, 26, 255]},
        project_slot_names=["Legacy Red"],
        material_export_identities=[("Legacy Red", loaded_legacy.export_identity)],
    )
    parsed_legacy = read_lumina_materials_from_3mf_bytes(out_legacy.read_bytes())
    assert parsed_legacy is not None and parsed_legacy.document is not None
    assert parsed_legacy.document.slots[0].ref is not None
    assert parsed_legacy.document.slots[0].profile is None

    # 2. Archive material.json channel=private overrides public=True & allow_3mf_profile_export=True
    # on BOTH initial load (even with include_private_material_profiles=True) and live S09 refresh.
    chan_root = tmp_path / "chan_lib"
    _write_test_material_archive(
        chan_root,
        "chan_red",
        material_name="Chan Red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={
            "material_id": "mat_chan",
            "revision_id": "rev_chan",
            "channel": "private",
            "public": True,
            "allow_3mf_profile_export": True,
        },
    )
    loaded_chan = load_material_params("chan_red", materials_dir=str(chan_root))
    assert loaded_chan.export_identity is not None
    assert loaded_chan.export_identity.profile_export_denied is True
    assert loaded_chan.export_identity.allow_profile_export is False
    out_chan = tmp_path / "chan_out.3mf"
    export_scene_with_bambu_metadata(
        scene=_make_simple_scene(["Chan Red"]),
        output_path=str(out_chan),
        slot_names=["Chan Red"],
        preview_colors={0: [204, 38, 26, 255]},
        project_slot_names=["Chan Red"],
        material_export_identities=[("Chan Red", loaded_chan.export_identity)],
        include_private_material_profiles=True,
    )
    parsed_chan = read_lumina_materials_from_3mf_bytes(out_chan.read_bytes())
    assert parsed_chan is not None and parsed_chan.document is not None
    assert parsed_chan.document.slots[0].ref is not None
    assert parsed_chan.document.slots[0].profile is None

    # Live S09 refresh catches material.json channel flipped to private right before write.
    live_root = tmp_path / "live_chan_lib"
    _write_test_material_archive(
        live_root,
        "live_red",
        material_name="Live Red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={
            "material_id": "mat_live",
            "revision_id": "rev_live",
            "channel": "official",
            "public": True,
            "allow_3mf_profile_export": True,
        },
    )
    loaded_live = load_material_params("live_red", materials_dir=str(live_root))
    assert loaded_live.export_identity is not None
    assert loaded_live.export_identity.allow_profile_export is True
    mat_json_path = live_root / "live_red" / "material.json"
    mat_data = json.loads(mat_json_path.read_text(encoding="utf-8"))
    mat_data["channel"] = "private"
    mat_json_path.write_text(json.dumps(mat_data), encoding="utf-8")
    refreshed_live = refresh_material_export_identity_live(
        loaded_live.export_identity, materials_dir=str(live_root)
    )
    assert refreshed_live.profile_export_denied is True
    assert refreshed_live.allow_profile_export is False
    assert refreshed_live.profile is None

    # 3. Mismatched history vs installed: revisions has visibility=private while installed is public.
    # Denial MUST merge across all matching records so even writer(include_private_material_profiles=True) omits profile.
    merge_root = tmp_path / "merge_lib"
    _write_test_material_archive(
        merge_root,
        "merge_red",
        material_name="Merge Red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
    )
    merge_archive = json.loads((merge_root / "merge_red" / "material.json").read_text(encoding="utf-8"))
    merge_hash = material_package._local_material_content_hash(merge_root / "merge_red", merge_archive)
    assert merge_hash is not None
    (merge_root / "_sync").mkdir(parents=True, exist_ok=True)
    pub_entry = {
        "revision_id": "rev_m1",
        "content_hash": merge_hash,
        "channel": "official",
        "visibility": "public",
        "source": "catalog",
        "verified_public_catalog": True,
        "local_directory": "merge_red",
    }
    priv_rev_entry = dict(pub_entry, visibility="private")
    (merge_root / "_sync" / "index.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "installed": {"mat_merge": pub_entry},
                "revisions": {"mat_merge": {"rev_m1": priv_rev_entry}},
            }
        ),
        encoding="utf-8",
    )
    loaded_merge = load_material_params("merge_red", materials_dir=str(merge_root))
    assert loaded_merge.export_identity is not None
    assert loaded_merge.export_identity.profile_export_denied is True
    assert loaded_merge.export_identity.allow_profile_export is False
    out_merge = tmp_path / "merge_out.3mf"
    export_scene_with_bambu_metadata(
        scene=_make_simple_scene(["Merge Red"]),
        output_path=str(out_merge),
        slot_names=["Merge Red"],
        preview_colors={0: [204, 38, 26, 255]},
        project_slot_names=["Merge Red"],
        material_export_identities=[("Merge Red", loaded_merge.export_identity)],
        include_private_material_profiles=True,
    )
    parsed_merge = read_lumina_materials_from_3mf_bytes(out_merge.read_bytes())
    assert parsed_merge is not None and parsed_merge.document is not None
    assert parsed_merge.document.slots[0].ref is not None
    assert parsed_merge.document.slots[0].profile is None


def test_r8_p1_untrimmed_explicit_archive_ids_omit_ref_and_preserve_denial_via_testclient(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R8 P1: installed archives with leading/trailing whitespace in explicit IDs must omit ref without bypassing private denial."""
    from fastapi.testclient import TestClient
    from PIL import Image

    import core.material_lut_provider as provider
    from api.app import app
    from api.dependencies import get_worker_pool
    from core.lumina_3mf_metadata import is_safe_ref_id, parse_lumina_materials_bytes
    from core.single_stage import material_package
    from core.single_stage.material_sync import _record_material_sync_entries

    # 1. Protocol-level guard: is_safe_ref_id and strict parser reject any whitespace in ref IDs.
    for bad_ws_id in (" mat_red", "mat_red ", " mat_red ", "mat red", "\tmat_red", "mat_red\n", "   "):
        assert is_safe_ref_id(bad_ws_id) is False
        doc = _valid_v2_doc_dict()
        doc["slots"][0]["ref"]["material_id"] = bad_ws_id
        with pytest.raises(ValidationError) as exc_ws:
            parse_lumina_materials_bytes(json.dumps(doc).encode("utf-8"))
        assert exc_ws.value.code == "unsafe_ref_id"
    assert is_safe_ref_id("mat_red") is True
    assert is_safe_ref_id("rev_46982dd24b23feba6c317d3292") is True

    # 2. Real TestClient preview -> generate -> download loop for all 6 whitespace cases + 2 normal controls.
    class _InlinePool:
        async def submit_timed(self, fn, *args, **kwargs):
            return fn(*args, **kwargs), {"queue_ms": 0.0, "exec_ms": 1.0}

        async def submit(self, fn, *args, **kwargs):
            return fn(*args, **kwargs)

    whitespace_cases: list[tuple[str, str, str]] = [
        ("mid_leading", " mat_red", "rev_red"),
        ("mid_trailing", "mat_red ", "rev_red"),
        ("mid_both", " mat_red ", "rev_red"),
        ("rev_leading", "mat_red", " rev_red"),
        ("rev_trailing", "mat_red", "rev_red "),
        ("rev_both", "mat_red", " rev_red "),
    ]
    normal_controls: list[tuple[str, dict[str, Any]]] = [
        ("ctrl_explicit_clean", {"material_id": "mat_red", "revision_id": "rev_red"}),
        ("ctrl_absent_keys", {}),
    ]

    img_buf = io.BytesIO()
    Image.new("RGB", (16, 16), (220, 40, 30)).save(img_buf, format="PNG")
    img_bytes = img_buf.getvalue()

    def _run_testclient_download(lib: Path) -> Any:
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
                files={"image": ("r8.png", img_bytes, "image/png")},
                data={
                    "material_source": "material_archive",
                    "selected_materials": json.dumps(["red", "white"]),
                    "target_width_mm": "10",
                    "material_layer_count": "5",
                    "material_layer_height_mm": "0.08",
                    "color_mode": "4-Color",
                    "modeling_mode": "high-fidelity",
                },
            )
            assert prev_resp.status_code == 200, prev_resp.text
            sid = prev_resp.json()["session_id"]

            gen_resp = client.post(
                "/api/convert/generate",
                json={
                    "session_id": sid,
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

    def _install_dual_lib(name: str, red_extra: dict[str, Any], *, red_visibility: str = "private") -> Path:
        lib = tmp_path / name
        _write_test_material_archive(
            lib,
            "red",
            material_name="R8 Red",
            e_vec=[0.8, 0.15, 0.1],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields=red_extra,
        )
        _write_test_material_archive(
            lib,
            "white",
            material_name="R8 White",
            e_vec=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
        )
        red_payload = json.loads((lib / "red" / "material.json").read_text(encoding="utf-8"))
        white_payload = json.loads((lib / "white" / "material.json").read_text(encoding="utf-8"))
        red_hash = material_package._local_material_content_hash(lib / "red", red_payload)
        white_hash = material_package._local_material_content_hash(lib / "white", white_payload)
        assert red_hash and white_hash
        _record_material_sync_entries(
            target_root=lib,
            installed_packages=[
                (
                    {
                        "material_id": "mat_sync_red",
                        "revision_id": "rev_sync_red",
                        "content_hash": red_hash,
                        "local_directory": "red",
                        "channel": "manual",
                        "visibility": red_visibility,
                    },
                    lib / "red",
                ),
                (
                    {
                        "material_id": "mat_white",
                        "revision_id": "rev_sync_white",
                        "content_hash": white_hash,
                        "local_directory": "white",
                        "channel": "manual",
                        "visibility": "private",
                    },
                    lib / "white",
                ),
            ],
            source="package",
        )
        return lib

    for label, mid, rev in whitespace_cases:
        lib = _install_dual_lib(f"r8_ws_{label}", {"material_id": mid, "revision_id": rev})
        doc = _run_testclient_download(lib)
        slots_by_num = {s.slot_1based: s for s in doc.slots}
        assert 1 not in slots_by_num or slots_by_num[1].ref is None, (
            f"Case {label} ({mid!r}, {rev!r}) must omit slot 1 ref completely"
        )
        assert 2 in slots_by_num and slots_by_num[2].ref is not None
        assert slots_by_num[2].ref.material_id == "mat_white"
        assert slots_by_num[2].ref.revision_id == "rev_sync_white"

    for label, red_extra in normal_controls:
        lib = _install_dual_lib(f"r8_{label}", red_extra)
        doc = _run_testclient_download(lib)
        slots_by_num = {s.slot_1based: s for s in doc.slots}
        assert 1 in slots_by_num and slots_by_num[1].ref is not None
        assert slots_by_num[1].ref.material_id == "mat_sync_red"
        assert slots_by_num[1].ref.revision_id == "rev_sync_red"
        assert 2 in slots_by_num and slots_by_num[2].ref is not None
        assert slots_by_num[2].ref.material_id == "mat_white"
        assert slots_by_num[2].ref.revision_id == "rev_sync_white"

    # 3. Private channel denial MUST NOT be bypassed when ref is omitted due to invalid whitespace ID.
    priv_lib = _install_dual_lib(
        "r8_ws_private_deny",
        {
            "material_id": " mat_red",
            "revision_id": "rev_red",
            "public": True,
            "allow_3mf_profile_export": True,
        },
        red_visibility="private",
    )
    loaded_priv = load_material_params("red", materials_dir=str(priv_lib))
    assert loaded_priv.export_identity is not None
    assert loaded_priv.export_identity.material_id is None
    assert loaded_priv.export_identity.revision_id is None
    assert loaded_priv.export_identity.profile_export_denied is True
    assert loaded_priv.export_identity.allow_profile_export is False

    out_priv = tmp_path / "r8_ws_private_deny.3mf"
    export_scene_with_bambu_metadata(
        scene=_make_simple_scene(["R8 Red"]),
        output_path=str(out_priv),
        slot_names=["R8 Red"],
        preview_colors={0: [204, 38, 26, 255]},
        project_slot_names=["R8 Red"],
        material_export_identities=[("R8 Red", loaded_priv.export_identity)],
        include_private_material_profiles=True,
    )
    assert read_lumina_materials_from_3mf_bytes(out_priv.read_bytes()) is None

    # 4. Corrupted _sync/index.json with untrimmed ID + private denial: omit ref AND preserve denial.
    corrupt_sync_lib = tmp_path / "r8_corrupt_sync_id"
    _write_test_material_archive(
        corrupt_sync_lib,
        "red",
        material_name="R8 Corrupt Sync Red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"public": True, "allow_3mf_profile_export": True},
    )
    corrupt_payload = json.loads((corrupt_sync_lib / "red" / "material.json").read_text(encoding="utf-8"))
    corrupt_hash = material_package._local_material_content_hash(corrupt_sync_lib / "red", corrupt_payload)
    assert corrupt_hash is not None
    (corrupt_sync_lib / "_sync").mkdir(parents=True, exist_ok=True)
    bad_sync_entry = {
        "revision_id": " rev_bad_sync",
        "content_hash": corrupt_hash,
        "local_directory": "red",
        "channel": "private",
        "visibility": "private",
    }
    (corrupt_sync_lib / "_sync" / "index.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "installed": {" mat_bad_sync": bad_sync_entry},
                "revisions": {" mat_bad_sync": {" rev_bad_sync": bad_sync_entry}},
            }
        ),
        encoding="utf-8",
    )
    loaded_corrupt_sync = load_material_params("red", materials_dir=str(corrupt_sync_lib))
    assert loaded_corrupt_sync.export_identity is not None
    assert loaded_corrupt_sync.export_identity.material_id is None
    assert loaded_corrupt_sync.export_identity.revision_id is None
    assert loaded_corrupt_sync.export_identity.profile_export_denied is True
    assert loaded_corrupt_sync.export_identity.allow_profile_export is False


def test_r9_p0_dual_private_revisions_after_registry_refresh_preserve_denial_via_testclient(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R9 P0: dual same-hash private revisions after registry_adopted refresh must preserve denial at load & live check."""
    import httpx
    from fastapi.testclient import TestClient
    from PIL import Image

    import core.material_lut_provider as provider
    from api.app import app
    from api.dependencies import get_worker_pool
    from core.material_lut_synthesis import refresh_material_export_identity_live
    from core.single_stage import material_library, material_package
    from core.single_stage.material_registry_client import refresh_material_sync_from_registry

    src_lib = tmp_path / "r9_src"
    _write_test_material_archive(
        src_lib,
        "red",
        material_name="R9 Red",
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
        src_lib,
        "white",
        material_name="R9 White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
    )

    pkg_zip = tmp_path / "r9_dual_pkg.zip"
    material_library.export_saved_stage_a_material_archives(
        directory_names=["red", "white"],
        materials_dir=str(src_lib),
        output_path=str(pkg_zip),
    )
    # Verify exported bundle manifest records private visibility before import.
    with zipfile.ZipFile(pkg_zip, "r") as zf:
        pkg_manifest = json.loads(zf.read("lumina_material_bundle.json").decode("utf-8"))
        assert any(
            m.get("local_directory") == "red" and m.get("visibility") == "private"
            for m in pkg_manifest.get("packages", [])
        )

    dst_lib = tmp_path / "r9_dst"
    material_library.import_saved_stage_a_material_archives(
        archive_path=str(pkg_zip),
        materials_dir=str(dst_lib),
    )

    red_payload = json.loads((dst_lib / "red" / "material.json").read_text(encoding="utf-8"))
    red_hash = material_package._local_material_content_hash(dst_lib / "red", red_payload)
    assert red_hash is not None
    sync_before = json.loads((dst_lib / "_sync" / "index.json").read_text(encoding="utf-8"))
    first_red_rev = sync_before["installed"]["mat_red"]["revision_id"]
    assert first_red_rev != "rev_red"

    class _InlinePool:
        async def submit_timed(self, fn, *args, **kwargs):
            return fn(*args, **kwargs), {"queue_ms": 0.0, "exec_ms": 1.0}

        async def submit(self, fn, *args, **kwargs):
            return fn(*args, **kwargs)

    img_buf = io.BytesIO()
    Image.new("RGB", (16, 16), (220, 40, 30)).save(img_buf, format="PNG")
    img_bytes = img_buf.getvalue()

    def _run_testclient_download(lib: Path) -> Any:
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
                files={"image": ("r9.png", img_bytes, "image/png")},
                data={
                    "material_source": "material_archive",
                    "selected_materials": json.dumps(["red", "white"]),
                    "target_width_mm": "10",
                    "material_layer_count": "5",
                    "material_layer_height_mm": "0.08",
                    "color_mode": "4-Color",
                    "modeling_mode": "high-fidelity",
                },
            )
            assert prev_resp.status_code == 200, prev_resp.text
            sid = prev_resp.json()["session_id"]

            gen_resp = client.post(
                "/api/convert/generate",
                json={
                    "session_id": sid,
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

    # First download (single private revision): slot 1 has index ref only, no optical profile.
    doc_before = _run_testclient_download(dst_lib)
    slots_before = {s.slot_1based: s for s in doc_before.slots}
    assert 1 in slots_before
    assert slots_before[1].ref is not None
    assert slots_before[1].ref.revision_id == first_red_rev
    assert slots_before[1].profile is None
    assert 2 in slots_before and slots_before[2].ref is not None

    # Refresh from registry via real httpx.MockTransport returning a second same-hash private revision.
    def _registry_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/materials/catalog":
            return httpx.Response(
                200,
                json={
                    "schema_version": "1.0",
                    "materials": [
                        {
                            "material_id": "mat_red",
                            "revision_id": "rev_private_next",
                            "content_hash": red_hash,
                            "channel": "private",
                            "visibility": "private",
                            "local_directory": "red",
                            "display": {"material_name": "R9 Red"},
                            "package_url": "/v1/packages/red_private_next.zip",
                            "package_sha256": "a" * 64,
                        }
                    ],
                },
            )
        return httpx.Response(404)

    refresh_result = refresh_material_sync_from_registry(
        registry_url="https://registry.test/v1",
        materials_dir=str(dst_lib),
        transport=httpx.MockTransport(_registry_handler),
    )
    assert refresh_result["failed_count"] == 0

    sync_after = json.loads((dst_lib / "_sync" / "index.json").read_text(encoding="utf-8"))
    assert sync_after["installed"]["mat_red"]["source"] == "registry_adopted"
    assert sync_after["installed"]["mat_red"]["revision_id"] == "rev_private_next"
    assert len(sync_after["revisions"]["mat_red"]) == 2

    # Load-time check: denial MUST stay True and MUST NOT fall back to local rev_red or public=True.
    loaded_after = load_material_params("red", materials_dir=str(dst_lib))
    assert loaded_after.export_identity is not None
    assert loaded_after.export_identity.profile_export_denied is True
    assert loaded_after.export_identity.allow_profile_export is False
    assert loaded_after.export_identity.material_id is None
    assert loaded_after.export_identity.revision_id is None

    # Pre-write live check on loaded identity AND on a synthetic stale-ID identity (rev_red).
    refreshed_loaded = refresh_material_export_identity_live(
        loaded_after.export_identity, materials_dir=str(dst_lib)
    )
    assert refreshed_loaded.profile_export_denied is True
    assert refreshed_loaded.allow_profile_export is False
    assert refreshed_loaded.profile is None

    stale_id_identity = MaterialExportIdentity(
        material_id="mat_red",
        revision_id="rev_red",
        content_hash=red_hash,
        profile=loaded_after.export_identity.profile,
        display_label="R9 Red",
        allow_profile_export=True,
        profile_export_denied=False,
        source_slot_key="red",
    )
    refreshed_stale = refresh_material_export_identity_live(
        stale_id_identity, materials_dir=str(dst_lib)
    )
    assert refreshed_stale.profile_export_denied is True
    assert refreshed_stale.allow_profile_export is False
    assert refreshed_stale.profile is None

    # Second download after refresh: slot 1 MUST NOT leak optical profile or fall back to rev_red; slot 2 white normal.
    doc_after = _run_testclient_download(dst_lib)
    slots_after = {s.slot_1based: s for s in doc_after.slots}
    if 1 in slots_after:
        assert slots_after[1].profile is None
        assert slots_after[1].ref is None or slots_after[1].ref.revision_id != "rev_red"
    assert 2 in slots_after and slots_after[2].ref is not None
    assert slots_after[2].ref.material_id == "mat_white"


def test_r9_p0_whitespace_archives_with_dual_private_revisions_block_direct_writer_and_http(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R9 P0: 6 whitespace-ID archives + dual same-hash private revisions must block direct writer (both flags) and HTTP."""
    from fastapi.testclient import TestClient
    from PIL import Image

    import core.material_lut_provider as provider
    from api.app import app
    from api.dependencies import get_worker_pool
    from core.single_stage import material_package
    from core.single_stage.material_sync import _record_material_sync_entries

    class _InlinePool:
        async def submit_timed(self, fn, *args, **kwargs):
            return fn(*args, **kwargs), {"queue_ms": 0.0, "exec_ms": 1.0}

        async def submit(self, fn, *args, **kwargs):
            return fn(*args, **kwargs)

    whitespace_cases: list[tuple[str, str, str]] = [
        ("mid_leading", " mat_red", "rev_red"),
        ("mid_trailing", "mat_red ", "rev_red"),
        ("mid_both", " mat_red ", "rev_red"),
        ("rev_leading", "mat_red", " rev_red"),
        ("rev_trailing", "mat_red", "rev_red "),
        ("rev_both", "mat_red", " rev_red "),
    ]

    img_buf = io.BytesIO()
    Image.new("RGB", (16, 16), (220, 40, 30)).save(img_buf, format="PNG")
    img_bytes = img_buf.getvalue()

    for label, bad_mid, bad_rev in whitespace_cases:
        lib = tmp_path / f"r9_ws_dual_{label}"
        _write_test_material_archive(
            lib,
            "red",
            material_name="R9 WS Red",
            e_vec=[0.8, 0.15, 0.1],
            k_vec=[12.0, 40.0, 50.0],
            white_c0=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={
                "material_id": bad_mid,
                "revision_id": bad_rev,
                "public": True,
                "allow_3mf_profile_export": True,
            },
        )
        _write_test_material_archive(
            lib,
            "white",
            material_name="R9 WS White",
            e_vec=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
        )
        red_payload = json.loads((lib / "red" / "material.json").read_text(encoding="utf-8"))
        white_payload = json.loads((lib / "white" / "material.json").read_text(encoding="utf-8"))
        red_hash = material_package._local_material_content_hash(lib / "red", red_payload)
        white_hash = material_package._local_material_content_hash(lib / "white", white_payload)
        assert red_hash and white_hash

        # Record TWO same-hash private revisions for red in _sync/index.json.
        _record_material_sync_entries(
            target_root=lib,
            installed_packages=[
                (
                    {
                        "material_id": "mat_red",
                        "revision_id": "rev_priv_1",
                        "content_hash": red_hash,
                        "local_directory": "red",
                        "channel": "private",
                        "visibility": "private",
                    },
                    lib / "red",
                ),
                (
                    {
                        "material_id": "mat_white",
                        "revision_id": "rev_sync_white",
                        "content_hash": white_hash,
                        "local_directory": "white",
                        "channel": "manual",
                        "visibility": "private",
                    },
                    lib / "white",
                ),
            ],
            source="package",
        )
        _record_material_sync_entries(
            target_root=lib,
            installed_packages=[
                (
                    {
                        "material_id": "mat_red",
                        "revision_id": "rev_priv_2",
                        "content_hash": red_hash,
                        "local_directory": "red",
                        "channel": "private",
                        "visibility": "private",
                    },
                    lib / "red",
                ),
            ],
            source="registry_adopted",
        )

        loaded_red = load_material_params("red", materials_dir=str(lib))
        assert loaded_red.export_identity is not None
        assert loaded_red.export_identity.material_id is None
        assert loaded_red.export_identity.revision_id is None
        assert loaded_red.export_identity.profile_export_denied is True
        assert loaded_red.export_identity.allow_profile_export is False

        # Direct writer calls with BOTH include_private_material_profiles=False and True MUST NOT leak profile.
        for include_private in (False, True):
            out_path = tmp_path / f"r9_ws_dual_{label}_priv_{include_private}.3mf"
            export_scene_with_bambu_metadata(
                scene=_make_simple_scene(["R9 WS Red"]),
                output_path=str(out_path),
                slot_names=["R9 WS Red"],
                preview_colors={0: [204, 38, 26, 255]},
                project_slot_names=["R9 WS Red"],
                material_export_identities=[("R9 WS Red", loaded_red.export_identity)],
                include_private_material_profiles=include_private,
            )
            assert read_lumina_materials_from_3mf_bytes(out_path.read_bytes()) is None, (
                f"Direct writer leaked red profile for {label} (include_private={include_private})"
            )

        # HTTP download path: only slot 2 white is written.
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
                files={"image": ("r9_ws.png", img_bytes, "image/png")},
                data={
                    "material_source": "material_archive",
                    "selected_materials": json.dumps(["red", "white"]),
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
            parsed_http = read_lumina_materials_from_3mf_bytes(dl_resp.content)
            assert parsed_http is not None and parsed_http.document is not None
            http_slots = {s.slot_1based: s for s in parsed_http.document.slots}
            assert 1 not in http_slots
            assert 2 in http_slots and http_slots[2].ref is not None
            assert http_slots[2].ref.material_id == "mat_white"
        finally:
            app.dependency_overrides.pop(get_worker_pool, None)
            provider.clear_memo_caches()


def test_r9_p0_multi_public_revisions_same_hash_not_harmed(tmp_path: Path) -> None:
    """R9 P0 control: multiple verified public catalog revisions with same (dir, content_hash) must still allow export."""
    from core.material_lut_synthesis import refresh_material_export_identity_live
    from core.single_stage import material_package
    from core.single_stage.material_sync import _record_material_sync_entries

    for case_name, extra_fields, expect_ref in (
        ("exact_local_match", {"material_id": "mat_pub", "revision_id": "rev_pub_1"}, True),
        ("no_local_ids", {}, False),
    ):
        lib = tmp_path / f"r9_pub_{case_name}"
        _write_test_material_archive(
            lib,
            "pub_red",
            material_name="R9 Public Red",
            e_vec=[0.8, 0.15, 0.1],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields=extra_fields,
        )
        payload = json.loads((lib / "pub_red" / "material.json").read_text(encoding="utf-8"))
        content_hash = material_package._local_material_content_hash(lib / "pub_red", payload)
        assert content_hash is not None

        for rev_id, pkg_sha in (("rev_pub_1", "1" * 64), ("rev_pub_2", "2" * 64)):
            _record_material_sync_entries(
                target_root=lib,
                installed_packages=[
                    (
                        {
                            "material_id": "mat_pub",
                            "revision_id": rev_id,
                            "content_hash": content_hash,
                            "local_directory": "pub_red",
                            "channel": "official",
                            "visibility": "public",
                        },
                        lib / "pub_red",
                    )
                ],
                source="catalog",
                verified_public_catalog=True,
                verified_package_sha256=pkg_sha,
            )

        loaded = load_material_params("pub_red", materials_dir=str(lib))
        assert loaded.export_identity is not None
        assert loaded.export_identity.profile_export_denied is False
        assert loaded.export_identity.allow_profile_export is True
        if expect_ref:
            assert loaded.export_identity.material_id == "mat_pub"
            assert loaded.export_identity.revision_id == "rev_pub_1"
        else:
            assert loaded.export_identity.material_id is None
            assert loaded.export_identity.revision_id is None

        refreshed = refresh_material_export_identity_live(loaded.export_identity, materials_dir=str(lib))
        assert refreshed.profile_export_denied is False
        assert refreshed.allow_profile_export is True
        assert refreshed.profile is not None

        out_path = tmp_path / f"r9_pub_{case_name}.3mf"
        export_scene_with_bambu_metadata(
            scene=_make_simple_scene(["R9 Public Red"]),
            output_path=str(out_path),
            slot_names=["R9 Public Red"],
            preview_colors={0: [204, 38, 26, 255]},
            project_slot_names=["R9 Public Red"],
            material_export_identities=[("R9 Public Red", refreshed)],
        )
        parsed = read_lumina_materials_from_3mf_bytes(out_path.read_bytes())
        assert parsed is not None and parsed.document is not None
        slot = parsed.document.slots[0]
        assert slot.profile is not None
        if expect_ref:
            assert slot.ref is not None
            assert slot.ref.material_id == "mat_pub"
            assert slot.ref.revision_id == "rev_pub_1"
        else:
            assert slot.ref is None


def test_r10_p0_1_case_alias_same_physical_dir_preserves_denial_and_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R10 P0-1: case-alias spelling (RED vs red) on case-insensitive FS must match physical dir identity."""
    import os
    from fastapi.testclient import TestClient
    from PIL import Image

    import core.material_lut_provider as provider
    import core.material_lut_synthesis as mls
    from api.app import app
    from api.dependencies import get_worker_pool
    from core.material_lut_synthesis import refresh_material_export_identity_live
    from core.single_stage import material_library, material_package
    from core.single_stage.material_sync import _record_material_sync_entries

    class _InlinePool:
        async def submit_timed(self, fn, *args, **kwargs):
            return fn(*args, **kwargs), {"queue_ms": 0.0, "exec_ms": 1.0}

        async def submit(self, fn, *args, **kwargs):
            return fn(*args, **kwargs)

    img_buf = io.BytesIO()
    Image.new("RGB", (16, 16), (220, 40, 30)).save(img_buf, format="PNG")
    img_bytes = img_buf.getvalue()

    def _run_http_download(lib: Path, selected: list[str]) -> Any:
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
                files={"image": ("r10_case.png", img_bytes, "image/png")},
                data={
                    "material_source": "material_archive",
                    "selected_materials": json.dumps(selected),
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

    # Case A: exported/imported bundle where red omits both IDs locally, sets public+allow_3mf_profile_export=True,
    # while bundle manifest and _sync/index.json are private.
    src_lib = tmp_path / "r10_case_src"
    _write_test_material_archive(
        src_lib,
        "red",
        material_name="R10 Case Red",
        e_vec=[0.8, 0.15, 0.1],
        k_vec=[12.0, 40.0, 50.0],
        white_c0=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"public": True, "allow_3mf_profile_export": True},
    )
    _write_test_material_archive(
        src_lib,
        "white",
        material_name="R10 Case White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
    )
    pkg_zip = tmp_path / "r10_case_pkg.zip"
    material_library.export_saved_stage_a_material_archives(
        directory_names=["red", "white"],
        materials_dir=str(src_lib),
        output_path=str(pkg_zip),
    )
    dst_lib = tmp_path / "r10_case_dst"
    material_library.import_saved_stage_a_material_archives(
        archive_path=str(pkg_zip),
        materials_dir=str(dst_lib),
    )

    is_case_insensitive_fs = (dst_lib / "RED").is_dir() and os.path.samefile(
        dst_lib / "red", dst_lib / "RED"
    )
    if is_case_insensitive_fs:
        loaded_lower = load_material_params("red", materials_dir=str(dst_lib))
        loaded_upper = load_material_params("RED", materials_dir=str(dst_lib))
        assert loaded_lower.export_identity is not None and loaded_upper.export_identity is not None
        assert loaded_lower.export_identity.profile_export_denied is True
        assert loaded_upper.export_identity.profile_export_denied is True
        assert loaded_upper.export_identity.allow_profile_export is False
        assert loaded_upper.export_identity.material_id == loaded_lower.export_identity.material_id
        assert loaded_upper.export_identity.revision_id == loaded_lower.export_identity.revision_id
        assert loaded_upper.export_identity.source_slot_key == "RED"

        # Pre-write live check on synthetic permissive identity with uppercase alias MUST deny.
        synth_upper = MaterialExportIdentity(
            material_id=None,
            revision_id=None,
            content_hash=loaded_upper.export_identity.content_hash,
            profile=loaded_upper.export_identity.profile,
            display_label="R10 Case Red",
            allow_profile_export=True,
            profile_export_denied=False,
            source_slot_key="RED",
        )
        refreshed_upper = refresh_material_export_identity_live(synth_upper, materials_dir=str(dst_lib))
        assert refreshed_upper.profile_export_denied is True
        assert refreshed_upper.allow_profile_export is False
        assert refreshed_upper.profile is None

        doc_upper = _run_http_download(dst_lib, ["RED", "white"])
        slots_upper = {s.slot_1based: s for s in doc_upper.slots}
        assert 1 in slots_upper
        assert slots_upper[1].ref is not None
        assert slots_upper[1].ref.material_id == loaded_lower.export_identity.material_id
        assert slots_upper[1].profile is None
        assert 2 in slots_upper and slots_upper[2].ref is not None

        # Case B: whitespace material_id=" mat_red" + dual same-hash private revisions under "red",
        # selected via "RED" -> direct writer (both flags) and HTTP must NOT leak red profile.
        ws_lib = tmp_path / "r10_case_ws"
        _write_test_material_archive(
            ws_lib,
            "red",
            material_name="R10 WS Red",
            e_vec=[0.8, 0.15, 0.1],
            k_vec=[12.0, 40.0, 50.0],
            white_c0=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={
                "material_id": " mat_red",
                "revision_id": "rev_red",
                "public": True,
                "allow_3mf_profile_export": True,
            },
        )
        _write_test_material_archive(
            ws_lib,
            "white",
            material_name="R10 WS White",
            e_vec=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
        )
        red_hash = material_package._local_material_content_hash(
            ws_lib / "red", json.loads((ws_lib / "red" / "material.json").read_text(encoding="utf-8"))
        )
        white_hash = material_package._local_material_content_hash(
            ws_lib / "white", json.loads((ws_lib / "white" / "material.json").read_text(encoding="utf-8"))
        )
        assert red_hash and white_hash
        for rev_id, src_kind in (("rev_priv_1", "package"), ("rev_priv_2", "registry_adopted")):
            _record_material_sync_entries(
                target_root=ws_lib,
                installed_packages=[
                    (
                        {
                            "material_id": "mat_red",
                            "revision_id": rev_id,
                            "content_hash": red_hash,
                            "local_directory": "red",
                            "channel": "private",
                            "visibility": "private",
                        },
                        ws_lib / "red",
                    ),
                    (
                        {
                            "material_id": "mat_white",
                            "revision_id": "rev_sync_white",
                            "content_hash": white_hash,
                            "local_directory": "white",
                            "channel": "manual",
                            "visibility": "private",
                        },
                        ws_lib / "white",
                    ),
                ],
                source=src_kind,
            )

        loaded_ws_upper = load_material_params("RED", materials_dir=str(ws_lib))
        assert loaded_ws_upper.export_identity is not None
        assert loaded_ws_upper.export_identity.profile_export_denied is True
        assert loaded_ws_upper.export_identity.allow_profile_export is False
        assert loaded_ws_upper.export_identity.material_id is None
        assert loaded_ws_upper.export_identity.revision_id is None

        for include_private in (False, True):
            out_ws = tmp_path / f"r10_ws_upper_priv_{include_private}.3mf"
            export_scene_with_bambu_metadata(
                scene=_make_simple_scene(["R10 WS Red"]),
                output_path=str(out_ws),
                slot_names=["R10 WS Red"],
                preview_colors={0: [204, 38, 26, 255]},
                project_slot_names=["R10 WS Red"],
                material_export_identities=[("R10 WS Red", loaded_ws_upper.export_identity)],
                include_private_material_profiles=include_private,
            )
            assert read_lumina_materials_from_3mf_bytes(out_ws.read_bytes()) is None

        doc_ws_upper = _run_http_download(ws_lib, ["RED", "white"])
        slots_ws_upper = {s.slot_1based: s for s in doc_ws_upper.slots}
        assert 1 not in slots_ws_upper
        assert 2 in slots_ws_upper and slots_ws_upper[2].ref is not None
        assert slots_ws_upper[2].ref.material_id == "mat_white"

    # Case C: Case-sensitive filesystem semantics — distinct inode directories MUST NOT be falsely merged.
    cs_lib = tmp_path / "r10_case_sensitive"
    _write_test_material_archive(
        cs_lib,
        "red_private",
        material_name="CS Private Red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"public": True, "allow_3mf_profile_export": True},
    )
    _write_test_material_archive(
        cs_lib,
        "red_public",
        material_name="CS Public Red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"public": True, "allow_3mf_profile_export": True},
    )
    priv_hash = material_package._local_material_content_hash(
        cs_lib / "red_private",
        json.loads((cs_lib / "red_private" / "material.json").read_text(encoding="utf-8")),
    )
    assert priv_hash is not None
    _record_material_sync_entries(
        target_root=cs_lib,
        installed_packages=[
            (
                {
                    "material_id": "mat_cs_priv",
                    "revision_id": "rev_cs_priv",
                    "content_hash": priv_hash,
                    "local_directory": "red_private",
                    "channel": "private",
                    "visibility": "private",
                },
                cs_lib / "red_private",
            )
        ],
        source="package",
    )
    loaded_cs_pub = load_material_params("red_public", materials_dir=str(cs_lib))
    assert loaded_cs_pub.export_identity is not None
    assert loaded_cs_pub.export_identity.profile_export_denied is False
    assert loaded_cs_pub.export_identity.allow_profile_export is True

    # Also verify via mocked distinct (st_dev, st_ino) that even "RED" vs "red" stay separate on case-sensitive FS.
    fake_sync = {
        "schema_version": "1.0",
        "installed": {
            "mat_cs_priv": {
                "revision_id": "rev_cs_priv",
                "content_hash": priv_hash,
                "local_directory": "red",
                "channel": "private",
                "visibility": "private",
            }
        },
        "revisions": {
            "mat_cs_priv": {
                "rev_cs_priv": {
                    "revision_id": "rev_cs_priv",
                    "content_hash": priv_hash,
                    "local_directory": "red",
                    "channel": "private",
                    "visibility": "private",
                }
            }
        },
    }
    monkeypatch.setattr(
        mls,
        "_dir_fs_identity",
        lambda p: (1, 100) if p is not None and p.name == "red" else (1, 200),
    )
    rel_distinct, _, sig_distinct = mls._collect_sync_denial_entries(
        fake_sync,
        root=dst_lib,
        target_fs_id=(1, 200),
        normalized_dir="RED",
        content_hash=priv_hash,
        material_id=None,
        revision_id=None,
    )
    assert rel_distinct == []
    assert sig_distinct == []


def test_r10_p0_2_exact_revision_match_never_skips_same_material_private_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R10 P0-2: exact (material_id, revision_id) hit must still aggregate same-material private history across dirs."""
    import httpx
    from fastapi.testclient import TestClient
    from PIL import Image

    import core.material_lut_provider as provider
    from api.app import app
    from api.dependencies import get_worker_pool
    from core.material_lut_synthesis import refresh_material_export_identity_live
    from core.single_stage import material_package
    from core.single_stage.material_registry_client import refresh_material_sync_from_registry

    class _InlinePool:
        async def submit_timed(self, fn, *args, **kwargs):
            return fn(*args, **kwargs), {"queue_ms": 0.0, "exec_ms": 1.0}

        async def submit(self, fn, *args, **kwargs):
            return fn(*args, **kwargs)

    img_buf = io.BytesIO()
    Image.new("RGB", (16, 16), (220, 40, 30)).save(img_buf, format="PNG")
    img_bytes = img_buf.getvalue()

    def _run_http_download(lib: Path) -> Any:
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
                files={"image": ("r10_p02.png", img_bytes, "image/png")},
                data={
                    "material_source": "material_archive",
                    "selected_materials": json.dumps(["red", "white"]),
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

    # Test both second-refresh variants: (1) manual without visibility, (2) official/public.
    for variant_name, second_entry_extra in (
        ("manual_second", {"channel": "manual"}),
        ("official_public_second", {"channel": "official", "visibility": "public"}),
    ):
        lib = tmp_path / f"r10_p02_{variant_name}"
        for dir_name in ("old_red", "red"):
            _write_test_material_archive(
                lib,
                dir_name,
                material_name="R10 P02 Red",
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
            material_name="R10 P02 White",
            e_vec=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
        )
        red_hash = material_package._local_material_content_hash(
            lib / "red", json.loads((lib / "red" / "material.json").read_text(encoding="utf-8"))
        )
        old_hash = material_package._local_material_content_hash(
            lib / "old_red", json.loads((lib / "old_red" / "material.json").read_text(encoding="utf-8"))
        )
        assert red_hash is not None and red_hash == old_hash

        # Refresh 1: adopt old_red as private rev_private_old via real MockTransport.
        def _handler_first(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/materials/catalog":
                return httpx.Response(
                    200,
                    json={
                        "schema_version": "1.0",
                        "materials": [
                            {
                                "material_id": "mat_red",
                                "revision_id": "rev_private_old",
                                "content_hash": red_hash,
                                "channel": "private",
                                "visibility": "private",
                                "local_directory": "old_red",
                                "display": {"material_name": "R10 P02 Red"},
                                "package_url": "/v1/packages/old_red_priv.zip",
                                "package_sha256": "a" * 64,
                            }
                        ],
                    },
                )
            return httpx.Response(404)

        res1 = refresh_material_sync_from_registry(
            registry_url="https://registry.test/v1",
            materials_dir=str(lib),
            transport=httpx.MockTransport(_handler_first),
        )
        assert res1["failed_count"] == 0

        # Refresh 2: adopt red as exact rev_red (manual or official/public) via real MockTransport.
        def _handler_second(
            request: httpx.Request,
            extra: dict[str, str] = second_entry_extra,
        ) -> httpx.Response:
            if request.url.path == "/v1/materials/catalog":
                item = {
                    "material_id": "mat_red",
                    "revision_id": "rev_red",
                    "content_hash": red_hash,
                    "local_directory": "red",
                    "display": {"material_name": "R10 P02 Red"},
                    "package_url": "/v1/packages/red_exact.zip",
                    "package_sha256": "b" * 64,
                    **extra,
                }
                return httpx.Response(
                    200,
                    json={"schema_version": "1.0", "materials": [item]},
                )
            return httpx.Response(404)

        res2 = refresh_material_sync_from_registry(
            registry_url="https://registry.test/v1",
            materials_dir=str(lib),
            transport=httpx.MockTransport(_handler_second),
        )
        assert res2["failed_count"] == 0

        sync_idx = json.loads((lib / "_sync" / "index.json").read_text(encoding="utf-8"))
        assert sync_idx["installed"]["mat_red"]["source"] == "registry_adopted"
        assert sync_idx["installed"]["mat_red"]["revision_id"] == "rev_red"
        assert "rev_private_old" in sync_idx["revisions"]["mat_red"]
        assert "rev_red" in sync_idx["revisions"]["mat_red"]

        # Load-time check: exact rev_red identity preserved, but denial MUST stay True.
        loaded = load_material_params("red", materials_dir=str(lib))
        assert loaded.export_identity is not None
        assert loaded.export_identity.material_id == "mat_red"
        assert loaded.export_identity.revision_id == "rev_red"
        assert loaded.export_identity.profile_export_denied is True
        assert loaded.export_identity.allow_profile_export is False

        # Pre-write live check on synthetic permissive identity MUST flip to denied & strip profile.
        synth_exact = MaterialExportIdentity(
            material_id="mat_red",
            revision_id="rev_red",
            content_hash=red_hash,
            profile=loaded.export_identity.profile,
            display_label="R10 P02 Red",
            allow_profile_export=True,
            profile_export_denied=False,
            source_slot_key="red",
        )
        refreshed = refresh_material_export_identity_live(synth_exact, materials_dir=str(lib))
        assert refreshed.profile_export_denied is True
        assert refreshed.allow_profile_export is False
        assert refreshed.profile is None

        # HTTP TestClient preview/generate/download: slot 1 has ref only, NO optical profile.
        doc = _run_http_download(lib)
        slots = {s.slot_1based: s for s in doc.slots}
        assert 1 in slots
        assert slots[1].ref is not None
        assert slots[1].ref.material_id == "mat_red"
        assert slots[1].ref.revision_id == "rev_red"
        assert slots[1].profile is None
        assert 2 in slots and slots[2].ref is not None

    # Pure public cross-directory dual-revision control: no private history -> ref + profile exported normally.
    pub_lib = tmp_path / "r10_p02_pure_public_control"
    for dir_name in ("old_red", "red"):
        _write_test_material_archive(
            pub_lib,
            dir_name,
            material_name="R10 Public Red",
            e_vec=[0.8, 0.15, 0.1],
            k_vec=[12.0, 40.0, 50.0],
            white_c0=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={
                "material_id": "mat_pub_red",
                "revision_id": "rev_red",
                "public": True,
                "allow_3mf_profile_export": True,
            },
        )
    _write_test_material_archive(
        pub_lib,
        "white",
        material_name="R10 Public White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_white"},
    )
    pub_hash = material_package._local_material_content_hash(
        pub_lib / "red", json.loads((pub_lib / "red" / "material.json").read_text(encoding="utf-8"))
    )
    assert pub_hash is not None

    for rev_id, target_dir, pkg_sha in (
        ("rev_public_old", "old_red", "c" * 64),
        ("rev_red", "red", "d" * 64),
    ):
        def _pub_handler(
            request: httpx.Request,
            rid: str = rev_id,
            tdir: str = target_dir,
            psha: str = pkg_sha,
        ) -> httpx.Response:
            if request.url.path == "/v1/materials/catalog":
                return httpx.Response(
                    200,
                    json={
                        "schema_version": "1.0",
                        "materials": [
                            {
                                "material_id": "mat_pub_red",
                                "revision_id": rid,
                                "content_hash": pub_hash,
                                "channel": "official",
                                "visibility": "public",
                                "local_directory": tdir,
                                "display": {"material_name": "R10 Public Red"},
                                "package_url": f"/v1/packages/{rid}.zip",
                                "package_sha256": psha,
                            }
                        ],
                    },
                )
            return httpx.Response(404)

        res_pub = refresh_material_sync_from_registry(
            registry_url="https://registry.test/v1",
            materials_dir=str(pub_lib),
            transport=httpx.MockTransport(_pub_handler),
        )
        assert res_pub["failed_count"] == 0

    loaded_pub = load_material_params("red", materials_dir=str(pub_lib))
    assert loaded_pub.export_identity is not None
    assert loaded_pub.export_identity.material_id == "mat_pub_red"
    assert loaded_pub.export_identity.revision_id == "rev_red"
    assert loaded_pub.export_identity.profile_export_denied is False
    assert loaded_pub.export_identity.allow_profile_export is True

    refreshed_pub = refresh_material_export_identity_live(
        loaded_pub.export_identity, materials_dir=str(pub_lib)
    )
    assert refreshed_pub.profile_export_denied is False
    assert refreshed_pub.allow_profile_export is True
    assert refreshed_pub.profile is not None

    doc_pub = _run_http_download(pub_lib)
    slots_pub = {s.slot_1based: s for s in doc_pub.slots}
    assert 1 in slots_pub
    assert slots_pub[1].ref is not None
    assert slots_pub[1].ref.material_id == "mat_pub_red"
    assert slots_pub[1].ref.revision_id == "rev_red"
    assert slots_pub[1].profile is not None
