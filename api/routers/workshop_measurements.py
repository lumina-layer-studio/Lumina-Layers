"""Workshop measurement receipts, backings and scoped records."""

from fastapi import APIRouter, HTTPException, Response
from pydantic import ValidationError

from core.single_stage import measurement_store

router = APIRouter()


@router.post("/v3/measurements")
def workshop_v3_submit_measurement(payload: dict[str, object], response: Response) -> dict[str, object]:
    """Only stored and duplicate_stored acknowledge the original record_id/revision.

    A conflict (409) supplies conflict_id for inspection. On storage_error (503),
    keep the queued payload and replay the same source_scope and op_id.
    """
    try:
        receipt = measurement_store.submit_measurement(payload)
    except ValidationError as exc:
        raise HTTPException(422, detail=exc.errors(include_input=False, include_context=False)) from exc
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    response.status_code = {"conflict": 409, "storage_error": 503}.get(receipt["status"], 200)
    return receipt


@router.get("/v3/backings")
def workshop_v3_backings() -> dict[str, object]:
    return {"backings": measurement_store.list_backings()}


@router.get("/v3/measurements/inbox")
def workshop_v3_measurement_inbox(source_scope_prefix: str | None = None) -> dict[str, object]:
    return {"records": measurement_store.list_measurements("inbox", source_scope_prefix=source_scope_prefix)}


@router.get("/v3/recipe-validations")
def workshop_v3_recipe_validations(source_scope_prefix: str | None = None) -> dict[str, object]:
    return {"records": measurement_store.list_measurements("recipe_validation", source_scope_prefix=source_scope_prefix)}


@router.get("/v3/measurements/conflicts")
def workshop_v3_measurement_conflicts(source_scope_prefix: str | None = None) -> dict[str, object]:
    return {"records": measurement_store.list_measurements("conflicts", source_scope_prefix=source_scope_prefix)}
