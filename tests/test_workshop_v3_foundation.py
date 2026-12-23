"""Comprehensive backend tests for Workshop v3 & neutral hardware foundation (R2 full verification)."""

from __future__ import annotations

import base64
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest
import trimesh
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from PIL import Image

from api.app import create_app
from api.routers.workshop import register_v3_local_dev_dir
from config import ModelingMode
from core.converter import generate_final_model
from core.pipeline.workshop_form_assembly import (
    WorkshopFormPlanError,
    assemble_workshop_form_scene,
)
from core.workshop.errors import WorkshopInstallError, WorkshopRegistryError
from core.workshop.installer import WorkshopInstaller
from core.workshop.policy import evaluate_workshop_version_policy
from core.workshop.serial_hello import (
    HELLO_PROTOCOL,
    HELLO_VERSION,
    HelloProtocolError,
    HelloStreamDecoder,
    parse_hello_response_line,
)
from core.workshop.v3_models import HardwareMatchDeclaration, WorkshopManifestV3
from core.workshop.v3_registry import (
    InstalledV3Snapshot,
    WorkshopV3RegistryStore,
    match_hardware_candidates,
)


def _sign_index(private_key: Ed25519PrivateKey, key_id: str, payload_obj: dict) -> tuple[bytes, bytes]:
    raw = json.dumps(payload_obj, sort_keys=True).encode("utf-8")
    sig_raw = private_key.sign(raw)
    sig_doc = json.dumps(
        {
            "keyId": key_id,
            "algorithm": "Ed25519",
            "signature": base64.b64encode(sig_raw).decode("ascii"),
        }
    ).encode("utf-8")
    return raw, sig_doc


def _sample_v3_index(
    sequence: int,
    *,
    modules: list[dict],
    revocations: list[dict] | None = None,
) -> dict:
    return {
        "schemaVersion": 3,
        "sequence": sequence,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "modules": modules,
        "revocations": revocations or [],
    }


def _sample_v3_module(
    module_id: str,
    version: str,
    *,
    publisher: str = "Community Lab",
    official: bool = False,
    device_models: list[str] | None = None,
    state: str = "active",
    revocation: dict | None = None,
    sha256: str | None = None,
    manifest_sha256: str | None = None,
    lumina_min: str = "2.0.0",
    review_scope: list[str] | None = None,
) -> dict:
    digest = sha256 or ("a" * 64)
    ver: dict = {
        "version": version,
        "releaseTag": f"v{version}",
        "assetName": f"{module_id}-{version}.lumina-workshop",
        "downloadUrl": f"https://github.com/example/{module_id}/releases/download/v{version}/{module_id}-{version}.lumina-workshop",
        "assetBytes": 4096,
        "sha256": digest,
        "manifestSha256": manifest_sha256 or ("b" * 64),
        "nativeApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
        "luminaVersion": {"min": lumina_min},
        "requiredCapabilities": ["serial", "materials"],
        "platforms": ["darwin", "win32", "linux", "web"],
        "reviewScope": (
            review_scope
            if review_scope is not None
            else ["native-frontend", "hardware-match"]
        ),
        "state": state,
        "revocation": revocation,
    }
    if device_models is not None:
        ver["hardwareMatch"] = {"device_models": device_models}
    return {
        "moduleId": module_id,
        "repository": f"https://github.com/example/{module_id}",
        "official": official,
        "publisher": publisher,
        "name": {"zh-CN": module_id, "en-US": module_id},
        "summary": {"zh-CN": "测色插件", "en-US": "Colorimeter plugin"},
        "versions": [ver],
    }


def _build_v3_package(
    dest: Path,
    *,
    module_id: str = "lab.v3demo",
    version: str = "1.0.0",
    entry: str = "index.js",
    entry_code: str = "export function activate() {}",
    device_models: list[str] | None = None,
) -> Path:
    manifest: dict = {
        "manifestVersion": 3,
        "id": module_id,
        "version": version,
        "name": {"zh-CN": "V3 示例", "en-US": "V3 Demo"},
        "entry": entry,
        "nativeApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
        "requiredCapabilities": ["ui"],
    }
    if device_models:
        manifest["hardwareMatch"] = {"device_models": device_models}
    archive = dest / f"{module_id}-{version}.lumina-workshop"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr(entry, entry_code)
        zf.writestr("README.md", "# V3 Demo\n")
        zf.writestr("LICENSE", "MIT\n")
    return archive


def _build_v1_package(dest: Path, *, module_id: str = "fixture.hello", version: str = "1.0.0") -> Path:
    manifest = {
        "manifestVersion": 1,
        "id": module_id,
        "version": version,
        "name": {"zh-CN": "Hello", "en-US": "Hello"},
        "description": {"zh-CN": "Test", "en-US": "Test"},
        "publisher": "Test Lab",
        "luminaVersion": {"min": "2.0.0"},
        "workshopApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
        "entrypoints": {"ui": "ui/index.html"},
        "permissions": [],
    }
    icon_path = dest / "icon.png"
    Image.new("RGBA", (32, 32), (200, 50, 50, 255)).save(icon_path)
    archive = dest / f"{module_id}-{version}.lumina-workshop"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("ui/index.html", "<!doctype html><html><head></head><body>OK</body></html>")
        zf.writestr("assets/icon.png", icon_path.read_bytes())
        zf.writestr("README.md", "# Hello\n")
        zf.writestr("LICENSE", "MIT\n")
    return archive


# ---------------------------------------------------------------------------
# 1. Serial single-shot hello protocol parser & bounds (P1-04 + P2-01)
# ---------------------------------------------------------------------------

def test_hello_protocol_valid_fragmented_split_conflict_and_bool_version() -> None:
    challenge = "0123456789abcdef0123456789abcdef"
    decoder = HelloStreamDecoder(challenge)
    echo = json.dumps({"protocol": HELLO_PROTOCOL, "version": HELLO_VERSION, "type": "hello", "challenge": challenge}).encode() + b"\n"
    assert decoder.feed(echo).status == "pending"

    ack = json.dumps({
        "protocol": HELLO_PROTOCOL,
        "version": HELLO_VERSION,
        "type": "hello_ack",
        "challenge": challenge,
        "device_model": "openlab.meter-v1",
        "plugin_id": "openlab.reader",
    }).encode()
    part1 = ack[:20]
    part2 = ack[20:] + b"\nREADY_NEXT\n"
    assert decoder.feed(part1).status == "pending"
    outcome = decoder.feed(part2)
    assert outcome.status == "identified"
    assert outcome.identity is not None
    assert outcome.identity.device_model == "openlab.meter-v1"
    assert outcome.identity.plugin_id_hint == "openlab.reader"
    assert outcome.trailing_bytes == b"READY_NEXT\n"

    # Split-chunk conflicting hello_ack MUST also return conflicting_response (P1-04)
    conflict_ack = json.dumps({
        "protocol": HELLO_PROTOCOL,
        "version": HELLO_VERSION,
        "type": "hello_ack",
        "challenge": challenge,
        "device_model": "openlab.meter-v2",
    }).encode() + b"\n"
    split_conflict = decoder.feed(conflict_ack)
    assert split_conflict.status == "error"
    assert split_conflict.error_code == "conflicting_response"

    # version=True MUST be rejected (P2-01 parity with TypeScript)
    bool_ver = json.dumps({
        "protocol": HELLO_PROTOCOL,
        "version": True,
        "type": "hello_ack",
        "challenge": challenge,
        "device_model": "openlab.meter-v1",
    }).encode()
    with pytest.raises(HelloProtocolError):
        parse_hello_response_line(bool_ver, challenge)


def test_hello_protocol_rejects_malformed_oversized_duplicate_deep_and_conflicting() -> None:
    challenge = "deadbeef" * 4
    dup = f'{{"protocol":"{HELLO_PROTOCOL}","version":1,"type":"hello_ack","challenge":"{challenge}","device_model":"a.b","device_model":"c.d"}}'.encode()
    with pytest.raises(HelloProtocolError):
        parse_hello_response_line(dup, challenge)

    deep = f'{{"protocol":"{HELLO_PROTOCOL}","version":1,"type":"hello_ack","challenge":"{challenge}","device_model":"a.b","x":[[[[[1]]]]]}}'.encode()
    with pytest.raises(HelloProtocolError):
        parse_hello_response_line(deep, challenge)

    with pytest.raises(HelloProtocolError):
        parse_hello_response_line(b"\xff\xfe\xfd", challenge)

    oversized = b"{" + b"a" * 1100 + b"}"
    with pytest.raises(HelloProtocolError):
        parse_hello_response_line(oversized, challenge)

    decoder = HelloStreamDecoder(challenge)
    assert decoder.feed(b"x\n" * 4200).error_code == "budget_exceeded"

    f1 = json.dumps({"protocol": HELLO_PROTOCOL, "version": 1, "type": "hello_ack", "challenge": challenge, "device_model": "lab.one"}).encode()
    f2 = json.dumps({"protocol": HELLO_PROTOCOL, "version": 1, "type": "hello_ack", "challenge": challenge, "device_model": "lab.two"}).encode()
    res = HelloStreamDecoder(challenge).feed(f1 + b"\n" + f2 + b"\n")
    assert res.status == "error"
    assert res.error_code == "conflicting_response"


# ---------------------------------------------------------------------------
# 2. P0-01: Cross-instance monotonic watermark, same-seq conflict, fail-closed corruption
# ---------------------------------------------------------------------------

