"""Core tests for Workshop v3 catalog, hardware matching, asset serving, local-dev, and legacy v1/v2 offline compatibility."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from api.app import create_app
from core.workshop.installer import WorkshopInstaller
from core.workshop.v3_models import WorkshopManifestV3
from core.workshop.v3_registry import (
    InstalledV3Snapshot,
    WorkshopV3RegistryStore,
    match_hardware_candidates,
    parse_v3_index,
)


def _build_v3_package(
    dest: Path,
    *,
    module_id: str = "openlab.colorimeter",
    version: str = "1.0.0",
    entry: str = "index.js",
    entry_code: str = "export function activate() { return { ok: true }; }\n",
    hardware_models: list[str] | None = None,
) -> Path:
    manifest: dict[str, object] = {
        "manifestVersion": 3,
        "id": module_id,
        "version": version,
        "name": {"zh-CN": "测色插件", "en-US": "Colorimeter"},
        "entry": entry,
        "nativeApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
        "requiredCapabilities": ["serial", "materials"],
    }
    if hardware_models:
        manifest["hardwareMatch"] = {"device_models": hardware_models}
    archive = dest / f"{module_id}-{version}.lumina-workshop"
    archive.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr(entry, entry_code)
    return archive


def _sample_v3_index_bytes(
    *,
    module_id: str = "openlab.colorimeter",
    version: str = "1.0.0",
    device_model: str = "openlab.meter-v1",
    include_legacy_fields: bool = True,
) -> bytes:
    ver: dict[str, object] = {
        "version": version,
        "releaseTag": f"v{version}",
        "assetName": f"{module_id}-{version}.lumina-workshop",
        "downloadUrl": f"https://github.com/openlab/meter/releases/download/v{version}/{module_id}-{version}.lumina-workshop",
        "assetBytes": 1024,
        "sha256": "a" * 64,
        "manifestSha256": "b" * 64,
        "nativeApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
        "luminaVersion": {"min": "2.0.0"},
        "requiredCapabilities": ["serial"],
        "platforms": ["darwin", "win32", "linux", "web"],
        "hardwareMatch": {"device_models": [device_model]},
        "state": "active",
    }
    if include_legacy_fields:
        ver["reviewScope"] = ["native-frontend", "hardware-match"]
        ver["revocation"] = None
    doc: dict[str, object] = {
        "schemaVersion": 3,
        "sequence": 1,
        "generatedAt": "2026-12-20T00:00:00Z",
        "modules": [
            {
                "moduleId": module_id,
                "repository": "https://github.com/openlab/meter",
                "official": False,
                "publisher": "OpenLab",
                "name": {"zh-CN": "测色插件", "en-US": "Colorimeter"},
                "summary": {"zh-CN": "测色", "en-US": "Measure colors"},
                "versions": [ver],
            }
        ],
    }
    if include_legacy_fields:
        doc["revocations"] = [
            {
                "moduleId": "legacy.revoked",
                "version": "0.1.0",
                "reasonCode": "old",
                "severity": "high",
                "revokedAtSequence": 1,
            }
        ]
    return json.dumps(doc).encode("utf-8")


def test_v3_index_silently_ignores_legacy_revocations_and_review_scope(tmp_path: Path) -> None:
    payload = _sample_v3_index_bytes(include_legacy_fields=True)
    index = parse_v3_index(payload)
    assert index.schema_version == 3
    assert len(index.modules) == 1
    assert index.modules[0].module_id == "openlab.colorimeter"

    store = WorkshopV3RegistryStore(cache_dir=tmp_path / "v3-cache")
    saved = store.save_snapshot(payload)
    assert saved.source == "remote"
    loaded = store.load_cached()
    assert loaded is not None
    assert loaded.source == "cache"
    assert loaded.index.modules[0].module_id == "openlab.colorimeter"


def test_hardware_match_is_alphabetical_and_respects_compatibility() -> None:
    raw = json.loads(_sample_v3_index_bytes(module_id="z.meter", version="1.0.0").decode("utf-8"))
    mod_a = json.loads(json.dumps(raw["modules"][0]))
    mod_a["moduleId"] = "a.meter"
    mod_a["versions"][0]["assetName"] = "a.meter-1.0.0.lumina-workshop"
    raw["modules"].append(mod_a)
    index = parse_v3_index(json.dumps(raw).encode("utf-8"))

    candidates = match_hardware_candidates(
        device_model="openlab.meter-v1",
        plugin_id_hint="z.meter",
        index=index,
        installed={
            "a.meter": InstalledV3Snapshot(
                module_id="a.meter",
                version="1.0.0",
                source="registry",
                enabled=True,
                hardware_models=("openlab.meter-v1",),
            )
        },
        platform="darwin",
    )
    assert [c.module_id for c in candidates] == ["a.meter", "z.meter"]
    assert candidates[0].action == "connect"
    assert candidates[1].action == "install_and_connect"
    assert candidates[1].device_hint_match is True


def test_v3_plugin_install_serve_damaged_error_and_uninstall(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "workshop"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    archive = _build_v3_package(
        tmp_path / "pkgs",
        module_id="openlab.meter",
        version="1.0.0",
        hardware_models=["openlab.meter-v1"],
    )
    installer = WorkshopInstaller(data_dir=data_dir)
    installer.install_candidate(
        archive,
        source="local",
        source_repository="",
        official=False,
    )
    installer.activate("openlab.meter", "1.0.0")

    client = TestClient(create_app())
    asset_resp = client.get("/api/workshop/v1/v3/modules/openlab.meter/1.0.0/assets/index.js")
    assert asset_resp.status_code == 200
    assert "export function activate" in asset_resp.text

    # Damaged/missing entry file returns a clear reinstall prompt
    (installer.version_path("openlab.meter", "1.0.0") / "index.js").unlink()
    missing_resp = client.get("/api/workshop/v1/v3/modules/openlab.meter/1.0.0/assets/index.js")
    assert missing_resp.status_code == 404
    assert "reinstall" in missing_resp.json()["detail"].lower()

    # Uninstall cleans up the module
    installer.uninstall("openlab.meter")
    assert installer.get("openlab.meter") is None


def test_v3_local_dev_hot_reload_and_fingerprint(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(tmp_path / "workshop"))
    monkeypatch.setenv("LUMINA_WORKSHOP_LOCAL_DEV", "1")
    dev_dir = tmp_path / "dev-plugin"
    dev_dir.mkdir()
    entry = dev_dir / "index.js"
    entry.write_text("export const v = 1;\n", encoding="utf-8")

    client = TestClient(create_app())
    reg = client.post(
        "/api/workshop/v1/v3/local-dev/register",
        json={"dev_id": "dev.meter", "directory": str(dev_dir)},
    )
    assert reg.status_code == 200
    fp1 = reg.json()["fingerprint"]

    served = client.get("/api/workshop/v1/v3/local-dev/dev.meter/assets/index.js")
    assert served.status_code == 200
    assert "export const v = 1;" in served.text

    entry.write_text("export const v = 2;\n", encoding="utf-8")
    fp2 = client.get("/api/workshop/v1/v3/local-dev/dev.meter/version").json()["fingerprint"]
    assert fp2 != fp1


def test_legacy_imtvec_3_3_0_loads_offline_without_sidecar_integrity(tmp_path: Path, monkeypatch) -> None:
    """Legacy v1/v2 plugins (e.g. IMTVec 3.3.0) with no integrity sidecar and offline open directly."""

    data_dir = tmp_path / "workshop"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    module_id = "community.lumina-imtvec"
    version = "3.3.0"
    mod_root = data_dir / "modules" / module_id / version
    (mod_root / "ui").mkdir(parents=True)
    (mod_root / "assets").mkdir(parents=True)
    manifest = {
        "manifestVersion": 1,
        "id": module_id,
        "version": version,
        "name": {"zh-CN": "IMTVec", "en-US": "IMTVec"},
        "description": {"zh-CN": "离线存量插件", "en-US": "Legacy offline plugin"},
        "publisher": "Community",
        "license": "MIT",
        "homepage": "https://github.com/example/imtvec",
        "workshopApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
        "luminaVersion": {"min": "1.0.0"},
        "entrypoints": {"ui": "ui/index.html"},
        "permissions": [],
    }
    (mod_root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (mod_root / "ui" / "index.html").write_text("<html><head></head><body>IMTVec 3.3.0 OK</body></html>", encoding="utf-8")
    monkeypatch.setenv("LUMINA_WORKSHOP_DESKTOP_TOKEN", "desktop-token")
    install_state = {
        "schemaVersion": 1,
        "modules": [
            {
                "module_id": module_id,
                "source": "registry",
                "source_repository": "https://github.com/example/imtvec",
                "official": False,
                "enabled": True,
                "active_version": version,
                "previous_version": None,
                "candidate_version": None,
                "versions": [version],
                "official_uninstalled": False,
                "consecutive_start_failures": 0,
            }
        ],
    }
    (data_dir / "install-state.json").write_text(json.dumps(install_state), encoding="utf-8")
    # Note: no integrity/ directory, no archives/ directory, and no network access!

    client = TestClient(create_app())
    headers = {"X-Lumina-Workshop-Desktop-Token": "desktop-token"}
    resp = client.get(f"/api/workshop/v1/modules/{module_id}/{version}/runtime", headers=headers)
    assert resp.status_code == 200
    assert "IMTVec 3.3.0 OK" in resp.text

    # If the local entrypoint is damaged/missing, return a clear reinstall message.
    (mod_root / "ui" / "index.html").unlink()
    broken = client.get(f"/api/workshop/v1/modules/{module_id}/{version}/runtime", headers=headers)
    assert broken.status_code == 503
    assert "reinstall" in broken.json()["detail"].lower()


def test_v3_local_install_manifest_fields_no_warning_and_icon_png(tmp_path: Path, monkeypatch, caplog) -> None:
    data_dir = tmp_path / "workshop"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    manifest = {
        "manifestVersion": 3,
        "id": "openlab.icon-meter",
        "version": "1.0.0",
        "name": {"zh-CN": "图标测色仪", "en-US": "Icon Meter"},
        "summary": {"zh-CN": "带图标的测色插件", "en-US": "Meter with icon"},
        "publisher": "OpenLab",
        "entry": "index.js",
        "nativeApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
        "luminaVersion": {"min": "2.0.0"},
        "platforms": ["darwin", "web"],
        "requiredCapabilities": ["serial", "ui"],
    }
    parsed = WorkshopManifestV3.model_validate(manifest)
    assert parsed.publisher == "OpenLab"
    assert parsed.platforms == ("darwin", "web")
    assert parsed.lumina_version is not None and parsed.lumina_version.minimum == "2.0.0"

    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    archive = tmp_path / "openlab.icon-meter-1.0.0.lumina-workshop"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("index.js", "export function activate() {}\n")
        zf.writestr("assets/icon.png", png_bytes)

    client = TestClient(create_app())
    with caplog.at_level("WARNING"):
        with archive.open("rb") as handle:
            resp = client.post(
                "/api/workshop/v1/install/local",
                files={"archive": (archive.name, handle, "application/octet-stream")},
            )
    assert resp.status_code == 200
    assert not any("workshop_module_manifest_read_failed" in r.getMessage() for r in caplog.records)
    mod = resp.json()["module"]
    assert mod["version_details"][0]["manifest_version"] == 3
    assert mod["version_details"][0]["publisher"] == "OpenLab"

    icon_resp = client.get("/api/workshop/v1/modules/openlab.icon-meter/1.0.0/assets/icon.png")
    assert icon_resp.status_code == 200
    assert icon_resp.content == png_bytes

    # Non-PNG bytes named icon.png must be rejected with 404
    bad_icon_path = data_dir / "modules" / "openlab.icon-meter" / "1.0.0" / "assets" / "icon.png"
    bad_icon_path.write_bytes(b"not-a-png")
    bad_resp = client.get("/api/workshop/v1/modules/openlab.icon-meter/1.0.0/assets/icon.png")
    assert bad_resp.status_code == 404


def test_serial_hello_decoder_accepts_reset_prefixes_and_rejects_malformed_hello() -> None:
    from core.workshop.serial_hello import HELLO_PROTOCOL, HelloStreamDecoder

    challenge = "c" * 32
    ack = json.dumps(
        {
            "protocol": HELLO_PROTOCOL,
            "version": 1,
            "type": "hello_ack",
            "challenge": challenge,
            "device_model": "lumina.box-v1",
            "plugin_id": "lumina.box",
        }
    ).encode("utf-8")

    decoder = HelloStreamDecoder(challenge)
    assert decoder.feed(b"\xff\xfe\x80\r\n\n\xf0\x7b\x99\n").status == "pending"
    outcome = decoder.feed(b"\x00" + ack + b"\nREADY\n")
    assert outcome.status == "identified"
    assert outcome.identity is not None
    assert outcome.identity.device_model == "lumina.box-v1"
    assert outcome.trailing_bytes == b"READY\n"

    boot = HelloStreamDecoder(challenge).feed(b"boot ok\x00" + ack + b"\n")
    assert boot.status == "identified"
    garbage = HelloStreamDecoder(challenge).feed(b"\xff\xfe\x80" + ack + b"\n")
    assert garbage.status == "identified"

    bad_hello = (
        b"\xff\xfe"
        + (
            f'{{"protocol":"{HELLO_PROTOCOL}","version":2,"type":"hello_ack",'
            f'"challenge":"{challenge}","device_model":"lumina.box-v1"}}\n'
        ).encode("utf-8")
    )
    bad_outcome = HelloStreamDecoder(challenge).feed(bad_hello)
    assert bad_outcome.status == "error"
    assert bad_outcome.error_code == "invalid_protocol"


def test_workshop_v3_materials_accepts_1_30_and_rejects_above_2_5(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(tmp_path / "workshop-data"))
    client = TestClient(create_app())
    ok_resp = client.post(
        "/api/workshop/v1/v3/materials/liushuo-super-white",
        json={"name": "SuperWhite", "reflectance": [1.24, 1.30, 1.34]},
    )
    assert ok_resp.status_code == 200
    bad_resp = client.post(
        "/api/workshop/v1/v3/materials/out-of-bounds",
        json={"name": "OutOfRange", "reflectance": [1.30, 2.51, 1.30]},
    )
    assert bad_resp.status_code == 422
