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
from core.backed_gradient_material import BackedGradientComponent, BackedGradientMaterialModel, BackedGradientReference
from core.backed_gradient_transport import PHYSICAL_COLOR_SCALE_ID
from core.colorchecker.color_metrics import linear_to_srgb
from core.errors import CoreValidationError
from core.km_xyz import km_relative_xyz_to_linear_srgb, km_relative_xyz_to_srgb_uint8

CONVERSION_ID = "box_to_stage_a_multilayer/v1"
LAYER_MM = .08
BACKING_MM = 1.2
CURVE_MM = LAYER_MM * np.r_[0:17, 25]
STACK_DEPTHS = (5, 8, 15)
ATTENUATION_MAX = 99.99


@dataclass(frozen=True)
class BoxStageAPackage:
    path: Path
    attenuation: np.ndarray
    white_c0: np.ndarray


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
    substrates = np.array([
        km_relative_xyz_to_linear_srgb(model.predict_slab_relative_xyz(backing, BACKING_MM))
        for backing in (white, black)
    ])
    # RGB is the destination model's gamut. Keep the white boundary physically
    # measured by the model and reject an incompatible boundary instead of clipping.
    if not np.all((substrates >= 0.) & (substrates <= 1.)):
        raise CoreValidationError("The physical Box backing is outside the Stage-A RGB gamut")
    curves = np.asarray([
        [km_relative_xyz_to_linear_srgb(capture_model.predict_backed_relative_xyz(component, role, CURVE_MM))
         for role in ("W", "K")] for capture_model, component in zip(capture_models, components, strict=True)
    ])
    curve_targets = linear_to_srgb(np.clip(curves[:, :, 1:], 0., 1.))
    rng = np.random.default_rng(15901)
    groups = []
    for depth in STACK_DEPTHS:
        recipes = _training_recipes(count, depth, rng)
        physical = model.predict_recipes_relative_xyz(components, recipes, LAYER_MM, backing=white, backing_mm=BACKING_MM)
        targets = linear_to_srgb(np.clip(km_relative_xyz_to_linear_srgb(physical), 0., 1.))
        groups.append((recipes, targets))

    equilibrium, attenuation = np.empty((count, 3)), np.empty((count, 3))
    unit_backgrounds = np.array([1., 0.])[None, :, None]
    for channel in range(3):
        def residual(parameters: np.ndarray) -> np.ndarray:
            e, k = np.split(parameters, 2)
            # Stage-A matching starts at digital white/black. Approximate the
            # physical targets with that exact recurrence and retain C0 as metadata.
            steady = e[:, None, None]
            curves_fit = steady + (unit_backgrounds - steady) * np.exp(-k[:, None, None] * CURVE_MM[1:])
            errors = [(linear_to_srgb(curves_fit) - curve_targets[..., channel]).ravel() * 2.5]
            alpha = np.exp(-LAYER_MM * k)
            for recipes, target in groups:
                linear = np.ones(len(recipes))
                for slots in recipes.T:
                    linear = e[slots] + (linear - e[slots]) * alpha[slots]
                errors.append(linear_to_srgb(linear) - target[:, channel])
            return np.concatenate(errors)

        fit = least_squares(residual, np.r_[np.full(count, .5), np.full(count, 5.)],
                            bounds=(np.r_[np.zeros(count), np.full(count, 1.e-6)],
                                    np.r_[np.ones(count), np.full(count, ATTENUATION_MAX)]),
                            ftol=2.e-8, xtol=2.e-8, max_nfev=150)
        if not fit.success or not np.isfinite(fit.x).all():
            raise CoreValidationError("Stage-A approximation did not converge")
        equilibrium[:, channel], attenuation[:, channel] = np.split(fit.x, 2)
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
