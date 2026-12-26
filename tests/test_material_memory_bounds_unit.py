"""Numerical fixtures were captured from be7544e33 using synthetic optics only."""
from pathlib import Path
import tracemalloc
from dataclasses import replace

import numpy as np
import pytest

from core import material_cache as cache_module
from core import material_color_solver as solver
from tests.test_material_cache_unit import SMALL_PALETTE, MEDIUM_PALETTE

FIXTURES = Path(__file__).parent / "fixtures" / "material_cache"


@pytest.mark.parametrize("count,layers", [(4, 10), (5, 10), (8, 7), (10, 7), (6, 9)])
def test_admission_keeps_practical_exhaustive_sizes(count, layers):
    cache_module.validate_exhaustive_cache_build(count, layers)


def test_byte_budget_rejects_before_allocating_affine_tables(monkeypatch):
    monkeypatch.setattr(cache_module, "EXHAUSTIVE_CACHE_BUILD_MAX_BYTES", 1024)
    monkeypatch.setattr(cache_module, "_enumerate_cumulative_affines", lambda *a: pytest.fail("allocated before admission"))
    with pytest.raises(ValueError, match="candidate runtime"):
        cache_module.build_material_solver_cache(SMALL_PALETTE, 5, .08)


def test_columnar_peak_does_not_scale_as_python_objects_per_recipe():
    tracemalloc.start()
    try:
        cache = cache_module.build_material_solver_cache(MEDIUM_PALETTE, 7, .08, grid_resolution=2048, mode="bucketed")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert cache.valid_cell_count > 70_000
    # Includes NumPy prediction/sort/output buffers. The old tuple + four small
    # ndarray representation consumes 75 MiB here; compact columns use 20 MiB.
    assert peak < (5 ** 7) * 512 + 2 * 1024**2


def test_equal_optics_keep_the_first_recipe_across_compaction(monkeypatch):
    palette = [SMALL_PALETTE[0], replace(SMALL_PALETTE[0], directory_name="other")]
    monkeypatch.setattr(cache_module, "_CHUNK_TARGET_BYTES", 1024)
    cache = cache_module.build_material_solver_cache(palette, 7, .08, mode="bucketed")
    assert np.all(cache.recipes == 0)


@pytest.mark.asyncio
async def test_cache_build_budget_is_held_until_arrays_are_saved(monkeypatch, tmp_path):
    import asyncio
    import json
    import threading
    from types import SimpleNamespace
    from api.routers import single_stage
    from tests.test_single_stage_pt2_canary_integration_unit import _solver_cache_metadata

    saving, release, second_build = threading.Event(), threading.Event(), threading.Event()
    builds = []
    path = tmp_path / "cache.npz"
    path.write_bytes(b"synthetic")
    monkeypatch.setattr(single_stage, "_load_palette_or_raise", lambda _: SMALL_PALETTE)
    def build(*args, **kwargs):
        builds.append(1)
        if len(builds) == 2:
            second_build.set()
        return SimpleNamespace(metadata=_solver_cache_metadata())
    def save(cache):
        saving.set()
        assert release.wait(3)
        return path
    monkeypatch.setattr(single_stage, "build_material_solver_cache", build)
    monkeypatch.setattr(single_stage, "save_material_solver_cache", save)
    async def request():
        return await single_stage.material_solver_cache_build(json.dumps(["a", "b", "c"]), 5, .08, "white", 64)
    first = asyncio.create_task(request())
    try:
        assert await asyncio.to_thread(saving.wait, 2)
        second = asyncio.create_task(request())
        assert not await asyncio.to_thread(second_build.wait, .1), "next build overlapped resident save buffers"
    finally:
        release.set()
        await first
        if "second" in locals():
            await second
    assert len(builds) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [10, 16])
async def test_api_rejects_astronomical_cache_before_loading_materials(monkeypatch, count):
    import json
    from fastapi import HTTPException
    from api.routers import single_stage
    monkeypatch.setattr(single_stage, "_load_palette_or_raise", lambda *a: pytest.fail("admission was late"))
    with pytest.raises(HTTPException) as failure:
        await single_stage.material_solver_cache_build(
            json.dumps([f"material-{i}" for i in range(count)]), 10, .08, "white", 64,
        )
    assert failure.value.status_code == 422
    assert "candidate runtime" in failure.value.detail


