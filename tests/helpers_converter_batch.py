"""Batch worker artifacts used by route, failure and merge tests."""

import json
import os
from pathlib import Path
import tempfile
from zipfile import ZipFile


def _make_fake_3mf(suffix: str = ".3mf") -> str:
    """Create a temporary fake 3MF file and return its path."""
    fd, path = tempfile.mkstemp(suffix=suffix)
    os.write(fd, b"fake-3mf-content")
    os.close(fd)
    return path


def _make_sidecar_json(
    source_filename: str,
    width_mm: float = 30.0,
    depth_mm: float = 20.0,
    num_slots: int = 2,
) -> str:
    """Create a temporary sidecar JSON file and return its path."""
    slots = [
        {
            "slot_id": i,
            "slot_name": f"Slot {i}",
            "preview_color": f"#{i:02x}{i:02x}{i:02x}",
            "material_id": f"MAT{i:02d}",
        }
        for i in range(num_slots)
    ]
    sidecar = {
        "schema_version": 1,
        "source_filename": source_filename,
        "xy_bbox_mm": {"width_mm": width_mm, "depth_mm": depth_mm},
        "slots": slots,
    }
    fd, path = tempfile.mkstemp(suffix=".json", prefix="sidecar-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(sidecar, f)
    return path


def _make_worker_result(
    filename: str,
    width_mm: float = 30.0,
    depth_mm: float = 20.0,
    *, bed_size: tuple[int, int] = (350, 320),
) -> dict:
    """Create a full 5-key worker result with real temp files."""
    threemf_path = _make_fake_3mf(".3mf")
    width, depth = bed_size
    with ZipFile(threemf_path, "w") as package:
        package.writestr("Metadata/project_settings.config", json.dumps({
            "printable_area": ["0x0", f"{width}x0", f"{width}x{depth}", f"0x{depth}"],
        }))
        package.writestr("Metadata/model_settings.config", "<config/>")
    glb_fd, glb_path = tempfile.mkstemp(suffix=".glb")
    os.write(glb_fd, b"fake-glb-content")
    os.close(glb_fd)
    sidecar_path = _make_sidecar_json(filename, width_mm, depth_mm)
    return {
        "threemf_path": threemf_path,
        "preview_glb_path": glb_path,
        "metadata_sidecar_path": sidecar_path,
        "xy_bbox_mm": (width_mm, depth_mm),
        "status_msg": "OK",
    }


def _noop_3mf_write(
    self,
    items,
    output_path,
    *,
    plate_width_mm,
    plate_depth_mm,
    enable_wipe_tower_auto_placement=True,
    **kwargs,
):
    """No-op replacement for MergedBambu3MFWriter.write that creates an empty file."""
    Path(output_path).write_bytes(b"fake-merged-3mf")
