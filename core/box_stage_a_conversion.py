"""Export the Stage-A approximation of a jointly measured Box material set."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Sequence
import json
import tempfile

import numpy as np
from scipy.optimize import least_squares

from core.backed_gradient_archive import load_backed_gradient_archive
from core.backed_gradient_material import (
    BackedGradientComponent,
    BackedGradientMaterialModel,
    BackedGradientReference,
    _bulk,
)
from core.box_color_scale import PHYSICAL_COLOR_SCALE_ID, soft_display_white_xyz
from core.errors import CoreValidationError
from core.km_xyz import km_relative_xyz_to_linear_srgb, km_relative_xyz_to_srgb_uint8
from core.lumina_box_spectral import load_box_spectral_basis
from core.lumina_box_transport import combine_optical_layers, outer_surface_port, reverse_optical_port

CONVERSION_ID = "box_to_stage_a_multilayer/v2"
LAYER_MM = .08
BACKING_MM = 1.2
CURVE_MM = LAYER_MM * np.r_[0:17, 25]
STACK_DEPTHS = (5, 8, 15)
ATTENUATION_MIN = 1.e-4
ATTENUATION_MAX = 300.0
STAGE_A_EXPORT_HIGHLIGHT_KNEE = 0.92
_SPECTRAL_BAND_CENTERS_NM = np.array([615.0, 540.0, 460.0], dtype=float)
_SPECTRAL_BAND_SIGMAS_NM = np.array([25.0, 25.0, 22.0], dtype=float)
_SPECTRAL_PROBE_THICKNESSES_MM = np.array([0.08, 0.16, 0.24, 0.32], dtype=float)


@dataclass(frozen=True)
class BoxStageAPackage:
    path: Path
    attenuation: np.ndarray
    white_c0: np.ndarray


def _signed_linear_to_srgb(values: np.ndarray) -> np.ndarray:
    """Odd extension of the sRGB transfer function with no [0, 1] clipping.

    Preserves negative out-of-gamut linear sRGB values (e.g. cyan-leaning
    blues/cyans/reds) and > 1.0 highlights (e.g. fluorescent whites and
    saturated yellows) during physical Beer-Lambert fitting.
    """
    arr = np.asarray(values, dtype=float)
    magnitude = np.abs(arr)
    encoded = np.where(
        magnitude <= 0.0031308,
        12.92 * magnitude,
        1.055 * np.power(magnitude, 1.0 / 2.4) - 0.055,
    )
    return np.sign(arr) * encoded


def _spectral_band_attenuation(component: BackedGradientComponent) -> np.ndarray:
    """Estimate physical R/G/B Beer-Lambert attenuation k (mm^-1) from 4-flux spectra.

    Uses strictly positive primary-band weights so out-of-gamut sRGB negative
    lobes never cause artificial k divergence on saturated cyan/blue/red spools.
    """
    basis = load_box_spectral_basis()
    wavelengths = basis.wavelengths
    band_weights = np.exp(
        -0.5 * ((wavelengths[None, :] - _SPECTRAL_BAND_CENTERS_NM[:, None]) / _SPECTRAL_BAND_SIGMAS_NM[:, None]) ** 2
    )
    band_weights /= band_weights.sum(axis=1, keepdims=True)
    front = outer_surface_port(45.)[0]
    rear_air = reverse_optical_port(outer_surface_port(0.)[0])
    white_rear = tuple(np.zeros_like(part) for part in rear_air)
    white_rear[0][..., 1, :] = 1.0
    contrasts = []
    for thickness_mm in _SPECTRAL_PROBE_THICKNESSES_MM:
        bulk = _bulk(component, float(thickness_mm))
        on_black = combine_optical_layers(combine_optical_layers(front, bulk), rear_air)[0][..., 1, 0]
        on_white = combine_optical_layers(combine_optical_layers(front, bulk), white_rear)[0][..., 1, 0]
        contrasts.append(band_weights @ (on_white - on_black))
    contrast_arr = np.asarray(contrasts, dtype=float)
    attenuation = np.empty(3, dtype=float)
    for channel in range(3):
        first = max(float(contrast_arr[0, channel]), 1.e-12)
        valid = contrast_arr[1:, channel] > 1.e-6
        if np.any(valid):
            ratios = np.clip(contrast_arr[1:, channel][valid] / first, 1.e-12, 0.999999)
            estimates = -np.log(ratios) / (_SPECTRAL_PROBE_THICKNESSES_MM[1:][valid] - _SPECTRAL_PROBE_THICKNESSES_MM[0])
            attenuation[channel] = float(np.median(estimates))
        else:
            attenuation[channel] = float(-np.log(np.clip(first / 0.92, 1.e-12, 0.999999)) / _SPECTRAL_PROBE_THICKNESSES_MM[0])
    return np.clip(attenuation, 1.e-3, ATTENUATION_MAX)


def _training_recipes(material_count: int, depth: int, rng: np.random.Generator) -> np.ndarray:
    generic = [rng.integers(0, size, (180, depth)) for size in (min(5, material_count), material_count)]
    transitions = [[lower] * split + [upper] * (depth - split)
                   for lower in range(material_count) for upper in range(material_count) if lower != upper
                   for split in (1, depth // 2, depth - 1)]
    return np.unique(np.vstack([*generic, *transitions]), axis=0)


def _stage_a_fit(model: BackedGradientMaterialModel, components: Sequence[BackedGradientComponent],
                 capture_models: Sequence[BackedGradientMaterialModel],
                 ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    count = len(components)
    white, black = model.backings["W"], model.backings["K"]
    raw_substrates = np.array([
        km_relative_xyz_to_linear_srgb(model.predict_slab_relative_xyz(backing, BACKING_MM))
        for backing in (white, black)
    ], dtype=float)
    substrates = np.clip(
        soft_display_white_xyz(np.maximum(raw_substrates, 0.), knee=STAGE_A_EXPORT_HIGHLIGHT_KNEE, ceiling=1.0),
        0.,
        1.,
    )
    curves = np.asarray([
        [km_relative_xyz_to_linear_srgb(capture_model.predict_backed_relative_xyz(component, role, CURVE_MM))
         for role in ("W", "K")] for capture_model, component in zip(capture_models, components, strict=True)
    ], dtype=float)
    spectral_k = np.asarray([_spectral_band_attenuation(component) for component in components], dtype=float)
    rng = np.random.default_rng(15901)
    groups = []
    for depth in STACK_DEPTHS:
        recipes = _training_recipes(count, depth, rng)
        physical = model.predict_recipes_relative_xyz(components, recipes, LAYER_MM, backing=white, backing_mm=BACKING_MM)
        targets_lin = km_relative_xyz_to_linear_srgb(physical)
        groups.append((recipes, targets_lin))

    physical_equilibrium = np.empty((count, 3), dtype=float)
    attenuation = np.empty((count, 3), dtype=float)
    log_k_min = float(np.log(ATTENUATION_MIN))
    log_k_max = float(np.log(ATTENUATION_MAX))
    bg_white = curves[:, 0, 0, :]
    bg_black = curves[:, 1, 0, :]
    stack_white_bg = raw_substrates[0]

    for channel in range(3):
        curve_targets = _signed_linear_to_srgb(curves[:, :, 1:, channel])
        backgrounds = np.stack([bg_white[:, channel], bg_black[:, channel]], axis=1)[:, :, None]
        log_k_prior = np.log(spectral_k[:, channel])
        channel_groups = [(recipes, _signed_linear_to_srgb(targets[:, channel])) for recipes, targets in groups]
        # Out-of-gamut / non-monotonic sRGB channels (negative blue/cyan/red lobes
        # or >1 yellow overshoot) anchor their attenuation more strongly to the
        # positive-band 4-flux spectral attenuation to prevent unphysical wall-slams.
        channel_curves = curves[:, :, 1:, channel]
        bg_ceiling = max(1.05, float(np.max(bg_white[:, channel])) + 0.05)
        out_of_gamut = (channel_curves.min(axis=(1, 2)) < -0.005) | (channel_curves.max(axis=(1, 2)) > bg_ceiling)
        prior_weights = np.where(out_of_gamut, 0.5, 0.03)

        e_low = min(-1.0, float(channel_curves.min()) - 0.5)
        e_high = max(2.5, float(channel_curves.max()) + 0.5)
        e_init = np.clip(curves[:, 0, -1, channel], e_low + 1.e-4, e_high - 1.e-4)

        def residual(parameters: np.ndarray) -> np.ndarray:
            e, log_k = np.split(parameters, 2)
            k = np.exp(log_k)
            steady = e[:, None, None]
            curves_fit = steady + (backgrounds - steady) * np.exp(-k[:, None, None] * CURVE_MM[1:])
            errors = [(_signed_linear_to_srgb(curves_fit) - curve_targets).ravel() * 2.5]
            alpha = np.exp(-LAYER_MM * k)
            for recipes, target_encoded in channel_groups:
                linear = np.full(len(recipes), stack_white_bg[channel], dtype=float)
                for slots in recipes.T:
                    linear = e[slots] + (linear - e[slots]) * alpha[slots]
                errors.append(_signed_linear_to_srgb(linear) - target_encoded)
            errors.append((log_k - log_k_prior) * prior_weights)
            return np.concatenate(errors)

        initial = np.r_[e_init, np.clip(log_k_prior, log_k_min + 1.e-4, log_k_max - 1.e-4)]
        fit = least_squares(
            residual,
            initial,
            bounds=(np.r_[np.full(count, e_low), np.full(count, log_k_min)],
                    np.r_[np.full(count, e_high), np.full(count, log_k_max)]),
            ftol=2.e-8,
            xtol=2.e-8,
            max_nfev=200,
        )
        if not fit.success or not np.isfinite(fit.x).all():
            raise CoreValidationError("Stage-A approximation did not converge")
        e_fit, log_k_fit = np.split(fit.x, 2)
        physical_equilibrium[:, channel] = e_fit
        attenuation[:, channel] = np.exp(log_k_fit)

    # Project fitted equilibrium colors into Stage-A's [0, 1] domain only at
    # export: values in [0, 0.92] stay untouched, > 0.92 rolls off smoothly
    # toward 1.0, and negative out-of-gamut channels clamp after k is fitted.
    equilibrium = np.clip(
        soft_display_white_xyz(np.maximum(physical_equilibrium, 0.), knee=STAGE_A_EXPORT_HIGHLIGHT_KNEE, ceiling=1.0),
        0.,
        1.,
    )
    return equilibrium, attenuation, substrates


def export_box_stage_a_packages(archives: Sequence[Path], output_dir: Path) -> list[BoxStageAPackage]:
    """Fit from Box gradient models and synthetic stacks, then export one v2 ZIP per spool."""
    from core.material_lut_synthesis import validate_stage_a_solver_parameters
    from core.single_stage.material_library import export_saved_stage_a_material_archives
    from core.single_stage.material_package import validate_material_bundle_archive

    if not archives:
        raise CoreValidationError("Supply at least one Box archive")
    documents = [load_backed_gradient_archive(path) for path in archives]
    references = [BackedGradientReference.from_dict(fit["reference"]) for _, _, fit in documents]
    if any(reference != references[0] for reference in references):
        raise CoreValidationError("Use material archives from one fitted Box backing calibration")
    identities = [(main.get("brand") or "", main["material_name"]) for main, _, _ in documents]
    if len(set(identities)) != len(identities) or len({path.name for path in archives}) != len(archives):
        raise CoreValidationError("Box source folders and material identities must be distinct")
    components = [BackedGradientComponent.from_dict(fit["component"]) for _, _, fit in documents]
    model = BackedGradientMaterialModel(references[0])
    capture_models = [BackedGradientMaterialModel(references[0], fit.get("backing_components"))
                      if fit.get("backing_components") else model for _, _, fit in documents]
    equilibrium, attenuation, substrates = _stage_a_fit(model, components, capture_models)
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).isoformat()
    outputs = []
    with tempfile.TemporaryDirectory(prefix="box-stage-a-", dir=output_dir) as workspace:
        root = Path(workspace)
        for index, (source, (main, _, _)) in enumerate(zip(archives, documents, strict=True)):
            name = main["material_name"]
            folder = root / "materials" / source.name
            folder.mkdir(parents=True)
            fitted_substrates = [{"substrate_idx": slot, "substrate_id": role, "C0": value.tolist()}
                                 for slot, (role, value) in enumerate(zip(("white", "black"), substrates, strict=True))]
            provenance = {"method": CONVERSION_ID, "color_scale": PHYSICAL_COLOR_SCALE_ID,
                          "reference_id": references[0].reference_id,
                          "source_revision": main["archive_consistency"]["revision_id"],
                          "stack_depths": list(STACK_DEPTHS), "layer_mm": LAYER_MM, "backing_mm": BACKING_MM}
            stage = {"param_type": "stage_A", "meta": {"schema_version": "1.0", "generated_at": timestamp,
                                                      "source": "lumina_box", "conversion": provenance},
                     "parameters": {"channels": [{"channel_index": 0, "color_name": name,
                                                   "E": equilibrium[index].tolist(), "k": attenuation[index].tolist()}],
                                    "substrates": fitted_substrates}}
            validate_stage_a_solver_parameters(stage, material_label=name)
            display = model.predict_backed_relative_xyz(components[index], "W", 3.)
            material = {"schema_version": "1.1", "kind": "lumina_stage_a_material", "material_name": name,
                        "brand": main.get("brand"), "material_type": main.get("material_type"), "source": "lumina_box",
                        "created_at": timestamp, "updated_at": timestamp, "stage_a_params_file": "stage_A_parameters.json",
                        "material_summary": {"estimated_rgb": km_relative_xyz_to_srgb_uint8(display).tolist(),
                                             "estimated_k": attenuation[index].tolist(), "layer_height_mm": LAYER_MM},
                        "conversion": provenance}
            for filename, payload in (("material.json", material), ("stage_A_parameters.json", stage)):
                (folder / filename).write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            candidate = root / f"{source.name}.zip"
            export_saved_stage_a_material_archives(directory_names=[source.name], materials_dir=str(root / "materials"),
                                                   output_path=str(candidate))
            manifest = validate_material_bundle_archive(archive_path=str(candidate))
            if manifest["schema_version"] != "2.0":
                raise CoreValidationError("Expected a v2 Stage-A material package")
            destination = output_dir / candidate.name
            outputs.append(BoxStageAPackage(destination, attenuation[index], substrates[0]))
        for result in outputs:
            (root / result.path.name).replace(result.path)
    return outputs