@pytest.mark.parametrize("count,layers", [(10, 10), (16, 10)])
@pytest.mark.parametrize("mode", ["auto", "bucketed", "exact"])
def test_exhaustive_admission_precedes_any_enumeration(monkeypatch, count, layers, mode):
    def forbidden(*args, **kwargs):
        pytest.fail("astronomical enumeration started before admission")
    monkeypatch.setattr(cache_module, "_enumerate_cumulative_affines", forbidden)
    with pytest.raises(ValueError, match="candidate runtime"):
        cache_module.build_material_solver_cache(
            [SMALL_PALETTE[i % 3] for i in range(count)], layers, .08, mode=mode,
        )


@pytest.mark.parametrize("count,layers,grid", [(3, 5, 8), (3, 7, 128), (5, 6, 2048)])
@pytest.mark.parametrize("chunk_bytes", [1024, 32 * 1024 * 1024])
def test_columnar_cache_exactly_preserves_legacy_rows(monkeypatch, count, layers, grid, chunk_bytes):
    monkeypatch.setattr(cache_module, "_CHUNK_TARGET_BYTES", chunk_bytes)
    cache = cache_module.build_material_solver_cache(
        SMALL_PALETTE if count == 3 else MEDIUM_PALETTE,
        layers, .08, grid_resolution=grid, mode="bucketed",
    )
    with np.load(FIXTURES / f"legacy-{count}-{layers}-{grid}.npz") as expected:
        for field in expected.files:
            actual = getattr(cache, field)
            assert actual.dtype == expected[field].dtype
            np.testing.assert_array_equal(actual, expected[field], err_msg=field)


@pytest.mark.parametrize("cutoff", [0., .5])
def test_mitm_small_workspace_preserves_every_recipe_and_tie(monkeypatch, cutoff):
    from itertools import product
    from core.color_science import srgb_to_cam16_ucs

    # The historical fixture uses CIE76. Reuse its inputs and independently
    # enumerate the retained recipes in saturated-first, top-major order.
    with np.load(FIXTURES / f"mitm-{cutoff}.npz") as fixture:
        targets = fixture["targets"]
    depth, top = solver._pick_mitm_split(6, len(SMALL_PALETTE))
    slots = range(len(SMALL_PALETTE))
    alpha = solver._compute_material_affines(SMALL_PALETTE, .08).a
    saturated, active = [], []
    for suffix in product(slots, repeat=top):
        if np.prod(alpha[list(suffix)], axis=0).max() < cutoff:
            saturated.append((0,) * depth + suffix)
        else:
            active.extend(prefix + suffix for prefix in product(slots, repeat=depth))
    recipes = np.array(saturated + active, np.int32)
    rgb = solver.linear_to_srgb_uint8(
        solver.forward_batch_model(recipes, SMALL_PALETTE, .08, np.ones(3))
    )
    distances = np.linalg.norm(
        srgb_to_cam16_ucs(targets)[:, None] - srgb_to_cam16_ucs(rgb), axis=2
    )
    best = np.argmin(distances, axis=1)
    budget = 8192
    monkeypatch.setattr(solver, "MITM_WORKSPACE_BYTES", budget)
    norm = np.linalg.norm
    observed = []
    def bounded_norm(values, *args, **kwargs):
        if values.ndim >= 3:
            observed.append(values.nbytes)
            assert values.nbytes * 3 <= budget, "unbounded target/candidate broadcast"
        return norm(values, *args, **kwargs)
    monkeypatch.setattr(np.linalg, "norm", bounded_norm)
    actual = solver.solve_image_colors_optimal(
        targets, SMALL_PALETTE, 6, .08, alpha_cutoff=cutoff,
    )
    np.testing.assert_array_equal(actual[0], rgb[best])
    np.testing.assert_array_equal(actual[1], recipes[best])
    np.testing.assert_allclose(actual[2], distances.min(axis=1), atol=1e-12)
    assert observed
