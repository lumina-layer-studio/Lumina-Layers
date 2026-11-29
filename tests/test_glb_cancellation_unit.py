from concurrent.futures import ThreadPoolExecutor
import threading

import numpy as np

from api.file_registry import FileRegistry
from api.session_store import SessionStore
from api.routers.converter import async_glb
from core.pipeline import s11_glb_preview


def _session():
    store = SessionStore(ttl=1800)
    sid = store.create()
    colors = np.array([[[255, 0, 0], [0, 255, 0]], [[0, 0, 255], [0, 255, 255]]], dtype=np.uint8)
    cache = {"matched_rgb": colors, "mask_solid": np.ones((2, 2), bool),
             "target_w": 2, "target_h": 2, "target_width_mm": 20., "glb_job_token": "old"}
    store.put(sid, "preview_cache", cache)
    return store, sid, cache


def test_running_glb_stops_between_meshes_when_superseded(monkeypatch, tmp_path):
    store, sid, cache = _session()
    monkeypatch.setattr(async_glb, "OUTPUT_DIR", str(tmp_path))
    async_glb._RECENT_MESH.clear()
    visited = []
    def build_mesh(*args, **kwargs):
        visited.append(1)
        store.put(sid, "preview_cache", {**cache, "glb_job_token": "new", "glb_error": None})
        return None
    monkeypatch.setattr(s11_glb_preview, "_build_color_extruded_mesh", build_mesh)
    async_glb._run_glb_build_job(sid, "old", store, FileRegistry())
    assert len(visited) == 1, "stale job kept generating every remaining mesh"
    assert store.get(sid)["preview_cache"]["glb_job_token"] == "new"
    assert store.get(sid)["preview_cache"]["glb_error"] is None
    assert list(tmp_path.iterdir()) == []


def test_superseded_queued_future_is_cancelled(monkeypatch):
    store, sid, cache = _session()
    release = threading.Event()
    futures = []
    with ThreadPoolExecutor(1) as executor:
        holder = executor.submit(release.wait, 5)
        submit = executor.submit
        def record_submit(*args, **kwargs):
            future = submit(*args, **kwargs)
            futures.append(future)
            return future
        monkeypatch.setattr(executor, "submit", record_submit)
        monkeypatch.setattr(async_glb, "_GLB_EXECUTOR", executor)
        monkeypatch.setattr(async_glb, "_run_glb_build_job", lambda *args: None)
        try:
            async_glb.schedule_glb_build(sid, store, FileRegistry(), cache)
            async_glb.schedule_glb_build(sid, store, FileRegistry(), store.get(sid)["preview_cache"])
            assert futures[0].cancelled()
            assert not futures[1].cancelled()
        finally:
            release.set()
        holder.result(timeout=2)
