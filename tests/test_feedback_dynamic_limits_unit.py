"""HTTP and schema limits for optional dynamic material evidence."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.test_feedback_router_unit import (
    _payload,
    _read_ticket_json,
    _valid_material_dynamic,
    client,
    feedback_root,
)


def _assert_dynamic_omission(
    client: TestClient, feedback_root: Path, dynamic: dict[str, Any], reason: str,
) -> None:
    payload = _payload()
    payload["context"].update(
        source_version="material", material_dynamic_layer_count_enabled=True,
        material_dynamic=dynamic, material_cam16_ucs_tolerance=0.0,
    )
    response = client.post("/api/feedback/bug-report", json=payload)
    assert response.status_code == 200, response.text
    ticket_id = response.json()["ticket_id"]
    ticket = _read_ticket_json(feedback_root, ticket_id)
    assert ticket["description"] == payload["description"]
    context = ticket["context"]
    assert context["material_cam16_ucs_tolerance"] == 0.0
    assert "material_dynamic" not in context
    size = len(json.dumps(dynamic, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert context["material_dynamic_omission"] == {
        "omitted": True, "reason": reason,
        "recipe_count": len(dynamic["recipes"]), "original_bytes": size,
    }
    ticket_dir = next(feedback_root.glob(f"*/{ticket_id}"))
    assert reason in (ticket_dir / "index.md").read_text(encoding="utf-8")
    summary = (ticket_dir / "summary.txt").read_text(encoding="utf-8")
    assert "动态耗材证据已省略" in summary
    assert f"{size} 字节" in summary


def test_submit_bug_report_limits_recipe_count_without_losing_report(
    client: TestClient, feedback_root: Path,
) -> None:
    dynamic = _valid_material_dynamic()
    dynamic["recipes"] *= 256
    payload = _payload()
    payload["context"].update(
        source_version="material", material_dynamic_layer_count_enabled=True,
        material_dynamic=dynamic, material_dynamic_omission={"omitted": True},
    )
    response = client.post("/api/feedback/bug-report", json=payload)
    assert response.status_code == 200
    context = _read_ticket_json(feedback_root, response.json()["ticket_id"])["context"]
    assert context["material_dynamic"] == dynamic
    assert "material_dynamic_omission" not in context
    dynamic["recipes"].append(dynamic["recipes"][0])
    _assert_dynamic_omission(client, feedback_root, dynamic, "recipe_limit")


def test_submit_bug_report_omits_oversized_utf8_before_validation(
    client: TestClient, feedback_root: Path,
) -> None:
    dynamic = _valid_material_dynamic()
    dynamic["scope"] = "测" * 350_000
    _assert_dynamic_omission(client, feedback_root, dynamic, "byte_limit")


@pytest.mark.parametrize("fully_manual", [False, True])
def test_bug_report_dynamic_payload_enforces_1mib_before_and_after_alias_expansion(
    fully_manual: bool, client: TestClient, feedback_root: Path,
) -> None:
    """Legacy short keys cannot bypass the 1 MiB cap during normalization."""
    from fastapi import HTTPException
    from pydantic import ValidationError
    from api.routers.feedback import BugReportMaterialDynamic

    base = _valid_material_dynamic()
    recipe = base["recipes"][0]
    recipe["selected_delta_e00"] = 0.9
    with pytest.raises(HTTPException) as exc_info:
        BugReportMaterialDynamic.model_validate(base)
    assert exc_info.value.status_code == 409

    # Check the raw limit even before resolving conflicting aliases.
    with pytest.raises(ValidationError, match="1 MiB"):
        BugReportMaterialDynamic.model_validate({**base, "extra_pad": "x" * 1_048_576})

    # Use a real 30-layer result and fill the budget with short legacy keys.
    recipe["selected_delta_e00"] = recipe.pop("selected_cam16_ucs_distance")
    recipe["padding_layer_count"] = 25
    recipe["print_recipe_top_to_bottom"] = [*recipe["actual_recipe_top_to_bottom"], *([1] * 25)]
    option = recipe["layer_cap_options"][0]
    option["delta_e00"] = option.pop("cam16_ucs_distance")
    option["print_recipe_top_to_bottom"] = recipe["print_recipe_top_to_bottom"]
    recipe["layer_cap_options"] = [
        {**option, "max_effective_layer_count": cap} for cap in range(5, 31)
    ]
    base["benefit_curve"] = [
        {**base["benefit_curve"][0], "max_effective_layer_count": cap} for cap in range(5, 31)
    ]
    if fully_manual:
        base.update(benefit_curve=[], scope="automatic_pixels", pixel_count=0)
    BugReportMaterialDynamic.model_validate(base)

    def byte_count(payload: Any) -> int:
        return len(json.dumps(payload, separators=(",", ":")).encode("utf-8"))

    base["recipes"] = []
    count = (1_048_576 - byte_count(base)) // (byte_count(recipe) + 1)
    assert 1 < count <= 256
    base["recipes"] = [recipe] * count
    assert byte_count(base) <= 1_048_576
    with pytest.raises(ValidationError, match="1 MiB"):
        BugReportMaterialDynamic.model_validate(base)
    _assert_dynamic_omission(client, feedback_root, base, "expanded_byte_limit")

    base["recipes"] = [{**recipe, "target_srgb": [i, 34, 51]} for i in range(192)]
    assert byte_count(base) > 1_048_576
    _assert_dynamic_omission(client, feedback_root, base, "byte_limit")
