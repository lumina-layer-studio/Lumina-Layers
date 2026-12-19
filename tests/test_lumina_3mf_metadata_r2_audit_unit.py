"""R2 audit regression tests for lumina_3mf_metadata v2 (P0-1, P0-2, P0-3, P1, P2)."""

from __future__ import annotations

import errno
import hashlib
import io
import json
import threading
import zipfile
from pathlib import Path

from PIL import Image
import pytest

from api import material_seed
from config import ModelingMode
from core.converter import convert_image_to_3d
from core.lumina_3mf_metadata import (
    MaterialExportIdentity,
    MaterialRef,
    NativeSlotFields,
    SlotMetadata,
    StageAOpticalProfile,
    build_lumina_materials_v2_bytes,
    parse_lumina_materials_bytes,
    read_lumina_materials_from_3mf_bytes,
)
from core.material_lut_provider import clear_memo_caches as clear_caches, load_materials
from core.material_lut_synthesis import (
    load_material_params,
    refresh_material_export_identities_for_export,
)
from core.single_stage import material_package, material_sync
from tests.helpers_lumina_3mf_metadata import (
    _VALID_CONTENT_HASH,
    _make_simple_scene,
    _write_test_material_archive,
)
from utils.bambu_3mf_writer import (
    BambuStudio3MFWriter,
    export_scene_with_bambu_metadata,
)


def _setup_red_white_public_materials(
    root: Path,
) -> tuple[Path, Path, str, str]:
    red_dir = _write_test_material_archive(
        root,
        "pub/red",
        material_name="Red",
        e_vec=[0.85, 0.12, 0.12],
        k_vec=[2.0, 6.0, 6.0],
        white_c0=[0.96, 0.96, 0.96],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={
            "material_id": "mat_r2_red",
            "revision_id": "rev_r2_red",
            "public": True,
        },
    )
    white_dir = _write_test_material_archive(
        root,
        "pub/white",
        material_name="White",
        e_vec=[0.95, 0.95, 0.95],
        k_vec=[1.0, 1.0, 1.0],
        white_c0=[0.96, 0.96, 0.96],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={
            "material_id": "mat_r2_white",
            "revision_id": "rev_r2_white",
            "public": True,
        },
    )
    red_archive = json.loads((red_dir / "material.json").read_text(encoding="utf-8"))
    white_archive = json.loads((white_dir / "material.json").read_text(encoding="utf-8"))
    red_hash = material_package._local_material_content_hash(red_dir, red_archive)
    white_hash = material_package._local_material_content_hash(white_dir, white_archive)
    assert red_hash is not None
    assert white_hash is not None

    material_sync._record_material_sync_entries(
        target_root=root,
        installed_packages=[
            (
                {
                    "material_id": "mat_r2_red",
                    "revision_id": "rev_r2_red",
                    "content_hash": red_hash,
                    "channel": "official",
                    "visibility": "official",
                    "display": {"material_name": "Red"},
                },
                red_dir,
            ),
            (
                {
                    "material_id": "mat_r2_white",
                    "revision_id": "rev_r2_white",
                    "content_hash": white_hash,
                    "channel": "official",
                    "visibility": "official",
                    "display": {"material_name": "White"},
                },
                white_dir,
            ),
        ],
        source="catalog",
        verified_public_catalog=True,
    )
    return red_dir, white_dir, red_hash, white_hash


def _write_16x16_png(path: Path) -> Path:
    img = Image.new("RGB", (16, 16), (220, 40, 40))
    for x in range(8, 16):
        for y in range(16):
            img.putpixel((x, y), (240, 240, 240))
    img.save(path)
    return path


def _write_two_color_svg(path: Path) -> Path:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">'
        '<rect x="0" y="0" width="50" height="100" fill="#DC2828"/>'
        '<rect x="50" y="0" width="50" height="100" fill="#F0F0F0"/>'
        "</svg>"
    )
    path.write_text(svg, encoding="utf-8")
    return path


def _slots_by_material_id(three_mf_path: Path) -> dict[str, object]:
    parsed = read_lumina_materials_from_3mf_bytes(three_mf_path.read_bytes())
    assert parsed is not None and parsed.format_version == "v2" and parsed.document is not None
    return {
        slot.ref.material_id: slot
        for slot in parsed.document.slots
        if slot.ref is not None
    }