def test_p0_01_dual_store_interleaved_write_same_seq_conflict_and_corrupted_fail_closed(tmp_path: Path) -> None:
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    store_a = WorkshopV3RegistryStore(keys={"k1": pub}, cache_dir=tmp_path)
    store_b = WorkshopV3RegistryStore(keys={"k1": pub}, cache_dir=tmp_path)

    idx11, sig11 = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            11,
            modules=[
                _sample_v3_module(
                    "lab.reader",
                    "1.0.0",
                    device_models=["lab.box-v1"],
                    state="blocked",
                    revocation={
                        "reasonCode": "malware",
                        "severity": "critical",
                        "message": {"zh-CN": "严重安全撤销", "en-US": "Critical revocation"},
                    },
                )
            ],
        ),
    )
    store_a.ingest_signed_snapshot(index_bytes=idx11, signature_bytes=sig11)
    assert store_a.ledger.highest_sequence == 11
    assert store_a.ledger.is_revoked("lab.reader", "1.0.0") is not None

    # Interleaved older seq=10 write from Store B MUST be rejected (re-reads disk under lock!)
    idx10, sig10 = _sign_index(
        priv,
        "k1",
        _sample_v3_index(10, modules=[_sample_v3_module("lab.reader", "1.0.0", device_models=["lab.box-v1"])]),
    )
    with pytest.raises(WorkshopRegistryError):
        store_b.ingest_signed_snapshot(index_bytes=idx10, signature_bytes=sig10)

    # Restarted store still sees seq=11 and critical revocation intact
    restarted = WorkshopV3RegistryStore(keys={"k1": pub}, cache_dir=tmp_path)
    assert restarted.ledger.highest_sequence == 11
    assert restarted.ledger.is_revoked("lab.reader", "1.0.0") is not None

    # Same sequence (11) with different content MUST be rejected
    idx11_alt, sig11_alt = _sign_index(
        priv,
        "k1",
        _sample_v3_index(11, modules=[_sample_v3_module("lab.reader", "1.0.0", device_models=["lab.box-v1"], state="active")]),
    )
    with pytest.raises(WorkshopRegistryError):
        restarted.ingest_signed_snapshot(index_bytes=idx11_alt, signature_bytes=sig11_alt)

    # Truncate ledger to single "{" -> fail-closed! Never resets watermark to 0!
    (tmp_path / "v3-revocations.json").write_text("{", encoding="utf-8")
    corrupted_store = WorkshopV3RegistryStore(keys={"k1": pub}, cache_dir=tmp_path)
    assert corrupted_store.ledger.corrupted is True
    with pytest.raises(WorkshopRegistryError):
        _ = corrupted_store.ledger.highest_sequence
    with pytest.raises(WorkshopRegistryError):
        corrupted_store.load_cached()
    with pytest.raises(WorkshopRegistryError):
        match_hardware_candidates(
            device_model="lab.box-v1",
            index=None,
            ledger=corrupted_store.ledger,
        )

    # Normal ingest fails closed while corrupted; even recovery with seq <= 11 is rejected
    idx12, sig12 = _sign_index(
        priv,
        "k1",
        _sample_v3_index(12, modules=[_sample_v3_module("lab.reader", "1.0.1", device_models=["lab.box-v1"])]),
    )
    with pytest.raises(WorkshopRegistryError):
        corrupted_store.ingest_signed_snapshot(index_bytes=idx12, signature_bytes=sig12)
    with pytest.raises(WorkshopRegistryError):
        corrupted_store.ingest_signed_snapshot(
            index_bytes=idx11,
            signature_bytes=sig11,
            allow_corrupted_recovery=True,
            recovery_min_sequence=11,
        )

    # Explicit higher-generation recovery (seq=12 > floor=11) succeeds
    recovered = corrupted_store.ingest_signed_snapshot(
        index_bytes=idx12,
        signature_bytes=sig12,
        allow_corrupted_recovery=True,
        recovery_min_sequence=11,
    )
    assert recovered.verified is True
    assert corrupted_store.ledger.corrupted is False
    assert corrupted_store.ledger.highest_sequence == 12


# ---------------------------------------------------------------------------
# 3. P1-07: Compatibility, reviewScope, no downgrade-as-update, no discontinued connect, no fake Verified Local
# ---------------------------------------------------------------------------

def test_p1_07_hardware_match_strict_compatibility_review_scope_and_neutrality(tmp_path: Path) -> None:
    priv = Ed25519PrivateKey.generate()
    store = WorkshopV3RegistryStore(keys={"k1": priv.public_key()}, cache_dir=tmp_path)

    idx, sig = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            1,
            modules=[
                _sample_v3_module("z.official", "1.0.0", publisher="Official", official=True, device_models=["shared.meter-v1"]),
                _sample_v3_module("a.community", "2.0.0", publisher="Community", official=False, device_models=["shared.meter-v1"]),
                _sample_v3_module("future.lumina", "1.0.0", device_models=["shared.meter-v1"], lumina_min="99.0.0"),
                _sample_v3_module("unreviewed.hw", "1.0.0", device_models=["shared.meter-v1"], review_scope=["native-frontend"]),
                _sample_v3_module("empty.scope", "1.0.0", device_models=["shared.meter-v1"], review_scope=[]),
                _sample_v3_module(
                    "old.discontinued",
                    "1.0.0",
                    device_models=["shared.meter-v1"],
                    state="blocked",
                    revocation={
                        "reasonCode": "publisher-discontinued",
                        "severity": "low",
                        "message": {"zh-CN": "停维", "en-US": "Discontinued"},
                    },
                ),
            ],
        ),
    )
    loaded = store.ingest_signed_snapshot(index_bytes=idx, signature_bytes=sig)

    installed = {
        "old.discontinued": InstalledV3Snapshot(
            module_id="old.discontinued",
            version="1.0.0",
            source="registry",
            enabled=True,
            intact=True,
            package_sha256="a" * 64,
            manifest_sha256="b" * 64,
            hardware_models=("shared.meter-v1",),
        ),
        "a.community": InstalledV3Snapshot(
            module_id="a.community",
            version="3.0.0",  # Higher than catalog 2.0.0 -> must NOT suggest downgrade as update!
            source="registry",
            enabled=True,
            intact=True,
            package_sha256="c" * 64,
            manifest_sha256="d" * 64,
            hardware_models=("shared.meter-v1",),
        ),
    }

    candidates = match_hardware_candidates(
        device_model="shared.meter-v1",
        plugin_id_hint="z.official",
        index=loaded.index,
        installed=installed,
        ledger=store.ledger,
        online=True,
        last_verified_at=loaded.last_verified_at,
    )
    # Only z.official passes: future.lumina (luminaVersion 99), unreviewed.hw / empty.scope (missing hardware-match),
    # old.discontinued (blocked/discontinued), and a.community (installed 3.0.0 > catalog 2.0.0 downgrade) are all excluded!
    assert [c.module_id for c in candidates] == ["z.official"]
    assert candidates[0].device_hint_match is True

    # Offline with index=None MUST NOT fabricate "Verified Local" from local fields
    no_index = match_hardware_candidates(
        device_model="shared.meter-v1",
        index=None,
        installed=installed,
        online=False,
    )
    assert no_index == []


def test_v3_hardware_match_validation_rejects_wildcards_urls_and_duplicates() -> None:
    with pytest.raises(ValueError):
        HardwareMatchDeclaration(device_models=("vendor.*",))
    with pytest.raises(ValueError):
        HardwareMatchDeclaration(device_models=("https://example.com/model",))
    with pytest.raises(ValueError):
        HardwareMatchDeclaration(device_models=("lab.m1", "lab.m1"))
    manifest = WorkshopManifestV3.model_validate({
        "manifestVersion": 3,
        "id": "lab.meter",
        "version": "1.0.0",
        "name": "Lab Meter",
        "entry": "src/index.js",
        "nativeApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
        "hardwareMatch": {"device_models": ["lab.meter-v1"]},
        "futureHarmlessField": {"ok": True},
    })
    assert manifest.id == "lab.meter"


# ---------------------------------------------------------------------------
# 4. P1-06 & P1-08: v3 assets vs v1/v2 isolation, real file integrity check & rollback check
# ---------------------------------------------------------------------------

def test_p1_06_and_p1_08_v3_asset_route_integrity_and_rollback_checks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "workshop-data"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    installer = WorkshopInstaller(data_dir=data_dir)

    # Install a v3 module and a v1 sandbox module
    v3_pkg = _build_v3_package(tmp_path, module_id="lab.v3mod", version="1.0.0", entry_code="export const ok = 1;")
    installer.install_candidate(v3_pkg, source="local", source_repository="local://test", official=False)
    installer.activate("lab.v3mod", "1.0.0")

    v1_pkg_1 = _build_v1_package(tmp_path, module_id="fixture.hello", version="1.0.0")
    v1_pkg_2 = _build_v1_package(tmp_path, module_id="fixture.hello", version="1.1.0")
    installer.install_candidate(v1_pkg_1, source="local", source_repository="local://test", official=False)
    installer.activate("fixture.hello", "1.0.0")
    installer.install_candidate(v1_pkg_2, source="local", source_repository="local://test", official=False)
    installer.activate("fixture.hello", "1.1.0")

    client = TestClient(create_app())

    # Production mode (LUMINA_WORKSHOP_LOCAL_DEV unset): unsigned local v3 package MUST be blocked (403)
    monkeypatch.delenv("LUMINA_WORKSHOP_LOCAL_DEV", raising=False)
    blocked_local = client.get("/api/workshop/v1/v3/modules/lab.v3mod/1.0.0/assets/index.js")
    assert blocked_local.status_code == 403

    # Explicit local dev mode allows local v3 package JS
    monkeypatch.setenv("LUMINA_WORKSHOP_LOCAL_DEV", "1")
    ok_res = client.get("/api/workshop/v1/v3/modules/lab.v3mod/1.0.0/assets/index.js")
    assert ok_res.status_code == 200
    assert "export const ok = 1;" in ok_res.text

    # v3 asset route MUST reject legacy v1/v2 sandbox package (403)
    v1_blocked = client.get("/api/workshop/v1/v3/modules/fixture.hello/1.1.0/assets/ui/index.html")
    assert v1_blocked.status_code == 403

    # Tampering v3 module file MUST fail integrity check with 409
    (installer.version_path("lab.v3mod", "1.0.0") / "index.js").write_text("tampered!", encoding="utf-8")
    tampered_v3 = client.get("/api/workshop/v1/v3/modules/lab.v3mod/1.0.0/assets/index.js")
    assert tampered_v3.status_code == 409

    # Tampering rollback target (1.0.0) of fixture.hello MUST fail installer.rollback!
    (installer.version_path("fixture.hello", "1.0.0") / "ui" / "index.html").write_text("TAMPERED", encoding="utf-8")
    assert installer.verify_version_integrity("fixture.hello", "1.0.0") is False
    with pytest.raises(WorkshopInstallError):
        installer.rollback("fixture.hello")


def test_p1_06_local_dev_route_register_and_fingerprint_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dev_dir = tmp_path / "dev-plugin"
    dev_dir.mkdir()
    entry = dev_dir / "index.js"
    entry.write_text("export function activate() { return 1; }", encoding="utf-8")
    register_v3_local_dev_dir("demo.dev", dev_dir)

    client = TestClient(create_app())
    monkeypatch.delenv("LUMINA_WORKSHOP_LOCAL_DEV", raising=False)
    assert client.get("/api/workshop/v1/v3/local-dev/demo.dev/assets/index.js").status_code == 403
    assert client.get("/api/workshop/v1/v3/local-dev/demo.dev/version").status_code == 403

    monkeypatch.setenv("LUMINA_WORKSHOP_LOCAL_DEV", "1")
    ok = client.get("/api/workshop/v1/v3/local-dev/demo.dev/assets/index.js")
    assert ok.status_code == 200
    fp1 = client.get("/api/workshop/v1/v3/local-dev/demo.dev/version").json()["fingerprint"]
    entry.write_text("export function activate() { return 2; } // changed", encoding="utf-8")
    fp2 = client.get("/api/workshop/v1/v3/local-dev/demo.dev/version").json()["fingerprint"]
    assert fp1 != fp2
    assert client.get("/api/workshop/v1/v3/local-dev/demo.dev/assets/../secret.txt").status_code in (400, 404)


# ---------------------------------------------------------------------------
# 5. P1-09: Real disk-persisted v3 materials (.history backup + fluorescence), storage & KM optical
# ---------------------------------------------------------------------------

