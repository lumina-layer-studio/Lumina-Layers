"""Independent backed-gradient API and job lifecycle regression tests."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api import backed_gradient_jobs
from api.dependencies import get_file_registry, get_worker_pool
from api.file_registry import FileRegistry
from api.routers.backed_gradient import get_gradient_store, router
from core.backed_gradient_store import BackedGradientStore, THICKNESSES_MM


URL = "/api/extractor/lumina-box/backed-gradient"




@pytest.fixture
def context(tmp_path):
    store, registry = BackedGradientStore(tmp_path / "library"), FileRegistry()
    app = FastAPI()
    app.include_router(router, prefix="/api/extractor")
    app.dependency_overrides[get_gradient_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    with TestClient(app) as client:
        yield client, store, registry
        client.portal.call(backed_gradient_jobs.cancel_backed_gradient_jobs)
    registry.clear_all()


def create(client):
    response = client.post(URL + "/datasets", json={"name": "backed-card-data", "brand": "KYNIX"})
    assert response.status_code == 200, response.text
    return response.json()["dataset"]


def manual(symbol="Y", backing="W", thickness=.08, identity=None):
    return {"capture_id": "batch", "material_symbol": symbol, "backing": backing,
            "sample_role": "bare_backing" if thickness == 0 else "coated", "overlay_mm": thickness,
            "measurement_id": identity or str(uuid4()), "reflectance_percent_xyz": [101, 20, 0]}






def test_capture_history_selection_export_and_local_origin(context):
    client, store, registry = context
    dataset = create(client)
    path = f"{URL}/datasets/{dataset['dataset_id']}"
    body = manual(identity="stable-id")
    saved = client.post(path + "/captures", json=body)
    assert saved.status_code == 200, saved.text
    first = saved.json()["record"]
    assert first["reflectance_percent_xyz"] == [101, 20, 0]
    assert client.post(path + "/captures", json=body).json()["deduplicated"] is True
    changed = {**body, "backing": "K"}
    assert client.post(path + "/captures", json=changed).status_code == 409
    second = client.post(path + "/captures", json=manual()).json()["record"]
    assert client.post(path + "/selection", json={"record_id": first["record_id"]}).status_code == 200
    portable = client.get(path + "/export").json()
    assert client.post(URL + "/import", json=portable).status_code == 200
    assert client.delete(path + "/captures/" + first["record_id"]).status_code == 200
    assert client.post(path + "/captures", json=body).status_code == 409
    assert client.get(path).json()["dataset"]["selected_capture_ids"]["Y:W:0.08"] == second["record_id"]
    for method, target in [("get", path), ("post", URL + "/datasets"), ("get", path + "/export")]:
        assert getattr(client, method)(target, headers={"Origin": "https://example.com"}).status_code == 403


@pytest.mark.parametrize("update", [
    {"overlay_mm": .4}, {"overlay_mm": True}, {"reflectance_percent_xyz": [1, True, 3]},
    {"reflectance_percent_xyz": [1, "2", 3]}, {"reflectance_percent_xyz": [1, -2, 3]},
    {"unexpected": "ignored?"}, {"sample_role": "bare_backing"},
])
def test_invalid_input_is_rejected_without_mutating_experiment(context, update):
    client, store, _ = context
    dataset = create(client)
    response = client.post(f"{URL}/datasets/{dataset['dataset_id']}/captures", json={**manual(), **update})
    assert response.status_code == 422, response.text
    assert store.get(dataset["dataset_id"])["revision"] == 0


@pytest.mark.parametrize("white", [96.6, 101.3, 85, 105])
def test_normal_white_and_bright_yellow_are_saved_without_warning(context, white):
    client, _, _ = context
    path = f"{URL}/datasets/{create(client)['dataset_id']}/captures"
    for sample, xyz in [(manual("W", "W", 0), [white] * 3), (manual(), [103.1, 95, 6])]:
        response = client.post(path, json={**sample, "reflectance_percent_xyz": xyz})
        assert response.status_code == 200, response.text
        assert "reflectance_warning" not in response.json()["record"]["capture_context"]


@pytest.mark.parametrize(("symbol", "thickness", "xyz", "code", "channels"), [
    ("W", 0, [122.9, 122.8, 132.4], "box_bare_white_above_reference", ["X", "Y", "Z"]),
    ("W", 0, [98, 98, 84.9], "box_bare_white_out_of_range", ["Z"]),
    ("Y", .08, [110, 111, 18], "box_reflectance_out_of_range", ["Y"]),
])
def test_anomalous_capture_requires_explicit_confirmation(context, symbol, thickness, xyz, code, channels):
    client, store, _ = context
    dataset = create(client)
    path = f"{URL}/datasets/{dataset['dataset_id']}"
    sample = manual(symbol, "W", thickness)
    original = client.post(path + "/captures", json={**sample, "reflectance_percent_xyz": [98] * 3})
    assert original.status_code == 200, original.text
    before = original.json()["dataset"]
    payload = {**manual(symbol, "W", thickness), "reflectance_percent_xyz": xyz}
    rejected = client.post(path + "/captures", json=payload)
    assert rejected.status_code == 422, rejected.text
    warning = rejected.json()["detail"]
    assert {key: warning[key] for key in ("code", "reflectance_percent_xyz", "reference_percent", "out_of_range_channels")} == {
        "code": code, "reflectance_percent_xyz": xyz, "reference_percent": 98, "out_of_range_channels": channels,
    }
    assert client.post(path + "/captures", json={**payload, "allow_anomalous_reference": "true"}).status_code == 422
    assert store.get(dataset["dataset_id"]) == before
    confirmed = client.post(path + "/captures", json={**payload, "allow_anomalous_reference": True})
    assert confirmed.status_code == 200, confirmed.text
    record = confirmed.json()["record"]
    assert record["capture_context"]["reflectance_warning"] == warning
    assert record["record_id"] in store.get(dataset["dataset_id"])["selected_capture_ids"].values()
    assert client.post(path + "/captures", json={**payload, "allow_anomalous_reference": True}).json()["deduplicated"]


def test_device_capture_warning_and_legacy_read_only_compatibility(context):
    client, store, _ = context
    dataset = create(client)
    path = f"{URL}/datasets/{dataset['dataset_id']}"
    white = manual("W", "W", 0)
    white.pop("measurement_id")
    white.pop("reflectance_percent_xyz")
    white["measurement"] = {
        "protocol": "lumina-box", "version": 2, "type": "measurement", "mode": "reflect",
        "measurement_id": "liushuo-W3", "thickness_mm": 3,
        "reflectance_xyz": [122.90, 122.78, 132.41],
    }
    response = client.post(path + "/captures", json=white)
    assert response.status_code == 422
    assert response.json()["detail"]["reflectance_percent_xyz"] == white["measurement"]["reflectance_xyz"]
    record = client.post(path + "/captures", json={**white, "allow_anomalous_reference": True}).json()["record"]
    black = {**manual("K", "K", 0), "reflectance_percent_xyz": [0, 0, 0]}
    assert client.post(path + "/captures", json=black).status_code == 200
    assert store.snapshot(dataset["dataset_id"])["reference_anchors"]["W"] == white["measurement"]["reflectance_xyz"]
    assert client.post(URL + "/import", json=client.get(path + "/export").json()).status_code == 200

    # Simulate a database written before confirmation metadata was introduced.
    record.pop("selected")
    record["capture_context"].pop("reflectance_warning")
    with store._connection(write=True) as connection:
        connection.execute("UPDATE gradient_captures SET document=? WHERE record_id=?",
                           (json.dumps(record), record["record_id"]))
    loaded = client.get(path)
    assert loaded.status_code == 200
    assert loaded.json()["dataset"]["captures"][0]["device_measurement"] == white["measurement"]
    assert client.get(path + "/export").status_code == 200
    fit = client.post(path + "/fit-runs", json={})
    assert fit.status_code == 422, fit.text
    assert fit.json()["detail"]["code"] == "box_bare_white_above_reference"


def test_delete_dataset_removes_ordinary_capture_and_protects_ready_backings(context):
    client, store, _ = context
    dataset = create(client)
    did = dataset["dataset_id"]
    assert client.post(f"{URL}/datasets/{did}/captures", json=manual()).status_code == 200
    deleted = client.delete(f"{URL}/datasets/{did}")
    assert deleted.status_code == 200 and deleted.json() == {"status": "deleted", "dataset_id": did}
    assert client.get(f"{URL}/datasets/{did}").status_code == 404
    assert store.list() == []
