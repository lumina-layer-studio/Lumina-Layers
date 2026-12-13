"""Tests for BedManager (config.py) bed sizing.

Arbitrary labels are generated with Hypothesis; the finite printer list and
the scale formula use exact tables.
"""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from config import BedManager


# ---------------------------------------------------------------------------
# Feature: bed-size-selector, Property 1: compute_scale 缩放计算正确性
# **Validates: Requirements 4.2**
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "width_mm, height_mm, expected",
    [
        (256, 256, 1200 / 256),
        (300, 200, 4.0),
        (200, 300, 4.0),
        (1, 10_000, 0.12),
        (1, 1, 1200.0),
    ],
)
def test_compute_scale_fits_long_edge_in_1200px_canvas(
    width_mm: int, height_mm: int, expected: float
) -> None:
    """Property 1: the long bed edge maps onto the 1200 px preview canvas.

    **Validates: Requirements 4.2**
    """
    assert BedManager.compute_scale(width_mm, height_mm) == pytest.approx(expected)


# ---------------------------------------------------------------------------
# Feature: bed-size-selector, Property 3: 无效热床标签拒绝
# **Validates: Requirements 1.4**
# ---------------------------------------------------------------------------

# Collect valid labels from BedManager.BEDS and printer profiles for filtering
_VALID_BED_LABELS = {label for label, _, _ in BedManager.BEDS}


@given(label=st.text(min_size=0, max_size=200))
@settings(max_examples=200)
def test_invalid_bed_label_returns_fallback(label: str) -> None:
    """Property 3: For any string NOT in BedManager.BEDS label list or printer display names,
    get_bed_size() should return the fallback value (256, 256).

    **Validates: Requirements 1.4**
    """
    from hypothesis import assume
    from config import PRINTER_PROFILES

    # Collect valid printer display names
    valid_printer_names = {profile.display_name for profile in PRINTER_PROFILES.values()}
    
    # Assume label is neither a bed size nor a printer name
    assume(label not in _VALID_BED_LABELS)
    assume(label not in valid_printer_names)

    result = BedManager.get_bed_size(label)
    assert result == (256, 256), (
        f"get_bed_size({label!r}) = {result}, expected (256, 256)"
    )


# ---------------------------------------------------------------------------
# Feature: bed-size-selector, Property 4: 打印机型号热床尺寸正确性
# **Validates: Requirements 1.5**
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "profile",
    list(BedManager.get_all_bed_options()),
    ids=lambda profile: str(profile[0]),
)
def test_printer_model_bed_size_matches_profile(profile: tuple) -> None:
    """Property 4: For any printer model in get_all_bed_options(),
    get_bed_size(display_name) should return the correct (bed_width, bed_depth).

    **Validates: Requirements 1.5**
    """
    label, expected_width, expected_height, printer_id = profile

    result = BedManager.get_bed_size(label)
    assert result == (expected_width, expected_height), (
        f"get_bed_size({label!r}) = {result}, expected ({expected_width}, {expected_height})"
    )
