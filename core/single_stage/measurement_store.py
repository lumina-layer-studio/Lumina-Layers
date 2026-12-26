"""Local Workshop measurements. Each immutable record carries its own replay receipt."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from core.errors import MaterialSyncBusyError
from . import material_files, material_library
from .measurement import BackingRef, BackingSnapshot, Measurement, Optics

logger = logging.getLogger(__name__)

Json = dict[str, Any]
SIDES = ("white", "black")
COLLECTIONS = ("inbox", "raw_archived", "recipe_validation", "backings", "material_capture")
TRANSPORT_FIELDS = {"retry_at", "retried_at", "retry_count", "transport", "ui_state", "payload_hash"}


def _canonical(value: object) -> object:
    """Normalize numerically equal JSON numbers (e.g. 1 vs 1.0, -0.0 vs 0) for stable hashing."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 0:
            return 0
        if isinstance(value, int) or value.is_integer():
            return int(value)
        return float(value)
    if isinstance(value, dict):
        return {k: _canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_canonical(v) for v in value]
    return value


def _hash(value: object) -> str:
    encoded = json.dumps(_canonical(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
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


def _matches_scope(scope: str, prefix: str) -> bool:
    return scope == prefix or scope.startswith(f"{prefix}:")


def list_measurements(collection: str, source_scope_prefix: str | None = None) -> list[Json]:
    root = Path(material_files.MATERIALS_DIR)
    with material_library.material_library_lock(root):
        records = _records(root, collection)
        if collection == "inbox":
            records.extend(_records(root, "raw_archived"))
        if source_scope_prefix:
            records = [
                row for row in records
                if isinstance(row.get("receipt"), dict)
                and isinstance(row["receipt"].get("source_scope"), str)
                and _matches_scope(row["receipt"]["source_scope"], source_scope_prefix)
            ]
        return records


def _identity(snapshot: Json) -> Json:
    return {"id": snapshot["id"], "revision": snapshot["revision"]}


def _version(snapshot: Json) -> tuple[str, str]:
    return snapshot["id"], snapshot["revision"]


def _snapshots(record: Json) -> list[Json]:
    # Single-side records predate dual captures. An imported binding can reuse both sides.
    return [record["snapshot"]] if "snapshot" in record else record.get("snapshots", [])


def _backings(root: Path) -> dict[tuple[str, str], Json]:
    """Keep every explicit binding, including earlier pairs after a single-side remeasure."""
    versions = {}
    bindings = []
    for item in _records(root, "backings") + _records(root, "imported_backings"):
        snapshots = _snapshots(item)
        ref = item.get("receipt", item).get("backing_ref")
        for snapshot in snapshots:
            versions[_version(snapshot)] = {"snapshot": snapshot, "backing_ref": ref, "bindings": []}
        if ref:
            bindings.append(ref)
    for ref in bindings:
        if all(_version(ref[side]) in versions for side in SIDES):
            for side in SIDES:
                versions[_version(ref[side])]["bindings"].append(ref)
    for item in versions.values():
        if item["backing_ref"] not in item["bindings"]:
            item["backing_ref"] = next(iter(item["bindings"]), None)
    return versions


def list_backings() -> list[Json]:
    root = Path(material_files.MATERIALS_DIR)
    with material_library.material_library_lock(root):
        return [{**item["snapshot"], "draft": not item["backing_ref"], "backing_ref": item["backing_ref"]}
                for item in _backings(root).values()]


def _compatible_optics(left: Json, right: Json) -> bool:
    # Preserve the existing wavelength-grid requirement. Older descriptors omit optional metadata.
    return left.get("centres_nm") == right.get("centres_nm") and all(
        left[key] == right[key] for key in Optics.model_fields
        if left.get(key) is not None and right.get(key) is not None
    )


def _check_pair_optics(pair: Json) -> None:
    white, black = pair["white"], pair["black"]
    if (len(white["reflectance_ratio"]) != len(black["reflectance_ratio"])
            or not _compatible_optics(white["optics"], black["optics"])):
        raise ValueError("White and black backing optical channels and descriptors must match")


def _resolve(root: Path, ref: BackingRef) -> Json:
    versions = _backings(root)
    requested = ref.model_dump()
    pair = {}
    for side, identity in requested.items():
        item = versions.get(_version(identity))
        if not item or requested not in item["bindings"] or item["snapshot"]["side"] != side:
            raise ValueError(f"Unknown or unpaired {side} backing version")
        pair[side] = item["snapshot"]
    _check_pair_optics(pair)
    return pair


def _check_capture_optics(m: Measurement, pair: Json) -> None:
    optics = m.optics.model_dump(exclude_none=True)
    expected_len = len(pair["white"]["reflectance_ratio"])
    if (any(not _compatible_optics(optics, anchor["optics"]) for anchor in pair.values())
            or any(len(obs.reflectance_ratio or obs.transmittance_ratio) != expected_len for obs in m.observations)):
        raise ValueError("Capture optical channels and descriptors must match the bound backing pair")


def import_backings(root: Path, archive: Json) -> list[Path]:
    """Called under the library lock. Imported versions never replace local measurements."""
    pair = archive["backing_snapshot"]
    ref = BackingRef.model_validate(archive["backing_ref"]).model_dump() if "backing_ref" in archive else None
    existing = _backings(root)
    normalized_pair: Json = {}
    anchors: dict[str, BackingSnapshot] = {}
    for side in SIDES:
        snapshot = pair.get(side) if isinstance(pair, dict) else None
        anchor = BackingSnapshot.model_validate(snapshot)
        portable = anchor.public_fields()
        if anchor.side != side or (ref and ref[side] != _identity(portable)):
            raise ValueError(f"Invalid {side} backing identity")
        normalized_pair[side] = portable
        anchors[side] = anchor
    _check_pair_optics(normalized_pair)
    missing = []
    for side in SIDES:
        portable = normalized_pair[side]
        prior = existing.get(_version(portable))
        if prior is None:
            missing.append(portable)
        elif _canonical(BackingSnapshot.model_validate(prior["snapshot"]).public_fields()) != _canonical(portable):
            conflict_id = _hash(normalized_pair)
            _write(_store(root) / "conflicts" / f"{conflict_id}.json",
                   {"conflict_id": conflict_id, "backing_snapshot": normalized_pair})
            raise ValueError(f"Backing conflict for {anchors[side].id}/{anchors[side].revision}: {conflict_id}")
    ref = {side: _identity(normalized_pair[side]) for side in SIDES}
    if ref["white"] == ref["black"]:
        raise ValueError("The white and black backing versions must be distinct")
    if not missing and ref not in existing[_version(ref["white"])]["bindings"]:
        binding = _store(root) / "imported_backings" / f"{_hash(ref)}.json"
        _write(binding, {"backing_ref": ref})
        return [binding]
    written: list[Path] = []
    try:
        for snapshot in missing:
            target_file = _store(root) / "imported_backings" / f"{_hash(_identity(snapshot))}.json"
            _write(target_file, {"snapshot": snapshot, "backing_ref": ref})
            written.append(target_file)
    except Exception as exc:
        leftover: list[str] = []
        for created in written:
            try:
                created.unlink(missing_ok=True)
            except OSError:
                leftover.append(str(created))
        if leftover:
            note = f"Backing import rollback left files: {', '.join(leftover)}"
            logger.warning("%s", note)
            if hasattr(exc, "add_note"):
                exc.add_note(note)
        raise
    return written


def _backing_record(root: Path, m: Measurement, record: Json) -> None:
    receipt = record["receipt"]
    remeasure = m.target == "backing_remeasure" or (m.target == "backing_calibration" and m.backing_ref)
    if remeasure:
        pair = _resolve(root, m.backing_ref)
        _check_capture_optics(m, pair)
    else:
        # A job can supply both sides together or one draft at a time.
        pair = {snapshot["side"]: snapshot for item in _records(root, "backings")
                if item["payload"]["kind"] == m.kind and item["payload"]["job_id"] == m.job_id
                and item["payload"]["source_scope"] == m.source_scope
                for snapshot in _snapshots(item)}
        if pair.keys() & m.backing_anchors.keys():
            raise ValueError("Side already measured, use backing_remeasure")
    snapshots = []
    for side, readings in m.backing_anchors.items():
        backing_id = pair[side]["id"] if remeasure else _hash([m.source_scope, m.job_id, side])
        pair[side] = BackingSnapshot(
            id=backing_id, revision=receipt["revision"], side=side, thickness_mm=3.0,
            reflectance_ratio=readings, optics=m.optics,
        ).public_fields()
        snapshots.append(pair[side])
    if len(snapshots) == 1:
        record["snapshot"] = snapshots[0]
    else:
        record["snapshots"] = snapshots
    receipt["draft"] = len(pair) == 1
    if not receipt["draft"]:
        _check_pair_optics(pair)
        receipt["backing_ref"] = {key: _identity(value) for key, value in pair.items()}


def _stage_a(fitted: Json) -> Json | None:
    """Accept device fits directly. Raw spectral bands have no implicit RGB mapping."""
    from core.material_lut_synthesis import validate_stage_a_solver_parameters

    if fitted.get("parameter_model", "stage_a_rgb").lower() != "stage_a_rgb":
        return None
    if fitted.get("color_space", "linear_srgb").lower() not in ("linear_srgb", "linear_rgb"):
        return None
    if "parameters" in fitted:
        params = fitted
    elif all(key in fitted for key in ("E", "k", "C0")):
        params = {"param_type": "stage_A", "parameters": {
            "channels": [{"E": fitted["E"], "k": fitted["k"]}],
            "substrates": [{"substrate_id": "white", "C0": fitted["C0"]}],
        }, "meta": fitted.get("meta", {})}
    else:
        return None
    vectors = params["parameters"]
    channels = vectors.get("channels") if isinstance(vectors, dict) else None
    if isinstance(channels, list) and channels and isinstance(channels[0], dict):
        bands = channels[0].get("E")
        if isinstance(bands, list) and len(bands) > 3:
            return None
    validate_stage_a_solver_parameters(params, material_label="fitted")
    return params


def _recover_pending_material_writes(root: Path) -> set[Path]:
    """Repair any material directory left torn by an earlier interrupted write or rollback."""
    pending_dir = _store(root) / "pending_recovery"
    blocked: set[Path] = set()
    for marker_path in sorted(pending_dir.glob("*.json")):
        marker = _read(marker_path)
        record_id = marker["record_id"]
        receipt_path = _store(root) / "material_capture" / f"{record_id}.json"
        if receipt_path.is_file():
            # Already committed; preserve the historical backup and drop only the stale marker.
            marker_path.unlink(missing_ok=True)
            continue
        directory = root / marker["directory_name"]
        stage_path = directory / marker["stage_file"]
        archive_path = directory / "material.json"
        if marker["backup_key"] is None:
            # A new publication has no previous state. Remove only its own uncommitted files.
            if ((archive_path.exists() and _hash(_read(archive_path)) != marker["archive_hash"])
                    or (stage_path.exists() and _hash(_read(stage_path)) != marker["stage_hash"])):
                blocked.add(directory.resolve())
                continue
            archive_path.unlink(missing_ok=True)
            stage_path.unlink(missing_ok=True)
            material_files._invalidate_material_library_cache(root)
            marker_path.unlink(missing_ok=True)
            continue
        backup_path = directory / marker["backup_key"]
        if not backup_path.is_file():
            # Older versions could remove the backup just after restoring both files.
            try:
                previous = _read(archive_path).get("measurement")
                if (isinstance(previous, dict) and _hash(previous) != marker["payload_hash"]
                        and _stage_a(previous.get("fitted") or {}) == _read(stage_path)):
                    marker_path.unlink(missing_ok=True)
                    continue
            except (OSError, ValueError):
                logger.warning("Could not verify restored material %s", record_id, exc_info=True)
            logger.warning("Missing recovery backup for pending material write %s", record_id)
            blocked.add(directory.resolve())
            continue
        saved = _read(backup_path)
        saved_archive_hash = _hash(saved["archive"])
        saved_params_hash = _hash(saved["parameters"])
        if archive_path.is_file():
            cur_archive = _read(archive_path)
            cur_archive_hash = _hash(cur_archive)
            cur_measurement = cur_archive.get("measurement")
            matches_saved = cur_archive_hash == saved_archive_hash
            matches_pending = (
                isinstance(cur_measurement, dict)
                and _hash(cur_measurement) == marker["payload_hash"]
            )
            if not matches_saved and not matches_pending:
                raise OSError(f"Cannot safely recover pending material write {record_id}: unexpected archive state")
        else:
            matches_saved = False
        if not stage_path.is_file() or _hash(_read(stage_path)) != saved_params_hash:
            _write(stage_path, saved["parameters"])
        if not matches_saved:
            _write(archive_path, saved["archive"])
        if _hash(_read(stage_path)) != saved_params_hash or _hash(_read(archive_path)) != saved_archive_hash:
            raise OSError(f"Failed to restore material write {record_id}")
        material_files._invalidate_material_library_cache(root)
        marker_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)
    return blocked


def _save_material(root: Path, m: Measurement, record: Json, params: Json, pair: Json | None,
                   blocked: set[Path]) -> Json:
    material = m.material
    if not material:
        raise ValueError("A fitted material capture requires material")
    if material.directory_name:
        if material_files._is_internal_material_directory(material.directory_name):
            raise ValueError("Invalid material directory")
        try:
            directory = material_files.resolve_saved_material_dir(root, material.directory_name)
        except FileNotFoundError as exc:
            raise ValueError("Target material directory does not exist") from exc
        if not (directory / "material.json").is_file():
            raise ValueError("Target material directory does not exist")
    else:
        key = _hash([m.source_scope, material.source_id or m.job_id])
        directory = root / f"mat_{key[:26]}"
        if directory.is_symlink():
            raise ValueError("Invalid material directory")
    if directory.resolve() in blocked:
        raise OSError("Missing recovery backup for this material")
    path = directory / "material.json"
    receipt = record["receipt"]
    rel_dir = material_files._relative_directory_name(root, directory)
    receipt["directory_name"] = rel_dir
    old = _read(path) if path.exists() else {}
    existing_scope = (old.get("measurement") or {}).get("source_scope") if isinstance(old.get("measurement"), dict) else None
    if existing_scope and existing_scope != m.source_scope and not m.allow_source_override:
        raise ValueError("Target material belongs to a different source_scope")
    stage_path = material_files._resolve_stage_a_params_path(directory, old)
    stage_rel = stage_path.relative_to(directory.resolve()).as_posix()
    backup = directory / ".history" / f"{receipt['record_id']}.json"
    receipt_path = _store(root) / "material_capture" / f"{receipt['record_id']}.json"
    pending_marker = _store(root) / "pending_recovery" / f"{receipt['record_id']}.json"
    if (
        "measurement" in old
        and _hash(old["measurement"]) == receipt["payload_hash"]
        and stage_path.is_file()
        and _hash(_read(stage_path)) == _hash(params)
    ):
        # A replay after interruption strictly between archive+params and receipt writes.
        if backup.exists():
            receipt["backup_key"] = backup.relative_to(directory).as_posix()
        _write(receipt_path, record)
        pending_marker.unlink(missing_ok=True)
        return receipt
    if old:
        _write(backup, {"archive": old, "parameters": _read(stage_path)})
        receipt["backup_key"] = backup.relative_to(directory).as_posix()
    elif stage_path.exists():
        raise OSError("Cannot replace untracked material parameters")

    fitted = m.fitted or {}
    archive = {
        **old, "kind": "lumina_stage_a_material", "schema_version": "1.1",
        "material_name": material.name, "created_at": old.get("created_at", m.captured_at),
        "updated_at": m.captured_at, "stage_a_params_file": stage_rel,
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
    else:
        archive.pop("backing_snapshot", None)
        archive.pop("backing_ref", None)
    marker = {
        "record_id": receipt["record_id"], "payload_hash": receipt["payload_hash"],
        "directory_name": rel_dir, "stage_file": stage_rel, "backup_key": receipt.get("backup_key"),
    }
    if not old:
        marker.update(stage_hash=_hash(params), archive_hash=_hash(archive))
    _write(pending_marker, marker)
    try:
        _write(stage_path, params)
        _write(path, archive)
        _write(receipt_path, record)
    except OSError:
        try:
            _recover_pending_material_writes(root)
        except OSError:
            pass
        raise
    pending_marker.unlink(missing_ok=True)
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
            blocked = _recover_pending_material_writes(root)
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
            if m.target in ("backing_calibration", "backing_pair_create", "backing_remeasure"):
                collection = "backings"
                _backing_record(root, m, record)
            elif m.target == "material_capture":
                pair = _resolve(root, m.backing_ref) if m.backing_ref else None
                if pair:
                    _check_capture_optics(m, pair)
                params = _stage_a(m.fitted or {})
                if params is None:
                    collection = receipt["target"] = "raw_archived"
                else:
                    return _save_material(root, m, record, params, pair, blocked)
            elif m.target == "recipe_validation" and m.backing_ref:
                _check_capture_optics(m, _resolve(root, m.backing_ref))
            _write(_store(root) / collection / f"{key}.json", record)
            return receipt
    except (OSError, MaterialSyncBusyError, json.JSONDecodeError):
        return {**identity, "status": "storage_error", "error": "Measurement write failed. Keep and replay this operation."}
