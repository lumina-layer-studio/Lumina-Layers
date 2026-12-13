"""Independent backing capture, first-use setup, and actual fitting contracts."""
import asyncio
from copy import deepcopy
import json
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api import backed_gradient_jobs
from api.dependencies import get_worker_pool
from api.routers.backed_gradient import router, get_gradient_store
from core.backed_gradient_material import BackedGradientComponent, BackedGradientMaterialModel
from core.backed_gradient_product_store import save_backing_reference
from core.backed_gradient_store import BackedGradientStore, THICKNESSES_MM
from tests.test_backed_gradient_product_api_unit import legacy_bright_reference, reference_fixture, white_confirmation

URL = "/api/extractor/lumina-box/backed-gradient"


class RealWorker:
    async def submit(self, fn, *args):
        return await asyncio.to_thread(fn, *args)


@pytest.fixture
def context(tmp_path):
    store = BackedGradientStore(tmp_path)
    app = FastAPI()
    app.include_router(router, prefix="/api/extractor")
    app.dependency_overrides[get_gradient_store] = lambda: store
    app.dependency_overrides[get_worker_pool] = lambda: RealWorker()
    with TestClient(app) as client:
        yield client, store
        client.portal.call(backed_gradient_jobs.cancel_backed_gradient_jobs)


def _create(client, **body):
    response = client.post(URL + "/backing-material-datasets", json=body)
    assert response.status_code == 200, response.text
    return response.json()["dataset"]


def _fill(client, dataset, reference, component, *, allow_anomalous_reference=False, bare_xyz=None):
    role = dataset["workflow"]["material_symbol"]
    opposite = "K" if role == "W" else "W"
    model = BackedGradientMaterialModel(reference)
    for thickness in (*THICKNESSES_MM, 0.):
        body = {"capture_id": str(uuid4()), "measurement_id": str(uuid4()),
                "material_symbol": role, "backing": opposite if thickness else role,
                "sample_role": "coated" if thickness else "bare_backing", "overlay_mm": thickness,
                "reflectance_percent_xyz": model.predict_backed(component, opposite, thickness or 3.).tolist(),
                "allow_anomalous_reference": allow_anomalous_reference}
        if not thickness and bare_xyz is not None:
            body["reflectance_percent_xyz"] = bare_xyz
        response = client.post(f"{URL}/datasets/{dataset['dataset_id']}/captures", json=body)
        assert response.status_code == 200, response.text


def _finish(client, dataset, confirmation=None):
    response = client.post(f"{URL}/backing-material-datasets/{dataset['dataset_id']}/fit-runs", json=confirmation or {})
    assert response.status_code == 200, response.text
    identity = response.json()["run"]["fit_id"]
    for _ in range(600):
        run = client.get(f"{URL}/fit-runs/{identity}").json()["run"]
        if run["status"] in ("complete", "failed"):
            assert run["status"] == "complete", run
            return client.get(f"{URL}/fit-runs/{identity}/result").json()["result"]
        client.portal.call(asyncio.sleep, .05)
    pytest.fail("Independent backing job did not finish")


def test_new_backing_fits_without_recollecting_or_changing_the_other_material(context):
    client, store = context
    calibration = reference_fixture()
    from tests.support.black_white_materials import register_black_white
    register_black_white(store, calibration.to_dict())
    choices = client.get(URL + "/backing-materials").json()["backings"]
    black = next(item for item in choices if item["role"] == "K")
    initial = deepcopy(choices)
    dataset = _create(client, name="Independent ivory", role="W", opposite_material_id=black["material_id"])
    component = BackedGradientComponent("color", (-4., -4.1, -4.2, -4.3, .7, 1., .6))
    # This synthetic model deliberately produces a much brighter white than a Box normally measures.
    _fill(client, dataset, calibration, component, allow_anomalous_reference=True)
    result = _finish(client, dataset)
    assert result["status"] == "complete" and result["rmse_pp"] < .1
    assert len(result["selected_record_ids"]) == 8
    assert result["reference_id"] == calibration.reference_id
    choices = client.get(URL + "/backing-materials").json()["backings"]
    assert all(item in choices for item in initial)
    ivory = next(item for item in choices if item["name"] == "Independent ivory")
    assert ivory["status"] == "ready"
    material = client.post(URL + "/material-datasets", json={"name": "Orange", "white_backing_id": ivory["material_id"],
                                                            "black_backing_id": black["material_id"]})
    assert material.status_code == 200, material.text
    workflow = material.json()["dataset"]["workflow"]
    assert workflow["reference_id"] == calibration.reference_id
    assert workflow["backing_components"]["W"] == result["component"]
    assert len(store.get(dataset["dataset_id"])["captures"]) == 8


