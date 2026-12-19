"""Pipeline locks, cache, color-card, and explicit ID tests for lumina_3mf_metadata v2."""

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


def test_p1_1_preview_revision_lock_blocks_inplace_swap_in_pipeline_and_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.material_lut_provider import load_materials
    from core.material_lut_synthesis import (
        capture_locked_material_revisions,
        verify_locked_material_revisions,
    )
    from core.pipeline._input_validation_common import _apply_material_archive_branch
    import logging

    mat_dir = _write_test_material_archive(
        tmp_path,
        "swap_red",
        material_name="Swap Red",
        e_vec=[0.8, 0.1, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_swap", "revision_id": "rev_before"},
    )
    before_mats = load_materials(["swap_red"], materials_dir=str(tmp_path))
    locked = capture_locked_material_revisions(before_mats)
    assert locked[0]["revision_id"] == "rev_before"
    assert verify_locked_material_revisions(locked, before_mats) is None

    # In-place swap to rev_after and modified E
    _write_test_material_archive(
        tmp_path,
        "swap_red",
        material_name="Swap Red",
        e_vec=[0.5, 0.2, 0.2],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_swap", "revision_id": "rev_after"},
    )
    after_mats = load_materials(["swap_red"], materials_dir=str(tmp_path))
    assert after_mats[0].export_identity is not None
    assert after_mats[0].export_identity.revision_id == "rev_after"

    # Pipeline validation blocks mismatch
    ctx: dict = {
        "selected_materials": ["swap_red"],
        "materials_dir": str(tmp_path),
        "selected_material_revisions": locked,
    }
    status = _apply_material_archive_branch(
        ctx,
        log=logging.getLogger(__name__),
        event_prefix="s01",
        default_layer_count=5,
        default_layer_height_mm=0.08,
    )
    assert status == "error"
    assert "changed since preview" in str(ctx.get("error", ""))

    # HTTP /api/convert/generate also returns 409 Conflict when locked session revision mismatches disk
    from fastapi.testclient import TestClient
    import api.app as app_mod
    from api.dependencies import get_session_store

    store = get_session_store()
    sid = "test-p1-1-swap-session"
    store.put(sid, "image_path", str(tmp_path / "dummy.png"))
    (tmp_path / "dummy.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    store.put(sid, "lut_path", "__material_archive__")
    store.put(sid, "material_source", "material_archive")
    store.put(sid, "project_materials_dir", str(tmp_path))
    store.put(sid, "selected_materials", ["swap_red"])
    store.put(sid, "selected_material_revisions", locked)
    import numpy as np

    store.put(
        sid,
        "preview_cache",
        {
            "slot_names": ["Swap Red"],
            "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": np.zeros((4, 4, 5), dtype=np.int32),
        },
    )
    store.put(sid, "color_mode", "4-Color")
    store.put(sid, "modeling_mode", "high-fidelity")

    client = TestClient(app_mod.app)
    try:
        resp = client.post(
            "/api/convert/generate",
            json={
                "session_id": sid,
                "params": {
                    "lut_name": "__material_archive__",
                    "target_width_mm": 10.0,
                    "color_mode": "4-Color (CMYW)",
                    "modeling_mode": "high-fidelity",
                },
            },
        )
    finally:
        if hasattr(store, "cleanup_session"):
            store.cleanup_session(sid)
    assert resp.status_code == 409, resp.text
    assert "changed since preview" in resp.text


def test_p1_2_history_revisions_cross_name_conflict_and_unverified_package_sha256(tmp_path: Path) -> None:
    from core.single_stage import material_package, material_sync

    # 1. Historical revisions h1 and h2 of same material_id both resolve uniquely when selected together.
    dir_h1 = _write_test_material_archive(
        tmp_path,
        "hist/red_h1",
        material_name="Red H1",
        e_vec=[0.8, 0.1, 0.1],
        black_c0=[0.02, 0.02, 0.02],
    )
    dir_h2 = _write_test_material_archive(
        tmp_path,
        "hist/red_h2",
        material_name="Red H2",
        e_vec=[0.75, 0.12, 0.12],
        black_c0=[0.02, 0.02, 0.02],
    )
    ch_h1 = material_package._local_material_content_hash(
        dir_h1, json.loads((dir_h1 / "material.json").read_text(encoding="utf-8"))
    )
    ch_h2 = material_package._local_material_content_hash(
        dir_h2, json.loads((dir_h2 / "material.json").read_text(encoding="utf-8"))
    )
    # Import h1 then h2 so installed only holds h2 while revisions holds both h1 and h2.
    material_sync._record_material_sync_entries(
        target_root=tmp_path,
        installed_packages=[
            (
                {
                    "material_id": "mat_hist_red",
                    "revision_id": "rev_h1",
                    "content_hash": ch_h1,
                    "channel": "official",
                    "display": {"material_name": "Red H1"},
                },
                dir_h1,
            )
        ],
        source="catalog",
        verified_public_catalog=True,
        verified_package_sha256="1" * 64,
    )
    material_sync._record_material_sync_entries(
        target_root=tmp_path,
        installed_packages=[
            (
                {
                    "material_id": "mat_hist_red",
                    "revision_id": "rev_h2",
                    "content_hash": ch_h2,
                    "channel": "official",
                    "display": {"material_name": "Red H2"},
                },
                dir_h2,
            )
        ],
        source="catalog",
        verified_public_catalog=True,
        verified_package_sha256="2" * 64,
    )
    p1 = load_material_params("hist/red_h1", materials_dir=str(tmp_path))
    p2 = load_material_params("hist/red_h2", materials_dir=str(tmp_path))
    assert p1.export_identity is not None and p1.export_identity.revision_id == "rev_h1"
    assert p1.export_identity.package_sha256 == "1" * 64
    assert p2.export_identity is not None and p2.export_identity.revision_id == "rev_h2"
    assert p2.export_identity.package_sha256 == "2" * 64

    out_hist = tmp_path / "hist_both.3mf"
    export_scene_with_bambu_metadata(
        scene=_make_simple_scene(["Red H1", "Red H2"]),
        output_path=str(out_hist),
        slot_names=["Red H1", "Red H2"],
        preview_colors={0: [210, 20, 20, 255], 1: [190, 30, 30, 255]},
        project_slot_names=["Red H1", "Red H2"],
        material_export_identities=[("Red H1", p1.export_identity), ("Red H2", p2.export_identity)],
    )
    parsed_hist = read_lumina_materials_from_3mf_bytes(out_hist.read_bytes())
    assert parsed_hist is not None and parsed_hist.document is not None
    assert [s.ref.revision_id for s in parsed_hist.document.slots if s.ref] == ["rev_h1", "rev_h2"]

    # 2. Different slot names with SAME (material_id, revision_id) but DIFFERENT content_hash -> CONFLICT!
    with pytest.raises(MaterialIdentityConflictError):
        export_scene_with_bambu_metadata(
            scene=_make_simple_scene(["Slot Alpha", "Slot Beta"]),
            output_path=str(tmp_path / "cross_name_conflict.3mf"),
            slot_names=["Slot Alpha", "Slot Beta"],
            preview_colors={0: [255, 0, 0, 255], 1: [0, 255, 0, 255]},
            project_slot_names=["Slot Alpha", "Slot Beta"],
            material_export_identities=[
                (
                    "Slot Alpha",
                    MaterialExportIdentity(
                        material_id="mat_same",
                        revision_id="rev_same",
                        content_hash=f"sha256:{'a' * 64}",
                    ),
                ),
                (
                    "Slot Beta",
                    MaterialExportIdentity(
                        material_id="mat_same",
                        revision_id="rev_same",
                        content_hash=f"sha256:{'b' * 64}",
                    ),
                ),
            ],
        )

    # Same (material_id, revision_id) and SAME content_hash with different package_sha256 (repack) -> ALLOWED!
    out_repack = tmp_path / "repack_ok.3mf"
    export_scene_with_bambu_metadata(
        scene=_make_simple_scene(["Repack A", "Repack B"]),
        output_path=str(out_repack),
        slot_names=["Repack A", "Repack B"],
        preview_colors={0: [255, 0, 0, 255], 1: [255, 10, 10, 255]},
        project_slot_names=["Repack A", "Repack B"],
        material_export_identities=[
            (
                "Repack A",
                MaterialExportIdentity(
                    material_id="mat_repack",
                    revision_id="rev_repack",
                    content_hash=_VALID_CONTENT_HASH,
                    package_sha256="c" * 64,
                ),
            ),
            (
                "Repack B",
                MaterialExportIdentity(
                    material_id="mat_repack",
                    revision_id="rev_repack",
                    content_hash=_VALID_CONTENT_HASH,
                    package_sha256="d" * 64,
                ),
            ),
        ],
    )
    parsed_repack = read_lumina_materials_from_3mf_bytes(out_repack.read_bytes())
    assert parsed_repack is not None and parsed_repack.document is not None
    assert [s.ref.package_sha256 for s in parsed_repack.document.slots if s.ref] == ["c" * 64, "d" * 64]

    # 3. Hand-filled fake package_sha256 in local material.json is IGNORED (not emitted).
    _write_test_material_archive(
        tmp_path,
        "fake_pkg_sha",
        material_name="Fake Pkg Sha",
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={
            "material_id": "mat_local_fake",
            "revision_id": "rev_local_fake",
            "package_sha256": "c" * 64,
        },
    )
    loaded_fake = load_material_params("fake_pkg_sha", materials_dir=str(tmp_path))
    assert loaded_fake.export_identity is not None
    assert loaded_fake.export_identity.package_sha256 is None
    assert loaded_fake.export_identity.content_hash is not None


def test_p1_4_opt_out_and_out_of_scope_skip_registration_and_conflicts(tmp_path: Path) -> None:
    scene = _make_simple_scene(["White"])
    preview_colors = {0: [255, 255, 255, 255]}
    conflicting = [
        (
            "White",
            MaterialExportIdentity(
                material_id="mat_white",
                revision_id="rev_A",
                content_hash=_VALID_CONTENT_HASH,
            ),
        ),
        (
            "White",
            MaterialExportIdentity(
                material_id="mat_white",
                revision_id="rev_B",
                content_hash=f"sha256:{'e' * 64}",
            ),
        ),
    ]

    # 1. Explicit switch off with conflicting identities -> NO conflict raised, NO v2 part!
    out_off = tmp_path / "switch_off_conflict.3mf"
    export_scene_with_bambu_metadata(
        scene=scene,
        output_path=str(out_off),
        slot_names=["White"],
        preview_colors=preview_colors,
        project_slot_names=["White"],
        material_export_identities=conflicting,
        embed_lumina_materials_metadata=False,
    )
    assert out_off.is_file()
    assert read_lumina_materials_from_3mf_bytes(out_off.read_bytes()) is None

    # 2. Relief mode with conflicting identities -> NO conflict raised, NO v2 part!
    out_relief = tmp_path / "relief_conflict.3mf"
    export_scene_with_bambu_metadata(
        scene=scene,
        output_path=str(out_relief),
        slot_names=["White"],
        preview_colors=preview_colors,
        project_slot_names=["White"],
        material_export_identities=conflicting,
        enable_relief=True,
    )
    assert out_relief.is_file()
    assert read_lumina_materials_from_3mf_bytes(out_relief.read_bytes()) is None

    # 3. Separate backing project -> NO conflict raised, NO v2 part in either project!
    sep_scene = trimesh.Scene()
    color_mesh = trimesh.creation.box(extents=(10.0, 10.0, 0.4))
    color_mesh.metadata["bambu_material_name"] = "White"
    backing_mesh = trimesh.creation.box(extents=(10.0, 10.0, 1.0))
    backing_mesh.metadata["bambu_material_name"] = "White"
    backing_mesh.metadata["lumina_print_role"] = "backing"
    sep_scene.add_geometry(color_mesh, node_name="White", geom_name="White")
    sep_scene.add_geometry(backing_mesh, node_name="Backing", geom_name="Backing")
    out_sep = tmp_path / "separate_backing.3mf"
    exported_sep = export_scene_with_bambu_metadata(
        scene=sep_scene,
        output_path=str(out_sep),
        slot_names=["White", "Backing"],
        preview_colors=preview_colors,
        project_slot_names=["White"],
        material_export_identities=conflicting,
        backing_output="separate_project",
    )
    sep_path = Path(exported_sep)
    assert sep_path.is_file()
    with zipfile.ZipFile(sep_path, "r") as outer_zf:
        for member_name in outer_zf.namelist():
            if member_name.endswith(".3mf"):
                assert read_lumina_materials_from_3mf_bytes(outer_zf.read(member_name)) is None

    # 4. S09 run() skips v2 for puzzle piece (export_only_3mf_path) and batch item (batch_preview=True).
    from core.pipeline import s09_export_3mf
    from config import ModelingMode

    for label, extra_ctx in (
        ("puzzle_piece", {"export_only_3mf_path": str(tmp_path / "piece-A1.3mf")}),
        ("batch_item", {"batch_preview": True}),
    ):
        piece_scene = _make_simple_scene(["White"])
        s09_ctx: dict = {
            "scene": piece_scene,
            "slot_names": ["White"],
            "valid_slot_names": ["White"],
            "preview_colors": preview_colors,
            "color_mode": "4-Color",
            "modeling_mode": ModelingMode.HIGH_FIDELITY,
            "target_w": 100,
            "pixel_scale": 0.1,
            "total_layers": 10,
            "color_layers": 5,
            "layer_height_mm": 0.08,
            "material_source": "material_archive",
            "material_export_identities": conflicting,
            "image_path": str(tmp_path / "img.png"),
            "bambu_base_height_mm": 0.4,
            "bambu_color_height_mm": 0.4,
            "bambu_face_orientation": "down",
            "structure_mode": "Single-sided",
            "enable_relief": False,
            **extra_ctx,
        }
        res_ctx = s09_export_3mf.run(s09_ctx)
        assert not res_ctx.get("error"), res_ctx.get("error")
        produced = Path(res_ctx["out_path"])
        assert produced.is_file()
        assert read_lumina_materials_from_3mf_bytes(produced.read_bytes()) is None


def test_r3_p1_2_preview_route_worker_lock_and_custom_stage_a_params_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient
    from PIL import Image
    import api.routers.converter.preview as preview_router
    import api.routers.converter.generate as generate_router
    from api.app import app
    from api.workers.converter_workers import worker_generate_preview
    from core.material_lut_provider import load_materials

    # Part A: Custom stage_a_params_file ("params/custom.json") must invalidate hot cache on disk edit.
    custom_root = tmp_path / "custom_params_lib"
    mat_dir = _write_test_material_archive(
        custom_root,
        "custom_red",
        material_name="Custom Red",
        e_vec=[0.85, 0.1, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"stage_a_params_file": "params/custom.json"},
    )
    (mat_dir / "params").mkdir(parents=True, exist_ok=True)
    custom_params_path = mat_dir / "params" / "custom.json"
    custom_params_path.write_text((mat_dir / "stage_A_parameters.json").read_text(encoding="utf-8"), encoding="utf-8")
    (mat_dir / "stage_A_parameters.json").unlink()

    hot_before = load_materials(["custom_red"], materials_dir=str(custom_root), use_cache=True)
    assert hot_before[0].E[0] == pytest.approx(0.85)
    hash_before = hot_before[0].export_identity.content_hash if hot_before[0].export_identity else None

    # Mutate only params/custom.json E[0] -> 0.20
    params_obj = json.loads(custom_params_path.read_text(encoding="utf-8"))
    params_obj["parameters"]["channels"][0]["E"][0] = 0.20
    custom_params_path.write_text(json.dumps(params_obj), encoding="utf-8")

    hot_after = load_materials(["custom_red"], materials_dir=str(custom_root), use_cache=True)
    assert hot_after[0].E[0] == pytest.approx(0.20)
    hash_after = hot_after[0].export_identity.content_hash if hot_after[0].export_identity else None
    assert hash_after != hash_before

    # Part B: Real /api/convert/preview route with inline production worker; swap disk AFTER worker returns
    # and BEFORE route stores session lock -> session lock MUST keep rev_before and /generate MUST return 409!
    race_root = tmp_path / "race_lib"
    race_dir = _write_test_material_archive(
        race_root,
        "race_red",
        material_name="Race Red",
        e_vec=[0.85, 0.1, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_race", "revision_id": "rev_before"},
    )
    _write_test_material_archive(
        race_root,
        "race_white",
        material_name="Race White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_race_w", "revision_id": "rev_w1"},
    )

    monkeypatch.setattr("config.MATERIALS_DIR", str(race_root))
    monkeypatch.setattr("core.material_lut_synthesis.MATERIALS_DIR", str(race_root))
    monkeypatch.setattr("core.material_lut_provider.MATERIALS_DIR", str(race_root))
    monkeypatch.setattr("core.single_stage.material_files.MATERIALS_DIR", str(race_root))

    class _InlinePool:
        async def submit_timed(self, fn, *args, **kwargs):
            res = fn(*args, **kwargs)
            # Mutate disk material right AFTER worker_generate_preview finishes, BEFORE route saves lock!
            if fn is worker_generate_preview:
                mat_json = json.loads((race_dir / "material.json").read_text(encoding="utf-8"))
                mat_json["revision_id"] = "rev_after"
                (race_dir / "material.json").write_text(json.dumps(mat_json), encoding="utf-8")
                sa_json = json.loads((race_dir / "stage_A_parameters.json").read_text(encoding="utf-8"))
                sa_json["parameters"]["channels"][0]["E"][0] = 0.01
                (race_dir / "stage_A_parameters.json").write_text(json.dumps(sa_json), encoding="utf-8")
            return res, {"queue_ms": 0.0, "exec_ms": 1.0}

        async def submit(self, fn, *args, **kwargs):
            return fn(*args, **kwargs)

    from api.dependencies import get_session_store, get_worker_pool

    inline_pool = _InlinePool()
    app.dependency_overrides[get_worker_pool] = lambda: inline_pool
    try:
        img_buf = io.BytesIO()
        Image.new("RGB", (16, 16), (220, 40, 30)).save(img_buf, format="PNG")
        img_buf.seek(0)

        client = TestClient(app)
        prev_resp = client.post(
            "/api/convert/preview",
            files={"image": ("test.png", img_buf.getvalue(), "image/png")},
            data={
                "material_source": "material_archive",
                "selected_materials": json.dumps(["race_red", "race_white"]),
                "target_width_mm": "10",
                "material_layer_count": "5",
                "material_layer_height_mm": "0.08",
                "color_mode": "4-Color",
                "modeling_mode": "high-fidelity",
            },
        )
        assert prev_resp.status_code == 200, prev_resp.text
        sid = prev_resp.json()["session_id"]
        session_data = get_session_store().get(sid) or {}
        stored_revs = session_data.get("selected_material_revisions")
        assert stored_revs and stored_revs[0]["revision_id"] == "rev_before"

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
        assert gen_resp.status_code == 409, gen_resp.text
    finally:
        app.dependency_overrides.pop(get_worker_pool, None)


def test_r3_p1_3_ordinary_import_ignores_self_reported_package_sha256(tmp_path: Path) -> None:
    import hashlib
    from core.single_stage.material_library import import_saved_stage_a_material_archives

    src_root = tmp_path / "src"
    _write_test_material_archive(
        src_root,
        "red_sha",
        material_name="Red Sha",
        e_vec=[0.8, 0.1, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"public": True},
    )
    fake_sha = "b" * 64
    zip_path = _export_and_repack_bundle_with_overrides(
        src_root,
        "red_sha",
        tmp_path / "spoof_sha.zip",
        {"package_sha256": fake_sha, "catalog_source": "catalog", "channel": "official"},
    )
    actual_zip_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    assert actual_zip_sha != fake_sha

    # Ordinary manual import MUST ignore self-reported package_sha256 and emit only content_hash.
    dst_manual = tmp_path / "dst_manual"
    import_saved_stage_a_material_archives(archive_path=str(zip_path), materials_dir=str(dst_manual))
    loaded_manual = load_material_params("red_sha", materials_dir=str(dst_manual))
    assert loaded_manual.export_identity is not None
    assert loaded_manual.export_identity.package_sha256 is None
    assert loaded_manual.export_identity.content_hash is not None

    # Trusted verified install passes real verified_package_sha256 -> emits real ZIP digest.
    dst_trusted = tmp_path / "dst_trusted"
    import_saved_stage_a_material_archives(
        archive_path=str(zip_path),
        materials_dir=str(dst_trusted),
        verified_public_catalog=True,
        verified_package_sha256=actual_zip_sha,
    )
    loaded_trusted = load_material_params("red_sha", materials_dir=str(dst_trusted))
    assert loaded_trusted.export_identity is not None
    assert loaded_trusted.export_identity.package_sha256 == actual_zip_sha


def test_r3_p1_4_color_card_and_same_project_separate_backing_skip_v2_and_conflicts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient
    from PIL import Image
    import api.routers.converter.preview as preview_router
    import api.routers.converter.color_card as color_card_router
    from api.app import app
    from core.converter import convert_image_to_3d

    lib_root = tmp_path / "p1_4_lib"
    _write_test_material_archive(
        lib_root,
        "red_main",
        material_name="Shared Red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_red", "revision_id": "rev_main", "public": True},
    )
    _write_test_material_archive(
        lib_root,
        "white_main",
        material_name="White Main",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_white", "revision_id": "rev_w", "public": True},
    )
    # Backing board with SAME material_name "Shared Red" but DIFFERENT revision -> would conflict if registered!
    _write_test_material_archive(
        lib_root,
        "board",
        material_name="Shared Red",
        e_vec=[0.92, 0.92, 0.92],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_board", "revision_id": "rev_board", "public": True},
    )

    # 1. Same-project separate_backing=True with custom backing board skips v2 BEFORE identity registration!
    from config import ModelingMode
    from api.dependencies import get_session_store, get_worker_pool

    img_path = tmp_path / "backing_test.png"
    Image.new("RGB", (16, 16), (210, 30, 30)).save(img_path)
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
        separate_backing=True,
        material_source="material_archive",
        materials_dir=str(lib_root),
        selected_materials=["red_main", "white_main"],
        material_backing_material_dir_name="board",
        material_backing_material_index=2,
        material_layer_count=5,
        material_layer_height_mm=0.08,
    )
    assert out_3mf and Path(out_3mf).is_file(), status_msg
    assert read_lumina_materials_from_3mf_bytes(Path(out_3mf).read_bytes()) is None

    # 2. /api/convert/preview -> /api/convert/color-card MUST NOT embed Metadata/lumina_materials.json!
    monkeypatch.setattr("config.MATERIALS_DIR", str(lib_root))
    monkeypatch.setattr("core.material_lut_synthesis.MATERIALS_DIR", str(lib_root))
    monkeypatch.setattr("core.material_lut_provider.MATERIALS_DIR", str(lib_root))
    monkeypatch.setattr("core.single_stage.material_files.MATERIALS_DIR", str(lib_root))

    class _InlinePool:
        async def submit_timed(self, fn, *args, **kwargs):
            return fn(*args, **kwargs), {"queue_ms": 0.0, "exec_ms": 1.0}

        async def submit(self, fn, *args, **kwargs):
            return fn(*args, **kwargs)

    inline_pool = _InlinePool()
    app.dependency_overrides[get_worker_pool] = lambda: inline_pool
    try:
        client = TestClient(app)
        prev_resp = client.post(
            "/api/convert/preview",
            files={"image": ("cc.png", img_path.read_bytes(), "image/png")},
            data={
                "material_source": "material_archive",
                "selected_materials": json.dumps(["red_main", "white_main"]),
                "target_width_mm": "10",
                "material_layer_count": "5",
                "material_layer_height_mm": "0.08",
                "color_mode": "4-Color",
                "modeling_mode": "high-fidelity",
            },
        )
        assert prev_resp.status_code == 200, prev_resp.text
        sid = prev_resp.json()["session_id"]

        cc_resp = client.post(
            "/api/convert/color-card",
            json={"session_id": sid, "target_width_mm": 40.0, "spacer_thick": 0.4},
        )
        assert cc_resp.status_code == 200, cc_resp.text
        dl_url = cc_resp.json()["download_url"]
        dl_resp = client.get(dl_url)
        assert dl_resp.status_code == 200
        assert read_lumina_materials_from_3mf_bytes(dl_resp.content) is None
    finally:
        app.dependency_overrides.pop(get_worker_pool, None)


