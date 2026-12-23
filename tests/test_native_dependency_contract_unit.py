"""The single version contract for native runtime dependencies.

Pinned versions live in requirements.txt and scripts/fatcat_packaging_contract.py
(Fat Cat, its writer and its packaged native slicer targets). This file checks
that those sources agree with each other and with the installed runtime.
Behavioural tests read versions from these sources instead of repeating them.
"""

from __future__ import annotations

from importlib import metadata
from pathlib import Path
import re
from types import SimpleNamespace

import pytest
from packaging.requirements import Requirement

from fatcat_native_source_fixtures import NATIVE_SOURCE_VERSIONS, NATIVE_TARGET_FILES
from scripts.fatcat_packaging_contract import (
    FATCAT_DISTRIBUTION, FATCAT_MODULE, FATCAT_VERSION,
    FATCAT_WRITER_DISTRIBUTION, FATCAT_WRITER_VERSION,
    FATCAT_REQUIRED_ENTRY_POINTS, FATCAT_REQUIRED_DATA_FILES,
    FATCAT_REPOSITORY, FATCAT_SOURCE_COMMIT, FATCAT_WRITER_REPOSITORY,
    FATCAT_WRITER_SOURCE_COMMIT,
)


ROOT = Path(__file__).resolve().parents[1]


def _requirement(distribution: str) -> Requirement:
    matches = [
        Requirement(line.strip())
        for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith(("#", "-"))
        and Requirement(line.strip()).name.lower() == distribution
    ]
    assert len(matches) == 1, f"requirements.txt must declare {distribution} exactly once"
    return matches[0]


def _neroued_requirement() -> Requirement:
    return _requirement("neroued-3mf")


def _pinned_version(distribution: str) -> str:
    specifiers = list(_requirement(distribution).specifier)
    assert len(specifiers) == 1 and specifiers[0].operator == "==", (
        f"{distribution} must be pinned with a single == specifier"
    )
    return specifiers[0].version


def test_neroued_requirement_selects_official_production_path_release() -> None:
    requirement = _neroued_requirement()

    assert str(requirement.specifier) == f"=={FATCAT_WRITER_VERSION}"
    assert requirement.marker is None
    assert "0.3.99" not in requirement.specifier
    assert "0.6.0" not in requirement.specifier


def test_native_requirement_pins_the_public_sdk_without_a_python_marker() -> None:
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    requirement = next(
        Requirement(line.strip())
        for line in requirements.splitlines()
        if line.strip().startswith(FATCAT_DISTRIBUTION)
    )

    assert str(requirement.specifier) == f"=={FATCAT_VERSION}"
    assert requirement.marker is None
    assert requirement.url is None
    assert FATCAT_REPOSITORY in requirements
    assert FATCAT_SOURCE_COMMIT in requirements


def test_fatcat_build_contract_uses_public_root_and_writer_source() -> None:
    build_script = (ROOT / "scripts" / "build_3mf_native_wheels.py").read_text(
        encoding="utf-8",
    )

    assert FATCAT_REPOSITORY == "https://github.com/MOVIBALE/fatcat-metadata"
    assert len(FATCAT_SOURCE_COMMIT) == 40
    assert len(FATCAT_WRITER_SOURCE_COMMIT) == 40
    assert FATCAT_WRITER_REPOSITORY == "https://github.com/Neroued/neroued_3mf.git"
    assert 'fatcat_root / "pyproject.toml"' in build_script
    assert '"source_commit": writer_commit' in build_script
    assert '"project_root": "."' in build_script
    assert 'fatcat_root / "cpp"' not in build_script


@pytest.mark.parametrize(
    "missing_target", [NATIVE_TARGET_FILES["BambuStudio"], NATIVE_TARGET_FILES["OrcaSlicer"]],
)
def test_shared_fatcat_packaging_contract_rejects_missing_target_data(
    monkeypatch,
    tmp_path: Path,
    missing_target: str,
) -> None:
    from scripts.fatcat_packaging_contract import validate_fatcat_packaging_contract

    module_path = tmp_path / "site-packages" / f"{FATCAT_MODULE}.py"
    data_root = module_path.parent / "fatcat_metadata_data"
    for relative_path in FATCAT_REQUIRED_DATA_FILES:
        path = data_root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8")
    (data_root / "translations" / "targets" / missing_target).unlink()
    fatcat = SimpleNamespace(
        __file__=str(module_path),
        **{name: lambda *_args: None for name in FATCAT_REQUIRED_ENTRY_POINTS},
    )
    writer = SimpleNamespace()
    versions = {
        FATCAT_DISTRIBUTION: FATCAT_VERSION,
        FATCAT_WRITER_DISTRIBUTION: FATCAT_WRITER_VERSION,
    }
    monkeypatch.setattr(metadata, "version", versions.__getitem__)

    with pytest.raises(FileNotFoundError, match=missing_target):
        validate_fatcat_packaging_contract(fatcat, writer)


