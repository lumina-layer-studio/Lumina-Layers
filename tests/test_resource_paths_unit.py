from pathlib import Path
from types import SimpleNamespace

import pytest

from config import get_asset_path
from core import resource_paths
from core.resource_paths import resource_path, seed_path
from core.resource_seed import verify_seed_release


def test_business_root_and_cwd_are_not_assets(monkeypatch, tmp_path):
    internal = tmp_path / "backend/_internal"
    internal.mkdir(parents=True)
    monkeypatch.setattr(resource_paths, "sys", SimpleNamespace(_MEIPASS=str(internal)))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets/a").touch()
    with pytest.raises(FileNotFoundError):
        get_asset_path("a")
    assert resource_path("machine_registry") == internal / "machine_registry"
    with pytest.raises(ValueError):
        resource_path("../a")
    (internal / "assets").mkdir()
    (internal / "assets/a").touch()
    assert Path(get_asset_path("a")) == internal / "assets/a"


def test_split_offline_seeds_require_paired_descriptor(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMINA_OFFLINE_RESOURCES_DIR", str(tmp_path))
    seed = seed_path("materials")
    assert seed == tmp_path / "materials/lumina-materials-seed.zip"
    seed.parent.mkdir()
    seed.touch()
    with pytest.raises(ValueError, match="descriptor"):
        verify_seed_release(seed, "materials")
    monkeypatch.setenv("LUMINA_MATERIALS_SEED_PATH", "relative.zip")
    with pytest.raises(ValueError):
        seed_path("materials")
