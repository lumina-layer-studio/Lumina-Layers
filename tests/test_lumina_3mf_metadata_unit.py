"""Unit and end-to-end tests for Item #297 Phase 1A (lumina_3mf_metadata v2)."""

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

_VALID_SHA256 = "a" * 64
_VALID_CONTENT_HASH = f"sha256:{'b' * 64}"


def _valid_stage_a_dict(
    *,
    e_vec: list[float] | None = None,
    k_vec: list[float] | None = None,
    white_c0: list[float] | None = None,
    black_c0: list[float] | None = None,
) -> dict:
    return {
        "model": "stage_a_ek.v1",
        "space": "linear_srgb",
        "E": e_vec if e_vec is not None else [0.85, 0.2, 0.1],
        "k_per_mm": k_vec if k_vec is not None else [12.5, 45.0, 220.0],
        "white_c0": white_c0 if white_c0 is not None else [0.95, 0.94, 0.92],
        "black_c0": black_c0 if black_c0 is not None else [0.02, 0.02, 0.02],
    }


def _valid_v2_doc_dict(**overrides: object) -> dict:
    doc: dict = {
        "schema": LUMINA_MATERIALS_SCHEMA,
        "schema_version": LUMINA_MATERIALS_SCHEMA_VERSION,
        "mode": "planar_single_plate",
        "slot_count": 2,
        "slots": [
            {
                "slot_1based": 1,
                "role": "physical",
                "native": {
                    "filament_type": "PLA",
                    "filament_settings_id": "Bambu PLA Basic @BBL H2D",
                    "filament_colour": "#FFFFFF",
                },
                "ref": {
                    "material_id": "mat_white_001",
                    "revision_id": "rev_white_001",
                    "content_hash": _VALID_CONTENT_HASH,
                    "package_sha256": _VALID_SHA256,
                },
                "profile": _valid_stage_a_dict(e_vec=[1.25, 0.9, 0.8], k_vec=[220.0, 199.999997, 8.5]),
                "label": "Fluorescent White",
            }
        ],
    }
    doc.update(overrides)
    return doc


# ---------------------------------------------------------------------------
# 1. Layer 1 Purity & Schema Draft 7 + All 8 Audit Counterexamples
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 2. Minimal Numerical Counterexample (Zero Intermediate Clipping)
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 3. v1 Compatibility, Unknown Major Version, and Safe ZIP Reader
# ---------------------------------------------------------------------------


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
    assert parsed_v1.v1_payload == v1_payload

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


# ---------------------------------------------------------------------------
# 4. Real Material Archive Load Identity Rules (No Fabricated IDs or black_c0)
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 5. End-to-End Single-Plate Planar 3MF Export & Independent Readback
# ---------------------------------------------------------------------------


def _make_simple_scene(slot_names: list[str]) -> trimesh.Scene:
    scene = trimesh.Scene()
    for idx, name in enumerate(slot_names):
        box = trimesh.creation.box(extents=[10.0, 10.0, 0.4])
        box.apply_translation([idx * 12.0 + 20.0, 20.0, 0.2])
        scene.add_geometry(box, node_name=name, geom_name=name)
    return scene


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