def _convert_bitmap_3mf(png_path: Path, materials_root: Path) -> Path:
    out = convert_image_to_3d(
        image_path=str(png_path),
        lut_path="",
        target_width_mm=10.0,
        spacer_thick=0.4,
        structure_mode="Single-sided",
        color_mode="4-Color",
        add_loop=False,
        loop_width=4.0,
        loop_length=8.0,
        loop_hole=2.5,
        loop_pos=None,
        material_source="material_archive",
        selected_materials=["pub/red", "pub/white"],
        materials_dir=str(materials_root),
        material_layer_count=5,
        material_layer_height_mm=0.08,
        modeling_mode=ModelingMode.HIGH_FIDELITY,
        enable_cleanup=False,
        embed_lumina_materials_metadata=True,
    )
    assert out[0] is not None, f"bitmap conversion failed: {out[3]}"
    model_path = Path(out[0])
    assert model_path.is_file()
    return model_path


def _convert_vector_3mf(svg_path: Path, materials_root: Path) -> Path:
    out = convert_image_to_3d(
        image_path=str(svg_path),
        lut_path="",
        target_width_mm=10.0,
        spacer_thick=0.4,
        structure_mode="Single-sided",
        color_mode="4-Color",
        add_loop=False,
        loop_width=4.0,
        loop_length=8.0,
        loop_hole=2.5,
        loop_pos=None,
        material_source="material_archive",
        selected_materials=["pub/red", "pub/white"],
        materials_dir=str(materials_root),
        material_layer_count=5,
        material_layer_height_mm=0.08,
        modeling_mode=ModelingMode.VECTOR,
        enable_cleanup=False,
        embed_lumina_materials_metadata=True,
    )
    assert out[0] is not None, f"vector conversion failed: {out[3]}"
    model_path = Path(out[0])
    assert model_path.is_file()
    return model_path


