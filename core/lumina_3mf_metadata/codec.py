"""Single-source v2 builder, v1/v2/unknown decoder, and safe in-memory 3MF ZIP reader."""

from __future__ import annotations

import io
import json
import posixpath
import zipfile
from dataclasses import replace
from typing import Any, BinaryIO, Sequence

from .schema import (
    parse_strict_json_bytes,
    serialize_v2_document_dict,
    validate_v2_document_dict,
)
from .types import (
    LUMINA_MATERIALS_MAX_BYTES,
    LUMINA_MATERIALS_PART_PATH,
    LUMINA_MATERIALS_SCHEMA,
    LUMINA_MATERIALS_SCHEMA_VERSION,
    BuildResult,
    LuminaMaterialsDocument,
    ParsedMaterialsResult,
    SlotMetadata,
    ValidationError,
)

_V1_MARKER_KEYS: frozenset[str] = frozenset(
    {"physical_spools", "slots", "source_to_output_slot_map"}
)


def _encode_validated_document(doc: LuminaMaterialsDocument) -> tuple[LuminaMaterialsDocument, bytes]:
    payload = serialize_v2_document_dict(doc)
    validated = validate_v2_document_dict(payload)
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return validated, encoded


def build_lumina_materials_v2_bytes(
    *,
    mode: str,
    slot_count: int,
    slots: Sequence[SlotMetadata],
    max_bytes: int = LUMINA_MATERIALS_MAX_BYTES,
) -> BuildResult:
    """Build validated compact UTF-8 v2 JSON bytes with deterministic size degradation.

    Degradation order when serialized payload exceeds ``max_bytes``:
    1. Strip optional ``label`` fields.
    2. Strip embedded ``profile`` only on slots that carry an external ``ref``
       (private profile-only snapshots without ``ref`` are never silently dropped).
    3. If still over budget, omit the entire part and return ``omitted_reason="exceeds_max_bytes"``.
    """
    if max_bytes <= 0:
        raise ValidationError("max_bytes must be positive", code="invalid_max_bytes")
    if not slots:
        return BuildResult(
            payload_bytes=None,
            document=None,
            omitted_reason="no_writable_slots",
        )

    base_doc = LuminaMaterialsDocument(
        mode=mode,
        slot_count=slot_count,
        slots=tuple(slots),
        schema=LUMINA_MATERIALS_SCHEMA,
        schema_version=LUMINA_MATERIALS_SCHEMA_VERSION,
    )
    validated_doc, raw_bytes = _encode_validated_document(base_doc)
    if len(raw_bytes) <= max_bytes:
        return BuildResult(payload_bytes=raw_bytes, document=validated_doc)

    degraded_steps: list[str] = []
    current_doc = validated_doc

    # Step 1: Drop optional labels.
    if any(slot.label is not None for slot in current_doc.slots):
        stripped_labels = tuple(replace(slot, label=None) for slot in current_doc.slots)
        current_doc, raw_bytes = _encode_validated_document(
            replace(current_doc, slots=stripped_labels)
        )
        degraded_steps.append("stripped_labels")
        if len(raw_bytes) <= max_bytes:
            return BuildResult(
                payload_bytes=raw_bytes,
                document=current_doc,
                degraded_steps=tuple(degraded_steps),
            )

    # Step 2: Drop embedded profiles only when an external ref exists.
    if any(slot.ref is not None and slot.profile is not None for slot in current_doc.slots):
        stripped_profiles = tuple(
            replace(slot, profile=None) if (slot.ref is not None and slot.profile is not None) else slot
            for slot in current_doc.slots
        )
        current_doc, raw_bytes = _encode_validated_document(
            replace(current_doc, slots=stripped_profiles)
        )
        degraded_steps.append("stripped_referenced_profiles")
        if len(raw_bytes) <= max_bytes:
            return BuildResult(
                payload_bytes=raw_bytes,
                document=current_doc,
                degraded_steps=tuple(degraded_steps),
            )

    return BuildResult(
        payload_bytes=None,
        document=None,
        omitted_reason="exceeds_max_bytes",
        degraded_steps=tuple(degraded_steps),
    )


