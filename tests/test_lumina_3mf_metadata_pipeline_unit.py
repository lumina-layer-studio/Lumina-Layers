"""Preview consistency is independent of the optional 3MF material list."""

from pathlib import Path

from tests.helpers_lumina_3mf_metadata import _write_test_material_archive


def test_preview_revision_lock_blocks_inplace_swap_in_pipeline_and_http(tmp_path: Path) -> None:
    from core.material_lut_provider import load_materials
    from core.material_lut_synthesis import (
        capture_locked_material_revisions,
        verify_locked_material_revisions,
    )
    from core.pipeline._input_validation_common import _apply_material_archive_branch
    import logging

    _write_test_material_archive(
        tmp_path,
        "swap_red",
        material_name="Swap Red",
        e_vec=[0.8, 0.1, 0.1],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_swap", "revision_id": "rev_before"},
    )
    before_mats = load_materials(["swap_red"], materials_dir=str(tmp_path))
    locked = capture_locked_material_revisions(before_mats)
    assert before_mats[0].revision_id == "rev_before"
    assert verify_locked_material_revisions(locked, before_mats) is None

    # In-place swap to rev_after and modified E
    _write_test_material_archive(
        tmp_path,
        "swap_red",
        material_name="Swap Red",
        e_vec=[0.5, 0.2, 0.2],
        black_c0=[0.02, 0.02, 0.02],
        extra_archive_fields={"material_id": "mat_swap", "revision_id": "rev_after"},
    )
    after_mats = load_materials(["swap_red"], materials_dir=str(tmp_path))
    assert after_mats[0].revision_id == "rev_after"

    # Pipeline validation blocks mismatch
    ctx: dict = {
        "selected_materials": ["swap_red"],
        "materials_dir": str(tmp_path),
        "selected_material_revisions": locked,
    }
    status = _apply_material_archive_branch(
        ctx,
        log=logging.getLogger(__name__),
        event_prefix="s01",
        default_layer_count=5,
        default_layer_height_mm=0.08,
    )
    assert status == "error"
    assert "changed since preview" in str(ctx.get("error", ""))

    # HTTP /api/convert/generate also returns 409 Conflict when locked session revision mismatches disk
    from fastapi.testclient import TestClient
    import api.app as app_mod
    from api.dependencies import get_session_store

    store = get_session_store()
    sid = "test-p1-1-swap-session"
    store.put(sid, "image_path", str(tmp_path / "dummy.png"))
    (tmp_path / "dummy.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    store.put(sid, "lut_path", "__material_archive__")
    store.put(sid, "material_source", "material_archive")
    store.put(sid, "project_materials_dir", str(tmp_path))
    store.put(sid, "selected_materials", ["swap_red"])
    store.put(sid, "selected_material_revisions", locked)
    import numpy as np

    store.put(
        sid,
        "preview_cache",
        {
            "slot_names": ["Swap Red"],
            "matched_rgb": np.zeros((4, 4, 3), dtype=np.uint8),
            "mask_solid": np.ones((4, 4), dtype=bool),
            "material_matrix": np.zeros((4, 4, 5), dtype=np.int32),
        },
    )
    store.put(sid, "color_mode", "4-Color")
    store.put(sid, "modeling_mode", "high-fidelity")

    client = TestClient(app_mod.app)
    try:
        resp = client.post(
            "/api/convert/generate",
            json={
                "session_id": sid,
                "params": {
                    "lut_name": "__material_archive__",
                    "target_width_mm": 10.0,
                    "color_mode": "4-Color (CMYW)",
                    "modeling_mode": "high-fidelity",
                },
            },
        )
    finally:
        if hasattr(store, "cleanup_session"):
            store.cleanup_session(sid)
    assert resp.status_code == 409, resp.text
    assert "changed since preview" in resp.text
