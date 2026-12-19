"""Core schema, optics, codec, ZIP security, and E2E tests for lumina_3mf_metadata v2."""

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


def test_lumina_3mf_metadata_package_has_zero_host_or_framework_dependencies() -> None:
    pkg_dir = Path(__file__).resolve().parents[1] / "core" / "lumina_3mf_metadata"
    forbidden = {"fastapi", "starlette", "numpy", "trimesh", "config", "cv2", "PIL", "fatcat_metadata"}
    for py_file in sorted(pkg_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, f"{py_file.name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                assert node.module.split(".")[0] not in forbidden, f"{py_file.name} imports {node.module}"


def test_v2_schema_accepts_high_luminance_and_high_attenuation() -> None:
    assert LUMINA_MATERIALS_V2_JSON_SCHEMA["$schema"] == "http://json-schema.org/draft-07/schema#"
    doc = validate_v2_document_dict(_valid_v2_doc_dict())
    assert doc.slot_count == 2
    assert len(doc.slots) == 1
    slot = doc.slots[0]
    assert isinstance(slot.profile, StageAOpticalProfile)
    assert slot.profile.E[0] == 1.25
    assert slot.profile.k_per_mm[0] == 220.0
    assert slot.profile.k_per_mm[1] == 199.999997


def test_v2_schema_rejects_all_8_audit_counterexamples() -> None:
    # 1. slot_1based == 0
    bad_slot_zero = _valid_v2_doc_dict()
    bad_slot_zero["slots"][0]["slot_1based"] = 0
    with pytest.raises(ValidationError):
        validate_v2_document_dict(bad_slot_zero)

    # 2. empty native object
    bad_empty_native = _valid_v2_doc_dict()
    bad_empty_native["slots"][0]["native"] = {}
    with pytest.raises(ValidationError):
        validate_v2_document_dict(bad_empty_native)

    # 3. invalid package_sha256 (not 64 lowercase hex)
    bad_pkg_digest = _valid_v2_doc_dict()
    bad_pkg_digest["slots"][0]["ref"]["package_sha256"] = f"sha256:{_VALID_SHA256}"
    with pytest.raises(ValidationError):
        validate_v2_document_dict(bad_pkg_digest)

    # 4. zero k_per_mm
    bad_zero_k = _valid_v2_doc_dict()
    bad_zero_k["slots"][0]["profile"]["k_per_mm"] = [0.0, 10.0, 10.0]
    with pytest.raises(ValidationError):
        validate_v2_document_dict(bad_zero_k)

    # 5. negative E
    bad_neg_e = _valid_v2_doc_dict()
    bad_neg_e["slots"][0]["profile"]["E"] = [-0.01, 0.5, 0.5]
    with pytest.raises(ValidationError):
        validate_v2_document_dict(bad_neg_e)

    # 6. short vector
    bad_short_vec = _valid_v2_doc_dict()
    bad_short_vec["slots"][0]["profile"]["white_c0"] = [0.9, 0.9]
    with pytest.raises(ValidationError):
        validate_v2_document_dict(bad_short_vec)

    # 7. missing black_c0
    bad_missing_black = _valid_v2_doc_dict()
    del bad_missing_black["slots"][0]["profile"]["black_c0"]
    with pytest.raises(ValidationError):
        validate_v2_document_dict(bad_missing_black)

    # 8. physical slot with neither ref nor profile
    bad_physical_empty = _valid_v2_doc_dict()
    del bad_physical_empty["slots"][0]["ref"]
    del bad_physical_empty["slots"][0]["profile"]
    with pytest.raises(ValidationError):
        validate_v2_document_dict(bad_physical_empty)


def test_strict_json_and_cross_field_rejections() -> None:
    # Duplicate JSON key
    dup_json = b'{"schema":"lumina.3mf.materials","schema":"lumina.3mf.materials","schema_version":2}'
    with pytest.raises(ValidationError) as exc_dup:
        parse_lumina_materials_bytes(dup_json)
    assert exc_dup.value.code == "duplicate_json_key"

    # NaN / Infinity
    nan_json = b'{"schema":"lumina.3mf.materials","schema_version":2,"mode":"m","slot_count":1,"slots":[{"slot_1based":1,"role":"physical","native":{"filament_type":"PLA"},"profile":{"model":"stage_a_ek.v1","space":"linear_srgb","E":[NaN,0.5,0.5],"k_per_mm":[1,1,1],"white_c0":[1,1,1],"black_c0":[0,0,0]}}]}'
    with pytest.raises(ValidationError) as exc_nan:
        parse_lumina_materials_bytes(nan_json)
    assert exc_nan.value.code == "nonfinite_json_constant"

    # Boolean disguised as number
    bad_bool = _valid_v2_doc_dict()
    bad_bool["slots"][0]["profile"]["E"] = [True, 0.5, 0.5]
    with pytest.raises(ValidationError):
        validate_v2_document_dict(bad_bool)

    # Numeric string disguised as number
    bad_str_num = _valid_v2_doc_dict()
    bad_str_num["slots"][0]["profile"]["k_per_mm"] = ["10.0", 10.0, 10.0]
    with pytest.raises(ValidationError):
        validate_v2_document_dict(bad_str_num)

    # Duplicate / out-of-order / out-of-bounds slot_1based
    slot1 = _valid_v2_doc_dict()["slots"][0]
    slot2 = dict(slot1, slot_1based=2)
    with pytest.raises(ValidationError):
        validate_v2_document_dict(_valid_v2_doc_dict(slot_count=2, slots=[slot2, slot1]))
    with pytest.raises(ValidationError):
        validate_v2_document_dict(_valid_v2_doc_dict(slot_count=2, slots=[slot1, slot1]))
    with pytest.raises(ValidationError):
        validate_v2_document_dict(_valid_v2_doc_dict(slot_count=1, slots=[slot2]))

    # Cross-filled content_hash (missing sha256: prefix)
    bad_ch = _valid_v2_doc_dict()
    bad_ch["slots"][0]["ref"]["content_hash"] = _VALID_SHA256
    with pytest.raises(ValidationError):
        validate_v2_document_dict(bad_ch)

    # Lowercase colour rejected in strict schema validator
    bad_colour = _valid_v2_doc_dict()
    bad_colour["slots"][0]["native"]["filament_colour"] = "#ffffff"
    with pytest.raises(ValidationError):
        validate_v2_document_dict(bad_colour)


def test_size_budget_degradation_policy() -> None:
    profile = StageAOpticalProfile(
        E=(0.8, 0.7, 0.6),
        k_per_mm=(12.0, 15.0, 20.0),
        white_c0=(0.95, 0.95, 0.95),
        black_c0=(0.02, 0.02, 0.02),
    )
    ref_slot = SlotMetadata(
        slot_1based=1,
        role="physical",
        native=NativeSlotFields(filament_type="PLA", filament_colour="#FFFFFF"),
        ref=MaterialRef(material_id="mat_1", revision_id="rev_1", content_hash=_VALID_CONTENT_HASH),
        profile=profile,
        label="A" * 150,
    )
    private_slot = SlotMetadata(
        slot_1based=2,
        role="physical",
        native=NativeSlotFields(filament_type="PLA", filament_colour="#112233"),
        ref=None,
        profile=profile,
        label="B" * 150,
    )

    full = build_lumina_materials_v2_bytes(mode="planar_single_plate", slot_count=2, slots=[ref_slot, private_slot])
    assert full.payload_bytes is not None
    full_len = len(full.payload_bytes)

    # Budget forces stripping labels (step 1)
    step1 = build_lumina_materials_v2_bytes(
        mode="planar_single_plate",
        slot_count=2,
        slots=[ref_slot, private_slot],
        max_bytes=full_len - 50,
    )
    assert step1.payload_bytes is not None
    assert step1.degraded_steps == ("stripped_labels",)
    assert all(s.label is None for s in step1.document.slots)
    assert step1.document.slots[0].profile is not None
    assert step1.document.slots[1].profile is not None

    # Budget forces stripping referenced profile (step 2), NEVER drops private snapshot
    step2 = build_lumina_materials_v2_bytes(
        mode="planar_single_plate",
        slot_count=2,
        slots=[ref_slot, private_slot],
        max_bytes=len(step1.payload_bytes) - 20,
    )
    assert step2.payload_bytes is not None
    assert step2.degraded_steps == ("stripped_labels", "stripped_referenced_profiles")
    assert step2.document.slots[0].profile is None
    assert step2.document.slots[0].ref is not None
    assert step2.document.slots[1].profile is not None  # private snapshot preserved!

    # Still over budget -> omit cleanly without truncating slots or dropping private snapshot
    omitted = build_lumina_materials_v2_bytes(
        mode="planar_single_plate",
        slot_count=2,
        slots=[ref_slot, private_slot],
        max_bytes=100,
    )
    assert omitted.payload_bytes is None
    assert omitted.omitted_reason == "exceeds_max_bytes"


def test_stage_a_stack_minimal_numerical_counterexample_zero_intermediate_clipping() -> None:
    layer1 = StageALayer(
        profile=StageAOpticalProfile(
            E=(1.25, 1.25, 1.25),
            k_per_mm=(220.0, 220.0, 220.0),
            white_c0=(0.95, 0.95, 0.95),
            black_c0=(0.0, 0.0, 0.0),
        ),
        thickness_mm=0.1,
    )
    layer2 = StageALayer(
        profile=StageAOpticalProfile(
            E=(0.0, 0.0, 0.0),
            k_per_mm=(math.log(2.0), math.log(2.0), math.log(2.0)),
            white_c0=(0.95, 0.95, 0.95),
            black_c0=(0.0, 0.0, 0.0),
        ),
        thickness_mm=1.0,
    )
    result = evaluate_stage_a_stack([layer1, layer2], backing_rgb=(0.0, 0.0, 0.0))
    expected = 0.625 * (1.0 - math.exp(-22.0))
    for channel in result.linear_rgb:
        assert abs(channel - expected) <= 1e-9
        assert abs(channel - 0.5) > 0.1  # intermediate [0, 1] clip would wrongly produce 0.5


def test_stage_a_stack_high_attenuation_thin_layer_and_rejections() -> None:
    high_k_profile = StageAOpticalProfile(
        E=(0.9, 0.4, 0.05),
        k_per_mm=(199.999997, 250.0, 1e6),
        white_c0=(0.95, 0.95, 0.95),
        black_c0=(0.01, 0.01, 0.01),
    )
    # Ultra-thin layer + extreme k underflow to 0.0 are both valid
    res = evaluate_stage_a_stack(
        [StageALayer(profile=high_k_profile, thickness_mm=1e-6)],
        backing_rgb=(0.95, 0.95, 0.95),
    )
    assert all(math.isfinite(c) for c in res.linear_rgb)

    # Display copy clips without mutating linear result
    bright_res = evaluate_stage_a_stack(
        [
            StageALayer(
                profile=StageAOpticalProfile(
                    E=(1.4, 0.5, 0.0),
                    k_per_mm=(50.0, 50.0, 50.0),
                    white_c0=(1.0, 1.0, 1.0),
                    black_c0=(0.0, 0.0, 0.0),
                ),
                thickness_mm=0.2,
            )
        ],
        backing_rgb=(0.0, 0.0, 0.0),
    )
    assert bright_res.linear_rgb[0] > 1.3
    assert "linear_rgb_exceeds_unit_range" in bright_res.warnings
    display = linear_to_display_rgb(bright_res.linear_rgb)
    assert display[0] == 255
    assert bright_res.linear_rgb[0] > 1.3  # untouched

    # Reject invalid optical inputs
    with pytest.raises(ValidationError):
        evaluate_stage_a_stack([StageALayer(profile=high_k_profile, thickness_mm=0.0)], (0.0, 0.0, 0.0))
    with pytest.raises(ValidationError):
        evaluate_stage_a_stack([StageALayer(profile=high_k_profile, thickness_mm=-0.1)], (0.0, 0.0, 0.0))
    with pytest.raises(ValidationError):
        evaluate_stage_a_stack([StageALayer(profile=high_k_profile, thickness_mm=float("nan"))], (0.0, 0.0, 0.0))
    with pytest.raises(ValidationError):
        evaluate_stage_a_stack([], (-0.1, 0.0, 0.0))


def test_parse_v1_and_unknown_major_version() -> None:
    v1_payload = {
        "schema_version": 1,
        "physical_spools": [{"slot": 1, "data_hash": _VALID_SHA256}],
        "slots": [{"slot": 1, "name": "White"}],
        "source_to_output_slot_map": {"1": 1},
    }
    parsed_v1 = parse_lumina_materials_bytes(json.dumps(v1_payload).encode("utf-8"))
    assert parsed_v1.format_version == "v1"
    assert parsed_v1.schema_version == 1
    assert parsed_v1.document is None
    assert parsed_v1.v1_payload is not None
    assert parsed_v1.v1_payload["schema_version"] == 1
    assert parsed_v1.v1_payload["physical_spools"] == ({"slot": 1, "data_hash": _VALID_SHA256},)
    assert parsed_v1.v1_payload["slots"] == ({"slot": 1, "name": "White"},)
    assert parsed_v1.v1_payload["source_to_output_slot_map"] == {"1": 1}
    # Deep immutability guard: nested dicts and lists cannot be mutated.
    with pytest.raises(TypeError):
        parsed_v1.v1_payload["schema_version"] = 999  # type: ignore[index]
    with pytest.raises(TypeError):
        parsed_v1.v1_payload["slots"][0]["name"] = "Mutated"  # type: ignore[index]

    future_payload = {"schema": LUMINA_MATERIALS_SCHEMA, "schema_version": 99, "slots": []}
    parsed_future = parse_lumina_materials_bytes(json.dumps(future_payload).encode("utf-8"))
    assert parsed_future.format_version == "unknown"
    assert parsed_future.schema_version == 99
    assert parsed_future.warning and "99" in parsed_future.warning


def test_zip_reader_rejects_duplicate_and_unsafe_members() -> None:
    valid_bytes = json.dumps(_valid_v2_doc_dict()).encode("utf-8")

    # Duplicate ZIP member
    dup_buf = io.BytesIO()
    with zipfile.ZipFile(dup_buf, "w") as zf:
        zf.writestr(LUMINA_MATERIALS_PART_PATH, valid_bytes)
        zf.writestr(LUMINA_MATERIALS_PART_PATH, valid_bytes)
    with pytest.raises(ValidationError) as exc_dup:
        read_lumina_materials_from_3mf_bytes(dup_buf.getvalue())
    assert exc_dup.value.code == "duplicate_zip_member"

    # Unsafe leading slash / traversal alias
    alias_buf = io.BytesIO()
    with zipfile.ZipFile(alias_buf, "w") as zf:
        zf.writestr(f"/{LUMINA_MATERIALS_PART_PATH}", valid_bytes)
    with pytest.raises(ValidationError) as exc_alias:
        read_lumina_materials_from_3mf_bytes(alias_buf.getvalue())
    assert exc_alias.value.code == "unsafe_zip_member_path"

    # Oversized member
    big_buf = io.BytesIO()
    with zipfile.ZipFile(big_buf, "w") as zf:
        zf.writestr(LUMINA_MATERIALS_PART_PATH, b" " * 2048)
    with pytest.raises(ValidationError) as exc_big:
        read_lumina_materials_from_3mf_bytes(big_buf.getvalue(), max_member_bytes=1024)
    assert exc_big.value.code == "zip_member_too_large"


def test_load_material_params_captures_real_identity_without_fabrication(tmp_path: Path) -> None:
    mat_dir = tmp_path / "local_spool_a"
    mat_dir.mkdir()
    archive_json = {
        "material_name": "Local White PLA",
        "material_type": "PLA",
        "stage_a_params_file": "stage_A_parameters.json",
    }
    stage_a_no_black = {
        "parameters": {
            "channels": [{"E": [0.9, 0.9, 0.9], "k": [15.0, 15.0, 15.0]}],
            "substrates": [{"substrate_id": "white", "C0": [0.95, 0.95, 0.95]}],
        }
    }
    (mat_dir / "material.json").write_text(json.dumps(archive_json), encoding="utf-8")
    (mat_dir / "stage_A_parameters.json").write_text(json.dumps(stage_a_no_black), encoding="utf-8")

    loaded = load_material_params("local_spool_a", materials_dir=str(tmp_path))
    assert loaded.export_identity is not None
    # Never fabricates material_id or revision_id from directory_name / material_name
    assert loaded.export_identity.material_id is None
    assert loaded.export_identity.revision_id is None
    assert loaded.export_identity.to_material_ref() is None
    # Never fabricates black_c0 = [0, 0, 0] when black substrate is absent
    assert loaded.export_identity.profile is None
    assert loaded.export_identity.allow_profile_export is False
    assert loaded.export_identity.content_hash is not None
    assert loaded.export_identity.content_hash.startswith("sha256:")


def test_e2e_single_plate_planar_3mf_export_readback_and_native_alignment(tmp_path: Path) -> None:
    slot_names = ["White", "Cyan"]
    scene = _make_simple_scene(slot_names)
    preview_colors = {0: [255, 255, 255, 255], 1: [0, 160, 220, 255]}

    public_profile = StageAOpticalProfile(
        E=(1.25, 0.92, 0.90),
        k_per_mm=(220.0, 199.999997, 14.2),
        white_c0=(0.98, 0.97, 0.96),
        black_c0=(0.02, 0.02, 0.02),
    )
    private_profile = StageAOpticalProfile(
        E=(0.12, 0.65, 0.85),
        k_per_mm=(40.0, 18.0, 12.0),
        white_c0=(0.95, 0.95, 0.95),
        black_c0=(0.01, 0.01, 0.01),
    )

    identities = [
        (
            "White",
            MaterialExportIdentity(
                material_id="mat_pub_white",
                revision_id="rev_pub_white_01",
                content_hash=_VALID_CONTENT_HASH,
                package_sha256=_VALID_SHA256,
                profile=public_profile,
                display_label="Fluorescent White PLA",
                allow_profile_export=True,
                source_slot_key="pub/white",
            ),
        ),
        (
            "Cyan",
            MaterialExportIdentity(
                material_id="mat_priv_cyan",
                revision_id="rev_priv_cyan_01",
                content_hash=f"sha256:{'c' * 64}",
                profile=private_profile,
                display_label="Private Cyan PLA",
                allow_profile_export=False,
                source_slot_key="priv/cyan",
            ),
        ),
    ]

    out_path = tmp_path / "planar_v2.3mf"
    export_scene_with_bambu_metadata(
        scene=scene,
        output_path=str(out_path),
        slot_names=slot_names,
        preview_colors=preview_colors,
        project_slot_names=slot_names,
        printer_id="bambu-h2d",
        slicer="BambuStudio",
        nozzle_size="0.4",
        material_export_identities=identities,
    )

    raw_3mf = out_path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(raw_3mf), "r") as zf:
        names = zf.namelist()
        assert names.count(LUMINA_MATERIALS_PART_PATH) == 1
        assert f"/{LUMINA_MATERIALS_PART_PATH}" not in names

        # Verify [Content_Types].xml is valid XML and registers .json as application/json
        ct_xml = ElementTree.fromstring(zf.read("[Content_Types].xml"))
        json_defaults = [
            elem
            for elem in ct_xml
            if elem.tag.endswith("Default") and (elem.attrib.get("Extension") or "").lower() == "json"
        ]
        assert len(json_defaults) == 1
        assert json_defaults[0].attrib.get("ContentType") == "application/json"

        # Verify native project_settings.config alignment and zero cipher pollution
        project_settings = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
        for note in project_settings.get("filament_notes", []):
            assert "lumina" not in str(note).lower()
            assert "mat_pub_white" not in str(note)
        for preset_name in project_settings.get("filament_settings_id", []):
            assert "mat_pub_white" not in str(preset_name)
        model_settings_text = zf.read("Metadata/model_settings.config").decode("utf-8")
        assert "mat_pub_white" not in model_settings_text
        assert "lumina_materials" not in model_settings_text

    # Independent v2 readback via safe ZIP helper
    parsed = read_lumina_materials_from_3mf_bytes(raw_3mf)
    assert parsed is not None
    assert parsed.format_version == "v2"
    assert parsed.document is not None
    doc = parsed.document
    assert doc.slot_count == len(project_settings["filament_colour"])
    assert [s.slot_1based for s in doc.slots] == [1, 2]

    # Slot 1: public material embeds both ref and high-luminance/high-k profile
    s1 = doc.slots[0]
    assert s1.native.filament_colour == project_settings["filament_colour"][0].upper()
    assert s1.native.filament_type == project_settings["filament_type"][0]
    assert s1.native.filament_settings_id == project_settings["filament_settings_id"][0]
    assert s1.ref is not None and s1.ref.material_id == "mat_pub_white"
    assert isinstance(s1.profile, StageAOpticalProfile)
    assert s1.profile.E[0] == 1.25
    assert s1.profile.k_per_mm[0] == 220.0

    # Slot 2: private material keeps ref but does NOT leak private optical profile by default
    s2 = doc.slots[1]
    assert s2.native.filament_colour == project_settings["filament_colour"][1].upper()
    assert s2.ref is not None and s2.ref.material_id == "mat_priv_cyan"
    assert s2.profile is None