def test_p0_1_sync_index_eio_and_truncated_json_fail_closed_in_real_3mf_export(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EIO or truncated _sync/index.json must fail-closed and strip profiles, then recover cleanly."""
    clear_caches()
    materials_root = tmp_path / "materials"
    red_dir, _white_dir, red_hash, _white_hash = _setup_red_white_public_materials(materials_root)
    png_path = _write_16x16_png(tmp_path / "sample.png")

    # Revoke Red to private while its local material.json still has public=True.
    updated = material_sync._sync_installed_revision_policy(
        target_root=materials_root,
        package={
            "material_id": "mat_r2_red",
            "revision_id": "rev_r2_red",
            "content_hash": red_hash,
            "visibility": "private",
            "public": False,
            "allow_3mf_profile_export": False,
            "profile_export_denied": True,
        },
        material_dir=red_dir,
    )
    assert updated is True

    # 1. Baseline healthy read: Red has NO profile, White HAS profile.
    model_1 = _convert_bitmap_3mf(png_path, materials_root)
    slots_1 = _slots_by_material_id(model_1)
    assert slots_1["mat_r2_red"].profile is None
    assert slots_1["mat_r2_white"].profile is not None

    # 2. Inject EIO on _sync/index.json: BOTH slots must fail-closed (zero profile), never trust local public=True.
    target_index = (materials_root / "_sync" / "index.json").resolve()
    orig_read_bytes = Path.read_bytes

    def _eio_read_bytes(self: Path) -> bytes:
        try:
            if self.resolve() == target_index:
                raise OSError(errno.EIO, "Input/output error")
        except OSError as exc:
            if exc.errno == errno.EIO:
                raise
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _eio_read_bytes)
    model_2 = _convert_bitmap_3mf(png_path, materials_root)
    slots_2 = _slots_by_material_id(model_2)
    assert slots_2["mat_r2_red"].profile is None
    assert slots_2["mat_r2_white"].profile is None

    # 3. Recover from EIO: Red remains stripped, White recovers profile cleanly.
    monkeypatch.setattr(Path, "read_bytes", orig_read_bytes)
    model_3 = _convert_bitmap_3mf(png_path, materials_root)
    slots_3 = _slots_by_material_id(model_3)
    assert slots_3["mat_r2_red"].profile is None
    assert slots_3["mat_r2_white"].profile is not None

    # 4. Truncated _sync/index.json ("{"): fail-closed on both load and live refresh, zero profile in 3MF.
    saved_index_bytes = target_index.read_bytes()
    target_index.write_bytes(b"{")
    try:
        model_4 = _convert_bitmap_3mf(png_path, materials_root)
        slots_4 = _slots_by_material_id(model_4)
        assert slots_4["mat_r2_red"].profile is None
        assert slots_4["mat_r2_white"].profile is None
    finally:
        target_index.write_bytes(saved_index_bytes)
        clear_caches()


def test_p0_2_concurrent_revocation_during_bitmap_and_vector_export_strips_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent revocation mid-export must never leak a stale profile in bitmap or vector 3MF."""
    for mode in ("bitmap", "vector"):
        clear_caches()
        case_root = tmp_path / mode
        materials_root = case_root / "materials"
        red_dir, _white_dir, red_hash, _white_hash = _setup_red_white_public_materials(materials_root)
        input_path = (
            _write_16x16_png(case_root / "sample.png")
            if mode == "bitmap"
            else _write_two_color_svg(case_root / "sample.svg")
        )

        entered_attach = threading.Event()
        revocation_done = threading.Event()
        revocation_result: dict[str, object] = {}

        def _revoke_in_background() -> None:
            assert entered_attach.wait(timeout=15.0)
            with material_sync._MaterialSyncRefreshFileLock(materials_root):
                ok = material_sync._sync_installed_revision_policy(
                    target_root=materials_root,
                    package={
                        "material_id": "mat_r2_red",
                        "revision_id": "rev_r2_red",
                        "content_hash": red_hash,
                        "visibility": "private",
                        "public": False,
                        "allow_3mf_profile_export": False,
                        "profile_export_denied": True,
                    },
                    material_dir=red_dir,
                )
            revocation_result["ok"] = ok
            revocation_done.set()

        orig_attach = BambuStudio3MFWriter._maybe_attach_lumina_materials_metadata

        def _paused_attach(self: BambuStudio3MFWriter, **kwargs: object) -> None:
            entered_attach.set()
            assert revocation_done.wait(timeout=15.0)
            orig_attach(self, **kwargs)

        monkeypatch.setattr(
            BambuStudio3MFWriter,
            "_maybe_attach_lumina_materials_metadata",
            _paused_attach,
        )
        worker = threading.Thread(target=_revoke_in_background, daemon=True)
        worker.start()
        try:
            model_path = (
                _convert_bitmap_3mf(input_path, materials_root)
                if mode == "bitmap"
                else _convert_vector_3mf(input_path, materials_root)
            )
        finally:
            worker.join(timeout=15.0)
            monkeypatch.setattr(
                BambuStudio3MFWriter,
                "_maybe_attach_lumina_materials_metadata",
                orig_attach,
            )

        assert revocation_result.get("ok") is True
        slots = _slots_by_material_id(model_path)
        assert slots["mat_r2_red"].profile is None, f"{mode} leaked revoked Red profile"
        assert slots["mat_r2_white"].profile is not None, f"{mode} dropped public White profile"
    clear_caches()


def _build_nested_seed_zip(
    seed_zip_path: Path,
    *,
    material_id: str,
    revision_id: str,
    inner_policy: dict[str, object],
    outer_policy: dict[str, object],
) -> None:
    material_payload = json.dumps(
        {
            "brand": "SeedBrand",
            "material_name": "Seed Red",
            "stage_a_params_file": "stage_A_parameters.json",
            "material_id": material_id,
            "revision_id": revision_id,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    stage_a_payload = json.dumps(
        {
            "parameters": {
                "channels": [
                    {
                        "color_name": "Seed Red",
                        "E": [0.85, 0.12, 0.12],
                        "k": [2.0, 6.0, 6.0],
                    }
                ],
                "substrates": [
                    {"substrate_id": "white", "C0": [0.96, 0.96, 0.96]},
                    {"substrate_id": "black", "C0": [0.02, 0.02, 0.02]},
                ],
            }
        },
        ensure_ascii=False,
    ).encode("utf-8")
    mat_sha = hashlib.sha256(material_payload).hexdigest()
    stage_sha = hashlib.sha256(stage_a_payload).hexdigest()
    content_hash = "sha256:" + hashlib.sha256(
        f"material.json:{mat_sha}\nstage_A_parameters.json:{stage_sha}".encode("utf-8")
    ).hexdigest()

    inner_buf = io.BytesIO()
    inner_pkg = {
        "material_id": material_id,
        "revision_id": revision_id,
        "content_hash": content_hash,
        "channel": "official",
        "visibility": "official",
        "local_directory": "SeedBrand/seed-red",
        "display": {"brand": "SeedBrand", "material_name": "Seed Red"},
        **inner_policy,
        "files": [
            {
                "path": "materials/SeedBrand/seed-red/material.json",
                "role": "material_archive",
                "sha256": mat_sha,
                "bytes": len(material_payload),
                "required": True,
            },
            {
                "path": "materials/SeedBrand/seed-red/stage_A_parameters.json",
                "role": "stage_a_parameters",
                "sha256": stage_sha,
                "bytes": len(stage_a_payload),
                "required": True,
            },
        ],
    }
    with zipfile.ZipFile(inner_buf, "w", compression=zipfile.ZIP_DEFLATED) as inner_zf:
        inner_zf.writestr("materials/SeedBrand/seed-red/material.json", material_payload)
        inner_zf.writestr("materials/SeedBrand/seed-red/stage_A_parameters.json", stage_a_payload)
        inner_zf.writestr(
            "lumina_material_bundle.json",
            json.dumps(
                {
                    "kind": "lumina_material_bundle",
                    "schema_version": "2.0",
                    "packages": [inner_pkg],
                },
                ensure_ascii=False,
            ),
        )
    inner_bytes = inner_buf.getvalue()
    inner_sha = hashlib.sha256(inner_bytes).hexdigest()

    outer_entry = {
        "material_id": material_id,
        "revision_id": revision_id,
        "content_hash": content_hash,
        "channel": "official",
        "local_directory": "SeedBrand/seed-red",
        "path": "packages/seed_red.zip",
        "package_bytes": len(inner_bytes),
        "package_sha256": f"sha256:{inner_sha}",
        "display": {"brand": "SeedBrand", "material_name": "Seed Red"},
        **outer_policy,
    }
    with zipfile.ZipFile(seed_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as outer_zf:
        outer_zf.writestr("packages/seed_red.zip", inner_bytes)
        outer_zf.writestr(
            "lumina_material_seed.json",
            json.dumps(
                {
                    "kind": "lumina_material_seed",
                    "schema_version": "1.0",
                    "dataset_version": "2026.12.19.test",
                    "packages": [outer_entry],
                },
                ensure_ascii=False,
            ),
        )


def test_p0_3_nested_seed_monotonic_policy_merge_both_directions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Outer deny + inner official and outer public + inner deny must both persist strict denial and zero profile."""
    cases = [
        (
            "outer_deny_inner_official",
            {},
            {
                "visibility": "private",
                "public": False,
                "allow_3mf_profile_export": False,
                "profile_export_denied": True,
            },
        ),
        (
            "outer_public_inner_deny",
            {
                "visibility": "private",
                "public": False,
                "allow_3mf_profile_export": False,
                "profile_export_denied": True,
            },
            {
                "visibility": "official",
                "public": True,
                "allow_3mf_profile_export": True,
            },
        ),
    ]
    for case_name, inner_policy, outer_policy in cases:
        clear_caches()
        case_dir = tmp_path / case_name
        case_dir.mkdir(parents=True, exist_ok=True)
        seed_zip = case_dir / "nested_seed.zip"
        materials_root = case_dir / "materials"
        mid = f"mat_seed_{case_name}"
        rid = f"rev_seed_{case_name}"
        _build_nested_seed_zip(
            seed_zip,
            material_id=mid,
            revision_id=rid,
            inner_policy=inner_policy,
            outer_policy=outer_policy,
        )
        monkeypatch.setattr(material_seed, "_local_seed_path", lambda p=seed_zip: p)
        monkeypatch.setattr(material_seed, "verify_seed_release", lambda _p, _k: "2026.12.19.test")
        monkeypatch.setattr(
            material_seed,
            "seed_catalog_signature",
            lambda p, _k: (str(p), p.stat().st_size, case_name),
        )

        res = material_seed.install_material_seed_revision(
            mid,
            rid,
            materials_dir=str(materials_root),
        )
        assert res["installed_count"] == 1

        sync_index = material_sync._load_material_sync_index(materials_root)
        installed_entry = sync_index["installed"][mid]
        revision_entry = sync_index["revisions"][mid][rid]
        for entry in (installed_entry, revision_entry):
            assert entry.get("visibility") == "private"
            assert entry.get("public") is False
            assert entry.get("allow_3mf_profile_export") is False
            assert entry.get("profile_export_denied") is True
            assert entry.get("verified_public_catalog") is False

        loaded = load_materials(["SeedBrand/seed-red"], materials_dir=str(materials_root))
        assert len(loaded) == 1 and loaded[0].export_identity is not None
        assert loaded[0].export_identity.profile_export_denied is True
        assert loaded[0].export_identity.allow_profile_export is False

        refreshed = refresh_material_export_identities_for_export(
            [("Seed Red", loaded[0].export_identity)],
            materials_dir=str(materials_root),
        )
        out_3mf = case_dir / "out.3mf"
        export_scene_with_bambu_metadata(
            scene=_make_simple_scene(["Seed Red"]),
            output_path=str(out_3mf),
            slot_names=["Seed Red"],
            preview_colors={"Seed Red": [220, 40, 40, 255]},
            material_export_identities=refreshed,
            embed_lumina_materials_metadata=True,
            lumina_materials_dir=str(materials_root),
            lumina_materials_live_verify=True,
        )
        parsed = read_lumina_materials_from_3mf_bytes(out_3mf.read_bytes())
        assert parsed is not None and parsed.format_version == "v2" and parsed.document is not None
        assert len(parsed.document.slots) == 1
        assert parsed.document.slots[0].ref is not None
        assert parsed.document.slots[0].ref.material_id == mid
        assert parsed.document.slots[0].profile is None

    # Also verify updating an already-installed public revision via a stricter outer seed manifest.
    clear_caches()
    update_dir = tmp_path / "already_installed_tighten"
    update_dir.mkdir(parents=True, exist_ok=True)
    materials_root = update_dir / "materials"
    pub_seed = update_dir / "pub_seed.zip"
    deny_seed = update_dir / "deny_seed.zip"
    _build_nested_seed_zip(
        pub_seed,
        material_id="mat_seed_tighten",
        revision_id="rev_seed_tighten",
        inner_policy={},
        outer_policy={"visibility": "official"},
    )
    _build_nested_seed_zip(
        deny_seed,
        material_id="mat_seed_tighten",
        revision_id="rev_seed_tighten",
        inner_policy={},
        outer_policy={
            "visibility": "private",
            "public": False,
            "allow_3mf_profile_export": False,
            "profile_export_denied": True,
        },
    )
    monkeypatch.setattr(material_seed, "verify_seed_release", lambda _p, _k: "2026.12.19.test")
    monkeypatch.setattr(material_seed, "_local_seed_path", lambda: pub_seed)
    monkeypatch.setattr(
        material_seed,
        "seed_catalog_signature",
        lambda p, _k: (str(p), p.stat().st_size, p.name),
    )
    assert (
        material_seed.install_material_seed_revision(
            "mat_seed_tighten",
            "rev_seed_tighten",
            materials_dir=str(materials_root),
        )["installed_count"]
        == 1
    )
    monkeypatch.setattr(material_seed, "_local_seed_path", lambda: deny_seed)
    material_seed.install_material_seed_revision(
        "mat_seed_tighten",
        "rev_seed_tighten",
        materials_dir=str(materials_root),
    )
    sync_index = material_sync._load_material_sync_index(materials_root)
    assert sync_index["installed"]["mat_seed_tighten"].get("visibility") == "private"
    assert sync_index["installed"]["mat_seed_tighten"].get("profile_export_denied") is True
    assert sync_index["revisions"]["mat_seed_tighten"]["rev_seed_tighten"].get("visibility") == "private"
    loaded_tight = load_materials(["SeedBrand/seed-red"], materials_dir=str(materials_root))
    assert loaded_tight[0].export_identity is not None
    assert loaded_tight[0].export_identity.profile_export_denied is True
    assert loaded_tight[0].export_identity.allow_profile_export is False
    clear_caches()


def test_p1_duplicate_slot_identity_monotonic_denial_is_order_independent(
    tmp_path: Path,
) -> None:
    """Duplicate same-identity slot registrations must monotonically deny in both orders and via mesh metadata."""
    profile = StageAOpticalProfile(
        E=(0.85, 0.12, 0.12),
        k_per_mm=(2.0, 6.0, 6.0),
        white_c0=(0.96, 0.96, 0.96),
        black_c0=(0.02, 0.02, 0.02),
    )
    allowed = MaterialExportIdentity(
        material_id="mat_dup_red",
        revision_id="rev_dup_red",
        content_hash=_VALID_CONTENT_HASH,
        profile=profile,
        display_label="Red",
        allow_profile_export=True,
        profile_export_denied=False,
        source_slot_key="pub/red",
    )
    denied = MaterialExportIdentity(
        material_id="mat_dup_red",
        revision_id="rev_dup_red",
        content_hash=_VALID_CONTENT_HASH,
        profile=None,
        display_label="Red",
        allow_profile_export=False,
        profile_export_denied=True,
        source_slot_key="pub/red",
    )

    for order_name, pairs in (
        ("allow_then_deny", [("Red", allowed), ("Red", denied)]),
        ("deny_then_allow", [("Red", denied), ("Red", allowed)]),
    ):
        out_3mf = tmp_path / f"{order_name}.3mf"
        export_scene_with_bambu_metadata(
            scene=_make_simple_scene(["Red"]),
            output_path=str(out_3mf),
            slot_names=["Red"],
            preview_colors={"Red": [220, 40, 40, 255]},
            material_export_identities=pairs,
            embed_lumina_materials_metadata=True,
        )
        parsed = read_lumina_materials_from_3mf_bytes(out_3mf.read_bytes())
        assert parsed is not None and parsed.format_version == "v2" and parsed.document is not None
        assert len(parsed.document.slots) == 1
        assert parsed.document.slots[0].profile is None, f"{order_name} leaked profile"

    # Also verify mesh-attached denied identity overrides init-time allowed identity.
    scene = _make_simple_scene(["Red"])
    scene.geometry["Red"].metadata["lumina_material_identity"] = denied
    out_mesh = tmp_path / "mesh_override.3mf"
    export_scene_with_bambu_metadata(
        scene=scene,
        output_path=str(out_mesh),
        slot_names=["Red"],
        preview_colors={"Red": [220, 40, 40, 255]},
        material_export_identities=[("Red", allowed)],
        embed_lumina_materials_metadata=True,
    )
    parsed_mesh = read_lumina_materials_from_3mf_bytes(out_mesh.read_bytes())
    assert parsed_mesh is not None and parsed_mesh.format_version == "v2" and parsed_mesh.document is not None
    assert parsed_mesh.document.slots[0].profile is None


def test_p2_non_nfc_native_fields_canonicalize_identically_on_first_build_and_roundtrip() -> None:
    """Non-NFC native text (e.g. Cafe\\u0301) must serialize to identical canonical NFC bytes on first build and rebuild."""
    slot = SlotMetadata(
        slot_1based=1,
        role="physical",
        native=NativeSlotFields(
            filament_type="PLA",
            filament_settings_id="Cafe\u0301",
            filament_ids="GFA00",
            filament_colour="#FFFFFF",
        ),
        ref=MaterialRef(
            material_id="mat",
            revision_id="rev",
            content_hash=_VALID_CONTENT_HASH,
        ),
    )
    first = build_lumina_materials_v2_bytes(
        mode="planar_single_plate",
        slot_count=1,
        slots=[slot],
    )
    assert first.payload_bytes is not None and first.document is not None
    assert "Caf\u00e9".encode("utf-8") in first.payload_bytes
    assert "Cafe\u0301".encode("utf-8") not in first.payload_bytes

    parsed = parse_lumina_materials_bytes(first.payload_bytes)
    assert parsed.format_version == "v2" and parsed.document is not None
    rebuilt = build_lumina_materials_v2_bytes(
        mode=parsed.document.mode,
        slot_count=parsed.document.slot_count,
        slots=parsed.document.slots,
    )
    assert rebuilt.payload_bytes == first.payload_bytes
    assert rebuilt.document == first.document

    # Exact budget boundary must match the canonical NFC byte length.
    exact = build_lumina_materials_v2_bytes(
        mode="planar_single_plate",
        slot_count=1,
        slots=[slot],
        max_bytes=len(first.payload_bytes),
    )
    assert exact.payload_bytes == first.payload_bytes
    over_by_one = build_lumina_materials_v2_bytes(
        mode="planar_single_plate",
        slot_count=1,
        slots=[slot],
        max_bytes=len(first.payload_bytes) - 1,
    )
    assert over_by_one.payload_bytes is None
    assert over_by_one.omitted_reason == "exceeds_max_bytes"
