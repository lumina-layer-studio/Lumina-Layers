"""Measure normal process-cold backend readiness and separately trace imports."""
import argparse
import json
from http.client import HTTPConnection
import os
from pathlib import Path
import re
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]


def probe(root: Path, python: Path, *, trace: bool = False,
          isolated: bool = False) -> dict:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    instance = str(uuid.uuid4())
    env = dict(os.environ, LUMINA_API_HOST="127.0.0.1", LUMINA_API_PORT=str(port),
               LUMINA_DESKTOP_INSTANCE_ID=instance)
    if isolated:
        for key in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
            env.pop(key, None)
        env["PYTHONNOUSERSITE"] = "1"
        env["PATH"] = os.pathsep.join([str(python.parent), str(Path(os.environ["SystemRoot"]) / "System32")])
        for key in list(env):
            if key.startswith("LUMINA_") and key not in {"LUMINA_API_PORT", "LUMINA_API_HOST",
                                                        "LUMINA_DESKTOP_INSTANCE_ID"}:
                del env[key]
    args = [str(python)]
    if isolated:
        args.append("-B")  # Installed program files may be read-only.
    if trace:
        args += ["-X", "importtime"]
    with tempfile.TemporaryFile() as log, tempfile.TemporaryDirectory() as data:
        # Keep profiling data separate from the user's normal libraries and outputs.
        for key, folder in (("OUTPUT_DIR", "output"), ("MATERIALS_DIR", "materials"),
                            ("LOG_DIR", "logs"), ("WORKSHOP_DATA_DIR", "workshop"),
                            ("FEEDBACK_DUMP_DIR", "feedback")):
            env[f"LUMINA_{key}"] = str(Path(data) / folder)
        env["LUMINA_MATERIAL_SYNC_STARTUP_REFRESH"] = "false"
        env["LUMINA_MATERIAL_SYNC_REFRESH_INTERVAL_S"] = "0"
        start = time.perf_counter()
        proc = subprocess.Popen([*args, "api_server.py"], cwd=root, env=env,
                                stdout=log, stderr=log,
                                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        try:
            routes = ["/api/health"]
            if isolated:
                routes.append("/api/vectorize/defaults")
            for route in routes:
                while proc.poll() is None and time.perf_counter() - start < 90:
                    # Windows can spend the entire connect timeout on a closed
                    # port. Keep sampling precise without truncating the first GET.
                    conn = HTTPConnection("127.0.0.1", port, timeout=0.025)
                    try:
                        conn.connect()
                        if conn.sock.getsockname() == conn.sock.getpeername():
                            # A Windows ephemeral port can connect to itself.
                            continue
                        conn.sock.settimeout(5)
                        conn.request("GET", route)
                        response = conn.getresponse()
                        payload = json.load(response)
                        if response.status != 200:
                            raise RuntimeError(f"{route} returned {response.status}")
                        if route == "/api/health" and payload.get("desktop_instance_id") != instance:
                            raise RuntimeError("Health identity mismatch")
                        if isolated and route == "/api/vectorize/defaults" and not isinstance(payload.get("defaults"), dict):
                            raise RuntimeError("Missing vectorizer defaults")
                        break
                    except (ConnectionError, TimeoutError):
                        time.sleep(0.01)
                    finally:
                        conn.close()
                else:
                    log.seek(0)
                    raise RuntimeError(log.read()[-3500:].decode(errors="replace"))
                if route == "/api/health":
                    elapsed = time.perf_counter() - start
        finally:
            if proc.poll() is None:
                try:
                    proc.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
                    proc.wait(timeout=15)
                finally:
                    if proc.poll() is None:
                        import psutil
                        children = psutil.Process(proc.pid).children(recursive=True)
                        for child in reversed(children):
                            child.kill()
                        proc.kill()
                        proc.wait()
                        psutil.wait_procs(children, timeout=5)
        log.seek(0)
        stderr = log.read().decode(errors="replace")
        if isolated and "Application shutdown complete" not in stderr and '"event":"worker_pool_shutdown"' not in stderr:
            raise RuntimeError("Graceful ASGI shutdown was not observed: " + stderr[-2000:])
        imports = re.findall(r"^import time:\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\S+)\s*$", stderr, re.M)
        return {"ready_s": elapsed, "import_top20": sorted(
            ({"module": name, "self_us": int(own), "cumulative_us": int(total)}
             for own, total, name in imports), key=lambda row: -row["self_us"])[:20]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--root", type=Path, default=ROOT, help="Backend source snapshot")
    args = parser.parse_args()
    python = Path(sys.executable)
    runs = [probe(args.root, python)["ready_s"] for _ in range(3)]
    report = {"runs_s": runs, "median_s": statistics.median(runs),
              "import_top20": probe(args.root, python, trace=True)["import_top20"]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"{args.output}: {runs} median={report['median_s']:.3f}s")


if __name__ == "__main__":
    main()