def test_e2e_same_name_different_revision_conflict_is_blocked(tmp_path: Path) -> None:
    scene = _make_simple_scene(["White"])
    preview_colors = {0: [255, 255, 255, 255]}
    conflicting = [
        (
            "White",
            MaterialExportIdentity(
                material_id="mat_white",
                revision_id="rev_batch_A",
                content_hash=_VALID_CONTENT_HASH,
                source_slot_key="spool_a",
            ),
        ),
        (
            "White",
            MaterialExportIdentity(
                material_id="mat_white",
                revision_id="rev_batch_B",
                content_hash=f"sha256:{'d' * 64}",
                source_slot_key="spool_b",
            ),
        ),
    ]
    with pytest.raises(MaterialIdentityConflictError):
        export_scene_with_bambu_metadata(
            scene=scene,
            output_path=str(tmp_path / "conflict.3mf"),
            slot_names=["White"],
            preview_colors=preview_colors,
            project_slot_names=["White"],
            material_export_identities=conflicting,
        )


def test_e2e_disabled_switch_omits_lumina_materials_part(tmp_path: Path) -> None:
    scene = _make_simple_scene(["White"])
    preview_colors = {0: [255, 255, 255, 255]}
    identities = {
        "White": MaterialExportIdentity(
            material_id="mat_white",
            revision_id="rev_01",
            content_hash=_VALID_CONTENT_HASH,
        )
    }
    out_path = tmp_path / "disabled.3mf"
    export_scene_with_bambu_metadata(
        scene=scene,
        output_path=str(out_path),
        slot_names=["White"],
        preview_colors=preview_colors,
        project_slot_names=["White"],
        material_export_identities=identities,
        embed_lumina_materials_metadata=False,
    )
    with zipfile.ZipFile(out_path, "r") as zf:
        assert LUMINA_MATERIALS_PART_PATH not in zf.namelist()
    assert read_lumina_materials_from_3mf_bytes(out_path.read_bytes()) is None


