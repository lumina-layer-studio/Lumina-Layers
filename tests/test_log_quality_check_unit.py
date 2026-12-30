"""Unit tests for the lightweight structured log quality checker."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import log_quality_check
from scripts.audit_logs import audit_files


def _write_jsonl(path: Path, records: list[dict[str, object] | str]) -> None:
    lines = [
        record if isinstance(record, str) else json.dumps(record, ensure_ascii=False)
        for record in records
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_clean_log_passes_all_four_invariants(tmp_path: Path) -> None:
    log_path = tmp_path / "clean.log"
    _write_jsonl(
        log_path,
        [
            {"level": "INFO", "event": "log_file_configured", "path": str(log_path)},
            {"level": "INFO", "event": "request_completed", "status_code": 200},
            {
                "level": "WARNING",
                "event": "preview_fallback",
                "fallback_action": "cpu_path",
            },
        ],
    )
    report = log_quality_check.build_quality_report(
        mode="fast",
        workflow=["startup", "lut_list"],
        log_path=log_path,
        audit_result=audit_files([log_path], label="fast"),
    )
    assert report.overall_passed is True
    assert all(check.passed for check in report.checks)


def test_detects_unstructured_ansi_missing_actionable_and_double_init(tmp_path: Path) -> None:
    log_path = tmp_path / "bad.log"
    _write_jsonl(
        log_path,
        [
            "raw plain text line",
            {"level": "INFO", "event": "log_file_configured", "path": str(log_path)},
            {"level": "INFO", "event": "log_file_configured", "path": str(log_path)},
            {"level": "INFO", "event": "colored", "message": "\x1b[31mred\x1b[0m"},
            {"level": "ERROR", "event": "bare_error", "message": "something broke"},
        ],
    )
    report = log_quality_check.build_quality_report(
        mode="fast",
        workflow=["startup"],
        log_path=log_path,
        audit_result=audit_files([log_path], label="fast"),
    )
    by_name = {check.name: check for check in report.checks}
    assert report.overall_passed is False
    assert by_name["unstructured_lines"].passed is False
    assert by_name["ansi_field_count"].passed is False
    assert by_name["warning_error_missing_actionable_fields"].passed is False
    assert by_name["log_file_configured_count"].passed is False


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"error_type": "ValueError"}, True),
        ({"status_code": 500}, True),
        ({"fallback_action": "skip"}, True),
        ({"error_message": "   "}, False),
        ({"status_code": 0}, False),
        ({"error_type": False}, False),
        ({"message": "plain"}, False),
    ],
)
def test_has_actionable_warning_error_field(payload: dict[str, object], expected: bool) -> None:
    assert log_quality_check._has_actionable_warning_error_field(payload) is expected


def test_parse_workflow_validation() -> None:
    assert log_quality_check._parse_workflow("startup,lut_list") == ["startup", "lut_list"]
    with pytest.raises(log_quality_check.QualityCheckError):
        log_quality_check._parse_workflow("unknown_step")
    with pytest.raises(log_quality_check.QualityCheckError):
        log_quality_check._parse_workflow("generate")


def test_select_lut_name_prefers_default_stem_then_mode_then_fallback() -> None:
    payload = {
        "luts": [
            {"name": "Other", "color_mode": log_quality_check.DEFAULT_COLOR_MODE},
            {"name": f"Custom - {log_quality_check.DEFAULT_LUT_STEM}", "color_mode": "4-Color (RYBW)"},
        ]
    }
    assert log_quality_check._select_lut_name(payload, fallback="fb") == log_quality_check.DEFAULT_LUT_NAME
    assert log_quality_check._select_lut_name({"luts": []}, fallback="fb") == "fb"
