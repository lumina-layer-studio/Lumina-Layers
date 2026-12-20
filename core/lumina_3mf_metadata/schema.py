"""JSON Schema Draft 7 definition and strict cross-field validators for v2 metadata."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections.abc import Mapping
from typing import Any

from .types import (
    LINEAR_SRGB_SPACE,
    LUMINA_MATERIALS_MAX_BYTES,
    LUMINA_MATERIALS_SCHEMA,
    LUMINA_MATERIALS_SCHEMA_VERSION,
    MAX_ID_LENGTH,
    MAX_JSON_NESTING_DEPTH,
    MAX_LABEL_LENGTH,
    MAX_SLOTS,
    LuminaMaterialsDocument,
    MaterialRef,
    NativeSlotFields,
    SlotMetadata,
    STAGE_A_MODEL_ID,
    StageAOpticalProfile,
    ValidationError,
    freeze_json_value,
)

_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_CONTENT_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_HEX_COLOUR_UPPER_RE = re.compile(r"^#[0-9A-F]{6}([0-9A-F]{2})?$")
_HEX_COLOUR_ANY_CASE_RE = re.compile(r"^#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?$")
_UNSAFE_LABEL_URL_SCHEME_RE = re.compile(r"(?i)(?:[a-z][a-z0-9+.-]*://|\bfile:|\bmailto:|\bdata:)")
_UNSAFE_LABEL_QUERY_RE = re.compile(r"\?[^\s]+")

_NATIVE_ALLOWED_KEYS: frozenset[str] = frozenset(
    {"filament_type", "filament_settings_id", "filament_ids", "filament_colour"}
)
_REF_ALLOWED_KEYS: frozenset[str] = frozenset(
    {"material_id", "revision_id", "content_hash", "package_sha256"}
)
_STAGE_A_ALLOWED_KEYS: frozenset[str] = frozenset(
    {"model", "space", "E", "k_per_mm", "white_c0", "black_c0"}
)

# Normative JSON Schema Draft 7 for Metadata/lumina_materials.json v2.
LUMINA_MATERIALS_V2_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": ["schema", "schema_version", "mode", "slot_count", "slots"],
    "properties": {
        "schema": {"const": LUMINA_MATERIALS_SCHEMA},
        "schema_version": {"const": LUMINA_MATERIALS_SCHEMA_VERSION},
        "mode": {"$ref": "#/definitions/id"},
        "slot_count": {"type": "integer", "minimum": 1, "maximum": MAX_SLOTS},
        "slots": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_SLOTS,
            "items": {"$ref": "#/definitions/slot"},
        },
    },
    "definitions": {
        "id": {"type": "string", "minLength": 1, "maxLength": MAX_ID_LENGTH},
        "digest": {"type": "string", "pattern": "^[0-9a-f]{64}$", "maxLength": 64},
        "rgb": {
            "type": "array",
            "minItems": 3,
            "maxItems": 3,
            "items": {"type": "number", "minimum": 0},
        },
        "ref": {
            "type": "object",
            "required": ["material_id", "revision_id"],
            "properties": {
                "material_id": {"$ref": "#/definitions/id"},
                "revision_id": {"$ref": "#/definitions/id"},
                "content_hash": {
                    "type": "string",
                    "pattern": "^sha256:[0-9a-f]{64}$",
                    "maxLength": 71,
                },
                "package_sha256": {"$ref": "#/definitions/digest"},
            },
            "anyOf": [{"required": ["content_hash"]}, {"required": ["package_sha256"]}],
        },
        "profile": {
            "type": "object",
            "required": ["model"],
            "properties": {"model": {"$ref": "#/definitions/id"}},
            "if": {"properties": {"model": {"const": STAGE_A_MODEL_ID}}},
            "then": {
                "required": ["space", "E", "k_per_mm", "white_c0", "black_c0"],
                "properties": {
                    "space": {"const": LINEAR_SRGB_SPACE},
                    "E": {"$ref": "#/definitions/rgb"},
                    "k_per_mm": {
                        "allOf": [
                            {"$ref": "#/definitions/rgb"},
                            {"items": {"type": "number", "exclusiveMinimum": 0}},
                        ]
                    },
                    "white_c0": {"$ref": "#/definitions/rgb"},
                    "black_c0": {"$ref": "#/definitions/rgb"},
                },
            },
        },
        "slot": {
            "type": "object",
            "required": ["slot_1based", "role", "native"],
            "properties": {
                "slot_1based": {"type": "integer", "minimum": 1, "maximum": MAX_SLOTS},
                "role": {"$ref": "#/definitions/id"},
                "native": {
                    "type": "object",
                    "minProperties": 1,
                    "additionalProperties": False,
                    "properties": {
                        "filament_type": {"$ref": "#/definitions/id"},
                        "filament_settings_id": {"$ref": "#/definitions/id"},
                        "filament_ids": {"$ref": "#/definitions/id"},
                        "filament_colour": {
                            "type": "string",
                            "pattern": "^#[0-9A-F]{6}([0-9A-F]{2})?$",
                            "maxLength": 9,
                        },
                    },
                },
                "ref": {"$ref": "#/definitions/ref"},
                "profile": {"$ref": "#/definitions/profile"},
                "label": {"type": "string", "maxLength": MAX_LABEL_LENGTH},
            },
            "if": {"properties": {"role": {"const": "physical"}}},
            "then": {"anyOf": [{"required": ["ref"]}, {"required": ["profile"]}]},
        },
    },
}


def normalize_nfc(value: str) -> str:
    """Return the Unicode NFC form of a string."""
    return unicodedata.normalize("NFC", value)


def normalize_hex_colour(value: str) -> str | None:
    """Normalize a valid #RRGGBB or #RRGGBBAA colour string to uppercase, or return None."""
    cleaned = value.strip()
    if not _HEX_COLOUR_ANY_CASE_RE.fullmatch(cleaned):
        return None
    return cleaned.upper()