def test_attach_lumina_materials_rejects_duplicate_part_and_conflicting_content_type() -> None:
    model_metadata: dict = {
        "parts": [{"path": f"/{LUMINA_MATERIALS_PART_PATH}", "media_type": "application/json", "content": "{}"}],
        "content_types": [],
    }
    with pytest.raises(ValueError, match="Duplicate"):
        _attach_lumina_materials_metadata_part(model_metadata, "{}")

    conflicting_ct: dict = {
        "parts": [],
        "content_types": [{"extension": "json", "media_type": "text/plain"}],
    }
    with pytest.raises(ValueError, match="Conflicting"):
        _attach_lumina_materials_metadata_part(conflicting_ct, "{}")

    # Defensive detail: valid first .json entry followed by conflicting case-variant .JSON entry must fail.
    second_conflict_ct: dict = {
        "parts": [],
        "content_types": [
            {"extension": "json", "media_type": "application/json"},
            {"extension": "JSON", "media_type": "text/plain"},
        ],
    }
    with pytest.raises(ValueError, match="Conflicting"):
        _attach_lumina_materials_metadata_part(second_conflict_ct, "{}")


def test_p0_label_rejects_directory_fallback_paths_and_urls(tmp_path: Path) -> None:
    # 1. Missing material_name in folder/no-label must NOT fall back to directory path.
    _write_test_material_archive(
        tmp_path,
        "folder/no-label",
        material_name=None,
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_nolabel", "revision_id": "rev_1"},
    )
    loaded_no_label = load_material_params("folder/no-label", materials_dir=str(tmp_path))
    assert loaded_no_label.export_identity is not None
    assert loaded_no_label.export_identity.display_label is None

    # 2. URL with token in material_name must NOT enter display_label or 3MF label.
    _write_test_material_archive(
        tmp_path,
        "url_mat",
        material_name="https://example.invalid/?token=demo",
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_url", "revision_id": "rev_1"},
    )
    loaded_url = load_material_params("url_mat", materials_dir=str(tmp_path))
    assert loaded_url.export_identity is not None
    assert loaded_url.export_identity.display_label is None

    # 3. Direct write-side builder must reject unsafe labels with paths/URLs/query strings.
    for bad_label in (
        "folder/no-label",
        "folder\\no-label",
        "../secret",
        "https://example.invalid/?token=demo",
        "file:///etc/passwd",
        "PLA?token=secret",
    ):
        slot = SlotMetadata(
            slot_1based=1,
            role="physical",
            native=NativeSlotFields(filament_type="PLA"),
            ref=MaterialRef("mat_1", "rev_1", content_hash=_VALID_CONTENT_HASH),
            label=bad_label,
        )
        with pytest.raises(ValidationError) as exc_info:
            build_lumina_materials_v2_bytes(mode="planar_single_plate", slot_count=1, slots=[slot])
        assert exc_info.value.code == "unsafe_label"

    # 4. Writer also sanitizes unsafe display_label on manually constructed MaterialExportIdentity.
    out_path = tmp_path / "sanitized_label.3mf"
    export_scene_with_bambu_metadata(
        scene=_make_simple_scene(["White"]),
        output_path=str(out_path),
        slot_names=["White"],
        preview_colors={0: [255, 255, 255, 255]},
        project_slot_names=["White"],
        material_export_identities=[
            (
                "White",
                MaterialExportIdentity(
                    material_id="mat_w",
                    revision_id="rev_w",
                    content_hash=_VALID_CONTENT_HASH,
                    display_label="https://example.invalid/?token=demo",
                ),
            )
        ],
    )
    parsed = read_lumina_materials_from_3mf_bytes(out_path.read_bytes())
    assert parsed is not None and parsed.document is not None
    assert parsed.document.slots[0].label is None