def test_installed_neroued_exposes_explicit_zero_copy_mesh_view() -> None:
    import neroued_3mf

    assert metadata.version("neroued-3mf") == FATCAT_WRITER_VERSION
    assert callable(
        getattr(
            neroued_3mf.DocumentBuilder(),
            "add_mesh_object_zero_copy",
            None,
        )
    )


def test_installed_fatcat_includes_its_adapter_interfaces_and_native_data() -> None:
    import fatcat_metadata
    import fatcat_metadata_neroued
    import neroued_3mf
    from scripts.fatcat_packaging_contract import validate_fatcat_packaging_contract

    validate_fatcat_packaging_contract(fatcat_metadata, neroued_3mf)
    assert fatcat_metadata.__source_revision__ == FATCAT_SOURCE_COMMIT
    assert callable(fatcat_metadata_neroued.apply_root_model_metadata)
    assert callable(fatcat_metadata_neroued.apply_metadata_components)


def test_installed_fatcat_publishes_exactly_the_packaged_native_targets() -> None:
    import fatcat_metadata

    targets = fatcat_metadata.list_targets()["targets"]
    assert {row["slicer_id"]: row["application_version"] for row in targets} == NATIVE_SOURCE_VERSIONS


def _svg_core_ci_revision() -> str:
    workflow = (ROOT / ".github" / "workflows" / "native-svg-core.yml").read_text(encoding="utf-8")
    revisions = set(re.findall(r"^\s*ref: ([0-9a-f]{40})\s*$", workflow, flags=re.MULTILINE))
    assert len(revisions) == 1, "native-svg-core.yml must check out one svg-core release revision"
    return revisions.pop()


def test_svg_core_is_pinned_once_and_ci_tests_the_same_release() -> None:
    version = _pinned_version("lumina-svg-core")
    revision = _svg_core_ci_revision()
    workflow = (ROOT / ".github" / "workflows" / "native-svg-core.yml").read_text(encoding="utf-8")

    assert _requirement("lumina-svg-core").marker is None
    assert f'lumina_svg_core.__version__ == "{version}"' in workflow
    assert f'lumina_svg_core.__source_revision__ == "{revision}"' in workflow


def test_installed_svg_core_is_the_pinned_clean_release() -> None:
    import lumina_svg_core

    assert lumina_svg_core.__version__ == _pinned_version("lumina-svg-core")
    assert lumina_svg_core.__source_revision__ == _svg_core_ci_revision()
    assert lumina_svg_core.__source_dirty__ is False
    assert lumina_svg_core.RESULT_SCHEMA_VERSION == 4


def _lumina_kernels_ci_revision() -> str:
    workflow = (ROOT / ".github" / "workflows" / "native-lumina-kernels.yml").read_text(encoding="utf-8")
    revisions = set(re.findall(r"^\s*ref: ([0-9a-f]{40})\s*$", workflow, flags=re.MULTILINE))
    assert len(revisions) == 1, "native-lumina-kernels.yml must check out one kernels release revision"
    return revisions.pop()


def test_lumina_kernels_is_pinned_once_and_ci_tests_the_same_release() -> None:
    version = _pinned_version("lumina-kernels")
    revision = _lumina_kernels_ci_revision()
    workflow = (ROOT / ".github" / "workflows" / "native-lumina-kernels.yml").read_text(encoding="utf-8")
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")

    assert version == "0.1.1"
    assert _requirement("lumina-kernels").marker is None
    assert revision == "5e468ff9632abb9c3572e7bc9a2600d03dc682d9"
    assert "https://github.com/MOVIBALE/lumina-kernels" in requirements
    assert f"Required kernels source: {revision}" in requirements
    assert f'metadata.version("lumina-kernels") == "{version}"' in workflow
    for path in ("requirements.txt", "requirements-dev.txt", "core/requirements-glb-v2.txt", "pyproject.toml"):
        assert "rasterio" not in (ROOT / path).read_text(encoding="utf-8").lower()
    assert "numba" not in requirements
    assert f'lumina_kernels.ENGINE == "native"' in workflow
    assert "importlib.util.find_spec(\"numba\") is None" in workflow
    assert "importlib.util.find_spec(\"llvmlite\") is None" in workflow


def test_installed_lumina_kernels_is_the_pinned_native_release() -> None:
    import importlib.util

    import lumina_kernels

    assert lumina_kernels.ENGINE == "native"
    assert metadata.version("lumina-kernels") == _pinned_version("lumina-kernels")
    assert importlib.util.find_spec("rasterio") is None
    assert importlib.util.find_spec("numba") is None
    assert importlib.util.find_spec("llvmlite") is None