def _is_utf8_encodable(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _has_surrogate_or_control(value: str) -> bool:
    for ch in value:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            return True
        if code <= 0x1F or 0x7F <= code <= 0x9F:
            return True
        if unicodedata.category(ch) == "Cc":
            return True
    return False


def is_safe_label(value: str) -> bool:
    """Return True when ``value`` is safe human-readable display text (no paths, URLs, query strings, or control/surrogate chars)."""
    if not isinstance(value, str):
        return False
    if not _is_utf8_encodable(value):
        return False
    if "/" in value or "\\" in value or ".." in value:
        return False
    if _UNSAFE_LABEL_URL_SCHEME_RE.search(value):
        return False
    if _UNSAFE_LABEL_QUERY_RE.search(value):
        return False
    if _has_surrogate_or_control(value):
        return False
    return True


def is_safe_ref_id(value: str) -> bool:
    """Return True when ``value`` is a safe material_id or revision_id (no paths, URLs, query fragments, whitespace, control chars, or surrogates)."""
    if not isinstance(value, str):
        return False
    if not (1 <= len(value) <= MAX_ID_LENGTH):
        return False
    if not _is_utf8_encodable(value):
        return False
    if value != value.strip() or any(ch.isspace() for ch in value):
        return False
    if "/" in value or "\\" in value or ".." in value or "?" in value:
        return False
    if _UNSAFE_LABEL_URL_SCHEME_RE.search(value):
        return False
    if _has_surrogate_or_control(value):
        return False
    return True


def sanitize_safe_label(value: Any) -> str | None:
    """Return NFC-normalized safe display text within MAX_LABEL_LENGTH, or None if unsafe/empty."""
    if not isinstance(value, str) or not _is_utf8_encodable(value):
        return None
    normalized = normalize_nfc(value).strip()
    if not normalized or not is_safe_label(normalized):
        return None
    return normalized[:MAX_LABEL_LENGTH]


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_strict_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _parse_strict_float(token: str) -> float:
    try:
        val = float(token)
    except (ValueError, OverflowError) as exc:
        raise ValidationError(
            f"JSON float out of range: {token[:32]!r}",
            code="nonfinite_json_number",
        ) from exc
    if not math.isfinite(val):
        raise ValidationError(
            f"Non-finite JSON number is forbidden: {token[:32]!r}",
            code="nonfinite_json_number",
        )
    return val


def _parse_strict_int(token: str) -> int:
    try:
        val = int(token)
        as_float = float(val)
    except (ValueError, OverflowError) as exc:
        raise ValidationError(
            f"JSON integer out of IEEE 754 float64 range: {token[:32]!r}",
            code="integer_overflow",
        ) from exc
    if not math.isfinite(as_float):
        raise ValidationError(
            f"JSON integer out of IEEE 754 float64 range: {token[:32]!r}",
            code="integer_overflow",
        )
    return val


def _check_json_nesting_depth(text: str, *, max_depth: int = MAX_JSON_NESTING_DEPTH) -> None:
    """Reject JSON text whose container nesting depth exceeds ``max_depth`` in O(N) time."""
    depth = 0
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in ("{", "["):
            depth += 1
            if depth > max_depth:
                raise ValidationError(
                    f"JSON nesting depth exceeds maximum allowed ({max_depth})",
                    code="json_nesting_too_deep",
                )
        elif ch in ("}", "]"):
            depth -= 1


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValidationError(
                f"Duplicate JSON object key: {key!r}",
                code="duplicate_json_key",
                path=key,
            )
        obj[key] = value
    return obj


def _reject_nonfinite_constant(token: str) -> Any:
    raise ValidationError(
        f"Non-finite JSON numeric constant is forbidden: {token!r}",
        code="nonfinite_json_constant",
    )


def parse_strict_json_bytes(
    raw: bytes,
    *,
    max_bytes: int = LUMINA_MATERIALS_MAX_BYTES,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
) -> Any:
    """Decode UTF-8 JSON bytes while rejecting oversized input, deep nesting, duplicate keys, and non-finite/huge numbers."""
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or not (1 <= max_bytes <= LUMINA_MATERIALS_MAX_BYTES):
        raise ValidationError(
            f"max_bytes must be an integer in [1, {LUMINA_MATERIALS_MAX_BYTES}]",
            code="invalid_max_bytes",
        )
    if not isinstance(max_depth, int) or isinstance(max_depth, bool) or not (1 <= max_depth <= MAX_JSON_NESTING_DEPTH):
        raise ValidationError(
            f"max_depth must be an integer in [1, {MAX_JSON_NESTING_DEPTH}]",
            code="invalid_max_depth",
        )
    if not isinstance(raw, (bytes, bytearray)):
        raise ValidationError("Metadata payload must be bytes", code="invalid_bytes")
    if len(raw) > max_bytes:
        raise ValidationError(
            f"Metadata payload exceeds {max_bytes} bytes ({len(raw)} bytes)",
            code="payload_too_large",
        )
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationError(f"Metadata payload is not valid UTF-8: {exc}", code="invalid_utf8") from exc
    _check_json_nesting_depth(text, max_depth=max_depth)
    try:
        return json.loads(
            text,
            object_pairs_hook=_reject_duplicate_json_keys,
            parse_constant=_reject_nonfinite_constant,
            parse_float=_parse_strict_float,
            parse_int=_parse_strict_int,
        )
    except ValidationError:
        raise
    except RecursionError as exc:
        raise ValidationError(
            f"JSON nesting depth exceeds maximum allowed ({max_depth})",
            code="json_nesting_too_deep",
        ) from exc
    except (json.JSONDecodeError, OverflowError, ValueError) as exc:
        raise ValidationError(f"Invalid JSON syntax: {exc}", code="invalid_json") from exc


def _validate_id(value: Any, *, field_path: str, nfc: bool = False) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field_path} must be a non-empty string", code="invalid_id", path=field_path)
    if not _is_utf8_encodable(value):
        raise ValidationError(
            f"{field_path} contains non-UTF-8-encodable surrogate characters",
            code="invalid_utf8_text",
            path=field_path,
        )
    normalized = normalize_nfc(value) if nfc else value
    if not (1 <= len(normalized) <= MAX_ID_LENGTH):
        raise ValidationError(
            f"{field_path} length must be in [1, {MAX_ID_LENGTH}]",
            code="invalid_id_length",
            path=field_path,
        )
    return normalized


