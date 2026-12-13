"""Single-filament product capture, reference reuse, and durable job contracts."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api import backed_gradient_jobs
from api.dependencies import get_worker_pool
from api.routers.backed_gradient import get_gradient_store, router
from core.backed_gradient_fitting_v2 import _initial, _slices
from core.backed_gradient_product_store import save_backing_reference
from core.backed_gradient_smooth import BackedGradientSmoothTransport
from core.backed_gradient_store import BackedGradientConflictError, BackedGradientStore, THICKNESSES_MM


URL = "/api/extractor/lumina-box/backed-gradient"


def reference_fixture():
    from core.backed_gradient_material import reference_from_parameters

    vector = _initial(("W", "K"), 0)
    operator = BackedGradientSmoothTransport(
        {symbol: vector[part] for symbol, part in _slices(("W", "K")).items()},
        {"W": [97., 98., 100.5], "K": [0., 0., 0.]}, fitted_materials=("W", "K"),
    )
    return reference_from_parameters(operator.to_parameters(), source={"test": "product"})


class ProductPool:
    def __init__(self):
        self.requests = []
        self.coefficient_offset = 0.0

    async def submit(self, fn, input_path, directory, fit_mode):
        await asyncio.sleep(.001)
        snapshot = json.loads(Path(input_path).read_text(encoding="utf-8"))
        self.requests.append((fn.__name__, fit_mode, snapshot))
        result = {**{key: snapshot[key] for key in ("dataset_id", "dataset_revision", "input_hash")},
                  "fit_mode": fit_mode, "status": "converged", "rmse_pp": .2,
                  "reference": snapshot.get("reference") or reference_fixture().to_dict()}
        if fit_mode == "material":
            from core.backed_gradient_material import BackedGradientComponent

            coefficients = _initial(("R",), 0)
            coefficients[0] += self.coefficient_offset
            result.update(optical_model_id="backed_gradient_spectral_four_flux_smooth/v3",
                          material_symbol=snapshot["material_symbol"],
                          component=BackedGradientComponent("color", tuple(coefficients)).to_dict())
        (Path(directory) / "result.json").write_text(json.dumps(result), encoding="utf-8")


@pytest.fixture
def context(tmp_path):
    store, pool = BackedGradientStore(tmp_path), ProductPool()
    reference = save_backing_reference(store, reference_fixture().to_dict(), "PETG backings")
    app = FastAPI()
    app.include_router(router, prefix="/api/extractor")
    app.dependency_overrides[get_gradient_store] = lambda: store
    app.dependency_overrides[get_worker_pool] = lambda: pool
    with TestClient(app) as client:
        yield client, store, reference, pool
        client.portal.call(backed_gradient_jobs.cancel_backed_gradient_jobs)


def capture(symbol, backing, thickness, values=None):
    return {"capture_id": "product-capture", "measurement_id": str(uuid4()),
            "material_symbol": symbol, "backing": backing, "overlay_mm": thickness,
            "sample_role": "coated" if thickness else "bare_backing",
            "reflectance_percent_xyz": values or [101., 20., 0.]}


def make_material(client, reference):
    response = client.post(URL + "/material-datasets", json={
        "name": "Red PETG", "brand": "Example", "material_symbol": "R",
        "reference_id": reference["reference_id"],
    })
    assert response.status_code == 200, response.text
    return response.json()["dataset"]


def fill_material(store, identity, symbol="R"):
    for backing in ("W", "K"):
        for thickness in THICKNESSES_MM:
            store.save_capture(identity, capture(symbol, backing, thickness))


def completed(client, fit_id):
    for _ in range(50):
        response = client.get(f"{URL}/fit-runs/{fit_id}")
        assert response.status_code == 200, response.text
        run = response.json()["run"]
        if run["status"] in ("complete", "failed"):
            assert run["status"] == "complete", run
            return run
    pytest.fail("Product job did not complete")


def test_single_material_needs_only_its_fourteen_readings(context):
    client, store, reference, pool = context
    dataset = make_material(client, reference)
    identity = dataset["dataset_id"]
    fill_material(store, identity)
    response = client.post(f"{URL}/material-datasets/{identity}/fit-runs", json={})
    assert response.status_code == 200, response.text
    run = completed(client, response.json()["run"]["fit_id"])
    assert run["material_symbol"] == "R"
    assert run["reference_id"] == reference["reference_id"]
    fn, mode, snapshot = pool.requests[0]
    assert fn == "fit_backed_gradient_product_worker" and mode == "material"
    assert len(snapshot["samples"]) == 14
    assert {row["material_symbol"] for row in snapshot["samples"]} == {"R"}
    assert any(row["overlay_mm"] == .24 for row in snapshot["samples"])
    assert snapshot["samples"][0]["reflectance_percent_xyz"] == [101., 20., 0.]
    frozen = client.get(f"{URL}/fit-runs/{run['fit_id']}/result").json()
    store.save_capture(identity, capture("R", "W", .08, [30., 20., 10.]))
    assert client.get(f"{URL}/fit-runs/{run['fit_id']}/result").json() == frozen
    assert len(BackedGradientStore(store.root).get(identity)["captures"]) == 15


@pytest.mark.parametrize("name", ["Apricot PETG", "Lavender PLA", "Warm gray", "Ivory", "Charcoal"])
def test_arbitrary_material_has_no_required_color_and_restores_its_backings(context, tmp_path, name):
    client, store, reference, pool = context
    response = client.post(URL + "/material-datasets", json={"name": name, "reference_id": reference["reference_id"]})
    assert response.status_code == 200, response.text
    dataset = response.json()["dataset"]
    assert dataset["materials"] == {"material": name}
    assert dataset["workflow"]["material_symbol"] == "material"
    fill_material(store, dataset["dataset_id"], "material")
    response = client.post(f"{URL}/material-datasets/{dataset['dataset_id']}/fit-runs", json={})
    assert response.status_code == 200, response.text
    run = completed(client, response.json()["run"]["fit_id"])
    assert pool.requests[0][2]["material_kind"] == "color"
    assert run["material_symbol"] == "material"
    assert len(pool.requests[0][2]["samples"]) == 14
    restored = BackedGradientStore(tmp_path / "restored")
    assert restored.import_document(store.export(dataset["dataset_id"])) == store.get(dataset["dataset_id"])


def test_each_material_capture_requires_its_explicit_backing_pair(context):
    client, store, reference, _ = context
    assert client.post(URL + "/material-datasets", json={"name": "Apricot"}).status_code == 422
    assert client.post(URL + "/material-datasets", json={"name": "Apricot", "reference_id": ""}).status_code == 422
    other = reference_fixture().to_dict()
    other["reference_id"] = "other-backing-reference"
    other["source"] = {"dataset_id": "other-backing-dataset", "materials": {"W": "Ivory base", "K": "Black base"}}
    other_reference = save_backing_reference(store, other, "Other pair")
    references = client.get(URL + "/references").json()["references"]
    assert references[0]["source_dataset_id"] == "other-backing-dataset"
    assert references[0]["white_name"] == "Ivory base"
    assert references[0]["black_name"] == "Black base"
    first = client.post(URL + "/material-datasets", json={"name": "Apricot", "reference_id": reference["reference_id"]}).json()["dataset"]
    second = client.post(URL + "/material-datasets", json={"name": "Apricot", "reference_id": other_reference["reference_id"]}).json()["dataset"]
    assert first["dataset_id"] != second["dataset_id"]
    assert first["workflow"]["backing_id"] != second["workflow"]["backing_id"]
    fill_material(store, first["dataset_id"], "material")
    before = store.export(first["dataset_id"])
    response = client.post(f"{URL}/material-datasets/{first['dataset_id']}/fit-runs", json={"reference_id": other_reference["reference_id"]})
    assert response.status_code == 409
    assert store.export(first["dataset_id"]) == before


def test_historical_capture_cannot_be_reassigned_to_another_backing_pair(context):
    client, store, reference, _ = context
    dataset = store.create({"name": "Historical full card"})
    fill_material(store, dataset["dataset_id"], "R")
    body = {"material_symbol": "R", "reference_id": reference["reference_id"]}
    endpoint = f"{URL}/material-datasets/{dataset['dataset_id']}/fit-runs"
    assert client.post(endpoint, json=body).status_code == 409
    original = reference_fixture().to_dict()
    original["reference_id"] = "historical-own-reference"
    original["source"] = {"dataset_id": dataset["dataset_id"]}
    own = save_backing_reference(store, original, "Original backings")
    response = client.post(endpoint, json={**body, "reference_id": own["reference_id"]})
    assert response.status_code == 200, response.text
    completed(client, response.json()["run"]["fit_id"])


def test_material_identity_blocks_cross_target_and_missing_pairs(context):
    client, store, reference, _ = context
    dataset = make_material(client, reference)
    identity = dataset["dataset_id"]
    assert client.post(f"{URL}/datasets/{identity}/captures", json=capture("B", "W", .08)).status_code == 409
    assert client.post(f"{URL}/material-datasets/{identity}/fit-runs", json={}).status_code == 422
    assert store.get(identity)["captures"] == []
    fill_material(store, identity)
    assert client.post(f"{URL}/material-datasets/{identity}/fit-runs", json={"material_symbol": "B"}).status_code == 409


@pytest.mark.parametrize("reference_version", [1, 3])
def test_export_restores_reference_history_and_replay_receipt(context, tmp_path, reference_version):
    client, store, reference, _ = context
    for version in range(2, reference_version + 1):
        evolved = deepcopy(reference["reference"])
        evolved["reference_id"] = f"backing-version-{version}"
        evolved["source"]["backing_id"] = reference["backing_id"]
        evolved["white"]["coefficients"][2] += .01
        reference = save_backing_reference(store, evolved, f"PETG backings {version}")
    assert reference["version"] == reference_version
    dataset = make_material(client, reference)
    body = capture("R", "K", .08)
    old, _, _ = store.save_capture(dataset["dataset_id"], body)
    store.save_capture(dataset["dataset_id"], capture("R", "K", .08))
    store.select(dataset["dataset_id"], old["record_id"])
    exported = store.export(dataset["dataset_id"])
    restored_store = BackedGradientStore(tmp_path / "other-library")
    restored = restored_store.import_document(exported)
    assert restored == store.get(dataset["dataset_id"])
    assert restored_store.save_capture(dataset["dataset_id"], body)[1] is True
    from core.backed_gradient_product_store import get_backing_reference

    assert get_backing_reference(restored_store, reference["reference_id"]) == reference
    changed = deepcopy(exported)
    changed["dataset"]["workflow"]["material_symbol"] = "B"
    with pytest.raises(BackedGradientConflictError, match="another material"):
        restored_store.import_document(changed)


@pytest.mark.parametrize("conflicting_parameters", [False, True])
def test_capture_import_preserves_existing_reference_metadata_and_checks_identity(context, tmp_path, conflicting_parameters):
    from core.backed_gradient_product_store import get_backing_reference

    client, store, reference, _ = context
    dataset = make_material(client, reference)
    exported = store.export(dataset["dataset_id"])
    restored_store = BackedGradientStore(tmp_path / "existing-reference")
    local_parameters = deepcopy(reference["reference"])
    if conflicting_parameters:
        local_parameters["white"]["coefficients"][2] += .1
    local = save_backing_reference(restored_store, local_parameters, "Local backing label")
    if conflicting_parameters:
        with pytest.raises(BackedGradientConflictError, match="different saved version"):
            restored_store.import_document(exported)
        assert restored_store.list() == []
    else:
        restored_store.import_document(exported)
    assert get_backing_reference(restored_store, reference["reference_id"]) == local


def test_first_backing_setup_uses_cross_pairs_and_bare_references(context):
    client, store, _, pool = context
    response = client.post(URL + "/backing-datasets", json={"name": "New backing pair", "white_name": "White", "black_name": "Black"})
    assert response.status_code == 200, response.text
    identity = response.json()["dataset"]["dataset_id"]
    for symbol, backing in (("W", "K"), ("K", "W")):
        for thickness in THICKNESSES_MM:
            store.save_capture(identity, capture(symbol, backing, thickness))
    for symbol, values in (("W", [97., 98., 100.5]), ("K", [0., 0., 0.])):
        store.save_capture(identity, capture(symbol, symbol, 0., values))
    response = client.post(f"{URL}/backing-datasets/{identity}/fit-runs", json={})
    assert response.status_code == 200, response.text
    run = completed(client, response.json()["run"]["fit_id"])
    assert run["fit_mode"] == "backing_reference"
    assert run["reference_id"]
    assert len(pool.requests[0][2]["samples"]) == 14
    assert len(store.get(identity)["captures"]) == 16


def test_save_archive_keeps_frozen_readings_after_capture_changes(context):
    client, store, reference, _ = context
    dataset = make_material(client, reference)
    identity = dataset["dataset_id"]
    fill_material(store, identity)
    response = client.post(f"{URL}/material-datasets/{identity}/fit-runs", json={})
    run = completed(client, response.json()["run"]["fit_id"])
    store.save_capture(identity, capture("R", "W", .08, [33., 22., 11.]))
    path = f"{URL}/material-fit-runs/{run['fit_id']}/archive"
    payload = {"name": "Red", "brand": "Example"}
    response = client.post(path, json=payload)
    assert response.status_code == 200, response.text
    material = response.json()["material"]
    assert material["capture_dataset_id"] == identity
    assert material["material_symbol"] == "R"
    from core.backed_gradient_archive import load_backed_gradient_archive

    _, measurements, fit = load_backed_gradient_archive(store.root / material["directory_name"])
    assert len(measurements["capture_history"]) == 14
    assert all(row["reflectance_percent_xyz"] == [101., 20., 0.] for row in measurements["samples"])
    assert fit["reference"]["reference_id"] == reference["reference_id"]
    assert client.post(path, json=payload).json()["material"] == material
    assert client.post(path, json={**payload, "notes": "New archive notes"}).status_code == 409


def test_archive_http_replays_exact_result_and_conflicts_for_another_fit_on_the_same_inputs(context):
    from core.backed_gradient_archive import load_backed_gradient_archive
    client, store, reference, pool = context
    dataset_id = make_material(client, reference)["dataset_id"]
    fill_material(store, dataset_id)
    payload = {"name": "Red", "brand": "Example", "overwrite": False}

    def fit_url(offset):
        pool.coefficient_offset = offset
        response = client.post(f"{URL}/material-datasets/{dataset_id}/fit-runs", json={})
        assert response.status_code == 200
        run = completed(client, response.json()["run"]["fit_id"])
        return f"{URL}/material-fit-runs/{run['fit_id']}/archive"

    first, second = fit_url(0), fit_url(.35)
    assert first != second
    saved = client.post(first, json=payload)
    assert saved.status_code == 200
    directory = store.root / saved.json()["material"]["directory_name"]
    old = load_backed_gradient_archive(directory)[2]
    files = list(directory.glob("*.json"))
    original = [(p.read_bytes(), p.stat().st_mtime_ns) for p in files]
    assert client.post(first, json=payload).status_code == 200
    assert client.post(second, json=payload).status_code == 409
    assert [(p.read_bytes(), p.stat().st_mtime_ns) for p in files] == original
    assert not (directory / ".history").exists()
    assert client.post(second, json={**payload, "overwrite": True}).status_code == 200
    new = load_backed_gradient_archive(directory)[2]
    for field in ("dataset_id", "dataset_revision", "input_hash", "material_symbol", "reference"):
        assert new[field] == old[field]
    assert new["component"]["coefficients"][0] == pytest.approx(old["component"]["coefficients"][0] + .35)
    assert new["estimated_xyz"] != old["estimated_xyz"]
    assert len(list((directory / ".history").iterdir())) == 1


def legacy_bright_reference(store, xyz=(122.90, 122.78, 132.41)):
    reference = reference_fixture().to_dict()
    reference.update(reference_id="legacy-bright", anchors={"W": list(xyz), "K": [0., 0., 0.]})
    return save_backing_reference(store, reference, "Legacy white")


def white_confirmation(response):
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "box_bare_white_above_reference"
    return {"white_confirmations": [detail["confirmation_token"]]}


def test_bright_reference_confirmation_is_scoped_and_keeps_frozen_input_clean(context):
    from core.backed_gradient_archive import load_backed_gradient_archive
    from core.backed_gradient_store import _digest

    client, store, _, pool = context
    reference = legacy_bright_reference(store)
    identity = make_material(client, reference)["dataset_id"]
    endpoint = f"{URL}/material-datasets/{identity}/fit-runs"
    fill_material(store, identity)
    for invalid in [True, False, "true", 1]:
        assert client.post(endpoint, json={"allow_anomalous_reference": invalid}).status_code == 422
        assert client.post(endpoint, json={"white_confirmations": [invalid]}).status_code == 422
    stale = white_confirmation(client.post(endpoint, json={}))
    other = make_material(client, reference)["dataset_id"]
    fill_material(store, other)
    assert white_confirmation(client.post(f"{URL}/material-datasets/{other}/fit-runs", json=stale)) != stale
    store.save_capture(identity, capture("R", "W", .08, [30., 20., 10.]))
    confirmation = white_confirmation(client.post(endpoint, json=stale))
    assert stale != confirmation
    before = store.export(identity)
    response = client.post(endpoint, json=confirmation)
    run = completed(client, response.json()["run"]["fit_id"])
    assert run["white_confirmations"] == confirmation["white_confirmations"]
    frozen = pool.requests[-1][2]
    assert _digest({k: v for k, v in frozen.items() if k != "input_hash"}) == run["input_hash"]
    archive = f"{URL}/material-fit-runs/{run['fit_id']}/archive"
    for _ in range(2):
        saved = client.post(archive, json={"name": "Rose"})
        assert saved.status_code == 200, saved.text
    main, measurements, fit = load_backed_gradient_archive(store.root / "Rose")
    assert main["archive_consistency"]["reference_id"] == reference["reference_id"]
    assert measurements == frozen
    assert measurements["reference"] == fit["reference"] == reference["reference"]
    assert store.export(identity) == before
    assert "white_confirmations" not in json.dumps([measurements, fit])
    assert "allow_anomalous_reference" not in json.dumps([measurements, fit])


def test_legacy_completed_fit_accepts_archive_confirmation_only_for_that_fit(context, monkeypatch):
    client, store, _, pool = context
    identity = make_material(client, legacy_bright_reference(store))["dataset_id"]
    fill_material(store, identity)
    endpoint = f"{URL}/material-datasets/{identity}/fit-runs"
    with monkeypatch.context() as old:
        old.setattr("core.backed_gradient_product_store.require_confirmed_reference", lambda *a, **kw: None)
        runs = [completed(client, client.post(endpoint, json={}).json()["run"]["fit_id"]) for _ in range(2)]
    first, second = [f"{URL}/material-fit-runs/{run['fit_id']}/archive" for run in runs]
    metadata = {"name": "Legacy rose"}
    confirmation = white_confirmation(client.post(first, json=metadata))
    assert white_confirmation(client.post(second, json={**metadata, **confirmation})) != confirmation
    for body in ({**metadata, **confirmation}, metadata):
        assert client.post(first, json=body).status_code == 200
    changed = {**metadata, "notes": "edited"}
    assert client.post(first, json=changed).status_code == 409
    assert client.post(first, json={**changed, "overwrite": True}).status_code == 200
    assert len(pool.requests) == 2


@pytest.mark.parametrize("xyz", [[70., 75., 72.], [120., 75., 94.]])
def test_dark_or_mixed_white_has_no_fit_override(context, xyz):
    client, store, _, pool = context
    identity = make_material(client, legacy_bright_reference(store, xyz))["dataset_id"]
    fill_material(store, identity)
    response = client.post(f"{URL}/material-datasets/{identity}/fit-runs", json={"white_confirmations": ["0" * 64]})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "box_bare_white_out_of_range"
    assert "confirmation_token" not in response.json()["detail"]
    assert not pool.requests


def test_bright_confirmation_does_not_hide_unconfirmed_coated_sample(context, monkeypatch):
    client, store, _, pool = context
    identity = make_material(client, legacy_bright_reference(store))["dataset_id"]
    fill_material(store, identity)
    with monkeypatch.context() as old:
        old.setattr("core.backed_gradient_store.reflectance_warning", lambda _: None)
        store.save_capture(identity, capture("R", "W", .08, [120., 97., 98.]))
    endpoint = f"{URL}/material-datasets/{identity}/fit-runs"
    confirmation = white_confirmation(client.post(endpoint, json={}))
    blocked = client.post(endpoint, json=confirmation)
    assert blocked.status_code == 422
    assert blocked.json()["detail"]["code"] == "box_reflectance_out_of_range"
    assert "confirmation_token" not in blocked.json()["detail"]
    assert not pool.requests


def test_archive_rechecks_frozen_content_before_accepting_confirmation(context, monkeypatch):
    client, store, _, _ = context
    identity = make_material(client, legacy_bright_reference(store))["dataset_id"]
    fill_material(store, identity)
    with monkeypatch.context() as old:
        old.setattr("core.backed_gradient_product_store.require_confirmed_reference", lambda *a, **kw: None)
        response = client.post(f"{URL}/material-datasets/{identity}/fit-runs", json={})
        run = completed(client, response.json()["run"]["fit_id"])
    endpoint = f"{URL}/material-fit-runs/{run['fit_id']}/archive"
    metadata = {"name": "Tampered"}
    confirmation = white_confirmation(client.post(endpoint, json=metadata))
    path = store.results_root / run["fit_id"] / "input.json"
    frozen = json.loads(path.read_text(encoding="utf-8"))
    frozen["samples"][0]["reflectance_percent_xyz"] = [22., 33., 44.]
    path.write_text(json.dumps(frozen), encoding="utf-8")
    assert client.post(endpoint, json={**metadata, **confirmation}).status_code == 422
    assert not (store.root / "Tampered").exists()
    assert not store.get_run(run["fit_id"]).get("archive_white_confirmations")


def test_foreign_confirmation_is_not_stored_on_an_ordinary_archive(context):
    client, store, reference, _ = context
    identity = make_material(client, reference)["dataset_id"]
    fill_material(store, identity)
    fit = client.post(f"{URL}/material-datasets/{identity}/fit-runs", json={}).json()["run"]
    completed(client, fit["fit_id"])
    endpoint = f"{URL}/material-fit-runs/{fit['fit_id']}/archive"
    assert client.post(endpoint, json={"name": "Normal", "white_confirmations": ["0" * 64]}).status_code == 200
    assert not store.get_run(fit["fit_id"]).get("archive_white_confirmations")
