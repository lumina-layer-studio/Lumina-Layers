"""Local Workshop measurements. Each immutable record carries its own replay receipt."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from core.errors import MaterialSyncBusyError
from . import material_files, material_library
from .measurement import BackingRef, BackingSnapshot, Measurement

Json = dict[str, Any]
SIDES = ("white", "black")
COLLECTIONS = ("inbox", "raw_archived", "recipe_validation", "backings", "material_capture")
TRANSPORT_FIELDS = {"retry_at", "retried_at", "retry_count", "transport", "ui_state", "payload_hash"}


def _hash(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _store(root: Path) -> Path:
    return root / "_sync" / "measurements"


def _read(path: Path) -> Json:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, value: Json) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    material_library._write_material_json(path, value)


def _records(root: Path, collection: str) -> list[Json]:
    return [_read(path) for path in sorted((_store(root) / collection).glob("*.json"))]


def list_measurements(collection: str) -> list[Json]:
    root = Path(material_files.MATERIALS_DIR)
    with material_library.material_library_lock(root):
        records = _records(root, collection)
        if collection == "inbox":
            records.extend(_records(root, "raw_archived"))
        return records


def _identity(snapshot: Json) -> Json:
    return {"id": snapshot["id"], "revision": snapshot["revision"]}


def _version(snapshot: Json) -> tuple[str, str]:
    return snapshot["id"], snapshot["revision"]


def _backings(root: Path) -> dict[tuple[str, str], Json]:
    """Index immutable sides and attach completed pairs to their original drafts."""
    versions = {}
    pairs = {}
    for item in _records(root, "backings") + _records(root, "imported_backings"):
        snapshot = item["snapshot"]
        versions[_version(snapshot)] = snapshot
        ref = item.get("receipt", item).get("backing_ref")
        if ref:
            for side in SIDES:
                if side == snapshot["side"] or item.get("payload", {}).get("kind") == "backing_pair_create":
                    pairs[_version(ref[side])] = ref
    return {key: {"snapshot": snapshot, "backing_ref": pairs.get(key)} for key, snapshot in versions.items()}


def list_backings() -> list[Json]:
    root = Path(material_files.MATERIALS_DIR)
    with material_library.material_library_lock(root):
        return [{**item["snapshot"], "draft": not item["backing_ref"], "backing_ref": item["backing_ref"]}
                for item in _backings(root).values()]


def _resolve(root: Path, ref: BackingRef) -> Json:
    versions = _backings(root)
    pair = {}
    for side, identity in ref.model_dump().items():
        item = versions.get(_version(identity))
        if not item or not item["backing_ref"] or item["snapshot"]["side"] != side:
            raise ValueError(f"Unknown or incomplete {side} backing version")
        pair[side] = item["snapshot"]
    return pair


def import_backings(root: Path, archive: Json) -> None:
    """Called under the library lock. Imported versions never replace local measurements."""
    pair = archive["backing_snapshot"]
    ref = BackingRef.model_validate(archive["backing_ref"]).model_dump() if "backing_ref" in archive else None
    existing = _backings(root)
    missing = []
    for side in SIDES:
        snapshot = pair.get(side) if isinstance(pair, dict) else None
        anchor = BackingSnapshot.model_validate(snapshot)
        if anchor.side != side or (ref and ref[side] != _identity(snapshot)):
            raise ValueError(f"Invalid {side} backing identity")
        prior = existing.get(_version(snapshot))
        if prior is None:
            missing.append(snapshot)
        elif prior["snapshot"] != snapshot:
            conflict_id = _hash(pair)
            _write(_store(root) / "conflicts" / f"{conflict_id}.json",
                   {"conflict_id": conflict_id, "backing_snapshot": pair})
            raise ValueError(f"Backing conflict for {anchor.id}/{anchor.revision}: {conflict_id}")
    ref = {side: _identity(pair[side]) for side in SIDES}
    if ref["white"] == ref["black"]:
        raise ValueError("The white and black backing versions must be distinct")
    for snapshot in missing:
        _write(_store(root) / "imported_backings" / f"{_hash(_identity(snapshot))}.json",
               {"snapshot": snapshot, "backing_ref": ref})


def _backing_record(root: Path, m: Measurement, record: Json) -> None:
    receipt = record["receipt"]
    side = m.side
    if m.target == "backing_remeasure":
        pair = _resolve(root, m.backing_ref)
        backing_id = pair[side]["id"]
    else:
        # Two independent submissions for the same job form one pair.
        pair = {item["snapshot"]["side"]: item["snapshot"] for item in _records(root, "backings")
                if item["payload"]["kind"] == m.kind and item["payload"]["job_id"] == m.job_id
                and item["payload"]["source_scope"] == m.source_scope}
        if side in pair:
            raise ValueError("Side already measured, use backing_remeasure")
        backing_id = _hash([m.source_scope, m.job_id, side])
    snapshot = BackingSnapshot(
        id=backing_id, revision=receipt["revision"], side=side, thickness_mm=3.0,
        reflectance_ratio=m.observations[0].reflectance_ratio, optics=m.optics,
    ).public_fields()
    record["snapshot"] = pair[side] = snapshot
    receipt["draft"] = len(pair) == 1
    if not receipt["draft"]:
        receipt["backing_ref"] = {key: _identity(value) for key, value in pair.items()}


def _stage_a(fitted: Json) -> Json | None:
    """Accept device fits directly. Raw spectral bands have no implicit RGB mapping."""
    from core.material_lut_synthesis import validate_stage_a_solver_parameters

    if "parameters" in fitted:
        params = fitted
    elif all(key in fitted for key in ("E", "k", "C0")):
        if isinstance(fitted["E"], list) and len(fitted["E"]) > 3:
            return None
        params = {"param_type": "stage_A", "parameters": {
            "channels": [{"E": fitted["E"], "k": fitted["k"]}],
            "substrates": [{"substrate_id": "white", "C0": fitted["C0"]}],
        }, "meta": fitted.get("meta", {})}
    else:
        return None
    validate_stage_a_solver_parameters(params, material_label="fitted")
    return params


def _save_material(root: Path, m: Measurement, record: Json, params: Json, pair: Json | None) -> Json:
    material = m.material
    if not material:
        raise ValueError("A fitted material capture requires material")
    if material.directory_name:
        if material_files._is_internal_material_directory(material.directory_name):
            raise ValueError("Invalid material directory")
        directory = material_files.resolve_saved_material_dir(root, material.directory_name)
    else:
        key = _hash([m.source_scope, material.source_id or m.job_id])
        directory = root / f"mat_{key[:26]}"
        if directory.is_symlink():
            raise ValueError("Invalid material directory")
    path = directory / "material.json"
    receipt = record["receipt"]
    receipt["directory_name"] = material_files._relative_directory_name(root, directory)
    old = _read(path) if path.exists() or material.directory_name else {}
    stage_path = material_files._resolve_stage_a_params_path(directory, old)
    backup = directory / ".history" / f"{receipt['record_id']}.json"
    receipt_path = _store(root) / "material_capture" / f"{receipt['record_id']}.json"
    if "measurement" in old and _hash(old["measurement"]) == receipt["payload_hash"]:
        # A replay after interruption between the archive and receipt writes.
        if backup.exists():
            receipt["backup_key"] = backup.relative_to(directory).as_posix()
        _write(receipt_path, record)
        return receipt
    if old:
        prior_params = _read(stage_path)
        _write(backup, {"archive": old, "parameters": prior_params})
        receipt["backup_key"] = backup.relative_to(directory).as_posix()

    fitted = m.fitted or {}
    archive = {
        **old, "kind": "lumina_stage_a_material", "schema_version": "1.1",
        "material_name": material.name, "created_at": old.get("created_at", m.captured_at),
        "updated_at": m.captured_at, "stage_a_params_file": stage_path.relative_to(directory.resolve()).as_posix(),
        "measurement": record["payload"],
        "fit_summary": {"warnings": fitted.get("warnings", [])},
        "material_summary": old.get("material_summary", {}),
    }
    for field in ("brand", "series", "material_type"):
        if getattr(material, field) is not None:
            archive[field] = getattr(material, field)
    for field in ("fluorescence", "card_thumbnail_svg"):
        if field in fitted or field in record["payload"]:
            archive[field] = fitted.get(field, record["payload"].get(field))
    if pair:
        archive.update(backing_snapshot=pair, backing_ref=m.backing_ref.model_dump())
    _write(stage_path, params)
    try:
        _write(path, archive)
        _write(receipt_path, record)
    except OSError:
        if old:
            _write(stage_path, prior_params)
            _write(path, old)
        else:
            path.unlink(missing_ok=True)
            stage_path.unlink(missing_ok=True)
        raise
    material_files._invalidate_material_library_cache(root)
    return receipt


def submit_measurement(payload: Json) -> Json:
    m = Measurement.model_validate(payload)
    payload = {key: value for key, value in payload.items() if key not in TRANSPORT_FIELDS}
    key = _hash([m.source_scope, m.op_id])
    digest = _hash(payload)
    identity = {"source_scope": m.source_scope, "op_id": m.op_id, "payload_hash": digest}
    root = Path(material_files.MATERIALS_DIR)
    try:
        with material_library.material_library_lock(root):
            for collection in COLLECTIONS:
                path = _store(root) / collection / f"{key}.json"
                if path.exists():
                    prior = _read(path)["receipt"]
                    if prior["payload_hash"] == digest:
                        return {**prior, "status": "duplicate_stored"}
                    conflict = {**identity, "status": "conflict", "record_id": key, "conflict_id": digest}
                    _write(_store(root) / "conflicts" / f"{digest}.json", {"receipt": conflict, "payload": payload})
                    return conflict

            receipt = {**identity, "status": "stored", "record_id": key, "revision": digest, "target": m.target}
            record = {"receipt": receipt, "payload": payload}
            collection = m.target
            if m.target in ("backing_pair_create", "backing_remeasure"):
                collection = "backings"
                _backing_record(root, m, record)
            elif m.target == "material_capture":
                pair = _resolve(root, m.backing_ref) if m.backing_ref else None
                params = _stage_a(m.fitted or {})
                if params is None:
                    collection = receipt["target"] = "raw_archived"
                else:
                    return _save_material(root, m, record, params, pair)
            elif m.target == "recipe_validation" and m.backing_ref:
                _resolve(root, m.backing_ref)
            _write(_store(root) / collection / f"{key}.json", record)
            return receipt
    except (OSError, MaterialSyncBusyError, json.JSONDecodeError):
        return {**identity, "status": "storage_error", "error": "Measurement write failed. Keep and replay this operation."}
