"""Shared CAM16-UCS lightness bounds across raster and vector workflows."""

from pathlib import Path
import zipfile

import numpy as np
import pytest
from PIL import Image

from config import ModelingMode, PrinterConfig
from core.color_science import srgb_to_cam16_ucs
from core.image_processing import LuminaImageProcessor
from core.material_color_solver import MaterialParams, predict_material_recipe_srgb
from core.pipeline import material_dynamic_layers, vector_branch
from core.pipeline.p03_core_processing import _run_material_archive_branch
from core.vector_engine import VectorAnalysis, VectorProcessor


def _materials() -> list[MaterialParams]:
    return [
        MaterialParams(
            name=name, directory_name=name, E=np.zeros(3), k=np.full(3, k),
            C0_white=np.ones(3), estimated_rgb=np.full(3, 128, np.uint8),
        )
        for name, k in (("Dark", 8.0), ("Light", 0.9))
    ]


def _lut(tmp_path: Path) -> str:
    path = tmp_path / "gray.npy"
    np.save(path, np.linspace(55, 180, 32, dtype=np.uint8)[:, None].repeat(3, axis=1))
    return str(path)


def _raster(tmp_path: Path) -> str:
    path = tmp_path / "pixels.png"
    Image.fromarray(np.array([[[0, 0, 0, 255], [255, 255, 255, 255]]], np.uint8)).save(path)
    return str(path)


def test_lut_raster_uses_ucs_bounds(tmp_path: Path) -> None:
    processor = LuminaImageProcessor(_lut(tmp_path), "BW", auto_dynamic_range=True)
    result = processor.process_image(_raster(tmp_path), 2 * PrinterConfig.NOZZLE_WIDTH, ModelingMode.PIXEL, 8)
    np.testing.assert_array_equal(result["quantized_image"][0], [[55] * 3, [180] * 3])


def _echo_solver(*, unique_colors: np.ndarray, max_layer_count: int, **kwargs) -> tuple:
    recipes = np.zeros((len(unique_colors), max_layer_count), dtype=np.int32)
    info = {"enabled": True, "max_layer_count": max_layer_count, "colors": []}
    return unique_colors.copy(), recipes, np.zeros(len(unique_colors)), info, {}


class _EchoCache:

    def lookup(self, pixels: np.ndarray, materials: list) -> tuple:
        return _echo_solver(unique_colors=pixels, max_layer_count=5)[:3]


def _bounds(materials: list[MaterialParams], depth: int) -> np.ndarray:
    samples = [predict_material_recipe_srgb(np.full(depth, i), materials, 0.08)
               for i in range(len(materials))]
    return srgb_to_cam16_ucs(np.stack(samples))[:, 0]


@pytest.mark.parametrize("mode", ["cold", "warm", "dynamic"])
def test_material_raster_uses_pure_stacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    cache = _EchoCache()
    monkeypatch.setattr(
        "core.material_lut_provider.load_solver_cache",
        lambda **kw: (cache if mode == "warm" else None, 64),
    )
    monkeypatch.setattr("core.material_lut_provider.load_solver_runtime", lambda **kw: (cache, 64))
    monkeypatch.setattr(material_dynamic_layers, "_solve_dynamic_material_targets", _echo_solver)
    materials = _materials()
    result = _run_material_archive_branch({
        "image_path": _raster(tmp_path), "target_width_mm": 0.2,
        "modeling_mode": ModelingMode.PIXEL, "quantize_colors": 8,
        "_material_params": materials, "color_layers": 5, "layer_height_mm": 0.08,
        "material_dynamic_layer_count_enabled": mode == "dynamic", "material_max_layer_count": 7,
        "material_source": "material_archive", "auto_dynamic_range": True, "enable_cleanup": False,
    })
    assert not result.get("error")
    actual = srgb_to_cam16_ucs(result["quantized_image"])[0, :, 0]
    np.testing.assert_allclose(actual, _bounds(materials, 7 if mode == "dynamic" else 5), atol=0.35)