def test_r4_p1_2_stage_a_parse_and_content_hash_share_single_memory_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import core.material_lut_synthesis as mls
    from core.material_lut_synthesis import (
        capture_locked_material_revisions,
        verify_locked_material_revisions,
    )

    _write_test_material_archive(
        tmp_path,
        "race_same_len",
        material_name="Race Red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_race", "revision_id": "rev_1", "public": True},
    )
    sa_path = tmp_path / "race_same_len" / "stage_A_parameters.json"
    orig_bytes = sa_path.read_bytes()
    orig_stat = sa_path.stat()
    mutated_bytes = orig_bytes.replace(b"0.8", b"0.2", 1)
    assert len(mutated_bytes) == len(orig_bytes)

    orig_validate = mls.validate_stage_a_solver_parameters
    mutated_once = {"done": False}

    def _mutate_during_load(stage_a: Any, *, material_label: str = ""):
        res = orig_validate(stage_a, material_label=material_label)
        if not mutated_once["done"] and abs(float(res[0][0]) - 0.8) < 1e-6:
            mutated_once["done"] = True
            sa_path.write_bytes(mutated_bytes)
            os.utime(sa_path, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
        return res

    monkeypatch.setattr(mls, "validate_stage_a_solver_parameters", _mutate_during_load)

    preview_mat = load_material_params("race_same_len", materials_dir=str(tmp_path))
    assert mutated_once["done"] is True
    assert abs(float(preview_mat.E[0]) - 0.8) < 1e-6
    locked = capture_locked_material_revisions([preview_mat])

    # Subsequent load sees the 0.2 file on disk -> content_hash MUST differ from the 0.8 preview lock!
    generate_mat = load_material_params("race_same_len", materials_dir=str(tmp_path))
    assert abs(float(generate_mat.E[0]) - 0.2) < 1e-6
    assert preview_mat.export_identity is not None and generate_mat.export_identity is not None
    assert preview_mat.export_identity.content_hash != generate_mat.export_identity.content_hash
    mismatch = verify_locked_material_revisions(locked, [generate_mat])
    assert mismatch is not None and "content_hash mismatch" in mismatch


def test_r4_p1_3_legacy_sync_index_unverified_package_sha256_ignored(tmp_path: Path) -> None:
    from core.single_stage import material_package

    _write_test_material_archive(
        tmp_path,
        "pkg_b",
        material_name="Pkg B",
        e_vec=[0.8, 0.1, 0.1],
        black_c0=[0.02, 0.02, 0.02],
    )
    _write_test_material_archive(
        tmp_path,
        "pkg_a",
        material_name="Pkg A",
        e_vec=[0.2, 0.8, 0.1],
        black_c0=[0.02, 0.02, 0.02],
    )
    hash_b = material_package._local_material_content_hash(
        tmp_path / "pkg_b", json.loads((tmp_path / "pkg_b" / "material.json").read_text(encoding="utf-8"))
    )
    hash_a = material_package._local_material_content_hash(
        tmp_path / "pkg_a", json.loads((tmp_path / "pkg_a" / "material.json").read_text(encoding="utf-8"))
    )
    assert hash_b and hash_a
    (tmp_path / "_sync").mkdir(parents=True, exist_ok=True)
    # Legacy R2 sync entries: neither package_sha256_verified nor verified_public_catalog present.
    entry_b = {
        "revision_id": "rev_b",
        "content_hash": hash_b,
        "package_sha256": "b" * 64,
        "channel": "manual",
        "source": "package",
        "local_directory": "pkg_b",
    }
    entry_a = {
        "revision_id": "rev_a",
        "content_hash": hash_a,
        "package_sha256": "a" * 64,
        "channel": "official",
        "visibility": "public",
        "source": "catalog",
        "local_directory": "pkg_a",
    }
    (tmp_path / "_sync" / "index.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "installed": {"mat_b": entry_b, "mat_a": entry_a},
                "revisions": {"mat_b": {"rev_b": entry_b}, "mat_a": {"rev_a": entry_a}},
            }
        ),
        encoding="utf-8",
    )

    loaded_b = load_material_params("pkg_b", materials_dir=str(tmp_path))
    loaded_a = load_material_params("pkg_a", materials_dir=str(tmp_path))
    assert loaded_b.export_identity is not None
    assert loaded_a.export_identity is not None
    assert loaded_b.export_identity.package_sha256 is None
    assert loaded_a.export_identity.package_sha256 is None
    assert loaded_b.export_identity.content_hash == hash_b
    assert loaded_a.export_identity.content_hash == hash_a


