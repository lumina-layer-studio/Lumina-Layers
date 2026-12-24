"""Exercise the real FastAPI handlers after a spawned worker raises a domain error."""

import multiprocessing
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pytest
from fastapi.testclient import TestClient

from core.errors import CoreDependencyError, CoreValidationError, TemplateSlotCapacityError
from core.material_dynamic_solver import DynamicMaterialCandidateError, DynamicMaterialSolverError
from core.workshop.errors import WorkshopBackendError


def _raise_worker_fault(kind: str) -> None:
    if kind == "numpy":
        # Construct the allocator's real exception without allocating a large array.
        try:
            from numpy._core._exceptions import _ArrayMemoryError
        except ImportError:  # NumPy 1.x
            from numpy.core._exceptions import _ArrayMemoryError
        raise _ArrayMemoryError((4000, 4000), np.dtype("float64"))
    failures = {
        "validation": CoreValidationError("Invalid layer schedule."),
        "dependency": CoreDependencyError("Required native component is unavailable."),
        "slots": TemplateSlotCapacityError(8, 4),
        "workshop": WorkshopBackendError("task-not-found", "Task expired."),
        "candidate": DynamicMaterialCandidateError("details", layer_count=6, phase="exact_search"),
        "solver": DynamicMaterialSolverError("private engine details"),
        "memory": MemoryError("private working path"),
        "timeout": TimeoutError("private working path"),
        "unknown": RuntimeError("private working path"),
    }
    raise failures[kind]


@pytest.fixture(scope="module")
def unguarded_route():
    from api.app import create_app

    application = create_app()
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as workers:

        @application.get("/api/convert/generate/worker-error/{kind}")
        def generate(kind: str) -> None:
            workers.submit(_raise_worker_fault, kind).result(timeout=120)

        yield TestClient(application, raise_server_exceptions=False)


@pytest.mark.parametrize(("kind", "status", "code"), [
    ("validation", 422, "core_validation_error"), ("dependency", 502, "core_dependency_error"),
    ("slots", 422, "template_slot_capacity"), ("workshop", 404, "task-not-found"),
    ("candidate", 409, "dynamic_material_no_candidate"), ("solver", 503, "dynamic_material_solver_unavailable"),
    ("memory", 507, "processing_out_of_memory"), ("numpy", 507, "processing_out_of_memory"),
    ("unknown", 500, "internal_processing_error"), ("timeout", 504, "processing_timeout"),
])
def test_unguarded_route_maps_worker_failure(unguarded_route, kind, status, code):
    request_id = f"export-worker-{kind}"
    response = unguarded_route.get(f"/api/convert/generate/worker-error/{kind}", headers={"X-Request-ID": request_id})
    assert response.status_code == status, response.text
    assert response.headers["X-Request-ID"] == request_id
    detail = response.json()["detail"]
    assert detail["code"] == code
    assert ("private" in response.text if kind in {"memory", "unknown", "timeout"} else "private" not in response.text)
    if kind in {"unknown", "memory", "numpy"}:
        assert detail["stage"] == "export"
        assert detail["recoverable"] is (kind != "unknown")
    if kind == "slots":
        assert (detail["required_slots"], detail["available_slots"]) == (8, 4)