def _validate_ref_id(value: Any, *, field_path: str) -> str:
    validated = _validate_id(value, field_path=field_path)
    if not is_safe_ref_id(validated):
        raise ValidationError(
            f"{field_path} contains forbidden path, URL, query, or control content",
            code="unsafe_ref_id",
            path=field_path,
        )
    return validated


def _validate_rgb_triple(
    value: Any,
    *,
    field_path: str,
    strictly_positive: bool = False,
) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValidationError(
            f"{field_path} must be a 3-element numeric array",
            code="invalid_rgb_length",
            path=field_path,
        )
    out: list[float] = []
    for idx, item in enumerate(value):
        if not _is_strict_finite_number(item):
            raise ValidationError(
                f"{field_path}[{idx}] must be a finite JSON number (booleans and strings rejected)",
                code="invalid_number",
                path=f"{field_path}[{idx}]",
            )
        num = float(item)
        if strictly_positive:
            if not (num > 0.0):
                raise ValidationError(
                    f"{field_path}[{idx}] must be strictly > 0",
                    code="non_positive_number",
                    path=f"{field_path}[{idx}]",
                )
        else:
            if not (num >= 0.0):
                raise ValidationError(
                    f"{field_path}[{idx}] must be >= 0",
                    code="negative_number",
                    path=f"{field_path}[{idx}]",
                )
        out.append(num)
    return (out[0], out[1], out[2])


