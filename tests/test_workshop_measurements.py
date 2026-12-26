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
    monkeypatch.setattr("api.routers.workshop_materials.get_workshop_data_dir", lambda: tmp_path / "workshop")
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


@pytest.mark.parametrize("prefix", [BASE, "/api/workshop/v3"])
def test_workshop_routes_and_library_visibility(client, tmp_path, prefix):
    url = "http://testserver" + prefix
    receipt = client.post(f"{url}/measurements", json=material()).json()
    key = receipt["directory_name"]
    assert client.post("measurements", json=material()).json()["status"] == "duplicate_stored"
    assert client.get(f"{url}/materials").json()["materials"] == [
        {"id": key, "name": "Red", "materialType": "PLA", "brand": None, "source": "library"},
    ]
    legacy = tmp_path / "workshop/v3-materials"
    assert not legacy.exists()
    red = {"name": "Old red", "reflectance": [1.35, .1, .2]}
    assert client.post(f"{url}/materials/old", json=red).json()["backupKey"] is None
    backup = client.post(f"{url}/materials/old", json={"name": "New red"}).json()
    old, = client.get(f"{url}/materials/old/backups").json()["backups"]
    assert old["backupKey"] == backup["backupKey"] and old["data"]["reflectance"][0] == 1.35
    shadow = legacy / f"{key}.json"
    shadow.write_text(json.dumps({"id": key, "name": "Shadow"}))
    assert client.post(f"{url}/materials/{key}", json=red).status_code == 422
    assert json.loads(shadow.read_text())["name"] == "Shadow"
    items = client.get(f"{url}/materials").json()["materials"]
    assert [(row["name"], row["source"]) for row in items] == [("Red", "library"), ("New red", "workshop_legacy")]
    update = client.post(f"{url}/measurements", json=material("update")).json()
    saved, = client.get(f"{url}/materials/{key}/backups").json()["backups"]
    assert saved["backupKey"] == update["backup_key"] and saved["data"]["archive"]["measurement"] == material()
    assert client.get(f"{url}/backings").json() == {"backings": []}
    for endpoint in ("measurements/inbox", "recipe-validations", "measurements/conflicts"):
        assert client.get(f"{url}/{endpoint}").json() == {"records": []}
    assert client.post(f"{url}/measurements", json=capture("color")).status_code == 409
    assert len(client.get(f"{url}/measurements/conflicts").json()["records"]) == 1
    sample = {"inputs": [{"r": 255, "g": 0, "b": 50}]}
    prediction = client.post(f"{url}/optical/predict", json=sample).json()
    assert prediction["modelVersion"] == "kubelka-munk-two-flux-v1" and len(prediction["predictions"]) == 1


def test_gradients_remeasure_and_transmission(client, tmp_path):
    def gradient(role):
        return [{"sample_role": role, "thickness_mm": .08 * i, "reflectance_ratio": [1.35, .3, .2, .1]}
                for i in range(1, 8)]

    white = {"sample_role": "bare_white", "thickness_mm": 0, "reflectance_ratio": [.95] * 4}
    black = {"sample_role": "bare_black", "thickness_mm": 0, "reflectance_ratio": [.05] * 4}
    rows = gradient("white_over_black") + [white, black] + gradient("black_over_white")
    dual = capture("dual", job_id="initial", kind="backing_calibration", observations=rows, backing={"thickness_mm": 3})
    stored = client.post("measurements", json=dual).json()
    original = stored["backing_ref"]
    assert client.post("measurements", json=dual).json()["status"] == "duplicate_stored"
    assert {row["side"]: row["reflectance_ratio"][0] for row in client.get("backings").json()["backings"]} == {
        "white": .95, "black": .05,
    }
    single = dict(dual, op_id="new", kind="backing_remeasure", backing_ref=original, side="white",
                  observations=gradient("white_over_black") + [white])
    current = client.post("measurements", json=single).json()["backing_ref"]
    assert current["black"] == original["black"] and current["white"] != original["white"]
    records = [json.loads(path.read_text())["payload"] for path in tmp_path.rglob("backings/*.json")]
    assert dual in records and single in records
    for op, ref in (("old", original), ("current", current)):
        samples = gradient("material_over_white") + gradient("material_over_black")
        samples[0]["transmittance_ratio"] = [.01] * 4
        data = capture(op, kind="material_capture", material={"name": "Orange"}, job_id="gradient",
                       observations=samples, backing_ref=ref)
        assert client.post("measurements", json=data).json()["target"] == "raw_archived"
        assert data in [item["payload"] for item in client.get("measurements/inbox").json()["records"]]
    transmission = {"sample_role": "transmittance", "thickness_mm": .2, "transmittance_ratio": [.4] * 4}
    assert client.post("measurements", json=dict(data, op_id="transmit", observations=[transmission])).status_code == 200
    assert client.post("measurements", json=dict(dual, op_id="bad", job_id="bad", observations=rows + [white])).status_code == 422