def test_p1_09_real_v3_materials_storage_and_km_optical_endpoints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(tmp_path / "ws"))
    client = TestClient(create_app())

    # First material save: no prior file -> backupKey is None, fluorescence > 1.0 preserved
    r1 = client.post(
        "/api/workshop/v1/v3/materials/neon-pink",
        json={"name": "Neon Pink", "reflectance": [0.12, 1.35, 0.88]},
    )
    assert r1.status_code == 200
    assert r1.json()["backupKey"] is None

    # Second save overwrites -> real .history/ backup created on disk!
    r2 = client.post(
        "/api/workshop/v1/v3/materials/neon-pink",
        json={"name": "Neon Pink v2", "reflectance": [0.15, 1.42, 0.90]},
    )
    assert r2.status_code == 200
    assert str(r2.json()["backupKey"]).startswith(".history/neon-pink/")
    backups = client.get("/api/workshop/v1/v3/materials/neon-pink/backups").json()["backups"]
    assert len(backups) == 1
    assert backups[0]["data"]["reflectance"][1] == pytest.approx(1.35)

    # Real disk storage persistence
    assert client.put("/api/workshop/v1/v3/storage/lab.demo/lastCal", json={"value": {"ok": True}}).status_code == 200
    assert client.get("/api/workshop/v1/v3/storage/lab.demo/lastCal").json()["value"] == {"ok": True}

    # Real Kubelka-Munk optical prediction (NOT naive rounding!)
    opt = client.post(
        "/api/workshop/v1/v3/optical/predict",
        json={"inputs": [{"r": 4.2, "g": 55.0, "b": 200.0}], "thicknessMm": 0.4},
    )
    assert opt.status_code == 200
    body = opt.json()
    assert body["modelVersion"] == "kubelka-munk-two-flux-v1"
    pred = body["predictions"][0]
    assert pred["r"] != 4.0  # Real two-flux KM over white backing shifts thin dark layer toward backing


# ---------------------------------------------------------------------------
# 6. publisher-discontinued / low policy
# ---------------------------------------------------------------------------

def test_publisher_discontinued_low_operation_aware_policy() -> None:
    run_existing = evaluate_workshop_version_policy(
        state="blocked",
        revocation_reason_code="publisher-discontinued",
        revocation_severity="low",
        operation="run_existing",
        installed_intact=True,
    )
    assert run_existing.allowed is True
    assert run_existing.discontinued_notice is True

    # Tampered installed_intact=False MUST be blocked even for publisher-discontinued/low
    tampered = evaluate_workshop_version_policy(
        state="blocked",
        revocation_reason_code="publisher-discontinued",
        revocation_severity="low",
        operation="run_existing",
        installed_intact=False,
    )
    assert tampered.allowed is False

    for forbidden_op in ("new_install", "auto_recommend", "rollback_reinstall"):
        decision = evaluate_workshop_version_policy(
            state="blocked",
            revocation_reason_code="publisher-discontinued",
            revocation_severity="low",
            operation=forbidden_op,  # type: ignore[arg-type]
            installed_intact=True,
        )
        assert decision.allowed is False


# ---------------------------------------------------------------------------
# 7. P1-11: Real end-to-end PNG & semi-transparent SVG 3MF + GLB picture frame (56 x 40 x 2.8 mm)
# ---------------------------------------------------------------------------

def _picture_frame_plan(art_w: float, art_h: float, border: float, hole_dia: float, slot_idx: int = 1) -> dict:
    outer_w = art_w + 2 * border
    outer_h = art_h + 2 * border
    back_t = 1.6
    depth = 2.8
    return {
        "planVersion": 1,
        "formId": "builtin.picture-frame/mounted-frame",
        "providerId": "mounted-frame-v1",
        "providerVersion": "1.0.0",
        "sourceRevision": 1,
        "coordinateUnit": "mm",
        "positiveFace": "front",
        "contentLayers": [],
        "parts": [
            {"partId": "frame.backplate", "kind": "backplate", "materialSlotIndex": slot_idx, "originMm": [-border, -border, 0.0], "sizeMm": [outer_w, outer_h, back_t]},
            {"partId": "frame.border.top", "kind": "frame_border", "materialSlotIndex": slot_idx, "originMm": [-border, art_h, back_t], "sizeMm": [outer_w, border, depth - back_t]},
            {"partId": "frame.border.bottom", "kind": "frame_border", "materialSlotIndex": slot_idx, "originMm": [-border, -border, back_t], "sizeMm": [outer_w, border, depth - back_t]},
            {"partId": "frame.border.left", "kind": "frame_border", "materialSlotIndex": slot_idx, "originMm": [-border, 0.0, back_t], "sizeMm": [border, art_h, depth - back_t]},
            {"partId": "frame.border.right", "kind": "frame_border", "materialSlotIndex": slot_idx, "originMm": [art_w, 0.0, back_t], "sizeMm": [border, art_h, depth - back_t]},
            {
                "partId": "frame.hanging_hole",
                "kind": "cylindrical_hole",
                "materialSlotIndex": slot_idx,
                "originMm": [art_w / 2.0, art_h + border / 2.0, 0.0],
                "sizeMm": [hole_dia, hole_dia, depth],
                "holeDiameterMm": hole_dia,
                "holeCenterMm": [art_w / 2.0, art_h + border / 2.0],
            },
        ],
    }


def test_p1_11_real_png_and_translucent_svg_end_to_end_3mf_and_glb_56x40x2_8(tmp_path: Path) -> None:
    lut_path = str(Path("tests/fixtures/lut_regression/必趣&PLAGO&6色RYBWGK.npy"))
    plan = _picture_frame_plan(art_w=40.0, art_h=24.0, border=8.0, hole_dia=4.0, slot_idx=1)

    png_path = tmp_path / "red_80x48.png"
    Image.new("RGBA", (80, 48), (220, 30, 30, 255)).save(png_path)

    svg_path = tmp_path / "red_80x48.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="48" viewBox="0 0 80 48">'
        '<rect x="0" y="0" width="80" height="48" fill="#dc1e1e" fill-opacity="0.5"/>'
        "</svg>",
        encoding="utf-8",
    )

    for label, img_path, mode in (
        ("PNG", str(png_path), ModelingMode.PIXEL),
        ("SVG", str(svg_path), ModelingMode.VECTOR),
    ):
        mf_path, glb_path, _preview, msg, _recipe = generate_final_model(
            image_path=img_path,
            lut_path=lut_path,
            target_width_mm=40.0,
            spacer_thick=1.2,
            structure_mode="Single-sided",
            color_mode="6-Color",
            add_loop=False,
            loop_width=4.0,
            loop_length=8.0,
            loop_hole=2.0,
            loop_pos=None,
            modeling_mode=mode,
            face_orientation="up",
            workshop_form_plan=plan,
        )
        assert mf_path and Path(mf_path).is_file(), f"{label} 3MF failed: {msg}"
        assert glb_path and Path(glb_path).is_file(), f"{label} GLB failed: {msg}"

        glb = trimesh.load(glb_path, file_type="glb")
        mf = trimesh.load(mf_path, file_type="3mf")
        assert np.allclose(glb.extents[:2], [56.0, 40.0], atol=0.35), f"{label} GLB extents={glb.extents}"
        assert np.allclose(mf.extents[:2], [56.0, 40.0], atol=0.35), f"{label} 3MF extents={mf.extents}"
        assert mf.extents[2] >= 2.8 - 0.1 and glb.extents[2] >= 2.8 - 0.1, (
            f"{label} thickness too small: mf={mf.extents[2]}, glb={glb.extents[2]}"
        )
        assert abs(float(mf.extents[2]) - float(glb.extents[2])) < 0.35, (
            f"{label} GLB/3MF Z mismatch: glb={glb.extents[2]} vs mf={mf.extents[2]}"
        )

        # Clean up generated artifacts in outputs/
        Path(mf_path).unlink(missing_ok=True)
        Path(glb_path).unlink(missing_ok=True)

    # Also verify plan validation rejects out-of-range slot and oversized bed footprint
    bad_slot_plan = _picture_frame_plan(40.0, 24.0, 8.0, 4.0, slot_idx=9)
    with pytest.raises(WorkshopFormPlanError):
        assemble_workshop_form_scene(
            trimesh.Scene(),
            {"workshop_form_plan": bad_slot_plan},
            valid_slot_names=["White", "Red"],
        )
    with pytest.raises(WorkshopFormPlanError):
        assemble_workshop_form_scene(
            trimesh.Scene(),
            {"workshop_form_plan": plan},
            valid_slot_names=["White", "Red"],
            bed_bounds_mm=(30.0, 30.0),
        )


# ---------------------------------------------------------------------------
# 8. R3 Regressions: P0-01, P1-06, P1-07, P1-08, P1-11 (Real HTTP E2E)
# ---------------------------------------------------------------------------

def test_r3_p0_01_missing_ledger_floor_recovery_and_catalog_merged_revocations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    import api.routers.workshop as workshop_router

    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    data_dir = tmp_path / "ws-p0"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("LUMINA_WORKSHOP_LOCAL_DEV", "0")

    class _FakeRegClient:
        _keys = {"k1": pub}

    monkeypatch.setattr(workshop_router, "get_workshop_registry_client", lambda: _FakeRegClient())

    # Scenario A: 14(critical) -> delete v3-revocations.json -> 10 MUST be rejected (corrupted/503)
    store = workshop_router._get_v3_registry_store()
    idx14, sig14 = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            14,
            modules=[
                _sample_v3_module(
                    "lab.meter",
                    "1.0.0",
                    device_models=["lab.box-v1"],
                    state="blocked",
                    revocation={
                        "reasonCode": "malware",
                        "severity": "critical",
                        "message": {"zh-CN": "严重撤销", "en-US": "Critical"},
                    },
                )
            ],
        ),
    )
    store.ingest_signed_snapshot(index_bytes=idx14, signature_bytes=sig14)
    ledger_path = data_dir / "v3-registry" / "v3-revocations.json"
    assert ledger_path.is_file()
    ledger_path.unlink()  # Delete ledger while keeping v3-current.json + gen-14!

    reloaded = workshop_router._get_v3_registry_store()
    assert reloaded.ledger.corrupted is True

    client = TestClient(create_app())
    assert client.get("/api/workshop/v1/v3/catalog").status_code == 503

    idx10, sig10 = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            10,
            modules=[_sample_v3_module("lab.meter", "1.0.0", device_models=["lab.box-v1"], state="active")],
        ),
    )
    with pytest.raises(WorkshopRegistryError):
        reloaded.ingest_signed_snapshot(index_bytes=idx10, signature_bytes=sig10)

    # Explicit recovery at seq 15 WITHOUT signed restoration entry MUST preserve seq-14 critical revocation!
    idx15_no_restore, sig15_no_restore = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            15,
            modules=[_sample_v3_module("lab.meter", "1.0.0", device_models=["lab.box-v1"], state="active")],
        ),
    )
    reloaded.ingest_signed_snapshot(
        index_bytes=idx15_no_restore,
        signature_bytes=sig15_no_restore,
        allow_corrupted_recovery=True,
    )
    assert reloaded.ledger.corrupted is False
    assert reloaded.ledger.is_revoked("lab.meter", "1.0.0") is not None

    # Scenario B: 11(critical) -> 12(active without restoration entry): GET /v3/catalog MUST merge effective revocation!
    cat_resp = client.get("/api/workshop/v1/v3/catalog")
    assert cat_resp.status_code == 200
    cat_json = cat_resp.json()
    assert "lab.meter@1.0.0" in cat_json["effective_revocations"]
    ver_obj = cat_json["index"]["modules"][0]["versions"][0]
    assert ver_obj["state"] == "blocked"
    assert ver_obj["revocation"]["reasonCode"] == "malware"


