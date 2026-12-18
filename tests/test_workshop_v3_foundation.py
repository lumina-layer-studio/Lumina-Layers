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
    entry_code: str = "export function activate() {}",
    device_models: list[str] | None = None,
) -> Path:
    manifest: dict = {
        "manifestVersion": 3,
        "id": module_id,
        "version": version,
        "name": {"zh-CN": "V3 示例", "en-US": "V3 Demo"},
        "entry": "index.js",
        "nativeApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
        "requiredCapabilities": ["ui"],
    }
    if device_models:
        manifest["hardwareMatch"] = {"device_models": device_models}
    archive = dest / f"{module_id}-{version}.lumina-workshop"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("index.js", entry_code)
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

    # v3 asset route serves valid v3 module JS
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
        assert np.allclose(glb.extents, [56.0, 40.0, 2.8], atol=0.35), f"{label} GLB extents={glb.extents}"
        assert np.allclose(mf.extents, [56.0, 40.0, 2.8], atol=0.35), f"{label} 3MF extents={mf.extents}"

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
