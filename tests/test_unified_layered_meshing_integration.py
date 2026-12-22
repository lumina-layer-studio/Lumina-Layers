"""Integration contracts for the shared raster and native-Vector mesh cores."""

from __future__ import annotations

import numpy as np
import pytest
from shapely.geometry import box

import core.mesh_generators as mesh_generators
import core.vector_engine as vector_engine
from config import ModelingMode
from core.mesh_export_parts import get_mesh_export_part_ranges
from core.mesh_generators import get_mesher
from core.vector_engine import VectorProcessor


def _edge_incidence(mesh) -> np.ndarray:
    edges = np.sort(np.asarray(mesh.edges, dtype=np.int64), axis=1)
    _unique, counts = np.unique(edges, axis=0, return_counts=True)
    return counts


@pytest.mark.parametrize(
    "mode",
    [ModelingMode.PIXEL, ModelingMode.HIGH_FIDELITY, ModelingMode.VECTOR],
)
def test_raster_and_rasterized_svg_modes_share_exact_surface_builder(
    mode: ModelingMode,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    labels = np.full((2, 4, 5), -1, dtype=np.int16)
    labels[:, 1:3, 1:4] = 2
    calls: list[tuple[tuple[int, ...], int]] = []
    real_builder = mesh_generators.build_labeled_surface_mesh

    def recording_builder(volume, *, material_id, height_px, policy=None):
        calls.append((tuple(np.asarray(volume).shape), int(height_px)))
        return real_builder(
            volume,
            material_id=material_id,
            height_px=height_px,
            policy=policy,
        )

    monkeypatch.setattr(
        mesh_generators,
        "build_labeled_surface_mesh",
        recording_builder,
    )
    mesher = get_mesher(mode, disable_material_dilation=True)

    mesh = mesher.generate_mesh(labels, mat_id=2, height_px=4)

    assert mesh is not None
    assert calls == [((2, 4, 5), 4)]
    assert mesh.is_watertight
    assert np.all(_edge_incidence(mesh) == 2)
    assert float(mesh.volume) == pytest.approx(12.0)
    assert mesh.metadata["layered_mesh_stats"]["source_voxel_count"] == 12


def test_native_svg_runs_use_one_layered_constructor_per_material(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_geometries = [
        box(0.0, 0.0, 10.0, 10.0),
        box(10.0, 0.0, 20.0, 10.0),
        box(30.0, 0.0, 35.0, 5.0),
    ]
    calls = 0
    real_builder = vector_engine.build_vector_layered_volume

    def recording_builder(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_builder(*args, **kwargs)

    monkeypatch.setattr(
        vector_engine,
        "build_vector_layered_volume",
        recording_builder,
    )

    by_slot = VectorProcessor._run_length_extrude(
        matched_shapes=[
            {"geometry": geometry, "recipe": [0, 0]}
            for geometry in source_geometries
        ],
        num_layers=2,
        layer_h=0.08,
        num_channels=1,
        slot_names=["White"],
        scale_factor=1.0,
    )

    mesh = by_slot["White"]["meshes"][0]
    assert calls == 1
    assert len(by_slot["White"]["meshes"]) == 1
    assert len(mesh.split(only_watertight=False)) == 2
    assert get_mesh_export_part_ranges(mesh) == ()
    assert mesh.is_watertight
    assert np.all(_edge_incidence(mesh) == 2)
    assert float(mesh.volume) == pytest.approx(225.0 * 0.16)


def test_native_svg_relief_uses_one_canonical_volume_per_output_material(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    real_builder = vector_engine.build_vector_layered_volume

    def recording_builder(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_builder(*args, **kwargs)

    monkeypatch.setattr(
        vector_engine,
        "build_vector_layered_volume",
        recording_builder,
    )
    by_slot = VectorProcessor._build_relief_meshes(
        matched_shapes=[
            {
                "geometry": box(0.0, 0.0, 10.0, 10.0),
                "recipe": [0, 0],
                "matched_rgb": (255, 0, 0),
            },
            {
                "geometry": box(10.0, 0.0, 20.0, 10.0),
                "recipe": [1, 1],
                "matched_rgb": (255, 255, 255),
            },
        ],
        num_layers=2,
        layer_h=0.08,
        num_channels=2,
        slot_names=["Red", "White"],
        scale_factor=1.0,
        backing_color_id=0,
        default_height_mm=1.0,
        height_mode="color",
        color_height_map={"#ff0000": 1.04, "#ffffff": 2.0},
        heightmap_path=None,
        heightmap_max_height=None,
        bbox=(0.0, 0.0, 20.0, 10.0),
    )

    board = by_slot["Board"]["meshes"][0]
    assert calls == len(by_slot) == 3
    assert len(by_slot["Board"]["meshes"]) == 1
    assert len(by_slot["Red"]["meshes"]) == 1
    assert len(by_slot["White"]["meshes"]) == 1
    assert board.is_watertight
    assert np.all(_edge_incidence(board) == 2)


def test_native_svg_relief_keeps_alternating_runs_in_one_material_object() -> None:
    by_slot = VectorProcessor._build_relief_meshes(
        matched_shapes=[
            {
                "geometry": box(0.0, 0.0, 10.0, 10.0),
                "recipe": [0, 1, 0],
                "matched_rgb": (255, 0, 0),
            }
        ],
        num_layers=3,
        layer_h=0.08,
        num_channels=2,
        slot_names=["Red", "White"],
        scale_factor=1.0,
        backing_color_id=1,
        default_height_mm=1.0,
        height_mode="color",
        color_height_map={"#ff0000": 1.04},
        heightmap_path=None,
        heightmap_max_height=None,
        bbox=(0.0, 0.0, 10.0, 10.0),
    )

    assert len(by_slot["Red"]["meshes"]) == 1
    assert len(by_slot["White"]["meshes"]) == 1
    assert get_mesh_export_part_ranges(by_slot["Red"]["meshes"][0]) == ()
    assert all(
        mesh.is_watertight
        for data in by_slot.values()
        for mesh in data["meshes"]
    )


@pytest.mark.slow
def test_native_photo_180mm_without_jit_matches_reference_3mf(tmp_path) -> None:
    """Exercise fresh workers and compare the geometry before and after export."""
    import re
    import subprocess
    import sys
    import textwrap
    from zipfile import ZipFile

    pytest.importorskip("lumina_kernels")
    script = textwrap.dedent("""
        import sys
        from pathlib import Path
        from dataclasses import astuple

        out = Path(sys.argv[1])
        engine = out.name
        if engine == "native":
            sys.modules["numba"] = sys.modules["llvmlite"] = None
        else:
            sys.modules["lumina_kernels"] = None

        import config
        config.TEMP_DIR = config.OUTPUT_DIR = config.MODELS_DIR = str(out)
        import cv2
        import numpy as np
        from PIL import Image
        from api.routers.converter.generation_params import build_generation_worker_params
        from api.schemas.converter import ConvertGenerateRequest
        from api.workers.converter_workers import worker_generate_model
        from core import layered_meshing as layered, mesh_generators, material_dynamic_solver as solver
        from core.mesh_export_parts import get_mesh_export_part_ranges
        from utils.stats import Stats

        Stats._file = str(out / "stats")
        assert layered.kernels.ENGINE == solver.kernels.ENGINE == engine
        def audited(labels, **kwargs):
            mesh = layered.build_labeled_surface_mesh(labels, **kwargs, policy=layered.LayeredMeshPolicy(True))
            if mesh is not None:
                assert mesh.is_watertight and mesh.is_winding_consistent
                assert mesh.volume == mesh.metadata["layered_mesh_stats"]["source_voxel_count"]
                np.savez(out / f"mesh-{kwargs['material_id']}.npz", vertices=mesh.vertices,
                         faces=mesh.faces, parts=[astuple(r) for r in get_mesh_export_part_ranges(mesh)],
                         volume=mesh.volume, stats=str(mesh.metadata))
            return mesh

        mesh_generators.build_labeled_surface_mesh = audited
        image = out / "photo.png"
        Image.open("test_images/photo.jpg").resize((1200, 1200), Image.Resampling.LANCZOS).save(image)
        lut = next(Path("tests/fixtures/frozen_assets/luts/4c").glob("*RYBW*"))
        req = ConvertGenerateRequest(lut_name=lut.stem, target_width_mm=180, quantize_colors=64,
                                     enable_cleanup=True, color_mode="4-Color (RYBW)",
                                     modeling_mode="high-fidelity", add_loop=False)
        cv2.setRNGSeed(42)
        params = build_generation_worker_params(req)
        params.update(target_width_mm=180, modeling_mode=config.ModelingMode.HIGH_FIDELITY)
        result = worker_generate_model(str(image), str(lut.resolve()), params)
        assert result["threemf_path"] and Path(result["glb_path"]).stat().st_size, result
        Path(result["threemf_path"]).rename(out / "model.3mf")

        colors = np.load(lut).reshape(-1, 3)
        catalog = solver.build_dynamic_candidate_catalog(colors, np.zeros((len(colors), 5), np.int32),
                                                         np.full(len(colors), 5, np.int16), 5)
        assert solver.search_dynamic_catalog_exact(colors[:256], catalog, 5, 5).engine == engine
        if engine == "native":
            assert sys.modules["numba"] is sys.modules["llvmlite"] is None
            assert "core._numba_kernels" not in sys.modules
    """)
    baseline, native = tmp_path / "numba", tmp_path / "native"
    for directory in (baseline, native):
        directory.mkdir()
        subprocess.run([sys.executable, "-c", script, str(directory)], check=True, timeout=300)
    meshes = sorted(p.name for p in baseline.glob("mesh-*.npz"))
    assert len(meshes) == 4 and meshes == sorted(p.name for p in native.glob("mesh-*.npz"))
    for name in meshes:
        with np.load(baseline / name) as expected, np.load(native / name) as actual:
            for field in expected.files:
                np.testing.assert_array_equal(actual[field], expected[field], strict=True)
    random_ids = re.compile(rb'p:UUID="[a-f0-9-]{36}"|model-[a-f0-9]{32}')
    with ZipFile(baseline / "model.3mf") as expected, ZipFile(native / "model.3mf") as actual:
        assert sorted(actual.namelist()) == sorted(expected.namelist())
        for name in expected.namelist():
            left, right = expected.read(name), actual.read(name)
            if name.endswith((".model", ".config")):
                left, right = random_ids.sub(b"", left), random_ids.sub(b"", right)
            if left != right:
                pytest.fail(f"3MF entry differs after normalizing generated IDs: {name}")