def test_r4_p1_4_direct_convert_image_to_3d_color_card_mode_skips_v2(tmp_path: Path) -> None:
    from PIL import Image
    from config import ModelingMode
    from core.converter import convert_image_to_3d

    lib_root = tmp_path / "cc_core_lib"
    _write_test_material_archive(
        lib_root,
        "cc_red",
        material_name="CC Red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_cc_red", "revision_id": "rev_1", "public": True},
    )
    _write_test_material_archive(
        lib_root,
        "cc_white",
        material_name="CC White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_cc_white", "revision_id": "rev_1", "public": True},
    )
    img_path = tmp_path / "cc_direct.png"
    Image.new("RGB", (16, 16), (220, 40, 30)).save(img_path)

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
        modeling_mode=ModelingMode.COLOR_CARD,
        material_source="material_archive",
        materials_dir=str(lib_root),
        selected_materials=["cc_red", "cc_white"],
        material_layer_count=5,
        material_layer_height_mm=0.08,
    )
    assert out_3mf and Path(out_3mf).is_file(), status_msg
    assert read_lumina_materials_from_3mf_bytes(Path(out_3mf).read_bytes()) is None


def test_r4_p2_disabled_metadata_skips_optional_black_c0_extraction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PIL import Image
    import core.material_lut_synthesis as mls
    from config import ModelingMode
    from core.converter import convert_image_to_3d

    lib_root = tmp_path / "p2_skip_lib"
    _write_test_material_archive(
        lib_root,
        "p2_red",
        material_name="P2 Red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[10**400, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_p2_red", "revision_id": "rev_1", "public": True},
    )
    _write_test_material_archive(
        lib_root,
        "p2_white",
        material_name="P2 White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[10**400, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_p2_white", "revision_id": "rev_1", "public": True},
    )

    calls = {"count": 0}
    orig_extract = mls._extract_optional_black_c0

    def _counting_extract(stage_a: Any):
        calls["count"] += 1
        return orig_extract(stage_a)

    monkeypatch.setattr(mls, "_extract_optional_black_c0", _counting_extract)

    img_path = tmp_path / "p2_disabled.png"
    Image.new("RGB", (16, 16), (220, 40, 30)).save(img_path)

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
        materials_dir=str(lib_root),
        selected_materials=["p2_red", "p2_white"],
        material_layer_count=5,
        material_layer_height_mm=0.08,
        embed_lumina_materials_metadata=False,
    )
    assert out_3mf and Path(out_3mf).is_file(), status_msg
    assert read_lumina_materials_from_3mf_bytes(Path(out_3mf).read_bytes()) is None
    assert calls["count"] == 0