def _validate_native(raw: Any, *, field_path: str) -> NativeSlotFields:
    if not isinstance(raw, dict):
        raise ValidationError(f"{field_path} must be an object", code="invalid_native", path=field_path)
    extra_keys = set(raw.keys()) - _NATIVE_ALLOWED_KEYS
    if extra_keys:
        raise ValidationError(
            f"{field_path} contains forbidden additional properties: {sorted(extra_keys)}",
            code="native_additional_properties",
            path=field_path,
        )
    if not raw:
        raise ValidationError(
            f"{field_path} must contain at least one native field",
            code="empty_native",
            path=field_path,
        )

    filament_type = (
        _validate_id(raw["filament_type"], field_path=f"{field_path}.filament_type", nfc=True)
        if "filament_type" in raw
        else None
    )
    filament_settings_id = (
        _validate_id(raw["filament_settings_id"], field_path=f"{field_path}.filament_settings_id", nfc=True)
        if "filament_settings_id" in raw
        else None
    )
    filament_ids = (
        _validate_id(raw["filament_ids"], field_path=f"{field_path}.filament_ids", nfc=True)
        if "filament_ids" in raw
        else None
    )
    filament_colour: str | None = None
    if "filament_colour" in raw:
        raw_colour = raw["filament_colour"]
        if not isinstance(raw_colour, str) or not _HEX_COLOUR_UPPER_RE.fullmatch(raw_colour):
            raise ValidationError(
                f"{field_path}.filament_colour must match uppercase #RRGGBB or #RRGGBBAA",
                code="invalid_colour",
                path=f"{field_path}.filament_colour",
            )
        filament_colour = raw_colour

    native = NativeSlotFields(
        filament_type=filament_type,
        filament_settings_id=filament_settings_id,
        filament_ids=filament_ids,
        filament_colour=filament_colour,
    )
    if native.is_empty():
        raise ValidationError(
            f"{field_path} must contain at least one non-empty native field",
            code="empty_native",
            path=field_path,
        )
    return native


def _validate_ref(raw: Any, *, field_path: str) -> MaterialRef:
    if not isinstance(raw, dict):
        raise ValidationError(f"{field_path} must be an object", code="invalid_ref", path=field_path)
    if "material_id" not in raw or "revision_id" not in raw:
        raise ValidationError(
            f"{field_path} requires both material_id and revision_id",
            code="missing_ref_identity",
            path=field_path,
        )
    material_id = _validate_ref_id(raw["material_id"], field_path=f"{field_path}.material_id")
    revision_id = _validate_ref_id(raw["revision_id"], field_path=f"{field_path}.revision_id")

    content_hash: str | None = None
    if "content_hash" in raw:
        raw_ch = raw["content_hash"]
        if not isinstance(raw_ch, str) or not _CONTENT_HASH_RE.fullmatch(raw_ch):
            raise ValidationError(
                f"{field_path}.content_hash must match ^sha256:[0-9a-f]{{64}}$",
                code="invalid_content_hash",
                path=f"{field_path}.content_hash",
            )
        content_hash = raw_ch

    package_sha256: str | None = None
    if "package_sha256" in raw:
        raw_pkg = raw["package_sha256"]
        if not isinstance(raw_pkg, str) or not _DIGEST_RE.fullmatch(raw_pkg):
            raise ValidationError(
                f"{field_path}.package_sha256 must match ^[0-9a-f]{{64}}$",
                code="invalid_package_sha256",
                path=f"{field_path}.package_sha256",
            )
        package_sha256 = raw_pkg

    if content_hash is None and package_sha256 is None:
        raise ValidationError(
            f"{field_path} must include content_hash or package_sha256",
            code="missing_ref_digest",
            path=field_path,
        )

    return MaterialRef(
        material_id=material_id,
        revision_id=revision_id,
        content_hash=content_hash,
        package_sha256=package_sha256,
    )