def _svg_ctx(tmp_path: Path) -> dict:
    svg = tmp_path / "fills.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="30" height="10">'
        '<rect width="10" height="10" fill="#000000"/>'
        '<rect x="10" width="10" height="10" fill="#333333"/>'
        '<rect x="20" width="10" height="10" fill="#ffffff"/></svg>', encoding="utf-8",
    )
    return {
        "image_path": str(svg), "target_width_mm": 30.0, "actual_lut_path": _lut(tmp_path),
        "modeling_mode": ModelingMode.VECTOR, "color_mode": "BW",
        "spacer_thick": 1.2, "structure_mode": "Single-sided", "auto_dynamic_range": True,
    }


def test_lut_vector_preview_export_and_tiles_share_queries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.workers.converter_workers import worker_generate_large_format_svg_native

    ctx = _svg_ctx(tmp_path)
    parse_cache = {}
    monkeypatch.setattr("core.vector_engine._VECTOR_PARSE_CLIP_CACHE", parse_cache)
    analyses = []
    original = VectorProcessor.analyze_svg

    class Analyzed(Exception):
        pass

    def capture(self: VectorProcessor, **kwargs) -> VectorAnalysis:
        analysis = original(self, **kwargs)
        analyses.append(analysis)
        return analysis

    monkeypatch.setattr(VectorProcessor, "analyze_svg", capture)
    preview = vector_branch._run_vector_preview_branch(ctx.copy())
    assert not preview.get("error"), preview.get("error")
    monkeypatch.setattr("config.MODELS_DIR", str(tmp_path))
    export = vector_branch._run_vector_branch(ctx.copy())
    assert not export.get("error"), export.get("error")
    assert zipfile.is_zipfile(export["result_tuple"][0])

    def stop_before_tiling(*args, **kwargs) -> None:
        raise Analyzed

    monkeypatch.setattr("core.vector_large_format.slice_vector_analysis_into_tiles", stop_before_tiling)
    with pytest.raises(Analyzed):
        worker_generate_large_format_svg_native(
            ctx["image_path"], ctx["actual_lut_path"],
            dict(ctx, total_width_mm=30, total_height_mm=10, tile_width_mm=15, tile_height_mm=10),
        )
    records = [
        sorted((s["color"], s["match_color"], s["matched_rgb"], s["recipe"])
               for s in analysis.matched_shapes)
        for analysis in analyses
    ]
    assert records[0] == records[1] == records[2]
    assert records[0][0][1] == (55,) * 3
    assert records[0][-1][1] == (180,) * 3
    assert len(parse_cache) == 1
    for entry in parse_cache.values():
        assert all("match_color" not in s for s in entry["clipped_shapes"])
    processor = vector_branch._build_vector_processor(
        dict(ctx, auto_dynamic_range=False), fallback_color_mode="BW"
    )
    pristine = original(processor, ctx["image_path"], 30)
    assert all(s["match_color"] == s["color"] for s in pristine.matched_shapes)
    processor.auto_dynamic_range = True
    edits = [{"quantized_hex": "#333333", "replacement_hex": "#ffffff"}]
    replay = original(processor, ctx["image_path"], 30, color_replacements=edits)
    mid = next(s for s in replay.matched_shapes if s["color"] == (51,) * 3)
    assert mid["matched_rgb"] == (180,) * 3
    assert edits == [{"quantized_hex": "#333333", "replacement_hex": "#ffffff"}]


def test_fixed_material_vector_solves_compressed_queries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("core.material_lut_provider.load_solver_runtime", lambda **kw: (_EchoCache(), 64))
    ctx = _svg_ctx(tmp_path)
    materials = _materials()
    ctx.update(
        material_source="material_archive", _material_params=materials, color_layers=5,
        layer_height_mm=0.08, slot_names=["Dark", "Light"], color_conf={"name": "Material"},
    )
    processor = vector_branch._build_vector_processor(ctx, fallback_color_mode="Material Archive")
    assert not processor.img_processor.lut_rgb.size
    analysis = processor.analyze_svg(ctx["image_path"], 30)
    matched = np.array(sorted(s["matched_rgb"] for s in analysis.matched_shapes), np.uint8)
    np.testing.assert_allclose(srgb_to_cam16_ucs(matched)[[0, -1], 0], _bounds(materials, 5), atol=0.35)
    assert all(s["match_color"] == s["matched_rgb"] for s in analysis.matched_shapes)


