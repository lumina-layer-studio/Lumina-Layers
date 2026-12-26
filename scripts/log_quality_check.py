"""Lightweight structured log quality check for Lumina Studio.

Verifies four core logging invariants against a real API run:
- 0 unstructured JSONL lines
- 0 ANSI escape sequences
- 0 WARNING/ERROR records missing an actionable diagnostic field
- Log file handler configured exactly once (``log_file_configured == 1``)

Also hosts the shared server-smoke helpers used by
``scripts/verify_source_install.py``.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from contextlib import contextmanager, redirect_stdout
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.audit_logs import audit_files, event_from_line, parse_json_object

Mode = Literal["fast", "full"]

DEFAULT_WORKFLOW = ["startup", "lut_list", "lut_colors"]
WORKFLOW_STEPS = frozenset({"startup", "lut_list", "lut_colors", "preview", "generate"})
DEFAULT_PORT = 18000
DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_SERVER_START_TIMEOUT_SECONDS = 30.0

DEFAULT_LUT_STEM = "Aliz&PLA&4色RYBW&20260211"
DEFAULT_LUT_NAME = f"Custom - {DEFAULT_LUT_STEM}"
DEFAULT_COLOR_MODE = "4-Color (RYBW)"
DEFAULT_MODELING_MODE = "high-fidelity"
BW_LUT_STEM = "Bambulab&PLA&BW&白-黑"
EIGHT_COLOR_LUT_STEM = "Aliz&PLA&8色红-黄-蓝-品红-青-白-绿-黑&20260213"
FIVE_COLOR_EXT_LUT_STEM = "Aliz&PETG&5color&红-黄-蓝-白-黑-20260304"
FIXTURE_IMAGE = REPO_ROOT / "tests" / "fixtures" / "frozen_assets" / "images" / "logo.png"

_ANSI_PATTERN = re.compile(r"(?:\x1b|\\u001b)\[")
_WARNING_ERROR_ACTIONABLE_FIELDS = frozenset(
    {
        "dependency",
        "error_code",
        "error_message",
        "error_type",
        "exception",
        "fallback_action",
        "path",
        "status_code",
    }
)


class QualityCheckError(RuntimeError):
    """Raised when the log quality check cannot run to completion."""


@dataclass(frozen=True)
class CheckResult:
    """Single threshold evaluation result."""

    name: str
    passed: bool
    actual: int | float
    operator: str
    threshold: int | float

    @classmethod
    def evaluate(
        cls,
        *,
        name: str,
        actual: int | float,
        operator: str,
        threshold: int | float,
    ) -> CheckResult:
        if operator == "==":
            passed = actual == threshold
        elif operator == "<=":
            passed = actual <= threshold
        elif operator == ">=":
            passed = actual >= threshold
        else:
            raise ValueError(f"Unsupported operator: {operator}")
        return cls(name=name, passed=passed, actual=actual, operator=operator, threshold=threshold)


@dataclass(frozen=True)
class QualityReport:
    """Structured log quality report."""

    mode: Mode
    workflow: list[str]
    timestamp: str
    log_path: str
    total_lines: int
    structured_lines: int
    unstructured_lines: int
    info_lines: int
    warning_lines: int
    error_lines: int
    warning_error_missing_actionable_fields: int
    ansi_field_count: int
    log_file_configured_count: int
    checks: list[CheckResult]
    overall_passed: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Lumina Studio log quality checks.")
    parser.add_argument("--mode", choices=("fast", "full"), required=True)
    parser.add_argument(
        "--workflow",
        default=",".join(DEFAULT_WORKFLOW),
        help="Comma-separated workflow steps (startup,lut_list,lut_colors,preview,generate).",
    )
    parser.add_argument("--output", type=Path, help="Write JSON report to this path.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port used by full mode.")
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="HTTP request timeout for full mode.",
    )
    return parser.parse_args(argv)


@contextmanager
def isolated_workflow_resources():
    """Run checks with frozen fixtures, independent of the user's resource library."""
    from unittest.mock import patch
    from utils.lut_manager import LUTManager

    fixtures = REPO_ROOT / "tests/fixtures"
    sources = [
        fixtures / "frozen_assets/luts/4c" / f"{DEFAULT_LUT_STEM}.npy",
        fixtures / "frozen_assets/luts/2c" / f"{BW_LUT_STEM}.npy",
        fixtures / "frozen_assets/luts/8c" / f"{EIGHT_COLOR_LUT_STEM}.npy",
        fixtures / "lut_regression/Aliz/PETG/5色" / f"{FIVE_COLOR_EXT_LUT_STEM}.npy",
    ]
    with tempfile.TemporaryDirectory(prefix="lumina_log_resources_") as temporary:
        root = Path(temporary)
        custom = root / "Custom"
        custom.mkdir()
        for source in sources:
            if source.is_file():
                shutil.copyfile(source, custom / source.name)
        with patch.dict(
            os.environ,
            {
                "LUMINA_CUSTOM_LUT_DIR": str(custom),
                "LUMINA_CLOUD_LUT_DIR": str(root / "Cloud"),
                "LUMINA_MATERIALS_DIR": str(root / "materials"),
                "LUMINA_SETTINGS_PATH": str(root / "user_settings.json"),
                "LUMINA_MATERIALS_SEED_PATH": str(root / "no-material-seed.zip"),
                "LUMINA_LUTS_SEED_PATH": str(root / "no-lut-seed.zip"),
                "LUMINA_MATERIAL_SYNC_STARTUP_REFRESH": "0",
                "LUMINA_MATERIAL_SYNC_REFRESH_INTERVAL_S": "0",
            },
        ):
            LUTManager.invalidate_preset_cache()
            try:
                yield
            finally:
                LUTManager.invalidate_preset_cache()


