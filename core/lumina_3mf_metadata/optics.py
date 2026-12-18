"""Pure Python float64 Stage A Beer-Lambert planar stack evaluation.

Zero numpy or host dependencies. Performs zero intermediate [0, 1] clipping so
high-luminance / fluorescent calibrations (E > 1.0) and high-attenuation materials
(e.g. k > 190 /mm) remain numerically faithful across layers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Sequence

from .types import (
    LINEAR_SRGB_SPACE,
    STAGE_A_MODEL_ID,
    StageAOpticalProfile,
    ValidationError,
)


@dataclass(frozen=True)
class StageALayer:
    """One ordered layer in a planar stack (backing -> viewing surface)."""

    profile: StageAOpticalProfile
    thickness_mm: float


@dataclass(frozen=True)
class StackEvaluationResult:
    """Linear optical result of evaluating an ordered Stage A stack."""

    linear_rgb: tuple[float, float, float]
    space: str
    model: str
    layer_count: int
    warnings: tuple[str, ...] = ()


def _validate_finite_non_negative_triple(value: Any, *, name: str) -> tuple[float, float, float]:
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        raise ValidationError(f"{name} must be a 3-element numeric sequence", code="invalid_rgb_length", path=name)
    out: list[float] = []
    for idx, item in enumerate(value):
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValidationError(f"{name}[{idx}] must be a real number", code="invalid_number", path=f"{name}[{idx}]")
        num = float(item)
        if not math.isfinite(num) or num < 0.0:
            raise ValidationError(
                f"{name}[{idx}] must be finite and >= 0",
                code="invalid_non_negative_number",
                path=f"{name}[{idx}]",
            )
        out.append(num)
    return (out[0], out[1], out[2])


def _validate_finite_positive_triple(value: Any, *, name: str) -> tuple[float, float, float]:
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        raise ValidationError(f"{name} must be a 3-element numeric sequence", code="invalid_rgb_length", path=name)
    out: list[float] = []
    for idx, item in enumerate(value):
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValidationError(f"{name}[{idx}] must be a real number", code="invalid_number", path=f"{name}[{idx}]")
        num = float(item)
        if not math.isfinite(num) or not (num > 0.0):
            raise ValidationError(
                f"{name}[{idx}] must be finite and > 0",
                code="invalid_positive_number",
                path=f"{name}[{idx}]",
            )
        out.append(num)
    return (out[0], out[1], out[2])


def evaluate_stage_a_stack(
    layers: Sequence[StageALayer],
    backing_rgb: tuple[float, float, float],
) -> StackEvaluationResult:
    """Evaluate a planar stack from backing to viewing surface using float64 recursion.

    For each layer from backing to viewing surface and each RGB channel:
        C' = E + (C - E) * exp(-k * t)

    - ``t`` must be finite and strictly positive (mm).
    - ``k`` must be finite and strictly positive (1/mm), with no upper cap.
    - ``E`` and ``backing_rgb`` must be finite and non-negative, with no [0, 1] cap.
    - Extremely large ``k * t`` underflows ``exp(-k * t)`` to ``0.0`` cleanly.
    - No intermediate clipping is ever performed.
    """
    c_r, c_g, c_b = _validate_finite_non_negative_triple(backing_rgb, name="backing_rgb")
    current: list[float] = [c_r, c_g, c_b]
    warnings: list[str] = []

    for idx, layer in enumerate(layers):
        if not isinstance(layer, StageALayer):
            raise ValidationError(
                f"layers[{idx}] must be a StageALayer",
                code="invalid_layer",
                path=f"layers[{idx}]",
            )
        thickness = layer.thickness_mm
        if isinstance(thickness, bool) or not isinstance(thickness, (int, float)):
            raise ValidationError(
                f"layers[{idx}].thickness_mm must be a real number",
                code="invalid_thickness",
                path=f"layers[{idx}].thickness_mm",
            )
        t_val = float(thickness)
        if not math.isfinite(t_val) or not (t_val > 0.0):
            raise ValidationError(
                f"layers[{idx}].thickness_mm must be finite and > 0",
                code="invalid_thickness",
                path=f"layers[{idx}].thickness_mm",
            )

        profile = layer.profile
        if not isinstance(profile, StageAOpticalProfile):
            raise ValidationError(
                f"layers[{idx}].profile must be a StageAOpticalProfile",
                code="invalid_profile",
                path=f"layers[{idx}].profile",
            )
        if profile.model != STAGE_A_MODEL_ID:
            raise ValidationError(
                f"layers[{idx}].profile.model must be {STAGE_A_MODEL_ID!r}",
                code="unsupported_profile_model",
                path=f"layers[{idx}].profile.model",
            )
        if profile.space != LINEAR_SRGB_SPACE:
            raise ValidationError(
                f"layers[{idx}].profile.space must be {LINEAR_SRGB_SPACE!r}",
                code="unsupported_profile_space",
                path=f"layers[{idx}].profile.space",
            )

        e_vec = _validate_finite_non_negative_triple(profile.E, name=f"layers[{idx}].profile.E")
        k_vec = _validate_finite_positive_triple(profile.k_per_mm, name=f"layers[{idx}].profile.k_per_mm")
        _validate_finite_non_negative_triple(profile.white_c0, name=f"layers[{idx}].profile.white_c0")
        _validate_finite_non_negative_triple(profile.black_c0, name=f"layers[{idx}].profile.black_c0")

        for ch in range(3):
            product = k_vec[ch] * t_val
            if not math.isfinite(product):
                raise ValidationError(
                    f"layers[{idx}] k * thickness overflowed on channel {ch}",
                    code="numeric_overflow",
                    path=f"layers[{idx}]",
                )
            if product < 0.5:
                # Use expm1(-k*t) for small optical depth to avoid catastrophic cancellation.
                updated = current[ch] + (current[ch] - e_vec[ch]) * math.expm1(-product)
            else:
                decay = math.exp(-product)
                updated = e_vec[ch] + (current[ch] - e_vec[ch]) * decay
            if not math.isfinite(updated):
                raise ValidationError(
                    f"layers[{idx}] recursion produced non-finite value on channel {ch}",
                    code="numeric_overflow",
                    path=f"layers[{idx}]",
                )
            current[ch] = updated

    if any(ch > 1.0 for ch in current):
        warnings.append("linear_rgb_exceeds_unit_range")

    return StackEvaluationResult(
        linear_rgb=(current[0], current[1], current[2]),
        space=LINEAR_SRGB_SPACE,
        model=STAGE_A_MODEL_ID,
        layer_count=len(layers),
        warnings=tuple(warnings),
    )


def linear_to_display_rgb(linear_rgb: tuple[float, float, float]) -> tuple[int, int, int]:
    """Convert linear sRGB to an 8-bit display copy, clipping ONLY at display output.

    This function never mutates or feeds back into the optical recursion chain.
    """
    r, g, b = _validate_finite_non_negative_triple(linear_rgb, name="linear_rgb")
    display: list[int] = []
    for channel in (r, g, b):
        clamped = 1.0 if channel > 1.0 else (0.0 if channel < 0.0 else channel)
        if clamped <= 0.0031308:
            srgb = 12.92 * clamped
        else:
            srgb = 1.055 * (clamped ** (1.0 / 2.4)) - 0.055
        quantized = int(round(srgb * 255.0))
        if quantized < 0:
            quantized = 0
        elif quantized > 255:
            quantized = 255
        display.append(quantized)
    return (display[0], display[1], display[2])