def test_r3_p1_06_cold_start_snapshot_ingest_and_install_registry_v3(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil
    import hashlib
    import api.routers.workshop as workshop_router
    from core.workshop.package_validator import inspect_workshop_package

    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    data_dir = tmp_path / "ws-p1-06"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    monkeypatch.delenv("LUMINA_WORKSHOP_LOCAL_DEV", raising=False)

    pkg_path = _build_v3_package(
        tmp_path,
        module_id="lab.v3only",
        version="1.0.0",
        entry_code="export function activate() { return 'v3-signed'; }",
        device_models=["lab.sensor-v1"],
    )
    inspected = inspect_workshop_package(pkg_path)

    idx_bytes, sig_bytes = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            1,
            modules=[
                _sample_v3_module(
                    "lab.v3only",
                    "1.0.0",
                    device_models=["lab.sensor-v1"],
                    sha256=inspected.archive_sha256,
                    manifest_sha256=inspected.manifest_sha256,
                )
            ],
        ),
    )
    seed_idx = tmp_path / "registry-v3.json"
    seed_sig = tmp_path / "registry-v3.sig"
    seed_idx.write_bytes(idx_bytes)
    seed_sig.write_bytes(sig_bytes)
    monkeypatch.setenv("LUMINA_WORKSHOP_V3_SNAPSHOT_PATH", str(seed_idx))
    monkeypatch.setenv("LUMINA_WORKSHOP_V3_SIGNATURE_PATH", str(seed_sig))

    class _EmptyV1Client:
        _keys = {"k1": pub}

        def refresh(self):
            raise AssertionError("v1 catalog should not be queried for verified v3 module")

    monkeypatch.setattr(workshop_router, "get_workshop_registry_client", lambda: _EmptyV1Client())
    monkeypatch.setattr(
        workshop_router,
        "_download_registry_package_with_retry",
        lambda candidate, **kwargs: Path(
            shutil.copy2(pkg_path, tmp_path / f"dl-{candidate.version}.lumina-workshop")
        ),
    )

    client = TestClient(create_app())
    # Cold start automatically ingests signed v3 snapshot -> verified=True!
    cat = client.get("/api/workshop/v1/v3/catalog")
    assert cat.status_code == 200
    assert cat.json()["verified"] is True

    # POST /install/registry installs the v3-only module without falling back to v1!
    inst_resp = client.post(
        "/api/workshop/v1/install/registry",
        json={"module_id": "lab.v3only", "version": "1.0.0"},
    )
    assert inst_resp.status_code == 200
    act_resp = client.post(
        "/api/workshop/v1/modules/lab.v3only/activate",
        json={"version": "1.0.0"},
    )
    assert act_resp.status_code == 200

    # Production mode allows verified registry v3 package to serve JS (200)!
    js_resp = client.get("/api/workshop/v1/v3/modules/lab.v3only/1.0.0/assets/index.js")
    assert js_resp.status_code == 200
    assert "v3-signed" in js_resp.text


def test_r3_p1_07_intact_false_no_downgrade_and_strict_semver_precedence(tmp_path: Path) -> None:
    priv = Ed25519PrivateKey.generate()
    store = WorkshopV3RegistryStore(keys={"k1": priv.public_key()}, cache_dir=tmp_path)

    # Catalog has 1.0.0-rc.1 listed BEFORE 1.0.0 -> must strictly select 1.0.0!
    mod_rc = _sample_v3_module("lab.semver", "1.0.0-rc.1", device_models=["lab.m1"])
    mod_rel = _sample_v3_module("lab.semver", "1.0.0", device_models=["lab.m1"])
    mod_rc["versions"].append(mod_rel["versions"][0])

    idx, sig = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            1,
            modules=[
                mod_rc,
                _sample_v3_module("lab.downgrade", "1.0.0", device_models=["lab.m1"]),
            ],
        ),
    )
    loaded = store.ingest_signed_snapshot(index_bytes=idx, signature_bytes=sig)

    # Installed 2.0.0 with intact=False when catalog only has 1.0.0 -> MUST NOT recommend downgrade!
    installed = {
        "lab.downgrade": InstalledV3Snapshot(
            module_id="lab.downgrade",
            version="2.0.0",
            source="registry",
            enabled=True,
            intact=False,
            package_sha256="a" * 64,
            manifest_sha256="b" * 64,
            hardware_models=("lab.m1",),
        ),
    }
    candidates = match_hardware_candidates(
        device_model="lab.m1",
        index=loaded.index,
        installed=installed,
        ledger=store.ledger,
        online=True,
    )
    assert [c.module_id for c in candidates] == ["lab.semver"]
    assert candidates[0].version == "1.0.0"


