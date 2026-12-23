"""Optional material list in a planar 3MF. No filesystem access during export."""

from __future__ import annotations

import io
import json
import logging
import zipfile
from typing import TYPE_CHECKING, Any, BinaryIO, Mapping

if TYPE_CHECKING:
    from core.material_color_solver import MaterialParams

LUMINA_MATERIALS_PART_PATH = "Metadata/lumina_materials.json"
LUMINA_MATERIALS_MAX_BYTES = 256 * 1024
LUMINA_MATERIALS_SCHEMA = "lumina.3mf.materials"
LUMINA_MATERIALS_SCHEMA_VERSION = 2
_log = logging.getLogger(__name__)


def build_lumina_materials_v2_bytes(
    materials: list[MaterialParams],
    palette: list[tuple[str, tuple[int, int, int]]],
    settings: Mapping[str, Any],
) -> bytes:
    """Follow the writer's final palette order and copy only selected materials."""
    by_name: dict[str, MaterialParams] = {}
    for material in materials:
        by_name.setdefault(material.name, material)
    slots = []
    for index, (name, rgb) in enumerate(palette):
        material = by_name.get(name)
        if material is None:
            continue
        native = {"filament_colour": "#{:02X}{:02X}{:02X}".format(*rgb)}
        for key in ("filament_colour", "filament_type", "filament_settings_id", "filament_ids"):
            values = settings.get(key)
            if isinstance(values, list) and index < len(values) and isinstance(values[index], str) and values[index]:
                native[key] = values[index]
        slot: dict[str, Any] = {
            "slot_1based": index + 1, "label": name, "role": "selected", "native": native,
        }
        ref = {
            key: value for key in ("material_id", "revision_id", "content_hash")
            if (value := getattr(material, key, None))
        }
        # A v2 physical reference requires both IDs and a digest. Local spools
        # may have only a name or a material ID, so record those facts directly.
        if len(ref) == 3:
            slot["role"] = "physical"
            slot["ref"] = ref
        else:
            slot.update(ref)
        slots.append(slot)
    if not slots:
        raise ValueError("No selected materials matched the project palette")
    document = {
        "schema": LUMINA_MATERIALS_SCHEMA,
        "schema_version": LUMINA_MATERIALS_SCHEMA_VERSION,
        "mode": "planar_single_plate",
        "slot_count": len(palette),
        "slots": slots,
    }
    payload = json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(payload) > LUMINA_MATERIALS_MAX_BYTES:
        raise ValueError("Material list exceeds 256 KiB")
    return payload


def parse_lumina_materials_bytes(payload: bytes) -> dict[str, Any] | None:
    """Read v1 (including unversioned spool lists) and v2, retaining optional fields."""
    try:
        if len(payload) > LUMINA_MATERIALS_MAX_BYTES:
            raise ValueError("Material list exceeds 256 KiB")
        document = json.loads(payload)
        if not isinstance(document, dict):
            raise ValueError("Expected a material list object")
        version = document.get("schema_version", 1)
        if type(version) is not int or version not in (1, 2):
            raise ValueError("Unsupported material list version")
        if version == 1 and ("physical_spools" in document or "source_to_output_slot_map" in document):
            return document
        if not isinstance(document.get("slots"), list):
            raise ValueError("Missing material slots")
        return document
    except (ValueError, TypeError, RecursionError) as exc:
        _log.warning("Ignoring invalid Lumina material list: %s", exc)
        return None


def read_lumina_materials_from_3mf_bytes(
    source: bytes | bytearray | BinaryIO, *, max_member_bytes: int = LUMINA_MATERIALS_MAX_BYTES,
) -> dict[str, Any] | None:
    """Read only the exact ZIP member in memory. Never extract archive paths."""
    try:
        limit = min(max_member_bytes, LUMINA_MATERIALS_MAX_BYTES)
        stream = io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source
        with zipfile.ZipFile(stream) as package:
            entries = [part for part in package.infolist() if part.orig_filename == LUMINA_MATERIALS_PART_PATH]
            if not entries:
                return None
            if len(entries) != 1 or entries[0].file_size > limit:
                raise ValueError("Duplicate or oversized material list")
            with package.open(entries[0]) as member:
                return parse_lumina_materials_bytes(member.read(limit + 1))
    except Exception as exc:
        _log.warning("Skipping unreadable 3MF material list: %s", exc)
        return None
