"""Safe ZIP extraction (Zip Slip protection) and basic manifest validation for Workshop packages."""

from __future__ import annotations

import argparse
import hashlib
import json
import stat
import sys
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import (
    ZIP_DEFLATED,
    ZIP_STORED,
    BadZipFile,
    LargeZipFile,
    ZipFile,
    ZipInfo,
)

from pydantic import ValidationError

from .backend.locks import parse_backend_lock
from .constants import (
    MAX_FILE_BYTES,
    MAX_FILE_COUNT,
    MAX_MANIFEST_BYTES,
    MAX_PACKAGE_BYTES,
    MAX_UNPACKED_BYTES,
)
from .errors import WorkshopPackageError
from .models import (
    InspectedWorkshopPackage,
    PackageInspectionSummary,
    WorkshopManifestV2,
    parse_workshop_manifest,
)
from .v3_models import WORKSHOP_V3_MANIFEST_VERSION, WorkshopManifestV3


_READ_CHUNK_BYTES = 1024 * 1024
_ALLOWED_COMPRESSION_METHODS = frozenset({ZIP_STORED, ZIP_DEFLATED})
_RESERVED_DEVICE_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{index}" for index in range(1, 10)),
        *(f"lpt{index}" for index in range(1, 10)),
    }
)


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_READ_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _is_symlink(info: ZipInfo) -> bool:
    if info.create_system != 3:
        return False
    mode = (info.external_attr >> 16) & 0xFFFF
    return stat.S_ISLNK(mode)


def _validate_member_path(info: ZipInfo, seen: set[str]) -> str | None:
    """Validate a ZIP member path against Zip Slip traversal and unsafe names.

    Returns ``None`` for plain directory entries so callers can skip them.
    """

    name = info.orig_filename
    if info.is_dir():
        cleaned = name.rstrip("/")
        if cleaned and (".." in cleaned.split("/") or cleaned.startswith("/") or "\\" in cleaned):
            raise WorkshopPackageError(f"unsafe archive directory path: {name!r}")
        return None
    if (
        not name
        or "\x00" in name
        or "\\" in name
        or name.startswith("/")
        or name.endswith("/")
        or unicodedata.normalize("NFC", name) != name
    ):
        raise WorkshopPackageError(f"unsafe archive path: {name!r}")

    raw_parts = name.split("/")
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or any(part in {"", ".", ".."} for part in raw_parts)
        or len(path.parts) != len(raw_parts)
    ):
        raise WorkshopPackageError(f"unsafe archive path: {name!r}")

    for part in raw_parts:
        if ":" in part or part.endswith((" ", ".")):
            raise WorkshopPackageError(f"unsafe archive path: {name!r}")
        device_name = part.split(".", 1)[0].casefold()
        if device_name in _RESERVED_DEVICE_NAMES:
            raise WorkshopPackageError(f"unsafe archive path uses a device name: {name!r}")

    collision_key = name.casefold()
    if collision_key in seen:
        raise WorkshopPackageError(f"case-insensitive duplicate archive path: {name!r}")
    seen.add(collision_key)

    if _is_symlink(info):
        raise WorkshopPackageError(f"symbolic link archive member is not allowed: {name!r}")
    if info.flag_bits & 0x1:
        raise WorkshopPackageError(f"encrypted archive member is not allowed: {name!r}")
    if info.compress_type not in _ALLOWED_COMPRESSION_METHODS:
        raise WorkshopPackageError(f"unsupported archive compression method: {name!r}")
    return name


def _read_member(package: ZipFile, info: ZipInfo, *, max_bytes: int = MAX_FILE_BYTES) -> bytes:
    if info.file_size > max_bytes:
        raise WorkshopPackageError(f"archive member exceeds size limit: {info.filename!r}")
    chunks: list[bytes] = []
    total = 0
    with package.open(info, "r") as stream:
        while chunk := stream.read(_READ_CHUNK_BYTES):
            total += len(chunk)
            if total > max_bytes:
                raise WorkshopPackageError(f"archive member exceeds size limit: {info.filename!r}")
            chunks.append(chunk)
    return b"".join(chunks)


