"""Keep uv groups, includes, and binary policy aligned with pip's source installs."""

import re
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


ROOT = Path(__file__).resolve().parents[1]


def read_pip_manifest(path: Path, includes: set[Path], wheel_only: set[str]) -> set[Requirement]:
    """Read the subset of pip syntax supported by this project's uv manifest."""
    requirements: set[Requirement] = set()
    for raw in re.sub(r"\\\r?\n", "", path.read_text(encoding="utf-8")).splitlines():
        line = re.sub(r"(?:^|\s+)#.*", "", raw).strip()
        if not line:
            continue
        if match := re.fullmatch(r"(?:-r\s*|--requirement(?:=|\s+))(.+)", line):
            include = (path.parent / match[1]).resolve()
            assert include not in includes, f"Duplicate or cyclic pip include: {include}"
            includes.add(include)
            requirements.update(read_pip_manifest(include, includes, wheel_only))
        elif match := re.fullmatch(r"--only-binary(?:=|\s+)(.+)", line):
            for package in match[1].split(","):
                name = package.strip()
                assert re.fullmatch(r"[\w.-]+", name), f"Unsupported binary policy: {line}"
                wheel_only.add(canonicalize_name(name))
        else:
            assert not line.startswith("-"), f"Unsupported pip directive in {path}: {line}"
            requirements.add(Requirement(line))
    return requirements


def test_uv_dependency_manifest_matches_pip_requirements() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    runtime = set(map(Requirement, project["project"]["dependencies"]))
    groups = project["dependency-groups"]
    uv = project["tool"]["uv"]
    assert uv["default-groups"] == []
    assert runtime.isdisjoint(map(Requirement, groups["dev"]))
    wheel_only: set[str] = set()
    for path, expected, include_paths in (
        ("requirements.txt", runtime, set()),
        ("requirements-dev.txt", runtime | set(map(Requirement, groups["dev"])),
         {"requirements.txt", "core/requirements-glb-v2.txt"}),
        ("api/requirements-postgres.txt", set(map(Requirement, groups["postgres"])), set()),
    ):
        includes: set[Path] = set()
        assert read_pip_manifest(ROOT / path, includes, wheel_only) == expected
        assert includes == {ROOT / name for name in include_paths}
    assert set(map(canonicalize_name, uv["no-build-package"])) == wheel_only


def test_pip_directives_are_applied_across_includes(tmp_path: Path) -> None:
    parent, child = tmp_path / "parent.txt", tmp_path / "child.txt"
    parent.write_text("-r child.txt\n--only-binary=A_pkg\n", encoding="utf-8")
    child.write_text("--only-binary b, c\nexample @ https://example.com/x#sha256=123\n", encoding="utf-8")
    binaries: set[str] = set()
    assert read_pip_manifest(parent, set(), binaries) == {Requirement("example @ https://example.com/x#sha256=123")}
    assert binaries == {"a-pkg", "b", "c"}
    child.write_text("-c constraints.txt\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="Unsupported pip directive"):
        read_pip_manifest(parent, set(), binaries)
