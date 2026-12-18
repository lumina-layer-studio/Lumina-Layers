"""Single-source v2 builder, v1/v2/unknown decoder, and safe in-memory 3MF ZIP reader."""

from __future__ import annotations

import io
import json
import posixpath
import re
import struct
import zipfile
import zlib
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
_MAX_ZIP_CENTRAL_DIR_BYTES: int = 16 * 1024 * 1024  # 16 MiB central directory cap
_MAX_ZIP_ENTRIES: int = 16384
_ZIP_EOCD_SIG = b"PK\x05\x06"
_ZIP64_EOCD_LOCATOR_SIG = b"PK\x06\x07"
_ZIP64_EOCD_SIG = b"PK\x06\x06"
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _validate_budget_limit(limit: int, *, name: str) -> int:
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= LUMINA_MATERIALS_MAX_BYTES):
        raise ValidationError(
            f"{name} must be an integer in [1, {LUMINA_MATERIALS_MAX_BYTES}]",
            code="invalid_max_bytes",
        )
    return limit


def _validate_v1_structure(obj: dict[str, Any]) -> None:
    """Validate structural container types for legacy v1 payloads."""
    if "slots" in obj and not isinstance(obj["slots"], list):
        raise ValidationError(
            "v1 slots field must be a JSON array",
            code="invalid_v1_structure",
            path="slots",
        )
    if "physical_spools" in obj and not isinstance(obj["physical_spools"], (list, dict)):
        raise ValidationError(
            "v1 physical_spools field must be a JSON array or object",
            code="invalid_v1_structure",
            path="physical_spools",
        )
    if "source_to_output_slot_map" in obj and not isinstance(obj["source_to_output_slot_map"], dict):
        raise ValidationError(
            "v1 source_to_output_slot_map field must be a JSON object",
            code="invalid_v1_structure",
            path="source_to_output_slot_map",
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
    _validate_budget_limit(max_bytes, name="max_bytes")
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
    _validate_budget_limit(max_bytes, name="max_bytes")
    obj = parse_strict_json_bytes(raw, max_bytes=max_bytes)
    if not isinstance(obj, dict):
        raise ValidationError("Metadata JSON root must be an object", code="invalid_root")

    has_schema_version = "schema_version" in obj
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
            _validate_v1_structure(obj)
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

    if not has_schema_version and any(key in obj for key in _V1_MARKER_KEYS):
        _validate_v1_structure(obj)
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


def _check_zip_directory_bounds(
    stream: BinaryIO,
    *,
    max_entries: int = _MAX_ZIP_ENTRIES,
    max_central_dir_bytes: int = _MAX_ZIP_CENTRAL_DIR_BYTES,
) -> None:
    """Inspect ZIP End-of-Central-Directory bounds before zipfile parses all entries."""
    try:
        orig_pos = stream.tell()
        stream.seek(0, io.SEEK_END)
        file_size = stream.tell()
    except (OSError, ValueError, AttributeError) as exc:
        raise ValidationError(f"Invalid 3MF ZIP stream: {exc}", code="invalid_zip") from exc

    if file_size < 22:
        stream.seek(orig_pos)
        raise ValidationError("Invalid 3MF ZIP archive: file too small", code="invalid_zip")

    tail_len = min(file_size, 65557)
    stream.seek(file_size - tail_len)
    tail = stream.read(tail_len)
    eocd_pos = tail.rfind(_ZIP_EOCD_SIG)
    if eocd_pos < 0 or len(tail) - eocd_pos < 22:
        stream.seek(orig_pos)
        raise ValidationError("Invalid 3MF ZIP archive: missing EOCD record", code="invalid_zip")

    _disk, _cd_disk, _disk_entries, total_entries, cd_size, _cd_offset, _comment_len = struct.unpack(
        "<HHHHIIH", tail[eocd_pos + 4 : eocd_pos + 22]
    )

    # Check ZIP64 EOCD locator when 16/32-bit sentinel values are present.
    if total_entries == 0xFFFF or cd_size == 0xFFFFFFFF:
        loc_pos = eocd_pos - 20
        if loc_pos >= 0 and tail[loc_pos : loc_pos + 4] == _ZIP64_EOCD_LOCATOR_SIG:
            _loc_disk, zip64_eocd_offset, _total_disks = struct.unpack(
                "<IQI", tail[loc_pos + 4 : loc_pos + 20]
            )
            if zip64_eocd_offset + 56 <= file_size:
                stream.seek(zip64_eocd_offset)
                z64 = stream.read(56)
                if len(z64) == 56 and z64[:4] == _ZIP64_EOCD_SIG:
                    total_entries = struct.unpack("<Q", z64[32:40])[0]
                    cd_size = struct.unpack("<Q", z64[40:48])[0]

    stream.seek(orig_pos)
    if total_entries > max_entries or cd_size > max_central_dir_bytes:
        raise ValidationError(
            f"3MF ZIP central directory exceeds safety limits "
            f"(entries={total_entries}, central_dir_bytes={cd_size})",
            code="zip_directory_too_large",
        )


def _classify_zip_member_path(member_name: str) -> str:
    """Return 'exact', 'unsafe_alias', or 'other' for a ZIP entry name."""
    if member_name == LUMINA_MATERIALS_PART_PATH:
        return "exact"
    normalized_slashes = member_name.replace("\\", "/")
    raw_segments = normalized_slashes.split("/")
    # Reject any root-escaping traversal, absolute path, or Windows drive prefix in the archive.
    if (
        normalized_slashes.startswith("/")
        or _WINDOWS_DRIVE_RE.match(normalized_slashes)
        or ".." in raw_segments
    ):
        return "unsafe_alias"
    collapsed = posixpath.normpath(normalized_slashes)
    if collapsed.lower() == LUMINA_MATERIALS_PART_PATH.lower():
        return "unsafe_alias"
    return "other"


def read_lumina_materials_from_3mf_bytes(
    source: bytes | bytearray | BinaryIO,
    *,
    max_member_bytes: int = LUMINA_MATERIALS_MAX_BYTES,
) -> ParsedMaterialsResult | None:
    """Safely read and decode ``Metadata/lumina_materials.json`` from a 3MF archive in memory.

    Never extracts to disk. Rejects oversized central directories, duplicate members,
    root-escaping / path-traversal / backslash / case aliases, corrupt archives,
    and members exceeding ``max_member_bytes``.
    """
    _validate_budget_limit(max_member_bytes, name="max_member_bytes")

    stream: BinaryIO
    if isinstance(source, (bytes, bytearray)):
        stream = io.BytesIO(source)
    else:
        stream = source

    _check_zip_directory_bounds(stream)

    try:
        zf = zipfile.ZipFile(stream, "r")
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, OSError, OverflowError, ValueError) as exc:
        raise ValidationError(f"Invalid 3MF ZIP archive: {exc}", code="invalid_zip") from exc

    with zf:
        matched_infos: list[zipfile.ZipInfo] = []
        for info in zf.infolist():
            kind = _classify_zip_member_path(info.filename)
            if kind == "unsafe_alias":
                raise ValidationError(
                    f"Unsafe or non-canonical ZIP member path in 3MF archive: {info.filename!r}",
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

        try:
            with zf.open(target, "r") as member_fp:
                raw = member_fp.read(max_member_bytes + 1)
        except (
            zipfile.BadZipFile,
            zipfile.LargeZipFile,
            zlib.error,
            EOFError,
            OSError,
            OverflowError,
            RuntimeError,
            ValueError,
        ) as exc:
            raise ValidationError(
                f"Failed to read ZIP member {LUMINA_MATERIALS_PART_PATH}: {exc}",
                code="invalid_zip",
            ) from exc
        if len(raw) > max_member_bytes:
            raise ValidationError(
                f"ZIP member {LUMINA_MATERIALS_PART_PATH} decompressed beyond {max_member_bytes} bytes",
                code="zip_member_too_large",
            )

    return parse_lumina_materials_bytes(raw, max_bytes=max_member_bytes)