def test_first_backings_save_separately_then_obtain_a_common_calibration(context):
    client, store = context
    calibration = reference_fixture()
    response = client.post(URL + "/black-white-pairs", json={"white": {"name": "First white"}, "black": {"name": "First black"}})
    assert response.status_code == 200, response.text
    white = response.json()["dataset"]
    from core.backed_gradient_backing_store import get_backing_material
    black_id = get_backing_material(store, white["workflow"]["opposite_material_id"])["active_dataset_id"]
    black = store.get(black_id)
    _fill(client, black, calibration, calibration.black)
    first = _finish(client, black)
    assert first["status"] == "awaiting_opposite"
    entities = client.get(URL + "/backing-materials").json()["backings"]
    assert {item["status"] for item in entities} == {"draft", "measured"}
    _fill(client, white, calibration, calibration.white)
    second = _finish(client, white)
    assert second["status"] == "complete"
    entities = client.get(URL + "/backing-materials").json()["backings"]
    assert len(entities) == 2 and all(item["status"] == "ready" for item in entities)
    assert len({item["reference_id"] for item in entities}) == 1
    assert len(store.get(black["dataset_id"])["captures"]) == 8
    assert len(store.get(white["dataset_id"])["captures"]) == 8


@pytest.mark.parametrize("field", ["dataset_id", "dataset_revision", "input_hash"])
def test_initial_peer_result_cannot_publish_under_another_input(context, tmp_path, monkeypatch, field):
    from api import backed_gradient_independent_jobs as jobs
    from core.errors import CoreProcessingError

    _, store = context
    own = {"dataset_id": "own", "dataset_revision": 8, "input_hash": "own-input"}
    peer = {"dataset_id": "peer", "dataset_revision": 8, "input_hash": "peer-input"}
    (tmp_path / "input.json").write_text(json.dumps({**own, "opposite": {"snapshot": peer}}), encoding="utf-8")
    calls = []
    monkeypatch.setattr(jobs, "publish_black_white_profiles", lambda *args: calls.append(args))
    result = {**own, "status": "complete", "converged": True, "reference": {"reference_id": "common"},
              "bootstrap_peer": {**peer, "converged": True, "reference": {"reference_id": "common"}, field: "wrong-input"}}
    with pytest.raises(CoreProcessingError, match="frozen measurements"):
        jobs.publish_backing_material_fit(store, {}, tmp_path, result)
    assert calls == []


