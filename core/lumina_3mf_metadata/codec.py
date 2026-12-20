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
_ZIP_CD_HEADER_SIG = b"PK\x01\x02"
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
    canonical_payload = serialize_v2_document_dict(validated)
    try:
        encoded = json.dumps(
            canonical_payload,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (UnicodeEncodeError, ValueError, TypeError) as exc:
        raise ValidationError(
            f"Failed to encode v2 metadata JSON as UTF-8: {exc}",
            code="invalid_utf8_text",
        ) from exc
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


def _resolve_zip64_entry_disk_start(
    extra_bytes: bytes,
    *,
    uncomp_size: int,
    comp_size: int,
    header_offset: int,
) -> int:
    """Resolve the 32-bit disk start number from a ZIP64 (0x0001) central directory extra field."""
    need_offset = 0
    if uncomp_size == 0xFFFFFFFF:
        need_offset += 8
    if comp_size == 0xFFFFFFFF:
        need_offset += 8
    if header_offset == 0xFFFFFFFF:
        need_offset += 8

    epos = 0
    elen = len(extra_bytes)
    while epos + 4 <= elen:
        header_id, data_size = struct.unpack("<HH", extra_bytes[epos : epos + 4])
        data_start = epos + 4
        data_end = data_start + data_size
        if data_end > elen:
            raise ValidationError(
                "Invalid 3MF ZIP64 archive: truncated central directory extra field",
                code="invalid_zip",
            )
        if header_id == 0x0001:
            if need_offset + 4 > data_size:
                raise ValidationError(
                    "Invalid 3MF ZIP64 archive: missing disk start in ZIP64 extra field",
                    code="zip_directory_mismatch",
                )
            (z64_disk_start,) = struct.unpack(
                "<I", extra_bytes[data_start + need_offset : data_start + need_offset + 4]
            )
            return z64_disk_start
        epos = data_end
    raise ValidationError(
        "Invalid 3MF ZIP64 archive: missing ZIP64 extra field for disk start sentinel",
        code="zip_directory_mismatch",
    )


def _check_zip_directory_bounds(
    stream: BinaryIO,
    *,
    max_entries: int = _MAX_ZIP_ENTRIES,
    max_central_dir_bytes: int = _MAX_ZIP_CENTRAL_DIR_BYTES,
) -> int:
    """Inspect and verify ZIP Central Directory bounds and real entries before zipfile parses them.

    Returns the verified central directory start offset so callers can confirm
    ``zipfile.ZipFile.start_dir`` points to the exact same central directory.
    """
    orig_pos: int | None = None
    try:
        orig_pos = stream.tell()
        stream.seek(0, io.SEEK_END)
        file_size = stream.tell()
        if not isinstance(file_size, int) or file_size < 22:
            raise ValidationError("Invalid 3MF ZIP archive: file too small", code="invalid_zip")

        tail_len = min(file_size, 65557)
        tail_start = file_size - tail_len
        stream.seek(tail_start)
        tail = stream.read(tail_len)
        if not isinstance(tail, (bytes, bytearray)) or len(tail) < 22:
            raise ValidationError("Invalid 3MF ZIP archive: truncated EOCD tail", code="invalid_zip")

        eocd_pos = tail.rfind(_ZIP_EOCD_SIG)
        if eocd_pos < 0 or len(tail) - eocd_pos < 22:
            raise ValidationError("Invalid 3MF ZIP archive: missing EOCD record", code="invalid_zip")

        eocd_offset = tail_start + eocd_pos
        disk_num, cd_disk, disk_entries, total_entries, cd_size, cd_offset, _comment_len = struct.unpack(
            "<HHHHIIH", tail[eocd_pos + 4 : eocd_pos + 22]
        )

        # Read the 20-byte ZIP64 EOCD locator by absolute offset (eocd_offset - 20)
        # so full-length 65,535-byte comments never truncate the locator out of the tail buffer.
        loc_offset = eocd_offset - 20
        loc_bytes = b""
        if loc_offset >= 0:
            stream.seek(loc_offset)
            loc_bytes = stream.read(20)
        has_zip64_locator = (
            isinstance(loc_bytes, (bytes, bytearray))
            and len(loc_bytes) == 20
            and loc_bytes[:4] == _ZIP64_EOCD_LOCATOR_SIG
        )
        if (
            disk_num == 0xFFFF
            or cd_disk == 0xFFFF
            or total_entries == 0xFFFF
            or disk_entries == 0xFFFF
            or cd_size == 0xFFFFFFFF
            or cd_offset == 0xFFFFFFFF
            or has_zip64_locator
        ):
            if not has_zip64_locator:
                raise ValidationError(
                    "Invalid 3MF ZIP64 archive: missing ZIP64 EOCD locator",
                    code="invalid_zip",
                )
            loc_disk, zip64_eocd_offset, total_disks = struct.unpack(
                "<IQI", loc_bytes[4:20]
            )
            if loc_disk != 0 or total_disks != 1:
                raise ValidationError(
                    f"3MF ZIP64 locator disk count mismatch "
                    f"(loc_disk={loc_disk}, total_disks={total_disks})",
                    code="zip_directory_mismatch",
                )
            if zip64_eocd_offset < 0 or zip64_eocd_offset + 56 > file_size:
                raise ValidationError(
                    "Invalid 3MF ZIP64 archive: ZIP64 EOCD offset out of bounds",
                    code="invalid_zip",
                )
            stream.seek(zip64_eocd_offset)
            z64 = stream.read(56)
            if len(z64) != 56 or z64[:4] != _ZIP64_EOCD_SIG:
                raise ValidationError(
                    "Invalid 3MF ZIP64 archive: corrupt ZIP64 EOCD record",
                    code="invalid_zip",
                )
            (z64_record_size,) = struct.unpack("<Q", z64[4:12])
            if zip64_eocd_offset + 12 + z64_record_size != loc_offset:
                raise ValidationError(
                    f"3MF ZIP64 EOCD layout mismatch "
                    f"(zip64_eocd_end={zip64_eocd_offset + 12 + z64_record_size}, locator={loc_offset})",
                    code="zip_directory_mismatch",
                )
            (
                z64_disk_num,
                z64_cd_disk,
                z64_disk_entries,
                z64_total_entries,
                z64_cd_size,
                z64_cd_offset,
            ) = struct.unpack("<IIQQQQ", z64[16:56])
            if disk_num != 0xFFFF and disk_num != z64_disk_num:
                raise ValidationError(
                    f"3MF ZIP64 EOCD disk number mismatch "
                    f"(eocd={disk_num}, zip64={z64_disk_num})",
                    code="zip_directory_mismatch",
                )
            if cd_disk != 0xFFFF and cd_disk != z64_cd_disk:
                raise ValidationError(
                    f"3MF ZIP64 EOCD central directory disk mismatch "
                    f"(eocd={cd_disk}, zip64={z64_cd_disk})",
                    code="zip_directory_mismatch",
                )
            if disk_entries != 0xFFFF and disk_entries != z64_disk_entries:
                raise ValidationError(
                    f"3MF ZIP64 EOCD disk entry count mismatch "
                    f"(eocd={disk_entries}, zip64={z64_disk_entries})",
                    code="zip_directory_mismatch",
                )
            if total_entries != 0xFFFF and total_entries != z64_total_entries:
                raise ValidationError(
                    f"3MF ZIP64 EOCD total entry count mismatch "
                    f"(eocd={total_entries}, zip64={z64_total_entries})",
                    code="zip_directory_mismatch",
                )
            if cd_size != 0xFFFFFFFF and cd_size != z64_cd_size:
                raise ValidationError(
                    f"3MF ZIP64 EOCD central directory size mismatch "
                    f"(eocd={cd_size}, zip64={z64_cd_size})",
                    code="zip_directory_mismatch",
                )
            if cd_offset != 0xFFFFFFFF and cd_offset != z64_cd_offset:
                raise ValidationError(
                    f"3MF ZIP64 EOCD central directory offset mismatch "
                    f"(eocd={cd_offset}, zip64={z64_cd_offset})",
                    code="zip_directory_mismatch",
                )
            disk_num = z64_disk_num
            cd_disk = z64_cd_disk
            disk_entries = z64_disk_entries
            total_entries = z64_total_entries
            cd_size = z64_cd_size
            cd_offset = z64_cd_offset

        if disk_num != 0 or cd_disk != 0 or disk_entries != total_entries:
            raise ValidationError(
                f"3MF ZIP central directory disk/total entry mismatch "
                f"(disk={disk_num}, cd_disk={cd_disk}, disk_entries={disk_entries}, total_entries={total_entries})",
                code="zip_directory_mismatch",
            )

        if total_entries > max_entries or disk_entries > max_entries or cd_size > max_central_dir_bytes:
            raise ValidationError(
                f"3MF ZIP central directory exceeds safety limits "
                f"(entries={total_entries}, central_dir_bytes={cd_size})",
                code="zip_directory_too_large",
            )

        expected_cd_end = zip64_eocd_offset if has_zip64_locator else eocd_offset
        if cd_offset < 0 or cd_offset + cd_size > file_size:
            raise ValidationError(
                "Invalid 3MF ZIP archive: central directory bounds exceed file size",
                code="invalid_zip",
            )
        if cd_offset + cd_size != expected_cd_end:
            raise ValidationError(
                f"3MF ZIP central directory end offset mismatch "
                f"(cd_end={cd_offset + cd_size}, expected={expected_cd_end})",
                code="zip_directory_mismatch",
            )

        # Read the bounded central directory and verify actual entries, lengths, NUL names, and count consistency.
        stream.seek(cd_offset)
        cd_bytes = stream.read(cd_size)
        if not isinstance(cd_bytes, (bytes, bytearray)) or len(cd_bytes) != cd_size:
            raise ValidationError(
                "Invalid 3MF ZIP archive: truncated central directory",
                code="invalid_zip",
            )

        pos = 0
        actual_entries = 0
        while pos < cd_size:
            if cd_size - pos < 46 or cd_bytes[pos : pos + 4] != _ZIP_CD_HEADER_SIG:
                raise ValidationError(
                    "Invalid 3MF ZIP archive: corrupt central directory entry header",
                    code="invalid_zip",
                )
            comp_size, uncomp_size = struct.unpack("<II", cd_bytes[pos + 20 : pos + 28])
            name_len, extra_len, entry_comment_len, entry_disk_start = struct.unpack(
                "<HHHH", cd_bytes[pos + 28 : pos + 36]
            )
            (header_offset,) = struct.unpack("<I", cd_bytes[pos + 42 : pos + 46])
            entry_len = 46 + name_len + extra_len + entry_comment_len
            if pos + entry_len > cd_size:
                raise ValidationError(
                    "Invalid 3MF ZIP archive: central directory entry exceeds directory length",
                    code="invalid_zip",
                )
            if entry_disk_start == 0xFFFF:
                extra_start = pos + 46 + name_len
                entry_disk_start = _resolve_zip64_entry_disk_start(
                    cd_bytes[extra_start : extra_start + extra_len],
                    uncomp_size=uncomp_size,
                    comp_size=comp_size,
                    header_offset=header_offset,
                )
            if entry_disk_start != 0:
                raise ValidationError(
                    f"3MF ZIP central directory member disk number mismatch (disk_start={entry_disk_start})",
                    code="zip_directory_mismatch",
                )
            raw_name_bytes = cd_bytes[pos + 46 : pos + 46 + name_len]
            if b"\x00" in raw_name_bytes:
                raise ValidationError(
                    "Unsafe ZIP member name containing NUL byte in 3MF archive",
                    code="unsafe_zip_member_path",
                )
            actual_entries += 1
            if actual_entries > max_entries:
                raise ValidationError(
                    f"3MF ZIP central directory actual entry count exceeds {max_entries}",
                    code="zip_directory_too_large",
                )
            pos += entry_len

        if actual_entries != total_entries or actual_entries != disk_entries:
            raise ValidationError(
                f"3MF ZIP central directory entry count mismatch "
                f"(declared_disk={disk_entries}, declared_total={total_entries}, actual={actual_entries})",
                code="zip_directory_mismatch",
            )
        return cd_offset
    except ValidationError:
        raise
    except (OSError, ValueError, AttributeError, OverflowError, EOFError, struct.error, TypeError) as exc:
        raise ValidationError(f"Invalid 3MF ZIP stream: {exc}", code="invalid_zip") from exc
    finally:
        if orig_pos is not None:
            try:
                stream.seek(orig_pos)
            except (OSError, ValueError, AttributeError, OverflowError):
                pass


def _classify_zip_member_path(member_name: str) -> str:
    """Return 'exact', 'unsafe_alias', or 'other' for a ZIP entry name."""
    if "\x00" in member_name:
        return "unsafe_alias"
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

    checked_cd_offset = _check_zip_directory_bounds(stream)

    try:
        zf = zipfile.ZipFile(stream, "r")
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        NotImplementedError,
        struct.error,
        EOFError,
        OSError,
        OverflowError,
        RuntimeError,
        ValueError,
    ) as exc:
        raise ValidationError(f"Invalid 3MF ZIP archive: {exc}", code="invalid_zip") from exc

    with zf:
        if getattr(zf, "start_dir", None) != checked_cd_offset:
            raise ValidationError(
                f"3MF ZIP central directory start offset mismatch "
                f"(preflight={checked_cd_offset}, zipfile={getattr(zf, 'start_dir', None)})",
                code="zip_directory_mismatch",
            )
        matched_infos: list[zipfile.ZipInfo] = []
        for info in zf.infolist():
            raw_name = getattr(info, "orig_filename", info.filename)
            if "\x00" in raw_name or "\x00" in info.filename:
                raise ValidationError(
                    f"Unsafe ZIP member name containing NUL byte in 3MF archive: {raw_name!r}",
                    code="unsafe_zip_member_path",
                )
            raw_kind = _classify_zip_member_path(raw_name)
            norm_kind = _classify_zip_member_path(info.filename)
            if (
                raw_kind == "unsafe_alias"
                or norm_kind == "unsafe_alias"
                or (raw_kind == "exact") != (norm_kind == "exact")
            ):
                raise ValidationError(
                    f"Unsafe or non-canonical ZIP member path in 3MF archive: {raw_name!r}",
                    code="unsafe_zip_member_path",
                )
            if raw_kind == "exact" and norm_kind == "exact":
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
            NotImplementedError,
            struct.error,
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