def test_p1_3_hdr_values_allowed_and_multichannel_disables_snapshot(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # HDR E=1.25 and white_c0=1.25 must load cleanly without [0, 1] rejection.
    _write_test_material_archive(
        tmp_path,
        "hdr_fluor",
        material_name="Fluorescent HDR",
        e_vec=[1.25, 0.9, 0.8],
        k_vec=[12.0, 20.0, 30.0],
        white_c0=[1.25, 0.98, 0.96],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"allow_3mf_profile_export": True},
    )
    hdr = load_material_params("hdr_fluor", materials_dir=str(tmp_path))
    assert hdr.E[0] == pytest.approx(1.25)
    assert hdr.C0_white[0] == pytest.approx(1.25)
    assert hdr.export_identity is not None and hdr.export_identity.profile is not None
    assert hdr.export_identity.profile.E[0] == pytest.approx(1.25)
    assert hdr.export_identity.profile.white_c0[0] == pytest.approx(1.25)

    # Multi-channel archive disables profile snapshot export and emits a warning.
    _write_test_material_archive(
        tmp_path,
        "multi_ch",
        material_name="Multi Channel",
        black_c0=[0.02, 0.02, 0.02],
        extra_channels=[{"E": [0.2, 0.3, 0.4], "k": [5.0, 6.0, 7.0]}],
        extra_archive_fields={"allow_3mf_profile_export": True},
    )
    with caplog.at_level("WARNING"):
        mc = load_material_params("multi_ch", materials_dir=str(tmp_path))
    assert mc.export_identity is not None
    assert mc.export_identity.profile is None
    assert mc.export_identity.allow_profile_export is False
    assert mc.export_identity.profile_disabled_reason == "ambiguous_multi_channel"
    assert any("channels" in rec.message for rec in caplog.records)


def test_p1_5_write_side_strict_types_budget_cap_and_non_conflict_degradation(tmp_path: Path) -> None:
    # 1. Write-side builder rejects bool and numeric string BEFORE float() coercion.
    for bad_e in ([True, 0.5, 0.5], ["2.5", 0.5, 0.5]):
        bad_slot = SlotMetadata(
            slot_1based=1,
            role="physical",
            native=NativeSlotFields(filament_type="PLA"),
            profile=StageAOpticalProfile(
                E=bad_e,  # type: ignore[arg-type]
                k_per_mm=(10.0, 10.0, 10.0),
                white_c0=(0.95, 0.95, 0.95),
                black_c0=(0.02, 0.02, 0.02),
            ),
        )
        with pytest.raises(ValidationError) as exc_info:
            build_lumina_materials_v2_bytes(mode="planar_single_plate", slot_count=1, slots=[bad_slot])
        assert exc_info.value.code == "invalid_number"

    # 2. _solver_vector rejects boolean E in stage_A_parameters.json.
    _write_test_material_archive(
        tmp_path,
        "bool_e",
        material_name="Bool E",
        e_vec=[True, 0.5, 0.5],
        black_c0=[0.02, 0.02, 0.02],
    )
    with pytest.raises(ValueError, match="finite numbers"):
        load_material_params("bool_e", materials_dir=str(tmp_path))

    # 3. max_bytes > 256 KiB is rejected on build and read.
    valid_slot = SlotMetadata(
        slot_1based=1,
        role="physical",
        native=NativeSlotFields(filament_type="PLA"),
        ref=MaterialRef("mat_1", "rev_1", content_hash=_VALID_CONTENT_HASH),
    )
    with pytest.raises(ValueError):
        build_lumina_materials_v2_bytes(
            mode="planar_single_plate",
            slot_count=1,
            slots=[valid_slot],
            max_bytes=999_999,
        )
    with pytest.raises(ValueError):
        read_lumina_materials_from_3mf_bytes(b"not-used", max_member_bytes=999_999)

    # 4. Non-conflict unwriteable extension (129-char revision_id) degrades cleanly, preserving native 3MF.
    out_degraded = tmp_path / "long_rev_degraded.3mf"
    export_scene_with_bambu_metadata(
        scene=_make_simple_scene(["White"]),
        output_path=str(out_degraded),
        slot_names=["White"],
        preview_colors={0: [255, 255, 255, 255]},
        project_slot_names=["White"],
        material_export_identities=[
            (
                "White",
                MaterialExportIdentity(
                    material_id="mat_long_rev",
                    revision_id="r" * 129,
                    content_hash=_VALID_CONTENT_HASH,
                ),
            )
        ],
    )
    assert out_degraded.is_file()
    assert read_lumina_materials_from_3mf_bytes(out_degraded.read_bytes()) is None


