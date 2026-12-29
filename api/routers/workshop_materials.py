"""Workshop material discovery. Calibrated hardware writes use submitMeasurement."""

from collections.abc import Iterator
import json
import math
import os
import re
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException

from config import get_workshop_data_dir
from core.material_color_solver import MAX_OPTICAL_REFLECTANCE
from core.single_stage import material_files, material_library

router = APIRouter()


def _v3_materials_root() -> Path:
    return Path(get_workshop_data_dir()) / "v3-materials"


def _validate_v3_material_id(material_id: str) -> str:
    if material_id in (".", "..") or not re.fullmatch(r"[a-zA-Z0-9._-]{1,96}", material_id):
        raise HTTPException(status_code=422, detail="Invalid materialId.")
    return material_id


def _library_materials() -> dict[str, dict]:
    return {item["directory_name"]: item for item in material_library.list_saved_stage_a_material_archives()}


def _json_records(directory: Path) -> Iterator[tuple[Path, dict[str, object]]]:
    if directory.is_symlink():
        return
    for path in sorted(directory.glob("*.json")):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            yield path, data


@router.get("/v3/materials")
def workshop_v3_materials_list() -> dict[str, object]:
    library = _library_materials()
    items = [
        {"id": key, "name": item["material_name"], "brand": item["brand"],
         "materialType": item["material_type"], "source": "library"}
        for key, item in library.items()
    ]
    for path, data in _json_records(_v3_materials_root()):
        key = data.get("id") if isinstance(data.get("id"), str) else path.stem
        if key not in library:
            items.append({**data, "id": key, "source": "workshop_legacy"})
    return {"materials": items}


@router.post("/v3/materials/{material_id}")
def workshop_v3_materials_save(
    material_id: str,
    payload: dict[str, object],
) -> dict[str, object]:
    """Save legacy plugin records only. Use submitMeasurement for library materials."""
    safe_id = _validate_v3_material_id(material_id)
    if safe_id in _library_materials() or payload.get("schema") == "lumina.measurement/v1":
        raise HTTPException(status_code=422, detail="Use submitMeasurement for calibrated materials.")
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(status_code=422, detail="Material payload requires a non-empty name.")
    reflectance = payload.get("reflectance")
    if reflectance is not None:
        if not isinstance(reflectance, list) or any(
            isinstance(v, bool)
            or not isinstance(v, (int, float))
            or not math.isfinite(v)
            or v < 0
            or v > MAX_OPTICAL_REFLECTANCE
            for v in reflectance
        ):
            raise HTTPException(
                status_code=422,
                detail=f"Material reflectance entries must be finite numbers in [0, {MAX_OPTICAL_REFLECTANCE:g}].",
            )

    root = _v3_materials_root()
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"{safe_id}.json"
    backup_key: str | None = None
    if target.is_file():
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"-{time.time_ns() % 1_000_000:06d}"
        hist_dir = root / ".history" / safe_id
        hist_dir.mkdir(parents=True, exist_ok=True)
        hist_file = hist_dir / f"{stamp}.json"
        prior_bytes = target.read_bytes()
        tmp_hist = hist_file.with_suffix(".tmp")
        with tmp_hist.open("wb") as handle:
            handle.write(prior_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_hist, hist_file)
        backup_key = f".history/{safe_id}/{stamp}.json"

    record = dict(payload)
    record["id"] = safe_id
    encoded = json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    tmp = target.with_suffix(".tmp")
    with tmp.open("wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, target)
    return {"materialId": safe_id, "backupKey": backup_key}


@router.get("/v3/materials/{material_id:path}/backups")
def workshop_v3_materials_backups(material_id: str) -> dict[str, object]:
    # Library directory names may include a brand folder and non-ASCII characters.
    official = material_id in _library_materials()
    if official:
        directory = material_files.resolve_saved_material_dir(Path(material_files.MATERIALS_DIR), material_id)
        history = directory / ".history"
        prefix = ".history"
    else:
        prefix = f".history/{_validate_v3_material_id(material_id)}"
        history = _v3_materials_root() / prefix
    backups = []
    for path, data in _json_records(history):
        archive = data.get("archive") if official else None
        saved_at = archive.get("updated_at") if isinstance(archive, dict) else None
        backups.append({
            "materialId": material_id, "backupKey": f"{prefix}/{path.name}",
            "savedAt": saved_at or path.stem, "data": data,
        })
    return {"backups": backups}