def _prepare_log_environment(log_path: Path) -> None:
    os.environ["LUMINA_LOG_PATH"] = str(log_path)
    os.environ["LUMINA_LOG_LEVEL"] = "INFO"
    os.environ["LUMINA_LOG_FORMAT"] = "json"
    os.environ.pop("LUMINA_LOG_INIT_BY_PARENT", None)


def _preview_form_data(
    lut_name: str,
    *,
    color_mode: str = DEFAULT_COLOR_MODE,
    modeling_mode: str = DEFAULT_MODELING_MODE,
) -> dict[str, str]:
    return {
        "source_kind": "legacy_single",
        "lut_name": lut_name,
        "color_mode": color_mode,
        "modeling_mode": modeling_mode,
        "target_width_mm": "60.0",
        "auto_bg": "false",
        "bg_tol": "40",
        "quantize_colors": "48",
        "enable_cleanup": "true",
    }


def _generate_payload(
    session_id: str,
    lut_name: str,
    *,
    color_mode: str = DEFAULT_COLOR_MODE,
    modeling_mode: str = DEFAULT_MODELING_MODE,
    use_cached_matched_rgb: bool = False,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "params": {
            "source_kind": "legacy_single",
            "lut_name": lut_name,
            "color_mode": color_mode,
            "modeling_mode": modeling_mode,
            "target_width_mm": 60.0,
            "auto_bg": False,
            "bg_tol": 40,
            "quantize_colors": 48,
            "enable_cleanup": True,
            "use_cached_matched_rgb": use_cached_matched_rgb,
        },
    }


def _raise_for_status(status_code: int, text: str, label: str) -> None:
    if status_code >= 400:
        snippet = text[:800].replace("\n", "\\n")
        raise QualityCheckError(f"{label} request failed: HTTP {status_code}: {snippet}")


def _select_lut_name(payload: Mapping[str, Any], *, fallback: str) -> str:
    entries = payload.get("luts")
    if not isinstance(entries, list):
        return fallback
    for item in entries:
        if isinstance(item, Mapping):
            name = item.get("name")
            if isinstance(name, str) and DEFAULT_LUT_STEM in name:
                return name
    for item in entries:
        if isinstance(item, Mapping):
            name = item.get("name")
            if isinstance(name, str) and item.get("color_mode") == DEFAULT_COLOR_MODE:
                return name
    return fallback


def _post_preview(client: Any, lut_name: str) -> str:
    if not FIXTURE_IMAGE.is_file():
        raise QualityCheckError(f"Fixture image missing: {FIXTURE_IMAGE}")
    with FIXTURE_IMAGE.open("rb") as handle:
        response = client.post(
            "/api/convert/preview",
            files={"image": ("logo.png", handle, "image/png")},
            data=_preview_form_data(lut_name),
        )
    _raise_for_status(response.status_code, response.text, "preview")
    session_id = response.json().get("session_id")
    if not isinstance(session_id, str) or not session_id:
        raise QualityCheckError("Preview response did not include session_id")
    return session_id


def _wait_for_server(base_url: str, timeout: float, proc: subprocess.Popen[Any]) -> None:
    import httpx

    deadline = time.monotonic() + timeout
    last_error: str | None = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise QualityCheckError(
                f"Server process exited before becoming ready, code={proc.returncode}"
            )
        try:
            response = httpx.get(f"{base_url}/api/health", timeout=2.0)
            if response.status_code < 500:
                return
            last_error = f"HTTP {response.status_code}: {response.text[:300]}"
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectTimeout) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        time.sleep(0.5)
    raise QualityCheckError(
        f"Server at {base_url} did not start within {timeout}s"
        + (f" (last error: {last_error})" if last_error else "")
    )


