import hashlib
import json
import zipfile

import pytest

from scripts.prepare_public_resources import prepare_resources


def _seed_archive(kind: str, dataset_version: str) -> bytes:
    manifest_name, seed_kind = (
        ("lumina_material_seed.json", "lumina_material_seed")
        if kind == "materials"
        else ("lumina_lut_seed.json", "lumina_lut_seed")
    )
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(
            manifest_name,
            json.dumps(
                {
                    "kind": seed_kind,
                    "schema_version": "1.0",
                    "dataset_version": dataset_version,
                    "packages": [],
                }
            ),
        )
    return buf.getvalue()


def release(tmp_path, *, dataset_version="test.1", inner_versions=None):
    source = tmp_path / "release"
    source.mkdir(parents=True, exist_ok=True)
    inner_versions = inner_versions or {}
    artifacts = {}
    for kind in ("materials", "luts"):
        payload = _seed_archive(kind, inner_versions.get(kind, dataset_version))
        filename = f"lumina-{kind}-seed.zip"
        (source / filename).write_bytes(payload)
        artifacts[kind] = {
            "path": filename,
            "bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "download_url": f"https://github.com/lumina-layer-studio/Lumina-materials/releases/download/v{dataset_version}/{filename}",
        }
    lock = source / "resource-release.json"
    lock.write_text(json.dumps({"kind": "lumina_resource_release", "schema_version": 1,
                               "dataset_version": dataset_version, "artifacts": artifacts}))
    return source, lock


def test_offline_pair_is_staged_to_runtime_paths(tmp_path):
    source, lock = release(tmp_path)
    output = tmp_path / "resources"
    prepare_resources(lock, output, source_dir=source)
    for kind in ("materials", "luts"):
        assert (output / kind / f"lumina-{kind}-seed.zip").read_bytes() == (source / f"lumina-{kind}-seed.zip").read_bytes()
    assert json.loads((output / "resource-release.json").read_text())["dataset_version"] == "test.1"


def test_bad_pair_never_replaces_existing_staged_resources(tmp_path):
    source, lock = release(tmp_path)
    output = tmp_path / "resources"
    prepare_resources(lock, output, source_dir=source)
    previous = (output / "materials/lumina-materials-seed.zip").read_bytes()
    (source / "lumina-luts-seed.zip").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="size|sha256"):
        prepare_resources(lock, output, source_dir=source)
    assert (output / "materials/lumina-materials-seed.zip").read_bytes() == previous


def test_manifest_cannot_escape_stage_directory(tmp_path):
    source, lock = release(tmp_path)
    payload = json.loads(lock.read_text())
    payload["artifacts"]["luts"]["path"] = "../outside.zip"
    lock.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="filename"):
        prepare_resources(lock, tmp_path / "output", source_dir=source)


@pytest.mark.parametrize("mismatched_kind", ("materials", "luts"))
def test_inner_manifest_version_mismatch_is_rejected_without_clobbering_staged(tmp_path, mismatched_kind):
    source, lock = release(tmp_path)
    output = tmp_path / "resources"
    prepare_resources(lock, output, source_dir=source)
    previous = {
        kind: (output / kind / f"lumina-{kind}-seed.zip").read_bytes()
        for kind in ("materials", "luts")
    }

    bad_source, bad_lock = release(
        tmp_path / "bad_release",
        dataset_version="test.2",
        inner_versions={mismatched_kind: "test.1"},
    )
    with pytest.raises(ValueError, match=f"{mismatched_kind} manifest dataset_version"):
        prepare_resources(bad_lock, output, source_dir=bad_source)
    for kind in ("materials", "luts"):
        assert (output / kind / f"lumina-{kind}-seed.zip").read_bytes() == previous[kind]
    assert json.loads((output / "resource-release.json").read_text())["dataset_version"] == "test.1"


def test_non_zip_or_missing_manifest_archive_is_rejected(tmp_path):
    source, lock = release(tmp_path)
    bad_payload = b"not a zip archive"
    (source / "lumina-luts-seed.zip").write_bytes(bad_payload)
    payload = json.loads(lock.read_text())
    payload["artifacts"]["luts"]["bytes"] = len(bad_payload)
    payload["artifacts"]["luts"]["sha256"] = hashlib.sha256(bad_payload).hexdigest()
    lock.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="luts seed archive"):
        prepare_resources(lock, tmp_path / "output", source_dir=source)
