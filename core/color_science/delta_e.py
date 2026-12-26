"""Vectorized CIEDE2000 (Sharma, Wu and Dalal, 2005)."""

import numpy as np

OPPOSITE_HUE_TOLERANCE_DEG = 1e-12


def delta_e_2000(
    lab1: np.ndarray,
    lab2: np.ndarray,
    kL: float = 1.0,
    kC: float = 1.0,
    kH: float = 1.0,
) -> np.ndarray:
    arr1 = np.asarray(lab1, dtype=np.float64)
    arr2 = np.asarray(lab2, dtype=np.float64)
    L1, a1, b1 = arr1[..., 0], arr1[..., 1], arr1[..., 2]
    L2, a2, b2 = arr2[..., 0], arr2[..., 1], arr2[..., 2]

    C1 = np.sqrt(a1**2 + b1**2)
    C2 = np.sqrt(a2**2 + b2**2)
    C_bar = (C1 + C2) / 2.0
    C_bar_7 = C_bar**7
    G = 0.5 * (1.0 - np.sqrt(C_bar_7 / (C_bar_7 + 25.0**7)))

    a1p = a1 * (1.0 + G)
    a2p = a2 * (1.0 + G)
    C1p = np.sqrt(a1p**2 + b1**2)
    C2p = np.sqrt(a2p**2 + b2**2)
    h1p = np.degrees(np.arctan2(b1, a1p)) % 360.0
    h2p = np.degrees(np.arctan2(b2, a2p)) % 360.0

    dLp = L2 - L1
    dCp = C2p - C1p

    dh_raw = h2p - h1p
    # Diametrically opposite hues may round a few ulps past 180 degrees.
    opposite = np.abs(np.abs(dh_raw) - 180.0) <= OPPOSITE_HUE_TOLERANCE_DEG
    dh_raw = np.where(opposite, np.copysign(180.0, dh_raw), dh_raw)
    dhp = np.where(dh_raw > 180.0, dh_raw - 360.0, dh_raw)
    dhp = np.where(dh_raw < -180.0, dh_raw + 360.0, dhp)
    zero_mask = (C1p * C2p) == 0.0
    dhp = np.where(zero_mask, 0.0, dhp)
    dHp = 2.0 * np.sqrt(np.maximum(C1p * C2p, 0.0)) * np.sin(np.radians(dhp / 2.0))

    Lbp = (L1 + L2) / 2.0
    Cbp = (C1p + C2p) / 2.0
    h_sum = h1p + h2p
    h_diff_abs = np.abs(dh_raw)
    Hbp = np.where(
        zero_mask,
        h_sum,
        np.where(
            h_diff_abs <= 180.0,
            h_sum / 2.0,
            np.where(h_sum < 360.0, (h_sum + 360.0) / 2.0, (h_sum - 360.0) / 2.0),
        ),
    )

    T = (
        1.0
        - 0.17 * np.cos(np.radians(Hbp - 30.0))
        + 0.24 * np.cos(np.radians(2.0 * Hbp))
        + 0.32 * np.cos(np.radians(3.0 * Hbp + 6.0))
        - 0.20 * np.cos(np.radians(4.0 * Hbp - 63.0))
    )

    SL = 1.0 + 0.015 * (Lbp - 50.0) ** 2 / np.sqrt(20.0 + (Lbp - 50.0) ** 2)
    SC = 1.0 + 0.045 * Cbp
    SH = 1.0 + 0.015 * Cbp * T

    Cbp_7 = Cbp**7
    RC = 2.0 * np.sqrt(Cbp_7 / (Cbp_7 + 25.0**7))
    d_theta = 30.0 * np.exp(-(((Hbp - 275.0) / 25.0) ** 2))
    RT = -np.sin(np.radians(2.0 * d_theta)) * RC

    term_L = dLp / (kL * SL)
    term_C = dCp / (kC * SC)
    term_H = dHp / (kH * SH)
    return np.sqrt(term_L**2 + term_C**2 + term_H**2 + RT * term_C * term_H)


delta_e00 = delta_e_2000
