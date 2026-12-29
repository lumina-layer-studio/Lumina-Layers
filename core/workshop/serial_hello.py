"""Bounded single-shot UTF-8 JSONL ``hello`` hardware identification parser.

Shared protocol contract with the frontend serial prober:
- 115200 8N1, no flow control, single request frame, one bounded retry
- Single frame <= 1 KiB, cumulative stream <= 8 KiB
- Rejects invalid UTF-8, duplicate JSON keys, depth > 4, challenge mismatch,
  and conflicting ``hello_ack`` frames.
- Accepts only ``device_model`` and optional ``plugin_id`` hint; never logs or
  retains raw frames, serial numbers, or port paths.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

HELLO_PROTOCOL = "lumina.hardware.hello"
HELLO_VERSION = 1
HELLO_BAUD_RATE = 115200
MAX_HELLO_FRAME_BYTES = 1024
MAX_HELLO_TOTAL_BYTES = 8192
HELLO_TIMEOUT_SECONDS = 3.0
MAX_HELLO_JSON_DEPTH = 4

DEVICE_MODEL_PATTERN = re.compile(
    r"^[a-z0-9][a-z0-9-]{0,31}(?:\.[a-z0-9][a-z0-9_-]{0,31})+$"
)
PLUGIN_ID_HINT_PATTERN = re.compile(
    r"^[a-z0-9]+(?:[.-][a-z0-9]+(?:[a-z0-9-]*[a-z0-9])?)*$"
)


class HelloProtocolError(ValueError):
    """Raised when a serial hello frame violates protocol or safety bounds."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class HelloIdentity:
    device_model: str
    plugin_id_hint: str | None = None


@dataclass(frozen=True, slots=True)
class HelloParseOutcome:
    status: str  # "pending" | "identified" | "error"
    identity: HelloIdentity | None = None
    trailing_bytes: bytes = b""
    error_code: str | None = None


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise HelloProtocolError("invalid_protocol", "duplicate JSON key")
        result[key] = value
    return result


def _max_depth(value: Any, current: int = 0) -> int:
    if isinstance(value, dict):
        if not value:
            return current + 1
        return max(_max_depth(v, current + 1) for v in value.values())
    if isinstance(value, list):
        if not value:
            return current + 1
        return max(_max_depth(v, current + 1) for v in value)
    return current


def parse_hello_response_line(
    line_bytes: bytes,
    expected_challenge: str,
) -> HelloIdentity | None:
    """Parse one newline-delimited frame.

    Returns:
        - ``HelloIdentity`` if the frame is a valid matching ``hello_ack``;
        - ``None`` if the line is benign non-matching output or echoed request;
        - raises ``HelloProtocolError`` on malformed/oversized/invalid frames.
    """

    if len(line_bytes) == 0 or len(line_bytes) > MAX_HELLO_FRAME_BYTES:
        raise HelloProtocolError("budget_exceeded", "frame exceeds 1 KiB limit")
    try:
        text = line_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise HelloProtocolError("invalid_protocol", "invalid UTF-8") from exc

    stripped = text.rstrip("\r").strip()
    if not stripped or not stripped.startswith("{"):
        return None

    try:
        parsed = json.loads(stripped, object_pairs_hook=_reject_duplicate_keys)
    except HelloProtocolError:
        raise
    except (json.JSONDecodeError, ValueError) as exc:
        raise HelloProtocolError("invalid_protocol", "invalid JSON frame") from exc

    if not isinstance(parsed, dict):
        raise HelloProtocolError("invalid_protocol", "JSON root must be an object")
    if _max_depth(parsed) > MAX_HELLO_JSON_DEPTH:
        raise HelloProtocolError("invalid_protocol", "JSON nesting exceeds limit")

    if parsed.get("protocol") != HELLO_PROTOCOL:
        return None
    version = parsed.get("version")
    if isinstance(version, bool) or version != HELLO_VERSION:
        raise HelloProtocolError("invalid_protocol", "unsupported hello version")
    msg_type = parsed.get("type")
    if msg_type == "hello":
        return None
    if msg_type != "hello_ack":
        raise HelloProtocolError("invalid_protocol", "unexpected hello frame type")
    if parsed.get("challenge") != expected_challenge:
        raise HelloProtocolError("invalid_protocol", "challenge mismatch")

    device_model = parsed.get("device_model")
    if (
        not isinstance(device_model, str)
        or len(device_model) > 64
        or DEVICE_MODEL_PATTERN.fullmatch(device_model) is None
    ):
        raise HelloProtocolError("invalid_protocol", "invalid device_model")

    plugin_id_raw = parsed.get("plugin_id")
    plugin_id_hint: str | None = None
    if plugin_id_raw is not None:
        if (
            not isinstance(plugin_id_raw, str)
            or not (1 <= len(plugin_id_raw) <= 96)
            or PLUGIN_ID_HINT_PATTERN.fullmatch(plugin_id_raw) is None
        ):
            raise HelloProtocolError("invalid_protocol", "invalid plugin_id hint")
        plugin_id_hint = plugin_id_raw

    return HelloIdentity(device_model=device_model, plugin_id_hint=plugin_id_hint)