@pytest.mark.parametrize("field", ["illuminant", "observer", "response_profile_id", "response_curve_ref",
                                   "normalization", "measurement_mode", "illumination_mode"])
def test_backing_descriptor_mismatch(client, field):
    optics = {**capture()["optics"], field: "first"}
    different = {**optics, field: "other"}
    assert client.post("measurements", json=bare("white", optics=optics)).status_code == 200
    assert client.post("measurements", json=bare("black", optics=different)).status_code == 422
    ref = client.post("measurements", json=bare("black", optics=optics)).json()["backing_ref"]
    assert client.post("measurements", json=material(backing_ref=ref, optics=different)).status_code == 422


def test_only_explicit_pairings_are_usable(client, tmp_path):
    first = make_pair(client)
    for side in ("white", "black"):
        second = client.post("measurements", json=dict(bare(side), op_id=f"other-{side}", job_id="other")).json()
    mixed = {"white": first["white"], "black": second["backing_ref"]["black"]}
    assert client.post("measurements", json=material(backing_ref=mixed)).status_code == 422
    pair = {entry["side"]: entry for entry in store.list_backings() if entry["id"] == mixed[entry["side"]]["id"]}
    store.import_backings(tmp_path, {"backing_snapshot": pair, "backing_ref": mixed})
    assert client.post("measurements", json=material(backing_ref=mixed)).status_code == 200


@pytest.mark.parametrize("metadata", [{"color_space": "xyz"}, {"parameter_model": "spectral_n"},
                                     {"parameter_model": "stage_a_rgb", "color_space": "XYZ"}])
def test_explicit_non_rgb_fit_is_only_archived(client, tmp_path, metadata):
    payload = material()
    payload["fitted"].update(metadata)
    assert client.post("measurements", json=payload).json()["target"] == "raw_archived"
    assert not list(tmp_path.rglob("stage_A_parameters.json"))
    assert client.get("measurements/inbox").json()["records"][0]["payload"] == payload


def test_native_recipe_validation(client):
    native = capture("native", job_id="verify", kind="recipe_validation", substrate="white",
                     device={"model": "kolvum.box-s1", "transport": "usb"},
                     optics={"channel_kind": "bands", "geometry": "45/0", "unit": "reflectance_ratio"},
                     layers=[{"material_id": "red", "revision_id": "a", "thickness_mm": .08}],
                     observations=[{"reflectance_ratio": [1.35] * 8}])
    assert client.post("measurements", json=native).json()["target"] == "recipe_validation"
    prediction = {"model_version": "v1", "predicted_native": [1.36] * 8, "native_residuals": [-.01] * 8}
    predicted = dict(native, op_id="predicted", prediction=prediction)
    assert client.post("measurements", json=predicted).status_code == 200
    assert predicted in [item["payload"] for item in client.get("recipe-validations").json()["records"]]
    for change in ({"prediction": dict(prediction, predicted_native=[.1])}, {"measured_lab": [30, 10, 20]},
                   {"prediction": dict(prediction, delta_e=1)}):
        assert client.post("measurements", json={**native, **change}).status_code == 422


