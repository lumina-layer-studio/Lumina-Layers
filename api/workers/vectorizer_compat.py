"""Translate Lumina's legacy vectorizer settings into the native V3 contract."""

from math import isqrt
from types import ModuleType
from typing import Any

from api.schemas.vectorizer import VectorizeMetadata, VectorizeParams, VectorizeV3Params


class UnsupportedVectorizerOptions(ValueError):
    """Settings cannot be applied by the installed vectorizer binding."""


def _v3_options(params: dict[str, Any], native: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    # The frontend sends all 23 legacy fields. Only changes from its defaults
    # should steer V3. Its auto classifier, palette and tuning are independent.
    defaults = VectorizeParams().model_dump()
    changed = {
        key: params[key] for key, default in defaults.items()
        if key in params and params[key] != default
    }
    options: dict[str, Any] = {
        "method": "abutting",
        "seam_strategy": "none",
        "detect_gradients": False,
    }
    warnings = []

    colors = changed.pop("num_colors", 0)
    if colors and "max_colors" not in native:
        options["max_colors"] = max(2, colors)
        if colors == 1:
            warnings.append("num_colors=1 was raised to the V3 minimum of 2.")
    if colors or "max_colors" in native:
        options["palette"] = "limited"

    # In V2, smoothness/contour_simplify decimate contours and detail_level/
    # curve_fit_error change curve precision. Map these to V3 fit tightness.
    smoothness = changed.pop("smoothness", defaults["smoothness"])
    detail = changed.pop("detail_level", defaults["detail_level"])
    fit_error = changed.pop("curve_fit_error", defaults["curve_fit_error"])
    simplification = changed.pop("contour_simplify", defaults["contour_simplify"])
    if (
        smoothness != defaults["smoothness"] or detail >= 0
        or fit_error != defaults["curve_fit_error"]
        or simplification != defaults["contour_simplify"]
    ):
        fidelity = 60.0 + 80.0 * (0.5 - smoothness)
        if detail >= 0:
            fidelity += 80.0 * (detail - 0.5)
        fidelity += 20.0 * (defaults["curve_fit_error"] - fit_error)
        fidelity += 40.0 * (defaults["contour_simplify"] - simplification)
        options["path_fidelity"] = max(0.0, min(100.0, fidelity))

    if "min_region_area" in changed:
        options["noise_min_area"] = changed.pop("min_region_area")
    if "max_working_pixels" in changed:
        # A square at this long-edge cap fits the former pixel budget.
        options["max_working_dim"] = isqrt(changed.pop("max_working_pixels"))
    if changed:
        names = ", ".join(sorted(changed))
        raise UnsupportedVectorizerOptions(
            f"v0.3 不支持这些 v0.2 参数 / Unsupported v0.2 options in v0.3 ({names}). "
            "请将它们恢复默认值，或改用 v0.3 参数。 / "
            "Reset these options to their defaults or use v0.3 options."
        )

    return options | native, warnings


def build_vectorizer_config(
    nv: ModuleType, params: dict[str, Any],
) -> tuple[Any, bool, list[str]]:
    native = {
        key: params[key] for key in VectorizeV3Params.model_fields
        if key in params and params[key] is not None
    }
    # Use the topology controls exported by the binding, including prereleases
    # and bundled runtimes where package version metadata may be unavailable.
    if {"method", "seam_strategy"}.issubset(dir(nv.VectorizerConfig)):
        options, warnings = _v3_options(params, native)
        return nv.VectorizerConfig(**options), True, warnings

    if native:
        names = ", ".join(sorted(native))
        raise UnsupportedVectorizerOptions(f"Options require neroued-vectorizer 0.3 or newer: {names}")

    config = nv.VectorizerConfig()
    for key, value in params.items():
        if hasattr(config, key):
            setattr(config, key, value)
    return config, False, []


def read_vectorizer_result(
    result: Any, is_v3: bool, warnings: list[str],
) -> tuple[str, list[str], dict[str, Any]]:
    """Return SVG, palette and JSON-safe metadata across both bindings."""
    if is_v3:
        palette = getattr(result, "palette_hex", None)
        if palette is None:
            palette = [f"#{rgb.r:02x}{rgb.g:02x}{rgb.b:02x}" for rgb in result.palette]
        # The binding serializes enum names to the same snake_case values
        # that it accepts in the config. Select metadata without the SVG.
        stats = result.to_dict()
        metadata = VectorizeMetadata.model_validate(stats | {"warnings": warnings})
        return result.svg, palette, {"metadata": metadata.model_dump(exclude_none=True)}

    palette = [
        f"#{r:02x}{g:02x}{b:02x}"
        for r, g, b in (rgb.to_rgb255() for rgb in result.palette)
    ]
    return result.svg_content, palette, {}
