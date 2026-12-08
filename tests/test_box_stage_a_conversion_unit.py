from pathlib import Path

import numpy as np

from core.backed_gradient_archive import save_backed_gradient_material_archive
from core.box_stage_a_conversion import export_box_stage_a_packages
from core.single_stage.material_package import validate_material_bundle_archive
from tests.test_backed_gradient_archive_unit import _inputs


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
        assert np.all(result.attenuation < 100)