@pytest.mark.parametrize("after", ["stage_A_parameters.json", "material.json", "material_capture"])
def test_first_publication_crash_recovery(client, tmp_path, monkeypatch, after):
    real_write = store._write

    def crash(path, data):
        real_write(path, data)
        if after in path.parts:
            raise InterruptedErrorDuringTest

    class InterruptedErrorDuringTest(Exception):
        pass

    with monkeypatch.context() as patch:
        patch.setattr(store, "_write", crash)
        with pytest.raises(InterruptedErrorDuringTest):
            store.submit_measurement(material())
    marker, = tmp_path.rglob("pending_recovery/*.json")
    directory = tmp_path / json.loads(marker.read_text())["directory_name"]
    assert store.submit_measurement(capture("unrelated"))["status"] == "stored"
    committed = after == "material_capture"
    assert not marker.exists()
    for name in ("material.json", "stage_A_parameters.json"):
        assert (directory / name).exists() == committed
    assert store.submit_measurement(material())["status"] == ("duplicate_stored" if committed else "stored")
    assert not (directory / ".history").exists() and not marker.exists()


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
    for changed in ({"job_id": "reassigned", "material": {"name": "Sample"}}, {"version": "2"}, {"observations": [
        {"reflectance_ratio": [1.34, .4, .3, .2]}]}):
        conflict = client.post("measurements", json={**original, **changed})
        assert conflict.status_code == 409 and conflict.json()["status"] == "conflict"
        assert conflict.json()["record_id"] == stored["record_id"]
    conflicts = client.get("measurements/conflicts").json()["records"]
    assert len(conflicts) == 3 and any(row["payload"].get("version") == "2" for row in conflicts)
    raw = capture("raw", kind="material_capture", job_id="bands", material={"name": "MultiBand"}, specimen={"thickness_mm": .3})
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
    wrapped = material("wrapped")
    wrapped["fitted"]["parameters"] = {
        "channels": [{"E": [1.35] * 4, "k": [1] * 4}],
        "substrates": [{"substrate_id": "white", "C0": [.9] * 4}],
    }
    assert client.post("measurements", json=wrapped).json()["target"] == "raw_archived"
    assert wrapped in [row["payload"] for row in store.list_measurements("inbox")]
    assert params_path.read_bytes() == params and not (directory / ".history").exists()


