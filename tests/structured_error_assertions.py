"""Assertions shared by converter endpoint contract tests."""

from typing import Any


def expired_preview_message(detail: dict[str, Any]) -> str:
    assert detail["code"] == "preview_session_expired"
    assert detail["recoverable"] is True
    assert detail["action"] == "rerun_preview"
    assert isinstance(detail["message"], str) and detail["message"]
    return detail["message"]


def assert_internal_error(detail: dict[str, Any], stage: str) -> None:
    assert detail["code"] == "internal_processing_error"
    assert detail["stage"] == stage
    assert detail["recoverable"] is False
    assert isinstance(detail["message"], str) and detail["message"]