def test_r3_p1_08_legacy_v1_v2_upgrade_reconcile_200_and_tampered_409(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    import api.routers.workshop as workshop_router
    from core.workshop.models import RegistryIndex, RegistryRefreshResult
    from core.workshop.package_validator import inspect_workshop_package

    data_dir = tmp_path / "ws-legacy"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("LUMINA_WORKSHOP_DESKTOP_TOKEN", "test-desktop-token")

    pkg_path = _build_v1_package(tmp_path, module_id="legacy.probe", version="1.0.1")
    inspected = inspect_workshop_package(pkg_path)

    installer = WorkshopInstaller(data_dir=data_dir)
    installer.install_candidate(
        pkg_path,
        source="registry",
        source_repository="https://github.com/example/legacy.probe",
        official=False,
    )
    installer.activate("legacy.probe", "1.0.1")

    # Simulate pre-v3 (f6491c6c7) upgrade: delete integrity record!
    integrity_file = installer._integrity_record_path("legacy.probe", "1.0.1")
    assert integrity_file.is_file()
    integrity_file.unlink()
    assert installer.get_version_integrity_record("legacy.probe", "1.0.1") is None

    # Provide trusted Registry + trusted archive dir
    trusted_dir = tmp_path / "trusted-archives"
    trusted_dir.mkdir()
    (trusted_dir / "legacy.probe-1.0.1.lumina-workshop").write_bytes(pkg_path.read_bytes())
    monkeypatch.setenv("LUMINA_WORKSHOP_TRUSTED_ARCHIVES_DIR", str(trusted_dir))

    reg_index = RegistryIndex.model_validate(
        {
            "schemaVersion": 1,
            "generatedAt": datetime.now(timezone.utc).isoformat(),
            "modules": [
                {
                    "moduleId": "legacy.probe",
                    "repository": "https://github.com/example/legacy.probe",
                    "official": False,
                    "publisher": "Test Lab",
                    "name": {"zh-CN": "Legacy", "en-US": "Legacy"},
                    "description": {"zh-CN": "Legacy", "en-US": "Legacy"},
                    "versions": [
                        {
                            "version": "1.0.1",
                            "releaseTag": "v1.0.1",
                            "assetName": "legacy.probe-1.0.1.lumina-workshop",
                            "downloadUrl": "https://github.com/example/legacy.probe/releases/download/v1.0.1/legacy.probe-1.0.1.lumina-workshop",
                            "assetBytes": pkg_path.stat().st_size,
                            "sha256": inspected.archive_sha256,
                            "manifestSha256": inspected.manifest_sha256,
                            "workshopApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
                            "luminaVersion": {"min": "2.0.0"},
                            "permissions": [],
                            "state": "active",
                            "revocation": None,
                        }
                    ],
                }
            ],
        }
    )

    class _TrustedRegClient:
        _keys = {}

        def refresh(self) -> RegistryRefreshResult:
            return RegistryRefreshResult(source="cache", verified=True, index=reg_index)

    monkeypatch.setattr(workshop_router, "get_workshop_registry_client", lambda: _TrustedRegClient())

    client = TestClient(create_app())
    headers = {"X-Lumina-Workshop-Desktop-Token": "test-desktop-token"}
    # Unmodified legacy install reconciles from trusted archive -> 200 with CSP!
    res_ok = client.get(
        "/api/workshop/v1/modules/legacy.probe/1.0.1/runtime",
        headers=headers,
    )
    assert res_ok.status_code == 200
    assert "Content-Security-Policy" in res_ok.headers
    assert installer.get_version_integrity_record("legacy.probe", "1.0.1") is not None

    # Tampered install with an active integrity record MUST return 409!
    (installer.version_path("legacy.probe", "1.0.1") / "ui" / "index.html").write_text(
        "TAMPERED",
        encoding="utf-8",
    )
    res_tampered = client.get(
        "/api/workshop/v1/modules/legacy.probe/1.0.1/runtime",
        headers=headers,
    )
    assert res_tampered.status_code == 409

    # Legacy pre-v3 install without an integrity sidecar record remains openable
    # so existing users are never locked out after upgrading Lumina!
    integrity_file.unlink()
    res_legacy_ok = client.get(
        "/api/workshop/v1/modules/legacy.probe/1.0.1/runtime",
        headers=headers,
    )
    assert res_legacy_ok.status_code == 200


def test_r3_p1_11_real_http_preview_and_generate_png_and_svg_frame_56x40x2_8(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time
    import xml.etree.ElementTree as ET
    from concurrent.futures import Future
    from api.dependencies import get_file_registry, get_session_store, get_worker_pool
    from api.routers.converter.async_glb import _load_glb_scene_mm, get_glb_status
    from utils.lut_manager import LUTManager

    lut_path = str(Path("tests/fixtures/lut_regression/bambulab_pla_basic_rybw.npy").resolve())
    assert Path(lut_path).is_file()

    plan = _picture_frame_plan(art_w=40.0, art_h=24.0, border=8.0, hole_dia=4.0, slot_idx=1)

    png_path = tmp_path / "red_80x48.png"
    Image.new("RGBA", (80, 48), (220, 30, 30, 255)).save(png_path)

    svg_path = tmp_path / "red_80x48.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="48" viewBox="0 0 80 48">'
        '<rect x="0" y="0" width="80" height="48" fill="#dc1e1e" fill-opacity="0.5"/>'
        "</svg>",
        encoding="utf-8",
    )

    class _SyncPool:
        async def submit_timed(self, fn, *args, **kwargs):
            res = fn(*args, **kwargs)
            return (res, {"queue_wait_ms": 0.0, "worker_ms": 0.0})

    app = create_app()
    sync_pool = _SyncPool()
    app.dependency_overrides[get_worker_pool] = lambda: sync_pool
    monkeypatch.setattr(
        LUTManager,
        "resolve_source_selection",
        staticmethod(lambda **kwargs: (lut_path, "bambulab_pla_basic_rybw")),
    )
    monkeypatch.setattr(
        LUTManager,
        "get_lut_path",
        staticmethod(lambda _name: lut_path),
    )

    client = TestClient(app)
    store = app.dependency_overrides.get(get_session_store, get_session_store)()
    registry = app.dependency_overrides.get(get_file_registry, get_file_registry)()

    def _assert_hole_at_z(scene: trimesh.Scene, z_val: float, label: str) -> None:
        combined = trimesh.util.concatenate(list(scene.geometry.values()))
        sec = combined.section(plane_origin=[0.0, 0.0, z_val], plane_normal=[0.0, 0.0, 1.0])
        assert sec is not None, f"{label}: no cross-section at z={z_val}"
        planar, _ = sec.to_2D()
        hole_found = False
        for loop in planar.discrete:
            pts = np.asarray(loop, dtype=np.float64)
            if len(pts) < 8:
                continue
            span_x = float(pts[:, 0].max() - pts[:, 0].min())
            span_y = float(pts[:, 1].max() - pts[:, 1].min())
            if abs(span_x - 4.0) < 0.35 and abs(span_y - 4.0) < 0.35:
                hole_found = True
                break
        assert hole_found, f"{label}: 4mm hanging hole contour not found at z={z_val}"

    def _to_manifold(mesh: trimesh.Trimesh):
        import manifold3d

        return manifold3d.Manifold(
            manifold3d.Mesh(
                vert_properties=np.asarray(mesh.vertices, dtype=np.float32),
                tri_verts=np.asarray(mesh.faces, dtype=np.uint32),
            )
        )

    def _assert_zero_cross_material_overlap(mf_file: Path, label: str) -> dict[str, trimesh.Trimesh]:
        with zipfile.ZipFile(mf_file, "r") as zf:
            ms_root = ET.fromstring(zf.read("Metadata/model_settings.config").decode("utf-8"))
            model_xml_name = next(
                (n for n in zf.namelist() if n.endswith(".model") and "Objects/" in n),
                "3D/3dmodel.model",
            )
            obj_root = ET.fromstring(zf.read(model_xml_name).decode("utf-8"))

        normal_part_names: dict[str, str] = {}
        for part in ms_root.findall(".//part"):
            if part.attrib.get("subtype") != "normal_part":
                continue
            pid = part.attrib.get("id")
            metas = {m.attrib.get("key"): m.attrib.get("value") for m in part.findall("metadata")}
            if pid:
                normal_part_names[str(pid)] = str(metas.get("name") or pid)

        geoms: dict[str, trimesh.Trimesh] = {}
        for obj_el in obj_root.iter():
            if not obj_el.tag.endswith("}object") and obj_el.tag != "object":
                continue
            oid = str(obj_el.attrib.get("id") or "")
            if normal_part_names and oid not in normal_part_names:
                continue
            verts = []
            tris = []
            for child in obj_el.iter():
                tag = child.tag.rsplit("}", 1)[-1]
                if tag == "vertex":
                    verts.append([float(child.attrib["x"]), float(child.attrib["y"]), float(child.attrib["z"])])
                elif tag == "triangle":
                    tris.append([int(child.attrib["v1"]), int(child.attrib["v2"]), int(child.attrib["v3"])])
            if not verts or not tris:
                continue
            mat_name = normal_part_names.get(oid, oid)
            geoms[mat_name] = trimesh.Trimesh(
                vertices=np.asarray(verts, dtype=np.float64),
                faces=np.asarray(tris, dtype=np.int64),
                process=False,
            )

        assert len(geoms) >= 2, f"{label}: expected >=2 normal material geometries, got {list(geoms)}"
        manifolds = {}
        for name, g in geoms.items():
            m = _to_manifold(g)
            assert m.volume() > 1.0, f"{label}: {name} volume={m.volume()}"
            manifolds[name] = m
        names = sorted(manifolds.keys())
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                inter_vol = float((manifolds[names[i]] ^ manifolds[names[j]]).volume())
                assert inter_vol <= 1e-4, (
                    f"{label}: cross-material overlap between {names[i]} (vol={manifolds[names[i]].volume():.2f}, bounds={geoms[names[i]].bounds.tolist()}) "
                    f"and {names[j]} (vol={manifolds[names[j]].volume():.2f}, bounds={geoms[names[j]].bounds.tolist()}) = {inter_vol:.4f} mm^3; all={list(geoms.keys())}"
                )
        return geoms

    def _assert_glb_preserves_colors(glb_file: Path, label: str) -> None:
        raw_glb = _load_glb_scene_mm(str(glb_file))
        seen_rgbas: list[tuple[str, tuple[int, int, int, int]]] = []
        for gname, g in raw_glb.geometry.items():
            if not isinstance(g, trimesh.Trimesh) or len(g.faces) == 0:
                continue
            vis = getattr(g, "visual", None)
            if vis is None:
                continue
            mat = getattr(vis, "material", None)
            bcf = getattr(mat, "baseColorFactor", None) if mat is not None else None
            if bcf is not None and len(bcf) >= 3:
                arr = np.asarray(bcf, dtype=np.float64)
                if arr.max() <= 1.0:
                    arr = np.clip(np.round(arr * 255.0), 0, 255)
                c = tuple(int(v) for v in arr[:4]) if len(arr) >= 4 else (int(arr[0]), int(arr[1]), int(arr[2]), 255)
                seen_rgbas.append((str(gname), c))
            elif getattr(vis, "defined", False):
                if getattr(vis, "face_colors", None) is not None and len(vis.face_colors) > 0:
                    c = tuple(int(v) for v in vis.face_colors[0][:4])
                    seen_rgbas.append((str(gname), c))
                elif getattr(vis, "vertex_colors", None) is not None and len(vis.vertex_colors) > 0:
                    c = tuple(int(v) for v in vis.vertex_colors[0][:4])
                    seen_rgbas.append((str(gname), c))
        assert seen_rgbas, f"{label}: no colors found in preview GLB"
        # Frame (Red) must not be flattened to gray (210, 210, 210, 255)
        non_gray = [c for _n, c in seen_rgbas if c[:3] != (210, 210, 210)]
        assert non_gray, f"{label}: all GLB meshes were flattened to gray: {seen_rgbas}"
        has_red = any(c[0] > 150 and c[1] < 100 and c[2] < 100 for _n, c in seen_rgbas)
        assert has_red, f"{label}: Red frame color missing in GLB: {seen_rgbas}"

    for face_orientation, positive_face in (("up", "front"), ("down", "back")):
        oriented_plan = {**plan, "positiveFace": positive_face}
        for label, file_path, mime, modeling_mode in (
            (f"PNG-{face_orientation}", png_path, "image/png", "pixel"),
            (f"SVG-{face_orientation}", svg_path, "image/svg+xml", "vector"),
        ):
            with file_path.open("rb") as fh:
                prev_resp = client.post(
                    "/api/convert/preview",
                    files={"image": (file_path.name, fh, mime)},
                    data={
                        "lut_name": "bambulab_pla_basic_rybw",
                        "target_width_mm": "40.0",
                        "color_mode": "4-Color (RYBW)",
                        "modeling_mode": modeling_mode,
                        "workshop_form_plan": json.dumps(oriented_plan),
                    },
                )
            assert prev_resp.status_code == 200, f"{label} preview failed: {prev_resp.text}"
            prev_body = prev_resp.json()
            session_id = prev_body["session_id"]

            glb_url = prev_body.get("preview_glb_url")
            for _ in range(100):
                sess = store.get(session_id) or {}
                st = get_glb_status(sess.get("preview_cache") or {}, session_id, registry)
                if st["status"] == "ready" and st["glb_url"]:
                    glb_url = st["glb_url"]
                    break
                time.sleep(0.05)
            assert glb_url, f"{label}: preview GLB never became ready"
            glb_dl = client.get(glb_url)
            assert glb_dl.status_code == 200
            glb_path = tmp_path / f"{label}_preview.glb"
            glb_path.write_bytes(glb_dl.content)

            glb_scene = _load_glb_scene_mm(str(glb_path))
            assert np.allclose(glb_scene.extents[:2], [56.0, 40.0], atol=0.35), (
                f"{label} preview GLB extents={glb_scene.extents}"
            )
            assert glb_scene.extents[2] >= 2.8, f"{label} preview GLB Z={glb_scene.extents[2]}"
            _assert_hole_at_z(glb_scene, 0.8, f"{label} preview GLB")
            _assert_hole_at_z(glb_scene, float(glb_scene.extents[2]) - 0.4, f"{label} preview GLB")
            _assert_glb_preserves_colors(glb_path, label)

            gen_resp = client.post(
                "/api/convert/generate",
                json={
                    "session_id": session_id,
                    "params": {
                        "lut_name": "bambulab_pla_basic_rybw",
                        "target_width_mm": 40.0,
                        "spacer_thick": 1.2,
                        "structure_mode": "Single-sided",
                        "color_mode": "4-Color (RYBW)",
                        "modeling_mode": modeling_mode,
                        "face_orientation": face_orientation,
                        "add_loop": False,
                        "workshop_form_plan": oriented_plan,
                    },
                },
            )
            assert gen_resp.status_code == 200, f"{label} generate failed: {gen_resp.text}"
            gen_body = gen_resp.json()
            dl_url = gen_body["download_url"]
            mf_dl = client.get(dl_url)
            assert mf_dl.status_code == 200
            mf_path = tmp_path / f"{label}_output.3mf"
            mf_path.write_bytes(mf_dl.content)

            mf_scene = trimesh.load(str(mf_path), file_type="3mf")
            if not isinstance(mf_scene, trimesh.Scene):
                mf_scene = trimesh.Scene(mf_scene)
            assert np.allclose(mf_scene.extents[:2], [56.0, 40.0], atol=0.35), (
                f"{label} 3MF extents={mf_scene.extents}"
            )
            assert mf_scene.extents[2] >= 2.8, f"{label} 3MF Z={mf_scene.extents[2]}"
            _assert_hole_at_z(mf_scene, 0.8, f"{label} 3MF")
            _assert_hole_at_z(mf_scene, float(mf_scene.extents[2]) - 0.4, f"{label} 3MF")

            raw_geoms = _assert_zero_cross_material_overlap(mf_path, label)
            # Verify layer Z order between artwork (White) and frame (Red)
            white_mesh = next((g for n, g in raw_geoms.items() if "white" in n.lower()), None)
            if white_mesh is not None:
                w_min_z = float(white_mesh.bounds[0][2])
                w_max_z = float(white_mesh.bounds[1][2])
                if face_orientation == "up":
                    assert w_min_z >= 1.55, f"{label}: face-up artwork min_z={w_min_z} overlaps backplate"
                else:
                    # Face-down: color layers sit at Z=0..0.4, white backing right above them,
                    # and the 1.6mm frame backplate sits on top of the artwork.
                    assert w_min_z <= 0.50, f"{label}: face-down artwork min_z={w_min_z} too high"
                    assert w_max_z <= float(mf_scene.extents[2]) - 1.50, (
                        f"{label}: face-down artwork max_z={w_max_z} overlaps top backplate (total_z={mf_scene.extents[2]})"
                    )

            with zipfile.ZipFile(mf_path, "r") as zf:
                model_settings_xml = zf.read("Metadata/model_settings.config").decode("utf-8")
            root = ET.fromstring(model_settings_xml)
            red_extruder = None
            for part in root.findall(".//part"):
                metas = {m.attrib.get("key"): m.attrib.get("value") for m in part.findall("metadata")}
                if metas.get("name") == "Red":
                    red_extruder = metas.get("extruder")
                    break
            assert red_extruder == "2", f"{label} 3MF Red extruder={red_extruder}, expected 2"


# ---------------------------------------------------------------------------
# R4 Regression Tests: P0-01 (old ledger restore & missing gen-11 sig) & P1-07 (truncated manifest floor)
# ---------------------------------------------------------------------------


def test_r4_p0_01_old_ledger_restore_and_missing_historical_sig_stay_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    import api.routers.workshop as workshop_router
    from core.workshop.package_validator import inspect_workshop_package

    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    data_dir = tmp_path / "ws-r4-p0-01"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    monkeypatch.delenv("LUMINA_WORKSHOP_LOCAL_DEV", raising=False)

    pkg_path = _build_v3_package(
        tmp_path,
        module_id="lab.meter",
        version="1.0.0",
        entry_code="export function activate() { return 'meter'; }",
    )
    inspected = inspect_workshop_package(pkg_path)
    pkg_sha = hashlib.sha256(pkg_path.read_bytes()).hexdigest()
    manifest_sha = inspected.manifest_sha256

    installer = WorkshopInstaller(data_dir=data_dir)
    installer.install_candidate(
        pkg_path,
        source="registry",
        source_repository="https://registry.example",
        official=True,
    )
    installer.activate("lab.meter", "1.0.0")

    class _FakeRegClient:
        _keys = {"k1": pub}

    monkeypatch.setattr(workshop_router, "get_workshop_registry_client", lambda: _FakeRegClient())

    def _mod(state: str = "active", revocation: dict[str, Any] | None = None) -> dict[str, Any]:
        m = _sample_v3_module(
            "lab.meter",
            "1.0.0",
            device_models=["lab.box-v1"],
            state=state,
            revocation=revocation,
        )
        m["versions"][0]["sha256"] = pkg_sha
        m["versions"][0]["manifestSha256"] = manifest_sha
        return m

    store = workshop_router._get_v3_registry_store()
    ledger_path = data_dir / "v3-registry" / "v3-revocations.json"

    # Gen 10: active -> save backup of gen-10 ledger
    idx10, sig10 = _sign_index(priv, "k1", _sample_v3_index(10, modules=[_mod("active")]))
    store.ingest_signed_snapshot(index_bytes=idx10, signature_bytes=sig10)
    gen10_ledger_backup = ledger_path.read_bytes()

    # Gen 11: critical malware revocation
    idx11, sig11 = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            11,
            modules=[
                _mod(
                    "blocked",
                    {
                        "reasonCode": "malware",
                        "severity": "critical",
                        "message": {"zh-CN": "严重撤销", "en-US": "Critical"},
                    },
                )
            ],
        ),
    )
    store.ingest_signed_snapshot(index_bytes=idx11, signature_bytes=sig11)

    # Gen 12: active without restoration entry
    idx12, sig12 = _sign_index(priv, "k1", _sample_v3_index(12, modules=[_mod("active")]))
    store.ingest_signed_snapshot(index_bytes=idx12, signature_bytes=sig12)

    client = TestClient(create_app())
    assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 409

    # (a) Restore old gen-10 ledger into gen-12 environment -> MUST fail closed (503) everywhere!
    ledger_path.write_bytes(gen10_ledger_backup)
    assert client.get("/api/workshop/v1/v3/catalog").status_code == 503
    assert (
        client.post(
            "/api/workshop/v1/v3/hardware-match",
            json={"device_model": "lab.box-v1", "platform": "web"},
        ).status_code
        == 503
    )
    assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 503

    # (b) Truncate ledger AND remove gen-11 signature file -> explicit recovery 13 MUST be rejected!
    ledger_path.write_text("{", encoding="utf-8")
    gen11_sig = data_dir / "v3-registry" / "gen-11" / "registry-v3.sig"
    assert gen11_sig.is_file()
    gen11_sig.unlink()

    idx13, sig13 = _sign_index(priv, "k1", _sample_v3_index(13, modules=[_mod("active")]))
    with pytest.raises(WorkshopRegistryError):
        workshop_router._get_v3_registry_store().ingest_signed_snapshot(
            index_bytes=idx13,
            signature_bytes=sig13,
            allow_corrupted_recovery=True,
        )
    # Must remain fail-closed (503) and keep blocking JS
    assert client.get("/api/workshop/v1/v3/catalog").status_code == 503
    assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 503


