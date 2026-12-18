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
                    "package_sha256": "1" * 64,
                    "display": {"material_name": "Red H1"},
                },
                dir_h1,
            )
        ],
        source="catalog",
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
                    "package_sha256": "2" * 64,
                    "display": {"material_name": "Red H2"},
                },
                dir_h2,
            )
        ],
        source="catalog",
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
