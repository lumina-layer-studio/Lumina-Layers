"""Real lock ownership and deterministic network/commit interleavings."""
from concurrent.futures import ThreadPoolExecutor
import json
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from core.single_stage import material_sync, material_registry_client as registry
from tests.test_material_sync_api_unit import _write_v2_material_package


class PausedStream(httpx.SyncByteStream):
    def __init__(self, data, started, release):
        self.data, self.started, self.release = data, started, release

    def __iter__(self):
        yield self.data[:1]
        self.started.set()
        assert self.release.wait(5), "test download was not released"
        yield self.data[1:]


def _package(tmp_path, name):
    path = tmp_path / f"{name}.zip"
    content_hash = _write_v2_material_package(path, material_id=name,
        revision_id="rev1", local_directory=f"Brand/{name}")
    data = path.read_bytes()
    return data, hashlib.sha256(data).hexdigest(), content_hash


@pytest.fixture
def download_clock(monkeypatch):
    """Advance transport deadlines without timing the runner's filesystem.

    The real-socket test below separately exercises the actual timer thread and
    blocked-read interruption. This clock controls both time and timer firing.
    """
    class Clock:
        now = 0.0

        def __init__(self):
            self.timers = []

        def monotonic(self):
            return self.now

        def advance(self, seconds):
            self.now += seconds
            for timer in tuple(self.timers):
                if timer.deadline <= self.now:
                    timer.cancel()
                    timer.callback()

    clock = Clock()

    class Timer:
        def __init__(self, seconds, callback):
            self.deadline = clock.now + seconds
            self.callback = callback

        def start(self):
            clock.timers.append(self)

        def cancel(self):
            if self in clock.timers:
                clock.timers.remove(self)

        def join(self):
            assert self not in clock.timers

    monkeypatch.setattr(registry, "time", clock)
    monkeypatch.setattr(registry, "threading", SimpleNamespace(Timer=Timer, Event=threading.Event))
    yield clock
    assert not clock.timers


def test_slow_download_does_not_hold_the_library_commit_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_URL", "")
    monkeypatch.setenv("LUMINA_MATERIAL_SYNC_LOCK_TIMEOUT_S", "0.05")
    packages = {name: _package(tmp_path, name) for name in ("slow", "fast")}
    started, release = threading.Event(), threading.Event()
    def handler(request):
        name = request.url.path.rsplit("/", 1)[-1]
        data = packages[name][0]
        return httpx.Response(200, stream=PausedStream(data, started, release)) if name == "slow" else httpx.Response(200, content=data)
    def install(name):
        return registry.install_material_registry_package(
            registry_url="https://registry.test/v1", package_url=f"/v1/{name}",
            package_sha256=packages[name][1], material_id=name, revision_id="rev1",
            materials_dir=str(tmp_path / "materials"), transport=httpx.MockTransport(handler),
        )
    with ThreadPoolExecutor(2) as pool:
        slow = pool.submit(install, "slow")
        try:
            assert started.wait(2)
            assert pool.submit(install, "fast").result(timeout=2)["installed_count"] == 1
            assert not slow.done()
        finally:
            release.set()
        assert slow.result(timeout=2)["installed_count"] == 1


def test_archive_copy_stays_in_staging_and_does_not_block_other_installs(tmp_path, monkeypatch):
    from core.single_stage import material_package
    root = tmp_path / "materials"
    packages = {name: _package(tmp_path, name) for name in ("slow-copy", "fast-copy")}
    copying, release = threading.Event(), threading.Event()
    original_copy = material_package._copy_material_bundle_package_files
    def copy_package(**kwargs):
        original_copy(**kwargs)
        if kwargs["package"]["material_id"] == "slow-copy":
            copying.set()
            assert release.wait(5)
    monkeypatch.setattr(material_package, "_copy_material_bundle_package_files", copy_package)
    def install(name):
        return registry.install_material_registry_package(
            registry_url="https://registry.test/v1", package_url="/v1/package",
            package_sha256=packages[name][1], material_id=name, revision_id="rev1",
            materials_dir=str(root), transport=httpx.MockTransport(lambda _: httpx.Response(200, content=packages[name][0])),
        )
    with ThreadPoolExecutor(2) as pool:
        slow = pool.submit(install, "slow-copy")
        try:
            assert copying.wait(2)
            assert not (root / "Brand/slow-copy").exists(), "uncommitted directory became visible"
            assert pool.submit(install, "fast-copy").result(timeout=2)["installed_count"] == 1
        finally:
            release.set()
        assert slow.result(timeout=2)["installed_count"] == 1
    assert (root / "Brand/slow-copy/material.json").is_file()
    assert not list((root / "_sync/staging").iterdir())


