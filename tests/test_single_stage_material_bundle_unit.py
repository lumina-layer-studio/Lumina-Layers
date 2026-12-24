"""Material bundle export and import: v2 manifests, hash and role checks,
unsafe paths, sync status and the export/import routes.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import shutil
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.dependencies import get_file_registry
from api.file_registry import FileRegistry
from core.single_stage import (
    material_files,
    material_package,
    material_sync,
    MaterialArchiveExportResult,
    MaterialArchiveImportResult,
    export_saved_stage_a_material_archives,
    import_saved_stage_a_material_archives,
    validate_material_bundle_archive,
)
from tests.structured_error_assertions import assert_internal_error

from helpers_single_stage import (
    _capture_single_stage_warning_loggers,
    _client_with_state,
    _minimal_solver_stage_a_bytes,
    _minimal_solver_stage_a_payload,
    _records_for_event,
    _write_updatable_material_archive,
)


class _MaterialExportRegisterPathFailingRegistry(FileRegistry):
    """Registry stub that records the export archive path before failing."""

    def __init__(self) -> None:
        super().__init__()
        self.archive_path: str | None = None

    def register_path(self, *args: object, **kwargs: object) -> str:
        path = kwargs.get("path")
        if path is None and len(args) >= 2:
            path = args[1]
        self.archive_path = str(path) if path is not None else None
        raise RuntimeError("registry backend unavailable")


def test_export_saved_stage_a_material_archives_writes_manifest_and_files(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "BrandA" / "pla-basic"
    material_dir.mkdir(parents=True)
    archive_path = material_dir / "material.json"
    stage_a_path = material_dir / "stage_A_parameters.json"
    archive_path.write_text(
        json.dumps(
            {
                "material_name": "PLA Basic",
                "created_at": "2026-04-16T10:00:00Z",
                "updated_at": "2026-04-16T11:00:00Z",
                "stage_a_params_file": "stage_A_parameters.json",
                "verification_count": 2,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    stage_a_path.write_text(
        json.dumps({"parameters": {}}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    zip_output = tmp_path / "materials_export.zip"

    result = export_saved_stage_a_material_archives(
        directory_names=["BrandA/pla-basic"],
        materials_dir=str(materials_root),
        output_path=str(zip_output),
    )

    assert result.archive_path == str(zip_output)
    assert result.exported_directory_names == ["BrandA/pla-basic"]
    with zipfile.ZipFile(zip_output, "r") as archive:
        members = set(archive.namelist())
        assert "lumina_material_export.json" in members
        assert "materials/BrandA/pla-basic/material.json" in members
        assert "materials/BrandA/pla-basic/stage_A_parameters.json" in members
        manifest = json.loads(
            archive.read("lumina_material_export.json").decode("utf-8")
        )
    assert manifest["kind"] == "lumina_material_export"
    assert manifest["directory_names"] == ["BrandA/pla-basic"]


def test_export_saved_stage_a_material_archives_writes_v2_bundle_manifest_and_excludes_local_only_files(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "BrandA" / "pla-basic"
    material_dir.mkdir(parents=True)
    (material_dir / "material.json").write_text(
        json.dumps(
            {
                "brand": "BrandA",
                "material_name": "PLA Basic",
                "material_type": "PLA",
                "color_name": "Blue",
                "material_summary": {"estimated_rgb": [20, 120, 220]},
                "stage_a_params_file": "stage_A_parameters.json",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (material_dir / "stage_A_parameters.json").write_text(
        json.dumps({"parameters": {}}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (material_dir / "usage_stats.json").write_text("{}", encoding="utf-8")
    (material_dir / "_solver_cache").mkdir()
    (material_dir / "_solver_cache" / "cache.npz").write_bytes(b"cache")
    zip_output = tmp_path / "materials_export.zip"

    export_saved_stage_a_material_archives(
        directory_names=["BrandA/pla-basic"],
        materials_dir=str(materials_root),
        output_path=str(zip_output),
    )

    with zipfile.ZipFile(zip_output, "r") as archive:
        members = set(archive.namelist())
        assert "lumina_material_export.json" in members
        assert "lumina_material_bundle.json" in members
        assert "materials/BrandA/pla-basic/material.json" in members
        assert "materials/BrandA/pla-basic/stage_A_parameters.json" in members
        assert "materials/BrandA/pla-basic/usage_stats.json" not in members
        assert "materials/BrandA/pla-basic/_solver_cache/cache.npz" not in members
        manifest = json.loads(
            archive.read("lumina_material_bundle.json").decode("utf-8")
        )
        material_bytes = archive.read("materials/BrandA/pla-basic/material.json")
        stage_a_bytes = archive.read(
            "materials/BrandA/pla-basic/stage_A_parameters.json"
        )

    assert manifest["kind"] == "lumina_material_bundle"
    assert manifest["schema_version"] == "2.0"
    package = manifest["packages"][0]
    assert package["local_directory"] == "BrandA/pla-basic"
    assert package["display"]["brand"] == "BrandA"
    assert package["display"]["material_name"] == "PLA Basic"
    assert package["display"]["estimated_rgb"] == [20, 120, 220]
    file_hashes = {item["path"]: item["sha256"] for item in package["files"]}
    assert file_hashes["materials/BrandA/pla-basic/material.json"] == (
        hashlib.sha256(material_bytes).hexdigest()
    )
    assert file_hashes["materials/BrandA/pla-basic/stage_A_parameters.json"] == (
        hashlib.sha256(stage_a_bytes).hexdigest()
    )


def test_validate_material_bundle_archive_rejects_tampered_file(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    _write_updatable_material_archive(
        materials_root,
        "BrandA/pla-basic",
        material_name="PLA Basic",
        brand="BrandA",
    )
    zip_output = tmp_path / "materials_export.zip"
    export_saved_stage_a_material_archives(
        directory_names=["BrandA/pla-basic"],
        materials_dir=str(materials_root),
        output_path=str(zip_output),
    )
    tampered_output = tmp_path / "materials_export_tampered.zip"
    with zipfile.ZipFile(zip_output, "r") as source:
        with zipfile.ZipFile(tampered_output, "w", compression=zipfile.ZIP_DEFLATED) as target:
            for member in source.infolist():
                if member.filename == "materials/BrandA/pla-basic/material.json":
                    target.writestr(
                        member,
                        b'{"brand":"BrandA","material_name":"Tampered"}',
                    )
                else:
                    target.writestr(member, source.read(member.filename))

    with pytest.raises(ValueError, match="mismatch"):
        validate_material_bundle_archive(archive_path=str(tampered_output))


def test_export_saved_stage_a_material_archives_keeps_material_id_stable_across_revisions(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "BrandA" / "pla-basic"
    material_dir.mkdir(parents=True)
    (material_dir / "material.json").write_text(
        json.dumps(
            {
                "brand": "BrandA",
                "material_name": "PLA Basic",
                "stage_a_params_file": "stage_A_parameters.json",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    stage_a_path = material_dir / "stage_A_parameters.json"
    first_zip = tmp_path / "materials_export_first.zip"
    second_zip = tmp_path / "materials_export_second.zip"

    stage_a_path.write_text(
        json.dumps({"parameters": {"revision": 1}}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    export_saved_stage_a_material_archives(
        directory_names=["BrandA/pla-basic"],
        materials_dir=str(materials_root),
        output_path=str(first_zip),
    )
    stage_a_path.write_text(
        json.dumps({"parameters": {"revision": 2}}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    export_saved_stage_a_material_archives(
        directory_names=["BrandA/pla-basic"],
        materials_dir=str(materials_root),
        output_path=str(second_zip),
    )

    with zipfile.ZipFile(first_zip, "r") as archive:
        first_package = json.loads(
            archive.read("lumina_material_bundle.json").decode("utf-8")
        )["packages"][0]
    with zipfile.ZipFile(second_zip, "r") as archive:
        second_package = json.loads(
            archive.read("lumina_material_bundle.json").decode("utf-8")
        )["packages"][0]

    assert second_package["material_id"] == first_package["material_id"]
    assert second_package["revision_id"] != first_package["revision_id"]
    assert second_package["content_hash"] != first_package["content_hash"]


def test_import_saved_stage_a_material_archives_copies_materials_and_renames_collisions(
    tmp_path: Path,
) -> None:
    exported_zip = tmp_path / "materials_import.zip"
    with zipfile.ZipFile(exported_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "lumina_material_export.json",
            json.dumps(
                {
                    "schema_version": "1.0",
                    "kind": "lumina_material_export",
                    "directory_names": ["BrandA/pla-basic"],
                    "material_count": 1,
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        archive.writestr(
            "materials/BrandA/pla-basic/material.json",
            json.dumps(
                {
                    "material_name": "PLA Basic Imported",
                    "created_at": "2026-04-16T10:00:00Z",
                    "updated_at": "2026-04-16T11:00:00Z",
                    "stage_a_params_file": "stage_A_parameters.json",
                    "verification_count": 4,
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        archive.writestr(
            "materials/BrandA/pla-basic/stage_A_parameters.json",
            json.dumps(
                _minimal_solver_stage_a_payload("PLA Basic Imported"),
                ensure_ascii=False,
                indent=2,
            ),
        )

    materials_root = tmp_path / "materials"
    existing_dir = materials_root / "BrandA" / "pla-basic"
    existing_dir.mkdir(parents=True)
    (existing_dir / "material.json").write_text("{}", encoding="utf-8")
    (existing_dir / "stage_A_parameters.json").write_text("{}", encoding="utf-8")

    result = import_saved_stage_a_material_archives(
        archive_path=str(exported_zip),
        materials_dir=str(materials_root),
    )

    assert len(result.imported_materials) == 1
    imported_item = result.imported_materials[0]
    assert imported_item["material_name"] == "PLA Basic Imported"
    assert imported_item["directory_name"].startswith("BrandA/pla-basic_")
    imported_dir = materials_root / Path(imported_item["directory_name"])
    assert imported_dir.exists() is True
    assert (imported_dir / "material.json").exists() is True
    assert (imported_dir / "stage_A_parameters.json").exists() is True


def test_import_saved_stage_a_material_archives_rejects_stage_a_without_solver_parameters(
    tmp_path: Path,
) -> None:
    exported_zip = tmp_path / "materials_import_bad_stage_a.zip"
    with zipfile.ZipFile(exported_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "lumina_material_export.json",
            json.dumps(
                {
                    "schema_version": "1.0",
                    "kind": "lumina_material_export",
                    "directory_names": ["BrandA/pla-basic"],
                    "material_count": 1,
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        archive.writestr(
            "materials/BrandA/pla-basic/material.json",
            json.dumps(
                {
                    "material_name": "PLA Basic Imported",
                    "stage_a_params_file": "stage_A_parameters.json",
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        archive.writestr(
            "materials/BrandA/pla-basic/stage_A_parameters.json",
            json.dumps({"parameters": {}}, ensure_ascii=False, indent=2),
        )
    materials_root = tmp_path / "materials"

    with pytest.raises(ValueError) as exc_info:
        import_saved_stage_a_material_archives(
            archive_path=str(exported_zip),
            materials_dir=str(materials_root),
        )

    message = str(exc_info.value)
    assert "cannot be used by the material solver" in message
    assert "parameters.channels[0]" in message
    assert str(tmp_path) not in message
    assert (materials_root / "BrandA" / "pla-basic").exists() is False
    assert (materials_root / "_sync" / "index.json").exists() is False


def test_import_saved_stage_a_material_archives_accepts_v2_bundle_and_writes_sync_index(
    tmp_path: Path,
) -> None:
    exported_zip = tmp_path / "materials_import_v2.zip"
    material_payload = json.dumps(
        {
            "brand": "BrandA",
            "material_name": "PLA Basic Imported",
            "stage_a_params_file": "stage_A_parameters.json",
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    stage_a_payload = _minimal_solver_stage_a_bytes("PLA Basic Imported")
    material_hash = hashlib.sha256(material_payload).hexdigest()
    stage_a_hash = hashlib.sha256(stage_a_payload).hexdigest()
    content_hash = hashlib.sha256(
        f"material.json:{material_hash}\nstage_A_parameters.json:{stage_a_hash}".encode(
            "utf-8"
        )
    ).hexdigest()
    with zipfile.ZipFile(exported_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("materials/BrandA/pla-basic/material.json", material_payload)
        archive.writestr(
            "materials/BrandA/pla-basic/stage_A_parameters.json",
            stage_a_payload,
        )
        archive.writestr(
            "lumina_material_bundle.json",
            json.dumps(
                {
                    "kind": "lumina_material_bundle",
                    "schema_version": "2.0",
                    "exported_at": "2026-06-08T00:00:00Z",
                    "packages": [
                        {
                            "material_id": "mat_test123",
                            "revision_id": "rev_test123",
                            "content_hash": f"sha256:{content_hash}",
                            "channel": "team",
                            "visibility": "team",
                            "local_directory": "BrandA/pla-basic",
                            "display": {
                                "brand": "BrandA",
                                "material_name": "PLA Basic Imported",
                            },
                            "files": [
                                {
                                    "path": "materials/BrandA/pla-basic/material.json",
                                    "role": "material_archive",
                                    "sha256": material_hash,
                                    "bytes": len(material_payload),
                                    "required": True,
                                },
                                {
                                    "path": (
                                        "materials/BrandA/pla-basic/"
                                        "stage_A_parameters.json"
                                    ),
                                    "role": "stage_a_parameters",
                                    "sha256": stage_a_hash,
                                    "bytes": len(stage_a_payload),
                                    "required": True,
                                },
                            ],
                        }
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
        )

    materials_root = tmp_path / "materials"
    result = import_saved_stage_a_material_archives(
        archive_path=str(exported_zip),
        materials_dir=str(materials_root),
    )

    assert len(result.imported_materials) == 1
    assert result.imported_materials[0]["directory_name"] == "BrandA/pla-basic"
    index = json.loads((materials_root / "_sync" / "index.json").read_text("utf-8"))
    installed = index["installed"]["mat_test123"]
    assert installed["revision_id"] == "rev_test123"
    assert installed["content_hash"] == f"sha256:{content_hash}"
    assert installed["channel"] == "team"
    assert installed["local_directory"] == "BrandA/pla-basic"

    shutil.copytree(materials_root / "BrandA/pla-basic", materials_root / "local-copy")
    backup = export_saved_stage_a_material_archives(
        directory_names=["BrandA/pla-basic", "local-copy"],
        materials_dir=str(materials_root),
        output_path=str(tmp_path / "backup.zip"),
    )
    registered, unregistered = validate_material_bundle_archive(archive_path=backup.archive_path)["packages"]
    assert (registered["material_id"], registered["revision_id"]) == ("mat_test123", "rev_test123")
    assert unregistered["content_hash"] == registered["content_hash"]
    local_seed = b"local-copy\nPLA Basic Imported"
    assert unregistered["material_id"] == f"mat_{hashlib.sha256(local_seed).hexdigest()[:26]}"


def test_import_saved_stage_a_material_archives_rejects_v2_bundle_without_solver_parameters(
    tmp_path: Path,
) -> None:
    exported_zip = tmp_path / "materials_import_v2_bad_stage_a.zip"
    material_payload = json.dumps(
        {
            "brand": "BrandA",
            "material_name": "PLA Basic Imported",
            "stage_a_params_file": "stage_A_parameters.json",
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    stage_a_payload = json.dumps(
        {"parameters": {}},
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    material_hash = hashlib.sha256(material_payload).hexdigest()
    stage_a_hash = hashlib.sha256(stage_a_payload).hexdigest()
    content_hash = hashlib.sha256(
        f"material.json:{material_hash}\nstage_A_parameters.json:{stage_a_hash}".encode(
            "utf-8"
        )
    ).hexdigest()
    with zipfile.ZipFile(exported_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("materials/BrandA/pla-basic/material.json", material_payload)
        archive.writestr(
            "materials/BrandA/pla-basic/stage_A_parameters.json",
            stage_a_payload,
        )
        archive.writestr(
            "lumina_material_bundle.json",
            json.dumps(
                {
                    "kind": "lumina_material_bundle",
                    "schema_version": "2.0",
                    "packages": [
                        {
                            "material_id": "mat_bad_stage_a",
                            "revision_id": "rev_bad_stage_a",
                            "content_hash": f"sha256:{content_hash}",
                            "channel": "team",
                            "visibility": "team",
                            "local_directory": "BrandA/pla-basic",
                            "display": {"material_name": "PLA Basic Imported"},
                            "files": [
                                {
                                    "path": "materials/BrandA/pla-basic/material.json",
                                    "role": "material_archive",
                                    "sha256": material_hash,
                                    "bytes": len(material_payload),
                                    "required": True,
                                },
                                {
                                    "path": (
                                        "materials/BrandA/pla-basic/"
                                        "stage_A_parameters.json"
                                    ),
                                    "role": "stage_a_parameters",
                                    "sha256": stage_a_hash,
                                    "bytes": len(stage_a_payload),
                                    "required": True,
                                },
                            ],
                        }
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
    materials_root = tmp_path / "materials"

    with pytest.raises(ValueError) as exc_info:
        import_saved_stage_a_material_archives(
            archive_path=str(exported_zip),
            materials_dir=str(materials_root),
        )

    message = str(exc_info.value)
    assert "cannot be used by the material solver" in message
    assert "hash mismatch" not in message
    assert str(tmp_path) not in message
    assert (materials_root / "BrandA" / "pla-basic").exists() is False
    assert (materials_root / "_sync" / "index.json").exists() is False


def test_material_sync_status_reports_matching_local_material_without_sync_index(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    material_dir = materials_root / "BrandA" / "pla-basic"
    material_dir.mkdir(parents=True)
    (material_dir / "material.json").write_text(
        json.dumps(
            {
                "brand": "BrandA",
                "material_name": "PLA Basic",
                "stage_a_params_file": "stage_A_parameters.json",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (material_dir / "stage_A_parameters.json").write_text(
        json.dumps({"parameters": {"revision": 1}}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    exported_zip = tmp_path / "materials_export.zip"
    export_saved_stage_a_material_archives(
        directory_names=["BrandA/pla-basic"],
        materials_dir=str(materials_root),
        output_path=str(exported_zip),
    )
    with zipfile.ZipFile(exported_zip, "r") as archive:
        package = json.loads(
            archive.read("lumina_material_bundle.json").decode("utf-8")
        )["packages"][0]

    status = material_sync.get_material_sync_status(materials_dir=str(materials_root))

    assert status["index_state"] == "missing"
    assert status["installed_count"] == 1
    entry = status["installed"][0]
    assert entry["source"] == "local"
    assert entry["material_id"] == package["material_id"]
    assert entry["revision_id"] == package["revision_id"]
    assert entry["content_hash"] == package["content_hash"]
    assert entry["local_directory"] == "BrandA/pla-basic"
    assert entry["display_brand"] == "BrandA"
    assert entry["display_name"] == "PLA Basic"
    assert entry["local_exists"] is True
    assert entry["material_file_exists"] is True
    assert entry["available_revisions"] == [package["revision_id"]]


def test_material_sync_status_count_excludes_missing_index_entries(
    tmp_path: Path,
) -> None:
    materials_root = tmp_path / "materials"
    sync_dir = materials_root / "_sync"
    sync_dir.mkdir(parents=True)
    (sync_dir / "index.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "last_sync_at": "2026-06-08T00:00:00Z",
                "registries": {},
                "installed": {
                    "mat_missing": {
                        "revision_id": "rev_missing",
                        "content_hash": "sha256:missing",
                        "channel": "official",
                        "source": "package",
                        "local_directory": "BrandA/missing-material",
                        "display_brand": "BrandA",
                        "display_name": "Missing Material",
                    }
                },
                "revisions": {
                    "mat_missing": {
                        "rev_missing": {
                            "revision_id": "rev_missing",
                            "content_hash": "sha256:missing",
                            "local_directory": "BrandA/missing-material",
                        }
                    }
                },
                "local_overrides": {},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    status = material_sync.get_material_sync_status(materials_dir=str(materials_root))

    assert status["index_state"] == "ready"
    assert status["installed_count"] == 0
    assert len(status["installed"]) == 1
    assert status["installed"][0]["local_exists"] is False
    assert status["installed"][0]["material_file_exists"] is False


def test_material_sync_status_reuses_cached_local_signature_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    materials_root = tmp_path / "materials"
    materials_root.mkdir()
    calls = 0

    def fake_local_entries(_target_root: Path, _directories: list[Path]) -> list[dict[str, Any]]:
        nonlocal calls
        calls += 1
        return [
            {
                "material_id": "mat_local",
                "revision_id": "rev_local",
                "content_hash": "sha256:local",
                "channel": "local",
                "source": "local",
                "local_directory": "BrandA/pla-basic",
                "display_brand": "BrandA",
                "display_name": "PLA Basic",
                "installed_at": None,
                "updated_at": None,
                "local_exists": True,
                "material_file_exists": True,
                "available_revisions": ["rev_local"],
            }
        ]

    monkeypatch.setattr(
        material_sync,
        "_local_material_sync_entries",
        fake_local_entries,
    )

    first_status = material_sync.get_material_sync_status(
        materials_dir=str(materials_root),
    )
    second_status = material_sync.get_material_sync_status(
        materials_dir=str(materials_root),
    )

    assert calls == 1
    assert first_status["installed"] == second_status["installed"]


def test_material_sync_status_cache_invalidates_after_index_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    materials_root = tmp_path / "materials"
    materials_root.mkdir()
    calls = 0

    def fake_local_entries(_target_root: Path, _directories: list[Path]) -> list[dict[str, Any]]:
        nonlocal calls
        calls += 1
        return [
            {
                "material_id": "mat_local",
                "revision_id": f"rev_local_{calls}",
                "content_hash": f"sha256:local{calls}",
                "channel": "local",
                "source": "local",
                "local_directory": "BrandA/pla-basic",
                "display_brand": "BrandA",
                "display_name": f"PLA Basic {calls}",
                "installed_at": None,
                "updated_at": None,
                "local_exists": True,
                "material_file_exists": True,
                "available_revisions": [f"rev_local_{calls}"],
            }
        ]

    monkeypatch.setattr(
        material_sync,
        "_local_material_sync_entries",
        fake_local_entries,
    )

    first_status = material_sync.get_material_sync_status(
        materials_dir=str(materials_root),
    )
    material_sync._write_material_sync_index(
        materials_root,
        {
            "schema_version": "1.0",
            "last_sync_at": "2026-06-09T00:00:00Z",
            "registries": {},
            "installed": {},
            "revisions": {},
            "local_overrides": {},
        },
    )
    second_status = material_sync.get_material_sync_status(
        materials_dir=str(materials_root),
    )

    assert calls == 2
    assert first_status["installed"][0]["display_name"] == "PLA Basic 1"
    assert second_status["installed"][0]["display_name"] == "PLA Basic 2"
    assert second_status["index_state"] == "ready"
    assert second_status["last_sync_at"] == "2026-06-09T00:00:00Z"


def test_import_saved_stage_a_material_archives_v2_ignores_undeclared_local_only_files(
    tmp_path: Path,
) -> None:
    exported_zip = tmp_path / "materials_import_v2_extra_files.zip"
    material_payload = json.dumps(
        {
            "brand": "BrandA",
            "material_name": "PLA Basic Imported",
            "stage_a_params_file": "stage_A_parameters.json",
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    stage_a_payload = _minimal_solver_stage_a_bytes("PLA Basic Imported")
    material_hash = hashlib.sha256(material_payload).hexdigest()
    stage_a_hash = hashlib.sha256(stage_a_payload).hexdigest()
    content_hash = hashlib.sha256(
        f"material.json:{material_hash}\nstage_A_parameters.json:{stage_a_hash}".encode(
            "utf-8"
        )
    ).hexdigest()
    with zipfile.ZipFile(exported_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("materials/BrandA/pla-basic/material.json", material_payload)
        archive.writestr(
            "materials/BrandA/pla-basic/stage_A_parameters.json",
            stage_a_payload,
        )
        archive.writestr("materials/BrandA/pla-basic/usage_stats.json", b"{}")
        archive.writestr("materials/BrandA/pla-basic/_solver_cache/cache.npz", b"cache")
        archive.writestr(
            "lumina_material_bundle.json",
            json.dumps(
                {
                    "kind": "lumina_material_bundle",
                    "schema_version": "2.0",
                    "packages": [
                        {
                            "material_id": "mat_test_extra",
                            "revision_id": "rev_test_extra",
                            "content_hash": f"sha256:{content_hash}",
                            "channel": "team",
                            "visibility": "team",
                            "local_directory": "BrandA/pla-basic",
                            "display": {
                                "brand": "BrandA",
                                "material_name": "PLA Basic Imported",
                            },
                            "files": [
                                {
                                    "path": "materials/BrandA/pla-basic/material.json",
                                    "role": "material_archive",
                                    "sha256": material_hash,
                                    "bytes": len(material_payload),
                                    "required": True,
                                },
                                {
                                    "path": (
                                        "materials/BrandA/pla-basic/"
                                        "stage_A_parameters.json"
                                    ),
                                    "role": "stage_a_parameters",
                                    "sha256": stage_a_hash,
                                    "bytes": len(stage_a_payload),
                                    "required": True,
                                },
                            ],
                        }
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
        )

    materials_root = tmp_path / "materials"
    result = import_saved_stage_a_material_archives(
        archive_path=str(exported_zip),
        materials_dir=str(materials_root),
    )

    imported_dir = materials_root / Path(result.imported_materials[0]["directory_name"])
    assert (imported_dir / "material.json").exists() is True
    assert (imported_dir / "stage_A_parameters.json").exists() is True
    assert (imported_dir / "usage_stats.json").exists() is False
    assert (imported_dir / "_solver_cache" / "cache.npz").exists() is False


def test_import_saved_stage_a_material_archives_rejects_v2_hash_mismatch(
    tmp_path: Path,
) -> None:
    exported_zip = tmp_path / "materials_import_v2_tampered.zip"
    material_payload = json.dumps(
        {
            "brand": "BrandA",
            "material_name": "PLA Basic Imported",
            "stage_a_params_file": "stage_A_parameters.json",
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    stage_a_payload = json.dumps(
        {"parameters": {}},
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    stage_a_hash = hashlib.sha256(stage_a_payload).hexdigest()
    wrong_material_hash = "0" * 64
    content_hash = hashlib.sha256(
        f"material.json:{wrong_material_hash}\nstage_A_parameters.json:{stage_a_hash}".encode(
            "utf-8"
        )
    ).hexdigest()
    with zipfile.ZipFile(exported_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("materials/BrandA/pla-basic/material.json", material_payload)
        archive.writestr(
            "materials/BrandA/pla-basic/stage_A_parameters.json",
            stage_a_payload,
        )
        archive.writestr(
            "lumina_material_bundle.json",
            json.dumps(
                {
                    "kind": "lumina_material_bundle",
                    "schema_version": "2.0",
                    "packages": [
                        {
                            "material_id": "mat_tampered",
                            "revision_id": "rev_tampered",
                            "content_hash": f"sha256:{content_hash}",
                            "channel": "team",
                            "visibility": "team",
                            "local_directory": "BrandA/pla-basic",
                            "display": {
                                "brand": "BrandA",
                                "material_name": "PLA Basic Imported",
                            },
                            "files": [
                                {
                                    "path": "materials/BrandA/pla-basic/material.json",
                                    "role": "material_archive",
                                    "sha256": wrong_material_hash,
                                    "bytes": len(material_payload),
                                    "required": True,
                                },
                                {
                                    "path": (
                                        "materials/BrandA/pla-basic/"
                                        "stage_A_parameters.json"
                                    ),
                                    "role": "stage_a_parameters",
                                    "sha256": stage_a_hash,
                                    "bytes": len(stage_a_payload),
                                    "required": True,
                                },
                            ],
                        }
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
        )

    materials_root = tmp_path / "materials"
    with pytest.raises(ValueError, match="hash mismatch"):
        import_saved_stage_a_material_archives(
            archive_path=str(exported_zip),
            materials_dir=str(materials_root),
        )

    assert (materials_root / "BrandA" / "pla-basic").exists() is False
    assert (materials_root / "_sync" / "index.json").exists() is False


def test_import_saved_stage_a_material_archives_rejects_v2_role_path_mismatch(
    tmp_path: Path,
) -> None:
    exported_zip = tmp_path / "materials_import_v2_role_mismatch.zip"
    material_payload = json.dumps(
        {
            "brand": "BrandA",
            "material_name": "PLA Basic Imported",
            "stage_a_params_file": "stage_A_parameters.json",
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    sidecar_payload = b'{"not":"material archive"}'
    stage_a_payload = json.dumps(
        {"parameters": {}},
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    sidecar_hash = hashlib.sha256(sidecar_payload).hexdigest()
    stage_a_hash = hashlib.sha256(stage_a_payload).hexdigest()
    content_hash = hashlib.sha256(
        f"material.json:{sidecar_hash}\nstage_A_parameters.json:{stage_a_hash}".encode(
            "utf-8"
        )
    ).hexdigest()
    with zipfile.ZipFile(exported_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("materials/BrandA/pla-basic/material.json", material_payload)
        archive.writestr("materials/BrandA/pla-basic/sidecar.json", sidecar_payload)
        archive.writestr(
            "materials/BrandA/pla-basic/stage_A_parameters.json",
            stage_a_payload,
        )
        archive.writestr(
            "lumina_material_bundle.json",
            json.dumps(
                {
                    "kind": "lumina_material_bundle",
                    "schema_version": "2.0",
                    "packages": [
                        {
                            "material_id": "mat_role_mismatch",
                            "revision_id": "rev_role_mismatch",
                            "content_hash": f"sha256:{content_hash}",
                            "channel": "team",
                            "visibility": "team",
                            "local_directory": "BrandA/pla-basic",
                            "display": {
                                "brand": "BrandA",
                                "material_name": "PLA Basic Imported",
                            },
                            "files": [
                                {
                                    "path": "materials/BrandA/pla-basic/sidecar.json",
                                    "role": "material_archive",
                                    "sha256": sidecar_hash,
                                    "bytes": len(sidecar_payload),
                                    "required": True,
                                },
                                {
                                    "path": (
                                        "materials/BrandA/pla-basic/"
                                        "stage_A_parameters.json"
                                    ),
                                    "role": "stage_a_parameters",
                                    "sha256": stage_a_hash,
                                    "bytes": len(stage_a_payload),
                                    "required": True,
                                },
                            ],
                        }
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
        )

    materials_root = tmp_path / "materials"
    with pytest.raises(ValueError, match="material_archive role"):
        import_saved_stage_a_material_archives(
            archive_path=str(exported_zip),
            materials_dir=str(materials_root),
        )

    assert (materials_root / "BrandA" / "pla-basic").exists() is False
    assert (materials_root / "_sync" / "index.json").exists() is False


def test_import_saved_stage_a_material_archives_rejects_v2_stage_a_role_path_mismatch(
    tmp_path: Path,
) -> None:
    exported_zip = tmp_path / "materials_import_v2_stage_role_mismatch.zip"
    material_payload = json.dumps(
        {
            "brand": "BrandA",
            "material_name": "PLA Basic Imported",
            "stage_a_params_file": "stage_A_parameters.json",
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    stage_a_payload = json.dumps(
        {"parameters": {}},
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    sidecar_payload = b'{"not":"stage a parameters"}'
    material_hash = hashlib.sha256(material_payload).hexdigest()
    sidecar_hash = hashlib.sha256(sidecar_payload).hexdigest()
    content_hash = hashlib.sha256(
        f"material.json:{material_hash}\nsidecar.json:{sidecar_hash}".encode(
            "utf-8"
        )
    ).hexdigest()
    with zipfile.ZipFile(exported_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("materials/BrandA/pla-basic/material.json", material_payload)
        archive.writestr(
            "materials/BrandA/pla-basic/stage_A_parameters.json",
            stage_a_payload,
        )
        archive.writestr("materials/BrandA/pla-basic/sidecar.json", sidecar_payload)
        archive.writestr(
            "lumina_material_bundle.json",
            json.dumps(
                {
                    "kind": "lumina_material_bundle",
                    "schema_version": "2.0",
                    "packages": [
                        {
                            "material_id": "mat_stage_role_mismatch",
                            "revision_id": "rev_stage_role_mismatch",
                            "content_hash": f"sha256:{content_hash}",
                            "channel": "team",
                            "visibility": "team",
                            "local_directory": "BrandA/pla-basic",
                            "display": {
                                "brand": "BrandA",
                                "material_name": "PLA Basic Imported",
                            },
                            "files": [
                                {
                                    "path": "materials/BrandA/pla-basic/material.json",
                                    "role": "material_archive",
                                    "sha256": material_hash,
                                    "bytes": len(material_payload),
                                    "required": True,
                                },
                                {
                                    "path": "materials/BrandA/pla-basic/sidecar.json",
                                    "role": "stage_a_parameters",
                                    "sha256": sidecar_hash,
                                    "bytes": len(sidecar_payload),
                                    "required": True,
                                },
                            ],
                        }
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
        )

    materials_root = tmp_path / "materials"
    with pytest.raises(ValueError, match="stage_a_parameters role"):
        import_saved_stage_a_material_archives(
            archive_path=str(exported_zip),
            materials_dir=str(materials_root),
        )

    assert (materials_root / "BrandA" / "pla-basic").exists() is False
    assert (materials_root / "_sync" / "index.json").exists() is False


def test_import_saved_stage_a_material_archives_rejects_v2_duplicate_required_roles(
    tmp_path: Path,
) -> None:
    exported_zip = tmp_path / "materials_import_v2_duplicate_role.zip"
    material_payload = json.dumps(
        {
            "brand": "BrandA",
            "material_name": "PLA Basic Imported",
            "stage_a_params_file": "stage_A_parameters.json",
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    stage_a_payload = json.dumps(
        {"parameters": {}},
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    sidecar_payload = b'{"duplicate":"material role"}'
    material_hash = hashlib.sha256(material_payload).hexdigest()
    stage_a_hash = hashlib.sha256(stage_a_payload).hexdigest()
    sidecar_hash = hashlib.sha256(sidecar_payload).hexdigest()
    content_hash = hashlib.sha256(
        f"material.json:{material_hash}\nstage_A_parameters.json:{stage_a_hash}".encode(
            "utf-8"
        )
    ).hexdigest()
    with zipfile.ZipFile(exported_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("materials/BrandA/pla-basic/material.json", material_payload)
        archive.writestr(
            "materials/BrandA/pla-basic/stage_A_parameters.json",
            stage_a_payload,
        )
        archive.writestr("materials/BrandA/pla-basic/sidecar.json", sidecar_payload)
        archive.writestr(
            "lumina_material_bundle.json",
            json.dumps(
                {
                    "kind": "lumina_material_bundle",
                    "schema_version": "2.0",
                    "packages": [
                        {
                            "material_id": "mat_duplicate_role",
                            "revision_id": "rev_duplicate_role",
                            "content_hash": f"sha256:{content_hash}",
                            "channel": "team",
                            "visibility": "team",
                            "local_directory": "BrandA/pla-basic",
                            "display": {
                                "brand": "BrandA",
                                "material_name": "PLA Basic Imported",
                            },
                            "files": [
                                {
                                    "path": "materials/BrandA/pla-basic/material.json",
                                    "role": "material_archive",
                                    "sha256": material_hash,
                                    "bytes": len(material_payload),
                                    "required": True,
                                },
                                {
                                    "path": "materials/BrandA/pla-basic/sidecar.json",
                                    "role": "material_archive",
                                    "sha256": sidecar_hash,
                                    "bytes": len(sidecar_payload),
                                    "required": True,
                                },
                                {
                                    "path": (
                                        "materials/BrandA/pla-basic/"
                                        "stage_A_parameters.json"
                                    ),
                                    "role": "stage_a_parameters",
                                    "sha256": stage_a_hash,
                                    "bytes": len(stage_a_payload),
                                    "required": True,
                                },
                            ],
                        }
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
        )

    materials_root = tmp_path / "materials"
    with pytest.raises(ValueError, match="duplicate required role"):
        import_saved_stage_a_material_archives(
            archive_path=str(exported_zip),
            materials_dir=str(materials_root),
        )

    assert (materials_root / "BrandA" / "pla-basic").exists() is False
    assert (materials_root / "_sync" / "index.json").exists() is False


def test_import_saved_stage_a_material_archives_rejects_v2_drive_relative_manifest_path(
    tmp_path: Path,
) -> None:
    exported_zip = tmp_path / "materials_import_v2_drive_relative.zip"
    with zipfile.ZipFile(exported_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "lumina_material_bundle.json",
            json.dumps(
                {
                    "kind": "lumina_material_bundle",
                    "schema_version": "2.0",
                    "packages": [
                        {
                            "material_id": "mat_drive_relative",
                            "revision_id": "rev_drive_relative",
                            "content_hash": "sha256:unused",
                            "channel": "team",
                            "visibility": "team",
                            "local_directory": "BrandA/pla-basic",
                            "display": {
                                "brand": "BrandA",
                                "material_name": "PLA Basic Imported",
                            },
                            "files": [
                                {
                                    "path": "C:material.json",
                                    "role": "material_archive",
                                    "sha256": "0" * 64,
                                    "bytes": 1,
                                    "required": True,
                                },
                                {
                                    "path": (
                                        "materials/BrandA/pla-basic/"
                                        "stage_A_parameters.json"
                                    ),
                                    "role": "stage_a_parameters",
                                    "sha256": "0" * 64,
                                    "bytes": 1,
                                    "required": True,
                                },
                            ],
                        }
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
        )

    materials_root = tmp_path / "materials"
    with pytest.raises(ValueError, match="Unsafe material bundle file path"):
        import_saved_stage_a_material_archives(
            archive_path=str(exported_zip),
            materials_dir=str(materials_root),
        )

    assert materials_root.exists() is True
    assert (materials_root / "BrandA" / "pla-basic").exists() is False
    assert (materials_root / "_sync" / "index.json").exists() is False


def test_import_saved_stage_a_material_archives_rejects_drive_relative_zip_member(
    tmp_path: Path,
) -> None:
    exported_zip = tmp_path / "materials_import_drive_relative_member.zip"
    with zipfile.ZipFile(exported_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("C:evil.txt", "x")

    materials_root = tmp_path / "materials"
    with pytest.raises(ValueError, match="Unsafe zip entry"):
        import_saved_stage_a_material_archives(
            archive_path=str(exported_zip),
            materials_dir=str(materials_root),
        )

    assert (materials_root / "evil.txt").exists() is False


def test_material_bundle_manifest_rejects_windows_drive_relative_path_under_posix_semantics(
    monkeypatch,
) -> None:
    monkeypatch.setattr(material_package, "Path", PurePosixPath)

    with pytest.raises(ValueError, match="Unsafe material bundle file path"):
        material_package._safe_manifest_relative_path("C:material.json")


@pytest.mark.parametrize("wrapper", ["", "package/"])
@pytest.mark.parametrize("legacy_manifest", [False, True])
def test_material_archive_round_trip_preserves_materials_named_parent(
    tmp_path: Path, wrapper: str, legacy_manifest: bool,
) -> None:
    source_root = tmp_path / "source"
    directory_name = "materials/PLA Yellow"
    archive_path, stage_a_path = _write_updatable_material_archive(
        source_root, directory_name, material_name="PLA Yellow",
    )
    stage_a_path.write_text(
        json.dumps(_minimal_solver_stage_a_payload("PLA Yellow")), encoding="utf-8",
    )
    exported = tmp_path / "export.zip"
    export_saved_stage_a_material_archives(
        directory_names=[directory_name],
        materials_dir=str(source_root),
        output_path=str(exported),
    )
    # A material may itself have a parent named "materials". The outer
    # materials directory still belongs to the archive format, not its name.
    imported_zip = tmp_path / "import.zip"
    with zipfile.ZipFile(exported) as source, zipfile.ZipFile(imported_zip, "w") as target:
        for name in source.namelist():
            if legacy_manifest and name == "lumina_material_bundle.json":
                continue
            target.writestr(wrapper + name, source.read(name))
    target_root = tmp_path / "target"
    result = import_saved_stage_a_material_archives(
        archive_path=str(imported_zip), materials_dir=str(target_root),
    )

    assert len(result.imported_materials) == 1
    restored = target_root / directory_name
    assert (restored / "material.json").read_bytes() == archive_path.read_bytes()
    assert (restored / "stage_A_parameters.json").read_bytes() == stage_a_path.read_bytes()
    if not legacy_manifest:
        manifest = validate_material_bundle_archive(archive_path=str(imported_zip))
        package = manifest["packages"][0]
        repeated = import_saved_stage_a_material_archives(
            archive_path=str(imported_zip), materials_dir=str(target_root),
            selected_material_id=package["material_id"],
            selected_revision_id=package["revision_id"],
        )
        assert repeated.imported_materials == []


def test_import_saved_stage_a_material_archives_skips_same_v2_revision(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "source_materials"
    material_dir = source_root / "BrandA" / "pla-basic"
    material_dir.mkdir(parents=True)
    (material_dir / "material.json").write_text(
        json.dumps(
            {
                "brand": "BrandA",
                "material_name": "PLA Basic",
                "stage_a_params_file": "stage_A_parameters.json",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (material_dir / "stage_A_parameters.json").write_text(
        json.dumps(
            _minimal_solver_stage_a_payload("PLA Basic"),
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    exported_zip = tmp_path / "materials_export_v2.zip"
    export_saved_stage_a_material_archives(
        directory_names=["BrandA/pla-basic"],
        materials_dir=str(source_root),
        output_path=str(exported_zip),
    )
    target_root = tmp_path / "target_materials"

    first = import_saved_stage_a_material_archives(
        archive_path=str(exported_zip),
        materials_dir=str(target_root),
    )
    second = import_saved_stage_a_material_archives(
        archive_path=str(exported_zip),
        materials_dir=str(target_root),
    )

    assert len(first.imported_materials) == 1
    assert second.imported_materials == []
    material_json_paths = list(target_root.rglob("material.json"))
    assert len(material_json_paths) == 1
    index = json.loads((target_root / "_sync" / "index.json").read_text("utf-8"))
    installed_entries = list(index["installed"].values())
    assert len(installed_entries) == 1
    assert installed_entries[0]["local_directory"] == "BrandA/pla-basic"


def test_gradient_card_material_export_route_returns_download_url(
    monkeypatch,
    tmp_path: Path,
) -> None:
    client, _, registry = _client_with_state()
    exported_zip = tmp_path / "exported-materials.zip"
    exported_zip.write_bytes(b"zip")

    monkeypatch.setattr(
        "api.routers.single_stage.export_saved_stage_a_material_archives",
        lambda directory_names: MaterialArchiveExportResult(
            archive_path=str(exported_zip),
            download_filename="materials.zip",
            exported_directory_names=list(directory_names),
        ),
    )

    response = client.post(
        "/api/extractor/gradient-card-materials/export",
        json={"directory_names": ["pla-basic", "brand-a/pla-plus"]},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["filename"] == "materials.zip"
    assert body["download_url"].startswith("/api/files/")
    assert body["exported_directory_names"] == ["pla-basic", "brand-a/pla-plus"]
    resolved = registry.resolve(body["download_url"].split("/")[-1])
    assert resolved is not None
    assert resolved[0] == str(exported_zip)


def test_gradient_card_material_export_route_redacts_storage_errors(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, _, _ = _client_with_state()
    private_path = "/Users/min/private/export.zip"

    def _fail_export(*, directory_names: list[str]) -> MaterialArchiveExportResult:
        raise OSError(f"cannot write {private_path}")

    monkeypatch.setattr(
        "api.routers.single_stage.export_saved_stage_a_material_archives",
        _fail_export,
    )
    target_logger = logging.getLogger("lumina.api.routers.single_stage")
    target_logger.addHandler(caplog.handler)
    caplog.set_level(logging.ERROR, logger=target_logger.name)

    try:
        response = client.post(
            "/api/extractor/gradient-card-materials/export",
            json={"directory_names": ["pla-basic"]},
        )
    finally:
        target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert "cannot write" in response.text
    assert private_path in response.text
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None)
        == "extractor_export_gradient_card_materials_failed"
    ]
    assert len(records) == 1
    assert records[0].error_type == "OSError"
    assert private_path in records[0].error_message


def test_gradient_card_material_export_cleans_archive_when_registry_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    app = create_app()
    registry = _MaterialExportRegisterPathFailingRegistry()
    app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(
        app,
        raise_server_exceptions=False,
        base_url="http://localhost:8000",
    )
    exported_zip = tmp_path / "exported-materials.zip"
    exported_zip.write_bytes(b"zip")

    monkeypatch.setattr(
        "api.routers.single_stage.export_saved_stage_a_material_archives",
        lambda directory_names: MaterialArchiveExportResult(
            archive_path=str(exported_zip),
            download_filename="materials.zip",
            exported_directory_names=list(directory_names),
        ),
    )

    response = client.post(
        "/api/extractor/gradient-card-materials/export",
        json={"directory_names": ["pla-basic"]},
    )

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert "registry backend unavailable" in response.text
    assert registry.archive_path == str(exported_zip)
    assert not exported_zip.exists()


def test_gradient_card_material_import_route_imports_multiple_archives(
    monkeypatch,
) -> None:
    client, _, _ = _client_with_state()
    uploaded_paths = ["C:/tmp/material-a.zip", "C:/tmp/material-b.zip"]
    upload_index = {"value": 0}
    seen_import_paths: list[str] = []
    removed_paths: list[str] = []

    async def _fake_upload_to_tempfile(*args, **kwargs):
        index = upload_index["value"]
        upload_index["value"] += 1
        return uploaded_paths[index]

    def _fake_import_saved_stage_a_material_archives(*, archive_path: str):
        seen_import_paths.append(archive_path)
        suffix = "a" if archive_path.endswith("material-a.zip") else "b"
        return MaterialArchiveImportResult(
            imported_materials=[
                {
                    "material_name": f"PLA {suffix.upper()}",
                    "directory_name": f"pla-{suffix}",
                    "brand": None,
                    "archive_path": f"materials/pla-{suffix}/material.json",
                    "stage_a_params_path": f"materials/pla-{suffix}/stage_A_parameters.json",
                    "verification_count": 1,
                    "created_at": "2026-04-16T10:00:00Z",
                    "updated_at": "2026-04-16T10:00:00Z",
                }
            ]
        )

    monkeypatch.setattr(
        "api.routers.single_stage.upload_to_tempfile",
        _fake_upload_to_tempfile,
    )
    monkeypatch.setattr(
        "api.routers.single_stage.import_saved_stage_a_material_archives",
        _fake_import_saved_stage_a_material_archives,
    )
    monkeypatch.setattr(
        "api.routers.single_stage.os.remove",
        lambda path: removed_paths.append(path),
    )

    response = client.post(
        "/api/extractor/gradient-card-materials/import",
        files=[
            ("archives", ("materials-a.zip", b"zip-a", "application/zip")),
            ("archives", ("materials-b.zip", b"zip-b", "application/zip")),
        ],
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["imported_count"] == 2
    assert [item["directory_name"] for item in body["imported_materials"]] == [
        "pla-a",
        "pla-b",
    ]
    assert seen_import_paths == uploaded_paths
    assert removed_paths == uploaded_paths


@pytest.mark.parametrize(("manifest_format", "previous_import"), [
    ("v2", False), ("v2", True), ("v1", False), ("none", False),
])
def test_gradient_card_material_import_restores_legacy_internal_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manifest_format: str, previous_import: bool,
) -> None:
    from core import material_lut_provider

    source_root = tmp_path / "source"
    target_root = tmp_path / "target"
    legacy_name = "_sync/curation-backups/source-materials/White"
    for directory_name, name in [("Brand/Blue", "Blue"), (legacy_name, "White")]:
        _, parameters = _write_updatable_material_archive(
            source_root, directory_name, material_name=name, brand="Brand",
        )
        parameters.write_bytes(_minimal_solver_stage_a_bytes(name))
    exported = Path(export_saved_stage_a_material_archives(
        directory_names=["Brand/Blue", legacy_name], materials_dir=str(source_root),
        output_path=str(tmp_path / "legacy.zip"),
    ).archive_path)
    bundle_bytes = exported.read_bytes()
    if manifest_format != "v2":
        legacy_archive = io.BytesIO()
        with zipfile.ZipFile(exported) as source, zipfile.ZipFile(legacy_archive, "w") as target:
            for name in source.namelist():
                if name.startswith("materials/") or (
                    manifest_format == "v1" and name == "lumina_material_export.json"
                ):
                    target.writestr(name, source.read(name))
        bundle_bytes = legacy_archive.getvalue()

    if previous_import:
        installed_packages = []
        for package in validate_material_bundle_archive(archive_path=str(exported))["packages"]:
            old_directory = package["local_directory"]
            old_destination = target_root / old_directory
            shutil.copytree(source_root / old_directory, old_destination)
            installed_packages.append((package, old_destination))
        material_sync._record_material_sync_entries(
            target_root=target_root, installed_packages=installed_packages,
        )
        existing, parameters = _write_updatable_material_archive(
            target_root, "White", material_name="Existing White", brand="Brand",
        )
        parameters.write_bytes(_minimal_solver_stage_a_bytes("Existing White"))
        existing_bytes = existing.read_bytes()

    monkeypatch.setattr(material_files, "MATERIALS_DIR", str(target_root))
    monkeypatch.setattr(material_files, "TEMP_DIR", str(tmp_path))
    monkeypatch.setattr(material_lut_provider, "MATERIALS_DIR", str(target_root))
    monkeypatch.setattr("core.material_lut_synthesis.MATERIALS_DIR", str(target_root))
    monkeypatch.setattr(
        "core.single_stage.material_registry_client._official_material_registry_metadata_by_signature",
        lambda: {},
    )
    client, _, _ = _client_with_state()
    route = "/api/extractor/gradient-card-materials"
    files = {"archives": ("legacy.zip", bundle_bytes, "application/zip")}

    response = client.post(f"{route}/import", files=files)

    assert response.status_code == 200, response.text
    body = response.json()
    if previous_import:
        assert body["imported_count"] == 1
        [white] = body["imported_materials"]
        assert white["directory_name"].startswith("White_")
        assert existing.read_bytes() == existing_bytes
        assert (target_root / legacy_name / "material.json").is_file()
    else:
        assert body["imported_count"] == 2
        blue, white = body["imported_materials"]
        assert blue["directory_name"] == "Brand/Blue"
        assert white["directory_name"] == "White"
        assert not (target_root / legacy_name).exists()
    assert white["brand"] == "Brand"
    installed = ["Brand/Blue", white["directory_name"]]
    listed = client.get(route)
    assert listed.status_code == 200, listed.text
    assert {item["directory_name"] for item in listed.json()["materials"]} == (
        set(installed) | ({"White"} if previous_import else set())
    )
    assert [material.name for material in material_lut_provider.load_materials(installed)] == ["Blue", "White"]
    for filename in ("material.json", "stage_A_parameters.json"):
        assert (target_root / white["directory_name"] / filename).read_bytes() == (
            source_root / legacy_name / filename
        ).read_bytes()
    if manifest_format == "v2":
        repeated = client.post(f"{route}/import", files=files)
        assert repeated.status_code == 200, repeated.text
        assert repeated.json()["imported_count"] == 0

        backup_response = client.post(f"{route}/export", json={"directory_names": installed})
        assert backup_response.status_code == 200, backup_response.text
        backup = client.get(backup_response.json()["download_url"])
        assert backup.status_code == 200, backup.text
        with zipfile.ZipFile(exported) as original_zip, zipfile.ZipFile(io.BytesIO(backup.content)) as backup_zip:
            keys = ("material_id", "revision_id", "content_hash")
            manifest_name = "lumina_material_bundle.json"
            original_identities = [
                tuple(package[key] for key in keys)
                for package in json.loads(original_zip.read(manifest_name))["packages"]
            ]
            backup_identities = [
                tuple(package[key] for key in keys)
                for package in json.loads(backup_zip.read(manifest_name))["packages"]
            ]
        restored = client.post(
            f"{route}/import", files={"archives": ("backup.zip", backup.content, "application/zip")},
        )
        assert restored.status_code == 200, restored.text
        assert restored.json()["imported_count"] == 0
        assert backup_identities == original_identities
        final_list = client.get(route)
        assert final_list.status_code == 200, final_list.text
        assert {item["directory_name"] for item in final_list.json()["materials"]} == (
            set(installed) | ({"White"} if previous_import else set())
        )


def test_gradient_card_material_import_reports_unusable_legacy_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "source"
    target_root = tmp_path / "target"
    legacy_name = "_solver_cache/legacy/White"
    for directory_name, name in [("Brand/Blue", "Blue"), (legacy_name, "White")]:
        _, parameters = _write_updatable_material_archive(
            source_root, directory_name, material_name=name, brand="Brand",
        )
        parameters.write_bytes(_minimal_solver_stage_a_bytes(name))
    # The old exporter accepts this reference, which the solver cannot load.
    archive = source_root / legacy_name / "material.json"
    metadata = json.loads(archive.read_text(encoding="utf-8"))
    metadata["stage_a_params_file"] = "/stage_A_parameters.json"
    archive.write_text(json.dumps(metadata), encoding="utf-8")
    exported = Path(export_saved_stage_a_material_archives(
        directory_names=["Brand/Blue", legacy_name], materials_dir=str(source_root),
        output_path=str(tmp_path / "invalid-legacy.zip"),
    ).archive_path)
    monkeypatch.setattr(material_files, "MATERIALS_DIR", str(target_root))
    client, _, _ = _client_with_state()

    response = client.post(
        "/api/extractor/gradient-card-materials/import",
        files={"archives": ("legacy.zip", exported.read_bytes(), "application/zip")},
    )

    assert response.status_code == 422, response.text
    assert legacy_name in response.json()["detail"]
    assert "stage_a_params_file" in response.json()["detail"]
    assert list(target_root.rglob("material.json")) == []
    assert not (target_root / "_sync/index.json").exists()


@pytest.mark.parametrize(("parameters", "field"), [
    ({}, "parameters.channels[0]"),
    ({"channels": [{"E": [0.3, 0.4, 0.5]}]}, "parameters.channels[0].k"),
])
def test_gradient_card_material_import_route_rejects_invalid_stage_a_solver_parameters(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    parameters: dict,
    field: str,
) -> None:
    materials_root = tmp_path / "materials"
    monkeypatch.setattr("core.single_stage.material_files.MATERIALS_DIR", str(materials_root))
    client, _, _ = _client_with_state()
    uploaded_zip = io.BytesIO()
    with zipfile.ZipFile(uploaded_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "lumina_material_export.json",
            json.dumps(
                {
                    "schema_version": "1.0",
                    "kind": "lumina_material_export",
                    "directory_names": ["BrandA/pla-basic"],
                    "material_count": 1,
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        archive.writestr(
            "materials/BrandA/pla-basic/material.json",
            json.dumps(
                {
                    "material_name": "PLA Basic Imported",
                    "stage_a_params_file": "stage_A_parameters.json",
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        archive.writestr(
            "materials/BrandA/pla-basic/stage_A_parameters.json",
            json.dumps({"parameters": parameters}, ensure_ascii=False, indent=2),
        )
    uploaded_zip.seek(0)

    response = client.post(
        "/api/extractor/gradient-card-materials/import",
        files=[
            (
                "archives",
                ("bad-stage-a.zip", uploaded_zip.getvalue(), "application/zip"),
            )
        ],
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "cannot be used by the material solver" in detail
    assert field in detail
    assert str(tmp_path) not in str(detail)
    assert (materials_root / "BrandA" / "pla-basic").exists() is False


def test_gradient_card_material_import_route_redacts_unsafe_zip_entry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, _, _ = _client_with_state()
    private_path = "/Users/min/private/materials/BrandA/pla-basic/material.json"
    uploaded_zip = io.BytesIO()
    with zipfile.ZipFile(uploaded_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "lumina_material_export.json",
            json.dumps(
                {
                    "schema_version": "1.0",
                    "kind": "lumina_material_export",
                    "directory_names": ["BrandA/pla-basic"],
                    "material_count": 1,
                },
                ensure_ascii=False,
            ),
        )
        archive.writestr(private_path, "{}")
    uploaded_zip.seek(0)

    target_loggers = _capture_single_stage_warning_loggers(caplog)
    try:
        response = client.post(
            "/api/extractor/gradient-card-materials/import",
            files=[
                (
                    "archives",
                    ("unsafe-materials.zip", uploaded_zip.getvalue(), "application/zip"),
                )
            ],
        )
    finally:
        for target_logger in target_loggers:
            target_logger.removeHandler(caplog.handler)

    assert response.status_code == 422
    assert response.json()["detail"] == "Material import ZIP contains an unsafe file path."
    assert private_path not in response.text
    assert "Unsafe zip entry" not in response.text

    api_http_records = _records_for_event(caplog, "api_http_error")
    assert api_http_records
    assert private_path not in str(getattr(api_http_records[-1], "error_message", ""))
    route_records = _records_for_event(
        caplog,
        "extractor_import_gradient_card_materials_failed",
    )
    assert route_records
    route_record = route_records[-1]
    assert getattr(route_record, "status_code", None) == 422
    assert getattr(route_record, "error_type", None) == "ValueError"
    assert private_path in str(getattr(route_record, "error_message", ""))


def test_gradient_card_material_import_route_redacts_unsafe_bundle_manifest_path(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, _, _ = _client_with_state()
    private_path = "/Users/min/private/materials/BrandA/pla-basic/material.json"
    uploaded_zip = io.BytesIO()
    with zipfile.ZipFile(uploaded_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "lumina_material_bundle.json",
            json.dumps(
                {
                    "kind": "lumina_material_bundle",
                    "schema_version": "2.0",
                    "packages": [
                        {
                            "material_id": "mat_private",
                            "revision_id": "rev_private",
                            "local_directory": "BrandA/pla-basic",
                            "content_hash": "sha256:fake",
                            "files": [
                                {
                                    "role": "material_archive",
                                    "path": private_path,
                                },
                                {
                                    "role": "stage_a_parameters",
                                    "path": (
                                        "materials/BrandA/pla-basic/"
                                        "stage_A_parameters.json"
                                    ),
                                },
                            ],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
        )
    uploaded_zip.seek(0)

    target_loggers = _capture_single_stage_warning_loggers(caplog)
    try:
        response = client.post(
            "/api/extractor/gradient-card-materials/import",
            files=[
                (
                    "archives",
                    ("unsafe-bundle.zip", uploaded_zip.getvalue(), "application/zip"),
                )
            ],
        )
    finally:
        for target_logger in target_loggers:
            target_logger.removeHandler(caplog.handler)

    assert response.status_code == 422
    assert response.json()["detail"] == "Material import ZIP contains an unsafe file path."
    assert private_path not in response.text
    assert "Unsafe material bundle file path" not in response.text

    api_http_records = _records_for_event(caplog, "api_http_error")
    assert api_http_records
    assert private_path not in str(getattr(api_http_records[-1], "error_message", ""))
    route_records = _records_for_event(
        caplog,
        "extractor_import_gradient_card_materials_failed",
    )
    assert route_records
    route_record = route_records[-1]
    assert getattr(route_record, "status_code", None) == 422
    assert getattr(route_record, "error_type", None) == "ValueError"
    assert private_path in str(getattr(route_record, "error_message", ""))


def test_gradient_card_material_import_route_redacts_internal_import_errors(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, _, _ = _client_with_state()
    private_path = "/Users/min/private/materials/BrandA/pla-basic/material.json"

    def _raise_internal_import_error(*, archive_path: str):
        raise OSError(
            f"failed to copy {private_path}: Request failed with status code 500"
        )

    monkeypatch.setattr(
        "api.routers.single_stage.import_saved_stage_a_material_archives",
        _raise_internal_import_error,
    )
    uploaded_zip = io.BytesIO()
    with zipfile.ZipFile(uploaded_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("lumina_material_export.json", "{}")
    uploaded_zip.seek(0)

    target_loggers = _capture_single_stage_warning_loggers(caplog)
    try:
        response = client.post(
            "/api/extractor/gradient-card-materials/import",
            files=[
                (
                    "archives",
                    ("internal-import-error.zip", uploaded_zip.getvalue(), "application/zip"),
                )
            ],
        )
    finally:
        for target_logger in target_loggers:
            target_logger.removeHandler(caplog.handler)

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["stage"] == 'extractor'
    assert detail["recoverable"] is False
    assert private_path in response.text
    assert "Request failed with status code 500" in response.text

    api_http_records = _records_for_event(caplog, "api_http_error")
    assert api_http_records
    assert private_path in str(getattr(api_http_records[-1], "error_message", ""))
    route_records = _records_for_event(
        caplog,
        "extractor_import_gradient_card_materials_failed",
    )
    assert route_records
    route_record = route_records[-1]
    assert getattr(route_record, "status_code", None) == 500
    assert getattr(route_record, "error_type", None) == "OSError"
    assert private_path in str(getattr(route_record, "error_message", ""))