def _parse_manifest_raw(manifest_bytes: bytes) -> dict[str, Any]:
    if len(manifest_bytes) > MAX_MANIFEST_BYTES:
        raise WorkshopPackageError("manifest.json exceeds size limit")
    try:
        parsed = json.loads(manifest_bytes.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise WorkshopPackageError("manifest.json is not valid UTF-8 JSON") from exc
    if not isinstance(parsed, dict):
        raise WorkshopPackageError("manifest.json root must be a JSON object")
    return parsed


def _inspect_open_zip(
    package: ZipFile,
    *,
    archive_path: Path,
    compressed_bytes: int,
    archive_sha256: str,
) -> InspectedWorkshopPackage:
    members = package.infolist()
    if len(members) > MAX_FILE_COUNT:
        raise WorkshopPackageError(f"archive file count exceeds {MAX_FILE_COUNT}")

    seen: set[str] = set()
    members_by_name: dict[str, ZipInfo] = {}
    unpacked_bytes = 0
    for info in members:
        name = _validate_member_path(info, seen)
        if name is None:
            continue
        if info.file_size < 0 or info.file_size > MAX_FILE_BYTES:
            raise WorkshopPackageError(f"archive member size out of bounds: {name!r}")
        unpacked_bytes += info.file_size
        if unpacked_bytes > MAX_UNPACKED_BYTES:
            raise WorkshopPackageError("unpacked size exceeds package limit")
        members_by_name[name] = info

    if "manifest.json" not in members_by_name:
        raise WorkshopPackageError("package is missing manifest.json")
    manifest_bytes = _read_member(
        package,
        members_by_name["manifest.json"],
        max_bytes=MAX_MANIFEST_BYTES,
    )
    raw_manifest = _parse_manifest_raw(manifest_bytes)

    if raw_manifest.get("manifestVersion") == WORKSHOP_V3_MANIFEST_VERSION:
        try:
            manifest_v3 = WorkshopManifestV3.model_validate(raw_manifest)
        except ValidationError as exc:
            raise WorkshopPackageError(f"invalid v3 manifest: {exc}") from exc
        if manifest_v3.entry not in members_by_name:
            raise WorkshopPackageError(f"v3 package is missing entry file: {manifest_v3.entry!r}")
        return InspectedWorkshopPackage(
            archive_path=archive_path,
            manifest=manifest_v3,
            entry_html=manifest_v3.entry,
            compressed_bytes=compressed_bytes,
            unpacked_bytes=unpacked_bytes,
            archive_sha256=archive_sha256,
            manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
            member_names=tuple(sorted(members_by_name)),
        )

    try:
        manifest = parse_workshop_manifest(raw_manifest)
    except ValidationError as exc:
        raise WorkshopPackageError(f"invalid manifest: {exc}") from exc

    if manifest.entrypoints.ui not in members_by_name:
        raise WorkshopPackageError(f"package is missing entry file: {manifest.entrypoints.ui!r}")

    if isinstance(manifest, WorkshopManifestV2):
        lock_paths = [manifest.backend.lock, *(v.lock for v in manifest.backend.variants)]
        for lock_path in lock_paths:
            if lock_path not in members_by_name:
                raise WorkshopPackageError(f"backend package is missing lock file: {lock_path!r}")
            lock_bytes = _read_member(package, members_by_name[lock_path])
            parse_backend_lock(lock_bytes)

    return InspectedWorkshopPackage(
        archive_path=archive_path,
        manifest=manifest,
        entry_html=manifest.entrypoints.ui,
        compressed_bytes=compressed_bytes,
        unpacked_bytes=unpacked_bytes,
        archive_sha256=archive_sha256,
        manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        member_names=tuple(sorted(members_by_name)),
    )


def inspect_workshop_package(archive_path: str | Path) -> InspectedWorkshopPackage:
    """Inspect a Workshop ZIP package for Zip Slip safety and valid manifest.json."""

    path = Path(archive_path).expanduser().resolve()
    if path.suffix != ".lumina-workshop":
        raise WorkshopPackageError(
            "Workshop packages must use the .lumina-workshop extension"
        )
    try:
        compressed_bytes = path.stat().st_size
    except OSError as exc:
        raise WorkshopPackageError("Workshop package is not readable") from exc
    if not path.is_file():
        raise WorkshopPackageError("Workshop package is not a regular file")
    if compressed_bytes > MAX_PACKAGE_BYTES:
        raise WorkshopPackageError("compressed package size exceeds limit")

    try:
        archive_sha256 = _hash_file(path)
        with ZipFile(path, "r", allowZip64=True) as package:
            return _inspect_open_zip(
                package,
                archive_path=path,
                compressed_bytes=compressed_bytes,
                archive_sha256=archive_sha256,
            )
    except WorkshopPackageError:
        raise
    except (BadZipFile, LargeZipFile, OSError, RuntimeError) as exc:
        raise WorkshopPackageError("invalid Workshop ZIP package") from exc


def _destination_is_empty(destination: Path) -> bool:
    if not destination.exists():
        return True
    if not destination.is_dir():
        return False
    try:
        next(destination.iterdir())
    except StopIteration:
        return True
    return False


def _safe_destination_path(root: Path, member_name: str) -> Path:
    target = root.joinpath(*PurePosixPath(member_name).parts)
    root_resolved = root.resolve()
    target_resolved = target.resolve(strict=False)
    try:
        target_resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise WorkshopPackageError(f"unsafe extraction path: {member_name!r}") from exc
    return target


def extract_inspected_package(
    inspected: InspectedWorkshopPackage,
    destination: str | Path,
) -> Path:
    """Extract an inspected package into an empty directory with Zip Slip protection."""

    root = Path(destination).expanduser().resolve()
    if not _destination_is_empty(root):
        raise WorkshopPackageError("package extraction requires empty destination")
    root.mkdir(parents=True, exist_ok=True)

    try:
        with ZipFile(inspected.archive_path, "r", allowZip64=True) as package:
            members = {info.filename: info for info in package.infolist() if not info.is_dir()}
            for member_name in inspected.member_names:
                info = members.get(member_name)
                if info is None:
                    raise WorkshopPackageError(f"missing archive member during extraction: {member_name!r}")
                target = _safe_destination_path(root, member_name)
                target.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with package.open(info, "r") as source, target.open("xb") as sink:
                    while chunk := source.read(_READ_CHUNK_BYTES):
                        written += len(chunk)
                        if written > MAX_FILE_BYTES:
                            raise WorkshopPackageError("extracted file exceeds size limit")
                        sink.write(chunk)
    except WorkshopPackageError:
        raise
    except (BadZipFile, OSError, RuntimeError) as exc:
        raise WorkshopPackageError("package extraction failed") from exc
    return root


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect one .lumina-workshop package without extraction.",
    )
    parser.add_argument("archive", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        inspected = inspect_workshop_package(args.archive)
    except WorkshopPackageError as exc:
        print(f"Workshop package rejected: {exc}", file=sys.stderr)
        return 2
    summary = PackageInspectionSummary.from_inspected(inspected)
    print(
        json.dumps(
            summary.as_json_object(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
