"""Workshop v3 delivery, Stage A compatibility and cross-library optical evidence."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api.routers.workshop import router
from core.resource_contribution import prepare_contribution
from core.single_stage import material_files, material_library as library, measurement_store as store

BASE = "/api/workshop/v1/v3"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(material_files, "MATERIALS_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, base_url="http://testserver" + BASE) as transport:
        yield transport


def capture(op="1", **extra):
    return {
        "schema": "lumina.measurement/v1", "source_scope": "meter.a", "op_id": op,
        "device": {"model": "reader", "transport": "usb"}, "captured_at": "2026-12-20T03:04:05Z",
        "optics": {"unit": "reflectance_ratio", "channel_kind": "bands", "geometry": "45/0",
                   "centres_nm": [400, 500, 600, 700], "illuminant": "D65", "observer": "2°"},
        "observations": [{"reflectance_ratio": [1.35, .4, .3, .2], "counts": [123, 45, 67, 89]}],
        "calibration_ref": "private.device", **extra,
    }


def fitted():
    return {"param_type": "stage_A", "parameters": {
        "channels": [{"E": [1.35, .1, .2], "k": [55, 2, 3]}],
        "substrates": [{"substrate_id": "white", "C0": [.9, .8, .7]},
                       {"substrate_id": "black", "C0": [.02, .03, .04]}],
    }, "meta": {"box": {"bands": {"experimental": True}}},
        "fluorescence": {"device_model": "reader", "values": [1.35, .4, .2]}, "warnings": ["bright"]}


def material(op="color", **extra):
    return capture(op, kind="material_capture", job_id="color-job", fitted=fitted(),
                   material={"name": "Red", "source_id": "red", "material_type": "PLA"},
                   specimen={"thickness_mm": .12, "backing_slot": "white"}, **extra)


def bare(side, **extra):
    return capture(side, job_id="pair", kind="backing_pair_create", side=side,
                   backing={"thickness_mm": 3.0}, specimen={"thickness_mm": 0, "backing_slot": side}, **extra)


def make_pair(client):
    draft = client.post("measurements", json=bare("white")).json()
    assert draft["draft"] and "backing_ref" not in draft
    assert client.get("backings").json()["backings"][0]["draft"]
    complete = client.post("measurements", json=bare("black")).json()
    assert not complete["draft"]
    return complete["backing_ref"]


@pytest.mark.parametrize("invalid", [[-1], [float("nan")], [float("inf")], 1, "1.35", [True], [], ["135%"]])
def test_reject_invalid_readings(client, invalid):
    data = capture(observations=[{"reflectance_ratio": invalid}])
    data["optics"].pop("centres_nm")
    response = client.post("measurements", content=json.dumps(data), headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert not client.get("measurements/inbox").json()["records"]


def test_require_unit_evidence_and_correct_anchor(client):
    for bad in (
        {**capture(), "optics": {**capture()["optics"], "unit": "percent"}},
        capture(observations=[], fit_result=fitted()),
        capture(calibration_ref={"white": "x"}),
        {**bare("white"), "specimen": {"thickness_mm": 3}},
        {**bare("black"), "backing": {"thickness_mm": 0}},
        {**material(), "material": None},
        {**material(), "observations": [{"reflectance_ratio": [1]}]},
    ):
        assert client.post("measurements", json=bad).status_code == 422
    assert client.post("measurements", json=capture(observations=[], fitted=fitted())).json()["target"] == "inbox"


def test_queue_scopes_replay_conflict_and_raw_archive(client, tmp_path):
    original = capture(kind="material_capture", specimen={"thickness_mm": .3})
    stored = client.post("measurements", json=original).json()
    assert stored["status"] == "stored" and stored["target"] == "inbox"
    replay = dict(reversed(list(original.items())), retry_at="later", payload_hash="ignored")
    assert client.post("measurements", json=replay).json() == {**stored, "status": "duplicate_stored"}
    assert client.post("measurements", json={**original, "source_scope": "meter.b"}).json()["status"] == "stored"
    for changed in ({"job_id": "reassigned"}, {"version": "2"}, {"observations": [
        {"reflectance_ratio": [1.34, .4, .3, .2]}]}):
        conflict = client.post("measurements", json={**original, **changed})
        assert conflict.status_code == 409 and conflict.json()["status"] == "conflict"
        assert conflict.json()["record_id"] == stored["record_id"]
    conflicts = client.get("measurements/conflicts").json()["records"]
    assert len(conflicts) == 3 and any(row["payload"].get("version") == "2" for row in conflicts)
    raw = capture("raw", kind="material_capture", job_id="bands", specimen={"thickness_mm": .3})
    result = client.post("measurements", json=raw).json()
    assert result["status"] == "stored" and result["target"] == "raw_archived"
    records = client.get("measurements/inbox").json()["records"]
    assert len(records) == 3 and {"receipt": stored, "payload": original} in records
    assert {"receipt": result, "payload": raw} in records
    assert not list(tmp_path.rglob("stage_A_parameters.json"))


def test_drafts_cannot_bind_and_raw_fits_do_not_replace_rgb(client, tmp_path):
    for side in ("black", "white"):
        store.submit_measurement({**bare(side), "job_id": side})
    drafts = store.list_backings()
    ref = {row["side"]: {key: row[key] for key in ("id", "revision")} for row in drafts}
    assert client.post("measurements", json=material(backing_ref=ref)).status_code == 422
    rgb = {**material(), "fitted": {"E": [1.35, .2, .3], "k": [55, 8, 4], "C0": [.9, .8, .7]}}
    result = store.submit_measurement(rgb)
    directory = tmp_path / result["directory_name"]
    params_path = directory / "stage_A_parameters.json"
    params = params_path.read_bytes()
    assert json.loads(params)["parameters"]["channels"][0]["E"][0] == 1.35
    bands = {**material("bands"), "fitted": {"E": [1.35] * 4, "k": [1] * 4, "C0": [.9] * 4}}
    assert store.submit_measurement(bands)["target"] == "raw_archived"
    assert params_path.read_bytes() == params and not (directory / ".history").exists()


def test_concurrent_remeasure_replays_lost_response_once(client, tmp_path):
    first = store.submit_measurement(material())
    directory = tmp_path / first["directory_name"]
    payload = material("new")
    payload["fitted"]["parameters"]["channels"][0]["k"][0] = 100
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(store.submit_measurement, [payload] * 6))
    assert sorted(result["status"] for result in results) == ["duplicate_stored"] * 5 + ["stored"]
    stored = next(result for result in results if result["status"] == "stored")
    assert client.post("measurements", json=payload).json() == {**stored, "status": "duplicate_stored"}
    assert len(list((directory / ".history").glob("*.json"))) == 1
    assert json.loads((directory / stored["backup_key"]).read_text())["archive"]["measurement"] == material()
    assert json.loads((directory / "stage_A_parameters.json").read_text()) == payload["fitted"]
    assert store.submit_measurement(material("new"))["status"] == "conflict"
    assert json.loads((directory / "material.json").read_text())["measurement"] == payload


@pytest.mark.parametrize("failure", [".history", "material.json", "material_capture", "conflicts"])
def test_storage_error_preserves_queue_and_replay(client, tmp_path, monkeypatch, failure):
    directory = tmp_path / store.submit_measurement(material())["directory_name"]
    original = (directory / "material.json").read_bytes()
    payload = material("color" if failure == "conflicts" else "update")
    payload["observations"][0]["counts"][0] = 999
    write = library._write_material_json

    def fail_write(path, value):
        if failure in path.parts:
            raise PermissionError("disk unavailable")
        write(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(library, "_write_material_json", fail_write)
        response = client.post("measurements", json=payload)
        assert response.status_code == 503
        assert response.json()["status"] == "storage_error"
        assert (directory / "material.json").read_bytes() == original
    result = store.submit_measurement(payload)
    assert result["status"] == ("conflict" if failure == "conflicts" else "stored")
    if failure != "conflicts":
        assert len(list((directory / ".history").glob("*.json"))) == 1


def test_immutable_versions_zip_reuse_conflict_and_public_optics(client, tmp_path, monkeypatch):
    ref = make_pair(client)
    receipt = store.submit_measurement(material(backing_ref=ref))
    key = receipt["directory_name"]
    path = tmp_path / key / "material.json"
    archive = json.loads(path.read_text())
    pair = archive["backing_snapshot"]
    assert archive["measurement"]["specimen"] == {"backing_slot": "white", "thickness_mm": .12}
    assert archive["measurement"]["observations"][0]["reflectance_ratio"][0] == 1.35
    assert pair["white"]["thickness_mm"] == 3 and pair["white"]["reflectance_ratio"][0] == 1.35
    change = {**bare("black"), "kind": "backing_remeasure", "op_id": "new", "backing_ref": ref}
    changed = store.submit_measurement(change)["backing_ref"]
    assert changed["white"] == ref["white"]
    assert changed["black"]["id"] == ref["black"]["id"]
    assert changed["black"]["revision"] != ref["black"]["revision"]
    assert len(client.get("backings").json()["backings"]) == 3
    assert json.loads(path.read_text()) == archive

    def export(label):
        output = tmp_path / f"{label}.zip"
        library.export_saved_stage_a_material_archives(directory_names=[key], output_path=str(output))
        with zipfile.ZipFile(output) as package:
            assert not any(".history" in name for name in package.namelist())
            manifest = json.loads(package.read("lumina_material_bundle.json"))
        return str(output), manifest["packages"][0]["revision_id"]

    destination = tmp_path / "receiver"
    first, revision = export("first")
    restored = library.import_saved_stage_a_material_archives(archive_path=first, materials_dir=str(destination))
    restored_path = Path(restored.imported_materials[0]["archive_path"])
    assert json.loads(restored_path.read_text())["backing_snapshot"] == pair
    with monkeypatch.context() as patch:
        patch.setattr(material_files, "MATERIALS_DIR", str(destination))
        assert all(row["backing_ref"] == ref for row in store.list_backings())
        assert store.submit_measurement(material("other", backing_ref=ref))["status"] == "stored"
    store.submit_measurement(material("repeat", backing_ref=ref))
    second, _ = export("repeat")
    library.import_saved_stage_a_material_archives(archive_path=second, materials_dir=str(destination))
    assert len(list(destination.rglob("imported_backings/*.json"))) == 2

    archive["backing_snapshot"]["white"]["reflectance_ratio"][0] = 1.75
    library._write_material_json(path, archive)
    different, new_revision = export("changed")
    assert new_revision != revision
    with pytest.raises(ValueError, match="Backing conflict"):
        library.import_saved_stage_a_material_archives(archive_path=different, materials_dir=str(destination))
    assert json.loads(restored_path.read_text())["backing_snapshot"]["white"]["reflectance_ratio"][0] == 1.35
    with monkeypatch.context() as patch:
        patch.setattr(material_files, "MATERIALS_DIR", str(destination))
        [conflict] = store.list_measurements("conflicts")
        assert conflict["backing_snapshot"]["white"]["reflectance_ratio"][0] == 1.75

    archive["backing_snapshot"]["white"]["optics"].update(calibration_ref="secret", local="/tmp/file")
    archive["fit_summary"].update(calibration_ref="secret", image_path="/tmp/file")
    library._write_material_json(path, archive)
    files = prepare_contribution("materials", key).files
    assert json.loads(files["material.json"])["backing_snapshot"]["white"]["reflectance_ratio"][0] == 1.75
    for private in (b"calibration_ref", b"secret", b"/tmp/file", b"private.device"):
        assert private not in b"".join(files.values())


def test_legacy_save_refit_and_recipe_validation_are_independent(client, tmp_path):
    kwargs = dict(material_name="Red", params_payload=fitted(), fit_summary={}, source_summary={}, material_summary={})
    result = library.save_stage_a_material_archive(**kwargs)
    path = Path(result.archive_path)
    key = result.material_summary["directory_name"]
    legacy = json.loads(path.read_text())
    assert "backing_snapshot" not in legacy
    legacy.update(fluorescence=fitted()["fluorescence"], vendor_extension={"test": 3})
    library._write_material_json(path, legacy)
    library.save_stage_a_material_archive(**kwargs, existing_directory_name=key)
    assert "backing_snapshot" not in json.loads(path.read_text())
    ref = make_pair(client)
    payload = material(backing_ref=ref)
    payload["material"]["directory_name"] = key
    store.submit_measurement(payload)
    pair = json.loads(path.read_text())["backing_snapshot"]
    library.update_saved_stage_a_material_archive_metadata(directory_name=key, material_name="Bright Red")
    library.save_stage_a_material_archive(**kwargs, existing_directory_name=key)
    before = json.loads(path.read_text())
    assert before["backing_snapshot"] == pair and before["vendor_extension"] == {"test": 3}
    assert before["fluorescence"] == fitted()["fluorescence"]
    params = Path(result.stage_a_params_path).read_bytes()
    recipe = capture("sample", kind="recipe_validation", job_id="verify", backing_ref=ref,
                     layers=[{"material_id": key, "revision_id": "r1", "thickness_mm": .2},
                             {"material_id": "top", "revision_id": "r2", "thickness_mm": .1}],
                     measured_lab=[56, -3, 10])
    assert client.post("measurements", json=recipe).json()["status"] == "stored"
    predicted = {**recipe, "op_id": "compare", "prediction": {
        "model_version": "v1", "predicted_lab": [56, -3, 9], "delta_e_method": "76", "delta_e": 1}}
    assert client.post("measurements", json=predicted).json()["status"] == "stored"
    records = client.get("recipe-validations").json()["records"]
    assert len(records) == 2 and all(item["payload"] in (recipe, predicted) for item in records)
    assert json.loads(path.read_text()) == before
    assert Path(result.stage_a_params_path).read_bytes() == params
