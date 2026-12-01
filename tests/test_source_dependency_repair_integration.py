"""Run the printed repair with real uv and local wheels, without network access."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest


def test_uv_repair_ignores_foreign_project_environment(tmp_path):
    uv = shutil.which("uv") or str(Path(sys.executable).parent / "uv")
    if not Path(uv).is_file():
        pytest.skip("uv executable is required for offline repair integration")
    project = tmp_path / "project"
    project.mkdir()
    sources = []
    for name in ("repair_probe", "retained_dev", "retained_postgres"):
        wheel = project / f"{name}-0.1-py3-none-any.whl"
        dist = f"{name}-0.1.dist-info"
        with ZipFile(wheel, "w") as archive:
            archive.writestr(f"{name}/__init__.py", "ready = True\n")
            archive.writestr(f"{dist}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: 0.1\n")
            archive.writestr(f"{dist}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
            archive.writestr(f"{dist}/RECORD", "")
        sources.append(f'{name}={{path="{wheel.name}"}}')
    (project / "pyproject.toml").write_text(
        '[project]\nname="repair-test"\nversion="0.1"\nrequires-python=">=3.12"\ndependencies=["repair_probe"]\n'
        '[dependency-groups]\ndev=["retained_dev"]\npostgres=["retained_postgres"]\n'
        '[tool.uv]\npackage=false\ndefault-groups=[]\n[tool.uv.sources]\n' + "\n".join(sources), encoding="utf-8",
    )
    requirements = project / "requirements.txt"
    requirements.touch()
    env = {**os.environ, "UV_OFFLINE": "1", "UV_PYTHON_DOWNLOADS": "never", "UV_CACHE_DIR": str(tmp_path / "cache"),
           "PATH": str(Path(uv).parent) + os.pathsep + os.environ["PATH"]}
    env.pop("VIRTUAL_ENV", None)
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    def run(command):
        return subprocess.run(command, env=env, capture_output=True, text=True, check=True, timeout=60).stdout.strip()
    run([uv, "sync", "--project", str(project), "--python", str(Path(sys.executable).resolve()), "--group", "dev", "--group", "postgres"])
    python = project / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = Path(run([str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"]))
    (site / "repair_probe/__init__.py").unlink()
    other = tmp_path / "other-environment"
    env["UV_PROJECT_ENVIRONMENT"] = str(other)
    command = json.loads(run([str(python), "-c",
        "import sys,json; from pathlib import Path; sys.path.insert(0,sys.argv[1]); "
        "from scripts import source_dependencies as checker; checker.REQUIREMENTS=Path(sys.argv[2]); "
        "print(json.dumps(checker._repair_command(['repair_probe: damaged'])))",
        str(Path(__file__).resolve().parents[1]), str(requirements)]))
    run(command)
    assert (site / "repair_probe/__init__.py").is_file()
    assert not other.exists()
    assert run([str(python), "-c", "import repair_probe,retained_dev,retained_postgres; print(repair_probe.ready)"]) == "True"