def test_r5_p1_1_material_package_roundtrip_rejects_invalid_explicit_ids(tmp_path: Path) -> None:
    from PIL import Image
    from config import ModelingMode
    from core.converter import convert_image_to_3d
    from core.single_stage import material_sync
    from core.single_stage.material_library import (
        export_saved_stage_a_material_archives,
        import_saved_stage_a_material_archives,
    )

    invalid_ids: list[Any] = [
        "revBAD\n",
        "revBAD\u0085",
        1234,
        ["abc"],
        {"id": "demo"},
    ]

    # 1. Local material.json with invalid explicit material_id: export MUST reject (never coerce/strip/fabricate).
    for idx, bad_id in enumerate(invalid_ids):
        src_lib = tmp_path / f"bad_src_{idx}"
        _write_test_material_archive(
            src_lib,
            "bad_red",
            material_name="Bad Red",
            e_vec=[0.8, 0.15, 0.1],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={"material_id": bad_id},
        )
        export_zip = tmp_path / f"bad_export_{idx}.zip"
        with pytest.raises(ValueError):
            export_saved_stage_a_material_archives(
                directory_names=["bad_red"],
                output_path=str(export_zip),
                materials_dir=str(src_lib),
            )

    # 2. Valid export -> valid import into empty library -> 3MF conversion reads back exact valid IDs.
    valid_src = tmp_path / "valid_src"
    _write_test_material_archive(
        valid_src,
        "good_red",
        material_name="Good Red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_roundtrip_good"},
    )
    _write_test_material_archive(
        valid_src,
        "good_white",
        material_name="Good White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_roundtrip_white"},
    )
    valid_zip = tmp_path / "valid_export.zip"
    export_saved_stage_a_material_archives(
        directory_names=["good_red", "good_white"],
        output_path=str(valid_zip),
        materials_dir=str(valid_src),
    )

    clean_dst = tmp_path / "clean_dst"
    import_saved_stage_a_material_archives(
        archive_path=str(valid_zip),
        materials_dir=str(clean_dst),
    )
    img_path = tmp_path / "rt.png"
    Image.new("RGB", (16, 16), (220, 40, 30)).save(img_path)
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
        materials_dir=str(clean_dst),
        selected_materials=["good_red", "good_white"],
        material_layer_count=5,
        material_layer_height_mm=0.08,
    )
    assert out_3mf and Path(out_3mf).is_file(), status_msg
    parsed = read_lumina_materials_from_3mf_bytes(Path(out_3mf).read_bytes())
    assert parsed is not None and parsed.document is not None
    assert parsed.document.slots[0].ref is not None
    assert parsed.document.slots[0].ref.material_id == "mat_roundtrip_good"

    # 3. Tamper bundle manifest material_id or revision_id to each of the 5 invalid values (10 cases):
    # ordinary import MUST reject and install nothing.
    for field_name in ("material_id", "revision_id"):
        for idx, bad_id in enumerate(invalid_ids):
            tampered_zip = tmp_path / f"tampered_{field_name}_{idx}.zip"
            with zipfile.ZipFile(valid_zip, "r") as zin, zipfile.ZipFile(
                tampered_zip, "w", zipfile.ZIP_DEFLATED
            ) as zout:
                for info in zin.infolist():
                    data = zin.read(info.filename)
                    if info.filename == "lumina_material_bundle.json":
                        manifest = json.loads(data.decode("utf-8"))
                        manifest["packages"][0][field_name] = bad_id
                        data = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
                    zout.writestr(info, data)

            tampered_dst = tmp_path / f"tampered_dst_{field_name}_{idx}"
            with pytest.raises(ValueError):
                import_saved_stage_a_material_archives(
                    archive_path=str(tampered_zip),
                    materials_dir=str(tampered_dst),
                )
            assert not (tampered_dst / "good_red").exists()

    # 4. Direct _record_material_sync_entries MUST reject all 5 invalid values on both fields.
    sync_root = tmp_path / "sync_reject_root"
    sync_root.mkdir(parents=True, exist_ok=True)
    dummy_dir = sync_root / "dummy"
    dummy_dir.mkdir(parents=True, exist_ok=True)
    for field_name in ("material_id", "revision_id"):
        for bad_id in invalid_ids:
            pkg: dict[str, Any] = {
                "material_id": "mat_ok",
                "revision_id": "rev_ok",
                "content_hash": "sha256:" + "a" * 64,
            }
            pkg[field_name] = bad_id
            with pytest.raises(ValueError):
                material_sync._record_material_sync_entries(
                    target_root=sync_root,
                    installed_packages=[(pkg, dummy_dir)],
                )


