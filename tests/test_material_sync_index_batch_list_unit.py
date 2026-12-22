"""Batch material listing must reuse one parsed _sync/index.json snapshot."""

from __future__ import annotations

import inspect
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.routers import single_stage as single_stage_router
from core.material_lut_synthesis import (
    load_material_params,
    load_material_sync_index_snapshot,
    load_multiple_materials,
)
from core.single_stage import material_files, material_package, material_sync
from core.single_stage.material_library import list_saved_stage_a_material_archives
from tests.helpers_lumina_3mf_metadata import _write_test_material_archive


def _identity_fields(directory_name: str, materials_root: Path) -> dict[str, Any]:
    loaded = load_material_params(directory_name, materials_dir=str(materials_root))
    identity = loaded.export_identity
    assert identity is not None
    return {
        "material_id": identity.material_id,
        "revision_id": identity.revision_id,
        "content_hash": identity.content_hash,
        "allow_profile_export": identity.allow_profile_export,
        "profile_export_denied": identity.profile_export_denied,
        "profile_disabled_reason": identity.profile_disabled_reason,
        "has_profile": identity.profile is not None,
    }


def _write_library(root: Path, names: list[str]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for name in names:
        mat_dir = _write_test_material_archive(
            root,
            name,
            material_name=name,
            black_c0=[0.02, 0.02, 0.02],
        )
        archive = json.loads((mat_dir / "material.json").read_text(encoding="utf-8"))
        content_hash = material_package._local_material_content_hash(mat_dir, archive)
        assert content_hash is not None
        hashes[name] = content_hash
    return hashes


def _write_sync_index(root: Path, installed: dict[str, Any], revisions: dict[str, Any]) -> None:
    sync_dir = root / "_sync"
    sync_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "1.0",
        "last_sync_at": None,
        "registries": {},
        "installed": installed,
        "revisions": revisions,
        "local_overrides": {},
        "catalog_validators": {},
    }
    (sync_dir / "index.json").write_text(json.dumps(payload), encoding="utf-8")


def _sync_entry(directory_name: str, content_hash: str, *, denied: bool) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "local_directory": directory_name,
        "content_hash": content_hash,
        "revision_id": f"rev_{directory_name}",
        "channel": "private" if denied else "community",
        "visibility": "private" if denied else "public",
        "package_sha256_verified": True,
        "package_sha256": "a" * 64,
    }
    if denied:
        entry["profile_export_denied"] = True
        entry["allow_3mf_profile_export"] = False
    return entry


@pytest.mark.parametrize(
    "scenario",
    ["normal", "installed", "denied", "missing_index", "corrupt_index"],
)
def test_batch_list_matches_individual_load_material_params(
    tmp_path: Path,
    scenario: str,
) -> None:
    names = ["red", "blue", "green"]
    hashes = _write_library(tmp_path, names)
    if scenario == "installed":
        installed = {
            f"mat_{name}": _sync_entry(name, hashes[name], denied=False) for name in names
        }
        revisions = {
            f"mat_{name}": {f"rev_{name}": dict(installed[f"mat_{name}"])} for name in names
        }
        _write_sync_index(tmp_path, installed, revisions)
    elif scenario == "denied":
        installed = {
            f"mat_{name}": _sync_entry(name, hashes[name], denied=True) for name in names
        }
        revisions = {
            f"mat_{name}": {f"rev_{name}": dict(installed[f"mat_{name}"])} for name in names
        }
        _write_sync_index(tmp_path, installed, revisions)
    elif scenario == "corrupt_index":
        sync_dir = tmp_path / "_sync"
        sync_dir.mkdir()
        (sync_dir / "index.json").write_text("{not-json", encoding="utf-8")

    material_files._invalidate_material_library_cache(tmp_path)
    listed = list_saved_stage_a_material_archives(materials_dir=str(tmp_path))
    listed_names = sorted(item["directory_name"] for item in listed)
    assert listed_names == sorted(names)

    snapshot = load_material_sync_index_snapshot(tmp_path)
    for name in names:
        individual = _identity_fields(name, tmp_path)
        batched = load_material_params(
            name,
            materials_dir=str(tmp_path),
            sync_index_snapshot=snapshot,
        )
        assert batched.export_identity is not None
        assert {
            "material_id": batched.export_identity.material_id,
            "revision_id": batched.export_identity.revision_id,
            "content_hash": batched.export_identity.content_hash,
            "allow_profile_export": batched.export_identity.allow_profile_export,
            "profile_export_denied": batched.export_identity.profile_export_denied,
            "profile_disabled_reason": batched.export_identity.profile_disabled_reason,
            "has_profile": batched.export_identity.profile is not None,
        } == individual
        if scenario == "denied":
            assert individual["profile_export_denied"] is True
            assert individual["allow_profile_export"] is False
        if scenario == "corrupt_index":
            assert individual["allow_profile_export"] is False
            assert individual["profile_disabled_reason"] == "sync_index_invalid"


