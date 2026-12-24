"""Resource errors retain their classification at API and cache boundaries."""

import errno
import io
import logging

import numpy as np
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from api.app import create_app
from api.dependencies import get_file_registry, get_session_store
from api.errors import to_http_exception
from api.file_registry import FileRegistry
from api.preview_cache_artifacts import externalize_preview_cache
from api.routers.converter import common, preview
from api.session_store import SessionStore
from core.errors import CoreDependencyError


@pytest.mark.parametrize("failure,status", [(PermissionError("private"), 403), (RuntimeError("private"), 500), (MemoryError("private"), 507)])
def test_global_errors_keep_cors_and_request_id(failure, status):
    app = create_app()
    @app.get("/api/convert/gate2-error")
    def fail():
        raise failure
    response = TestClient(app, raise_server_exceptions=False).get(
        "/api/convert/gate2-error", headers={"Origin": "http://localhost:4174", "Cookie": "test=1"},
    )
    assert response.status_code == status
    assert response.headers["Access-Control-Allow-Origin"] == "http://localhost:4174"
    assert "X-Request-ID" in response.headers["Access-Control-Expose-Headers"]
    assert response.headers["X-Request-ID"]


@pytest.mark.parametrize("boundary", ["layer_images", "common", "glb"])
@pytest.mark.parametrize("failure,status,code", [
    (OSError(errno.ENOENT, "missing"), 409, "preview_session_expired"),
    (PermissionError(errno.EACCES, "private"), 403, "file_permission_denied"),
    (OSError(errno.ENOMEM, "private"), 507, "processing_out_of_memory"),
    (MemoryError("private"), 507, "processing_out_of_memory"),
])
def test_cache_resource_failure_is_not_expiration(tmp_path, monkeypatch, boundary, failure, status, code):
    store = SessionStore(ttl=1800)
    sid = store.create()
    ref = externalize_preview_cache(sid, store, {
        "material_matrix": np.zeros((2, 2, 2), dtype=np.int16),
        "mask_solid": np.ones((2, 2), dtype=bool),
        "color_conf": {"slots": ["White"], "preview": {0: [255, 255, 255, 255]}},
    }, root_dir=tmp_path)
    store.put(sid, "preview_cache", ref)
    def fail(*args, **kwargs):
        raise failure
    monkeypatch.setattr(np, "load", fail)
    if boundary == "common":
        with pytest.raises(HTTPException) as caught:
            common._require_preview_cache(store.get(sid))
        assert caught.value.status_code == status
        assert caught.value.detail["code"] == code
    elif boundary == "glb":
        from api.routers.converter import async_glb
        with pytest.raises(Exception) as caught:
            async_glb._hydrate_cache_for_glb_worker(ref)
        mapped = async_glb._glb_failure(caught.value)["glb_failure"]
        assert mapped["status"] == status
        assert mapped["detail"]["code"] == code
    else:
        app = create_app()
        app.dependency_overrides[get_session_store] = lambda: store
        app.dependency_overrides[get_file_registry] = lambda: FileRegistry()
        response = TestClient(app, raise_server_exceptions=False).get(f"/api/convert/layer-images/{sid}")
        assert response.status_code == status, response.text
        assert response.json()["detail"]["code"] == code


def test_core_dependency_diagnostics_stay_in_server_log(caplog):
    from api.structured_logging import get_logger
    detail = "Install _lumina_svg_compensation from private native directory"
    logger = get_logger("api.errors")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.WARNING):
            response = to_http_exception(CoreDependencyError(detail), "preview")
    finally:
        logger.removeHandler(caplog.handler)
    assert response.status_code == 502
    assert response.detail["code"] == "core_dependency_error"
    assert response.detail["recoverable"] is True
    assert "_lumina_svg_compensation" not in response.detail["message"]
    assert any(getattr(record, "error_message", None) == detail for record in caplog.records)


@pytest.mark.parametrize("endpoint", ["extractor", "lut", "single_stage"])
def test_route_failures_return_structured_500_with_request_id(monkeypatch, endpoint):
    from api.routers import extractor, lut, single_stage

    def fail(*args, **kwargs):
        raise ValueError("private implementation detail")

    app = create_app()
    app.dependency_overrides[single_stage.require_local_app_origin] = lambda: None
    client = TestClient(app, raise_server_exceptions=False)
    if endpoint == "extractor":
        monkeypatch.setattr(extractor, "rotate_image", lambda *args: None)
        image = io.BytesIO()
        Image.new("RGB", (2, 2)).save(image, format="PNG")
        response = client.post("/api/extractor/rotate", files={"image": ("test.png", image.getvalue(), "image/png")})
    elif endpoint == "lut":
        monkeypatch.setattr(lut, "_resolve_lut_details_service", fail)
        response = client.get("/api/lut/details/catalog")
    else:
        monkeypatch.setattr(single_stage, "list_cached_entries", fail)
        response = client.get("/api/extractor/material-solver-caches")
    assert response.status_code == 500, response.text
    assert response.json()["detail"]["code"] == "internal_processing_error"
    assert response.json()["detail"]["recoverable"] is False
    assert response.headers["X-Request-ID"]
    assert ("private" in response.text if endpoint in {"lut", "single_stage"} else "private" not in response.text)