def test_rollback_interrupted_before_marker_removal(client, tmp_path, monkeypatch):
    original = store.submit_measurement(material())
    directory = tmp_path / original["directory_name"]
    pending = tmp_path / "_sync/measurements/pending_recovery"
    real_unlink, real_write = Path.unlink, store._write

    def interrupt(path, *args, **kwargs):
        if path.parent == pending:
            raise OSError("interrupted before marker removal")
        return real_unlink(path, *args, **kwargs)

    def fail_receipt(path, value):
        if path.parent.name == "material_capture":
            raise OSError("receipt write failed")
        real_write(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", interrupt)
        patch.setattr(store, "_write", fail_receipt)
        assert store.submit_measurement(material("next"))["status"] == "storage_error"
    marker, = pending.glob("*.json")
    backup = directory / json.loads(marker.read_text())["backup_key"]
    assert backup.is_file()
    # A missing backup with an inconsistent pair blocks only this material.
    backup.unlink()
    stage = directory / "stage_A_parameters.json"
    previous = stage.read_bytes()
    stage.write_text("{}")
    assert store.submit_measurement(material("next"))["status"] == "storage_error"
    other = material("blue")
    other["material"]["source_id"] = "blue"
    assert store.submit_measurement(other)["status"] == "stored"
    assert marker.is_file()
    # Reproduce the old crash window with a verified restored pair but no backup.
    stage.write_bytes(previous)
    assert store.submit_measurement(capture("unrelated"))["status"] == "stored"
    assert not marker.exists()
    assert store.submit_measurement(material("next"))["status"] == "stored"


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


def test_late_capture_keeps_its_job_when_another_pair_has_started(client, tmp_path):
    late = dict(bare("white"), job_id="A", op_id="late")
    current = dict(bare("black"), job_id="B", op_id="current")
    assert client.post("measurements", json=current).json()["draft"]
    assert client.post("measurements", json=late).json()["draft"]
    assert all(row["draft"] for row in client.get("backings").json()["backings"])
    payloads = [json.loads(path.read_text())["payload"] for path in tmp_path.rglob("backings/*.json")]
    assert {row["op_id"]: row["job_id"] for row in payloads} == {"late": "A", "current": "B"}


def test_library_exposes_bound_versions_without_raw_measurements(client):
    from api.schemas.responses import SavedMaterialLibraryItemResponse, public_material_response_item

    ref = make_pair(client)
    store.submit_measurement(material(backing_ref=ref))
    [item] = library.list_saved_stage_a_material_archives()
    row = SavedMaterialLibraryItemResponse.model_validate(public_material_response_item(item)).model_dump()
    assert row["backing_ref"] == ref
    assert "measurement" not in row and "backing_snapshot" not in row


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
    for preserved in (b"calibration_ref", b"secret", b"/tmp/file"):
        assert preserved in b"".join(files.values())
    assert b"private.device" not in b"".join(files.values())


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


def test_r1_audit_regressions(client, tmp_path, monkeypatch):
    # P1-1: Sustained write failure during material.json write must never corrupt original .history backup on replay.
    m5 = material("m5")
    m5["fitted"]["parameters"]["channels"][0]["k"][0] = 123
    r5 = client.post("measurements", json=m5).json()
    assert r5["status"] == "stored"
    directory = tmp_path / r5["directory_name"]
    m6 = material("m6")
    m6["fitted"]["parameters"]["channels"][0]["k"][0] = 150
    real_write = library._write_material_json
    failing = {"active": False}

    def flaky_write(target: Path, data: dict):
        if target.name == "material.json":
            failing["active"] = True
        if failing["active"]:
            raise OSError("disk full")
        return real_write(target, data)

    monkeypatch.setattr(library, "_write_material_json", flaky_write)
    assert client.post("measurements", json=m6).status_code == 503
    monkeypatch.setattr(library, "_write_material_json", real_write)
    r6 = client.post("measurements", json=m6).json()
    assert r6["status"] == "stored"
    backup = json.loads((directory / r6["backup_key"]).read_text())
    assert backup["archive"]["measurement"]["op_id"] == "m5"
    assert backup["parameters"]["parameters"]["channels"][0]["k"][0] == 123

    # P1-2: Cross-source overwrite rejected 422; scoped reads isolate plugins (colon boundary prevents meter vs meter.a overlap).
    other = {**material("foreign"), "source_scope": "meter.b"}
    other["material"]["directory_name"] = r5["directory_name"]
    assert client.post("measurements", json=other).status_code == 422
    assert client.post("measurements", json=capture("priv-1", source_scope="private.device")).status_code == 200
    assert client.post("measurements", json=capture("scoped-1", source_scope="meter:dev1")).status_code == 200
    scoped_inbox = client.get("measurements/inbox", params={"source_scope_prefix": "meter"}).json()["records"]
    assert len(scoped_inbox) == 1 and scoped_inbox[0]["receipt"]["source_scope"] == "meter:dev1"
    assert client.get("measurements/inbox", params={"source_scope_prefix": "private"}).json()["records"] == []

    # R2 P1-A: m5 -> m6 fail+rollback -> m7 succeeds -> retry m6 fails on receipt must NOT roll back m7 to m5!
    m7 = material("m7")
    m7["fitted"]["parameters"]["channels"][0]["k"][0] = 200
    assert client.post("measurements", json=m7).json()["status"] == "stored"
    m6b = material("m6b")
    m6b["fitted"]["parameters"]["channels"][0]["k"][0] = 160
    def fail_material_once(target: Path, data: dict):
        if target.name == "material.json":
            raise OSError("fail material")
        return real_write(target, data)
    monkeypatch.setattr(library, "_write_material_json", fail_material_once)
    assert client.post("measurements", json=m6b).status_code == 503
    monkeypatch.setattr(library, "_write_material_json", real_write)
    m7b = material("m7b")
    m7b["fitted"]["parameters"]["channels"][0]["k"][0] = 210
    assert client.post("measurements", json=m7b).json()["status"] == "stored"
    def fail_receipt(target: Path, data: dict):
        if target.parent.name == "material_capture":
            raise OSError("fail receipt")
        return real_write(target, data)
    monkeypatch.setattr(library, "_write_material_json", fail_receipt)
    assert client.post("measurements", json=m6b).status_code == 503
    monkeypatch.setattr(library, "_write_material_json", real_write)
    assert json.loads((directory / "stage_A_parameters.json").read_text())["parameters"]["channels"][0]["k"][0] == 210
    assert json.loads((directory / "material.json").read_text())["measurement"]["op_id"] == "m7b"

    # R1 P1-4: empty parameters {}, second channel invalid k/E, negative black C0 all rejected 422.
    assert client.post("measurements", json=capture("empty-p", observations=[], fitted={"parameters": {}})).status_code == 422
    bad_ch2 = material("bad-ch2")
    bad_ch2["fitted"]["parameters"]["channels"].append({"E": [0.5, 0.2, 0.1], "k": [1, False, 1]})
    assert client.post("measurements", json=bad_ch2).status_code == 422
    bad_sub = material("bad-sub")
    bad_sub["fitted"]["parameters"]["substrates"][1]["C0"] = [-0.1, 0.0, 0.0]
    assert client.post("measurements", json=bad_sub).status_code == 422

    # R1 P1-6: warning text, including local paths, is preserved.
    arch_path_kv = directory / "material.json"
    arch_kv = json.loads(arch_path_kv.read_text())
    arch_kv["fit_summary"]["warnings"] = ["file=/Users/example/private.icc", "path:../private/local.json", "ok warning"]
    library._write_material_json(arch_path_kv, arch_kv)
    prep_kv = prepare_contribution("materials", r5["directory_name"])
    mat_kv = prep_kv.files["material.json"]
    assert b"/Users/example/private.icc" in mat_kv and b"../private/local.json" in mat_kv and b"ok warning" in mat_kv

    # P1-3: Numerically equal replays (1 vs 1.0, 0.0 vs -0.0) are duplicate_stored (200), not conflict (409).
    num1 = capture("num-eq", observations=[{"reflectance_ratio": [1, 0.0, 0.5, 0.2]}])
    assert client.post("measurements", json=num1).json()["status"] == "stored"
    num2 = capture("num-eq", observations=[{"reflectance_ratio": [1.0, -0.0, 0.5, 0.2]}])
    assert client.post("measurements", json=num2).json()["status"] == "duplicate_stored"

    # P1-4: Missing material on material_capture & junk/invalid fitted payloads rejected 422.
    assert client.post("measurements", json=capture("no-mat", kind="material_capture", job_id="j1", specimen={"thickness_mm": 0.3})).status_code == 422
    assert client.post("measurements", json=capture("warn-only", observations=[], fitted={"warnings": ["ok"]})).status_code == 422
    assert client.post("measurements", json={**material("neg-e"), "fitted": {"E": [-1, 0.2, 0.3], "k": [1, 1, 1], "C0": [0.9, 0.9, 0.9]}}).status_code == 422
    assert client.post("measurements", json={**material("str-k"), "fitted": {"E": [0.5, 0.2, 0.3], "k": ["bad", 1, 1], "C0": [0.9, 0.9, 0.9]}}).status_code == 422

    # P2-4: Non-existent directory_name returns 422, not 503.
    missing_dir = material("missing-dir")
    missing_dir["material"]["directory_name"] = "absent-dir"
    assert client.post("measurements", json=missing_dir).status_code == 422

    # P2-2: Mismatched backing optical channel counts rejected 422.
    assert client.post("measurements", json={**bare("white"), "op_id": "mm-w", "job_id": "mismatch"}).status_code == 200
    bad_black = {
        **bare("black"), "op_id": "mm-b", "job_id": "mismatch",
        "optics": {"unit": "reflectance_ratio", "channel_kind": "bands", "geometry": "45/0"},
        "observations": [{"reflectance_ratio": [0.05]}],
    }
    assert client.post("measurements", json=bad_black).status_code == 422

    # P2-1: New material_capture without backing_ref clears stale backing binding.
    pair_ref = make_pair(client)
    with_b = material("with-b", backing_ref=pair_ref)
    res_b = client.post("measurements", json=with_b).json()
    b_dir = tmp_path / res_b["directory_name"]
    assert "backing_ref" in json.loads((b_dir / "material.json").read_text())
    no_b = material("no-b")
    no_b["material"]["source_id"] = with_b["material"]["source_id"]
    assert client.post("measurements", json=no_b).json()["status"] == "stored"
    updated = json.loads((b_dir / "material.json").read_text())
    assert "backing_ref" not in updated and "backing_snapshot" not in updated

    # P1-5: Failed ZIP import rolls back newly written imported_backings cleanly.
    with_b_exp = library.export_saved_stage_a_material_archives(
        directory_names=[client.post("measurements", json=material("exp-b", backing_ref=pair_ref)).json()["directory_name"]],
        materials_dir=str(tmp_path),
    )
    dest = tmp_path / "dest-fail"
    dest.mkdir()
    monkeypatch.setattr(library.material_access, "publish_material", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("publish fail")))
    with pytest.raises(OSError, match="publish fail"):
        library.import_saved_stage_a_material_archives(archive_path=with_b_exp.archive_path, materials_dir=str(dest))
    assert not list((dest / "_sync" / "measurements" / "imported_backings").glob("*.json"))

    # P1-6: Public contribution preserves embedded paths and diagnostic fields.
    from core.resource_contribution import contribution_package
    arch_path = b_dir / "material.json"
    arch = json.loads(arch_path.read_text())
    arch["fit_summary"]["warnings"] = ["file /Users/example/profile failed", "normal warning"]
    arch["fit_summary"]["nested_rel"] = "../private/measurement.json"
    arch["material_summary"]["layer_height_mm"] = {"calibration_ref": "secret-lh", "path": "/etc/passwd"}
    library._write_material_json(arch_path, arch)
    prep = prepare_contribution("materials", res_b["directory_name"])
    assert prep.compatibility["layer_height_mm"] is None
    zip_bytes, _, _ = contribution_package(prep, prep.display, "tester")
    assert b"/Users/example/profile" in zip_bytes
    assert b"../private/measurement.json" in zip_bytes
    assert b"secret-lh" in zip_bytes
    assert b"/etc/passwd" in zip_bytes
    assert b"normal warning" in zip_bytes

    # R3 P1 Window A: Torn m8+200 rollback recovers full m7+200 pair before unrelated inbox or retry.
    from core.single_stage import measurement_store as ms
    base_m7 = material("r3-m7")
    base_m7["fitted"]["parameters"]["channels"][0]["k"][0] = 200
    res_m7 = client.post("measurements", json=base_m7).json()
    assert res_m7["status"] == "stored"
    m7_dir = tmp_path / res_m7["directory_name"]
    m8_payload = {**material("r3-m8"), "material": {**base_m7["material"], "directory_name": res_m7["directory_name"]}}
    m8_payload["fitted"]["parameters"]["channels"][0]["k"][0] = 201
    real_write = ms._write
    mat_writes = 0

    def fail_m8_receipt_and_archive_rollback(target_path: Path, value: dict):
        nonlocal mat_writes
        if target_path.parent.name == "material_capture":
            raise OSError("receipt disk full")
        if target_path == m7_dir / "material.json":
            mat_writes += 1
            if mat_writes == 2:
                raise OSError("archive rollback failed")
        return real_write(target_path, value)

    monkeypatch.setattr(ms, "_write", fail_m8_receipt_and_archive_rollback)
    assert client.post("measurements", json=m8_payload).status_code == 503
    monkeypatch.setattr(ms, "_write", real_write)
    # Disk is now torn: material.json has m8, stage_A has 200. An unrelated inbox submit must restore m7+200 cleanly.
    assert client.post("measurements", json=capture("r3-unrelated")).status_code == 200
    assert json.loads((m7_dir / "material.json").read_text())["measurement"]["op_id"] == "r3-m7"
    assert json.loads((m7_dir / "stage_A_parameters.json").read_text())["parameters"]["channels"][0]["k"][0] == 200
    # Replaying m8 now commits 201 and backs up clean m7+200 (not torn m8+200).
    res_m8 = client.post("measurements", json=m8_payload).json()
    assert res_m8["status"] == "stored"
    m8_backup = json.loads((m7_dir / res_m8["backup_key"]).read_text())
    assert m8_backup["archive"]["measurement"]["op_id"] == "r3-m7"
    assert m8_backup["parameters"]["parameters"]["channels"][0]["k"][0] == 200

    # R3 P1 Window B: Committed receipt with failed pending_recovery unlink keeps historical backup intact.
    m9_payload = {**material("r3-m9"), "material": {**base_m7["material"], "directory_name": res_m7["directory_name"]}}
    m9_payload["fitted"]["parameters"]["channels"][0]["k"][0] = 209
    real_unlink = Path.unlink
    pending_dir = tmp_path / "_sync" / "measurements" / "pending_recovery"

    def fail_pending_unlink(self: Path, *args, **kwargs):
        if self.parent == pending_dir and self.suffix == ".json":
            raise OSError("pending unlink EACCES")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_pending_unlink)
    assert client.post("measurements", json=m9_payload).status_code == 503
    monkeypatch.setattr(Path, "unlink", real_unlink)
    res_m9_dup = client.post("measurements", json=m9_payload).json()
    assert res_m9_dup["status"] == "duplicate_stored"
    assert (m7_dir / res_m9_dup["backup_key"]).is_file()

    # R3 P2-A: https:// response_curve_ref preserved (conflicts if changed), UNC stripped, null == omitted.
    https_snap_a = {
        "id": "b-https-w", "revision": "r1", "side": "white", "thickness_mm": 3.0,
        "reflectance_ratio": [0.9],
        "optics": {"unit": "reflectance_ratio", "channel_kind": "bands", "geometry": "45/0",
                   "response_curve_ref": "https://example.com/a.csv"},
    }
    https_snap_b = {
        "id": "b-https-b", "revision": "r1", "side": "black", "thickness_mm": 3.0,
        "reflectance_ratio": [0.05],
        "optics": {"unit": "reflectance_ratio", "channel_kind": "bands", "geometry": "45/0",
                   "response_curve_ref": None},
    }
    from core.single_stage.measurement import BackingSnapshot
    pub_a = BackingSnapshot.model_validate(https_snap_a).public_fields()
    assert pub_a["optics"]["response_curve_ref"] == "https://example.com/a.csv"
    pub_b_null = BackingSnapshot.model_validate(https_snap_b).public_fields()
    pub_b_omitted = BackingSnapshot.model_validate({
        **https_snap_b, "optics": {"unit": "reflectance_ratio", "channel_kind": "bands", "geometry": "45/0"},
    }).public_fields()
    assert pub_b_null == pub_b_omitted
    local_ref = r"file=\\fileserver\private\curve.csv"
    assert BackingSnapshot.model_validate({
        **https_snap_a, "optics": {**https_snap_a["optics"], "response_curve_ref": local_ref},
    }).public_fields()["optics"]["response_curve_ref"] == local_ref
    ms.import_backings(tmp_path, {"backing_snapshot": {"white": https_snap_a, "black": https_snap_b}})
    # Same version with omitted null ref succeeds; changing https a.csv -> b.csv conflicts.
    ms.import_backings(tmp_path, {"backing_snapshot": {"white": https_snap_a, "black": pub_b_omitted}})
    changed_a = {**https_snap_a, "optics": {**https_snap_a["optics"], "response_curve_ref": "https://example.com/b.csv"}}
    with pytest.raises(ValueError, match="Backing conflict"):
        ms.import_backings(tmp_path, {"backing_snapshot": {"white": changed_a, "black": https_snap_b}})

    # R3 P2-B: fitted_substrates format accepted; negative fitted_substrates.black.C0 rejected 422.
    fs_ok = {
        **material("fs-ok"),
        "fitted": {
            "param_type": "stage_A",
            "parameters": {"channels": [{"E": [0.8, 0.7, 0.6], "k": [10.0, 12.0, 14.0]}]},
            "fitted_substrates": {"white": {"C0": [0.95, 0.94, 0.92]}, "black": {"C0": [0.05, 0.05, 0.05]}},
        },
    }
    assert client.post("measurements", json=fs_ok).json()["status"] == "stored"
    fs_bad = {
        **material("fs-bad"),
        "fitted": {
            "param_type": "stage_A",
            "parameters": {
                "channels": [{"E": [0.8, 0.7, 0.6], "k": [10.0, 12.0, 14.0]}],
                "substrates": [{"substrate_id": "white", "C0": [0.95, 0.94, 0.92]}],
            },
            "fitted_substrates": {"black": {"C0": [-1.0, 0.0, 0.0]}},
        },
    }
    assert client.post("measurements", json=fs_bad).status_code == 422

    # R2 P2-A: Half-pair leftover in imported_backings never appears as draft=False.
    half_file = tmp_path / "_sync" / "measurements" / "imported_backings" / "orphan_half.json"
    half_file.parent.mkdir(parents=True, exist_ok=True)
    orphan_snap = {
        "id": "orphan-w", "revision": "r1", "side": "white", "thickness_mm": 3.0,
        "reflectance_ratio": [0.9],
        "optics": {"unit": "reflectance_ratio", "channel_kind": "bands", "geometry": "45/0"},
    }
    half_file.write_text(json.dumps({
        "snapshot": orphan_snap,
        "backing_ref": {"white": {"id": "orphan-w", "revision": "r1"}, "black": {"id": "missing-b", "revision": "r1"}},
    }))
    orphan_entry = [b for b in ms.list_backings() if b["id"] == "orphan-w"][0]
    assert orphan_entry["draft"] is True and orphan_entry["backing_ref"] is None