def _validate_profile(raw: Any, *, field_path: str) -> StageAOpticalProfile | Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValidationError(f"{field_path} must be an object", code="invalid_profile", path=field_path)
    if "model" not in raw:
        raise ValidationError(f"{field_path}.model is required", code="missing_profile_model", path=f"{field_path}.model")
    model = _validate_id(raw["model"], field_path=f"{field_path}.model")
    if model != STAGE_A_MODEL_ID:
        # Unknown model profiles are preserved as deeply immutable opaque metadata without solving.
        return freeze_json_value(raw)

    for required_key in ("space", "E", "k_per_mm", "white_c0", "black_c0"):
        if required_key not in raw:
            raise ValidationError(
                f"{field_path}.{required_key} is required for {STAGE_A_MODEL_ID}",
                code=f"missing_profile_{required_key}",
                path=f"{field_path}.{required_key}",
            )
    if raw["space"] != LINEAR_SRGB_SPACE:
        raise ValidationError(
            f"{field_path}.space must be {LINEAR_SRGB_SPACE!r}",
            code="invalid_profile_space",
            path=f"{field_path}.space",
        )

    e_vec = _validate_rgb_triple(raw["E"], field_path=f"{field_path}.E", strictly_positive=False)
    k_vec = _validate_rgb_triple(raw["k_per_mm"], field_path=f"{field_path}.k_per_mm", strictly_positive=True)
    white_c0 = _validate_rgb_triple(raw["white_c0"], field_path=f"{field_path}.white_c0", strictly_positive=False)
    black_c0 = _validate_rgb_triple(raw["black_c0"], field_path=f"{field_path}.black_c0", strictly_positive=False)

    return StageAOpticalProfile(
        E=e_vec,
        k_per_mm=k_vec,
        white_c0=white_c0,
        black_c0=black_c0,
        model=STAGE_A_MODEL_ID,
        space=LINEAR_SRGB_SPACE,
    )