def _terminate_server_process(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            proc.send_signal(signal.CTRL_BREAK_EVENT)
            proc.wait(timeout=10)
            return
        except (OSError, subprocess.TimeoutExpired):
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
    else:
        proc.terminate()
        try:
            proc.wait(timeout=10)
            return
        except subprocess.TimeoutExpired:
            proc.kill()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


def _is_nonempty_actionable_value(value: object) -> bool:
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return True


def _has_actionable_warning_error_field(payload: Mapping[str, Any]) -> bool:
    return any(
        _is_nonempty_actionable_value(payload.get(field))
        for field in _WARNING_ERROR_ACTIONABLE_FIELDS
    )


def _scan_log_metrics(log_path: Path) -> dict[str, int]:
    if not log_path.exists():
        raise QualityCheckError(f"Log file missing: {log_path}")

    info_lines = 0
    warning_lines = 0
    error_lines = 0
    ansi_field_count = 0
    log_file_configured_count = 0
    warning_error_missing_actionable_fields = 0

    with log_path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if _ANSI_PATTERN.search(line):
                ansi_field_count += 1
            event, _structured = event_from_line(line)
            payload = parse_json_object(line)
            if payload is None:
                continue
            level = str(payload.get("level", "")).upper()
            payload_event = payload.get("event")
            if isinstance(payload_event, str) and payload_event:
                event = payload_event
            if level == "INFO":
                info_lines += 1
            elif level == "WARNING":
                warning_lines += 1
                if not _has_actionable_warning_error_field(payload):
                    warning_error_missing_actionable_fields += 1
            elif level == "ERROR":
                error_lines += 1
                if not _has_actionable_warning_error_field(payload):
                    warning_error_missing_actionable_fields += 1
            if event == "log_file_configured":
                log_file_configured_count += 1

    return {
        "info_lines": info_lines,
        "warning_lines": warning_lines,
        "error_lines": error_lines,
        "warning_error_missing_actionable_fields": warning_error_missing_actionable_fields,
        "ansi_field_count": ansi_field_count,
        "log_file_configured_count": log_file_configured_count,
    }


def _execute_workflow(client: Any, workflow: Sequence[str]) -> None:
    lut_name = DEFAULT_LUT_NAME
    session_id: str | None = None
    for step in workflow:
        if step == "startup":
            resp = client.get("/api/health")
            _raise_for_status(resp.status_code, resp.text, "health")
        elif step == "lut_list":
            resp = client.get("/api/lut/list")
            _raise_for_status(resp.status_code, resp.text, "lut_list")
            lut_name = _select_lut_name(resp.json(), fallback=DEFAULT_LUT_NAME)
        elif step == "lut_colors":
            resp = client.get(f"/api/lut/{quote(lut_name, safe='')}/colors")
            _raise_for_status(resp.status_code, resp.text, "lut_colors")
        elif step == "preview":
            session_id = _post_preview(client, lut_name)
        elif step == "generate":
            if not session_id:
                raise QualityCheckError("Workflow step 'generate' requires 'preview'")
            resp = client.post("/api/convert/generate", json=_generate_payload(session_id, lut_name))
            _raise_for_status(resp.status_code, resp.text, "generate")


def _flush_lumina_handlers() -> None:
    for logger_name in ("lumina", ""):
        for handler in logging.getLogger(logger_name).handlers:
            try:
                handler.flush()
            except Exception:
                continue


def run_fast_mode(temp_log_path: Path, workflow: Sequence[str]) -> dict[str, Any]:
    _prepare_log_environment(temp_log_path)
    from fastapi.testclient import TestClient

    with redirect_stdout(io.StringIO()):
        from api.app import create_app

        app = create_app()
        with TestClient(app, base_url="http://localhost:8000") as client:
            _execute_workflow(client, workflow)
        _flush_lumina_handlers()
    return audit_files([temp_log_path], label="fast")


def run_full_mode(
    temp_log_path: Path,
    workflow: Sequence[str],
    *,
    port: int = DEFAULT_PORT,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    import httpx

    env = os.environ.copy()
    env["LUMINA_LOG_PATH"] = str(temp_log_path)
    env["LUMINA_LOG_LEVEL"] = "INFO"
    env["LUMINA_LOG_FORMAT"] = "json"
    env.pop("LUMINA_LOG_INIT_BY_PARENT", None)
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "api.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "info",
        ],
        cwd=REPO_ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )
    try:
        base_url = f"http://127.0.0.1:{port}"
        _wait_for_server(base_url, DEFAULT_SERVER_START_TIMEOUT_SECONDS, proc)
        with httpx.Client(base_url=base_url, timeout=timeout, trust_env=False) as client:
            _execute_workflow(client, workflow)
    finally:
        _terminate_server_process(proc)
    return audit_files([temp_log_path], label="full")


