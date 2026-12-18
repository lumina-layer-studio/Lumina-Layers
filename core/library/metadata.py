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
import struct
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

MAX_ZIP_ENTRIES = 4096
MAX_PREVIEW_BYTES = 2 * 1024 * 1024  # 2 MiB per preview image
MAX_CONFIG_BYTES = 1 * 1024 * 1024  # 1 MiB per metadata config entry
MAX_DECODED_PIXELS = 4_000_000  # 4 MP cap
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
_SVG_VIEWBOX_RE = re.compile(
    r'viewBox\s*=\s*["\']\s*([+-]?[\d.eE+-]+)[\s,]+([+-]?[\d.eE+-]+)[\s,]+([+-]?[\d.eE+-]+)[\s,]+([+-]?[\d.eE+-]+)\s*["\']',
    re.IGNORECASE,
)
_SVG_DIM_RE = re.compile(
    r'\b(width|height)\s*=\s*["\']\s*([+-]?[\d.]+)\s*(mm|cm|px|in|pt)?\s*["\']',
    re.IGNORECASE,
)


@dataclass
class ExtractedArtifactMetadata:
    """Normalized summary and optional thumbnail bytes extracted from a deliverable."""

    format: str
    title: str | None = None
    craft_mode: str | None = None
    dimensions_mm: dict[str, float] | None = None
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
    # Reject encrypted entries
    if info.flag_bits & 0x1:
        return False
    # Reject Unix symlinks (S_IFLNK = 0o120000)
    unix_mode = (info.external_attr >> 16) & 0o170000
    if unix_mode == 0o120000:
        return False
    return True


def _safe_read_zip_member(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    max_bytes: int,
) -> bytes | None:
    """Stream-read a single ZIP member with strict output byte and ratio caps."""
    if not _is_safe_zip_member(info):
        return None
    if info.file_size > max_bytes:
        return None
    if info.compress_size > 0 and (info.file_size / info.compress_size) > MAX_COMPRESSION_RATIO:
        return None
    buf = io.BytesIO()
    total = 0
    with zf.open(info, "r") as stream:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                return None
            buf.write(chunk)
    return buf.getvalue()


def _is_white_placeholder_image(img: Image.Image) -> bool:
    """Detect known solid-white placeholder cover thumbnails."""
    rgb = img.convert("RGB")
    sample = rgb.resize((32, 32))
    extrema = sample.getextrema()
    # Every channel min >= 250 means effectively solid white placeholder
    return all(lo >= 250 for lo, _hi in extrema)


def _decode_and_reencode_thumbnail(raw_bytes: bytes, *, skip_white_placeholder: bool = True) -> bytes | None:
    """Safely decode an image within pixel limits and re-encode as clean PNG."""
    prev_max = Image.MAX_IMAGE_PIXELS
    try:
        Image.MAX_IMAGE_PIXELS = MAX_DECODED_PIXELS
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
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max


def _parse_safe_xml(raw_bytes: bytes) -> ET.Element | None:
    """Parse XML while rejecting DOCTYPE / ENTITY declarations (XXE defense)."""
    if b"<!DOCTYPE" in raw_bytes[:4096].upper() or b"<!ENTITY" in raw_bytes[:4096].upper():
        return None
    try:
        return ET.fromstring(raw_bytes)
    except ET.ParseError:
        return None


def _inspect_3mf(file_path: Path) -> ExtractedArtifactMetadata:
    meta = ExtractedArtifactMetadata(format="3mf", title=file_path.stem)
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                meta.warnings.append("zip_entry_limit_exceeded")
                return meta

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

            # 1) Thumbnail extraction in strict priority order
            for candidate in _THUMBNAIL_PRIORITY:
                info = by_lower_name.get(candidate.lower())
                if info is None:
                    continue
                raw = _safe_read_zip_member(zf, info, max_bytes=MAX_PREVIEW_BYTES)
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
                raw_ls = _safe_read_zip_member(zf, ls_info, max_bytes=MAX_CONFIG_BYTES)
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
                raw_ps = _safe_read_zip_member(zf, ps_info, max_bytes=MAX_CONFIG_BYTES)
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

            # 4) Metadata/model_settings.config (XML) for plate count / bounding hints
            ms_info = by_lower_name.get("metadata/model_settings.config")
            if ms_info is not None:
                raw_ms = _safe_read_zip_member(zf, ms_info, max_bytes=MAX_CONFIG_BYTES)
                if raw_ms:
                    root = _parse_safe_xml(raw_ms)
                    if root is not None:
                        plates = root.findall(".//plate")
                        if plates and (meta.plate_count is None or len(plates) > meta.plate_count):
                            meta.plate_count = len(plates)
    except (zipfile.BadZipFile, OSError):
        meta.warnings.append("unreadable_3mf")
    return meta