def validate_v2_document_dict(data: Any) -> LuminaMaterialsDocument:
    """Validate a decoded JSON object against the v2 schema and cross-field rules."""
    if not isinstance(data, dict):
        raise ValidationError("Document root must be a JSON object", code="invalid_root")

    for required_key in ("schema", "schema_version", "mode", "slot_count", "slots"):
        if required_key not in data:
            raise ValidationError(
                f"Missing required field: {required_key}",
                code="missing_required_field",
                path=required_key,
            )

    if data["schema"] != LUMINA_MATERIALS_SCHEMA:
        raise ValidationError(
            f"schema must be {LUMINA_MATERIALS_SCHEMA!r}",
            code="invalid_schema",
            path="schema",
        )
    schema_version = data["schema_version"]
    if not _is_strict_int(schema_version) or schema_version != LUMINA_MATERIALS_SCHEMA_VERSION:
        raise ValidationError(
            f"schema_version must be {LUMINA_MATERIALS_SCHEMA_VERSION}",
            code="invalid_schema_version",
            path="schema_version",
        )

    mode = _validate_id(data["mode"], field_path="mode")

    slot_count = data["slot_count"]
    if not _is_strict_int(slot_count) or not (1 <= slot_count <= MAX_SLOTS):
        raise ValidationError(
            f"slot_count must be an integer in [1, {MAX_SLOTS}]",
            code="invalid_slot_count",
            path="slot_count",
        )

    raw_slots = data["slots"]
    if not isinstance(raw_slots, list) or not (1 <= len(raw_slots) <= MAX_SLOTS):
        raise ValidationError(
            f"slots must be a non-empty array with at most {MAX_SLOTS} items",
            code="invalid_slots_array",
            path="slots",
        )

    validated_slots: list[SlotMetadata] = []
    prev_slot_1based = 0
    for idx, raw_slot in enumerate(raw_slots):
        slot_path = f"slots[{idx}]"
        if not isinstance(raw_slot, dict):
            raise ValidationError(f"{slot_path} must be an object", code="invalid_slot", path=slot_path)
        for required_key in ("slot_1based", "role", "native"):
            if required_key not in raw_slot:
                raise ValidationError(
                    f"{slot_path}.{required_key} is required",
                    code="missing_slot_field",
                    path=f"{slot_path}.{required_key}",
                )

        slot_1based = raw_slot["slot_1based"]
        if not _is_strict_int(slot_1based) or not (1 <= slot_1based <= MAX_SLOTS):
            raise ValidationError(
                f"{slot_path}.slot_1based must be an integer in [1, {MAX_SLOTS}]",
                code="invalid_slot_index",
                path=f"{slot_path}.slot_1based",
            )
        if slot_1based > slot_count:
            raise ValidationError(
                f"{slot_path}.slot_1based ({slot_1based}) exceeds slot_count ({slot_count})",
                code="slot_out_of_bounds",
                path=f"{slot_path}.slot_1based",
            )
        if slot_1based <= prev_slot_1based:
            raise ValidationError(
                f"{slot_path}.slot_1based ({slot_1based}) must be strictly ascending and unique",
                code="slot_order_or_duplicate",
                path=f"{slot_path}.slot_1based",
            )
        prev_slot_1based = slot_1based

        role = _validate_id(raw_slot["role"], field_path=f"{slot_path}.role")
        native = _validate_native(raw_slot["native"], field_path=f"{slot_path}.native")
        ref = _validate_ref(raw_slot["ref"], field_path=f"{slot_path}.ref") if "ref" in raw_slot else None
        profile = (
            _validate_profile(raw_slot["profile"], field_path=f"{slot_path}.profile")
            if "profile" in raw_slot
            else None
        )

        if role == "physical" and ref is None and profile is None:
            raise ValidationError(
                f"{slot_path} with role='physical' must provide ref or profile",
                code="physical_slot_missing_identity_or_profile",
                path=slot_path,
            )

        label: str | None = None
        if "label" in raw_slot:
            raw_label = raw_slot["label"]
            if not isinstance(raw_label, str):
                raise ValidationError(
                    f"{slot_path}.label must be a string with length <= {MAX_LABEL_LENGTH}",
                    code="invalid_label",
                    path=f"{slot_path}.label",
                )
            if not _is_utf8_encodable(raw_label):
                raise ValidationError(
                    f"{slot_path}.label contains non-UTF-8-encodable surrogate characters",
                    code="invalid_utf8_text",
                    path=f"{slot_path}.label",
                )
            normalized_label = normalize_nfc(raw_label)
            if len(normalized_label) > MAX_LABEL_LENGTH:
                raise ValidationError(
                    f"{slot_path}.label must be a string with length <= {MAX_LABEL_LENGTH}",
                    code="invalid_label",
                    path=f"{slot_path}.label",
                )
            if not is_safe_label(normalized_label):
                raise ValidationError(
                    f"{slot_path}.label contains forbidden path, URL, query, or control content",
                    code="unsafe_label",
                    path=f"{slot_path}.label",
                )
            label = normalized_label

        validated_slots.append(
            SlotMetadata(
                slot_1based=slot_1based,
                role=role,
                native=native,
                ref=ref,
                profile=profile,
                label=label,
            )
        )

    return LuminaMaterialsDocument(
        mode=mode,
        slot_count=slot_count,
        slots=tuple(validated_slots),
        schema=LUMINA_MATERIALS_SCHEMA,
        schema_version=LUMINA_MATERIALS_SCHEMA_VERSION,
    )


