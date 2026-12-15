"""Portable Stage A solver inputs. Archive names never become local paths."""

from __future__ import annotations

import io
import json
import lzma
from pathlib import Path
import zipfile
import zlib

from core.material_lut_synthesis import validate_stage_a_solver_parameters
from core.single_stage import material_files as files, material_package as bundle


class MaterialSourceError(ValueError):
    """A stable reason safe to display and log without archive contents."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _encode(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _object(data: bytes) -> dict:
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _relative(name: str) -> str:
    path = bundle._safe_manifest_relative_path(name)
    if any(":" in part or "\0" in part for part in path.parts):
        raise ValueError("Invalid material path")
    return path.as_posix()


def _solver_files(material: dict, stage: dict) -> dict[str, bytes]:
    # Project only the solver's inputs. Calibration runs can contain paths,
    # embedded images and arbitrary machine-specific metadata at any depth.
    E, k, white = validate_stage_a_solver_parameters(stage, material_label="project")
    metadata = {key: material[key] for key in (
        "material_name", "material_type", "material_id", "brand", "color_name", "schema_version",
    ) if isinstance(material.get(key), str)}
    summary = material.get("material_summary")
    if isinstance(summary, dict) and isinstance(summary.get("estimated_rgb"), list):
        rgb = summary["estimated_rgb"]
        if len(rgb) >= 3:
            metadata["material_summary"] = {"estimated_rgb": [int(v) for v in rgb[:3]]}
    metadata["stage_a_params_file"] = "stage_a.json"
    return {
        "material.json": _encode(metadata),
        "stage_a.json": _encode({"parameters": {
            "channels": [{"E": E.tolist(), "k": k.tolist()}],
            "substrates": [{"substrate_id": "white", "C0": white.tolist()}],
        }}),
    }


def pack_material_source(directory_names: list[str], *, materials_dir: str | None = None) -> bytes:
    """Capture only selected inputs in a standard, independently verifiable v2 bundle."""
    root = Path(materials_dir or files.MATERIALS_DIR)
    packages = []
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in files._normalize_material_directory_names(directory_names):
            name = _relative(name)
            directory = files.resolve_saved_material_dir(root, name)
            if materials_dir is None and any(files._is_internal_material_directory(path) for path in (
                name, directory.relative_to(root.resolve()).as_posix(),
            )):
                raise ValueError("Internal material directory")
            source = directory / "material.json"
            if source.resolve().parent != directory:
                raise ValueError("External material file")
            material = _object(source.read_bytes())
            stage = _stage_name(material)
            path = files._resolve_stage_a_params_path(directory, {"stage_a_params_file": stage})
            payload = _solver_files(material, _object(path.read_bytes()))
            records = []
            for filename, data in payload.items():
                member = f"materials/{name}/{filename}"
                archive.writestr(member, data)
                records.append({
                    "path": member, "bytes": len(data), "sha256": bundle._sha256_bytes(data),
                    "role": bundle._material_bundle_file_role(Path(filename), Path("stage_a.json")),
                    "required": True,
                })
            packages.append(bundle.bundle_package_manifest(name, _object(payload["material.json"]), records))
        archive.writestr(bundle._MATERIAL_BUNDLE_MANIFEST_FILENAME, _encode({
            "kind": "lumina_material_bundle", "schema_version": bundle._MATERIAL_PACKAGE_SCHEMA_VERSION,
            "material_count": len(packages), "packages": packages,
        }))
        bundle._validate_material_zip_resource_limits(archive, archive_path="project")
    if output.tell() > bundle.material_package_max_archive_bytes():
        raise ValueError("Oversized material archive")
    return output.getvalue()


def _stage_name(material: dict) -> str:
    return _relative(material.get("stage_a_params_file", "stage_A_parameters.json"))


def _verify_package(package: dict, prefix: str, members: dict[str, bytes]) -> None:
    records = package.get("files")
    if not isinstance(records, list) or not records:
        raise MaterialSourceError("missing_material_file")
    roles = {}
    seen = set()
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("Invalid file record")
        path = _relative(record.get("path"))
        if path in seen or not path.startswith(prefix):
            raise ValueError("Invalid package path")
        seen.add(path)
        data = members[path]
        if (record.get("bytes") is not None and int(record["bytes"]) != len(data)
                or record.get("sha256") != bundle._sha256_bytes(data)):
            raise MaterialSourceError("integrity_mismatch")
        role = record.get("role")
        if role in ("material_archive", "stage_a_parameters"):
            if role in roles:
                raise ValueError("Duplicate role")
            roles[role] = path
    if len(roles) != 2:
        raise MaterialSourceError("missing_material_file")
    metadata = prefix + "material.json"
    if (roles["material_archive"] != metadata
            or roles["stage_a_parameters"] != prefix + _stage_name(_object(members[metadata]))
            or package.get("content_hash") != bundle._material_content_hash_from_file_records(records)):
        raise MaterialSourceError("integrity_mismatch")


def _read_snapshot(data: bytes) -> dict[str, dict[str, bytes]]:
    if len(data) > bundle.material_package_max_archive_bytes():
        raise ValueError("Oversized material archive")
    members = {}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        bundle._validate_material_zip_resource_limits(archive, archive_path="project")
        for info in archive.infolist():
            path = _relative(info.filename)
            if path in members or info.flag_bits & 1:
                raise ValueError("Invalid archive entry")
            if not info.is_dir():
                try:
                    members[path] = archive.read(info)
                except (OSError, lzma.LZMAError) as exc:
                    raise MaterialSourceError("corrupt_archive") from exc

    bundle_name = bundle._MATERIAL_BUNDLE_MANIFEST_FILENAME
    export_name = bundle._MATERIAL_EXPORT_MANIFEST_FILENAME
    # A folder-wrapped export was accepted by the original importer.
    roots = {path.split("/")[0] for path in members}
    if len(roots) == 1:
        wrapper = next(iter(roots)) + "/"
        if any(wrapper + name in members for name in (bundle_name, export_name)) or (
            wrapper != "materials/" and any(path.startswith(wrapper + "materials/") for path in members)
        ):
            members = {path.removeprefix(wrapper): value for path, value in members.items()}
    return _material_payloads(members)


def _material_payloads(members: dict[str, bytes]) -> dict[str, dict[str, bytes]]:
    bundle_name = bundle._MATERIAL_BUNDLE_MANIFEST_FILENAME
    export_name = bundle._MATERIAL_EXPORT_MANIFEST_FILENAME
    base = "materials/" if any(path.startswith("materials/") for path in members) else ""
    names = []
    if export_name in members:
        export = _object(members[export_name])
        if export.get("kind") != "lumina_material_export" or not isinstance(export.get("directory_names"), list):
            raise ValueError("Invalid material export")
        names = [_relative(name) for name in export["directory_names"]]
        if not names or export.get("material_count", len(names)) != len(names):
            raise MaterialSourceError("integrity_mismatch")
    if bundle_name in members:
        manifest = _object(members[bundle_name])
        packages = manifest.get("packages")
        if (manifest.get("kind") != "lumina_material_bundle" or not isinstance(packages, list)
                or manifest.get("schema_version") != bundle._MATERIAL_PACKAGE_SCHEMA_VERSION):
            raise ValueError("Invalid material bundle")
        verified = []
        for package in packages:
            if not isinstance(package, dict):
                raise ValueError("Invalid material package")
            name = _relative(package.get("local_directory"))
            if name in verified:
                raise ValueError("Duplicate material package")
            _verify_package(package, f"materials/{name}/", members)
            verified.append(name)
        if manifest.get("material_count", len(verified)) != len(verified):
            raise MaterialSourceError("integrity_mismatch")
        if names and names != verified:
            raise MaterialSourceError("integrity_mismatch")
        names = verified
    elif export_name not in members:
        names = [path.removeprefix(base).removesuffix("/material.json") for path in members
                 if path.startswith(base) and path.endswith("/material.json")]
    if not names:
        raise MaterialSourceError("missing_material_file")
    result = {}
    for name in names:
        if not name or name in result:
            raise ValueError("Invalid material name")
        prefix = base + name + "/"
        material = _object(members[prefix + "material.json"])
        result[name] = _solver_files(material, _object(members[prefix + _stage_name(material)]))
    return result


def unpack_material_source(data: bytes, directory: Path) -> str:
    """Validate the entire archive before creating any session files."""
    try:
        snapshot = _read_snapshot(data)
    except MaterialSourceError:
        raise
    except KeyError as exc:
        raise MaterialSourceError("missing_material_file") from exc
    except (ValueError, TypeError, OverflowError, RecursionError, zipfile.BadZipFile,
            NotImplementedError, EOFError, zlib.error) as exc:
        raise MaterialSourceError("corrupt_archive") from exc

    directory.mkdir(parents=True, exist_ok=True)
    index = {}
    for number, (name, payload) in enumerate(snapshot.items()):
        index[name] = str(number)
        slot = directory / str(number)
        slot.mkdir()
        for filename, content in payload.items():
            (slot / filename).write_bytes(content)
    (directory / files.PROJECT_MATERIALS_INDEX).write_bytes(_encode(index))
    return str(directory)
