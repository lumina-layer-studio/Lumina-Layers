"""Legacy optical prediction stub scheduled for replacement in PR 4."""

from fastapi import APIRouter, HTTPException

router = APIRouter()


def _srgb_to_linear_channel(val: float) -> float:
    c = max(0.0, min(1.0, val / 255.0))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb_channel(val: float) -> float:
    c = max(0.0, min(1.0, val))
    srgb = 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055
    return round(srgb * 255.0, 4)


@router.post("/v3/optical/predict")
def workshop_v3_optical_predict(payload: dict[str, object]) -> dict[str, object]:
    """Two-flux Kubelka-Munk optical reflectance prediction for sRGB/linear reflectance samples."""

    inputs = payload.get("inputs")
    if not isinstance(inputs, list) or len(inputs) > 4096:
        raise HTTPException(status_code=422, detail="inputs must be a bounded list of color samples.")

    thickness_mm = payload.get("thicknessMm", 0.4)
    if isinstance(thickness_mm, bool) or not isinstance(thickness_mm, (int, float)) or thickness_mm <= 0:
        raise HTTPException(status_code=422, detail="thicknessMm must be a positive number.")
    thickness = float(thickness_mm)

    results: list[dict[str, float]] = []
    for sample in inputs:
        if not isinstance(sample, dict):
            raise HTTPException(status_code=422, detail="Each optical sample must be an object.")
        out_channels: dict[str, float] = {}
        for ch in ("r", "g", "b"):
            raw = sample.get(ch)
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise HTTPException(status_code=422, detail=f"Sample channel {ch} must be numeric.")
            r_inf = max(1e-4, min(0.9999, _srgb_to_linear_channel(float(raw))))
            # Kubelka-Munk K/S = (1 - R_inf)^2 / (2 * R_inf), finite-thickness reflectance over white backing (R_g = 0.92)
            ks = ((1.0 - r_inf) ** 2) / (2.0 * r_inf)
            s_coeff = 1.6  # nominal scattering per mm for translucent PLA
            a = 1.0 + ks
            b = (a * a - 1.0) ** 0.5
            r_g = 0.92
            exp_term = (2.0 * b * s_coeff * thickness)
            # Bounded sinh/cosh for numerical stability
            import math
            sinh_bs = math.sinh(min(exp_term * 0.5, 20.0))
            cosh_bs = math.cosh(min(exp_term * 0.5, 20.0))
            denom = a * sinh_bs + b * cosh_bs - r_g * sinh_bs
            r_pred = (r_g * (b * cosh_bs - a * sinh_bs) + sinh_bs) / max(denom, 1e-9)
            out_channels[ch] = _linear_to_srgb_channel(r_pred)
        results.append(out_channels)

    return {
        "modelVersion": "kubelka-munk-two-flux-v1",
        "thicknessMm": thickness,
        "predictions": results,
    }