def test_p1_6_untrusted_zip_and_json_bounds_strict_v1_and_expm1() -> None:
    valid_bytes = json.dumps(_valid_v2_doc_dict()).encode("utf-8")

    # 1. Traversal or backslash alias alongside a valid member MUST still be rejected.
    for bad_member in ("../Metadata/lumina_materials.json", "Metadata\\lumina_materials.json"):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(LUMINA_MATERIALS_PART_PATH, valid_bytes)
            zf.writestr(bad_member, valid_bytes)
        with pytest.raises(ValidationError) as exc_info:
            read_lumina_materials_from_3mf_bytes(buf.getvalue())
        assert exc_info.value.code == "unsafe_zip_member_path"

    # 2. Corrupt / truncated ZIP converts cleanly to ValidationError(code="invalid_zip").
    with pytest.raises(ValidationError) as exc_corrupt:
        read_lumina_materials_from_3mf_bytes(b"PK\x03\x04corrupt_zip_payload_without_eocd")
    assert exc_corrupt.value.code == "invalid_zip"

    # 3. 2,000-layer nested JSON is rejected cleanly.
    deep_json = (b'{"a":' * 2000) + b"1" + (b"}" * 2000)
    with pytest.raises(ValidationError) as exc_deep:
        parse_lumina_materials_bytes(deep_json)
    assert exc_deep.value.code == "json_nesting_too_deep"

    # 4. 1e999 in an extension field is rejected (never becomes inf in raw_payload).
    doc_ext_inf = _valid_v2_doc_dict()
    raw_ext_inf = json.dumps(doc_ext_inf).replace('"mode":', '"ext_huge":1e999,"mode":').encode("utf-8")
    with pytest.raises(ValidationError) as exc_inf:
        parse_lumina_materials_bytes(raw_ext_inf)
    assert exc_inf.value.code == "nonfinite_json_number"

    # 5. 401-digit integer in E converts cleanly to ValidationError (no bare OverflowError).
    huge_int_str = "9" * 401
    raw_huge_int = (
        '{"schema":"lumina.3mf.materials","schema_version":2,"mode":"m","slot_count":1,'
        '"slots":[{"slot_1based":1,"role":"physical","native":{"filament_type":"PLA"},'
        f'"profile":{{"model":"stage_a_ek.v1","space":"linear_srgb","E":[{huge_int_str},0.5,0.5],'
        '"k_per_mm":[1,1,1],"white_c0":[1,1,1],"black_c0":[0,0,0]}}]}'
    ).encode("utf-8")
    with pytest.raises(ValidationError) as exc_ovf:
        parse_lumina_materials_bytes(raw_huge_int)
    assert exc_ovf.value.code == "integer_overflow"

    # 6. Strict v1 recognition rejects malformed v1 shapes.
    for bad_v1 in (b'{"slots":false}', b'{"schema_version":null,"slots":[]}'):
        with pytest.raises(ValidationError):
            parse_lumina_materials_bytes(bad_v1)

    # 7. Optics validates full StageAOpticalProfile (including black_c0/white_c0) and uses expm1.
    bad_black_profile = StageAOpticalProfile(
        E=(0.5, 0.5, 0.5),
        k_per_mm=(10.0, 10.0, 10.0),
        white_c0=(0.95, 0.95, 0.95),
        black_c0=None,  # type: ignore[arg-type]
    )
    with pytest.raises(ValidationError):
        evaluate_stage_a_stack([StageALayer(bad_black_profile, 0.1)], backing_rgb=(0.0, 0.0, 0.0))

    extreme_small_kt = StageAOpticalProfile(
        E=(1e9, 1e9, 1e9),
        k_per_mm=(1.0, 1.0, 1.0),
        white_c0=(1.0, 1.0, 1.0),
        black_c0=(0.0, 0.0, 0.0),
    )
    res_expm1 = evaluate_stage_a_stack([StageALayer(extreme_small_kt, 1e-12)], backing_rgb=(0.0, 0.0, 0.0))
    assert math.isclose(res_expm1.linear_rgb[0], 1e-3, rel_tol=1e-12, abs_tol=1e-15)


def test_r3_p1_1_ref_id_and_read_write_label_validation(tmp_path: Path) -> None:
    from core.lumina_3mf_metadata import is_safe_label, is_safe_ref_id, sanitize_safe_label

    # 1. Unsafe ref IDs rejected by is_safe_ref_id and by read-side parser, omitted by writer without rewriting.
    assert is_safe_ref_id("folder/private") is False
    assert is_safe_ref_id("https://example.invalid/?key=demo") is False
    assert is_safe_ref_id("rev_\ud800") is False
    assert is_safe_ref_id("rev\x81id") is False
    assert is_safe_ref_id("mat_valid-1.0") is True

    doc_bad_ref = _valid_v2_doc_dict()
    doc_bad_ref["slots"][0]["ref"]["revision_id"] = "https://example.invalid/?key=demo"
    with pytest.raises(ValidationError) as exc_ref:
        parse_lumina_materials_bytes(json.dumps(doc_bad_ref).encode("utf-8"))
    assert exc_ref.value.code == "unsafe_ref_id"

    out_unsafe_ref = tmp_path / "unsafe_ref.3mf"
    export_scene_with_bambu_metadata(
        scene=_make_simple_scene(["White"]),
        output_path=str(out_unsafe_ref),
        slot_names=["White"],
        preview_colors={0: [255, 255, 255, 255]},
        project_slot_names=["White"],
        material_export_identities=[
            (
                "White",
                MaterialExportIdentity(
                    material_id="folder/private",
                    revision_id="https://example.invalid/?key=demo",
                    content_hash=_VALID_CONTENT_HASH,
                    profile=StageAOpticalProfile(
                        E=(0.5, 0.5, 0.5),
                        k_per_mm=(10.0, 10.0, 10.0),
                        white_c0=(0.95, 0.95, 0.95),
                        black_c0=(0.02, 0.02, 0.02),
                    ),
                    allow_profile_export=True,
                    display_label="Safe White",
                ),
            )
        ],
    )
    parsed_unsafe_ref = read_lumina_materials_from_3mf_bytes(out_unsafe_ref.read_bytes())
    assert parsed_unsafe_ref is not None and parsed_unsafe_ref.document is not None
    assert parsed_unsafe_ref.document.slots[0].ref is None  # Omitted, NOT rewritten!
    assert parsed_unsafe_ref.document.slots[0].profile is not None

    # 2. Unsafe labels rejected identically on BOTH write side and read side (including U+0081, U+0001, red?key).
    for bad_label in (
        "Red\x81Name",
        "Red\x01Name",
        "red?key",
        "x?token=demo",
        "path/to/file",
        "https://example.invalid/a",
        "file:///etc/passwd",
    ):
        assert is_safe_label(bad_label) is False
        assert sanitize_safe_label(bad_label) is None
        doc_bad_lbl = _valid_v2_doc_dict()
        doc_bad_lbl["slots"][0]["label"] = bad_label
        with pytest.raises(ValidationError) as exc_lbl:
            parse_lumina_materials_bytes(json.dumps(doc_bad_lbl).encode("utf-8"))
        assert exc_lbl.value.code == "unsafe_label"