@pytest.mark.parametrize("role", ["W", "K"])
def test_independent_legacy_white_keeps_saved_reference_and_versions(context, monkeypatch, role):
    from core.backed_gradient_backing_store import get_backing_material
    from core.backed_gradient_product_store import get_backing_reference
    from tests.support.black_white_materials import register_black_white

    client, store = context
    reference = legacy_bright_reference(store)["reference"]
    with monkeypatch.context() as old:
        old.setattr("core.backed_gradient_archive.require_confirmed_reference", lambda *a, **kw: None)
        old.setattr("core.backed_gradient_store.reflectance_warning", lambda _: None)
        old.setattr("core.backed_gradient_reflectance.reflectance_warning", lambda _: None)
        pair = register_black_white(store, reference)
    opposite = pair["K" if role == "W" else "W"]
    dataset = _create(client, name="New " + role, role=role, opposite_material_id=opposite["material_id"])
    values = (-4., -4.1, -4.2, -4.3) if role == "W" else (2., 2.1, 2.2, 2.3)
    _fill(client, dataset, reference_fixture(), BackedGradientComponent("color", (*values, .7, 1., .6)),
          allow_anomalous_reference=True)
    before = store.get(dataset["dataset_id"])
    url = f"{URL}/backing-material-datasets/{dataset['dataset_id']}/fit-runs"
    confirmation = white_confirmation(client.post(url, json={}))
    if role == "K":
        # The synthetic opposite's measured white and the calibration without history are distinct.
        second = white_confirmation(client.post(url, json=confirmation))
        assert second != confirmation
        confirmation["white_confirmations"].extend(second["white_confirmations"])
    result = _finish(client, dataset, confirmation)
    assert result["status"] == "complete"
    assert get_backing_reference(store, reference["reference_id"])["reference"] == reference
    assert store.get(dataset["dataset_id"]) == before
    version = get_backing_material(store, result["backing_material_id"])
    assert version["reference"] == reference
    assert "white_confirmations" not in json.dumps(version)
    assert "allow_anomalous_reference" not in json.dumps(version)


@pytest.mark.parametrize("first_role", ["K", "W"])
def test_legacy_bright_pair_publishes_both_orders_without_editing_raw_readings(context, monkeypatch, first_role):
    from core.backed_gradient_backing_store import get_backing_material
    from core.backed_gradient_archive import load_backed_gradient_archive

    client, store = context
    calibration = reference_fixture()
    white = client.post(URL + "/black-white-pairs", json={"white": {"name": "Ice"}, "black": {"name": "Ink"}}).json()["dataset"]
    black = store.get(get_backing_material(store, white["workflow"]["opposite_material_id"])["active_dataset_id"])
    with monkeypatch.context() as old:
        old.setattr("core.backed_gradient_store.reflectance_warning", lambda _: None)
        _fill(client, white, calibration, calibration.white, bare_xyz=[122.90, 122.78, 132.41])
    _fill(client, black, calibration, calibration.black)
    before = store.get(white["dataset_id"])
    for index, dataset in enumerate((white, black) if first_role == "W" else (black, white)):
        confirmation = None
        if index or first_role == "W":
            url = f"{URL}/backing-material-datasets/{dataset['dataset_id']}/fit-runs"
            confirmation = white_confirmation(client.post(url, json={}))
        result = _finish(client, dataset, confirmation)
        assert result["status"] == ("complete" if index else "awaiting_opposite")
    assert store.get(white["dataset_id"]) == before
    for dataset in (white, black):
        version = get_backing_material(store, dataset["workflow"]["backing_material_id"])
        assert version["status"] == "ready"
        main, measurements, fit = load_backed_gradient_archive(store.root / version["name"])
        assert main["archive_consistency"]["reference_id"] == result["reference_id"] == version["reference_id"]
        for field in ("white_confirmations", "allow_anomalous_reference", "confirmation_token"):
            assert field not in json.dumps([version, measurements, fit])


def test_even_capture_confirmed_swapped_black_is_rejected(context):
    from tests.support.black_white_materials import register_black_white

    client, store = context
    calibration = reference_fixture()
    pair = register_black_white(store, calibration.to_dict())
    dataset = _create(client, name="Wrong side", role="K", opposite_material_id=pair["W"]["material_id"])
    _fill(client, dataset, calibration, calibration.black, allow_anomalous_reference=True, bare_xyz=[121., 130., 140.])
    response = client.post(f"{URL}/backing-material-datasets/{dataset['dataset_id']}/fit-runs", json={})
    assert response.status_code == 422
    assert not store.list_runs(dataset["dataset_id"])
