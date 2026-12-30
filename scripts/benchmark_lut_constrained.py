"""Benchmark ordinary and LUT-constrained K-Means in CAM16-UCS.

多量化级别矩阵测试：原始像素 → 量化 → LUT匹配 → 最终输出。
每种颜色模式使用对应 LUT，覆盖多个 n_colors 级别。
"""

from __future__ import annotations

import time
import sys
import os
from pathlib import Path

import cv2
import numpy as np
from scipy.spatial import KDTree

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.color_science import srgb_to_cam16_ucs
from core.pipeline.processing_ops.kmeans_quantizer import _kmeans_cache, quantize_colors

ROOT = Path(__file__).resolve().parents[1]
LUT_DIR = ROOT / "tests" / "fixtures" / "frozen_assets" / "luts"

MODE_CONFIGS = [
    ("BW", LUT_DIR / "2c/Bambulab&PLA&BW&白-黑.npy"),
    ("4-Color", LUT_DIR / "4c/Aliz&PLA&4色RYBW&20260211.npy"),
    ("6-Color", LUT_DIR / "6c/Aliz&PLA&RYBW&红-蓝-黄-绿-白-黑&20260211.npy"),
    ("8-Color", LUT_DIR / "8c/Aliz&PLA&8色红-黄-蓝-品红-青-白-绿-黑&20260213.npy"),
]

N_COLORS_LEVELS = [36, 72, 144, 256, 1024]


def _load_lut_rgb(path: Path) -> np.ndarray:
    lut = np.load(path)
    if lut.ndim == 3:
        lut = lut.reshape(-1, 3)
    return lut


def _lut_match_quantized(
    quantized: np.ndarray,
    lut_rgb: np.ndarray,
    lut_tree: KDTree,
) -> np.ndarray:
    pixels = quantized.reshape(-1, 3)
    unique, inverse = np.unique(pixels, axis=0, return_inverse=True)
    _, matched_idx = lut_tree.query(srgb_to_cam16_ucs(unique))
    matched_rgb = lut_rgb[matched_idx]
    return matched_rgb[inverse].reshape(quantized.shape)


def _compute_delta_e_mean(original_rgb: np.ndarray, output_rgb: np.ndarray) -> float:
    diff = srgb_to_cam16_ucs(original_rgb) - srgb_to_cam16_ucs(output_rgb)
    return float(np.linalg.norm(diff, axis=-1).mean())