def _inspect_stl(file_path: Path) -> ExtractedArtifactMetadata:
    meta = ExtractedArtifactMetadata(format="stl", title=file_path.stem)
    try:
        file_size = file_path.stat().st_size
        if file_size < 15:
            return meta
        with file_path.open("rb") as fh:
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
                    # Read in chunks of 4096 triangles (~200 KiB)
                    chunk_tris = 4096
                    remaining = tri_count
                    while remaining > 0:
                        batch = min(remaining, chunk_tris)
                        raw = fh.read(batch * 50)
                        if len(raw) < batch * 50:
                            break
                        for offset in range(0, len(raw), 50):
                            # Skip 12-byte normal; read 3 vertices (9 floats)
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
            else:
                # ASCII STL bounded scan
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
    except OSError:
        meta.warnings.append("unreadable_stl")
    return meta


def _inspect_lum(file_path: Path) -> ExtractedArtifactMetadata:
    meta = ExtractedArtifactMetadata(format="lumina", title=file_path.stem)
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                meta.warnings.append("zip_entry_limit_exceeded")
                return meta
            by_name = {
                info.filename.replace("\\", "/").lower(): info
                for info in infos
                if _is_safe_zip_member(info)
            }
            manifest_info = by_name.get("manifest.json")
            if manifest_info is not None:
                raw = _safe_read_zip_member(zf, manifest_info, max_bytes=MAX_CONFIG_BYTES)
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
                raw_thumb = _safe_read_zip_member(zf, thumb_info, max_bytes=MAX_PREVIEW_BYTES)
                if raw_thumb:
                    encoded = _decode_and_reencode_thumbnail(raw_thumb, skip_white_placeholder=False)
                    if encoded is not None:
                        meta.thumbnail_png_bytes = encoded
                        meta.thumbnail_source = "preview/thumbnail.png"
    except (zipfile.BadZipFile, OSError):
        meta.warnings.append("unreadable_lum")
    return meta


def _inspect_svg(file_path: Path) -> ExtractedArtifactMetadata:
    meta = ExtractedArtifactMetadata(format="svg", title=file_path.stem, craft_mode="vector")
    try:
        with file_path.open("rb") as fh:
            prefix = fh.read(MAX_SVG_HEADER_BYTES).decode("utf-8", errors="ignore")
        vb = _SVG_VIEWBOX_RE.search(prefix)
        dims: dict[str, float] = {}
        if vb:
            w = abs(float(vb.group(3)))
            h = abs(float(vb.group(4)))
            if math.isfinite(w) and math.isfinite(h) and w > 0 and h > 0:
                dims = {"x": round(w, 3), "y": round(h, 3)}
        for m in _SVG_DIM_RE.finditer(prefix[:4096]):
            axis = "x" if m.group(1).lower() == "width" else "y"
            val = float(m.group(2))
            unit = (m.group(3) or "").lower()
            if unit == "cm":
                val *= 10.0
            elif unit == "in":
                val *= 25.4
            if unit in {"mm", "cm", "in"} and math.isfinite(val) and val > 0:
                dims[axis] = round(val, 3)
        if dims:
            meta.dimensions_mm = dims
    except (OSError, ValueError):
        meta.warnings.append("unreadable_svg")
    return meta


def extract_artifact_metadata(file_path: str | Path, format_hint: str | None = None) -> ExtractedArtifactMetadata:
    """Inspect *file_path* safely and return normalized metadata + optional PNG thumbnail."""
    path = Path(file_path)
    ext = (format_hint or path.suffix.lstrip(".")).lower().strip()
    if ext == "lum":
        ext = "lumina"

    if ext == "3mf":
        return _inspect_3mf(path)
    if ext == "stl":
        return _inspect_stl(path)
    if ext == "lumina":
        return _inspect_lum(path)
    if ext == "svg":
        return _inspect_svg(path)
    return ExtractedArtifactMetadata(format=ext or "bin", title=path.stem)


def persist_thumbnail_to_cache(
    cache_dir: Path,
    sha256: str,
    png_bytes: bytes,
) -> str:
    """Atomically save a re-encoded PNG thumbnail into the machine-local cache."""
    thumbs_dir = cache_dir / "thumbnails"
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    relpath = f"thumbnails/{sha256}_card.png"
    target = cache_dir / relpath
    if target.is_file():
        return relpath
    tmp_path = thumbs_dir / f".{sha256}.{os.getpid()}.tmp"
    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, png_bytes)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, target)
    except FileExistsError:
        pass
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return relpath