def test_r5_p1_2_materials_key_to_load_race_restored_same_len_mtime_returns_409(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    from fastapi.testclient import TestClient
    from PIL import Image
    import core.material_lut_provider as provider
    from api.app import app
    from api.dependencies import get_session_store, get_worker_pool

    for case_name, use_custom_params in (("default_params", False), ("custom_params", True)):
        provider.clear_memo_caches()
        race_root = tmp_path / f"r5_race_{case_name}"
        extra_fields: dict[str, Any] = {"material_id": "mat_r5_red", "revision_id": "rev_r5"}
        if use_custom_params:
            extra_fields["stage_a_params_file"] = "params/custom.json"
        red_dir = _write_test_material_archive(
            race_root,
            "race_red",
            material_name="Race Red",
            e_vec=[0.8, 0.15, 0.1],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields=extra_fields,
        )
        if use_custom_params:
            (red_dir / "params").mkdir(parents=True, exist_ok=True)
            params_path = red_dir / "params" / "custom.json"
            params_path.write_bytes((red_dir / "stage_A_parameters.json").read_bytes())
            (red_dir / "stage_A_parameters.json").unlink()
        else:
            params_path = red_dir / "stage_A_parameters.json"

        _write_test_material_archive(
            race_root,
            "race_white",
            material_name="Race White",
            e_vec=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={"material_id": "mat_r5_white", "revision_id": "rev_w1"},
        )

        orig_bytes = params_path.read_bytes()
        orig_stat = params_path.stat()
        mutated_bytes = orig_bytes.replace(b"0.8", b"0.2", 1)
        assert mutated_bytes != orig_bytes and len(mutated_bytes) == len(orig_bytes)

        monkeypatch.setattr("config.MATERIALS_DIR", str(race_root))
        monkeypatch.setattr("core.material_lut_synthesis.MATERIALS_DIR", str(race_root))
        monkeypatch.setattr("core.material_lut_provider.MATERIALS_DIR", str(race_root))
        monkeypatch.setattr("core.single_stage.material_files.MATERIALS_DIR", str(race_root))

        orig_materials_key = provider._materials_key
        injected = {"done": False}

        def _racing_materials_key(*args: Any, **kwargs: Any):
            result = orig_materials_key(*args, **kwargs)
            if not injected["done"]:
                injected["done"] = True
                # Mutate disk to 0.2 right after _materials_key returns and before load_multiple_materials runs,
                # keeping exact byte length and st_mtime_ns.
                params_path.write_bytes(mutated_bytes)
                os.utime(params_path, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
            return result

        monkeypatch.setattr(provider, "_materials_key", _racing_materials_key)

        class _InlinePool:
            async def submit_timed(self, fn, *args, **kwargs):
                return fn(*args, **kwargs), {"queue_ms": 0.0, "exec_ms": 1.0}

            async def submit(self, fn, *args, **kwargs):
                return fn(*args, **kwargs)

        inline_pool = _InlinePool()
        app.dependency_overrides[get_worker_pool] = lambda: inline_pool
        try:
            img_buf = io.BytesIO()
            Image.new("RGB", (16, 16), (220, 40, 30)).save(img_buf, format="PNG")
            img_buf.seek(0)

            client = TestClient(app)
            prev_resp = client.post(
                "/api/convert/preview",
                files={"image": ("test.png", img_buf.getvalue(), "image/png")},
                data={
                    "material_source": "material_archive",
                    "selected_materials": json.dumps(["race_red", "race_white"]),
                    "target_width_mm": "10",
                    "material_layer_count": "5",
                    "material_layer_height_mm": "0.08",
                    "color_mode": "4-Color",
                    "modeling_mode": "high-fidelity",
                },
            )
            assert prev_resp.status_code == 200, prev_resp.text
            assert injected["done"] is True
            sid = prev_resp.json()["session_id"]

            # Restore original 0.8 bytes with exact same length and st_mtime_ns WITHOUT clearing cache!
            params_path.write_bytes(orig_bytes)
            os.utime(params_path, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))

            # Hot load_materials MUST observe 0.8 (never poisoned 0.2 under the 0.8 key).
            hot_loaded = provider.load_materials(
                ["race_red"],
                materials_dir=str(race_root),
                use_cache=True,
            )
            assert hot_loaded[0].E[0] == pytest.approx(0.8)

            # Same-process /api/convert/generate MUST detect the revision mismatch and return 409!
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
            assert gen_resp.status_code == 409, f"{case_name}: {gen_resp.text}"
        finally:
            app.dependency_overrides.pop(get_worker_pool, None)
            monkeypatch.setattr(provider, "_materials_key", orig_materials_key)
            provider.clear_memo_caches()


def test_r6_p1_2_sync_index_swap_and_temp_removal_during_load_never_poisons_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    from fastapi.testclient import TestClient
    from PIL import Image
    import core.material_lut_provider as provider
    from core.single_stage import material_sync
    from core.single_stage.material_library import (
        export_saved_stage_a_material_archives,
        import_saved_stage_a_material_archives,
    )
    from api.app import app
    from api.dependencies import get_worker_pool

    # Build a dual-material bundle, then produce two sync indexes (A: rev_A, B: rev_B) for the exact same files.
    src_lib = tmp_path / "src_lib"
    _write_test_material_archive(
        src_lib,
        "red",
        material_name="R6 Red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_r6_red", "revision_id": "rev_red"},
    )
    _write_test_material_archive(
        src_lib,
        "white",
        material_name="R6 White",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_r6_white", "revision_id": "rev_white"},
    )
    base_zip = tmp_path / "base_bundle.zip"
    export_saved_stage_a_material_archives(
        directory_names=["red", "white"],
        output_path=str(base_zip),
        materials_dir=str(src_lib),
    )

    def _bundle_with_red_rev(rev_id: str, out_zip: Path) -> None:
        with zipfile.ZipFile(base_zip, "r") as zin, zipfile.ZipFile(
            out_zip, "w", zipfile.ZIP_DEFLATED
        ) as zout:
            for info in zin.infolist():
                data = zin.read(info.filename)
                if info.filename == "lumina_material_bundle.json":
                    manifest = json.loads(data.decode("utf-8"))
                    for pkg in manifest["packages"]:
                        if pkg["local_directory"] == "red":
                            pkg["revision_id"] = rev_id
                    data = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
                zout.writestr(info, data)

    zip_a = tmp_path / "bundle_a.zip"
    zip_b = tmp_path / "bundle_b.zip"
    _bundle_with_red_rev("rev_A", zip_a)
    _bundle_with_red_rev("rev_B", zip_b)

    lib_b_tmp = tmp_path / "lib_b_tmp"
    import_saved_stage_a_material_archives(archive_path=str(zip_b), materials_dir=str(lib_b_tmp))
    index_b_bytes = (lib_b_tmp / "_sync" / "index.json").read_bytes()

    for mode in ("swap_a_to_b_to_a", "remove_and_restore_a"):
        provider.clear_memo_caches()
        lib_a = tmp_path / f"lib_{mode}"
        import_saved_stage_a_material_archives(archive_path=str(zip_a), materials_dir=str(lib_a))
        index_path = lib_a / "_sync" / "index.json"
        index_a_bytes = index_path.read_bytes()
        index_a_stat = index_path.stat()

        monkeypatch.setattr("config.MATERIALS_DIR", str(lib_a))
        monkeypatch.setattr("core.material_lut_synthesis.MATERIALS_DIR", str(lib_a))
        monkeypatch.setattr("core.material_lut_provider.MATERIALS_DIR", str(lib_a))
        monkeypatch.setattr("core.single_stage.material_files.MATERIALS_DIR", str(lib_a))

        orig_materials_key = provider._materials_key
        orig_load_multi = provider._material_lut_synthesis.load_multiple_materials
        orig_load_sync_index = material_sync._load_material_sync_index
        state = {"swapped": False, "restored": False, "sync_disk_reads_during_load": 0, "in_load": False}

        def _counting_load_sync_index(*args: Any, **kwargs: Any):
            if state["in_load"]:
                state["sync_disk_reads_during_load"] += 1
            return orig_load_sync_index(*args, **kwargs)

        def _racing_materials_key(*args: Any, **kwargs: Any):
            result = orig_materials_key(*args, **kwargs)
            if not state["swapped"]:
                state["swapped"] = True
                if mode == "swap_a_to_b_to_a":
                    index_path.write_bytes(index_b_bytes)
                else:
                    index_path.unlink()
            return result

        def _restoring_load_multi(*args: Any, **kwargs: Any):
            state["in_load"] = True
            try:
                loaded = orig_load_multi(*args, **kwargs)
            finally:
                state["in_load"] = False
            if state["swapped"] and not state["restored"]:
                state["restored"] = True
                index_path.write_bytes(index_a_bytes)
                os.utime(index_path, ns=(index_a_stat.st_atime_ns, index_a_stat.st_mtime_ns))
            return loaded

        monkeypatch.setattr(material_sync, "_load_material_sync_index", _counting_load_sync_index)
        monkeypatch.setattr(provider, "_materials_key", _racing_materials_key)
        monkeypatch.setattr(provider._material_lut_synthesis, "load_multiple_materials", _restoring_load_multi)

        class _InlinePool:
            async def submit_timed(self, fn, *args, **kwargs):
                return fn(*args, **kwargs), {"queue_ms": 0.0, "exec_ms": 1.0}

            async def submit(self, fn, *args, **kwargs):
                return fn(*args, **kwargs)

        inline_pool = _InlinePool()
        app.dependency_overrides[get_worker_pool] = lambda: inline_pool
        try:
            img_buf = io.BytesIO()
            Image.new("RGB", (16, 16), (220, 40, 30)).save(img_buf, format="PNG")
            client = TestClient(app)

            prev_resp = client.post(
                "/api/convert/preview",
                files={"image": ("test.png", img_buf.getvalue(), "image/png")},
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
            assert state["swapped"] is True and state["restored"] is True
            assert state["sync_disk_reads_during_load"] == 0
            sid = prev_resp.json()["session_id"]

            # Hot cached load MUST hold rev_A (never rev_B or fallback rev_red).
            hot = provider.load_materials(["red", "white"], materials_dir=str(lib_a), use_cache=True)
            assert hot[0].export_identity is not None
            assert hot[0].export_identity.revision_id == "rev_A"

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
            assert gen_resp.status_code == 200, f"{mode}: {gen_resp.text}"
            dl_url = gen_resp.json()["download_url"]
            dl_resp = client.get(dl_url)
            assert dl_resp.status_code == 200
            parsed = read_lumina_materials_from_3mf_bytes(dl_resp.content)
            assert parsed is not None and parsed.document is not None
            assert parsed.document.slots[0].ref is not None
            assert parsed.document.slots[0].ref.revision_id == "rev_A"
        finally:
            app.dependency_overrides.pop(get_worker_pool, None)
            monkeypatch.setattr(provider, "_materials_key", orig_materials_key)
            monkeypatch.setattr(provider._material_lut_synthesis, "load_multiple_materials", orig_load_multi)
            monkeypatch.setattr(material_sync, "_load_material_sync_index", orig_load_sync_index)
            provider.clear_memo_caches()


def test_r6_p1_1_explicit_null_and_empty_ids_rejected_on_export_import_and_convert(
    tmp_path: Path,
) -> None:
    from PIL import Image
    from config import ModelingMode
    from core.converter import convert_image_to_3d
    from core.single_stage.material_library import (
        export_saved_stage_a_material_archives,
        import_saved_stage_a_material_archives,
    )

    empty_like_values: list[Any] = [None, "", "   "]

    # 1. Explicit null / "" / whitespace on material_id or revision_id MUST be rejected on export (no ZIP left).
    for field_name in ("material_id", "revision_id"):
        for idx, bad_val in enumerate(empty_like_values):
            src_lib = tmp_path / f"explicit_empty_{field_name}_{idx}"
            _write_test_material_archive(
                src_lib,
                "red",
                material_name="R6 red",
                e_vec=[0.8, 0.15, 0.1],
                black_c0=[0.02, 0.02, 0.02],
                extra_archive_fields={field_name: bad_val},
            )
            out_zip = tmp_path / f"reject_{field_name}_{idx}.zip"
            with pytest.raises(ValueError):
                export_saved_stage_a_material_archives(
                    directory_names=["red"],
                    output_path=str(out_zip),
                    materials_dir=str(src_lib),
                )
            assert not out_zip.exists()

    # 2. Direct conversion with explicit null / "" / whitespace material_id or revision_id MUST omit ref (never synthesize).
    img_path = tmp_path / "r6_empty.png"
    Image.new("RGB", (16, 16), (220, 40, 30)).save(img_path)
    for idx, bad_val in enumerate(empty_like_values):
        conv_lib = tmp_path / f"conv_empty_{idx}"
        _write_test_material_archive(
            conv_lib,
            "red",
            material_name="R6 red",
            e_vec=[0.8, 0.15, 0.1],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={"material_id": bad_val, "revision_id": "rev_r6"},
        )
        _write_test_material_archive(
            conv_lib,
            "white",
            material_name="R6 white",
            e_vec=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={"material_id": "mat_w", "revision_id": "rev_w"},
        )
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
            materials_dir=str(conv_lib),
            selected_materials=["red", "white"],
            material_layer_count=5,
            material_layer_height_mm=0.08,
        )
        assert out_3mf and Path(out_3mf).is_file(), status_msg
        parsed = read_lumina_materials_from_3mf_bytes(Path(out_3mf).read_bytes())
        assert parsed is not None and parsed.document is not None
        slots_by_num = {s.slot_1based: s for s in parsed.document.slots}
        assert 1 not in slots_by_num or slots_by_num[1].ref is None
        assert 2 in slots_by_num and slots_by_num[2].ref is not None
        assert slots_by_num[2].ref.material_id == "mat_w"

    # 3. Truly absent material_id/revision_id keys still synthesize on export -> import -> 3MF readback;
    #    and tampering the bundle manifest to null / "" / whitespace MUST reject import cleanly.
    absent_src = tmp_path / "absent_src"
    _write_test_material_archive(
        absent_src,
        "red",
        material_name="R6 red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
    )
    _write_test_material_archive(
        absent_src,
        "white",
        material_name="R6 white",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
    )
    valid_zip = tmp_path / "absent_valid.zip"
    export_saved_stage_a_material_archives(
        directory_names=["red", "white"],
        output_path=str(valid_zip),
        materials_dir=str(absent_src),
    )
    valid_dst = tmp_path / "absent_dst"
    import_saved_stage_a_material_archives(archive_path=str(valid_zip), materials_dir=str(valid_dst))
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
        materials_dir=str(valid_dst),
        selected_materials=["red", "white"],
        material_layer_count=5,
        material_layer_height_mm=0.08,
    )
    assert out_3mf and Path(out_3mf).is_file(), status_msg
    parsed = read_lumina_materials_from_3mf_bytes(Path(out_3mf).read_bytes())
    assert parsed is not None and parsed.document is not None
    assert parsed.document.slots[0].ref is not None
    assert parsed.document.slots[0].ref.material_id.startswith("mat_")

    for field_name in ("material_id", "revision_id"):
        for idx, bad_val in enumerate(empty_like_values):
            tampered_zip = tmp_path / f"tampered_empty_{field_name}_{idx}.zip"
            with zipfile.ZipFile(valid_zip, "r") as zin, zipfile.ZipFile(
                tampered_zip, "w", zipfile.ZIP_DEFLATED
            ) as zout:
                for info in zin.infolist():
                    data = zin.read(info.filename)
                    if info.filename == "lumina_material_bundle.json":
                        manifest = json.loads(data.decode("utf-8"))
                        manifest["packages"][0][field_name] = bad_val
                        data = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
                    zout.writestr(info, data)
            tampered_dst = tmp_path / f"tampered_empty_dst_{field_name}_{idx}"
            with pytest.raises(ValueError):
                import_saved_stage_a_material_archives(
                    archive_path=str(tampered_zip),
                    materials_dir=str(tampered_dst),
                )
            assert not (tampered_dst / "red").exists()