def test_fixed_vector_replacement_is_an_exact_uncompressed_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core.material_lut_provider import load_solver_runtime

    ctx = _svg_ctx(tmp_path)
    svg = Path(ctx["image_path"])
    svg.write_text(svg.read_text(encoding="utf-8").replace("#333333", "#aaaaaa"), encoding="utf-8")
    materials = _materials()
    runtime, grid = load_solver_runtime(materials, 5, 0.08, cache_root=tmp_path)
    monkeypatch.setattr("core.material_lut_provider.load_solver_runtime", lambda **kw: (runtime, grid))
    monkeypatch.setattr("config.MODELS_DIR", str(tmp_path))
    edits = [{"quantized_hex": "#ffffff", "replacement_hex": "#aaaaaa"}]
    ctx.update(
        material_source="material_archive", _material_params=materials, color_layers=5,
        layer_height_mm=0.08, slot_names=["Dark", "Light"], color_conf={"name": "Material"},
        preview_colors={0: [20, 20, 20, 255], 1: [230, 230, 230, 255]},
        replacement_regions=edits,
    )
    expected_rgb, expected_stack, _ = runtime.lookup(np.array([[170] * 3], np.uint8), materials)
    expected = tuple(expected_rgb[0]), expected_stack[0, ::-1].tolist()
    records = []
    original = VectorProcessor.analyze_svg

    def capture(self: VectorProcessor, *args, **kwargs) -> VectorAnalysis:
        analysis = original(self, *args, **kwargs)
        if self.auto_dynamic_range:
            white = next(s for s in analysis.matched_shapes if s["color"] == (255,) * 3)
            records.append((white["matched_rgb"], white["recipe"]))
            assert white["original_recipe"] != white["recipe"]
            assert self.img_processor.exact_lut_index_for_rgb((170,) * 3) == white["lut_idx"]
        return analysis

    monkeypatch.setattr(VectorProcessor, "analyze_svg", capture)
    processor = vector_branch._build_vector_processor(ctx, fallback_color_mode="Material Archive")
    processor.auto_dynamic_range = False
    processor.analyze_svg(str(svg), 30)
    processor.auto_dynamic_range = True
    processor.analyze_svg(str(svg), 30, color_replacements=edits)
    preview = vector_branch._run_vector_preview_branch(ctx.copy())
    assert not preview.get("error"), preview.get("error")
    export = vector_branch._run_vector_branch(ctx.copy())
    assert not export.get("error"), export.get("error")
    assert zipfile.is_zipfile(export["result_tuple"][0])
    assert records == [expected] * 3
    assert edits == [{"quantized_hex": "#ffffff", "replacement_hex": "#aaaaaa"}]


def test_material_vector_projects_edits_after_one_compression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def solve(**kwargs) -> tuple:
        calls.append(kwargs["unique_colors"].copy())
        return _echo_solver(**kwargs)

    monkeypatch.setattr(material_dynamic_layers, "solve_dynamic_material_targets", solve)
    ctx = _svg_ctx(tmp_path)
    materials = _materials()
    ctx.update(
        material_source="material_archive", _material_params=materials,
        material_dynamic_layer_count_enabled=True, material_max_layer_count=7,
        layer_height_mm=0.08, slot_names=["Dark", "Light"], color_conf={"name": "Material"},
    )
    processor = vector_branch._build_vector_processor(ctx, fallback_color_mode="Material Archive")
    assert not processor.img_processor.lut_rgb.size
    for _ in range(2):
        analysis = processor.analyze_svg(
            ctx["image_path"], 30,
            color_replacements=[{"quantized_hex": "#000000", "replacement_hex": "#010203"}],
        )
        assert all("match_color" not in s for s in analysis.clipped_shapes)
        by_source = {s["color"]: s["match_color"] for s in analysis.matched_shapes}
        assert by_source[(0, 0, 0)] == (1, 2, 3)
    assert len(calls) == 4
    np.testing.assert_allclose(srgb_to_cam16_ucs(calls[0])[[0, -1], 0], _bounds(materials, 7), atol=0.35)
    np.testing.assert_array_equal(calls[0][1:], calls[1][1:])
    np.testing.assert_array_equal(calls[0], calls[2])
    np.testing.assert_array_equal(calls[1], calls[3])
