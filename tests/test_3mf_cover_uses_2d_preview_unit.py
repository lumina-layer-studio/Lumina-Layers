"""Behavior tests verifying 3MF exports and library extraction use Lumina's 2D preview."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

import numpy as np
from PIL import Image
import trimesh

from config import ModelingMode
from core.library.metadata import extract_artifact_metadata
from core.pipeline import coordinator, s09_export_3mf
from utils.bambu_3mf_cover import (
    CoverThumbnailBuilder,
    build_preview_cover_image,
    resolve_export_cover_source,
)


def _png_bytes(rgb: tuple[int, int, int], size: tuple[int, int] = (32, 32)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, rgb).save(buf, format="PNG")
    return buf.getvalue()


def test_build_preview_cover_image_preserves_cutout_transparency_and_bounds() -> None:
    matched = np.zeros((20, 20, 3), dtype=np.uint8)
    matched[:, :] = (28, 120, 230)
    mask = np.zeros((20, 20), dtype=bool)
    mask[5:15, 5:15] = True

    cover = build_preview_cover_image(matched, mask, max_edge=16)
    assert cover is not None
    assert cover.mode == "RGBA"
    assert max(cover.size) <= 16

    bundle = CoverThumbnailBuilder().build(cover)
    assert not bundle.is_placeholder
    mid = Image.open(BytesIO(bundle.thumbnail_middle)).convert("RGB")
    # Center comes from matched_rgb (blue), corner stays white letterbox/cutout.
    center = mid.getpixel((mid.width // 2, mid.height // 2))
    corner = mid.getpixel((2, 2))
    assert center[2] > 200 and center[0] < 60
    assert corner == (255, 255, 255)


def test_resolve_export_cover_source_prefers_2d_preview_and_honors_overrides(tmp_path: Path) -> None:
    raw_img = str(tmp_path / "raw.png")
    custom_img = str(tmp_path / "custom.png")
    matched = np.full((12, 12, 3), (20, 180, 90), dtype=np.uint8)

    # Default converter.py mirrors cover_source_path = image_path; 2D preview must win.
    resolved = resolve_export_cover_source(
        {"image_path": raw_img, "cover_source_path": raw_img, "matched_rgb": matched}
    )
    assert isinstance(resolved, Image.Image)
    assert resolved.getpixel((6, 6))[:3] == (20, 180, 90)

    # Explicit custom cover_source_path different from image_path stays respected.
    assert resolve_export_cover_source(
        {"image_path": raw_img, "cover_source_path": custom_img, "matched_rgb": matched}
    ) == custom_img

    # Puzzle piece exports stay silent None.
    assert resolve_export_cover_source(
        {"image_path": raw_img, "matched_rgb": matched}, piece_path=str(tmp_path / "piece.3mf")
    ) is None

    # Fallback when matched_rgb is absent.
    assert resolve_export_cover_source({"image_path": raw_img}) == raw_img


def test_s09_export_3mf_forwards_matched_rgb_2d_preview_not_raw_image(tmp_path: Path) -> None:
    raw_path = tmp_path / "raw_red.png"
    Image.new("RGB", (32, 32), (235, 25, 25)).save(raw_path)

    matched_blue = np.full((32, 32, 3), (30, 110, 235), dtype=np.uint8)
    mask = np.ones((32, 32), dtype=bool)

    scene = trimesh.Scene()
    scene.add_geometry(trimesh.creation.box(extents=(10, 10, 1)), geom_name="Slot 1")

    captured: dict[str, object] = {}

    def _fake_export(**kwargs):
        captured.update(kwargs)
        return kwargs["output_path"]

    ctx = {
        "scene": scene,
        "valid_slot_names": ["Slot 1"],
        "slot_names": ["Slot 1"],
        "preview_colors": {"Slot 1": [30, 110, 235, 255]},
        "color_mode": "4-Color",
        "image_path": str(raw_path),
        "cover_source_path": str(raw_path),
        "matched_rgb": matched_blue,
        "mask_solid": mask,
        "modeling_mode": ModelingMode.HIGH_FIDELITY,
        "target_w": 32,
        "pixel_scale": 0.5,
        "structure_mode": "Single-sided",
        "total_layers": 5,
    }

    with patch.object(s09_export_3mf, "export_scene_with_bambu_metadata", side_effect=_fake_export), patch.object(
        s09_export_3mf, "MODELS_DIR", str(tmp_path)
    ):
        s09_export_3mf.run(ctx)

    cover_source = captured["cover_source"]
    assert isinstance(cover_source, Image.Image)
    assert cover_source.getpixel((16, 16))[:3] == (30, 110, 235)


def test_vector_branch_uses_cached_2d_preview_for_3mf_cover(tmp_path: Path) -> None:
    svg_path = tmp_path / "art.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
        '<rect width="10" height="10" fill="#e61e1e"/></svg>',
        encoding="utf-8",
    )
    matched_green = np.full((16, 16, 3), (25, 190, 95), dtype=np.uint8)
    mask_solid = np.ones((16, 16), dtype=bool)
    rgb_npy = tmp_path / "matched_rgb.npy"
    mask_npy = tmp_path / "mask_solid.npy"
    np.save(rgb_npy, matched_green)
    np.save(mask_npy, mask_solid)

    captured: dict[str, object] = {}

    class _FakeVectorProcessor:
        parse_warnings: list[str] = []
        last_stage_timings: dict[str, float] = {}

        def __init__(self, _lut_path: str, color_mode: str, *, img_processor=None) -> None:
            self.color_mode = color_mode
            self.img_processor = img_processor
            self.enable_fridge_magnet = False
            self.fridge_magnets = []

        def analyze_svg(self, *, svg_path: str, target_width_mm: float, color_replacements=None):
            del svg_path, target_width_mm, color_replacements
            return SimpleNamespace(
                matched_shapes=[],
                num_layers=5,
                num_channels=1,
                preview_colors={0: [25, 190, 95, 255]},
                slot_names=["Slot 1"],
            )

        def build_mesh(self, *, analysis, thickness_mm: float, structure_mode: str):
            del analysis, thickness_mm, structure_mode
            scene = trimesh.Scene()
            scene.add_geometry(trimesh.creation.box(extents=(1, 1, 1)), geom_name="Slot 1")
            return scene

    def _fake_export(**kwargs):
        captured.update(kwargs)
        return kwargs["output_path"]

    ctx = {
        "image_path": str(svg_path),
        "lut_path": str(tmp_path / "dummy.npz"),
        "target_width_mm": 50.0,
        "spacer_thick": 1.2,
        "structure_mode": "Single-sided",
        "color_mode": "4-Color",
        "modeling_mode": ModelingMode.VECTOR,
        "matched_rgb_path": str(rgb_npy),
        "mask_solid_path": str(mask_npy),
        "need_2d_preview": False,
        "edit_projection": {"mode": "recipe_masks"},
    }

    with patch("core.vector_engine.VectorProcessor", _FakeVectorProcessor), patch(
        "utils.bambu_3mf_writer.export_scene_with_bambu_metadata",
        side_effect=_fake_export,
    ), patch("core.naming.generate_model_filename", lambda *_args: "vec.3mf"), patch(
        "core.naming.generate_preview_filename", lambda *_args: "vec.glb"
    ), patch("config.MODELS_DIR", str(tmp_path)), patch("config.OUTPUT_DIR", str(tmp_path)), patch(
        "utils.Stats.increment", lambda *_args, **_kwargs: None
    ), patch.object(coordinator, "_report_progress", lambda *_args, **_kwargs: None):
        coordinator._run_vector_branch(ctx)

    cover_bytes = captured["cover_source"]
    assert isinstance(cover_bytes, (bytes, bytearray))
    img = Image.open(BytesIO(cover_bytes)).convert("RGB")
    assert img.getpixel((8, 8)) == (25, 190, 95)


def test_library_metadata_prefers_high_res_cover_over_small_thumbnail(tmp_path: Path) -> None:
    target = tmp_path / "hi_res_cover.3mf"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "3D/3dmodel.model",
            '<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter"><resources/></model>',
        )
        zf.writestr("Auxiliaries/.thumbnails/thumbnail_small.png", _png_bytes((200, 30, 30), (251, 188)))
        zf.writestr("Auxiliaries/.thumbnails/thumbnail_middle.png", _png_bytes((30, 140, 230), (680, 510)))
        zf.writestr("Metadata/plate_1.png", _png_bytes((40, 200, 90), (512, 512)))

    meta = extract_artifact_metadata(target)
    assert meta.thumbnail_source == "Auxiliaries/.thumbnails/thumbnail_middle.png"
    assert meta.thumbnail_png_bytes is not None
    decoded = Image.open(BytesIO(meta.thumbnail_png_bytes)).convert("RGB")
    assert max(decoded.size) == 512
    assert decoded.getpixel((decoded.width // 2, decoded.height // 2)) == (30, 140, 230)