def main() -> None:
    from api.structured_logging import configure_structured_logging

    configure_structured_logging()

    image_path = str(ROOT / "test_images" / "LUT_Stress_Test_HD.png")

    print(f"Loading image: {image_path}")
    img_bgr = cv2.imread(image_path)
    rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    print(f"  {w}×{h}  ({w * h / 1e6:.1f}M px)\n")

    all_results = []

    for mode_label, lut_path in MODE_CONFIGS:
        lut_rgb = _load_lut_rgb(lut_path)
        lut_ucs = srgb_to_cam16_ucs(lut_rgb)
        lut_tree = KDTree(lut_ucs)

        print(f"{'─' * 65}")
        print(f"  {mode_label}  |  LUT: {os.path.basename(lut_path)}  ({len(lut_rgb)} entries)")
        print(f"{'─' * 65}")
        print(
            f"  {'n_colors':>8} {'Plain(s)':>8} {'LUT(s)':>8} {'Ratio':>7} "
            f"{'ΔE_plain':>8} {'ΔE_LUT':>7} {'ΔE_Δ':>7} {'LUT-pen.':>9}"
        )
        print(f"  {'─' * 65}")

        for n_colors in N_COLORS_LEVELS:
            # Ordinary K-Means followed by LUT matching.
            _kmeans_cache.clear()
            t0 = time.perf_counter()
            out_old = quantize_colors(rgb, n_colors=n_colors, seed=42)
            final_old = _lut_match_quantized(out_old, lut_rgb, lut_tree)
            t_old = time.perf_counter() - t0
            de_old = _compute_delta_e_mean(rgb, final_old)
            de_lutmatch = _compute_delta_e_mean(out_old, final_old)

            # LUT-constrained K-Means.
            _kmeans_cache.clear()
            t0 = time.perf_counter()
            out_new = quantize_colors(
                rgb, n_colors=n_colors, seed=42,
                lut_ucs=lut_ucs, lut_rgb=lut_rgb, lut_tree=lut_tree,
                use_lut_constrained=True,
            )
            final_new = _lut_match_quantized(out_new, lut_rgb, lut_tree)
            t_new = time.perf_counter() - t0
            de_new = _compute_delta_e_mean(rgb, final_new)

            ratio = t_new / t_old if t_old > 0 else float("inf")
            de_delta = de_new - de_old
            sign = "+" if de_delta > 0 else ""

            print(
                f"  {n_colors:>8} {t_old:>8.2f} {t_new:>8.2f} "
                f"{ratio:>6.2f}× "
                f"{de_old:>7.2f} {de_new:>7.2f} "
                f"{sign}{de_delta:>6.2f} {de_lutmatch:>9.2f}"
            )

            all_results.append({
                "mode": mode_label,
                "lut_size": len(lut_rgb),
                "n_colors": n_colors,
                "old_s": t_old, "new_s": t_new,
                "ratio": ratio,
                "de_old": de_old, "de_new": de_new,
                "de_delta": de_delta,
                "de_lutmatch": de_lutmatch,
            })
        print()

    # ============ 精度汇总 ============
    print(f"{'=' * 88}")
    print(f"  CAM16-UCS distance summary  (↑ worse  ↓ better)")
    print(f"{'=' * 88}")
    print(f"{'n_colors':>8}", end="")
    for label, _ in MODE_CONFIGS:
        print(f"  {label:>14}", end="")
    print()
    print(f"{'─' * 8}", end="")
    for _ in MODE_CONFIGS:
        print("  ──────────────", end="")
    print()
    for n_colors in N_COLORS_LEVELS:
        print(f"{n_colors:>8}", end="")
        for mode_label, _ in MODE_CONFIGS:
            matches = [r for r in all_results if r["mode"] == mode_label and r["n_colors"] == n_colors]
            if matches:
                r = matches[0]
                sign = "+" if r["de_delta"] > 0 else ""
                direction = "↓" if r["de_delta"] < 0 else ("↑" if r["de_delta"] > 0 else "=")
                print(f"  {direction} {sign}{r['de_delta']:>6.2f}  ({r['de_old']:.1f}→{r['de_new']:.1f})", end="")
            else:
                print(f"  {'─':>14}", end="")
        print()

    # ============ 速度汇总 ============
    print(f"\n{'=' * 88}")
    print(f"  Speed Summary  (ratio = LUT / plain)")
    print(f"{'=' * 88}")
    print(f"{'n_colors':>8}", end="")
    for label, _ in MODE_CONFIGS:
        print(f"  {label:>18}", end="")
    print()
    print(f"{'─' * 8}", end="")
    for _ in MODE_CONFIGS:
        print("  ──────────────────", end="")
    print()
    for n_colors in N_COLORS_LEVELS:
        print(f"{n_colors:>8}", end="")
        for mode_label, _ in MODE_CONFIGS:
            matches = [r for r in all_results if r["mode"] == mode_label and r["n_colors"] == n_colors]
            if matches:
                r = matches[0]
                print(f"  {r['ratio']:.2f}× ({r['old_s']:.1f}s→{r['new_s']:.1f}s)", end="")
            else:
                print(f"  {'─':>18}", end="")
        print()

    # ============ LUT-penalty 汇总（仅老路径）============
    print(f"\n{'=' * 88}")
    print(f"  LUT-match penalty (plain only)  ΔE(quantized → LUT-matched)")
    print(f"{'=' * 88}")
    print(f"{'n_colors':>8}", end="")
    for label, _ in MODE_CONFIGS:
        print(f"  {label:>10}", end="")
    print()
    for n_colors in N_COLORS_LEVELS:
        print(f"{n_colors:>8}", end="")
        for mode_label, _ in MODE_CONFIGS:
            matches = [r for r in all_results if r["mode"] == mode_label and r["n_colors"] == n_colors]
            if matches:
                print(f"  {matches[0]['de_lutmatch']:>10.2f}", end="")
            else:
                print(f"  {'─':>10}", end="")
        print()


if __name__ == "__main__":
    main()