def build_quality_report(
    *,
    mode: Mode,
    workflow: list[str],
    log_path: Path,
    audit_result: Mapping[str, Any],
) -> QualityReport:
    metrics = _scan_log_metrics(log_path)
    summary = audit_result.get("summary") if isinstance(audit_result.get("summary"), Mapping) else audit_result
    total_lines = int(summary.get("total_lines", 0))
    structured_lines = int(summary.get("structured_lines", 0))
    unstructured_lines = int(summary.get("unstructured_lines", 0))

    checks = [
        CheckResult.evaluate(name="unstructured_lines", actual=unstructured_lines, operator="==", threshold=0),
        CheckResult.evaluate(name="ansi_field_count", actual=metrics["ansi_field_count"], operator="==", threshold=0),
        CheckResult.evaluate(
            name="warning_error_missing_actionable_fields",
            actual=metrics["warning_error_missing_actionable_fields"],
            operator="==",
            threshold=0,
        ),
        CheckResult.evaluate(
            name="log_file_configured_count",
            actual=metrics["log_file_configured_count"],
            operator="==",
            threshold=1,
        ),
    ]
    return QualityReport(
        mode=mode,
        workflow=workflow,
        timestamp=datetime.now(timezone.utc).isoformat(),
        log_path=str(log_path),
        total_lines=total_lines,
        structured_lines=structured_lines,
        unstructured_lines=unstructured_lines,
        info_lines=metrics["info_lines"],
        warning_lines=metrics["warning_lines"],
        error_lines=metrics["error_lines"],
        warning_error_missing_actionable_fields=metrics["warning_error_missing_actionable_fields"],
        ansi_field_count=metrics["ansi_field_count"],
        log_file_configured_count=metrics["log_file_configured_count"],
        checks=checks,
        overall_passed=all(check.passed for check in checks),
    )


def _parse_workflow(raw_workflow: str) -> list[str]:
    workflow = [item.strip() for item in raw_workflow.split(",") if item.strip()]
    if not workflow:
        raise QualityCheckError("Workflow must include at least one step")
    unknown = sorted(set(workflow) - WORKFLOW_STEPS)
    if unknown:
        raise QualityCheckError(f"Unknown workflow step(s): {', '.join(unknown)}")
    if "generate" in workflow and "preview" not in workflow:
        raise QualityCheckError("Workflow step 'generate' requires 'preview'")
    return workflow


def _default_output_path(mode: Mode) -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return REPO_ROOT / "progress" / f"log_audit_{mode}_{timestamp}.json"


def _format_summary(report: QualityReport, output_path: Path) -> str:
    lines = [
        f"=== Lumina Log Quality Check (mode={report.mode}, workflow={','.join(report.workflow)}) ===",
        f"Log: {report.log_path} ({report.total_lines} lines)",
        f"JSON: {output_path}",
    ]
    for check in report.checks:
        label = "PASS" if check.passed else "FAIL"
        lines.append(f"  [{label}] {check.name}: {check.actual} {check.operator} {check.threshold}")
    lines.append(f"RESULT: {'PASS' if report.overall_passed else 'FAIL'}")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = parse_args(argv)
        mode: Mode = args.mode
        workflow = _parse_workflow(args.workflow)
        output_path = _default_output_path(mode) if args.output is None else args.output
        output_path = (REPO_ROOT / output_path).resolve() if not output_path.is_absolute() else output_path
        log_path = output_path.with_suffix(".log")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.exists():
            log_path.unlink()

        with isolated_workflow_resources():
            if mode == "fast":
                audit_result = run_fast_mode(log_path, workflow)
            else:
                audit_result = run_full_mode(log_path, workflow, port=args.port, timeout=args.timeout)

        report = build_quality_report(mode=mode, workflow=workflow, log_path=log_path, audit_result=audit_result)
        output_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        sys.stdout.write(_format_summary(report, output_path))
        return 0 if report.overall_passed else 1
    except QualityCheckError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 2
    except Exception as exc:
        sys.stderr.write(f"ERROR: {type(exc).__name__}: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
