import json
from pathlib import Path
import zipfile

import numpy as np

from core.backed_gradient_archive import save_backed_gradient_material_archive
from core.box_color_scale import PHYSICAL_COLOR_SCALE_ID
from core.box_stage_a_conversion import (
    ATTENUATION_MAX,
    CONVERSION_ID,
    export_box_stage_a_packages,
)
from core.single_stage.material_package import validate_material_bundle_archive
from tests.test_backed_gradient_archive_unit import _inputs


def _read_stage_a(zip_path: Path) -> dict:
    with zipfile.ZipFile(zip_path) as archive:
        name = next(item for item in archive.namelist() if item.endswith("/stage_A_parameters.json"))
        return json.loads(archive.read(name).decode("utf-8"))


def test_box_stage_a_exports_valid_packages_with_a_physical_backing(tmp_path):
    fit, measurements = _inputs()
    archives = []
    for name, component in [("Red", fit["component"]), ("White", fit["reference"]["white"]),
                            ("Black", fit["reference"]["black"])]:
        saved = save_backed_gradient_material_archive(
            material_name=name, brand="Example", material_type="PLA", materials_dir=str(tmp_path / "box"),
            fit_payload={**fit, "component": component}, measurement_payload=measurements,
        )
        archives.append(Path(saved.archive_path).parent)
    results = export_box_stage_a_packages(archives, tmp_path / "stage")
    assert len(results) == 3
    assert np.all(results[0].white_c0 < 1)
    for result in results:
        assert validate_material_bundle_archive(archive_path=str(result.path))["material_count"] == 1
        assert np.all(result.attenuation > 0)
        assert np.all(result.attenuation <= ATTENUATION_MAX)
        stage = _read_stage_a(result.path)
        assert stage["meta"]["conversion"]["method"] == CONVERSION_ID
        assert stage["meta"]["conversion"]["color_scale"] == PHYSICAL_COLOR_SCALE_ID


def test_box_stage_a_preserves_colors_and_avoids_clipping_wall_under_superbright_white(tmp_path):
    fit, measurements = _inputs()
    white_anchor = [122.9, 122.8, 132.4]
    super_ref = {
        **fit["reference"],
        "anchors": {"W": white_anchor, "K": [0.0, 0.0, 0.0]},
        "source": {
            **fit["reference"].get("source", {}),
            "selected_record_ids": ["bare-white-confirmed"],
            "capture_history": [{
                "record_id": "bare-white-confirmed",
                "sample_role": "bare_backing",
                "backing": "W",
                "reflectance_percent_xyz": white_anchor,
                "capture_context": {
                    "reflectance_warning": {
                        "code": "box_bare_white_above_reference",
                        "reflectance_percent_xyz": white_anchor,
                    },
                },
            }],
        },
    }
    # Saturated cyan-blue (negative linear R), bright yellow (linear R > 1),
    # mid magenta, and highly opaque black (k > 100 legally allowed).
    materials = [
        ("White", super_ref["white"]),
        ("OpaqueBlack", {"kind": "black", "coefficients": [4.5, 4.5, 0.0, 0.95]}),
        ("BrightYellow", {"kind": "color", "coefficients": [2.2, -0.6, -6.0, -6.0, 1.2, 0.5, 0.4]}),
        ("CyanBlue", {"kind": "color", "coefficients": [-0.8, 0.05, 1.9, 3.0, 0.4, 0.2, 0.1]}),
        ("Magenta", {"kind": "color", "coefficients": [-0.5, 1.2, 1.0, -4.5, 2.0, 0.5, 0.65]}),
    ]
    super_ref["black"] = materials[1][1]
    archives = []
    for name, component in materials:
        saved = save_backed_gradient_material_archive(
            material_name=name, brand="SuperWhite", material_type="PLA", materials_dir=str(tmp_path / "box"),
            fit_payload={**fit, "reference": super_ref, "component": component}, measurement_payload=measurements,
        )
        archives.append(Path(saved.archive_path).parent)

    results = export_box_stage_a_packages(archives, tmp_path / "stage")
    by_name = {pkg.path.stem: (pkg, _read_stage_a(pkg.path)["parameters"]["channels"][0]) for pkg in results}

    # White backing keeps physical opacity (does not double k_B) and valid < 1 C0 metadata.
    w_pkg, w_ch = by_name["White"]
    assert np.all(w_pkg.white_c0 < 1.0)
    assert w_ch["k"][2] < 6.0

    # Opaque black with high attenuation (>= 190 mm^-1) is legally exported without truncation or rejection.
    _, k_ch = by_name["OpaqueBlack"]
    assert max(k_ch["k"]) >= 190.0
    assert min(k_ch["k"]) > 100.0

    # Saturated cyan-blue does not slam into 99.99 or ATTENUATION_MAX.
    _, b_ch = by_name["CyanBlue"]
    assert b_ch["k"][0] < 85.0
    assert b_ch["k"][0] > 5.0

    # Bright yellow stays bright yellow (not orange-shifted by a 20% green discount).
    _, y_ch = by_name["BrightYellow"]
    assert y_ch["E"][0] > 0.95
    assert y_ch["E"][1] > 0.65

    # Magenta keeps its hardware-calibrated brightness rather than getting discounted ~20%.
    _, m_ch = by_name["Magenta"]
    assert m_ch["E"][0] > 0.60