def test_r3_p1_5_overflow_int_and_lone_surrogate_degrade_to_validation_error(tmp_path: Path) -> None:
    # 1. Black substrate C0 containing 10**400 must not raise OverflowError; disables snapshot cleanly.
    _write_test_material_archive(
        tmp_path,
        "huge_black",
        material_name="Huge Black",
        e_vec=[0.8, 0.2, 0.1],
        black_c0=[10**400, 0.02, 0.02],
        extra_archive_fields={"public": True},
    )
    loaded = load_material_params("huge_black", materials_dir=str(tmp_path))
    assert loaded.export_identity is not None
    assert loaded.export_identity.profile is None

    # 2. Optics raises ValidationError (NOT bare OverflowError) for 10**400 in any vector or thickness.
    for field_name in ("E", "k_per_mm", "white_c0", "black_c0"):
        kwargs = {
            "E": (0.5, 0.5, 0.5),
            "k_per_mm": (10.0, 10.0, 10.0),
            "white_c0": (0.95, 0.95, 0.95),
            "black_c0": (0.02, 0.02, 0.02),
        }
        kwargs[field_name] = (10**400, 1.0, 1.0)
        with pytest.raises(ValidationError) as exc_ovf:
            evaluate_stage_a_stack([StageALayer(StageAOpticalProfile(**kwargs), 0.1)], backing_rgb=(0.0, 0.0, 0.0))
        assert exc_ovf.value.code == "numeric_overflow"

    valid_prof = StageAOpticalProfile(
        E=(0.5, 0.5, 0.5),
        k_per_mm=(10.0, 10.0, 10.0),
        white_c0=(0.95, 0.95, 0.95),
        black_c0=(0.02, 0.02, 0.02),
    )
    with pytest.raises(ValidationError) as exc_thick:
        evaluate_stage_a_stack([StageALayer(valid_prof, 10**400)], backing_rgb=(0.0, 0.0, 0.0))
    assert exc_thick.value.code == "numeric_overflow"

    # 3. Lone surrogate revision_id="rev_\ud800" raises ValidationError (NOT UnicodeEncodeError) in builder
    # and degrades cleanly in Bambu3MFWriter so native 3MF export succeeds.
    surrogate_slot = SlotMetadata(
        slot_1based=1,
        role="physical",
        native=NativeSlotFields(filament_type="PLA"),
        ref=MaterialRef("mat_sur", "rev_\ud800", content_hash=_VALID_CONTENT_HASH),
    )
    with pytest.raises(ValidationError):
        build_lumina_materials_v2_bytes(mode="planar_single_plate", slot_count=1, slots=[surrogate_slot])

    out_sur = tmp_path / "surrogate_degraded.3mf"
    export_scene_with_bambu_metadata(
        scene=_make_simple_scene(["White"]),
        output_path=str(out_sur),
        slot_names=["White"],
        preview_colors={0: [255, 255, 255, 255]},
        project_slot_names=["White"],
        material_export_identities=[
            (
                "White",
                MaterialExportIdentity(
                    material_id="mat_sur",
                    revision_id="rev_\ud800",
                    content_hash=_VALID_CONTENT_HASH,
                ),
            )
        ],
    )
    assert out_sur.is_file()
    assert read_lumina_materials_from_3mf_bytes(out_sur.read_bytes()) is None