def test_r4_p1_07_truncated_manifest_preserves_installed_version_floor_blocks_downgrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    import api.routers.workshop as workshop_router

    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    data_dir = tmp_path / "ws-r4-p1-07"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    monkeypatch.delenv("LUMINA_WORKSHOP_LOCAL_DEV", raising=False)

    pkg_v2 = _build_v3_package(
        tmp_path,
        module_id="lab.meter",
        version="2.0.0",
        entry_code="export function activate() { return 'v2'; }",
    )
    installer = WorkshopInstaller(data_dir=data_dir)
    installer.install_candidate(
        pkg_v2,
        source="registry",
        source_repository="https://registry.example",
        official=True,
    )
    installer.activate("lab.meter", "2.0.0")

    # Truncate manifest.json of installed 2.0.0
    manifest_path = installer.version_path("lab.meter", "2.0.0") / "manifest.json"
    assert manifest_path.is_file()
    manifest_path.write_text("{", encoding="utf-8")

    class _FakeRegClient:
        _keys = {"k1": pub}

    monkeypatch.setattr(workshop_router, "get_workshop_registry_client", lambda: _FakeRegClient())

    # Catalog only has older 1.0.0
    store = workshop_router._get_v3_registry_store()
    idx, sig = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            1,
            modules=[_sample_v3_module("lab.meter", "1.0.0", device_models=["lab.box-v1"])],
        ),
    )
    store.ingest_signed_snapshot(index_bytes=idx, signature_bytes=sig)

    client = TestClient(create_app())
    cat_resp = client.get("/api/workshop/v1/v3/catalog")
    assert cat_resp.status_code == 200
    installed = cat_resp.json()["installed"]
    assert "lab.meter" in installed
    assert installed["lab.meter"]["version"] == "2.0.0"
    assert installed["lab.meter"]["intact"] is False

    match_resp = client.post(
        "/api/workshop/v1/v3/hardware-match",
        json={"device_model": "lab.box-v1", "platform": "web"},
    )
    assert match_resp.status_code == 200
    assert match_resp.json()["candidates"] == []

    # R5 P1-07: valid JSON empty object `{}` or missing required manifest fields
    # MUST also be treated as corrupted (intact=False), never skipped as legacy!
    for bad_payload in ("{}", '{"name": "broken-only-name"}'):
        manifest_path.write_text(bad_payload, encoding="utf-8")
        cat_resp2 = client.get("/api/workshop/v1/v3/catalog")
        assert cat_resp2.status_code == 200
        installed2 = cat_resp2.json()["installed"]
        assert "lab.meter" in installed2
        assert installed2["lab.meter"]["version"] == "2.0.0"
        assert installed2["lab.meter"]["intact"] is False

        match_resp2 = client.post(
            "/api/workshop/v1/v3/hardware-match",
            json={"device_model": "lab.box-v1", "platform": "web"},
        )
        assert match_resp2.status_code == 200
        assert match_resp2.json()["candidates"] == []