def test_r7_p1_project_material_source_legacy_bundle_and_installed_archive_explicit_id_closure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R7 P1: close explicit invalid material_id/revision_id across project export, legacy bundles, and installed sync index."""
    from PIL import Image
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.routers.projects import router as projects_router
    from config import ModelingMode
    from core.converter import convert_image_to_3d
    from core.single_stage import material_files, material_package
    from core.single_stage.material_library import import_saved_stage_a_material_archives
    from core.single_stage.material_package import (
        _material_content_hash_from_file_records,
        _sha256_bytes,
        validate_material_bundle_archive,
    )
    from core.single_stage.material_sync import _record_material_sync_entries

    img_path = tmp_path / "r7_p1.png"
    Image.new("RGB", (8, 8), (220, 40, 40)).save(img_path)

    invalid_cases: list[tuple[str, Any]] = [
        ("material_id", None),
        ("material_id", 1234),
        ("material_id", ""),
        ("material_id", "   "),
        ("revision_id", None),
        ("revision_id", ""),
        ("revision_id", "   "),
        ("revision_id", 1234),
    ]

    app = FastAPI()
    app.include_router(projects_router)
    client = TestClient(app)

    # 1. POST /api/projects/material-source MUST reject every explicit invalid material_id/revision_id with 422,
    #    while truly absent keys still export (200) and import cleanly.
    for idx, (field_name, bad_val) in enumerate(invalid_cases):
        lib = tmp_path / f"proj_src_{idx}"
        _write_test_material_archive(
            lib,
            "red",
            material_name="R7 red",
            e_vec=[0.8, 0.15, 0.1],
            black_c0=[0.02, 0.02, 0.02],
        )
        _write_test_material_archive(
            lib,
            "white",
            material_name="R7 white",
            e_vec=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
        )
        red_json = lib / "red" / "material.json"
        payload = json.loads(red_json.read_text(encoding="utf-8"))
        payload[field_name] = bad_val
        red_json.write_text(json.dumps(payload), encoding="utf-8")

        monkeypatch.setattr(material_files, "MATERIALS_DIR", str(lib))
        resp = client.post("/api/projects/material-source", json={"directory_names": ["red", "white"]})
        assert resp.status_code == 422, f"Expected 422 for {field_name}={bad_val!r}, got {resp.status_code}"

    # Absent keys still export 200 and import cleanly.
    absent_lib = tmp_path / "proj_src_absent"
    _write_test_material_archive(
        absent_lib,
        "red",
        material_name="R7 red",
        e_vec=[0.8, 0.15, 0.1],
        black_c0=[0.02, 0.02, 0.02],
    )
    _write_test_material_archive(
        absent_lib,
        "white",
        material_name="R7 white",
        e_vec=[0.95, 0.95, 0.95],
        black_c0=[0.02, 0.02, 0.02],
    )
    monkeypatch.setattr(material_files, "MATERIALS_DIR", str(absent_lib))
    ok_resp = client.post("/api/projects/material-source", json={"directory_names": ["red", "white"]})
    assert ok_resp.status_code == 200
    ok_zip = tmp_path / "proj_src_absent.zip"
    ok_zip.write_bytes(ok_resp.content)
    ok_dst = tmp_path / "proj_dst_absent"
    import_saved_stage_a_material_archives(archive_path=str(ok_zip), materials_dir=str(ok_dst))
    assert (ok_dst / "red" / "material.json").is_file()

    # 2. Legacy/R5 bundle ZIP: manifest carries valid synthesized mat_.../rev_... and valid hashes,
    #    but inner materials/red/material.json has an explicit invalid material_id/revision_id -> MUST reject install & validation!
    stage_a_bytes = (absent_lib / "red" / "stage_A_parameters.json").read_bytes()
    stage_a_sha = _sha256_bytes(stage_a_bytes)
    for idx, (field_name, bad_val) in enumerate(invalid_cases):
        inner_material = {
            "material_name": "R7 red",
            "material_type": "PLA",
            "stage_a_params_file": "stage_A_parameters.json",
            field_name: bad_val,
        }
        inner_material_bytes = json.dumps(inner_material, ensure_ascii=False).encode("utf-8")
        inner_material_sha = _sha256_bytes(inner_material_bytes)
        file_records = [
            {
                "path": "materials/red/material.json",
                "role": "material_archive",
                "sha256": inner_material_sha,
                "bytes": len(inner_material_bytes),
                "required": True,
            },
            {
                "path": "materials/red/stage_A_parameters.json",
                "role": "stage_a_parameters",
                "sha256": stage_a_sha,
                "bytes": len(stage_a_bytes),
                "required": True,
            },
        ]
        content_hash = _material_content_hash_from_file_records(file_records)
        manifest = {
            "kind": "lumina_material_bundle",
            "schema_version": "2.0",
            "material_count": 1,
            "packages": [
                {
                    "material_id": "mat_36c6161fce815ad2677f6f4f4d",
                    "revision_id": f"rev_{content_hash.removeprefix('sha256:')[:26]}",
                    "content_hash": content_hash,
                    "channel": "manual",
                    "visibility": "private",
                    "local_directory": "red",
                    "display": {"material_name": "R7 red", "brand": ""},
                    "files": file_records,
                    "compatibility": {"min_app_version": "0.0.0", "material_schema_version": "1"},
                }
            ],
        }
        legacy_zip = tmp_path / f"legacy_r5_bundle_{idx}.zip"
        with zipfile.ZipFile(legacy_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("materials/red/material.json", inner_material_bytes)
            zf.writestr("materials/red/stage_A_parameters.json", stage_a_bytes)
            zf.writestr("lumina_material_bundle.json", json.dumps(manifest).encode("utf-8"))

        with pytest.raises(ValueError):
            validate_material_bundle_archive(archive_path=str(legacy_zip))
        dst = tmp_path / f"legacy_r5_dst_{idx}"
        with pytest.raises(ValueError):
            import_saved_stage_a_material_archives(archive_path=str(legacy_zip), materials_dir=str(dst))
        assert not (dst / "red").exists()

    # 3. Already-installed archive with matching _sync/index.json entry + invalid local material.json ID:
    #    conversion MUST omit slot 1 ref rather than letting _sync/index.json override the invalid local ID!
    for idx, (field_name, bad_val) in enumerate(invalid_cases):
        inst_lib = tmp_path / f"installed_bad_{idx}"
        _write_test_material_archive(
            inst_lib,
            "red",
            material_name="R7 red",
            e_vec=[0.8, 0.15, 0.1],
            black_c0=[0.02, 0.02, 0.02],
        )
        _write_test_material_archive(
            inst_lib,
            "white",
            material_name="R7 white",
            e_vec=[0.95, 0.95, 0.95],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={"material_id": "mat_white_ok", "revision_id": "rev_white_ok"},
        )
        red_json = inst_lib / "red" / "material.json"
        red_payload = json.loads(red_json.read_text(encoding="utf-8"))
        red_payload[field_name] = bad_val
        red_json.write_text(json.dumps(red_payload), encoding="utf-8")
        red_content_hash = material_package._local_material_content_hash(inst_lib / "red", red_payload)
        assert red_content_hash is not None
        _record_material_sync_entries(
            target_root=inst_lib,
            installed_packages=[
                (
                    {
                        "material_id": "mat_sync_override_attempt",
                        "revision_id": "rev_sync_override_attempt",
                        "content_hash": red_content_hash,
                        "local_directory": "red",
                        "channel": "manual",
                        "visibility": "private",
                    },
                    inst_lib / "red",
                )
            ],
            source="package",
        )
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
            materials_dir=str(inst_lib),
            selected_materials=["red", "white"],
            material_layer_count=5,
            material_layer_height_mm=0.08,
        )
        assert out_3mf and Path(out_3mf).is_file(), status_msg
        parsed = read_lumina_materials_from_3mf_bytes(Path(out_3mf).read_bytes())
        assert parsed is not None and parsed.document is not None
        slots_by_num = {s.slot_1based: s for s in parsed.document.slots}
        assert 1 not in slots_by_num or slots_by_num[1].ref is None, (
            f"Sync index must not override invalid local {field_name}={bad_val!r}"
        )
        assert 2 in slots_by_num and slots_by_num[2].ref is not None
        assert slots_by_num[2].ref.material_id == "mat_white_ok"
