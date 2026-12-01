"""Keep the locked uv install compatible with the existing pip entry points."""

import tomllib
from pathlib import Path

from packaging.requirements import Requirement


ROOT = Path(__file__).resolve().parents[1]


def _requirements(path: str) -> set[Requirement]:
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    return {
        Requirement(item)
        for line in lines
        if (item := line.split("#", 1)[0].strip()) and not item.startswith("-")
    }


def test_uv_dependency_manifest_matches_pip_requirements() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    groups = project["dependency-groups"]
    assert set(map(Requirement, project["project"]["dependencies"])) == _requirements(
        "requirements.txt"
    )
    assert set(map(Requirement, groups["dev"])) == _requirements(
        "requirements-dev.txt"
    ) | _requirements("core/requirements-glb-v2.txt")
    assert set(map(Requirement, groups["postgres"])) == _requirements(
        "api/requirements-postgres.txt"
    )
    wheel_only = next(
        line.partition("=")[2].split(",")
        for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.startswith("--only-binary=")
    )
    assert set(project["tool"]["uv"]["no-build-package"]) == set(wheel_only)