def test_r5_p0_01_foreign_gen12_ledger_swap_and_truncated_history_recovery_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R5 P0-01: all 5 history/ledger integrity scenarios must enforce fail-closed revocations."""
    import hashlib
    import shutil
    import api.routers.workshop as workshop_router

    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    data_dir = tmp_path / "ws-r5-p0-01"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    monkeypatch.delenv("LUMINA_WORKSHOP_LOCAL_DEV", raising=False)

    pkg = _build_v3_package(
        tmp_path,
        module_id="lab.meter",
        version="1.0.0",
        entry_code="export function activate() { return 'ok'; }",
    )
    installer = WorkshopInstaller(data_dir=data_dir)
    installer.install_candidate(
        pkg,
        source="registry",
        source_repository="https://registry.example",
        official=True,
    )
    installer.activate("lab.meter", "1.0.0")

    pkg_sha = hashlib.sha256(pkg.read_bytes()).hexdigest()
    manifest_sha = hashlib.sha256(
        (installer.version_path("lab.meter", "1.0.0") / "manifest.json").read_bytes()
    ).hexdigest()

    class _FakeRegClient:
        _keys = {"k1": pub}

    monkeypatch.setattr(workshop_router, "get_workshop_registry_client", lambda: _FakeRegClient())

    def _mod(state: str, revocation: dict | None = None) -> dict:
        m = _sample_v3_module(
            "lab.meter",
            "1.0.0",
            device_models=["lab.box-v1"],
            state=state,
            revocation=revocation,
        )
        m["versions"][0]["sha256"] = pkg_sha
        m["versions"][0]["manifestSha256"] = manifest_sha
        return m

    store = workshop_router._get_v3_registry_store()
    reg_dir = data_dir / "v3-registry"
    ledger_path = reg_dir / "v3-revocations.json"

    idx10, sig10 = _sign_index(priv, "k1", _sample_v3_index(10, modules=[_mod("active")]))
    store.ingest_signed_snapshot(index_bytes=idx10, signature_bytes=sig10)
    gen10_ledger_backup = ledger_path.read_bytes()

    idx11, sig11 = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            11,
            modules=[
                _mod(
                    "blocked",
                    {
                        "reasonCode": "malware",
                        "severity": "critical",
                        "message": {"zh-CN": "严重撤销", "en-US": "Critical"},
                    },
                )
            ],
        ),
    )
    store.ingest_signed_snapshot(index_bytes=idx11, signature_bytes=sig11)

    idx12, sig12 = _sign_index(priv, "k1", _sample_v3_index(12, modules=[_mod("active")]))
    store.ingest_signed_snapshot(index_bytes=idx12, signature_bytes=sig12)

    client = TestClient(create_app())

    # 1. Complete gen-12: catalog 200 with gen-11 revocation preserved, match empty, JS 409
    cat_ok = client.get("/api/workshop/v1/v3/catalog")
    assert cat_ok.status_code == 200
    assert "lab.meter@1.0.0" in cat_ok.json()["effective_revocations"]
    match_ok = client.post(
        "/api/workshop/v1/v3/hardware-match",
        json={"device_model": "lab.box-v1", "platform": "web"},
    )
    assert match_ok.status_code == 200
    assert match_ok.json()["candidates"] == []
    assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 409

    # Backup clean gen-12 ledger for subsequent scenarios
    gen12_ledger_backup = ledger_path.read_bytes()

    # 2. Restore gen-10 ledger -> 503 everywhere
    ledger_path.write_bytes(gen10_ledger_backup)
    assert client.get("/api/workshop/v1/v3/catalog").status_code == 503
    assert (
        client.post(
            "/api/workshop/v1/v3/hardware-match",
            json={"device_model": "lab.box-v1", "platform": "web"},
        ).status_code
        == 503
    )
    assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 503

    # 3. Anti-example A: another empty cache ingests only the same signed gen-12;
    #    replace local ledger with that native gen-12 ledger (same sequence & digest, empty revocations)
    foreign_cache = tmp_path / "foreign-empty-cache"
    foreign_store = WorkshopV3RegistryStore(keys={"k1": pub}, cache_dir=foreign_cache)
    foreign_store.ingest_signed_snapshot(index_bytes=idx12, signature_bytes=sig12)
    foreign_ledger_bytes = (foreign_cache / "v3-revocations.json").read_bytes()

    ledger_path.write_bytes(foreign_ledger_bytes)
    assert client.get("/api/workshop/v1/v3/catalog").status_code == 503
    assert (
        client.post(
            "/api/workshop/v1/v3/hardware-match",
            json={"device_model": "lab.box-v1", "platform": "web"},
        ).status_code
        == 503
    )
    assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 503

    # Even if attacker also tampers historyFloorSequence to 10 in foreign ledger,
    # cryptographic replay of gen-10/11/12 MUST still reject the missing revocation!
    import json as _json

    forged = _json.loads(foreign_ledger_bytes.decode("utf-8"))
    forged["historyFloorSequence"] = 10
    forged["ingestedSequences"] = [10, 11, 12]
    ledger_path.write_text(_json.dumps(forged), encoding="utf-8")
    assert client.get("/api/workshop/v1/v3/catalog").status_code == 503
    assert (
        client.post(
            "/api/workshop/v1/v3/hardware-match",
            json={"device_model": "lab.box-v1", "platform": "web"},
        ).status_code
        == 503
    )
    assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 503

    # Restore clean ledger before next scenario
    ledger_path.write_bytes(gen12_ledger_backup)
    assert client.get("/api/workshop/v1/v3/catalog").status_code == 200

    # 4. Anti-example B: truncate ledger, delete gen-10 & gen-11 keeping only gen-12 + v3-current.json,
    #    then attempt explicit recovery with gen-13 (no explicit restoration entry) -> MUST reject & stay 503!
    ledger_path.write_text("{", encoding="utf-8")
    shutil.rmtree(reg_dir / "gen-10")
    shutil.rmtree(reg_dir / "gen-11")
    anchor_path = reg_dir / "v3-history-anchor.json"
    if anchor_path.exists():
        anchor_path.unlink()

    idx13, sig13 = _sign_index(priv, "k1", _sample_v3_index(13, modules=[_mod("active")]))
    with pytest.raises(WorkshopRegistryError):
        workshop_router._get_v3_registry_store().ingest_signed_snapshot(
            index_bytes=idx13,
            signature_bytes=sig13,
            allow_corrupted_recovery=True,
        )
    assert client.get("/api/workshop/v1/v3/catalog").status_code == 503
    assert (
        client.post(
            "/api/workshop/v1/v3/hardware-match",
            json={"device_model": "lab.box-v1", "platform": "web"},
        ).status_code
        == 503
    )
    assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 503


def test_r6_p0_01_tampered_revocation_reason_or_severity_blocks_same_origin_js(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R6 P0-01: tampering revocation reasonCode/severity or swapping a native ledger with lower severity must fail-closed (503) including same-origin JS."""
    import hashlib
    import json as _json
    import api.routers.workshop as workshop_router

    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    data_dir = tmp_path / "ws-r6-p0-01"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    monkeypatch.delenv("LUMINA_WORKSHOP_LOCAL_DEV", raising=False)

    pkg = _build_v3_package(
        tmp_path,
        module_id="lab.meter",
        version="1.0.0",
        entry_code="export function activate() { return 'ok'; }",
    )
    installer = WorkshopInstaller(data_dir=data_dir)
    installer.install_candidate(
        pkg,
        source="registry",
        source_repository="https://registry.example",
        official=True,
    )
    installer.activate("lab.meter", "1.0.0")

    pkg_sha = hashlib.sha256(pkg.read_bytes()).hexdigest()
    manifest_sha = hashlib.sha256(
        (installer.version_path("lab.meter", "1.0.0") / "manifest.json").read_bytes()
    ).hexdigest()

    class _FakeRegClient:
        _keys = {"k1": pub}

    monkeypatch.setattr(workshop_router, "get_workshop_registry_client", lambda: _FakeRegClient())

    def _mod(state: str, revocation: dict | None = None) -> dict:
        m = _sample_v3_module(
            "lab.meter",
            "1.0.0",
            device_models=["lab.box-v1"],
            state=state,
            revocation=revocation,
        )
        m["versions"][0]["sha256"] = pkg_sha
        m["versions"][0]["manifestSha256"] = manifest_sha
        return m

    store = workshop_router._get_v3_registry_store()
    reg_dir = data_dir / "v3-registry"
    ledger_path = reg_dir / "v3-revocations.json"

    idx10, sig10 = _sign_index(priv, "k1", _sample_v3_index(10, modules=[_mod("active")]))
    idx11_crit, sig11_crit = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            11,
            modules=[
                _mod(
                    "blocked",
                    {
                        "reasonCode": "malware",
                        "severity": "critical",
                        "message": {"zh-CN": "严重撤销", "en-US": "Critical"},
                    },
                )
            ],
        ),
    )
    idx12, sig12 = _sign_index(priv, "k1", _sample_v3_index(12, modules=[_mod("active")]))

    store.ingest_signed_snapshot(index_bytes=idx10, signature_bytes=sig10)
    store.ingest_signed_snapshot(index_bytes=idx11_crit, signature_bytes=sig11_crit)
    store.ingest_signed_snapshot(index_bytes=idx12, signature_bytes=sig12)
    clean_ledger_bytes = ledger_path.read_bytes()

    client = TestClient(create_app())
    assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 409

    # Scenario A: direct tamper of reasonCode + severity in v3-revocations.json
    tampered = _json.loads(clean_ledger_bytes.decode("utf-8"))
    tampered["revoked"]["lab.meter@1.0.0"]["reasonCode"] = "publisher-discontinued"
    tampered["revoked"]["lab.meter@1.0.0"]["severity"] = "low"
    ledger_path.write_text(_json.dumps(tampered, sort_keys=True, indent=2), encoding="utf-8")

    assert client.get("/api/workshop/v1/v3/catalog").status_code == 503
    assert (
        client.post(
            "/api/workshop/v1/v3/hardware-match",
            json={"device_model": "lab.box-v1", "platform": "web"},
        ).status_code
        == 503
    )
    assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 503

    # Scenario B: swap native ledger generated with same gen-10/12 and a lower-severity signed gen-11
    idx11_low, sig11_low = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            11,
            modules=[
                _mod(
                    "blocked",
                    {
                        "reasonCode": "publisher-discontinued",
                        "severity": "low",
                        "message": {"zh-CN": "下线", "en-US": "Discontinued"},
                    },
                )
            ],
        ),
    )
    alt_cache = tmp_path / "alt-low-rev-cache"
    alt_store = WorkshopV3RegistryStore(keys={"k1": pub}, cache_dir=alt_cache)
    alt_store.ingest_signed_snapshot(index_bytes=idx10, signature_bytes=sig10)
    alt_store.ingest_signed_snapshot(index_bytes=idx11_low, signature_bytes=sig11_low)
    alt_store.ingest_signed_snapshot(index_bytes=idx12, signature_bytes=sig12)
    ledger_path.write_bytes((alt_cache / "v3-revocations.json").read_bytes())

    assert client.get("/api/workshop/v1/v3/catalog").status_code == 503
    assert (
        client.post(
            "/api/workshop/v1/v3/hardware-match",
            json={"device_model": "lab.box-v1", "platform": "web"},
        ).status_code
        == 503
    )
    assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 503

    # Restoring original ledger immediately recovers 200/200/409
    ledger_path.write_bytes(clean_ledger_bytes)
    assert client.get("/api/workshop/v1/v3/catalog").status_code == 200
    match_ok = client.post(
        "/api/workshop/v1/v3/hardware-match",
        json={"device_model": "lab.box-v1", "platform": "web"},
    )
    assert match_ok.status_code == 200
    assert match_ok.json()["candidates"] == []
    assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 409