def parse_lumina_materials_bytes(
    raw: bytes,
    *,
    max_bytes: int = LUMINA_MATERIALS_MAX_BYTES,
) -> ParsedMaterialsResult:
    """Decode ``Metadata/lumina_materials.json`` bytes supporting v2, v1, and unknown major versions."""
    obj = parse_strict_json_bytes(raw, max_bytes=max_bytes)
    if not isinstance(obj, dict):
        raise ValidationError("Metadata JSON root must be an object", code="invalid_root")

    schema_version = obj.get("schema_version")
    if isinstance(schema_version, int) and not isinstance(schema_version, bool):
        if schema_version == LUMINA_MATERIALS_SCHEMA_VERSION:
            doc = validate_v2_document_dict(obj)
            return ParsedMaterialsResult(
                format_version="v2",
                schema_version=LUMINA_MATERIALS_SCHEMA_VERSION,
                document=doc,
                raw_payload=obj,
            )
        if schema_version == 1:
            return ParsedMaterialsResult(
                format_version="v1",
                schema_version=1,
                v1_payload=obj,
                raw_payload=obj,
            )
        return ParsedMaterialsResult(
            format_version="unknown",
            schema_version=schema_version,
            raw_payload=obj,
            warning=f"Unsupported lumina_materials schema_version: {schema_version}",
        )

    if schema_version is None and any(key in obj for key in _V1_MARKER_KEYS):
        return ParsedMaterialsResult(
            format_version="v1",
            schema_version=1,
            v1_payload=obj,
            raw_payload=obj,
        )

    raise ValidationError(
        f"Invalid or missing schema_version: {schema_version!r}",
        code="invalid_schema_version",
        path="schema_version",
    )


def _classify_zip_member_path(member_name: str) -> str:
    """Return 'exact', 'unsafe_alias', or 'other' for a ZIP entry name."""
    if member_name == LUMINA_MATERIALS_PART_PATH:
        return "exact"
    normalized_slashes = member_name.replace("\\", "/")
    stripped_leading = normalized_slashes.lstrip("/")
    collapsed = posixpath.normpath(stripped_leading)
    if collapsed.lower() == LUMINA_MATERIALS_PART_PATH.lower():
        return "unsafe_alias"
    return "other"


def read_lumina_materials_from_3mf_bytes(
    source: bytes | bytearray | BinaryIO,
    *,
    max_member_bytes: int = LUMINA_MATERIALS_MAX_BYTES,
) -> ParsedMaterialsResult | None:
    """Safely read and decode ``Metadata/lumina_materials.json`` from a 3MF archive in memory.

    Never extracts to disk. Rejects duplicate members, path-traversal/case aliases,
    and members exceeding ``max_member_bytes``.
    """
    if max_member_bytes <= 0:
        raise ValidationError("max_member_bytes must be positive", code="invalid_max_bytes")

    stream: BinaryIO
    if isinstance(source, (bytes, bytearray)):
        stream = io.BytesIO(source)
    else:
        stream = source

    try:
        zf = zipfile.ZipFile(stream, "r")
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise ValidationError(f"Invalid 3MF ZIP archive: {exc}", code="invalid_zip") from exc

    with zf:
        matched_infos: list[zipfile.ZipInfo] = []
        for info in zf.infolist():
            kind = _classify_zip_member_path(info.filename)
            if kind == "unsafe_alias":
                raise ValidationError(
                    f"Unsafe or non-canonical ZIP member path for lumina_materials: {info.filename!r}",
                    code="unsafe_zip_member_path",
                )
            if kind == "exact":
                matched_infos.append(info)

        if not matched_infos:
            return None
        if len(matched_infos) > 1:
            raise ValidationError(
                f"Duplicate ZIP member found for {LUMINA_MATERIALS_PART_PATH}",
                code="duplicate_zip_member",
            )

        target = matched_infos[0]
        if target.file_size > max_member_bytes:
            raise ValidationError(
                f"ZIP member {LUMINA_MATERIALS_PART_PATH} exceeds {max_member_bytes} bytes "
                f"(declared {target.file_size} bytes)",
                code="zip_member_too_large",
            )

        with zf.open(target, "r") as member_fp:
            raw = member_fp.read(max_member_bytes + 1)
        if len(raw) > max_member_bytes:
            raise ValidationError(
                f"ZIP member {LUMINA_MATERIALS_PART_PATH} decompressed beyond {max_member_bytes} bytes",
                code="zip_member_too_large",
            )

    return parse_lumina_materials_bytes(raw, max_bytes=max_member_bytes)
