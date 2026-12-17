"""Single-stage dataset extraction and Stage A fitting adapters."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from core.resource_paths import resource_path

from config import TEMP_DIR
from core.errors import CoreValidationError
from core.zip_budget import ZipBudget, check_zip_archive_size, preflight_zip_directory

_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
# Leave room for camera images plus LabelMe annotations embedding image data.
DATASET_MAX_ARCHIVE_BYTES = 1024**3
DATASET_MAX_ENTRIES = 4096
DATASET_MAX_ENTRY_BYTES = 256 * 1024**2
DATASET_MAX_EXPANDED_BYTES = 4 * 1024**3


class UnsupportedDatasetCompressionError(CoreValidationError):
    def __init__(self) -> None:
        super().__init__("Dataset ZIP supports only Stored or Deflate compression. Recompress the dataset and retry.")
        self.error_type = "zip_unsupported_compression"


@dataclass(frozen=True)
class SingleStageExtractResult:
    """Result for extracted single-stage data."""

    stage_json_path: str
    dataset_summary: dict[str, object]
    warnings: list[str]
    extracted_root: str


@dataclass(frozen=True)
class StageAFitResult:
    """Result for fitted Stage A parameters."""

    params_path: str
    fit_summary: dict[str, object]


def _reference_root() -> Path:
    root = resource_path("reference/ChromaPrint3D")
    if not root.exists():
        raise FileNotFoundError(
            "reference/ChromaPrint3D not found. Clone the reference project first."
        )
    return root


def resolve_single_stage_colorchecker_assets() -> tuple[str, str | None]:
    """Resolve ColorChecker reference files used by the reference extractor."""
    candidates = [
        _reference_root() / "modeling" / "data" / "ColorChecker",
        resource_path("assets/ColorChecker").resolve(),
    ]
    for root in candidates:
        ref_json = root / "ColorCheckerjson.json"
        if ref_json.exists():
            ref_desc = root / "desc.txt"
            return str(ref_json), str(ref_desc) if ref_desc.exists() else None
    raise FileNotFoundError("ColorCheckerjson.json not found in reference or assets.")


def _safe_extract_zip(zip_path: str, dest_dir: Path) -> Path:
    resolved_dest_dir = dest_dir.resolve()
    budget = ZipBudget(DATASET_MAX_ENTRIES, DATASET_MAX_ENTRY_BYTES, DATASET_MAX_EXPANDED_BYTES)
    try:
        with open(zip_path, "rb") as source:
            check_zip_archive_size(os.fstat(source.fileno()).st_size, DATASET_MAX_ARCHIVE_BYTES)
            preflight_zip_directory(source, DATASET_MAX_ENTRIES)
            with zipfile.ZipFile(source) as archive:
                _extract_dataset_members(archive, resolved_dest_dir, budget)
    except (zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise ValueError("Malformed ZIP archive") from exc

    children = [p for p in resolved_dest_dir.iterdir() if p.is_dir()]
    if len(children) == 1:
        return children[0]
    return resolved_dest_dir


def _extract_dataset_members(archive: zipfile.ZipFile, root: Path, budget: ZipBudget) -> None:
    entries = archive.infolist()
    budget.preflight(entries)
    destinations = []
    for member in entries:
        if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise UnsupportedDatasetCompressionError()
        member_name = Path(member.filename)
        windows_name = PureWindowsPath(member.filename)
        if not member_name.parts or member_name.is_absolute() or windows_name.anchor or ".." in windows_name.parts:
            raise ValueError(f"Unsafe zip entry: {member.filename}")
        member_path = (root / member_name).resolve()
        try:
            member_path.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"Unsafe zip entry: {member.filename}") from exc
        destinations.append(member_path)

    root.mkdir(parents=True, exist_ok=True)
    for member, destination in zip(entries, destinations, strict=True):
        if member.is_dir():
            for _ in budget.chunks(archive, member):
                raise zipfile.BadZipFile("Unexpected data in ZIP directory")
            destination.mkdir(parents=True, exist_ok=True)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("wb") as output:
                for chunk in budget.chunks(archive, member):
                    output.write(chunk)


def _list_dataset_directories(root: Path) -> list[tuple[Path, Path]]:
    dataset_dirs: list[tuple[Path, Path]] = []
    for substrate_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for color_dir in sorted(p for p in substrate_dir.iterdir() if p.is_dir()):
            dataset_dirs.append((substrate_dir, color_dir))
    return dataset_dirs


def _validate_dataset_root(root: Path) -> dict[str, object]:
    if not root.exists():
        raise FileNotFoundError(f"Dataset root not found: {root}")

    dataset_dirs = _list_dataset_directories(root)
    if not dataset_dirs:
        raise ValueError(
            "Dataset zip must contain {substrate_id}/{color_name}/ directories."
        )

    coverage: dict[str, list[str]] = {}
    image_count = 0
    label_count = 0
    dataset_entries: list[dict[str, object]] = []

    for substrate_dir, color_dir in dataset_dirs:
        label_files = sorted(p for p in color_dir.glob("*.json") if p.is_file())
        image_files = sorted(
            p for p in color_dir.iterdir()
            if p.is_file() and p.suffix.lower() in _IMAGE_EXTENSIONS
        )
        if not label_files:
            try:
                dataset_dir = color_dir.relative_to(root).as_posix()
            except ValueError:
                dataset_dir = color_dir.name
            raise ValueError(
                f"Missing LabelMe JSON files in dataset directory: {dataset_dir}"
            )

        coverage.setdefault(substrate_dir.name, []).append(color_dir.name)
        image_count += len(image_files)
        label_count += len(label_files)
        dataset_entries.append(
            {
                "substrate_id": substrate_dir.name,
                "color_name": color_dir.name,
                "image_count": len(image_files),
                "label_count": len(label_files),
            }
        )

    return {
        "substrate_count": len(coverage),
        "color_count": sum(len(colors) for colors in coverage.values()),
        "dataset_count": len(dataset_entries),
        "image_count": image_count,
        "label_count": label_count,
        "substrates": sorted(coverage.keys()),
        "coverage": [
            {
                "substrate_id": substrate_id,
                "colors": sorted(colors),
            }
            for substrate_id, colors in sorted(coverage.items())
        ],
        "datasets": dataset_entries,
    }


def _run_reference_module(module_name: str, args: list[str]) -> None:
    reference_root = _reference_root()
    command = [sys.executable, "-m", module_name, *args]
    result = subprocess.run(
        command,
        cwd=str(reference_root),
        capture_output=True,
        text=True,
        check=False,
        encoding="utf-8",
    )
    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        stdout = (result.stdout or "").strip()
        detail = stderr or stdout or f"{module_name} failed"
        raise RuntimeError(detail)


def _build_stage_summary(stage_payload: dict[str, object]) -> tuple[dict[str, object], list[str]]:
    datasets = stage_payload.get("datasets") or []
    warnings = list((stage_payload.get("meta") or {}).get("warnings") or [])
    coverage: dict[str, list[str]] = {}
    image_count = 0
    dataset_rows: list[dict[str, object]] = []

    for dataset in datasets:
        substrate_id = str(dataset.get("substrate_id", "unknown"))
        color_name = str(dataset.get("color_name", "unknown"))
        coverage.setdefault(substrate_id, []).append(color_name)
        images = int(dataset.get("image_count") or 0)
        image_count += images
        dataset_rows.append(
            {
                "substrate_id": substrate_id,
                "color_name": color_name,
                "image_count": images,
                "calibration": dataset.get("calibration"),
            }
        )

    summary = {
        "substrate_count": len(coverage),
        "color_count": sum(len(colors) for colors in coverage.values()),
        "dataset_count": len(dataset_rows),
        "image_count": image_count,
        "substrates": sorted(coverage.keys()),
        "coverage": [
            {
                "substrate_id": substrate_id,
                "colors": sorted(colors),
            }
            for substrate_id, colors in sorted(coverage.items())
        ],
        "datasets": dataset_rows,
    }
    return summary, warnings


@contextmanager
def _staged_json_output(output_path: str) -> Iterator[Path]:
    """Publish finished calibration JSON with a same-filesystem rename."""
    destination = Path(output_path)
    with tempfile.TemporaryDirectory(prefix=".single-stage-", dir=destination.parent.resolve()) as staging:
        temporary = Path(staging) / destination.name
        yield temporary
        temporary.replace(destination)


def extract_single_stage_dataset(
    zip_path: str,
    output_path: str | None = None,
) -> SingleStageExtractResult:
    """Extract a Stored/Deflate dataset ZIP into reference-aligned stage JSON."""
    extract_dir = Path(tempfile.mkdtemp(prefix="single_stage_dataset_", dir=TEMP_DIR))
    try:
        dataset_root = _safe_extract_zip(zip_path, extract_dir)
        validation_summary = _validate_dataset_root(dataset_root)

        if output_path is None:
            output_path = str(Path(TEMP_DIR) / f"single_stage_{uuid.uuid4().hex}.json")

        ref_json, ref_desc = resolve_single_stage_colorchecker_assets()
        with _staged_json_output(output_path) as temporary:
            args = ["--input-root", str(dataset_root), "--output", str(temporary), "--ref-json", ref_json]
            if ref_desc:
                args.extend(["--ref-desc", ref_desc])

            _run_reference_module("modeling.pipeline.step1_extract_stages", args)
            payload = json.loads(temporary.read_text(encoding="utf-8"))
            dataset_summary, warnings = _build_stage_summary(payload)
            dataset_summary["uploaded_dataset"] = validation_summary
        return SingleStageExtractResult(
            stage_json_path=str(output_path),
            dataset_summary=dataset_summary,
            warnings=warnings,
            extracted_root=str(extract_dir),
        )
    finally:
        shutil.rmtree(extract_dir, ignore_errors=True)


def fit_stage_a_from_stage_json(
    stage_json_path: str,
    output_path: str | None = None,
) -> StageAFitResult:
    """Fit Stage A parameters from extracted single-stage JSON."""
    input_path = Path(stage_json_path)
    if not input_path.exists():
        raise FileNotFoundError(f"Stage JSON not found: {input_path}")

    if output_path is None:
        output_path = str(Path(TEMP_DIR) / f"stage_a_{uuid.uuid4().hex}.json")

    with _staged_json_output(output_path) as temporary:
        _run_reference_module(
            "modeling.pipeline.step2_fit_stage_a",
            ["--input", str(input_path), "--output", str(temporary)],
        )
        payload = json.loads(temporary.read_text(encoding="utf-8"))
        fitted_substrates = payload.get("fitted_substrates") or {}
        channels = (payload.get("parameters") or {}).get("channels") or []
        fit_summary = {
            "substrate_count": len(fitted_substrates),
            "channel_count": len(channels),
            "substrates": sorted(fitted_substrates.keys()),
            "colors": [str(channel.get("color_name", "")) for channel in channels],
            "overall_validation": (payload.get("validation") or {}).get("overall") or {},
            "warnings": list((payload.get("meta") or {}).get("warnings") or []),
        }
    return StageAFitResult(
        params_path=str(output_path),
        fit_summary=fit_summary,
    )


def cleanup_single_stage_extract_root(path: str | None) -> None:
    """Best-effort cleanup for extracted dataset roots."""
    if not path:
        return
    shutil.rmtree(path, ignore_errors=True)