def _line_starts_with_json_object(line_bytes: bytes) -> bool:
    stripped = line_bytes.lstrip(b" \t\r")
    return stripped.startswith(b"{")


def _decode_pre_handshake_line(
    line_bytes: bytes,
    expected_challenge: str,
) -> HelloIdentity | None:
    if not line_bytes:
        return None
    if _line_starts_with_json_object(line_bytes):
        return parse_hello_response_line(line_bytes, expected_challenge)

    saw_brace = False
    for idx, byte in enumerate(line_bytes):
        if byte != 0x7B:
            continue
        saw_brace = True
        try:
            identity = parse_hello_response_line(line_bytes[idx:], expected_challenge)
        except HelloProtocolError:
            continue
        if identity is not None:
            return identity
    if saw_brace and HELLO_PROTOCOL.encode("ascii") in line_bytes:
        raise HelloProtocolError("invalid_protocol", "malformed hello frame")
    return None


class HelloStreamDecoder:
    """Bounded streaming JSONL decoder for single-shot hardware hello probing."""

    def __init__(
        self,
        expected_challenge: str,
        *,
        max_frame_bytes: int = MAX_HELLO_FRAME_BYTES,
        max_total_bytes: int = MAX_HELLO_TOTAL_BYTES,
    ) -> None:
        self._expected_challenge = expected_challenge
        self._max_frame_bytes = max_frame_bytes
        self._max_total_bytes = max_total_bytes
        self._total_bytes = 0
        self._buffer = bytearray()
        self._matched: HelloIdentity | None = None

    def feed(self, chunk: bytes) -> HelloParseOutcome:
        if not chunk:
            return HelloParseOutcome(status="pending")
        self._total_bytes += len(chunk)
        if self._total_bytes > self._max_total_bytes:
            return HelloParseOutcome(status="error", error_code="budget_exceeded")

        trailing_offset = -1
        matched_in_chunk = False

        for idx, byte in enumerate(chunk):
            if byte == 0x0A:
                line = bytes(self._buffer)
                self._buffer.clear()
                try:
                    identity = (
                        _decode_pre_handshake_line(line, self._expected_challenge)
                        if self._matched is None
                        else parse_hello_response_line(line, self._expected_challenge)
                    )
                except HelloProtocolError as exc:
                    return HelloParseOutcome(status="error", error_code=exc.code)
                if identity is not None:
                    if self._matched is None:
                        self._matched = identity
                        trailing_offset = idx + 1
                        matched_in_chunk = True
                    elif self._matched != identity:
                        return HelloParseOutcome(
                            status="error",
                            error_code="conflicting_response",
                        )
            else:
                self._buffer.append(byte)
                if len(self._buffer) > self._max_frame_bytes:
                    return HelloParseOutcome(
                        status="error",
                        error_code="budget_exceeded",
                    )

        if self._matched is not None:
            trailing = (
                chunk[trailing_offset:]
                if matched_in_chunk and 0 <= trailing_offset < len(chunk)
                else b""
            )
            return HelloParseOutcome(
                status="identified",
                identity=self._matched,
                trailing_bytes=trailing,
            )
        return HelloParseOutcome(status="pending")
