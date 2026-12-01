"""Property-based tests for Calibration parameter mapping completeness (Property 5).

Uses Hypothesis to generate random valid CalibrationGenerateRequest parameters
and verify that all CalibrationColorMode enum values route to the correct core
function, and that block_size/gap within Pydantic validation range do not cause
parameter errors.

**Validates: Requirements 3.5**
"""

from __future__ import annotations

from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from PIL import Image

from api.app import app
from api.schemas.calibration import (
    MAX_BACKING_THICKNESS_MM,
    MIN_BACKING_THICKNESS_MM,
    CalibrationGenerateRequest,
)
from api.schemas.extractor import CalibrationColorMode

_ = CalibrationGenerateRequest  # imported for type-coverage hint

client: TestClient = TestClient(app)

# ---------------------------------------------------------------------------
# Shared mock fixtures
# ---------------------------------------------------------------------------

_mock_preview: Image.Image = Image.fromarray(np.zeros((10, 10, 3), dtype=np.uint8))


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

color_modes = st.sampled_from(list(CalibrationColorMode))
block_sizes = st.integers(min_value=3, max_value=10)
gap_values = st.floats(min_value=0.4, max_value=2.0, allow_nan=False, allow_infinity=False)
backing_thickness_values = st.floats(
    min_value=MIN_BACKING_THICKNESS_MM,
    max_value=MAX_BACKING_THICKNESS_MM,
    allow_nan=False,
    allow_infinity=False,
)

# Mapping from color_mode enum value to the mock target path
_MODE_TO_MOCK_TARGET: dict[str, str] = {
    "BW (Black & White)": "api.routers.calibration.generate_bw_calibration_board",
    "4-Color (CMYW)": "api.routers.calibration.generate_calibration_board",
    "4-Color (RYBW)": "api.routers.calibration.generate_calibration_board",
    "6-Color (CMYWGK 1296)": "api.routers.calibration.generate_smart_board",
    "6-Color (RYBWGK 1296)": "api.routers.calibration.generate_smart_board_rybw",
    "8-Color Max": "api.routers.calibration.generate_8color_batch_zip",
    "5-Color Extended (1444)": "api.routers.calibration.generate_5color_extended_batch_zip",
}


# ---------------------------------------------------------------------------
# Property 5: Calibration routing completeness
# ---------------------------------------------------------------------------


# **Validates: Requirements 3.5**
@given(
    mode=color_modes,
    block_size=block_sizes,
    gap=gap_values,
    backing_thickness=backing_thickness_values,
)
@settings(max_examples=200)
def test_all_color_modes_route_to_valid_core_function(
    calibration_artifacts,
    mode: CalibrationColorMode,
    block_size: int,
    gap: float,
    backing_thickness: float,
) -> None:
    """Every CalibrationColorMode enum value routes to exactly one core function.

    For any valid CalibrationGenerateRequest, the endpoint must:
    1. Return HTTP 200
    2. Call exactly one of the four core functions
    """
    mock_target = _MODE_TO_MOCK_TARGET[mode.value]

    with patch(mock_target, return_value=(calibration_artifacts["3mf"], _mock_preview, "OK")) as called_mock:
        response = client.post(
            "/api/calibration/generate",
            json={
                "color_mode": mode.value,
                "block_size": block_size,
                "gap": gap,
                "backing_thickness": backing_thickness,
            },
        )

    assert response.status_code == 200, (
        f"Expected 200 for mode={mode.value}, got {response.status_code}: " f"{response.text}"
    )
    called_mock.assert_called_once()


# **Validates: Requirements 3.5**
@given(
    mode=color_modes,
    block_size=block_sizes,
    gap=gap_values,
    backing_thickness=backing_thickness_values,
)
@settings(max_examples=200, deadline=None)
def test_block_size_and_gap_do_not_cause_parameter_errors(
    calibration_artifacts,
    mode: CalibrationColorMode,
    block_size: int,
    gap: float,
    backing_thickness: float,
) -> None:
    """block_size and gap within Pydantic validation range never cause parameter errors.

    All four core functions are mocked; the test verifies that the router
    does not raise any argument-related exceptions when dispatching.
    """
    with (
        patch(
            "api.routers.calibration.generate_bw_calibration_board",
            return_value=(calibration_artifacts["3mf"], _mock_preview, "OK"),
        ),
        patch(
            "api.routers.calibration.generate_calibration_board",
            return_value=(calibration_artifacts["3mf"], _mock_preview, "OK"),
        ),
        patch(
            "api.routers.calibration.generate_smart_board",
            return_value=(calibration_artifacts["3mf"], _mock_preview, "OK"),
        ),
        patch(
            "api.routers.calibration.generate_8color_batch_zip",
            return_value=(calibration_artifacts["3mf"], _mock_preview, "OK"),
        ),
        patch(
            "api.routers.calibration.generate_8color_full_batch_zip",
            return_value=(calibration_artifacts["3mf"], _mock_preview, "OK"),
        ),
        patch(
            "api.routers.calibration.generate_smart_board_rybw",
            return_value=(calibration_artifacts["3mf"], _mock_preview, "OK"),
        ),
        patch(
            "api.routers.calibration.generate_5color_extended_batch_zip",
            return_value=(calibration_artifacts["3mf"], _mock_preview, "OK"),
        ),
    ):
        response = client.post(
            "/api/calibration/generate",
            json={
                "color_mode": mode.value,
                "block_size": block_size,
                "gap": gap,
                "backing_thickness": backing_thickness,
            },
        )

    assert response.status_code == 200, (
        f"Parameter error for mode={mode.value}, block_size={block_size}, " f"gap={gap}: {response.text}"
    )
    data = response.json()
    assert data["status"] == "ok"
    assert "download_url" in data
    assert "preview_url" in data


# **Validates: Requirements 3.5**
def test_enum_coverage_is_exhaustive() -> None:
    """The routing map covers every CalibrationColorMode enum member.

    This is a static check: every enum value must have a corresponding
    entry in the routing dispatch table.
    """
    for member in CalibrationColorMode:
        assert member.value in _MODE_TO_MOCK_TARGET, (
            f"CalibrationColorMode.{member.name} ({member.value!r}) " f"has no routing entry"
        )