def serialize_v2_document_dict(doc: LuminaMaterialsDocument) -> dict[str, Any]:
    """Serialize a v2 document using a strict privacy-preserving field whitelist.

    Validates raw numeric types (rejecting booleans and strings before float
    coercion) and enforces safe display-text rules on ``label``.
    """
    serialized_slots: list[dict[str, Any]] = []
    for idx, slot in enumerate(doc.slots):
        slot_path = f"slots[{idx}]"
        native_dict = slot.native.to_dict()
        for native_text_key in ("filament_type", "filament_settings_id", "filament_ids"):
            if native_text_key in native_dict and isinstance(native_dict[native_text_key], str):
                native_dict[native_text_key] = normalize_nfc(native_dict[native_text_key])
        slot_obj: dict[str, Any] = {
            "slot_1based": slot.slot_1based,
            "role": slot.role,
            "native": native_dict,
        }
        if slot.ref is not None:
            ref_obj: dict[str, Any] = {
                "material_id": slot.ref.material_id,
                "revision_id": slot.ref.revision_id,
            }
            if slot.ref.content_hash is not None:
                ref_obj["content_hash"] = slot.ref.content_hash
            if slot.ref.package_sha256 is not None:
                ref_obj["package_sha256"] = slot.ref.package_sha256
            slot_obj["ref"] = {k: v for k, v in ref_obj.items() if k in _REF_ALLOWED_KEYS}
        if slot.profile is not None:
            if isinstance(slot.profile, StageAOpticalProfile):
                e_vec = _validate_rgb_triple(
                    slot.profile.E,
                    field_path=f"{slot_path}.profile.E",
                    strictly_positive=False,
                )
                k_vec = _validate_rgb_triple(
                    slot.profile.k_per_mm,
                    field_path=f"{slot_path}.profile.k_per_mm",
                    strictly_positive=True,
                )
                white_c0 = _validate_rgb_triple(
                    slot.profile.white_c0,
                    field_path=f"{slot_path}.profile.white_c0",
                    strictly_positive=False,
                )
                black_c0 = _validate_rgb_triple(
                    slot.profile.black_c0,
                    field_path=f"{slot_path}.profile.black_c0",
                    strictly_positive=False,
                )
                prof_obj: dict[str, Any] = {
                    "model": slot.profile.model,
                    "space": slot.profile.space,
                    "E": list(e_vec),
                    "k_per_mm": list(k_vec),
                    "white_c0": list(white_c0),
                    "black_c0": list(black_c0),
                }
                slot_obj["profile"] = {k: v for k, v in prof_obj.items() if k in _STAGE_A_ALLOWED_KEYS}
            elif isinstance(slot.profile, Mapping):
                # Only allow explicit model key for non-stage_a opaque profiles when writing.
                model_val = slot.profile.get("model")
                slot_obj["profile"] = {"model": model_val}
            else:
                raise ValidationError("Unsupported profile object type", code="invalid_profile")
        if slot.label is not None:
            if not isinstance(slot.label, str):
                raise ValidationError(
                    f"{slot_path}.label must be a string",
                    code="invalid_label",
                    path=f"{slot_path}.label",
                )
            if not _is_utf8_encodable(slot.label):
                raise ValidationError(
                    f"{slot_path}.label contains non-UTF-8-encodable surrogate characters",
                    code="invalid_utf8_text",
                    path=f"{slot_path}.label",
                )
            normalized_label = normalize_nfc(slot.label)
            if len(normalized_label) > MAX_LABEL_LENGTH:
                raise ValidationError(
                    f"{slot_path}.label length exceeds {MAX_LABEL_LENGTH}",
                    code="invalid_label",
                    path=f"{slot_path}.label",
                )
            if not is_safe_label(normalized_label):
                raise ValidationError(
                    f"{slot_path}.label contains forbidden path, URL, query, or control content",
                    code="unsafe_label",
                    path=f"{slot_path}.label",
                )
            slot_obj["label"] = normalized_label
        serialized_slots.append(slot_obj)

    return {
        "schema": doc.schema,
        "schema_version": doc.schema_version,
        "mode": doc.mode,
        "slot_count": doc.slot_count,
        "slots": serialized_slots,
    }
