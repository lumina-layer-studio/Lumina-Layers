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


# ---------------------------------------------------------------------------
# 6. R2 Regressions: P0 Privacy & Label Sanitization
# ---------------------------------------------------------------------------


def _write_test_material_archive(
    root: Path,
    rel_dir: str,
    *,
    material_name: str | None = "Test Red",
    e_vec: list[object] | None = None,
    k_vec: list[object] | None = None,
    white_c0: list[object] | None = None,
    black_c0: list[object] | None = None,
    extra_channels: list[dict] | None = None,
    extra_archive_fields: dict | None = None,
) -> Path:
    mat_dir = root / rel_dir
    mat_dir.mkdir(parents=True, exist_ok=True)
    archive: dict = {
        "schema_version": 1,
        "stage_a_params_file": "stage_A_parameters.json",
    }
    if material_name is not None:
        archive["material_name"] = material_name
    if extra_archive_fields:
        archive.update(extra_archive_fields)
    (mat_dir / "material.json").write_text(json.dumps(archive), encoding="utf-8")

    channels: list[dict] = [
        {
            "E": e_vec if e_vec is not None else [0.8, 0.15, 0.1],
            "k": k_vec if k_vec is not None else [12.0, 40.0, 50.0],
        }
    ]
    if extra_channels:
        channels.extend(extra_channels)
    substrates: list[dict] = [
        {"substrate_id": "white", "C0": white_c0 if white_c0 is not None else [0.95, 0.95, 0.95]},
    ]
    if black_c0 is not None:
        substrates.append({"substrate_id": "black", "C0": black_c0})
    stage_a = {"parameters": {"channels": channels, "substrates": substrates}}
    (mat_dir / "stage_A_parameters.json").write_text(json.dumps(stage_a), encoding="utf-8")
    return mat_dir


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


# ---------------------------------------------------------------------------
# 7. R2 Regressions: P1-1 Preview Revision Lock -> In-place Swap -> Generate Blocked
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 8. R2 Regressions: P1-2 Full History, Cross-Name Revision Conflict, Verified package_sha256
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 9. R2 Regressions: P1-3 HDR Entry (>1.0) & Multi-Channel Disable
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 10. R2 Regressions: P1-4 Scope Gating & Opt-Out Skips Conflict Registration
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 11. R2 Regressions: P1-5 Strict Write Types, 256 KiB Cap, Non-Conflict Degradation
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 12. R2 Regressions: P1-6 Untrusted Input Bounds, Strict v1, Full Profile & expm1
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 13. R3 Regressions: 1 P0 + 6 P1 + 2 Defensive Boundaries
# ---------------------------------------------------------------------------


def _export_and_repack_bundle_with_overrides(
    src_root: Path,
    dir_name: str,
    out_zip: Path,
    package_overrides: dict,
) -> Path:
    """Export a real Studio material archive ZIP and patch lumina_material_bundle.json package fields."""
    from core.single_stage.material_library import export_saved_stage_a_material_archives

    exported = export_saved_stage_a_material_archives(
        directory_names=[dir_name],
        materials_dir=str(src_root),
    )
    raw_zip = Path(exported.archive_path)
    try:
        with zipfile.ZipFile(raw_zip, "r") as zin, zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename.endswith("lumina_material_bundle.json"):
                    manifest = json.loads(data.decode("utf-8"))
                    for pkg in manifest.get("packages", []):
                        pkg.update(package_overrides)
                    data = json.dumps(manifest).encode("utf-8")
                zout.writestr(item, data)
    finally:
        raw_zip.unlink(missing_ok=True)
    return out_zip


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
