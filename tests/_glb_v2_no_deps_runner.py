"""Exercise GLB V2 without the legacy package, then force a real V1 fallback."""

from pathlib import Path
import sys

import numpy as np


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.modules["rasterio"] = None
    from core.pipeline import s11_glb_preview as s11

    mask = np.eye(3, dtype=bool)
    rgba = np.array([255, 0, 0, 255], dtype=np.uint8)
    assert s11._v2_available()
    mesh = s11._build_color_extruded_mesh_v2(mask, 3, 2, rgba)
    assert mesh is not None and np.isclose(mesh.volume, 6)

    # Simulate a broken V2 installation independently of the legacy package.
    sys.modules["manifold3d"] = None
    s11._get_v2_mesh_kernel_modules.cache_clear()
    s11._V2_IMPORT_OK = None
    assert not s11._v2_available()
    fallback = s11._build_color_extruded_mesh(mask, 3, 2, rgba)
    assert fallback is not None and np.isclose(fallback.volume, mesh.volume)


if __name__ == "__main__":
    main()