def test_archive_names_cannot_overlap_publication_staging(tmp_path, monkeypatch):
    import io
    import zipfile
    from core.single_stage import material_library
    data, _, _ = _package(tmp_path, "namespaced")
    legacy = tmp_path / "legacy.zip"
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(legacy, "w") as archive:
        for name in source.namelist():
            if name.endswith(("/material.json", "/stage_A_parameters.json")):
                archive.writestr(f"_publish/{Path(name).name}", source.read(name))
        archive.writestr("documentation/info.txt", "synthetic legacy bundle")
    original_copy = material_library.shutil.copytree
    def bounded_copy(source, destination, *args, **kwargs):
        assert not Path(destination).is_relative_to(Path(source)), "recursive copy into the archive itself"
        return original_copy(source, destination, *args, **kwargs)
    monkeypatch.setattr(material_library.shutil, "copytree", bounded_copy)
    root = tmp_path / "materials"
    result = material_library.import_saved_stage_a_material_archives(
        archive_path=str(legacy), materials_dir=str(root),
    )
    assert len(result.imported_materials) == 1
    assert (root / "_publish/material.json").is_file()


def test_identical_inflight_install_downloads_once(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_URL", "")
    data, digest, _ = _package(tmp_path, "same")
    started, release = threading.Event(), threading.Event()
    requests = []
    def handler(request):
        requests.append(request.url.path)
        return httpx.Response(200, stream=PausedStream(data, started, release))
    def install():
        return registry.install_material_registry_package(
            registry_url="https://registry.test/v1", package_url="/v1/same",
            package_sha256=digest, material_id="same", revision_id="rev1",
            materials_dir=str(tmp_path / "materials"), transport=httpx.MockTransport(handler),
        )
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(install)
        assert started.wait(2)
        second = pool.submit(install)
        try:
            time.sleep(.05)  # Give the duplicate request time to join the in-flight result.
        finally:
            release.set()
        assert first.result(timeout=2) == second.result(timeout=2)
    assert len(requests) == 1


def test_refresh_download_does_not_block_or_overwrite_newer_manual_install(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_URL", "")
    monkeypatch.setenv("LUMINA_MATERIAL_SYNC_LOCK_TIMEOUT_S", "0.05")
    root = tmp_path / "materials"
    old, old_digest, content_hash = _package(tmp_path, "same")
    new_path = tmp_path / "new.zip"
    _write_v2_material_package(new_path, material_id="same", revision_id="rev2", local_directory="Brand/new")
    new = new_path.read_bytes()
    started, release = threading.Event(), threading.Event()
    def handler(request):
        if "catalog" in request.url.path:
            return httpx.Response(200, json={"schema_version": "1.0", "materials": [{
                "material_id": "same", "revision_id": "rev1", "content_hash": content_hash,
                "package_url": "/v1/old", "package_sha256": old_digest, "channel": "official",
            }]})
        if request.url.path.endswith("old"):
            return httpx.Response(200, stream=PausedStream(old, started, release))
        return httpx.Response(200, content=new)
    transport = httpx.MockTransport(handler)
    with ThreadPoolExecutor(2) as pool:
        refresh = pool.submit(registry.refresh_material_sync_from_registry,
            registry_url="https://registry.test/v1", materials_dir=str(root), transport=transport)
        try:
            assert started.wait(2)
            install = pool.submit(registry.install_material_registry_package,
                registry_url="https://registry.test/v1", package_url="/v1/new",
                package_sha256=hashlib.sha256(new).hexdigest(), material_id="same", revision_id="rev2",
                materials_dir=str(root), transport=transport)
            assert install.result(timeout=2)["installed_count"] == 1
        finally:
            release.set()
        result = refresh.result(timeout=2)
    assert result["installed_count"] == 0
    assert result["skipped_count"] == 1
    assert material_sync._load_material_sync_index(root)["installed"]["same"]["revision_id"] == "rev2"


@pytest.mark.parametrize("pause_phase", ["catalog", "package"])
@pytest.mark.parametrize("same_directory", [True, False], ids=["same-directory", "new-directory"])
def test_refresh_preserves_local_metadata_edits_during_network_wait(
    tmp_path, monkeypatch, pause_phase, same_directory,
):
    from core.single_stage import material_library

    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_URL", "")
    root = tmp_path / "materials"
    packages = {}
    for revision, directory in (
        ("rev1", "Brand/edited"),
        ("rev2", "Brand/edited" if same_directory else "Brand/replacement"),
    ):
        path = tmp_path / f"{revision}.zip"
        content_hash = _write_v2_material_package(
            path, material_id="edited", revision_id=revision, local_directory=directory,
        )
        data = path.read_bytes()
        packages[revision] = (data, hashlib.sha256(data).hexdigest(), content_hash)

    started, release = threading.Event(), threading.Event()
    replacement_requests = []

    def handler(request):
        if "catalog" in request.url.path:
            if pause_phase == "catalog":
                started.set()
                assert release.wait(5), "test catalog response was not released"
            return httpx.Response(200, json={"schema_version": "1.0", "materials": [{
                "material_id": "edited", "revision_id": "rev2", "content_hash": packages["rev2"][2],
                "package_url": "/v1/rev2", "package_sha256": packages["rev2"][1], "channel": "official",
            }]})
        revision = request.url.path.rsplit("/", 1)[-1]
        data = packages[revision][0]
        if revision == "rev2":
            replacement_requests.append(request.url.path)
            if pause_phase == "package":
                return httpx.Response(200, stream=PausedStream(data, started, release))
        return httpx.Response(200, content=data)

    transport = httpx.MockTransport(handler)
    registry.install_material_registry_package(
        registry_url="https://registry.test/v1", package_url="/v1/rev1",
        package_sha256=packages["rev1"][1], material_id="edited", revision_id="rev1",
        materials_dir=str(root), transport=transport,
    )
    initial_entry = material_sync._load_material_sync_index(root)["installed"]["edited"]
    material_dir = root / initial_entry["local_directory"]
    archive_path = material_dir / "material.json"
    stage_a_path = material_dir / "stage_A_parameters.json"
    original_bytes = (archive_path.read_bytes(), stage_a_path.read_bytes())

    with ThreadPoolExecutor(1) as pool:
        refresh = pool.submit(
            registry.refresh_material_sync_from_registry,
            registry_url="https://registry.test/v1", materials_dir=str(root), transport=transport,
        )
        try:
            assert started.wait(5), "refresh did not reach the selected network wait"
            # Exercise the actual product editor while the HTTP response is
            # paused; it changes both files without updating the installed index.
            with material_sync._MaterialSyncRefreshFileLock(root, timeout_s=1):
                material_library.update_saved_stage_a_material_archive_metadata(
                    directory_name=initial_entry["local_directory"], material_name="Locally edited PLA",
                    brand="Local brand", estimated_rgb=[12, 34, 56], materials_dir=str(root),
                )
            edited_bytes = (archive_path.read_bytes(), stage_a_path.read_bytes())
            assert all(before != after for before, after in zip(original_bytes, edited_bytes))
            assert material_sync._load_material_sync_index(root)["installed"]["edited"] == initial_entry
        finally:
            release.set()
        result = refresh.result(timeout=5)

    assert result["installed_count"] == 0
    assert result["skipped_count"] == 1
    assert result["failed_count"] == 0
    assert material_sync._load_material_sync_index(root)["installed"]["edited"] == initial_entry
    assert (archive_path.read_bytes(), stage_a_path.read_bytes()) == edited_bytes
    assert list(root.rglob("material.json")) == [archive_path]
    assert len(replacement_requests) == (1 if pause_phase == "package" else 0)


def test_trickling_download_hits_attempt_deadline_then_restarts_on_backup(tmp_path, monkeypatch, download_clock):
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_URL", "")
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_FALLBACK_URL", "https://backup.test/v1")
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_DOWNLOAD_ATTEMPT_S", "3")
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_DOWNLOAD_TOTAL_S", "10")
    data, digest, _ = _package(tmp_path, "deadline")
    calls = []
    class Trickle(httpx.SyncByteStream):
        def __iter__(self):
            for start in range(0, len(data), 100):
                download_clock.advance(2)
                yield data[start:start + 100]
    def handler(request):
        calls.append((request.url.host, request.headers.get("authorization")))
        return httpx.Response(200, stream=Trickle()) if request.url.host == "registry.test" else httpx.Response(200, content=data)
    result = registry.install_material_registry_package(
        registry_url="https://registry.test/v1", package_url="/v1/packages/one.zip",
        package_sha256=digest, material_id="deadline", revision_id="rev1",
        materials_dir=str(tmp_path / "materials"), transport=httpx.MockTransport(handler),
    )
    assert calls == [("registry.test", None), ("backup.test", None)]
    assert result["installed_count"] == 1
    assert download_clock.monotonic() == 4


def test_authenticated_timeout_never_sends_credentials_to_backup(tmp_path, monkeypatch):
    from core.errors import MaterialRegistryTimeoutError
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_FALLBACK_URL", "https://backup.test/v1")
    calls = []
    def handler(request):
        calls.append((request.url.host, request.headers.get("authorization")))
        raise httpx.ReadTimeout("synthetic timeout")
    with pytest.raises(MaterialRegistryTimeoutError):
        registry.install_material_registry_package(
            registry_url="https://registry.test/v1", package_url="/v1/packages/one.zip",
            token="synthetic-test-token", package_sha256="a" * 64,
            material_id="private", revision_id="rev1", materials_dir=str(tmp_path / "materials"),
            transport=httpx.MockTransport(handler),
        )
    assert calls == [("registry.test", "Bearer synthetic-test-token")] * 3


def test_total_deadline_bounds_both_sources_and_cleans_partial_files(tmp_path, monkeypatch, download_clock):
    from core.errors import MaterialRegistryTimeoutError
    from core.single_stage import material_files
    monkeypatch.setattr(material_files, "TEMP_DIR", str(tmp_path))
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_FALLBACK_URL", "https://backup.test/v1")
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_DOWNLOAD_ATTEMPT_S", "3")
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_DOWNLOAD_TOTAL_S", "5")
    calls = []
    class Trickle(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(20):
                download_clock.advance(1)
                yield b"x"
    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(200, stream=Trickle())
    with pytest.raises(MaterialRegistryTimeoutError):
        registry.install_material_registry_package(
            registry_url="https://registry.test/v1", package_url="/v1/packages/one.zip",
            package_sha256="a" * 64, material_id="deadline", revision_id="rev1",
            materials_dir=str(tmp_path / "materials"), transport=httpx.MockTransport(handler),
        )
    # The fallback has only two seconds left, not a fresh three-second budget.
    assert download_clock.monotonic() == 5
    assert calls == ["registry.test", "backup.test"]
    assert not list(tmp_path.glob("material_registry_package_*.zip"))


def test_hash_failure_is_not_a_network_failure_and_retry_can_succeed(tmp_path, monkeypatch):
    from core.errors import MaterialRegistryPackageError
    monkeypatch.setenv("LUMINA_MATERIAL_REGISTRY_FALLBACK_URL", "https://backup.test/v1")
    data, digest, _ = _package(tmp_path, "hash-check")
    calls = []
    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(200, content=b"corrupt" if len(calls) == 1 else data)
    def install():
        return registry.install_material_registry_package(
            registry_url="https://registry.test/v1", package_url="/v1/packages/one.zip",
            package_sha256=digest, material_id="hash-check", revision_id="rev1",
            materials_dir=str(tmp_path / "materials"), transport=httpx.MockTransport(handler),
        )
    with pytest.raises(MaterialRegistryPackageError, match="sha256"):
        install()
    assert calls == ["registry.test"]  # Integrity errors never fall back as network errors.
    assert install()["installed_count"] == 1
    assert calls == ["registry.test", "registry.test"]


@pytest.mark.asyncio
async def test_real_library_lock_contention_reaches_api_as_409(tmp_path, monkeypatch):
    from api.routers import material_sync as route
    from api.schemas.single_stage import MaterialRegistryInstallRequest
    from fastapi import HTTPException
    monkeypatch.setenv("LUMINA_MATERIAL_SYNC_LOCK_TIMEOUT_S", ".03")
    data, digest, _ = _package(tmp_path, "busy")
    root = tmp_path / "materials"
    monkeypatch.setattr(route, "_find_catalog_install_entry", lambda _: {"package_url": "/v1/package", "package_sha256": digest})
    def install(**kwargs):
        return registry.install_material_registry_package(
            registry_url="https://registry.test/v1", package_url="/v1/package",
            package_sha256=digest, material_id="busy", revision_id="rev1",
            materials_dir=str(root), transport=httpx.MockTransport(lambda _: httpx.Response(200, content=data)),
        )
    monkeypatch.setattr(route, "install_material_registry_package", install)
    with material_sync._MaterialSyncRefreshFileLock(root):
        with pytest.raises(HTTPException) as failure:
            await route.material_sync_install_from_registry(MaterialRegistryInstallRequest(
                material_id="busy", revision_id="rev1", package_url="/v1/package", package_sha256=digest,
            ))
    assert failure.value.status_code == 409
    assert failure.value.detail["code"] == "material_sync_busy"


def test_real_socket_deadline_interrupts_a_stalled_body():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    data = b"validated-package-bytes"
    release = threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data[:1])
            self.wfile.flush()
            release.wait(5)
    server = ThreadingHTTPServer(("localhost", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(trust_env=False, timeout=5) as client:
            with client.stream("GET", f"http://localhost:{server.server_port}/package") as response:
                chunks = response.iter_bytes()
                # Establish the connection and observe body progress before
                # arming the deadline. DNS/connection setup is not this test's
                # subject; the remaining body is now held by the server.
                assert next(chunks) == data[:1]
                def read_stalled_body():
                    with registry._material_download_deadline(response, time.monotonic() + .1):
                        return b"".join(chunks)
                with ThreadPoolExecutor(1) as pool:
                    future = pool.submit(read_stalled_body)
                    try:
                        with pytest.raises(httpx.ReadTimeout):
                            future.result(timeout=2)
                    finally:
                        release.set()
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(2)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,status", [("MaterialSyncBusyError", 409), ("MaterialRegistryNetworkError", 502),
                                       ("MaterialRegistryTimeoutError", 504), ("MaterialRegistryPackageError", 422)])
async def test_registry_api_maps_domain_failure_precisely(monkeypatch, kind, status):
    from api.routers import material_sync as route
    from api.schemas.single_stage import MaterialRegistryInstallRequest
    from core import errors
    from fastapi import HTTPException
    monkeypatch.setattr(route, "_find_catalog_install_entry", lambda _: {"package_url": "/package", "package_sha256": "a" * 64})
    def fail(**kwargs):
        raise getattr(errors, kind)()
    monkeypatch.setattr(route, "install_material_registry_package", fail)
    with pytest.raises(HTTPException) as raised:
        await route.material_sync_install_from_registry(MaterialRegistryInstallRequest(
            material_id="material", revision_id="revision", package_url="/package", package_sha256="a" * 64,
        ))
    assert raised.value.status_code == status
    assert raised.value.detail["code"] == getattr(errors, kind)().error_type


def test_legacy_sentinel_does_not_hold_a_kernel_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMINA_MATERIAL_SYNC_LOCK_TIMEOUT_S", "0.05")
    path = tmp_path / "_sync" / "refresh.lock"
    path.parent.mkdir()
    path.write_text(json.dumps({"pid": 123, "created_at": "old"}))
    with material_sync._MaterialSyncRefreshFileLock(tmp_path):
        assert path.exists()


def test_killed_owner_releases_lock_immediately(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMINA_MATERIAL_SYNC_LOCK_TIMEOUT_S", "0.1")
    code = """
import sys, time
from pathlib import Path
from core.single_stage.material_sync import _MaterialSyncRefreshFileLock
with _MaterialSyncRefreshFileLock(Path(sys.argv[1])):
    print('locked', flush=True)
    time.sleep(60)
"""
    child = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "locked"
        child.kill()
        child.wait(timeout=10)
        with material_sync._MaterialSyncRefreshFileLock(tmp_path):
            pass
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=10)


def test_waiter_queues_and_times_out_as_busy(tmp_path, monkeypatch):
    from core.errors import MaterialSyncBusyError
    monkeypatch.setenv("LUMINA_MATERIAL_SYNC_LOCK_TIMEOUT_S", "0.05")
    with ThreadPoolExecutor(1) as pool:
        with material_sync._MaterialSyncRefreshFileLock(tmp_path):
            def acquire():
                with material_sync._MaterialSyncRefreshFileLock(tmp_path):
                    return True
            with pytest.raises(MaterialSyncBusyError):
                pool.submit(acquire).result(timeout=2)
        assert pool.submit(acquire).result(timeout=2)


def _probe_material_lock_in_process(root: Path) -> str:
    code = """
import sys
from pathlib import Path
from core.errors import MaterialSyncBusyError
from core.single_stage.material_sync import _MaterialSyncRefreshFileLock
try:
    with _MaterialSyncRefreshFileLock(Path(sys.argv[1]), timeout_s=0):
        print('acquired')
except MaterialSyncBusyError:
    print('busy')
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(root)], capture_output=True, text=True,
        check=True, timeout=15,
    )
    return result.stdout.strip()


def _probe_material_lock_in_thread(root: Path) -> str:
    from core.errors import MaterialSyncBusyError
    try:
        with material_sync._MaterialSyncRefreshFileLock(root, timeout_s=0):
            return "acquired"
    except MaterialSyncBusyError:
        return "busy"


def test_nested_material_lock_retains_thread_and_process_ownership(tmp_path):
    outer = material_sync._MaterialSyncRefreshFileLock(tmp_path, timeout_s=0)
    inner = material_sync._MaterialSyncRefreshFileLock(tmp_path / "alias" / "..", timeout_s=0)
    leaf = material_sync._MaterialSyncRefreshFileLock(tmp_path, timeout_s=0)
    with ThreadPoolExecutor(1) as pool:
        with outer:
            with inner:
                with pytest.raises(ValueError, match="nested transaction"):
                    with leaf:
                        assert pool.submit(_probe_material_lock_in_thread, tmp_path).result(timeout=5) == "busy"
                        assert _probe_material_lock_in_process(tmp_path) == "busy"
                        raise ValueError("nested transaction")
            # Repeated cleanup of an exited inner context must not close the
            # outer owner's descriptor or decrement its remaining depth.
            leaf.__exit__(None, None, None)
            inner.__exit__(None, None, None)
            assert pool.submit(_probe_material_lock_in_thread, tmp_path).result(timeout=5) == "busy"
            assert _probe_material_lock_in_process(tmp_path) == "busy"
        assert pool.submit(_probe_material_lock_in_thread, tmp_path).result(timeout=5) == "acquired"
        assert _probe_material_lock_in_process(tmp_path) == "acquired"


def test_material_lock_same_instance_reentry_and_repeated_exit(tmp_path):
    lock = material_sync._MaterialSyncRefreshFileLock(tmp_path, timeout_s=0)
    lock.__exit__(None, None, None)
    with ThreadPoolExecutor(1) as pool:
        with lock:
            with lock:
                assert pool.submit(_probe_material_lock_in_thread, tmp_path).result(timeout=5) == "busy"
            assert pool.submit(_probe_material_lock_in_thread, tmp_path).result(timeout=5) == "busy"
        lock.__exit__(None, None, None)
        lock.__exit__(None, None, None)
        with lock:
            assert pool.submit(_probe_material_lock_in_thread, tmp_path).result(timeout=5) == "busy"
        assert pool.submit(_probe_material_lock_in_thread, tmp_path).result(timeout=5) == "acquired"


def test_material_lock_other_thread_cannot_enter_or_release_owned_instance(tmp_path):
    from core.errors import MaterialSyncBusyError
    lock = material_sync._MaterialSyncRefreshFileLock(tmp_path, timeout_s=0)
    with ThreadPoolExecutor(1) as pool:
        with lock:
            with pytest.raises(MaterialSyncBusyError):
                pool.submit(lock.__enter__).result(timeout=5)
            with pytest.raises(RuntimeError, match="owning thread"):
                pool.submit(lock.__exit__, None, None, None).result(timeout=5)
            with material_sync._MaterialSyncRefreshFileLock(tmp_path, timeout_s=0):
                assert pool.submit(_probe_material_lock_in_thread, tmp_path).result(timeout=5) == "busy"
        assert pool.submit(_probe_material_lock_in_thread, tmp_path).result(timeout=5) == "acquired"


@pytest.mark.parametrize("operation", ["open", "write"])
def test_material_lock_failed_acquisition_rolls_back_shared_ownership(tmp_path, monkeypatch, operation):
    lock = material_sync._MaterialSyncRefreshFileLock(tmp_path, timeout_s=0)

    def fail(*args, **kwargs):
        raise OSError("injected lock initialization failure")

    with monkeypatch.context() as patch:
        patch.setattr(material_sync.os, operation, fail)
        with pytest.raises(OSError, match="injected lock initialization failure"):
            lock.__enter__()
    lock.__exit__(None, None, None)
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(_probe_material_lock_in_thread, tmp_path).result(timeout=5) == "acquired"
    assert _probe_material_lock_in_process(tmp_path) == "acquired"
    with lock, material_sync._MaterialSyncRefreshFileLock(tmp_path, timeout_s=0):
        pass


@pytest.mark.parametrize("nested", [False, True], ids=["single-bundle", "collection"])
@pytest.mark.parametrize("operation", ["bulk", "selected-revision"])
def test_material_seed_import_reenters_library_transaction(tmp_path, monkeypatch, nested, operation):
    import io
    import zipfile
    from api import material_seed
    from tests.test_material_seed_unit import _write_seed_archive

    seed = tmp_path / "seed.zip"
    _write_seed_archive(seed)
    identities = {"mat_seed"}
    selected_id = "mat_seed"
    if nested:
        collection = tmp_path / "collection.zip"
        packages = []
        with zipfile.ZipFile(collection, "w") as outer:
            for name in ("one", "two"):
                buffer = io.BytesIO()
                with zipfile.ZipFile(seed) as source, zipfile.ZipFile(buffer, "w") as target:
                    manifest = json.loads(source.read("lumina_material_bundle.json"))
                    package = manifest["packages"][0]
                    package["material_id"] = f"mat_{name}"
                    for path in source.namelist():
                        target.writestr(path, json.dumps(manifest) if path == "lumina_material_bundle.json" else source.read(path))
                payload = buffer.getvalue()
                path = f"packages/{name}.zip"
                outer.writestr(path, payload)
                packages.append({**package, "path": path, "package_bytes": len(payload),
                                 "package_sha256": hashlib.sha256(payload).hexdigest()})
            outer.writestr("lumina_material_seed.json", json.dumps({
                "kind": "lumina_material_seed", "schema_version": "1.0",
                "dataset_version": "nested.1", "packages": packages,
            }))
        seed = collection
        identities, selected_id = {"mat_one", "mat_two"}, "mat_two"
    monkeypatch.setenv("LUMINA_MATERIALS_SEED_PATH", str(seed))
    monkeypatch.delenv("LUMINA_MATERIALS_SEED_SHA256", raising=False)
    monkeypatch.setenv("LUMINA_MATERIAL_SYNC_LOCK_TIMEOUT_S", "0")
    root = tmp_path / "materials"
    if operation == "bulk":
        # Public bootstrap holds seed_lock and calls the real _install_material_seed.
        result = material_seed.install_material_seed_if_needed(materials_dir=str(root))
        expected_ids = identities
    else:
        result = material_seed.install_material_seed_revision(selected_id, "rev_seed", materials_dir=str(root))
        expected_ids = {selected_id}
    assert result["installed_count"] == len(expected_ids)
    installed = material_sync._load_material_sync_index(root)["installed"]
    assert set(installed) == expected_ids
    for entry in installed.values():
        assert entry["revision_id"] == "rev_seed"
        directory = root / entry["local_directory"]
        assert json.loads((directory / "material.json").read_text())["material_name"] == "Seed PLA"
        assert (directory / "stage_A_parameters.json").is_file()
    assert _probe_material_lock_in_thread(root) == "acquired"