def test_batch_list_reads_and_parses_sync_index_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = ["mat_a", "mat_b", "mat_c", "mat_d"]
    hashes = _write_library(tmp_path, names)
    installed = {
        f"id_{name}": _sync_entry(name, hashes[name], denied=False) for name in names
    }
    revisions = {
        f"id_{name}": {f"rev_{name}": dict(installed[f"id_{name}"])} for name in names
    }
    _write_sync_index(tmp_path, installed, revisions)
    material_files._invalidate_material_library_cache(tmp_path)

    parse_calls = {"count": 0}
    load_calls = {"count": 0}
    original_parse = material_sync._parse_material_sync_index_bytes
    original_load = material_sync._load_material_sync_index_with_state

    def _counting_parse(raw_bytes: bytes | None) -> tuple[dict[str, Any], str]:
        parse_calls["count"] += 1
        return original_parse(raw_bytes)

    def _counting_load(target_root: Path, *, strict: bool = False) -> tuple[dict[str, Any], str]:
        load_calls["count"] += 1
        return original_load(target_root, strict=strict)

    monkeypatch.setattr(material_sync, "_parse_material_sync_index_bytes", _counting_parse)
    monkeypatch.setattr(material_sync, "_load_material_sync_index_with_state", _counting_load)

    listed = list_saved_stage_a_material_archives(materials_dir=str(tmp_path))
    assert len(listed) == 4
    assert load_calls["count"] == 1
    assert parse_calls["count"] == 1


def test_load_multiple_materials_parses_sync_index_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = ["one", "two", "three"]
    hashes = _write_library(tmp_path, names)
    installed = {
        f"id_{name}": _sync_entry(name, hashes[name], denied=False) for name in names
    }
    revisions = {
        f"id_{name}": {f"rev_{name}": dict(installed[f"id_{name}"])} for name in names
    }
    _write_sync_index(tmp_path, installed, revisions)

    parse_calls = {"count": 0}
    original_parse = material_sync._parse_material_sync_index_bytes

    def _counting_parse(raw_bytes: bytes | None) -> tuple[dict[str, Any], str]:
        parse_calls["count"] += 1
        return original_parse(raw_bytes)

    monkeypatch.setattr(material_sync, "_parse_material_sync_index_bytes", _counting_parse)
    loaded = load_multiple_materials(names, materials_dir=str(tmp_path))
    assert [item.directory_name for item in loaded] == names
    assert parse_calls["count"] == 1


def test_gradient_card_materials_list_endpoint_is_sync() -> None:
    assert not inspect.iscoroutinefunction(
        single_stage_router.extractor_list_gradient_card_materials
    )


def test_health_stays_responsive_during_gradient_card_material_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = threading.Event()
    release = threading.Event()

    def _slow_list() -> list[dict[str, Any]]:
        started.set()
        release.wait(timeout=2.0)
        return []

    monkeypatch.setattr(
        single_stage_router,
        "list_saved_stage_a_material_archives",
        _slow_list,
    )
    client = TestClient(create_app(), base_url="http://localhost:8000")
    list_status: dict[str, int] = {}

    def _call_list() -> None:
        response = client.get("/api/extractor/gradient-card-materials")
        list_status["code"] = response.status_code

    worker = threading.Thread(target=_call_list)
    worker.start()
    assert started.wait(timeout=2.0)
    health_started = time.perf_counter()
    health = client.get("/api/health")
    health_elapsed = time.perf_counter() - health_started
    release.set()
    worker.join(timeout=2.0)
    assert health.status_code == 200
    assert health_elapsed < 0.5
    assert list_status.get("code") == 200