def test_r3_p1_6_zip_central_directory_mismatch_and_exception_normalization() -> None:
    import struct

    valid_bytes = json.dumps(_valid_v2_doc_dict()).encode("utf-8")

    # 1. Forged ZIP with 16,385 actual central directory entries where EOCD lies and declares 16,384.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr(LUMINA_MATERIALS_PART_PATH, valid_bytes)
        for idx in range(16384):
            zf.writestr(f"e/{idx}", b"")
    raw_zip = bytearray(buf.getvalue())
    eocd_idx = raw_zip.rfind(b"PK\x05\x06")
    assert eocd_idx > 0
    # Patch both disk_entries and total_entries in EOCD to 16384 (lying about actual 16385 entries).
    struct.pack_into("<HH", raw_zip, eocd_idx + 8, 16384, 16384)
    with pytest.raises(ValidationError) as exc_cd:
        read_lumina_materials_from_3mf_bytes(bytes(raw_zip))
    assert exc_cd.value.code in {"zip_directory_too_large", "zip_directory_mismatch"}

    # 2. Central directory extract_version=99 (unsupported version 9.9 -> NotImplementedError) normalized to ValidationError.
    buf_ver = io.BytesIO()
    with zipfile.ZipFile(buf_ver, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(LUMINA_MATERIALS_PART_PATH, valid_bytes)
    raw_ver = bytearray(buf_ver.getvalue())
    cd_idx = raw_ver.find(b"PK\x01\x02")
    assert cd_idx > 0
    # Patch compression method to unsupported 99 (triggers NotImplementedError in zipfile.open).
    struct.pack_into("<H", raw_ver, cd_idx + 10, 99)
    with pytest.raises(ValidationError) as exc_ver:
        read_lumina_materials_from_3mf_bytes(bytes(raw_ver))
    assert exc_ver.value.code == "invalid_zip"

    # 3. Stream raising OverflowError during seek/read is normalized to ValidationError.
    class _OverflowStream:
        def tell(self) -> int:
            return 0

        def seek(self, offset: int, whence: int = 0) -> int:
            raise OverflowError("simulated stream overflow")

        def read(self, n: int = -1) -> bytes:
            return b""

    with pytest.raises(ValidationError) as exc_stream:
        read_lumina_materials_from_3mf_bytes(_OverflowStream())  # type: ignore[arg-type]
    assert exc_stream.value.code == "invalid_zip"


def test_r3_defensive_deep_freeze_mapping_proxy_and_max_depth_clamp() -> None:
    from types import MappingProxyType
    from core.lumina_3mf_metadata import ParsedMaterialsResult, parse_strict_json_bytes

    # 1. External mutation of nested dict inside an already-wrapped MappingProxyType must NOT leak.
    nested = {"x": 1}
    outer = {"model": "opaque.v9", "nested": nested}
    wrapped = MappingProxyType(outer)

    slot = SlotMetadata(
        slot_1based=1,
        role="physical",
        native=NativeSlotFields(filament_type="PLA"),
        profile=wrapped,
    )
    parsed = ParsedMaterialsResult(
        format_version="unknown",
        schema_version=99,
        raw_payload=wrapped,
    )
    nested["x"] = 2
    assert isinstance(slot.profile, MappingProxyType)
    assert slot.profile["nested"]["x"] == 1
    assert parsed.raw_payload is not None
    assert parsed.raw_payload["nested"]["x"] == 1

    # 2. parse_strict_json_bytes clamps max_depth to [1, 32] (rejects 33, 0, bool).
    depth_33 = (b'{"a":' * 33) + b"1" + (b"}" * 33)
    for bad_depth in (33, 0, -1, True):
        with pytest.raises(ValidationError) as exc_md:
            parse_strict_json_bytes(depth_33, max_depth=bad_depth)  # type: ignore[arg-type]
        assert exc_md.value.code == "invalid_max_depth"


def test_r4_p1_1_ref_id_preserves_raw_type_and_control_chars_without_stripping(tmp_path: Path) -> None:
    bad_revisions: list[Any] = [
        "revBAD\n",
        "revBAD\u0085",
        1234,
        ["rev_list"],
        {"id": "rev_obj"},
    ]
    for idx, bad_rev in enumerate(bad_revisions):
        dir_name = f"bad_rev_{idx}"
        _write_test_material_archive(
            tmp_path,
            dir_name,
            material_name=f"Bad Rev {idx}",
            e_vec=[0.8, 0.2, 0.1],
            black_c0=[0.02, 0.02, 0.02],
            extra_archive_fields={"material_id": "mat_ok", "revision_id": bad_rev, "public": True},
        )
        loaded = load_material_params(dir_name, materials_dir=str(tmp_path))
        assert loaded.export_identity is not None
        # Invalid explicit IDs (control chars or non-strings) MUST be rejected at load time
        # without stripping into "revBAD" or coercing via str().
        assert loaded.export_identity.material_id is None
        assert loaded.export_identity.revision_id is None

        out_path = tmp_path / f"bad_rev_{idx}.3mf"
        export_scene_with_bambu_metadata(
            scene=_make_simple_scene([f"Bad Rev {idx}"]),
            output_path=str(out_path),
            slot_names=[f"Bad Rev {idx}"],
            preview_colors={0: [200, 50, 30, 255]},
            project_slot_names=[f"Bad Rev {idx}"],
            material_export_identities=[(f"Bad Rev {idx}", loaded.export_identity)],
        )
        parsed = read_lumina_materials_from_3mf_bytes(out_path.read_bytes())
        assert parsed is not None and parsed.document is not None
        # Unsafe or non-string ref IDs MUST omit ref completely (never rewritten).
        assert parsed.document.slots[0].ref is None


def test_r4_p1_6_zip_nul_truncation_alias_and_single_disk_count_mismatch() -> None:
    import struct

    valid_bytes = json.dumps(_valid_v2_doc_dict()).encode("utf-8")

    # 1. Real NUL truncation alias alongside valid member in raw ZIP bytes MUST be rejected.
    buf_nul = io.BytesIO()
    placeholder = f"{LUMINA_MATERIALS_PART_PATH}Xfoo"
    with zipfile.ZipFile(buf_nul, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr(LUMINA_MATERIALS_PART_PATH, valid_bytes)
        zf.writestr(placeholder, b"decoy")
    raw_nul = buf_nul.getvalue().replace(
        placeholder.encode("utf-8"),
        f"{LUMINA_MATERIALS_PART_PATH}\x00foo".encode("utf-8"),
    )
    with pytest.raises(ValidationError) as exc_nul:
        read_lumina_materials_from_3mf_bytes(raw_nul)
    assert exc_nul.value.code == "unsafe_zip_member_path"

    # 2. Standard ZIP: single-disk entry count patched to 0 while total_entries stays 1.
    buf_std = io.BytesIO()
    with zipfile.ZipFile(buf_std, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr(LUMINA_MATERIALS_PART_PATH, valid_bytes)
    raw_std = bytearray(buf_std.getvalue())
    eocd_std = raw_std.rfind(b"PK\x05\x06")
    assert eocd_std > 0
    struct.pack_into("<H", raw_std, eocd_std + 8, 0)
    with pytest.raises(ValidationError) as exc_std:
        read_lumina_materials_from_3mf_bytes(bytes(raw_std))
    assert exc_std.value.code == "zip_directory_mismatch"

    # 3. ZIP64: real ZIP64 EOCD + locator with 1 entry succeeds when consistent,
    # and is rejected when ZIP64 disk_entries is patched to 0 while total_entries stays 1.
    buf_z64 = io.BytesIO()
    with zipfile.ZipFile(buf_z64, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr(LUMINA_MATERIALS_PART_PATH, valid_bytes)
    base_zip = buf_z64.getvalue()
    base_eocd_pos = base_zip.rfind(b"PK\x05\x06")
    assert base_eocd_pos > 0
    _d, _cd_d, _de, _te, cd_size, cd_offset, _cl = struct.unpack(
        "<HHHHIIH", base_zip[base_eocd_pos + 4 : base_eocd_pos + 22]
    )
    z64_eocd_offset = base_eocd_pos
    z64_eocd_record = struct.pack(
        "<4sQHHIIQQQQ",
        b"PK\x06\x06",
        44,  # size of remaining ZIP64 EOCD record
        45,  # version made by
        45,  # version needed to extract
        0,   # disk number
        0,   # cd start disk
        1,   # disk_entries
        1,   # total_entries
        cd_size,
        cd_offset,
    )
    z64_locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, z64_eocd_offset, 1)
    eocd_with_sentinels = struct.pack(
        "<4sHHHHIIH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0
    )
    valid_z64_bytes = base_zip[:base_eocd_pos] + z64_eocd_record + z64_locator + eocd_with_sentinels
    ok_z64 = read_lumina_materials_from_3mf_bytes(valid_z64_bytes)
    assert ok_z64 is not None and ok_z64.document is not None

    # Patch ZIP64 EOCD disk_entries (offset +24) to 0 while keeping total_entries=1.
    bad_z64_bytes = bytearray(valid_z64_bytes)
    struct.pack_into("<Q", bad_z64_bytes, z64_eocd_offset + 24, 0)
    with pytest.raises(ValidationError) as exc_z64:
        read_lumina_materials_from_3mf_bytes(bytes(bad_z64_bytes))
    assert exc_z64.value.code == "zip_directory_mismatch"


def test_r5_p1_6_zip64_long_comment_and_disk_consistency() -> None:
    import struct

    valid_bytes = json.dumps(_valid_v2_doc_dict()).encode("utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr(LUMINA_MATERIALS_PART_PATH, valid_bytes)
    base_zip = buf.getvalue()
    base_eocd_pos = base_zip.rfind(b"PK\x05\x06")
    assert base_eocd_pos > 0
    _d, _cd_d, _de, _te, cd_size, cd_offset, _cl = struct.unpack(
        "<HHHHIIH", base_zip[base_eocd_pos + 4 : base_eocd_pos + 22]
    )
    prefix = base_zip[:base_eocd_pos]
    z64_eocd_offset = base_eocd_pos

    def _build_z64(
        *,
        comment_len: int = 0,
        eocd_sentinels: bool = False,
        eocd_disk: int = 0,
        eocd_cd_disk: int = 0,
        loc_disk: int = 0,
        total_disks: int = 1,
        z64_disk_entries: int = 1,
        z64_total_entries: int = 1,
    ) -> bytes:
        z64_eocd = struct.pack(
            "<4sQHHIIQQQQ",
            b"PK\x06\x06",
            44,
            45,
            45,
            0,
            0,
            z64_disk_entries,
            z64_total_entries,
            cd_size,
            cd_offset,
        )
        z64_locator = struct.pack(
            "<4sIQI", b"PK\x06\x07", loc_disk, z64_eocd_offset, total_disks
        )
        if eocd_sentinels:
            eocd = struct.pack(
                "<4sHHHHIIH",
                b"PK\x05\x06",
                0xFFFF,
                0xFFFF,
                0xFFFF,
                0xFFFF,
                0xFFFFFFFF,
                0xFFFFFFFF,
                comment_len,
            )
        else:
            eocd = struct.pack(
                "<4sHHHHIIH",
                b"PK\x05\x06",
                eocd_disk,
                eocd_cd_disk,
                1,
                1,
                cd_size,
                cd_offset,
                comment_len,
            )
        return prefix + z64_eocd + z64_locator + eocd + (b"C" * comment_len)

    # 1. All 4 comment lengths (0, 65515, 65516, 65535): valid ZIP64 passes (both non-sentinel and sentinel EOCD),
    # while ZIP64 disk_entries=0 / total_entries=1 is rejected with zip_directory_mismatch!
    for comment_len in (0, 65515, 65516, 65535):
        ok_non_sentinel = read_lumina_materials_from_3mf_bytes(
            _build_z64(comment_len=comment_len, eocd_sentinels=False)
        )
        assert ok_non_sentinel is not None and ok_non_sentinel.document is not None

        ok_sentinel = read_lumina_materials_from_3mf_bytes(
            _build_z64(comment_len=comment_len, eocd_sentinels=True)
        )
        assert ok_sentinel is not None and ok_sentinel.document is not None

        with pytest.raises(ValidationError) as exc_bad_count:
            read_lumina_materials_from_3mf_bytes(
                _build_z64(comment_len=comment_len, eocd_sentinels=False, z64_disk_entries=0)
            )
        assert exc_bad_count.value.code == "zip_directory_mismatch"

    # 2. Non-sentinel EOCD disk_num=1 or cd_disk=1 vs ZIP64=0, and locator total_disks=0 or loc_disk=1 MUST be rejected.
    for kwargs in (
        {"eocd_disk": 1},
        {"eocd_cd_disk": 1},
        {"total_disks": 0},
        {"loc_disk": 1},
    ):
        with pytest.raises(ValidationError) as exc_disk:
            read_lumina_materials_from_3mf_bytes(_build_z64(**kwargs))
        assert exc_disk.value.code == "zip_directory_mismatch"


def test_r6_p2_central_directory_member_disk_start_must_be_zero() -> None:
    import struct

    valid_bytes = json.dumps(_valid_v2_doc_dict()).encode("utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr(LUMINA_MATERIALS_PART_PATH, valid_bytes)
    base_zip = bytearray(buf.getvalue())
    base_eocd_pos = base_zip.rfind(b"PK\x05\x06")
    assert base_eocd_pos > 0
    _d, _cd_d, _de, _te, cd_size, cd_offset, _cl = struct.unpack(
        "<HHHHIIH", base_zip[base_eocd_pos + 4 : base_eocd_pos + 22]
    )
    assert base_zip[cd_offset : cd_offset + 4] == b"PK\x01\x02"

    # Patch member central directory header offset +34 (disk number start) from 0 to 1.
    cd_disk1 = bytearray(base_zip)
    struct.pack_into("<H", cd_disk1, cd_offset + 34, 1)

    # 1. Ordinary ZIP with member disk_start=1 MUST be rejected with zip_directory_mismatch.
    with pytest.raises(ValidationError) as exc_std:
        read_lumina_materials_from_3mf_bytes(bytes(cd_disk1))
    assert exc_std.value.code == "zip_directory_mismatch"

    # 2. ZIP64 (no comment and 65,535-byte full comment, non-sentinel & sentinel EOCD) with member disk_start=1 MUST be rejected.
    prefix_disk1 = bytes(cd_disk1[:base_eocd_pos])
    z64_eocd_offset = base_eocd_pos

    def _wrap_zip64(
        prefix: bytes,
        *,
        actual_cd_size: int,
        actual_cd_offset: int,
        comment_len: int,
        eocd_sentinels: bool,
    ) -> bytes:
        z64_off = len(prefix)
        z64_eocd = struct.pack(
            "<4sQHHIIQQQQ",
            b"PK\x06\x06",
            44,
            45,
            45,
            0,
            0,
            1,
            1,
            actual_cd_size,
            actual_cd_offset,
        )
        z64_locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, z64_off, 1)
        if eocd_sentinels:
            eocd = struct.pack(
                "<4sHHHHIIH",
                b"PK\x05\x06",
                0xFFFF,
                0xFFFF,
                0xFFFF,
                0xFFFF,
                0xFFFFFFFF,
                0xFFFFFFFF,
                comment_len,
            )
        else:
            eocd = struct.pack(
                "<4sHHHHIIH",
                b"PK\x05\x06",
                0,
                0,
                1,
                1,
                actual_cd_size,
                actual_cd_offset,
                comment_len,
            )
        return prefix + z64_eocd + z64_locator + eocd + (b"C" * comment_len)

    for comment_len in (0, 65535):
        for sentinels in (False, True):
            z64_bad = _wrap_zip64(
                prefix_disk1,
                actual_cd_size=cd_size,
                actual_cd_offset=cd_offset,
                comment_len=comment_len,
                eocd_sentinels=sentinels,
            )
            with pytest.raises(ValidationError) as exc_z64:
                read_lumina_materials_from_3mf_bytes(z64_bad)
            assert exc_z64.value.code == "zip_directory_mismatch"

    # 3. ZIP64 sentinel member disk_start=0xFFFF with ZIP64 extra field (0x0001):
    #    disk_start=1 in extra field MUST be rejected; disk_start=0 in extra field MUST pass.
    orig_cd = bytes(base_zip[cd_offset:base_eocd_pos])
    name_len, extra_len, entry_comment_len = struct.unpack("<HHH", orig_cd[28:34])
    for z64_member_disk in (1, 0):
        z64_extra_block = struct.pack("<HHI", 0x0001, 4, z64_member_disk)
        patched_cd = bytearray(orig_cd)
        struct.pack_into("<H", patched_cd, 30, extra_len + len(z64_extra_block))
        struct.pack_into("<H", patched_cd, 34, 0xFFFF)
        insert_at = 46 + name_len + extra_len
        patched_cd[insert_at:insert_at] = z64_extra_block
        new_prefix = bytes(base_zip[:cd_offset]) + bytes(patched_cd)
        z64_archive = _wrap_zip64(
            new_prefix,
            actual_cd_size=len(patched_cd),
            actual_cd_offset=cd_offset,
            comment_len=65535,
            eocd_sentinels=True,
        )
        if z64_member_disk == 1:
            with pytest.raises(ValidationError) as exc_z64_extra:
                read_lumina_materials_from_3mf_bytes(z64_archive)
            assert exc_z64_extra.value.code == "zip_directory_mismatch"
        else:
            parsed_ok = read_lumina_materials_from_3mf_bytes(z64_archive)
            assert parsed_ok is not None and parsed_ok.document is not None


def test_r7_p2_concatenated_zip_preflight_and_zipfile_start_dir_must_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R7 P2: concatenated ZIP (ordinary & ZIP64 0x0001) and any preflight/ZipFile start_dir mismatch MUST fail."""
    import struct

    from core.lumina_3mf_metadata import codec

    def _make_single_member_zip(rev_id: str, *, disk_start: int = 0, use_z64_extra: bool = False) -> bytes:
        doc = _valid_v2_doc_dict()
        doc["slots"][0]["ref"]["revision_id"] = rev_id
        raw = json.dumps(doc).encode("utf-8")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr(LUMINA_MATERIALS_PART_PATH, raw)
        data = bytearray(buf.getvalue())
        eocd_pos = data.rfind(b"PK\x05\x06")
        assert eocd_pos > 0
        _d, _cd_d, _de, _te, cd_size, cd_offset, _cl = struct.unpack(
            "<HHHHIIH", data[eocd_pos + 4 : eocd_pos + 22]
        )
        if not use_z64_extra:
            struct.pack_into("<H", data, cd_offset + 34, disk_start)
            return bytes(data)

        orig_cd = bytes(data[cd_offset:eocd_pos])
        name_len, extra_len, _comment_len = struct.unpack("<HHH", orig_cd[28:34])
        z64_extra_block = struct.pack("<HHI", 0x0001, 4, disk_start)
        patched_cd = bytearray(orig_cd)
        struct.pack_into("<H", patched_cd, 30, extra_len + len(z64_extra_block))
        struct.pack_into("<H", patched_cd, 34, 0xFFFF)
        insert_at = 46 + name_len + extra_len
        patched_cd[insert_at:insert_at] = z64_extra_block
        new_cd_size = len(patched_cd)
        eocd = struct.pack(
            "<4sHHHHIIH",
            b"PK\x05\x06",
            0,
            0,
            1,
            1,
            new_cd_size,
            cd_offset,
            0,
        )
        return bytes(data[:cd_offset]) + bytes(patched_cd) + eocd

    # 1. Ordinary ZIP A (disk_start=0, rev_A) + ordinary ZIP B (disk_start=1, rev_B) -> MUST reject.
    zip_a = _make_single_member_zip("rev_AAAA", disk_start=0, use_z64_extra=False)
    zip_b_disk1 = _make_single_member_zip("rev_BBBB", disk_start=1, use_z64_extra=False)
    assert len(zip_a) == len(zip_b_disk1)
    with pytest.raises(ValidationError) as exc_b_only:
        read_lumina_materials_from_3mf_bytes(zip_b_disk1)
    assert exc_b_only.value.code == "zip_directory_mismatch"
    with pytest.raises(ValidationError) as exc_concat_std:
        read_lumina_materials_from_3mf_bytes(zip_a + zip_b_disk1)
    assert exc_concat_std.value.code == "zip_directory_mismatch"

    # Even if B also has disk_start=0, concatenated A + B has mismatched preflight vs ZipFile start_dir -> MUST reject.
    zip_b_disk0 = _make_single_member_zip("rev_BBBB", disk_start=0, use_z64_extra=False)
    with pytest.raises(ValidationError) as exc_concat_disk0:
        read_lumina_materials_from_3mf_bytes(zip_a + zip_b_disk0)
    assert exc_concat_disk0.value.code == "zip_directory_mismatch"

    # 2. ZIP64 0xFFFF + 0x0001 extra field concatenation: A (disk_start=0) + B (disk_start=1) -> MUST reject.
    zip_a_z64 = _make_single_member_zip("rev_AAAA", disk_start=0, use_z64_extra=True)
    zip_b_z64_disk1 = _make_single_member_zip("rev_BBBB", disk_start=1, use_z64_extra=True)
    assert len(zip_a_z64) == len(zip_b_z64_disk1)
    with pytest.raises(ValidationError) as exc_concat_z64:
        read_lumina_materials_from_3mf_bytes(zip_a_z64 + zip_b_z64_disk1)
    assert exc_concat_z64.value.code == "zip_directory_mismatch"

    # 3. Direct post-open ZipFile.start_dir == checked_cd_offset guard verification.
    orig_check = codec._check_zip_directory_bounds
    monkeypatch.setattr(codec, "_check_zip_directory_bounds", lambda stream, **kw: orig_check(stream, **kw) + 1)
    with pytest.raises(ValidationError) as exc_start_dir:
        read_lumina_materials_from_3mf_bytes(zip_a)
    assert exc_start_dir.value.code == "zip_directory_mismatch"
