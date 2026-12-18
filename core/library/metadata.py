"""Safe, bounded metadata and thumbnail extraction for 3MF, STL, SVG, and .lum files.

面向 3MF、STL、SVG 与 .lum 工程文件的安全限量元数据与封面缩略图提取。
Strictly uses stdlib + Pillow (no heavy mesh loaders, no XXE, no raw SVG execution).
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import stat
import struct
import uuid
import xml.etree.ElementTree as ET
import xml.parsers.expat as expat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from core.library.paths import (
    _stat_is_reparse_or_symlink,
    ensure_safe_directory,
    safe_lstat_in_dir,
    safe_open_in_dir,
    safe_replace_in_dirs,
    safe_unlink_in_dir,
    validate_sha256,
)
from core.zip_budget import ZipBudget, ZipBudgetError, preflight_zip_directory

MAX_ZIP_ENTRIES = 4096
MAX_PREVIEW_BYTES = 2 * 1024 * 1024  # 2 MiB per preview image
MAX_CONFIG_BYTES = 1 * 1024 * 1024  # 1 MiB per metadata config entry
MAX_INSPECT_EXPANDED_BYTES = 16 * 1024 * 1024  # 16 MiB total expanded read cap during inspection
MAX_DECODED_PIXELS = 4_000_000  # 4 MP cap (enforced locally without mutating global Pillow limit)
MAX_COMPRESSION_RATIO = 200.0
MAX_THUMBNAIL_EDGE = 512
MAX_STL_SCAN_BYTES = 64 * 1024 * 1024  # 64 MiB scan budget for STL bounding box
MAX_SVG_HEADER_BYTES = 64 * 1024  # 64 KiB header inspect cap

_THUMBNAIL_PRIORITY = (
    "Auxiliaries/.thumbnails/thumbnail_small.png",
    "Auxiliaries/.thumbnails/thumbnail_3mf.png",
    "Auxiliaries/.thumbnails/thumbnail_middle.png",
    "Metadata/plate_1_small.png",
    "Metadata/plate_1.png",
)
_PLATE_IMAGE_RE = re.compile(r"^Metadata/plate_(\d+)(?:_small)?\.png$", re.IGNORECASE)
_SVG_NUMBER_UNIT_RE = re.compile(
    r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*(mm|cm|in|pt|pc|px)?\s*$",
    re.IGNORECASE,
)
_SVG_VIEWBOX_VAL_RE = re.compile(
    r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)[\s,]+([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)[\s,]+([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)[\s,]+([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*$"
)
_PHYSICAL_UNIT_TO_MM = {
    "mm": 1.0,
    "cm": 10.0,
    "in": 25.4,
    "pt": 25.4 / 72.0,
    "pc": 25.4 / 6.0,
}


@dataclass
class ExtractedArtifactMetadata:
    """Normalized summary and optional thumbnail bytes extracted from a deliverable."""

    format: str
    title: str | None = None
    craft_mode: str | None = None
    dimensions_mm: dict[str, float] | None = None
    dimensions_source: str | None = None
    viewbox_units: dict[str, float] | None = None
    triangle_count: int | None = None
    plate_count: int | None = None
    layer_height_mm: float | list[float] | None = None
    planned_tool_changes: int | None = None
    filament_colors: list[str] = field(default_factory=list)
    filament_names: list[str] = field(default_factory=list)
    has_embedded_project: bool = False
    project_id: str | None = None
    revision_id: str | None = None
    workflow_kinds: list[str] = field(default_factory=list)
    thumbnail_source: str | None = None
    thumbnail_png_bytes: bytes | None = None
    info_source: str = "file_inspection"
    warnings: list[str] = field(default_factory=list)

    def to_summary_dict(self) -> dict[str, Any]:
        """Serialize non-empty summary fields for SQLite summary_json."""
        data: dict[str, Any] = {
            "format": self.format,
            "infoSource": self.info_source,
        }
        if self.craft_mode:
            data["craftMode"] = self.craft_mode
        if self.dimensions_mm:
            data["dimensionsMm"] = self.dimensions_mm
            if self.dimensions_source:
                data["dimensionsSource"] = self.dimensions_source
        if self.viewbox_units:
            data["viewBoxUnits"] = self.viewbox_units
        if self.triangle_count is not None:
            data["triangleCount"] = self.triangle_count
        if self.plate_count is not None:
            data["plateCount"] = self.plate_count
        if self.layer_height_mm is not None:
            data["layerHeightMm"] = self.layer_height_mm
        if self.planned_tool_changes is not None:
            data["plannedToolChanges"] = self.planned_tool_changes
        if self.filament_colors:
            data["filamentColors"] = self.filament_colors
        if self.filament_names:
            data["filamentNames"] = self.filament_names
        if self.has_embedded_project:
            data["hasEmbeddedProject"] = True
        if self.project_id:
            data["projectId"] = self.project_id
        if self.revision_id:
            data["revisionId"] = self.revision_id
        if self.workflow_kinds:
            data["workflowKinds"] = self.workflow_kinds
        if self.thumbnail_source:
            data["thumbnailSource"] = self.thumbnail_source
        return data


def _is_safe_zip_member(info: zipfile.ZipInfo) -> bool:
    """Validate a ZIP entry against path traversal, symlinks, and encryption."""
    name = info.filename
    if not name or name.startswith("/") or name.startswith("\\"):
        return False
    if "\\" in name:
        name = name.replace("\\", "/")
    parts = name.split("/")
    if any(part == ".." for part in parts):
        return False
    if info.flag_bits & 0x1:
        return False
    unix_mode = (info.external_attr >> 16) & 0o170000
    if unix_mode == 0o120000:
        return False
    return True


def _safe_read_zip_member(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    budget: ZipBudget,
    max_bytes: int,
) -> bytes | None:
    """Stream-read a single ZIP member with ZipBudget decompressed byte and ratio caps."""
    if not _is_safe_zip_member(info):
        return None
    if info.file_size > max_bytes:
        return None
    if info.compress_size > 0 and (info.file_size / info.compress_size) > MAX_COMPRESSION_RATIO:
        return None
    prev_limit = budget.max_entry_bytes
    budget.max_entry_bytes = max_bytes
    buf = io.BytesIO()
    try:
        for chunk in budget.chunks(zf, info):
            buf.write(chunk)
        return buf.getvalue()
    except (ZipBudgetError, zipfile.BadZipFile, OSError):
        return None
    finally:
        budget.max_entry_bytes = prev_limit


def _is_white_placeholder_image(img: Image.Image) -> bool:
    """Detect known solid-white placeholder cover thumbnails."""
    rgb = img.convert("RGB")
    sample = rgb.resize((32, 32))
    extrema = sample.getextrema()
    return all(lo >= 250 for lo, _hi in extrema)


def _decode_and_reencode_thumbnail(raw_bytes: bytes, *, skip_white_placeholder: bool = True) -> bytes | None:
    """Safely decode an image within local pixel limits without mutating global Pillow state."""
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            w, h = img.size
            if w <= 0 or h <= 0 or (w * h) > MAX_DECODED_PIXELS:
                return None
            img.load()
            if skip_white_placeholder and _is_white_placeholder_image(img):
                return None
            if max(w, h) > MAX_THUMBNAIL_EDGE:
                img.thumbnail((MAX_THUMBNAIL_EDGE, MAX_THUMBNAIL_EDGE), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.convert("RGBA").save(out, format="PNG", optimize=True)
            return out.getvalue()
    except Exception:
        return None


def _parse_safe_xml(raw_bytes: bytes) -> ET.Element | None:
    """Parse XML while rejecting DOCTYPE / ENTITY declarations (XXE defense)."""
    head = raw_bytes[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        return None
    try:
        return ET.fromstring(raw_bytes)
    except ET.ParseError:
        return None


def _open_preflighted_zip(
    file_path: Path,
    *,
    fileobj: Any | None = None,
) -> tuple[Any, zipfile.ZipFile, list[zipfile.ZipInfo], bool]:
    """Open a ZIP archive only after bounded EOCD/central-directory preflight.

    Returns ``(fh, zf, infos, owns_fh)``.
    """
    owns_fh = fileobj is None
    fh = file_path.open("rb") if owns_fh else fileobj
    try:
        fh.seek(0)
        preflight_zip_directory(fh, MAX_ZIP_ENTRIES)
        fh.seek(0)
        zf = zipfile.ZipFile(fh, "r")
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            zf.close()
            raise ZipBudgetError("ZIP entry limit exceeded", "zip_too_many_entries")
        return fh, zf, infos, owns_fh
    except Exception:
        if owns_fh:
            fh.close()
        raise


def verify_3mf_archive(file_path: str | Path) -> bool:
    """Return True iff *file_path* is a structurally valid, CRC-verified, safe 3MF ZIP archive."""
    path = Path(file_path)
    max_verify_expanded_bytes = 512 * 1024 * 1024
    try:
        with path.open("rb") as magic_fh:
            magic = magic_fh.read(4)
            if len(magic) < 4 or magic[0] != 0x50 or magic[1] != 0x4B:
                return False
        fh, zf, infos, owns_fh = _open_preflighted_zip(path)
        try:
            seen: set[str] = set()
            has_model = False
            total_expanded = 0
            for info in infos:
                norm = info.filename.replace("\\", "/")
                lower = norm.lower()
                if lower in seen or not _is_safe_zip_member(info):
                    return False
                seen.add(lower)
                if lower.endswith(".model"):
                    has_model = True
                if not info.is_dir():
                    with zf.open(info, "r") as member_fh:
                        while True:
                            chunk = member_fh.read(65536)
                            if not chunk:
                                break
                            total_expanded += len(chunk)
                            if total_expanded > max_verify_expanded_bytes:
                                return False
            return has_model
        finally:
            zf.close()
            if owns_fh:
                fh.close()
    except (ZipBudgetError, zipfile.BadZipFile, OSError, RuntimeError, ValueError):
        return False


def _inspect_3mf(
    file_path: Path,
    default_title: str | None,
    *,
    fileobj: Any | None = None,
) -> ExtractedArtifactMetadata:
    meta = ExtractedArtifactMetadata(format="3mf", title=default_title)
    try:
        fh, zf, infos, owns_fh = _open_preflighted_zip(file_path, fileobj=fileobj)
        try:
            seen_names: set[str] = set()
            by_lower_name: dict[str, zipfile.ZipInfo] = {}
            plate_numbers: set[int] = set()

            for info in infos:
                norm_name = info.filename.replace("\\", "/")
                lower_name = norm_name.lower()
                if lower_name in seen_names:
                    meta.warnings.append("duplicate_zip_entry")
                    return meta
                seen_names.add(lower_name)
                if not _is_safe_zip_member(info):
                    continue
                by_lower_name[lower_name] = info
                plate_match = _PLATE_IMAGE_RE.match(norm_name)
                if plate_match:
                    plate_numbers.add(int(plate_match.group(1)))

            if plate_numbers:
                meta.plate_count = len(plate_numbers)

            if "metadata/lumina/project.lum" in by_lower_name:
                meta.has_embedded_project = True

            budget = ZipBudget(
                max_entries=MAX_ZIP_ENTRIES,
                max_entry_bytes=MAX_PREVIEW_BYTES,
                max_expanded_bytes=MAX_INSPECT_EXPANDED_BYTES,
            )

            # 1) Thumbnail extraction in strict priority order
            for candidate in _THUMBNAIL_PRIORITY:
                info = by_lower_name.get(candidate.lower())
                if info is None:
                    continue
                raw = _safe_read_zip_member(zf, info, budget=budget, max_bytes=MAX_PREVIEW_BYTES)
                if not raw:
                    continue
                encoded = _decode_and_reencode_thumbnail(raw, skip_white_placeholder=True)
                if encoded is not None:
                    meta.thumbnail_png_bytes = encoded
                    meta.thumbnail_source = candidate
                    break

            # 2) Lumina layer swap metadata (if present)
            ls_info = by_lower_name.get("metadata/lumina_layer_swap.json")
            if ls_info is not None:
                raw_ls = _safe_read_zip_member(zf, ls_info, budget=budget, max_bytes=MAX_CONFIG_BYTES)
                if raw_ls:
                    try:
                        ls_data = json.loads(raw_ls.decode("utf-8"))
                        if isinstance(ls_data, dict):
                            meta.craft_mode = "layer_swap"
                            if isinstance(ls_data.get("layer_height_mm"), (int, float)):
                                meta.layer_height_mm = float(ls_data["layer_height_mm"])
                            if isinstance(ls_data.get("planned_tool_changes"), int):
                                meta.planned_tool_changes = int(ls_data["planned_tool_changes"])
                    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                        pass

            # 3) Bambu / Orca project_settings.config (JSON)
            ps_info = by_lower_name.get("metadata/project_settings.config")
            if ps_info is not None:
                raw_ps = _safe_read_zip_member(zf, ps_info, budget=budget, max_bytes=MAX_CONFIG_BYTES)
                if raw_ps:
                    try:
                        ps_data = json.loads(raw_ps.decode("utf-8"))
                        if isinstance(ps_data, dict):
                            if meta.layer_height_mm is None:
                                lh = ps_data.get("layer_height")
                                if isinstance(lh, (int, float)):
                                    meta.layer_height_mm = float(lh)
                                elif isinstance(lh, str):
                                    try:
                                        meta.layer_height_mm = float(lh)
                                    except ValueError:
                                        pass
                            colors = ps_data.get("filament_colour")
                            if isinstance(colors, list):
                                meta.filament_colors = [
                                    str(c).strip() for c in colors[:32] if isinstance(c, str) and c.strip()
                                ]
                            names = ps_data.get("filament_settings_id")
                            if isinstance(names, list):
                                meta.filament_names = [
                                    str(n).strip() for n in names[:32] if isinstance(n, str) and n.strip()
                                ]
                    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                        pass

            # 4) Metadata/model_settings.config (XML) for plate count
            ms_info = by_lower_name.get("metadata/model_settings.config")
            if ms_info is not None:
                raw_ms = _safe_read_zip_member(zf, ms_info, budget=budget, max_bytes=MAX_CONFIG_BYTES)
                if raw_ms:
                    root = _parse_safe_xml(raw_ms)
                    if root is not None:
                        plates = root.findall(".//plate")
                        if plates and (meta.plate_count is None or len(plates) > meta.plate_count):
                            meta.plate_count = len(plates)
        finally:
            zf.close()
            if owns_fh:
                fh.close()
    except ZipBudgetError:
        meta.warnings.append("zip_budget_exceeded")
    except (zipfile.BadZipFile, OSError):
        meta.warnings.append("unreadable_3mf")
    return meta


def _inspect_stl(
    file_path: Path,
    default_title: str | None,
    *,
    fileobj: Any | None = None,
) -> ExtractedArtifactMetadata:
    meta = ExtractedArtifactMetadata(format="stl", title=default_title)
    try:
        owns_fh = fileobj is None
        fh = file_path.open("rb") if owns_fh else fileobj
        try:
            fh.seek(0, os.SEEK_END)
            file_size = fh.tell()
            fh.seek(0)
            if file_size < 15:
                return meta
            header = fh.read(84)
            is_binary = False
            tri_count = 0
            if len(header) == 84:
                tri_count = struct.unpack("<I", header[80:84])[0]
                expected_size = 84 + tri_count * 50
                if expected_size == file_size:
                    is_binary = True

            if is_binary:
                meta.triangle_count = tri_count
                if file_size <= MAX_STL_SCAN_BYTES and tri_count > 0:
                    min_x = min_y = min_z = math.inf
                    max_x = max_y = max_z = -math.inf
                    chunk_tris = 4096
                    remaining = tri_count
                    while remaining > 0:
                        batch = min(remaining, chunk_tris)
                        raw = fh.read(batch * 50)
                        if len(raw) < batch * 50:
                            break
                        for offset in range(0, len(raw), 50):
                            v = struct.unpack_from("<9f", raw, offset + 12)
                            for idx in (0, 3, 6):
                                x, y, z = v[idx], v[idx + 1], v[idx + 2]
                                if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
                                    if x < min_x:
                                        min_x = x
                                    if x > max_x:
                                        max_x = x
                                    if y < min_y:
                                        min_y = y
                                    if y > max_y:
                                        max_y = y
                                    if z < min_z:
                                        min_z = z
                                    if z > max_z:
                                        max_z = z
                        remaining -= batch
                    if math.isfinite(min_x) and math.isfinite(max_x):
                        meta.dimensions_mm = {
                            "x": round(max_x - min_x, 3),
                            "y": round(max_y - min_y, 3),
                            "z": round(max_z - min_z, 3),
                        }
                        meta.dimensions_source = "measured_mesh"
            else:
                fh.seek(0)
                if file_size <= MAX_STL_SCAN_BYTES:
                    facets = 0
                    min_x = min_y = min_z = math.inf
                    max_x = max_y = max_z = -math.inf
                    for raw_line in fh:
                        line = raw_line.strip().lower()
                        if line.startswith(b"facet normal"):
                            facets += 1
                        elif line.startswith(b"vertex "):
                            parts = line.split()
                            if len(parts) >= 4:
                                try:
                                    x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
                                except ValueError:
                                    continue
                                if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
                                    min_x, max_x = min(min_x, x), max(max_x, x)
                                    min_y, max_y = min(min_y, y), max(max_y, y)
                                    min_z, max_z = min(min_z, z), max(max_z, z)
                    if facets > 0:
                        meta.triangle_count = facets
                    if math.isfinite(min_x) and math.isfinite(max_x):
                        meta.dimensions_mm = {
                            "x": round(max_x - min_x, 3),
                            "y": round(max_y - min_y, 3),
                            "z": round(max_z - min_z, 3),
                        }
                        meta.dimensions_source = "measured_mesh"
        finally:
            if owns_fh:
                fh.close()
    except OSError:
        meta.warnings.append("unreadable_stl")
    return meta


def _inspect_lum(
    file_path: Path,
    default_title: str | None,
    *,
    fileobj: Any | None = None,
) -> ExtractedArtifactMetadata:
    meta = ExtractedArtifactMetadata(format="lumina", title=default_title)
    try:
        fh, zf, infos, owns_fh = _open_preflighted_zip(file_path, fileobj=fileobj)
        try:
            seen_names: set[str] = set()
            by_name: dict[str, zipfile.ZipInfo] = {}
            for info in infos:
                lower_name = info.filename.replace("\\", "/").lower()
                if lower_name in seen_names:
                    meta.warnings.append("duplicate_zip_entry")
                    return meta
                seen_names.add(lower_name)
                if _is_safe_zip_member(info):
                    by_name[lower_name] = info

            budget = ZipBudget(
                max_entries=MAX_ZIP_ENTRIES,
                max_entry_bytes=MAX_PREVIEW_BYTES,
                max_expanded_bytes=MAX_INSPECT_EXPANDED_BYTES,
            )

            manifest_info = by_name.get("manifest.json")
            if manifest_info is not None:
                raw = _safe_read_zip_member(zf, manifest_info, budget=budget, max_bytes=MAX_CONFIG_BYTES)
                if raw:
                    try:
                        data = json.loads(raw.decode("utf-8"))
                        if isinstance(data, dict):
                            if isinstance(data.get("projectId"), str):
                                meta.project_id = data["projectId"]
                            if isinstance(data.get("revisionId"), str):
                                meta.revision_id = data["revisionId"]
                            if isinstance(data.get("name"), str) and data["name"].strip():
                                meta.title = data["name"].strip()
                            docs = data.get("documents")
                            if isinstance(docs, list):
                                kinds = [
                                    str(d.get("kind"))
                                    for d in docs
                                    if isinstance(d, dict) and isinstance(d.get("kind"), str)
                                ]
                                meta.workflow_kinds = kinds[:32]
                    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                        pass

            thumb_info = by_name.get("preview/thumbnail.png")
            if thumb_info is not None:
                raw_thumb = _safe_read_zip_member(zf, thumb_info, budget=budget, max_bytes=MAX_PREVIEW_BYTES)
                if raw_thumb:
                    encoded = _decode_and_reencode_thumbnail(raw_thumb, skip_white_placeholder=False)
                    if encoded is not None:
                        meta.thumbnail_png_bytes = encoded
                        meta.thumbnail_source = "preview/thumbnail.png"
        finally:
            zf.close()
            if owns_fh:
                fh.close()
    except ZipBudgetError:
        meta.warnings.append("zip_budget_exceeded")
    except (zipfile.BadZipFile, OSError):
        meta.warnings.append("unreadable_lum")
    return meta


class _SvgRootFound(Exception):
    """Control-flow signal to stop expat immediately after the first root element."""


def _parse_svg_root_attributes(raw_bytes: bytes) -> dict[str, str] | None:
    """Parse only the first real XML root `<svg>` element using expat (ignores comments/children/DTD defaults)."""
    root_attrs: dict[str, str] | None = None
    parser = expat.ParserCreate(namespace_separator=" ")
    parser.specified_attributes = True

    def _forbid_dtd_or_entity(*_args: Any, **_kwargs: Any) -> None:
        raise ValueError("SVG XML DTD/entity declarations are forbidden")

    def _on_start_element(name: str, attrs: dict[str, str]) -> None:
        nonlocal root_attrs
        local_name = name.rsplit(" ", 1)[-1].lower()
        if local_name == "svg":
            root_attrs = dict(attrs)
        raise _SvgRootFound()

    parser.EntityDeclHandler = _forbid_dtd_or_entity
    parser.UnparsedEntityDeclHandler = _forbid_dtd_or_entity
    parser.AttlistDeclHandler = _forbid_dtd_or_entity
    parser.ElementDeclHandler = _forbid_dtd_or_entity
    parser.ExternalEntityRefHandler = lambda *_args: 0
    parser.StartElementHandler = _on_start_element

    try:
        parser.Parse(raw_bytes, False)
    except _SvgRootFound:
        return root_attrs
    except (expat.ExpatError, ValueError):
        return None
    return root_attrs


def _inspect_svg(
    file_path: Path,
    default_title: str | None,
    *,
    fileobj: Any | None = None,
) -> ExtractedArtifactMetadata:
    """Inspect only the first real root `<svg>` element via XML parser for exact attributes."""
    meta = ExtractedArtifactMetadata(format="svg", title=default_title, craft_mode="vector")
    try:
        if fileobj is not None:
            fileobj.seek(0)
            prefix_bytes = fileobj.read(MAX_SVG_HEADER_BYTES)
        else:
            with file_path.open("rb") as fh:
                prefix_bytes = fh.read(MAX_SVG_HEADER_BYTES)
        root_attrs = _parse_svg_root_attributes(prefix_bytes)
        if not root_attrs:
            return meta

        exact_attrs: dict[str, str] = {}
        for attr_key, attr_val in root_attrs.items():
            if " " in attr_key:
                continue
            exact_attrs[attr_key] = attr_val

        vb_raw = exact_attrs.get("viewBox") or exact_attrs.get("viewbox")
        if vb_raw is not None:
            vb = _SVG_VIEWBOX_VAL_RE.match(vb_raw)
            if vb:
                w = abs(float(vb.group(3)))
                h = abs(float(vb.group(4)))
                if math.isfinite(w) and math.isfinite(h) and w > 0 and h > 0:
                    meta.viewbox_units = {"x": round(w, 3), "y": round(h, 3)}

        physical_dims: dict[str, float] = {}
        for attr_name, axis in (("width", "x"), ("height", "y")):
            raw_val = exact_attrs.get(attr_name)
            if raw_val is None:
                continue
            m = _SVG_NUMBER_UNIT_RE.match(raw_val)
            if not m:
                continue
            val = float(m.group(1))
            unit = (m.group(2) or "").lower()
            factor = _PHYSICAL_UNIT_TO_MM.get(unit)
            if factor is not None and math.isfinite(val) and val > 0:
                physical_dims[axis] = round(val * factor, 3)

        if "x" in physical_dims and "y" in physical_dims:
            meta.dimensions_mm = physical_dims
            meta.dimensions_source = "measured_svg_physical"
    except (OSError, ValueError):
        meta.warnings.append("unreadable_svg")
    return meta


def extract_artifact_metadata(
    file_path: str | Path,
    format_hint: str | None = None,
    *,
    source_name: str | None = None,
    fileobj: Any | None = None,
) -> ExtractedArtifactMetadata:
    """Inspect *file_path* safely and return normalized metadata + optional PNG thumbnail."""
    path = Path(file_path)
    default_title = source_name.strip() if isinstance(source_name, str) and source_name.strip() else path.stem
    ext = (format_hint or path.suffix.lstrip(".")).lower().strip()
    if ext == "lum":
        ext = "lumina"

    if ext == "3mf":
        return _inspect_3mf(path, default_title, fileobj=fileobj)
    if ext == "stl":
        return _inspect_stl(path, default_title, fileobj=fileobj)
    if ext == "lumina":
        return _inspect_lum(path, default_title, fileobj=fileobj)
    if ext == "svg":
        return _inspect_svg(path, default_title, fileobj=fileobj)
    return ExtractedArtifactMetadata(format=ext or "bin", title=default_title)


def persist_thumbnail_to_cache(
    cache_dir: Path,
    sha256: str,
    png_bytes: bytes,
    *,
    expected_thumbs_identity: tuple[int, int] | None = None,
) -> str:
    """Atomically save a re-encoded PNG thumbnail into the machine-local cache.

    Verifies *cache_dir* and *thumbnails* via dir_fd / O_NOFOLLOW with 0700 isolation
    (rejecting symlinks, wrong-UID dirs, and world-writable 0777 dirs) before writing.
    Uses a per-call unique temporary filename and handles short writes safely.
    """
    validated_sha = validate_sha256(sha256, field_name="thumbnail sha256")
    cache_root = Path(cache_dir)
    ensure_safe_directory(cache_root, root=cache_root, create=True)
    thumbs_dir = cache_root / "thumbnails"
    thumbs_id = ensure_safe_directory(
        thumbs_dir,
        root=cache_root,
        expected_identity=expected_thumbs_identity,
        create=True,
    )
    target_name = f"{validated_sha}_card.png"
    relpath = f"thumbnails/{target_name}"
    try:
        existing_st = safe_lstat_in_dir(
            thumbs_dir,
            target_name,
            root=cache_root,
            expected_identity=thumbs_id,
        )
        if _stat_is_reparse_or_symlink(existing_st) or not stat.S_ISREG(existing_st.st_mode):
            raise ValueError(f"Thumbnail target is symlink or non-regular file: {target_name}")
        return relpath
    except FileNotFoundError:
        pass
    tmp_name = f".{validated_sha}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    created = False
    try:
        fd = safe_open_in_dir(
            thumbs_dir,
            tmp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
            root=cache_root,
            expected_identity=thumbs_id,
        )
        created = True
        try:
            view = memoryview(png_bytes)
            written = 0
            while written < len(view):
                n = os.write(fd, view[written:])
                if n <= 0:
                    raise OSError("Short write while persisting thumbnail cache")
                written += n
            os.fsync(fd)
        finally:
            os.close(fd)
        safe_replace_in_dirs(
            thumbs_dir,
            tmp_name,
            thumbs_dir,
            target_name,
            root=cache_root,
            src_identity=thumbs_id,
            dst_identity=thumbs_id,
        )
        created = False
    finally:
        if created:
            try:
                safe_unlink_in_dir(
                    thumbs_dir,
                    tmp_name,
                    root=cache_root,
                    expected_identity=thumbs_id,
                    missing_ok=True,
                )
            except (OSError, ValueError):
                pass
    return relpath
