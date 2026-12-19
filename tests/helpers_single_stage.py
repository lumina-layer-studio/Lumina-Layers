"""Shared clients, payloads, failing registries and log capture for the
single-stage router tests (tests/test_single_stage_*_unit.py).
"""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from api.app import create_app
from api.dependencies import get_file_registry, get_session_store
from api.file_registry import FileRegistry
from api.session_store import SessionStore


def _png_bytes(width: int = 8, height: int = 8) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (20, 40, 60)).save(buffer, format="PNG")
    return buffer.getvalue()


def _minimal_solver_stage_a_payload(
    material_name: str = "PLA Basic",
) -> dict[str, object]:
    return {
        "parameters": {
            "channels": [
                {
                    "color_name": material_name,
                    "E": [0.1, 0.2, 0.3],
                    "k": [1.0, 1.1, 1.2],
                }
            ],
            "substrates": [
                {
                    "substrate_id": "white",
                    "C0": [1.0, 1.0, 1.0],
                }
            ],
        }
    }


def _minimal_solver_stage_a_bytes(
    material_name: str = "PLA Basic",
) -> bytes:
    return json.dumps(
        _minimal_solver_stage_a_payload(material_name),
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")


def _client_with_state() -> tuple[TestClient, SessionStore, FileRegistry]:
    app = create_app()
    store = SessionStore(ttl=1800)
    registry = FileRegistry()
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    return TestClient(app, base_url="http://localhost:8000"), store, registry


def _capture_single_stage_warning_loggers(
    caplog: pytest.LogCaptureFixture,
) -> list[logging.Logger]:
    loggers = [
        logging.getLogger("lumina.api.routers.single_stage"),
        logging.getLogger("lumina.api.app"),
    ]
    for logger in loggers:
        logger.addHandler(caplog.handler)
        caplog.set_level(logging.WARNING, logger=logger.name)
    return loggers


def _records_for_event(
    caplog: pytest.LogCaptureFixture,
    event_name: str,
) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if getattr(record, "event", None) == event_name
    ]


class _RegisterPathFailingRegistry(FileRegistry):
    """Registry stub that fails before taking ownership of any path."""

    def __init__(self) -> None:
        super().__init__()
        self.paths: list[str] = []

    def register_path(self, *args: object, **kwargs: object) -> str:
        path = kwargs.get("path")
        if path is None and len(args) >= 2:
            path = args[1]
        if path is not None:
            self.paths.append(str(path))
        raise RuntimeError("registry backend unavailable")


class _SecondPathFailingRegistry(FileRegistry):
    """Registry stub that fails after the first path is registered."""

    def __init__(self) -> None:
        super().__init__()
        self.register_calls = 0
        self.first_file_id: str | None = None

    def register_path(self, *args: object, **kwargs: object) -> str:
        self.register_calls += 1
        if self.register_calls > 1:
            raise RuntimeError("registry backend unavailable after first file")
        self.first_file_id = super().register_path(*args, **kwargs)
        return self.first_file_id


def _write_updatable_material_archive(
    materials_root: Path,
    directory_name: str,
    *,
    material_name: str = "PLA Basic",
    brand: str | None = None,
) -> tuple[Path, Path]:
    """Fixture helper: write a minimal ``material.json`` + ``stage_A_parameters.json``
    pair so update/delete flows have something to act on.
    写入最小的 ``material.json`` + ``stage_A_parameters.json`` 供更新/删除流程测试使用。
    """
    material_dir = materials_root / directory_name
    material_dir.mkdir(parents=True, exist_ok=True)
    archive_payload: dict[str, object] = {
        "material_name": material_name,
        "brand": brand,
        "created_at": "2025-01-01T00:00:00+00:00",
        "updated_at": "2025-01-01T00:00:00+00:00",
        "stage_a_params_file": "stage_A_parameters.json",
        "fit_summary": {
            "colors": [material_name],
            "overall_validation": {"mean_delta_e": 0.5},
        },
        "material_summary": {"estimated_rgb": [120, 130, 140]},
    }
    (material_dir / "material.json").write_text(
        json.dumps(archive_payload, ensure_ascii=False),
        encoding="utf-8",
    )
    stage_a_payload = {
        "meta": {"material_name": material_name, "warnings": []},
        "parameters": {
            "channels": [
                {"color_name": material_name, "E": [0.1, 0.2, 0.3], "k": [1.0, 1.1, 1.2]}
            ],
            "substrates": [{"substrate_id": "white", "C0": [1.0, 1.0, 1.0]}],
        },
    }
    stage_a_path = material_dir / "stage_A_parameters.json"
    stage_a_path.write_text(
        json.dumps(stage_a_payload, ensure_ascii=False),
        encoding="utf-8",
    )
    return material_dir / "material.json", stage_a_path