@pytest.mark.parametrize(
    ("legacy_seqs", "next_seqs"),
    [
        ([8, 9, 10], [12, 13]),
        ([10, 11, 12], [13]),
    ],
)
def test_r6_p1_03_legacy_r4_multigen_cache_upgrade_preserves_all_verified_generations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    legacy_seqs: list[int],
    next_seqs: list[int],
) -> None:
    """R6 P1-03: upgrading an R4 cache (without historyFloorSequence/ingestedSequences/anchor) must migrate all local verified gen-* and keep catalog/match/JS at 200."""
    import hashlib
    import json as _json
    import api.routers.workshop as workshop_router

    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    data_dir = tmp_path / f"ws-r6-p1-03-{'-'.join(map(str, legacy_seqs))}"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    monkeypatch.delenv("LUMINA_WORKSHOP_LOCAL_DEV", raising=False)

    pkg = _build_v3_package(
        tmp_path,
        module_id="lab.meter",
        version="1.0.0",
        entry_code="export function activate() { return 'ok'; }",
    )
    installer = WorkshopInstaller(data_dir=data_dir)
    installer.install_candidate(
        pkg,
        source="registry",
        source_repository="https://registry.example",
        official=True,
    )
    installer.activate("lab.meter", "1.0.0")

    pkg_sha = hashlib.sha256(pkg.read_bytes()).hexdigest()
    manifest_sha = hashlib.sha256(
        (installer.version_path("lab.meter", "1.0.0") / "manifest.json").read_bytes()
    ).hexdigest()

    class _FakeRegClient:
        _keys = {"k1": pub}

    monkeypatch.setattr(workshop_router, "get_workshop_registry_client", lambda: _FakeRegClient())

    def _mod() -> dict:
        m = _sample_v3_module(
            "lab.meter",
            "1.0.0",
            device_models=["lab.box-v1"],
            state="active",
        )
        m["versions"][0]["sha256"] = pkg_sha
        m["versions"][0]["manifestSha256"] = manifest_sha
        return m

    store = workshop_router._get_v3_registry_store()
    reg_dir = data_dir / "v3-registry"

    for seq in legacy_seqs:
        idx_b, sig_b = _sign_index(priv, "k1", _sample_v3_index(seq, modules=[_mod()]))
        store.ingest_signed_snapshot(index_bytes=idx_b, signature_bytes=sig_b)

    # Convert on-disk metadata to exact R4 legacy format (no historyFloorSequence, no ingestedSequences, no v3-history-anchor.json)
    anchor_path = reg_dir / "v3-history-anchor.json"
    if anchor_path.exists():
        anchor_path.unlink()
    ledger_path = reg_dir / "v3-revocations.json"
    legacy_ledger = _json.loads(ledger_path.read_text(encoding="utf-8"))
    legacy_ledger.pop("historyFloorSequence", None)
    legacy_ledger.pop("ingestedSequences", None)
    ledger_path.write_text(_json.dumps(legacy_ledger, sort_keys=True, indent=2), encoding="utf-8")

    current_path = reg_dir / "v3-current.json"
    legacy_current = _json.loads(current_path.read_text(encoding="utf-8"))
    legacy_current.pop("historyFloorSequence", None)
    legacy_current.pop("ingestedSequences", None)
    current_path.write_text(_json.dumps(legacy_current, sort_keys=True), encoding="utf-8")

    client = TestClient(create_app())

    # Initial read on legacy R4 cache must succeed (200/200/200)
    assert client.get("/api/workshop/v1/v3/catalog").status_code == 200
    init_match = client.post(
        "/api/workshop/v1/v3/hardware-match",
        json={"device_model": "lab.box-v1", "platform": "web"},
    )
    assert init_match.status_code == 200
    assert init_match.json()["candidates"][0]["action"] == "connect"
    assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 200

    # Normal production ingest of subsequent generations must migrate all local verified gen-* and keep all 3 endpoints 200
    expected_seqs = list(legacy_seqs)
    for seq in next_seqs:
        idx_b, sig_b = _sign_index(priv, "k1", _sample_v3_index(seq, modules=[_mod()]))
        resp = client.post(
            "/api/workshop/v1/v3/catalog/ingest",
            json={
                "index_json": idx_b.decode("utf-8"),
                "signature_json": sig_b.decode("utf-8"),
            },
        )
        assert resp.status_code == 200, resp.text
        expected_seqs.append(seq)

        migrated = _json.loads(ledger_path.read_text(encoding="utf-8"))
        assert migrated["historyFloorSequence"] == min(legacy_seqs)
        assert migrated["ingestedSequences"] == expected_seqs

        assert client.get("/api/workshop/v1/v3/catalog").status_code == 200
        match_resp = client.post(
            "/api/workshop/v1/v3/hardware-match",
            json={"device_model": "lab.box-v1", "platform": "web"},
        )
        assert match_resp.status_code == 200
        assert match_resp.json()["candidates"][0]["action"] == "connect"
        assert client.get("/api/workshop/v1/v3/modules/lab.meter/1.0.0/assets/index.js").status_code == 200


def test_r2_audit_catalog_path_coercion_cache_refresh_corrupt_storage_and_slot_color_lookup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import api.routers.workshop as workshop_router
    from core.pipeline.workshop_form_assembly import _resolve_slot_rgba

    # 1. Dual slot_name + slot_index lookup and strict missing-color reporting
    assert _resolve_slot_rgba("Red", {0: (255, 255, 255), 1: (193, 46, 31)}, slot_index=1) == [193, 46, 31, 255]
    assert _resolve_slot_rgba("Red", {"Red": (193, 46, 31)}, valid_slot_names=["White", "Red"]) == [193, 46, 31, 255]
    with pytest.raises(WorkshopFormPlanError, match="Missing preview color"):
        _resolve_slot_rgba("Blue", {0: (255, 255, 255)}, slot_index=3, strict=True)

    # 2. String get_asset_path does not raise AttributeError and cache hit refreshes newer revocations
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    data_dir = tmp_path / "ws-r2"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("LUMINA_WORKSHOP_LOCAL_DEV", "0")

    class _FakeRegClient:
        _keys = {"k1": pub}

    monkeypatch.setattr(workshop_router, "get_workshop_registry_client", lambda: _FakeRegClient())

    bundle_dir = tmp_path / "bundled-v3"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    idx10, sig10 = _sign_index(
        priv,
        "k1",
        _sample_v3_index(10, modules=[_sample_v3_module("lab.meter", "1.0.0", state="active")]),
    )
    (bundle_dir / "registry-v3.json").write_bytes(idx10)
    (bundle_dir / "registry-v3.sig").write_bytes(sig10)

    # Return str (matching real config.get_asset_path) to verify Path(...) coercion
    monkeypatch.setattr(
        workshop_router,
        "get_asset_path",
        lambda rel: str(bundle_dir / Path(rel).name),
    )

    store = workshop_router._get_v3_registry_store()
    loaded10 = workshop_router._load_or_bootstrap_v3_catalog(store)
    assert loaded10 is not None and loaded10.index.sequence == 10

    # Replace bundled snapshot with seq 11 revocation; cached seq 10 must refresh to seq 11
    idx11, sig11 = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            11,
            modules=[
                _sample_v3_module(
                    "lab.meter",
                    "1.0.0",
                    state="blocked",
                    revocation={
                        "reasonCode": "security",
                        "severity": "critical",
                        "message": {"zh-CN": "安全撤销", "en-US": "Security revocation"},
                    },
                )
            ],
        ),
    )
    (bundle_dir / "registry-v3.json").write_bytes(idx11)
    (bundle_dir / "registry-v3.sig").write_bytes(sig11)

    loaded11 = workshop_router._load_or_bootstrap_v3_catalog(store)
    assert loaded11 is not None and loaded11.index.sequence == 11
    assert store.ledger.is_revoked("lab.meter", "1.0.0") is not None

    # 3. Corrupted v3-storage.json is preserved and returns 500 instead of silent overwrite
    client = TestClient(create_app())
    storage_file = workshop_router._v3_storage_file("lab.meter")
    corrupt_content = "{corrupt-json"
    storage_file.write_text(corrupt_content, encoding="utf-8")
    put_resp = client.put("/api/workshop/v1/v3/storage/lab.meter/pref", json={"value": 42})
    assert put_resp.status_code == 500
    assert storage_file.read_text(encoding="utf-8") == corrupt_content


def test_r3_archive_integrity_enforcement_and_custom_mjs_entry_passthrough(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    import api.routers.workshop as workshop_router
    from core.workshop.package_validator import inspect_workshop_package

    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    data_dir = tmp_path / "ws-r3"
    monkeypatch.setenv("LUMINA_WORKSHOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("LUMINA_WORKSHOP_LOCAL_DEV", "0")

    class _FakeRegClient:
        _keys = {"k1": pub}

    monkeypatch.setattr(workshop_router, "get_workshop_registry_client", lambda: _FakeRegClient())

    pkg_path = _build_v3_package(
        tmp_path,
        module_id="lab.mjsmeter",
        version="1.0.0",
        entry="plugin.mjs",
        entry_code="export function activate() { return 'mjs-ok'; }\n",
        device_models=["lab.mjs-v1"],
    )
    inspected = inspect_workshop_package(pkg_path)

    installer = WorkshopInstaller(data_dir=data_dir)
    installer.install_candidate(
        pkg_path,
        source="registry",
        source_repository="https://registry.lumina.example/lab.mjsmeter",
        official=False,
    )
    installer.activate("lab.mjsmeter", "1.0.0")
    # Simulate workshop router deleting the temporary downloaded package after install
    pkg_path.unlink()

    trusted_archive = data_dir / "archives" / "lab.mjsmeter-1.0.0.zip"
    assert trusted_archive.is_file()

    mod_entry = _sample_v3_module(
        "lab.mjsmeter",
        "1.0.0",
        device_models=["lab.mjs-v1"],
        state="active",
    )
    mod_entry["versions"][0]["sha256"] = inspected.archive_sha256
    mod_entry["versions"][0]["manifestSha256"] = inspected.manifest_sha256
    idx_b, sig_b = _sign_index(priv, "k1", _sample_v3_index(20, modules=[mod_entry]))
    store = workshop_router._get_v3_registry_store()
    store.ingest_signed_snapshot(index_bytes=idx_b, signature_bytes=sig_b)

    client = TestClient(create_app())

    # 1. Catalog exposes verified manifest entry ("plugin.mjs") and asset route serves 200 (index.js is 404)
    cat_resp = client.get("/api/workshop/v1/v3/catalog")
    assert cat_resp.status_code == 200
    installed_snap = cat_resp.json()["installed"]["lab.mjsmeter"]
    assert installed_snap["entry"] == "plugin.mjs"
    assert installed_snap["intact"] is True

    mjs_resp = client.get("/api/workshop/v1/v3/modules/lab.mjsmeter/1.0.0/assets/plugin.mjs")
    assert mjs_resp.status_code == 200
    assert "mjs-ok" in mjs_resp.text
    assert client.get("/api/workshop/v1/v3/modules/lab.mjsmeter/1.0.0/assets/index.js").status_code == 404

    # 2. Tampering installed file AND forging local integrity record is rejected by signed archive check (409, never 500)
    installed_mjs = installer.version_path("lab.mjsmeter", "1.0.0") / "plugin.mjs"
    original_mjs_bytes = installed_mjs.read_bytes()
    tampered_bytes = b"export function activate() { return 'tampered'; }\n"
    installed_mjs.write_bytes(tampered_bytes)

    integrity_file = data_dir / "integrity" / "lab.mjsmeter@1.0.0.json"
    original_integrity_text = integrity_file.read_text(encoding="utf-8")
    forged_record = json.loads(original_integrity_text)
    forged_record["files"]["plugin.mjs"] = hashlib.sha256(tampered_bytes).hexdigest()
    integrity_file.write_text(json.dumps(forged_record, sort_keys=True), encoding="utf-8")

    tampered_resp = client.get("/api/workshop/v1/v3/modules/lab.mjsmeter/1.0.0/assets/plugin.mjs")
    assert tampered_resp.status_code == 409

    # Restore installed file & integrity record -> 200 again
    installed_mjs.write_bytes(original_mjs_bytes)
    integrity_file.write_text(original_integrity_text, encoding="utf-8")
    assert client.get("/api/workshop/v1/v3/modules/lab.mjsmeter/1.0.0/assets/plugin.mjs").status_code == 200

    # 3. Corrupting or deleting trusted archive rejects asset serving cleanly with 409 (never 500)
    original_archive_bytes = trusted_archive.read_bytes()
    trusted_archive.write_bytes(b"corrupted-zip-data")
    assert client.get("/api/workshop/v1/v3/modules/lab.mjsmeter/1.0.0/assets/plugin.mjs").status_code == 409
    trusted_archive.unlink()
    assert client.get("/api/workshop/v1/v3/modules/lab.mjsmeter/1.0.0/assets/plugin.mjs").status_code == 409

    # Restore archive and verify uninstall cleans up both archive & integrity record
    trusted_archive.write_bytes(original_archive_bytes)
    assert client.get("/api/workshop/v1/v3/modules/lab.mjsmeter/1.0.0/assets/plugin.mjs").status_code == 200
    installer.uninstall("lab.mjsmeter")
    assert not trusted_archive.exists()
    assert not integrity_file.exists()