def test_malformed_backing_ref_isolated_in_list_and_rejected_on_import(client, tmp_path):
    from api.schemas.responses import SavedMaterialLibraryItemResponse

    healthy = client.post("measurements", json=material("p1-4-good")).json()
    assert healthy["status"] == "stored"
    broken_req = material("p1-4-broken")
    broken_req["material"]["source_id"] = "p1-4-broken-src"
    broken = client.post("measurements", json=broken_req).json()
    assert broken["status"] == "stored"
    broken_arch_path = tmp_path / broken["directory_name"] / "material.json"
    broken_arch = json.loads(broken_arch_path.read_text())
    broken_arch["backing_ref"] = {"white": {"id": "w1", "revision": "r1"}}  # missing black
    library._write_material_json(broken_arch_path, broken_arch)

    items = library.list_saved_stage_a_material_archives(materials_dir=str(tmp_path))
    assert len(items) == 2
    summaries = [SavedMaterialLibraryItemResponse.model_validate(item) for item in items]
    by_dir = {s.directory_name: s for s in summaries}
    assert by_dir[broken["directory_name"]].backing_ref is None

    exported = library.export_saved_stage_a_material_archives(
        directory_names=[broken["directory_name"]],
        materials_dir=str(tmp_path),
    )
    dest = tmp_path / "dest-malformed"
    dest.mkdir()
    with pytest.raises(ValueError):
        library.import_saved_stage_a_material_archives(
            archive_path=exported.archive_path,
            materials_dir=str(dest),
        )
    assert library.list_saved_stage_a_material_archives(materials_dir=str(dest)) == []
