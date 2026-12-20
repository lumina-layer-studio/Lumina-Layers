"""Optional integration tests for Phase A4 Postgres backends.
Phase A4 Postgres 后端可选集成测试。

These tests are skipped unless ``LUMINA_INTEGRATION_DB_URL`` points at a
throwaway Postgres database. They apply the Alembic schema before running
and truncate the A4 tables around each test.
仅当 ``LUMINA_INTEGRATION_DB_URL`` 指向可丢弃的 Postgres 数据库时运行；测试前
应用 Alembic schema，并在每个用例前后清空 A4 表。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

import numpy as np
import pytest
from helpers_fs import symlink_or_skip


ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = ROOT / "api" / "migrations" / "alembic.ini"
# The in-memory variants stay in the fast tier; only the database variant needs Postgres.
_POSTGRES = pytest.param("postgres", marks=pytest.mark.integration)


def _integration_db_url() -> str:
    url = os.environ.get("LUMINA_INTEGRATION_DB_URL", "").strip()
    if not url:
        pytest.skip("LUMINA_INTEGRATION_DB_URL is not set")
    return url


def _migrate(direction: str, revision: str) -> None:
    # The migration CLI configures the root logger. Isolate it from API log-capture tests.
    subprocess.run([sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI), direction, revision], check=True)


@pytest.fixture()
def postgres_engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[object]:
    """Create a migrated SQLAlchemy engine for an integration test.
    为集成测试创建已应用迁移的 SQLAlchemy engine。
    """
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("psycopg")
    pytest.importorskip("alembic")
    from sqlalchemy import create_engine, text

    url = _integration_db_url()
    monkeypatch.setenv("LUMINA_DATABASE_URL", url)
    _migrate("upgrade", "head")
    engine = create_engine(url, pool_pre_ping=True)
    truncate_sql = text("TRUNCATE TABLE session_temp_files, files, sessions CASCADE")
    with engine.begin() as conn:
        conn.execute(truncate_sql)
    try:
        yield engine
    finally:
        with engine.begin() as conn:
            conn.execute(truncate_sql)
        engine.dispose()


@pytest.mark.integration
def test_postgres_session_backend_crud_and_close(postgres_engine: object) -> None:
    """Postgres session backend should support CRUD, temp-file cleanup, and close.
    Postgres session 后端应支持 CRUD、临时文件清理和关闭。
    """
    from api.session_store_postgres import PostgresSessionBackend

    store = PostgresSessionBackend(ttl=30, engine=postgres_engine)
    session_id = store.create()
    store.put(session_id, "color_mode", "4-Color")
    store.put(session_id, "region_mask", np.array([[True, False]], dtype=np.bool_))
    store.put(session_id, "free_color_set", {"#000000", "#ffffff"})
    session_data = store.get(session_id)
    assert session_data is not None
    assert session_data["color_mode"] == "4-Color"
    np.testing.assert_array_equal(
        session_data["region_mask"],
        np.array([[True, False]], dtype=np.bool_),
    )
    assert session_data["free_color_set"] == {"#000000", "#ffffff"}

    store.put(
        session_id,
        "preview_cache",
        {"glb_job_token": "current", "glb_url": None},
    )
    assert store.compare_and_set(
        session_id,
        "preview_cache",
        {"glb_job_token": "current", "glb_url": "/api/files/ready"},
        revision_path=("glb_job_token",),
        expected_revision="current",
    ) is True
    assert store.compare_and_set(
        session_id,
        "preview_cache",
        {"glb_job_token": "stale", "glb_url": "/api/files/stale"},
        revision_path=("glb_job_token",),
        expected_revision="stale",
    ) is False
    assert store.get(session_id)["preview_cache"]["glb_url"] == "/api/files/ready"

    fd, path = tempfile.mkstemp(suffix=".tmp")
    os.close(fd)
    store.register_temp_file(session_id, path)
    assert store.get_temp_file_paths(session_id) == [path]

    assert store.close(session_id) == 1
    assert store.exists(session_id) is False
    assert os.path.exists(path) is False
    assert session_id in store.get_registry_cleanup_candidate_session_ids()


@pytest.mark.integration
def test_postgres_fit_result_commit_requires_active_session(postgres_engine, monkeypatch, tmp_path):
    from api.session_store_postgres import PostgresSessionBackend

    store = PostgresSessionBackend(engine=postgres_engine)
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "_now", lambda: now)
    session_id = store.create()
    store.put(session_id, "dataset", "original")
    path = tmp_path / "stage_A_parameters.json"
    path.write_text("{}", encoding="utf-8")
    values = {"stage_a_params_path": str(path), "stage_a_fit_summary": {"colors": ["White"]}}

    assert store.update_active_with_temp_file(session_id, values, str(path))
    assert store.get_snapshot(session_id) == {"dataset": "original", **values}
    assert store.get_temp_file_paths(session_id) == [str(path)]

    assert store.close(session_id) == 1
    assert not path.exists()
    assert not store.update_active_with_temp_file(session_id, values, str(path))
    now += timedelta(seconds=1801)
    assert store.get(session_id) is None  # Also prunes the expired tombstone.
    assert not store.update_active_with_temp_file(session_id, values, str(path))
    assert store.get_snapshot(session_id) is None
    assert store.get_temp_file_paths(session_id) == []


@pytest.mark.integration
def test_postgres_file_registry_register_resolve_and_cleanup(postgres_engine: object) -> None:
    """Postgres registry should register, resolve, and clean session files.
    Postgres registry 应能注册、解析并清理 session 文件。
    """
    from api.file_registry_postgres import PostgresFileRegistryBackend
    from api.session_store_postgres import PostgresSessionBackend

    store = PostgresSessionBackend(ttl=30, engine=postgres_engine)
    registry = PostgresFileRegistryBackend(engine=postgres_engine)
    session_id = store.create()

    fd, path = tempfile.mkstemp(suffix=".bin")
    os.write(fd, b"content")
    os.close(fd)

    file_id = registry.register_path(session_id, path, "artifact.bin")
    assert registry.resolve(file_id) == (path, "artifact.bin")
    entry = registry.get_entry(file_id)
    assert entry is not None
    assert entry["lifecycle"] == "session_bound"

    assert registry.cleanup_session(session_id) == 1
    assert registry.resolve(file_id) is None
    assert os.path.exists(path) is False


@pytest.mark.integration
def test_concurrent_cleanup_keeps_final_file_until_last_postgres_owner(postgres_engine, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from api.file_registry_postgres import PostgresFileRegistryBackend

    registry = PostgresFileRegistryBackend(postgres_engine)
    path = tmp_path / "layer.png"
    path.write_bytes(b"layer")
    alias = tmp_path / "alternative.png"
    symlink_or_skip(alias, path)
    ids = [registry.register_path(f"session-{i}", str(alias if i % 2 else path)) for i in range(7)]
    ids.append(registry.register_path("last", str(path)))
    # A row from a previous server keeps its original spelling during a rolling upgrade.
    from sqlalchemy import text
    with postgres_engine.begin() as conn:
        conn.execute(text("UPDATE files SET physical_key=NULL WHERE owner_id=:owner"), {"owner": "last"})
    assert registry.referenced_paths({str(path), str(alias)}) == {str(path), str(alias)}
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(registry.cleanup_file, ids[:-1]))
    assert registry.resolve(ids[-1]) == (str(path), "layer.png")
    registry.cleanup_file(ids[-1])
    assert not path.exists()


@pytest.mark.integration
@pytest.mark.parametrize("previous_revision", ["003", "004"])
def test_file_path_migration_preserves_legacy_downloads(postgres_engine, tmp_path, previous_revision):
    from sqlalchemy import text
    from api.file_registry_postgres import PostgresFileRegistryBackend

    path = tmp_path / "cached.png"
    path.write_bytes(b"preview")
    alias = tmp_path / "old-spelling.png"
    symlink_or_skip(alias, path)
    registry = PostgresFileRegistryBackend(postgres_engine)
    old = registry.register_path("old", str(alias))
    kept = registry.register_path("kept", str(path))
    unavailable = tmp_path / "offline.png"
    unavailable.touch()
    absent = registry.register_path("offline", str(unavailable))
    unavailable.unlink()
    _migrate("downgrade", previous_revision)
    _migrate("upgrade", "head")
    with postgres_engine.begin() as conn:
        keys = conn.execute(text("SELECT DISTINCT physical_key FROM files")).scalars().all()
        original = conn.execute(text("SELECT storage_key FROM files WHERE owner_id=\'old\'")).scalar_one()
        assert original == str(alias)
    stat = path.stat()
    assert set(keys) == {f"inode:{stat.st_dev}:{stat.st_ino}", None}
    assert registry.resolve(absent) is None
    registry.cleanup_file(old)
    assert registry.resolve(kept) == (str(path), path.name)


@pytest.mark.integration
def test_postgres_file_registry_preserves_non_uuid_owner_ids(postgres_engine: object) -> None:
    """Postgres registry should retain arbitrary FileRegistry owner IDs.
    Postgres registry 应保留任意 FileRegistry owner ID。
    """
    from api.file_registry_postgres import PostgresFileRegistryBackend

    registry = PostgresFileRegistryBackend(engine=postgres_engine)
    owner_id = "material-library:owner"
    fd, path = tempfile.mkstemp(suffix=".bin")
    os.write(fd, b"content")
    os.close(fd)

    file_id = registry.register_path(owner_id, path, "artifact.bin")
    entry = registry.get_entry(file_id)
    assert entry is not None
    assert entry["session_id"] == owner_id
    assert set(registry.get_session_entries(owner_id)) == {file_id}

    assert registry.cleanup_session(owner_id) == 1
    assert registry.resolve(file_id) is None
    assert os.path.exists(path) is False


@pytest.fixture(params=["memory", _POSTGRES])
def file_stores(request):
    from api.file_registry import FileRegistry
    from api.session_store import SessionStore
    if request.param == "memory":
        return SessionStore(), FileRegistry()
    from api.file_registry_postgres import PostgresFileRegistryBackend
    from api.session_store_postgres import PostgresSessionBackend
    engine = request.getfixturevalue("postgres_engine")
    return PostgresSessionBackend(engine=engine), PostgresFileRegistryBackend(engine)


def test_shared_file_survives_periodic_session_directory_cleanup(file_stores, tmp_path, monkeypatch):
    import time
    from api.app import _run_cleanup_pass
    store, registry = file_stores
    wall = time.time()
    monkeypatch.setattr(time, "time", lambda: wall)
    old = store.create()
    folder = tmp_path / "session"
    folder.mkdir()
    kept = folder / "shared.bin"
    kept.write_bytes(b"download")
    unused = folder / "unused.bin"
    unused.touch()
    store.register_temp_file(old, str(folder))
    registry.register_path(old, str(kept))
    wall += 1200
    active = store.create()
    download = registry.register_path(active, str(kept))
    wall += 700
    _run_cleanup_pass(active_session_store=store, active_file_registry=registry)
    assert not store.exists(old) and store.exists(active)
    assert Path(registry.resolve(download)[0]).read_bytes() == b"download"
    assert not unused.exists()


def test_directory_release_keeps_target_until_last_link_download_closes(file_stores, tmp_path):
    store, registry = file_stores
    session = store.create()
    owned = tmp_path / "session"
    owned.mkdir()
    target = owned / "registered-by-directory"
    target.write_bytes(b"retained")
    store.register_temp_file(session, str(owned))
    alias = tmp_path / "link"
    symlink_or_skip(alias, target)
    download = registry.register_path("other", str(alias))
    store.close(session, registry=registry)
    assert Path(registry.resolve(download)[0]).read_bytes() == b"retained"
    registry.cleanup_file(download)
    assert not target.exists() and not os.path.lexists(alias)


def test_case_aliases_and_distinct_case_sensitive_names(file_stores, tmp_path):
    _, registry = file_stores
    first, second = tmp_path / "CAP.bin", tmp_path / "cap.bin"
    first.write_bytes(b"one")
    if not second.exists():
        second.write_bytes(b"two")
    shared = first.samefile(second)
    a = registry.register_path("one", str(first))
    b = registry.register_path("two", str(second))
    assert registry.cleanup_file(a) == 1
    assert Path(registry.resolve(b)[0]).read_bytes() == (b"one" if shared else b"two")
    assert registry.cleanup_file(b) == 1 and not second.exists()


@pytest.mark.parametrize("last_expires", [False, True])
def test_last_symlink_releases_registered_names_only(file_stores, tmp_path, last_expires, monkeypatch):
    _, registry = file_stores
    target, alias = tmp_path/"owned.bin", tmp_path/"registered-link"
    target.write_bytes(b"owned")
    symlink_or_skip(alias, target)
    first = registry.register_path("first", str(target))
    last = registry.register_path("last", str(alias), ttl_seconds=0 if last_expires else None)
    assert registry.cleanup_file(first) == 1 and alias.read_bytes() == b"owned"
    assert (registry.cleanup_expired() if last_expires else registry.cleanup_file(last)) == 1
    assert not target.exists() and not os.path.lexists(alias)
    outside = tmp_path/"unmanaged"
    outside.mkdir()
    monkeypatch.setattr("api.file_registry.MATERIALS_DIR", str(outside))
    external = outside/"external.bin"
    external.write_bytes(b"keep")
    alias.symlink_to(external)
    registry.cleanup_file(registry.register_path("link-only", str(alias)))
    assert external.read_bytes() == b"keep" and not os.path.lexists(alias)
    protected_alias = tmp_path / outside.name.upper() / external.name
    if protected_alias.exists():
        registry.cleanup_file(registry.register_path("catalog", str(protected_alias)))
        assert external.read_bytes() == b"keep"


def test_replaced_path_preserves_new_file_and_expires_the_old_download(file_stores, tmp_path):
    _, registry = file_stores
    path, fresh = tmp_path / "result", tmp_path / "new-result"
    path.write_bytes(b"old")
    first = registry.register_path("old", str(path))
    fresh.write_bytes(b"new")
    fresh.replace(path)
    second = registry.register_path("new", str(path))
    assert registry.resolve(first) is None
    assert Path(registry.resolve(second)[0]).read_bytes() == b"new"
    assert registry.cleanup_file(second) == 1 and not path.exists()


def test_registration_fails_after_last_cleanup_wins_the_path_lock(file_stores, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    _, registry = file_stores
    path = tmp_path/"result.bin"
    path.touch()
    first = registry.register_path("first", str(path))
    deleting, registering, release = Event(), Event(), Event()
    original = registry._delete_path

    def delete(p):
        deleting.set()
        assert release.wait(5)
        return original(p)

    def register():
        registering.set()
        return registry.register_path("second", str(path))

    monkeypatch.setattr(registry, "_delete_path", delete)
    with ThreadPoolExecutor(2) as pool:
        cleaned = pool.submit(registry.cleanup_file, first)
        assert deleting.wait(5)
        new = pool.submit(register)
        assert registering.wait(5)
        release.set()
        assert cleaned.result(timeout=5) == 1
        with pytest.raises(FileNotFoundError):
            new.result(timeout=5)


@pytest.mark.parametrize("backend", ["memory", _POSTGRES])
def test_active_wire_map_retention_and_replacement_during_export(backend, request, monkeypatch):
    from io import BytesIO

    from fastapi.testclient import TestClient
    from PIL import Image, ImageDraw
    from api.app import create_app, _run_cleanup_pass
    from api.dependencies import get_file_registry, get_session_store
    from api.file_registry import FileRegistry
    from api.routers.converter.wire_map_assets import pin_session_wire_map
    from api.schemas.converter import CloisonneOptions
    from api.session_store import SessionStore

    if backend == "postgres":
        from api.file_registry_postgres import PostgresFileRegistryBackend
        from api.session_store_postgres import PostgresSessionBackend
        engine = request.getfixturevalue("postgres_engine")
        store, registry = PostgresSessionBackend(engine=engine), PostgresFileRegistryBackend(engine=engine)
    else:
        store, registry = SessionStore(), FileRegistry()
    app = create_app()
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(app)
    sid = store.create()
    store.put(sid, "preview_cache", {"target_w": 64, "target_h": 64})
    options = CloisonneOptions(enable_cloisonne=True, cloisonne_wire_source="custom")

    def upload(x):
        buffer = BytesIO()
        image = Image.new("L", (64, 64), "white")
        ImageDraw.Draw(image).line((x, 0, x, 63), fill="black", width=2)
        image.save(buffer, format="PNG")
        response = client.post("/api/convert/upload-cloisonne-wire-map", data={"session_id": sid},
                               files={"wire_map": ("guide.png", buffer.getvalue(), "image/png")})
        assert response.status_code == 200, response.text
        return Path(store.get(sid)["cloisonne_wire_map_path"]), response.json()["thumbnail_url"], buffer.getvalue()

    for i in range(10):
        a, thumb_a, original = upload(10 + i)
        thumbnail_path_a = Path(registry.resolve(thumb_a.split("/")[-1])[0])
        with tempfile.TemporaryDirectory() as exporting:
            lease = pin_session_wire_map(options, store, sid, directory=Path(exporting))
            pinned = Path(lease["cloisonne_wire_map_path"])
            cleaned = client.post("/api/convert/cleanup-session-files", json={"session_id": sid, "keep_file_ids": []})
            assert cleaned.status_code == 200
            assert client.get(thumb_a).status_code == 200 and a.read_bytes() == original
            b, thumb_b, _ = upload(40 + i)
            assert not a.exists() and not thumbnail_path_a.exists() and client.get(thumb_a).status_code == 404
            thumbnail_path_b = Path(registry.resolve(thumb_b.split("/")[-1])[0])
            assert store.get_temp_file_paths(sid) == [str(b)]
            assert client.delete(f"/api/convert/cloisonne-wire-map/{sid}").status_code == 204
            assert not b.exists() and not thumbnail_path_b.exists() and client.get(thumb_b).status_code == 404
            assert store.get_temp_file_paths(sid) == [] and not registry.get_session_entries(sid)
            assert pinned.read_bytes() == original
        assert not pinned.exists()
    with tempfile.TemporaryDirectory() as exporting:
        a, thumb_a, data = upload(8)
        lease = pin_session_wire_map(options, store, sid, directory=Path(exporting))
        assert client.post("/api/session/close", json={"session_id": sid}).status_code == 200
        assert not a.exists() and client.get(thumb_a).status_code == 404
        assert Path(lease["cloisonne_wire_map_path"]).read_bytes() == data
    sid = store.create()
    store.put(sid, "preview_cache", {"target_w": 64, "target_h": 64})
    with tempfile.TemporaryDirectory() as exporting:
        a, thumb_a, data = upload(25)
        lease = pin_session_wire_map(options, store, sid, directory=Path(exporting))
        monkeypatch.setattr(store, "_lease_seconds", -1)
        store.touch(sid)
        assert sid in _run_cleanup_pass(store, registry)[0]
        assert not a.exists() and client.get(thumb_a).status_code == 404
        assert Path(lease["cloisonne_wire_map_path"]).read_bytes() == data
    client.close()


def _convert_after_session_change(image, lut, params, gate):
    """Pause the real child immediately before it opens any conversion input."""
    import time
    from api.workers.converter_workers import worker_generate_model

    gate.with_suffix(".held").touch()
    deadline = time.monotonic() + 60
    while not gate.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("The test did not release its export worker")
        time.sleep(.02)
    return worker_generate_model(image, lut, params)


@pytest.mark.parametrize("backend", ["memory", _POSTGRES])
def test_queued_export_download_survives_session_retirement(backend, request, tmp_path, monkeypatch):
    import asyncio
    import io
    import time
    from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
    from types import SimpleNamespace
    from xml.etree import ElementTree as ET
    from zipfile import ZipFile
    from fastapi.testclient import TestClient
    from PIL import Image, ImageDraw
    from api.app import create_app, _run_cleanup_pass
    from api.dependencies import get_file_registry, get_session_store, get_worker_pool
    from api.file_registry import FileRegistry
    from api.session_store import SessionStore

    if backend == "postgres":
        from api.file_registry_postgres import PostgresFileRegistryBackend
        from api.session_store_postgres import PostgresSessionBackend
        engine = request.getfixturevalue("postgres_engine")
        store, registry = PostgresSessionBackend(engine=engine), PostgresFileRegistryBackend(engine=engine)
    else:
        store, registry = SessionStore(), FileRegistry()
    app = create_app()
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    client = TestClient(app)
    lut = ROOT / "tests/fixtures/lut_regression/bambulab_pla_basic_rybw.npy"

    def upload(sid, x):
        guide = Image.new("L", (32, 32), 255)
        ImageDraw.Draw(guide).line((x, 0, x, 31), fill=0, width=2)
        data = io.BytesIO()
        guide.save(data, format="PNG")
        response = client.post("/api/convert/upload-cloisonne-wire-map", data={"session_id": sid},
                               files={"wire_map": ("guide.png", data.getvalue(), "image/png")})
        assert response.status_code == 200, response.text
        return response.json()["thumbnail_url"]

    def downloaded_wire(response):
        assert response.status_code == 200, response.text
        download = client.get(response.json()["download_url"])
        assert download.status_code == 200
        with ZipFile(io.BytesIO(download.content)) as z:
            config = ET.fromstring(z.read("Metadata/model_settings.config"))
            wire = next(p.get("id") for p in config.findall(".//part")
                        if p.find("metadata[@key='name']").get("value") == "Wire")
            for name in z.namelist():
                if name.endswith(".model"):
                    mesh = ET.fromstring(z.read(name)).find(f".//{{*}}object[@id='{wire}']/{{*}}mesh")
                    if mesh is not None:
                        return [v.attrib for v in mesh.findall("{*}vertices/{*}vertex")], [
                            f.attrib for f in mesh.findall("{*}triangles/{*}triangle")]
        pytest.fail("Missing Wire mesh")

    baseline = None
    with ProcessPoolExecutor(1) as workers, ThreadPoolExecutor(1) as http:
        for action in ("control", "replace", "clear", "close", "expire"):
            sid = store.create()
            source = tmp_path / f"{sid}.png"
            Image.new("RGB", (32, 32), "blue").save(source)
            store.put(sid, "preview_cache", {"target_w": 32, "target_h": 32, "target_width_mm": 32.})
            store.put(sid, "image_path", str(source))
            store.register_temp_file(sid, str(source))
            store.put(sid, "lut_path", str(lut))
            thumb = upload(sid, 9)
            source_guide = Path(store.get(sid)["cloisonne_wire_map_path"])
            gate = tmp_path / action
            pinned = []

            async def submit(_fn, image, table, params):
                pinned.extend([Path(image), Path(params["cloisonne_wire_map_path"])])
                result = await asyncio.get_running_loop().run_in_executor(
                    workers, _convert_after_session_change, image, table, params, gate)
                return result, {}

            app.dependency_overrides[get_worker_pool] = lambda: SimpleNamespace(submit_timed=submit)
            pending = http.submit(client.post, "/api/convert/generate", json={"session_id": sid, "params": {
                "lut_name": "test_lut", "target_width_mm": 32, "printer_id": "bambu-x1c",
                "enable_cloisonne": True, "cloisonne_wire_source": "custom", "cloisonne_fill_mode": "empty",
            }})
            try:
                deadline = time.monotonic() + 60
                while not gate.with_suffix(".held").exists():
                    if pending.done():
                        pytest.fail(str(pending.result().text))
                    assert time.monotonic() < deadline
                    time.sleep(.02)
                if action == "replace":
                    upload(sid, 23)
                elif action == "clear":
                    assert client.delete(f"/api/convert/cloisonne-wire-map/{sid}").status_code == 204
                elif action == "close":
                    assert client.post("/api/session/close", json={"session_id": sid}).status_code == 200
                elif action == "expire":
                    with monkeypatch.context() as patch:
                        patch.setattr(store, "_lease_seconds", -1)
                        store.touch(sid)
                        assert sid in _run_cleanup_pass(store, registry)[0]
                if action != "control":
                    assert not source_guide.exists() and client.get(thumb).status_code == 404
                if action in {"close", "expire"}:
                    assert not source.exists()
                assert all(p.is_file() for p in pinned)
            finally:
                gate.touch()
            result = pending.result(timeout=60)
            actual = downloaded_wire(result)
            assert all(actual)
            if baseline is None:
                baseline = actual
            assert actual == baseline
            assert not pinned[-1].parent.exists()
            assert not any(p.exists() for p in pinned)
            client.post("/api/session/close", json={"session_id": sid})
            for key in ("download_url", "preview_3d_url"):
                if url := result.json().get(key):
                    registry.cleanup_file(url.rsplit("/", 1)[1])
    client.close()


@pytest.mark.integration
def test_postgres_file_registry_in_place_overwrite_and_unreadable_blocked(
    postgres_engine: object,
    tmp_path: Path,
) -> None:
    """PostgresFileRegistryBackend must reject same-inode in-place overwrites with
    FileIdentityMismatchError and chmod 000 with SourceFileUnreadableError."""
    from api.file_registry import FileIdentityMismatchError, SourceFileUnreadableError
    from api.file_registry_postgres import PostgresFileRegistryBackend

    registry = PostgresFileRegistryBackend(engine=postgres_engine)
    target = tmp_path / "pg_inplace.3mf"
    payload_a = b"PK\x03\x04_PAYLOAD_AAAA_1111"
    payload_b = b"PK\x03\x04_PAYLOAD_BBBB_2222"
    assert len(payload_a) == len(payload_b)
    target.write_bytes(payload_a)

    fid = registry.register_path(session_id="pg-n1-n2", path=str(target), filename="pg_inplace.3mf")
    entry = registry.get_entry(fid)
    assert entry is not None and entry.get("content_sha256") is not None

    with open(target, "r+b") as fh:
        fh.seek(0)
        fh.write(payload_b)
        fh.flush()

    with pytest.raises(FileIdentityMismatchError):
        with registry.read_lease(str(target), file_id=fid):
            pass

    if os.name != "nt" and (not hasattr(os, "geteuid") or os.geteuid() != 0):
        target2 = tmp_path / "pg_unreadable.3mf"
        target2.write_bytes(payload_a)
        fid2 = registry.register_path(session_id="pg-n2", path=str(target2), filename="pg_unreadable.3mf")
        os.chmod(target2, 0o000)
        try:
            with pytest.raises(SourceFileUnreadableError):
                with registry.read_lease(str(target2), file_id=fid2):
                    pass
        finally:
            os.chmod(target2, 0o600)
