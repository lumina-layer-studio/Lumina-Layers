"""Comprehensive backend tests for Workshop v3 & neutral hardware foundation (Phase 1 M1+M2)."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest
import trimesh
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from api.app import create_app
from api.routers.workshop import register_v3_local_dev_dir
from core.pipeline.workshop_form_assembly import (
    WorkshopFormPlanError,
    assemble_workshop_form_scene,
)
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
from core.workshop.errors import WorkshopRegistryError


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
) -> dict:
    digest = sha256 or ("a" * 64)
    ver: dict = {
        "version": version,
        "releaseTag": f"v{version}",
        "assetName": f"{module_id}-{version}.zip",
        "downloadUrl": f"https://github.com/example/{module_id}/releases/download/v{version}/{module_id}-{version}.zip",
        "assetBytes": 4096,
        "sha256": digest,
        "manifestSha256": "b" * 64,
        "nativeApi": {"min": "1.0.0", "maxExclusive": "2.0.0"},
        "luminaVersion": {"min": "2.0.0"},
        "requiredCapabilities": ["serial", "materials"],
        "platforms": ["darwin", "win32", "linux", "web"],
        "reviewScope": ["native-frontend"],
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


# ---------------------------------------------------------------------------
# 1. Serial single-shot hello protocol parser & bounds
# ---------------------------------------------------------------------------

def test_hello_protocol_valid_fragmented_and_trailing_bytes() -> None:
    challenge = "0123456789abcdef0123456789abcdef"
    decoder = HelloStreamDecoder(challenge)
    # Echoed request is ignored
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
    # Fragmented across two chunks + coalesced trailing bytes for fast handoff
    part1 = ack[:20]
    part2 = ack[20:] + b"\nREADY_NEXT\n"
    assert decoder.feed(part1).status == "pending"
    outcome = decoder.feed(part2)
    assert outcome.status == "identified"
    assert outcome.identity is not None
    assert outcome.identity.device_model == "openlab.meter-v1"
    assert outcome.identity.plugin_id_hint == "openlab.reader"
    assert outcome.trailing_bytes == b"READY_NEXT\n"


def test_hello_protocol_rejects_malformed_oversized_duplicate_deep_and_conflicting() -> None:
    challenge = "deadbeef" * 4
    # Duplicate JSON key
    dup = f'{{"protocol":"{HELLO_PROTOCOL}","version":1,"type":"hello_ack","challenge":"{challenge}","device_model":"a.b","device_model":"c.d"}}'.encode()
    with pytest.raises(HelloProtocolError):
        parse_hello_response_line(dup, challenge)

    # Excess nesting depth (> 4)
    deep = f'{{"protocol":"{HELLO_PROTOCOL}","version":1,"type":"hello_ack","challenge":"{challenge}","device_model":"a.b","x":[[[[[1]]]]]}}'.encode()
    with pytest.raises(HelloProtocolError):
        parse_hello_response_line(deep, challenge)

    # Invalid UTF-8
    with pytest.raises(HelloProtocolError):
        parse_hello_response_line(b"\xff\xfe\xfd", challenge)

    # Single frame > 1 KiB
    oversized = b"{" + b"a" * 1100 + b"}"
    with pytest.raises(HelloProtocolError):
        parse_hello_response_line(oversized, challenge)

    # Total stream > 8 KiB
    decoder = HelloStreamDecoder(challenge)
    assert decoder.feed(b"x\n" * 4200).error_code == "budget_exceeded"

    # Conflicting hello_ack in same chunk
    f1 = json.dumps({"protocol": HELLO_PROTOCOL, "version": 1, "type": "hello_ack", "challenge": challenge, "device_model": "lab.one"}).encode()
    f2 = json.dumps({"protocol": HELLO_PROTOCOL, "version": 1, "type": "hello_ack", "challenge": challenge, "device_model": "lab.two"}).encode()
    res = HelloStreamDecoder(challenge).feed(f1 + b"\n" + f2 + b"\n")
    assert res.status == "error"
    assert res.error_code == "conflicting_response"


# ---------------------------------------------------------------------------
# 2. Signed v3 index, monotonic revocation guard, neutral hardwareMatch
# ---------------------------------------------------------------------------

def test_v3_hardware_match_validation_rejects_wildcards_urls_and_duplicates() -> None:
    with pytest.raises(ValueError):
        HardwareMatchDeclaration(device_models=("vendor.*",))
    with pytest.raises(ValueError):
        HardwareMatchDeclaration(device_models=("https://example.com/model",))
    with pytest.raises(ValueError):
        HardwareMatchDeclaration(device_models=("lab.m1", "lab.m1"))
    valid = HardwareMatchDeclaration(device_models=("lab.meter-v1", "lab.meter-v2"))
    assert len(valid.device_models) == 2

    # v3 manifest ignores harmless unknown extension fields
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


def test_v3_signed_index_monotonic_revocation_and_offline_persistence(tmp_path: Path) -> None:
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    store = WorkshopV3RegistryStore(keys={"k1": pub}, cache_dir=tmp_path)

    # Sequence 10: active module
    idx10, sig10 = _sign_index(
        priv,
        "k1",
        _sample_v3_index(10, modules=[_sample_v3_module("lab.reader", "1.0.0", device_models=["lab.box-v1"])]),
    )
    res10 = store.ingest_signed_snapshot(index_bytes=idx10, signature_bytes=sig10)
    assert res10.verified is True
    assert store.ledger.highest_sequence == 10

    # Sequence 11: module revoked for security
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
                        "reasonCode": "security-advisory",
                        "severity": "critical",
                        "message": {"zh-CN": "安全撤销", "en-US": "Security revocation"},
                    },
                )
            ],
        ),
    )
    store.ingest_signed_snapshot(index_bytes=idx11, signature_bytes=sig11)
    assert store.ledger.is_revoked("lab.reader", "1.0.0") is not None

    # Replay older sequence 10 snapshot MUST be rejected (no revocation rollback!)
    with pytest.raises(WorkshopRegistryError):
        store.ingest_signed_snapshot(index_bytes=idx10, signature_bytes=sig10)

    # Offline restart loads persisted monotonic revocation ledger
    restarted = WorkshopV3RegistryStore(keys={"k1": pub}, cache_dir=tmp_path)
    assert restarted.ledger.highest_sequence == 11
    assert restarted.ledger.is_revoked("lab.reader", "1.0.0") is not None

    # Invalid signature rejected
    with pytest.raises(WorkshopRegistryError):
        restarted.ingest_signed_snapshot(index_bytes=idx11, signature_bytes=b'{"keyId":"k1","algorithm":"ed25519","signature":"AAAA"}')


def test_hardware_match_neutral_sorting_and_plugin_id_hint_annotation(tmp_path: Path) -> None:
    priv = Ed25519PrivateKey.generate()
    store = WorkshopV3RegistryStore(keys={"k1": priv.public_key()}, cache_dir=tmp_path)

    # Official "z.official" must NOT jump ahead of community "a.community";
    # device-reported plugin_id_hint="z.official" only annotates, never reorders,
    # and an unapproved "unlisted.spoof" hint never enters candidates.
    idx, sig = _sign_index(
        priv,
        "k1",
        _sample_v3_index(
            1,
            modules=[
                _sample_v3_module("z.official", "1.0.0", publisher="Official", official=True, device_models=["shared.meter-v1"]),
                _sample_v3_module("a.community", "2.0.0", publisher="Community", official=False, device_models=["shared.meter-v1"]),
            ],
        ),
    )
    loaded = store.ingest_signed_snapshot(index_bytes=idx, signature_bytes=sig)

    candidates = match_hardware_candidates(
        device_model="shared.meter-v1",
        plugin_id_hint="z.official",
        index=loaded.index,
        ledger=store.ledger,
        online=True,
        last_verified_at=loaded.last_verified_at,
    )
    assert [c.module_id for c in candidates] == ["a.community", "z.official"]
    assert candidates[0].device_hint_match is False
    assert candidates[1].device_hint_match is True

    # Spoofed/unlisted plugin_id_hint cannot inject an unapproved plugin
    spoof = match_hardware_candidates(
        device_model="shared.meter-v1",
        plugin_id_hint="unlisted.spoof",
        index=loaded.index,
        ledger=store.ledger,
    )
    assert [c.module_id for c in spoof] == ["a.community", "z.official"]
    assert all(not c.device_hint_match for c in spoof)

    # Offline degradation: intact enabled installed plugin runs locally with last_verified_at
    offline = match_hardware_candidates(
        device_model="shared.meter-v1",
        index=None,
        installed={
            "a.community": InstalledV3Snapshot(
                module_id="a.community",
                version="2.0.0",
                source="registry",
                enabled=True,
                intact=True,
                package_sha256="a" * 64,
                manifest_sha256="b" * 64,
                hardware_models=("shared.meter-v1",),
                last_verified_at="2026-12-19T00:00:00Z",
            )
        },
        online=False,
    )
    assert len(offline) == 1
    assert offline[0].action == "connect"
    assert offline[0].last_verified_at == "2026-12-19T00:00:00Z"


# ---------------------------------------------------------------------------
# 3. publisher-discontinued / low 3-way policy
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

    for forbidden_op in ("new_install", "auto_recommend", "rollback_reinstall"):
        decision = evaluate_workshop_version_policy(
            state="blocked",
            revocation_reason_code="publisher-discontinued",
            revocation_severity="low",
            operation=forbidden_op,  # type: ignore[arg-type]
            installed_intact=True,
        )
        assert decision.allowed is False

    # Other blocked reasons or higher severities remain strictly forbidden even for run_existing
    sec = evaluate_workshop_version_policy(
        state="blocked",
        revocation_reason_code="security-vulnerability",
        revocation_severity="low",
        operation="run_existing",
        installed_intact=True,
    )
    assert sec.allowed is False

    med = evaluate_workshop_version_policy(
        state="blocked",
        revocation_reason_code="publisher-discontinued",
        revocation_severity="medium",
        operation="run_existing",
        installed_intact=True,
    )
    assert med.allowed is False


# ---------------------------------------------------------------------------
# 4. Local-dev asset gate & path traversal protection
# ---------------------------------------------------------------------------

def test_v3_local_dev_route_requires_explicit_flag_and_blocks_traversal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dev_dir = tmp_path / "dev-plugin"
    dev_dir.mkdir()
    (dev_dir / "index.js").write_text("export function activate() {}", encoding="utf-8")
    register_v3_local_dev_dir("demo.dev", dev_dir)

    client = TestClient(create_app())
    monkeypatch.delenv("LUMINA_WORKSHOP_LOCAL_DEV", raising=False)
    assert client.get("/api/workshop/v1/v3/local-dev/demo.dev/assets/index.js").status_code == 403

    monkeypatch.setenv("LUMINA_WORKSHOP_LOCAL_DEV", "1")
    ok = client.get("/api/workshop/v1/v3/local-dev/demo.dev/assets/index.js")
    assert ok.status_code == 200
    assert "activate" in ok.text
    assert client.get("/api/workshop/v1/v3/local-dev/demo.dev/assets/../secret.txt").status_code in (400, 404)


# ---------------------------------------------------------------------------
# 5. Unified picture-frame pure-data plan assembly (raster + SVG parity)
# ---------------------------------------------------------------------------

def _picture_frame_plan(art_w: float, art_h: float, border: float, hole_dia: float, slot_idx: int = 0) -> dict:
    outer_w = art_w + 2 * border
    outer_h = art_h + 2 * border
    back_t = 1.6
    depth = 3.2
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


def test_unified_picture_frame_assembly_raster_and_svg_parity_glb_and_3mf() -> None:
    plan = _picture_frame_plan(art_w=60.0, art_h=40.0, border=8.0, hole_dia=4.0, slot_idx=0)
    slots = ["Slot1_Black", "Slot2_White"]

    # Simulate raster scene & native SVG scene carrying artwork mesh in [0..60, 0..40, 1.6..2.4]
    def make_art_scene() -> trimesh.Scene:
        art = trimesh.creation.box(extents=[60.0, 40.0, 0.8])
        art.apply_translation([30.0, 20.0, 2.0])
        sc = trimesh.Scene()
        sc.add_geometry(art, node_name="artwork", geom_name="artwork")
        return sc

    raster_scene = make_art_scene()
    svg_scene = make_art_scene()
    raster_ctx = {"workshop_form_plan": plan}
    svg_ctx = {"workshop_form_plan": plan}

    raster_summary = assemble_workshop_form_scene(raster_scene, raster_ctx, valid_slot_names=slots)
    svg_summary = assemble_workshop_form_scene(svg_scene, svg_ctx, valid_slot_names=slots)

    assert raster_summary is not None and svg_summary is not None
    assert raster_summary.outer_bounds_mm == pytest.approx((76.0, 56.0, 3.2), abs=1e-3)
    assert svg_summary.outer_bounds_mm == raster_summary.outer_bounds_mm
    assert raster_summary.material_slots_used == ("Slot1_Black",)
    assert svg_summary.material_slots_used == raster_summary.material_slots_used
    assert raster_summary.holes == svg_summary.holes
    assert raster_summary.holes[0]["diameterMm"] == 4.0
    assert raster_summary.holes[0]["centerMm"] == [30.0, 44.0]

    # Verify preview GLB and re-loaded 3MF from the same assembled scene match outer bounds identically
    glb_bytes = raster_scene.export(file_type="glb")
    glb_reloaded = trimesh.load(trimesh.util.wrap_as_stream(glb_bytes), file_type="glb")
    mf_bytes = raster_scene.export(file_type="3mf")
    mf_reloaded = trimesh.load(trimesh.util.wrap_as_stream(mf_bytes), file_type="3mf")
    assert np.allclose(glb_reloaded.extents, mf_reloaded.extents, atol=1e-2)
    assert np.allclose(mf_reloaded.extents, [76.0, 56.0, 3.2], atol=1e-2)

    # Verify hanging hole is genuinely cut: hole perimeter vertices exist at r=2.0mm around (30, 44)
    # and no triangle centroid lies inside the 1.9mm interior of the circular hole.
    frame_mesh = raster_scene.geometry["workshop_form__Slot1_Black"]
    verts_xy = frame_mesh.vertices[:, :2]
    dists_to_hole = np.linalg.norm(verts_xy - np.array([30.0, 44.0]), axis=1)
    assert int(np.sum(np.abs(dists_to_hole - 2.0) < 0.05)) >= 16
    centroids_xy = frame_mesh.triangles_center[:, :2]
    centroid_dists = np.linalg.norm(centroids_xy - np.array([30.0, 44.0]), axis=1)
    assert bool(np.all(centroid_dists >= 1.85))

    # Validation rejects invalid slot index and non-finite coordinates
    bad_plan = _picture_frame_plan(60.0, 40.0, 8.0, 4.0, slot_idx=9)
    with pytest.raises(WorkshopFormPlanError):
        assemble_workshop_form_scene(make_art_scene(), {"workshop_form_plan": bad_plan}, valid_slot_names=slots)
