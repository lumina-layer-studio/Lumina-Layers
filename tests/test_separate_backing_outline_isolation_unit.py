"""Regression tests for Issue #420: separate backing + outline Z/XY partition.

When ``separate_backing=True`` and ``enable_outline=True`` are active together:
1. Backing/Board owns the full outer envelope (body union outline ring) across
   the pure backing Z-interval so that:
   - zero ``Outline`` material enters any pure backing print layer (eliminating
     per-layer filament swaps when Backing and Outline use different filaments);
   - face-up / 5-Color / relief / cloisonné / double-sided upper outlines rest
     on solid backing with zero cantilever overhang;
   - ``backing_output="separate_project"`` produces a thin front plate
     (Color + Outline) and a matching full-envelope backing plate.
2. Outline owns the outer ring exclusively across the optical color Z-interval(s),
   meeting Backing tightly along Z with zero gap and zero boolean volume overlap.
3. When ``separate_backing=False``, full-height Outline and body-footprint
   backing remain 100% unchanged.
"""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
import zipfile
from types import SimpleNamespace

import manifold3d as m3d
import numpy as np
import pytest
import trimesh
from shapely.geometry import Polygon, box

from config import ModelingMode
from core.cloisonne import CloisonneDesign, EnamelCell
from core.cloisonne_mesh import make_print_parts
from core.export_plates import export_separate_backing_projects
from core.mesh_generators import HighFidelityMesher, VoxelMesher
from core.pipeline import s06_voxel_building, s07_mesh_generation, s08_auxiliary_meshes
from core.pipeline.vector_glb_preview import build_vector_preview_parts_from_analysis
from core.vector_engine import VectorProcessor
from utils.bambu_3mf_writer import export_scene_with_bambu_metadata


def _to_manifold(mesh: trimesh.Trimesh) -> m3d.Manifold:
    verts = np.asarray(mesh.vertices, dtype=np.float32)
    faces = np.asarray(mesh.faces, dtype=np.uint32)
    manifold = m3d.Manifold(m3d.Mesh(vert_properties=verts, tri_verts=faces))
    assert manifold.status() == m3d.Error.NoError, f"Non-manifold mesh: {manifold.status()}"
    return manifold


def _slice_area_at_z(mesh: trimesh.Trimesh, z_mm: float) -> float:
    cs = _to_manifold(mesh).slice(float(z_mm))
    return abs(float(cs.area()))


def _intersection_volume(mesh_a: trimesh.Trimesh, mesh_b: trimesh.Trimesh) -> float:
    inter = _to_manifold(mesh_a) ^ _to_manifold(mesh_b)
    return float(inter.volume())


def _build_raster_ctx(
    *,
    separate_backing: bool,
    enable_outline: bool = True,
    through: bool = False,
    outline_width: float = 1.6,
    structure_mode: str = "Single-sided",
    color_mode: str = "4-Color RYBW",
    face_orientation: str = "down",
    layer_height_mm: float = 0.08,
    spacer_thick: float = 0.8,
    enable_relief: bool = False,
    color_height_map: dict[str, float] | None = None,
    enable_coating: bool = False,
    coating_height_mm: float = 0.08,
    enable_fridge_magnet: bool = False,
    fridge_magnets: list[dict] | None = None,
    boundary_geometry: Polygon | None = None,
    mesher_kind: str = "hifi",
    separate_backing_color_id: int = 0,
    material_source: str = "lut",
    material_base_channel_idx: int = 1,
) -> dict:
    h, w = 16, 16
    pixel_scale = 0.5  # 8mm x 8mm canvas
    mask_solid = np.zeros((h, w), dtype=bool)
    mask_solid[3:13, 3:13] = True  # 5mm x 5mm solid square

    # 3 optical layers: Red/Yellow pixels inside mask_solid, -1 air outside
    material_matrix = np.full((h, w, 3), -1, dtype=np.int32)
    material_matrix[3:8, 3:13, :] = 1
    material_matrix[8:13, 3:13, :] = 2
    matched_rgb = np.zeros((h, w, 3), dtype=np.uint8)
    matched_rgb[3:8, 3:13] = [220, 40, 40]
    matched_rgb[8:13, 3:13] = [240, 200, 30]

    preview_colors = {
        0: [255, 255, 255, 255],
        1: [220, 40, 40, 255],
        2: [240, 200, 30, 255],
        3: [30, 30, 30, 255],
    }
    slot_names = ["White", "Red", "Yellow", "Black"]
    mesher = HighFidelityMesher() if mesher_kind == "hifi" else VoxelMesher()

    ctx: dict = {
        "modeling_mode": ModelingMode.HIGH_FIDELITY if mesher_kind == "hifi" else ModelingMode.PIXEL,
        "material_matrix": material_matrix,
        "mask_solid": mask_solid,
        "matched_rgb": matched_rgb,
        "target_h": h,
        "target_w": w,
        "pixel_scale": pixel_scale,
        "layer_height_mm": layer_height_mm,
        "spacer_thick": spacer_thick,
        "structure_mode": structure_mode,
        "color_mode": color_mode,
        "bambu_face_orientation": face_orientation,
        "separate_backing": separate_backing,
        "backing_color_id": -2 if separate_backing else 0,
        "separate_backing_color_id": separate_backing_color_id,
        "material_source": material_source,
        "material_base_channel_idx": material_base_channel_idx,
        "enable_cloisonne": False,
        "enable_relief": enable_relief,
        "height_mode": "color",
        "color_height_map": color_height_map,
        "auto_height_Floor": 0.24,
        "enable_fridge_magnet": enable_fridge_magnet,
        "fridge_magnets": fridge_magnets or [],
        "enable_outline": enable_outline,
        "outline_through_backing": through,
        "outline_width": outline_width,
        "enable_coating": enable_coating,
        "coating_height_mm": coating_height_mm,
        "resolved_coating_material": SimpleNamespace(name="Clear", rgb=(230, 240, 255)),
        "slot_names": list(slot_names),
        "preview_colors": dict(preview_colors),
        "color_conf": {"slots": slot_names},
        "mesher": mesher,
        "boundary_geometry": boundary_geometry,
        "free_color_set": None,
        "add_loop": False,
        "loop_info": None,
    }
    ctx = s06_voxel_building.run(ctx)
    ctx = s07_mesh_generation.run(ctx)
    if boundary_geometry is not None:
        ctx["boundary_geometry"] = boundary_geometry
    ctx = s08_auxiliary_meshes.run(ctx)
    return ctx


def _build_vector_analysis(*, num_layers: int = 3) -> SimpleNamespace:
    shape_a = box(10.0, 10.0, 40.0, 40.0)
    shape_b = box(40.0, 10.0, 60.0, 40.0)
    matched_shapes = [
        {
            "geometry": shape_a,
            "color": (220, 40, 40),
            "matched_rgb": (220, 40, 40),
            "recipe": [1] * num_layers,
            "draw_order": 0,
        },
        {
            "geometry": shape_b,
            "color": (30, 90, 220),
            "matched_rgb": (30, 90, 220),
            "recipe": [2] * num_layers,
            "draw_order": 1,
        },
    ]
    analysis = SimpleNamespace()
    analysis.matched_shapes = matched_shapes
    analysis.clipped_shapes = matched_shapes
    analysis.shape_data = matched_shapes
    analysis.silhouette = shape_a.union(shape_b)
    analysis.image_vectorizer_bounds = None
    analysis.scale_factor = 1.0
    analysis.bbox = (0.0, 0.0, 80.0, 60.0)
    analysis.slot_names = ["White", "Red", "Blue", "Black"]
    analysis.num_channels = 4
    analysis.num_layers = num_layers
    analysis.preview_colors = {
        0: [255, 255, 255, 255],
        1: [220, 40, 40, 255],
        2: [30, 90, 220, 255],
        3: [20, 20, 20, 255],
    }
    analysis.stage_timings = {}
    return analysis


# ===========================================================================
# 1. Raster Modes (Face-Down, Face-Up, Double-Sided, Relief, Boundary, Magnet)
# ===========================================================================


@pytest.mark.parametrize("mesher_kind", ["hifi", "pixel"])
def test_raster_face_down_separate_backing_excludes_outline_from_backing_layers(
    mesher_kind: str,
) -> None:
    layer_h = 0.08
    ctx = _build_raster_ctx(
        separate_backing=True,
        enable_outline=True,
        outline_width=1.5,
        face_orientation="down",
        layer_height_mm=layer_h,
        spacer_thick=0.80,  # 10 backing layers
        mesher_kind=mesher_kind,
    )
    scene = ctx["scene"]
    assert "Backing" in scene.geometry
    assert "Outline" in scene.geometry

    backing = scene.geometry["Backing"]
    outline = scene.geometry["Outline"]

    color_h = 3 * layer_h  # 0.24 mm
    total_h = 13 * layer_h  # 1.04 mm

    # Outline owns only optical layers [0, 0.24]; Backing owns [0.24, 1.04].
    assert float(outline.bounds[0, 2]) == pytest.approx(0.0)
    assert float(outline.bounds[1, 2]) == pytest.approx(color_h)
    assert float(backing.bounds[0, 2]) == pytest.approx(color_h)
    assert float(backing.bounds[1, 2]) == pytest.approx(total_h)

    # Backing expands across the full outer envelope to structurally back Outline.
    np.testing.assert_allclose(backing.bounds[:, :2], outline.bounds[:, :2], atol=1e-5)

    # Every backing layer slice has 0 Outline cross-section area.
    for layer_idx in range(3, 13):
        z_mid = (layer_idx + 0.5) * layer_h
        assert _slice_area_at_z(outline, z_mid) == pytest.approx(0.0, abs=1e-6)
        assert _slice_area_at_z(backing, z_mid) > 20.0

    # Manifoldness & zero boolean overlap across all exported parts.
    assert backing.is_watertight
    assert outline.is_watertight
    assert _intersection_volume(backing, outline) == pytest.approx(0.0, abs=1e-7)
    for name, geom in scene.geometry.items():
        if name not in {"Backing", "Outline"}:
            assert _intersection_volume(outline, geom) == pytest.approx(0.0, abs=1e-7)
            assert _intersection_volume(backing, geom) == pytest.approx(0.0, abs=1e-7)


def test_raster_face_down_merged_backing_preserves_full_height_outline() -> None:
    layer_h = 0.08
    ctx = _build_raster_ctx(
        separate_backing=False,
        enable_outline=True,
        outline_width=1.5,
        face_orientation="down",
        layer_height_mm=layer_h,
        spacer_thick=0.80,
    )
    scene = ctx["scene"]
    assert "Backing" not in scene.geometry
    outline = scene.geometry["Outline"]
    assert float(outline.bounds[0, 2]) == pytest.approx(0.0)
    assert float(outline.bounds[1, 2]) == pytest.approx(13 * layer_h)


def test_raster_face_up_separate_backing_supports_outline_with_zero_overhang() -> None:
    layer_h = 0.08
    ctx = _build_raster_ctx(
        separate_backing=True,
        enable_outline=True,
        outline_width=1.5,
        color_mode="5-Color Extended",
        face_orientation="up",
        layer_height_mm=layer_h,
        spacer_thick=0.80,  # 10 backing layers on bed [0, 0.80]
        enable_coating=True,
        coating_height_mm=0.08,
    )
    scene = ctx["scene"]
    backing = scene.geometry["Backing"]
    outline = scene.geometry["Outline"]
    coating = scene.geometry["Coating"]

    base_h = 10 * layer_h
    total_h = 13 * layer_h

    # Backing sits on the bed [0, 0.80] over full envelope; Outline sits above [0.80, 1.04].
    assert float(backing.bounds[0, 2]) == pytest.approx(0.0)
    assert float(backing.bounds[1, 2]) == pytest.approx(base_h)
    assert float(outline.bounds[0, 2]) == pytest.approx(base_h)
    assert float(outline.bounds[1, 2]) == pytest.approx(total_h)
    np.testing.assert_allclose(backing.bounds[:, :2], outline.bounds[:, :2], atol=1e-5)

    # Zero overhang: Outline cross-section above base_h is 100% covered by Backing below base_h.
    outline_cs = _to_manifold(outline).slice(base_h + 0.5 * layer_h)
    backing_cs = _to_manifold(backing).slice(base_h - 0.5 * layer_h)
    unsupported = outline_cs - backing_cs
    assert abs(float(unsupported.area())) == pytest.approx(0.0, abs=1e-5)

    assert _intersection_volume(backing, outline) == pytest.approx(0.0, abs=1e-7)
    assert _intersection_volume(outline, coating) == pytest.approx(0.0, abs=1e-7)
    assert _intersection_volume(backing, coating) == pytest.approx(0.0, abs=1e-7)


def test_raster_double_sided_separate_backing_splits_outline_around_middle_backing() -> None:
    layer_h = 0.08
    ctx = _build_raster_ctx(
        separate_backing=True,
        enable_outline=True,
        outline_width=1.5,
        structure_mode="Double-sided",
        face_orientation="double",
        layer_height_mm=layer_h,
        spacer_thick=0.80,  # 10 backing layers in the middle
    )
    scene = ctx["scene"]
    backing = scene.geometry["Backing"]
    outline = scene.geometry["Outline"]

    color_h = 3 * layer_h  # 0.24
    base_h = 10 * layer_h  # 0.80
    total_h = 2 * color_h + base_h  # 1.28

    assert float(backing.bounds[0, 2]) == pytest.approx(color_h)
    assert float(backing.bounds[1, 2]) == pytest.approx(color_h + base_h)
    assert float(outline.bounds[0, 2]) == pytest.approx(0.0)
    assert float(outline.bounds[1, 2]) == pytest.approx(total_h)
    np.testing.assert_allclose(backing.bounds[:, :2], outline.bounds[:, :2], atol=1e-5)

    # Bottom optical [0, 0.24] & top optical [1.04, 1.28] have Outline; middle backing [0.24, 1.04] has ZERO Outline.
    assert _slice_area_at_z(outline, 0.5 * layer_h) > 10.0
    assert _slice_area_at_z(outline, total_h - 0.5 * layer_h) > 10.0
    for layer_idx in range(3, 13):
        assert _slice_area_at_z(outline, (layer_idx + 0.5) * layer_h) == pytest.approx(0.0, abs=1e-6)
    assert _intersection_volume(backing, outline) == pytest.approx(0.0, abs=1e-7)


def test_raster_relief_separate_backing_isolates_shared_base_layers() -> None:
    layer_h = 0.08
    ctx = _build_raster_ctx(
        separate_backing=True,
        enable_outline=True,
        outline_width=1.5,
        face_orientation="up",
        layer_height_mm=layer_h,
        spacer_thick=0.80,
        enable_relief=True,
        color_height_map={"#dc2828": 1.04, "#f0c81e": 1.36},
    )
    scene = ctx["scene"]
    backing = scene.geometry["Backing"]
    outline = scene.geometry["Outline"]

    shared_base_h = 10 * layer_h  # 0.80 mm pure backing across all columns
    max_total_h = 17 * layer_h  # 1.36 mm
    assert float(outline.bounds[0, 2]) == pytest.approx(shared_base_h)
    assert float(outline.bounds[1, 2]) == pytest.approx(max_total_h)
    for layer_idx in range(10):
        assert _slice_area_at_z(outline, (layer_idx + 0.5) * layer_h) == pytest.approx(0.0, abs=1e-6)
    assert _intersection_volume(backing, outline) == pytest.approx(0.0, abs=1e-7)


def test_raster_puzzle_boundary_geometry_separate_backing_and_outline() -> None:
    layer_h = 0.08
    # Boundary in pixel space matching mask_solid[3:13, 3:13]
    piece_poly = box(3.0, 3.0, 13.0, 13.0)
    ctx = _build_raster_ctx(
        separate_backing=True,
        enable_outline=True,
        outline_width=1.0,
        face_orientation="down",
        layer_height_mm=layer_h,
        spacer_thick=0.64,
        boundary_geometry=piece_poly,
    )
    scene = ctx["scene"]
    backing = scene.geometry["Backing"]
    outline = scene.geometry["Outline"]

    color_h = 3 * layer_h
    total_h = 11 * layer_h
    assert float(outline.bounds[0, 2]) == pytest.approx(0.0)
    assert float(outline.bounds[1, 2]) == pytest.approx(color_h)
    assert float(backing.bounds[0, 2]) == pytest.approx(color_h)
    assert float(backing.bounds[1, 2]) == pytest.approx(total_h)
    np.testing.assert_allclose(backing.bounds[:, :2], outline.bounds[:, :2], atol=1e-4)
    assert _intersection_volume(backing, outline) == pytest.approx(0.0, abs=1e-6)


def test_raster_separate_backing_with_outline_preserves_fridge_magnet_cavity() -> None:
    layer_h = 0.08
    magnets = [{"shape": "round", "diameter_mm": 2.4, "thickness_mm": 0.40, "x_ratio": 0.5, "y_ratio": 0.5}]
    ctx_no_outline = _build_raster_ctx(
        separate_backing=True,
        enable_outline=False,
        spacer_thick=1.20,
        enable_fridge_magnet=True,
        fridge_magnets=magnets,
    )
    ctx_with_outline = _build_raster_ctx(
        separate_backing=True,
        enable_outline=True,
        outline_width=1.5,
        spacer_thick=1.20,
        enable_fridge_magnet=True,
        fridge_magnets=magnets,
    )
    ctx_solid_with_outline = _build_raster_ctx(
        separate_backing=True,
        enable_outline=True,
        outline_width=1.5,
        spacer_thick=1.20,
        enable_fridge_magnet=False,
    )
    cavity_loss_no_outline = (
        0.0
        + float(_to_manifold(ctx_solid_with_outline["scene"].geometry["Backing"]).volume())
        - float(_to_manifold(ctx_with_outline["scene"].geometry["Backing"]).volume())
    )
    assert cavity_loss_no_outline > 1.0
    assert float(ctx_no_outline["scene"].geometry["Backing"].bounds[0, 2]) == pytest.approx(3 * layer_h)


def test_separate_backing_project_export_matches_plate_footprints_and_heights(tmp_path) -> None:
    layer_h = 0.08
    ctx = _build_raster_ctx(
        separate_backing=True,
        enable_outline=True,
        outline_width=1.5,
        face_orientation="down",
        layer_height_mm=layer_h,
        spacer_thick=0.80,
    )
    zip_out = tmp_path / "plates.zip"
    export_separate_backing_projects(
        ctx["scene"],
        str(zip_out),
        project_slot_names=ctx["slot_names"],
        base_height_mm=0.80,
        color_height_mm=3 * layer_h,
        exporter=lambda **kw: export_scene_with_bambu_metadata(
            preview_colors=ctx["preview_colors"],
            slicer="BambuStudio",
            face_orientation="down",
            **kw,
        ),
    )
    with zipfile.ZipFile(zip_out) as zf:
        assert set(zf.namelist()) >= {"plate_1_model.3mf", "plate_2_backing.3mf"}
        s1 = trimesh.load(io.BytesIO(zf.read("plate_1_model.3mf")), file_type="3mf")
        s2 = trimesh.load(io.BytesIO(zf.read("plate_2_backing.3mf")), file_type="3mf")

    # plate_1_model (Color + Outline) is only color_h tall (0.24mm), NOT 1.04mm!
    assert float(s1.bounds[1, 2] - s1.bounds[0, 2]) == pytest.approx(3 * layer_h, abs=1e-4)
    # plate_2_backing (Backing) is 0.80mm tall, and matches plate_1 outer XY dimensions!
    assert float(s2.bounds[1, 2] - s2.bounds[0, 2]) == pytest.approx(10 * layer_h, abs=1e-4)
    np.testing.assert_allclose(s1.extents[:2], s2.extents[:2], atol=1e-4)


def test_cloisonne_vector_backing_separate_backing_supports_outline() -> None:
    layer_h = 0.2
    body_poly = box(1.0, 1.0, 7.0, 7.0)
    cell_poly = box(1.8, 1.8, 6.2, 6.2)
    wire_poly = body_poly.difference(cell_poly)
    design = CloisonneDesign(
        cells=[EnamelCell(footprint=cell_poly, rgb=(220, 40, 40), recipe=(1, 1, 1, 1))],
        wire=wire_poly,
        width=0.8,
        nozzle=0.4,
        max_wire_thickness_mm=0.8,
        max_junction_diameter_mm=0.8,
        fills=[EnamelCell(footprint=cell_poly, rgb=(220, 40, 40), recipe=(1, 1, 1, 1))],
        pixel_recipes=False,
        vector_backing=body_poly,
    )
    h, w = 16, 16
    mask_solid = np.zeros((h, w), dtype=bool)
    mask_solid[2:14, 2:14] = True
    ctx: dict = {
        "cloisonne_design": design,
        "cloisonne_fill_mode": "printed",
        "cloisonne_wire_profile": "flat",
        "cloisonne_wire_source": "lineart",
        "layer_height_mm": layer_h,
        "backing_metadata": {"backing_z_range": (0, 2), "wire_layers": 2, "backing_color_id": 0, "is_cloisonne": True},
        "material_matrix": np.ones((h, w, 4), dtype=np.int32),
        "slot_names": ["White", "Red"],
        "preview_colors": {0: [255, 255, 255, 255], 1: [220, 40, 40, 255], "White": [255, 255, 255, 255], "Red": [220, 40, 40, 255]},
        "separate_backing": True,
        "separate_backing_color_id": 0,
        "enable_cloisonne": True,
        "enable_coating": False,
        "enable_outline": True,
        "outline_width": 1.0,
        "full_matrix": np.zeros((9, h, w), dtype=np.int32),
        "mask_solid": mask_solid,
        "matched_rgb": np.zeros((h, w, 3), dtype=np.uint8),
        "target_h": h,
        "target_w": w,
        "pixel_scale": 0.5,
        "total_layers": 9,
        "transform": np.diag([0.5, 0.5, layer_h, 1.0]),
        "mesher": HighFidelityMesher(),
        "valid_slot_names": [],
        "scene": trimesh.Scene(),
    }
    parts = make_print_parts(ctx, ctx["mesher"], ctx["transform"])
    for name, part_mesh in parts.items():
        ctx["scene"].add_geometry(part_mesh, node_name=name, geom_name=name)
        ctx["valid_slot_names"].append(name)
    ctx["cloisonne_parts_built"] = True
    ctx = s08_auxiliary_meshes.run(ctx)

    backing = ctx["scene"].geometry["Backing"]
    outline = ctx["scene"].geometry["Outline"]
    base_h = 3 * layer_h
    assert float(backing.bounds[0, 2]) == pytest.approx(0.0)
    assert float(backing.bounds[1, 2]) == pytest.approx(base_h)
    assert float(outline.bounds[0, 2]) == pytest.approx(base_h)
    assert float(outline.bounds[1, 2]) == pytest.approx(9 * layer_h)
    outline_cs = _to_manifold(outline).slice(base_h + 0.5 * layer_h)
    backing_cs = _to_manifold(backing).slice(0.5 * layer_h)
    assert abs(float((outline_cs - backing_cs).area())) == pytest.approx(0.0, abs=1e-5)


# ===========================================================================
# 2. Native Vector Modes (Face-Down, Face-Up, Double-Sided, Relief, Preview)
# ===========================================================================


def test_vector_face_down_separate_backing_isolates_board_and_outline_tightly() -> None:
    analysis = _build_vector_analysis(num_layers=3)
    layer_h = 0.08
    spacer_thick = 0.80  # 10 layers
    outline_w = 3.0

    vp = VectorProcessor.__new__(VectorProcessor)
    vp.color_mode = "4-Color RYBW"
    vp._init_runtime_defaults()
    vp.layer_height_mm = layer_h
    vp._merge_backing_into_material = False
    vp.enable_outline = True
    vp.outline_width_mm = outline_w

    scene = vp.build_mesh(
        analysis,
        thickness_mm=spacer_thick,
        structure_mode="Single-sided",
        backing_color_id=0, separate_backing=True,
    )
    outline = scene.geometry["Outline"]
    assert outline is not None
    assert "Board" in scene.geometry
    board = scene.geometry["Board"]

    color_h = 3 * layer_h  # 0.24
    total_h = 13 * layer_h  # 1.04

    # Tight Z contact (gap_offset == 0.0), zero Outline in backing [0.24, 1.04].
    assert float(outline.bounds[0, 2]) == pytest.approx(0.0)
    assert float(outline.bounds[1, 2]) == pytest.approx(color_h)
    assert float(board.bounds[0, 2]) == pytest.approx(color_h)
    assert float(board.bounds[1, 2]) == pytest.approx(total_h)
    np.testing.assert_allclose(board.bounds[:, :2], outline.bounds[:, :2], atol=1e-4)

    for layer_idx in range(3, 13):
        assert _slice_area_at_z(outline, (layer_idx + 0.5) * layer_h) == pytest.approx(0.0, abs=1e-6)
    assert _intersection_volume(board, outline) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.parametrize("through", [False, True])
def test_vector_inner_only_outline_keeps_main_layer_ownership(through: bool) -> None:
    analysis = _build_vector_analysis(num_layers=3)
    hole = box(17.0, 18.0, 33.0, 32.0)
    analysis.matched_shapes[0]["geometry"] = analysis.matched_shapes[0]["geometry"].difference(hole)
    analysis.silhouette = analysis.silhouette.difference(hole)

    vp = VectorProcessor.__new__(VectorProcessor)
    vp.color_mode = "4-Color RYBW"
    vp._init_runtime_defaults()
    vp.layer_height_mm = .08
    vp._merge_backing_into_material = False
    vp.enable_outline = True
    vp.outline_width_mm = 0.0
    vp.inner_outline_width_mm = 1.2
    scene = vp.build_mesh(
        analysis, thickness_mm=.8, structure_mode="Single-sided",
        backing_color_id=0, separate_backing=True, outline_through_backing=through,
    )
    outline, board = scene.geometry["Outline"], scene.geometry["Board"]
    # The through-backing plan retains the inherited fit clearance.
    expected = [15.7, 13.7] if through else [16.0, 14.0]
    np.testing.assert_allclose(outline.extents[:2], expected, atol=1e-4)
    assert _slice_area_at_z(outline, .12) > 0.0
    if through:
        assert _slice_area_at_z(outline, .6) > 0.0
    else:
        assert _slice_area_at_z(outline, .6) == pytest.approx(0.0, abs=1e-6)
    assert _intersection_volume(board, outline) == pytest.approx(0.0, abs=1e-6)


def test_vector_face_up_and_double_sided_separate_backing_support_outline() -> None:
    analysis = _build_vector_analysis(num_layers=3)
    layer_h = 0.08
    spacer_thick = 0.80  # 10 layers
    outline_w = 3.0

    # --- Face-up (5-Color Extended) ---
    vp_up = VectorProcessor.__new__(VectorProcessor)
    vp_up.color_mode = "5-Color Extended"
    vp_up._init_runtime_defaults()
    vp_up.layer_height_mm = layer_h
    vp_up._merge_backing_into_material = False
    vp_up.enable_outline = True
    vp_up.outline_width_mm = outline_w

    scene_up = vp_up.build_mesh(
        analysis,
        thickness_mm=spacer_thick,
        structure_mode="Single-sided",
        backing_color_id=0, separate_backing=True,
    )
    outline_up = scene_up.geometry["Outline"]
    assert outline_up is not None
    board_up = scene_up.geometry["Board"]
    base_h = 10 * layer_h
    color_h = 3 * layer_h
    assert float(board_up.bounds[0, 2]) == pytest.approx(0.0)
    assert float(board_up.bounds[1, 2]) == pytest.approx(base_h)
    assert float(outline_up.bounds[0, 2]) == pytest.approx(base_h)
    assert float(outline_up.bounds[1, 2]) == pytest.approx(base_h + color_h)
    np.testing.assert_allclose(board_up.bounds[:, :2], outline_up.bounds[:, :2], atol=1e-4)
    assert _intersection_volume(board_up, outline_up) == pytest.approx(0.0, abs=1e-6)

    # --- Double-sided ---
    vp_dbl = VectorProcessor.__new__(VectorProcessor)
    vp_dbl.color_mode = "4-Color RYBW"
    vp_dbl._init_runtime_defaults()
    vp_dbl.layer_height_mm = layer_h
    vp_dbl._merge_backing_into_material = False
    vp_dbl.enable_outline = True
    vp_dbl.outline_width_mm = outline_w

    scene_dbl = vp_dbl.build_mesh(
        analysis,
        thickness_mm=spacer_thick,
        structure_mode="Double-sided",
        backing_color_id=0, separate_backing=True,
    )
    outline_dbl = scene_dbl.geometry["Outline"]
    assert outline_dbl is not None
    board_dbl = scene_dbl.geometry["Board"]
    assert float(board_dbl.bounds[0, 2]) == pytest.approx(color_h)
    assert float(board_dbl.bounds[1, 2]) == pytest.approx(color_h + base_h)
    assert float(outline_dbl.bounds[0, 2]) == pytest.approx(0.0)
    assert float(outline_dbl.bounds[1, 2]) == pytest.approx(2 * color_h + base_h)
    for layer_idx in range(3, 13):
        assert _slice_area_at_z(outline_dbl, (layer_idx + 0.5) * layer_h) == pytest.approx(0.0, abs=1e-6)
    assert _slice_area_at_z(outline_dbl, 0.5 * layer_h) > 10.0
    assert _slice_area_at_z(outline_dbl, 2 * color_h + base_h - 0.5 * layer_h) > 10.0
    assert _intersection_volume(board_dbl, outline_dbl) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.parametrize("low,high", [(13, 17), (18, 24), (5, 9)])
@pytest.mark.parametrize("through", [False, True])
@pytest.mark.parametrize("kind", ["vector", "pixel", "hifi"])
def test_relief_frame_matches_real_optical_runs(low, high, through, kind):
    layer = .08
    if kind == "vector":
        vp = VectorProcessor.__new__(VectorProcessor)
        vp.color_mode = "4-Color RYBW"
        vp._init_runtime_defaults()
        vp.layer_height_mm = layer
        vp.enable_outline = True
        vp.outline_width_mm = 3.
        scene = vp.build_mesh(
            _build_vector_analysis(), thickness_mm=.8, enable_relief=True,
            color_height_map={"#dc2828": low * layer, "#1e5adc": high * layer},
            separate_backing=True, outline_through_backing=through,
        )
        backing = scene.geometry["Board"]
    else:
        scene = _build_raster_ctx(
            separate_backing=True, enable_relief=True, through=through,
            mesher_kind=kind, face_orientation="up",
            color_height_map={"#dc2828": low * layer, "#f0c81e": high * layer},
        )["scene"]
        backing = scene.geometry["Backing"]
    ring = scene.geometry["Outline"]
    assert ring.bounds[1, 2] == pytest.approx(high * layer)
    assert _intersection_volume(backing, ring) == pytest.approx(0, abs=1e-6)
    footprint = _to_manifold(ring).slice((high - .5) * layer)
    for z in range(high):
        mid = (z + .5) * layer
        owner = ring if through or low - 3 <= z < low or high - 3 <= z < high else backing
        assert (footprint - _to_manifold(owner).slice(mid)).area() == pytest.approx(0., abs=1e-5)
    # The cleanup buffer must not leave a detached wall around the actual relief.
    base = footprint + _to_manifold(backing).slice(.5 * layer)
    assert len(base.decompose()) == 1
    assert len(base.to_polygons()) == 1


def test_vector_glb_preview_parts_expand_board_under_outline_when_separate_backing() -> None:
    analysis = _build_vector_analysis(num_layers=3)
    parts = build_vector_preview_parts_from_analysis(
        analysis=analysis,
        preview_colors=analysis.preview_colors,
        slot_list=analysis.slot_names,
        structure_mode="Single-sided",
        color_mode="4-Color RYBW",
        thickness_mm=0.80,
        separate_backing=True,
        include_backing=True,
        include_outline=True,
        outline_width_mm=3.0,
    )
    by_role = {part.role: part for part in parts if part.role in {"backing", "outline"}}
    board_ext = by_role["backing"].extrusions[0]
    outline_ext = by_role["outline"].extrusions[0]
    assert board_ext.z_min == pytest.approx(-0.80)
    assert board_ext.z_max == pytest.approx(0.0)
    assert outline_ext.z_min == pytest.approx(0.0)
    assert outline_ext.z_max == pytest.approx(3 * 0.08)
    np.testing.assert_allclose(board_ext.footprint.bounds, outline_ext.footprint.bounds, atol=1e-5)


def test_3mf_extruder_assignment_same_vs_different_filament_for_backing_and_outline(
    tmp_path,
) -> None:
    layer_h = 0.08
    for outline_material_name, expect_same_extruder in [("White", True), ("Black", False)]:
        ctx = _build_raster_ctx(
            separate_backing=True,
            enable_outline=True,
            outline_width=1.5,
            face_orientation="down",
            layer_height_mm=layer_h,
            spacer_thick=0.80,
            material_source="material_archive",
            material_base_channel_idx=0,
            separate_backing_color_id=0,  # White -> Backing material
        )
        if not expect_same_extruder:
            ctx["scene"].geometry["Outline"].metadata["bambu_material_name"] = outline_material_name
            ctx["preview_colors"]["Outline"] = [30, 30, 30, 255]
        out_3mf = tmp_path / f"export_{outline_material_name}.3mf"
        export_scene_with_bambu_metadata(
            scene=ctx["scene"],
            output_path=str(out_3mf),
            slot_names=ctx["valid_slot_names"],
            project_slot_names=ctx["slot_names"],
            preview_colors=ctx["preview_colors"],
            slicer="BambuStudio",
            face_orientation="down",
        )
        with zipfile.ZipFile(out_3mf) as zf:
            xml_text = zf.read("Metadata/model_settings.config").decode("utf-8")
        root = ET.fromstring(xml_text)
        part_extruders: dict[str, str] = {}
        for part in root.findall(".//part"):
            name_meta = part.find("./metadata[@key='name']")
            ext_meta = part.find("./metadata[@key='extruder']")
            if name_meta is not None and ext_meta is not None:
                part_extruders[name_meta.attrib["value"]] = ext_meta.attrib["value"]
        assert "Backing" in part_extruders
        assert "Outline" in part_extruders
        if expect_same_extruder:
            assert part_extruders["Backing"] == part_extruders["Outline"]
        else:
            assert part_extruders["Backing"] != part_extruders["Outline"]
        # In both same-filament and different-filament exports, Outline never enters backing layers.
        outline_mesh = ctx["scene"].geometry["Outline"]
        for layer_idx in range(3, 13):
            assert _slice_area_at_z(outline_mesh, (layer_idx + 0.5) * layer_h) == pytest.approx(0.0, abs=1e-6)


def test_end_to_end_semitransparent_and_pure_vector_svg_export(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pathlib import Path
    from core.converter import convert_image_to_3d
    from core.pipeline import s09_export_3mf, s11_glb_preview

    for name in ("MODELS_DIR", "OUTPUT_DIR", "TEMP_DIR"):
        monkeypatch.setattr(f"config.{name}", str(tmp_path))
    monkeypatch.setattr(s09_export_3mf, "MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(s11_glb_preview, "OUTPUT_DIR", str(tmp_path))

    lut_path = str(
        Path(__file__).parent
        / "fixtures/frozen_assets/luts/4c/Aliz&PLA&4色RYBW&20260211.npy"
    )
    semi_svg = tmp_path / "semi.svg"
    semi_svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40" viewBox="0 0 40 40">'
        '<rect x="8" y="8" width="24" height="24" fill="#e03030" fill-opacity="0.55"/>'
        "</svg>",
        encoding="utf-8",
    )
    pure_svg = tmp_path / "pure.svg"
    pure_svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40" viewBox="0 0 40 40">'
        '<rect x="8" y="8" width="24" height="24" fill="#e03030"/>'
        "</svg>",
        encoding="utf-8",
    )

    for svg_file, mode, backing_part_name in [
        (semi_svg, ModelingMode.HIGH_FIDELITY, "Backing"),
        (pure_svg, ModelingMode.VECTOR, "Board"),
    ]:
        result = convert_image_to_3d(
            image_path=str(svg_file),
            lut_path=lut_path,
            target_width_mm=24.0,
            spacer_thick=0.80,
            structure_mode="Single-sided",
            color_mode="4-Color RYBW",
            add_loop=False,
            loop_width=4.0,
            loop_length=8.0,
            loop_hole=2.5,
            loop_pos="Top",
            modeling_mode=mode,
            separate_backing=True,
            backing_color_id=0,
            enable_outline=True,
            outline_width=1.6,
        )
        threemf_path = result[0] if isinstance(result, tuple) else result["threemf_path"]
        assert threemf_path and Path(threemf_path).is_file()
        exported = trimesh.load(threemf_path, file_type="3mf")
        outline_geoms = [
            g for name, g in exported.geometry.items() if "Outline" in str(name) or g.metadata.get("name") == "Outline"
        ]
        backing_geoms = [
            g
            for name, g in exported.geometry.items()
            if backing_part_name in str(name) or g.metadata.get("name") == backing_part_name
        ]
        assert len(outline_geoms) == 1
        assert len(backing_geoms) == 1
        out_g = outline_geoms[0]
        back_g = backing_geoms[0]
        # Face-down export: Outline thickness < total height and matches optical stack below Backing.
        assert float(out_g.bounds[0, 2]) == pytest.approx(0.0, abs=1e-4)
        assert float(out_g.bounds[1, 2]) == pytest.approx(float(back_g.bounds[0, 2]), abs=1e-4)
        assert float(back_g.bounds[1, 2] - back_g.bounds[0, 2]) == pytest.approx(0.80, abs=1e-4)
        np.testing.assert_allclose(out_g.extents[:2], back_g.extents[:2], atol=1e-3)


def test_merged_puzzle_3mf_preserves_separate_backing_outline_z_isolation(
    tmp_path,
) -> None:
    from core.puzzle_3mf import PuzzlePiece3MFSource, assemble_puzzle_3mf
    from utils.fatcat_metadata import read_source_metadata, select_metadata_target
    from utils.merged_bambu_3mf_writer import MaterialSlot

    layer_h = 0.08
    piece_paths = []
    for idx, label in enumerate(("A1", "A2")):
        ctx = _build_raster_ctx(
            separate_backing=True,
            enable_outline=True,
            outline_width=1.5,
            face_orientation="down",
            layer_height_mm=layer_h,
            spacer_thick=0.80,
            boundary_geometry=box(3.0, 3.0, 13.0, 13.0),
        )
        p_out = tmp_path / f"{label}.3mf"
        export_scene_with_bambu_metadata(
            scene=ctx["scene"],
            output_path=str(p_out),
            slot_names=ctx["valid_slot_names"],
            project_slot_names=ctx["slot_names"],
            preview_colors=ctx["preview_colors"],
            slicer="BambuStudio",
            face_orientation="down",
        )
        piece_paths.append((label, p_out, idx * 15.0))

    target = select_metadata_target(
        slicer="BambuStudio",
        printer_id="bambu-h2d",
        nozzle_size="0.4",
        device_profile_id=None,
        build_plate_id=None,
    )
    merged_out = tmp_path / "merged_puzzle.3mf"
    assemble_puzzle_3mf(
        piece_sources=[
            PuzzlePiece3MFSource(label, str(path), x_off, 0.0)
            for label, path, x_off in piece_paths
        ],
        piece_slots=[
            tuple(
                MaterialSlot(**slot)
                for slot in read_source_metadata(path, target=target)["slots"]
            )
            for _, path, _ in piece_paths
        ],
        output_path=str(merged_out),
        slot_names=["White", "Red", "Yellow", "Black"],
        preview_colors={
            "White": [255, 255, 255, 255],
            "Red": [220, 40, 40, 255],
            "Yellow": [240, 200, 30, 255],
            "Black": [30, 30, 30, 255],
        },
        slot_index_by_name=None,
        printer_id="bambu-h2d",
        nozzle_size="0.4",
        device_profile_id=None,
        build_plate_id=None,
        overview_png_bytes=None,
        metadata_target=target,
    )
    assert merged_out.is_file()
    with zipfile.ZipFile(merged_out) as zf:
        settings_xml = ET.fromstring(zf.read("Metadata/model_settings.config").decode("utf-8"))
        # Every Outline part in the merged multi-piece 3MF must stay within [0, 0.24mm].
        object_files = {
            name: ET.fromstring(zf.read(name).decode("utf-8"))
            for name in zf.namelist()
            if name.startswith("3D/Objects/") and name.endswith(".model")
        }
    ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
    part_names_by_obj_id: dict[str, str] = {}
    for part in settings_xml.findall(".//part"):
        pid = part.attrib.get("id", "")
        nmeta = part.find("./metadata[@key='name']")
        if pid and nmeta is not None:
            part_names_by_obj_id[pid] = nmeta.attrib["value"]

    outline_checked = 0
    backing_checked = 0
    for model_root in object_files.values():
        for obj in model_root.findall(".//m:object", ns):
            oid = obj.attrib.get("id", "")
            pname = part_names_by_obj_id.get(oid, "")
            verts = obj.findall(".//m:vertex", ns)
            if not verts:
                continue
            zs = [float(v.attrib["z"]) for v in verts]
            if pname == "Outline":
                outline_checked += 1
                assert min(zs) == pytest.approx(0.0, abs=1e-5)
                assert max(zs) == pytest.approx(3 * layer_h, abs=1e-5)
            elif pname == "Backing":
                backing_checked += 1
                assert min(zs) == pytest.approx(3 * layer_h, abs=1e-5)
                assert max(zs) == pytest.approx(13 * layer_h, abs=1e-5)
    assert outline_checked == 2
    assert backing_checked == 2


@pytest.mark.parametrize("low,high", [(13, 17), (5, 9)])
def test_relief_support_reaches_shorter_recipe_in_five_layer_lut(low, high):
    analysis = _build_vector_analysis(num_layers=3)
    analysis.num_layers = 5
    processor = VectorProcessor.__new__(VectorProcessor)
    processor._init_runtime_defaults()
    processor.color_mode = "4-Color RYBW"
    processor.layer_height_mm = .08
    processor.enable_outline = True
    processor.outline_width_mm = 1.6
    scene = processor.build_mesh(
        analysis, thickness_mm=.8, enable_relief=True,
        color_height_map={"#dc2828": low * .08, "#1e5adc": high * .08},
        separate_backing=True, outline_through_backing=True,
    )
    board = _to_manifold(scene.geometry["Board"])
    for z in range(high):
        expected = 1500 if z < low - 3 else 600 if z < high - 3 else 0
        assert board.slice((z + .5) * .08).area() == pytest.approx(expected)


@pytest.mark.parametrize("mesher_kind", ["voxel", "hifi"])
def test_coated_thick_backing_uses_one_frame_and_one_compact_mesh(mesher_kind):
    from unittest.mock import patch
    from core import mesh_generators, raster_frame

    with (
        patch.object(raster_frame, "expanded_mask", wraps=raster_frame.expanded_mask) as expand,
        patch.object(mesh_generators, "build_labeled_surface_mesh",
                     wraps=mesh_generators.build_labeled_surface_mesh) as materialize,
    ):
        ctx = _build_raster_ctx(separate_backing=True, spacer_thick=8., enable_coating=True,
                                mesher_kind=mesher_kind)
    expand.assert_called_once()
    backing = [call for call in materialize.call_args_list if call.kwargs.get("material_id") is True]
    assert len(backing) == 1
    assert backing[0].args[0].shape == (1, *ctx["raster_frame"].ring.shape)
    np.testing.assert_array_equal(backing[0].kwargs["z_edges"], [0, 100])


@pytest.fixture
def framed_export(tmp_path, monkeypatch):
    """Generate actual native projects for a pierced red body and a detached yellow island."""
    from pathlib import Path
    from PIL import Image, ImageDraw
    from core.converter import convert_image_to_3d

    for key in ("config.TEMP_DIR", "config.MODELS_DIR", "config.OUTPUT_DIR", "core.pipeline.s09_export_3mf.MODELS_DIR",
                "core.pipeline.s11_glb_preview.OUTPUT_DIR", "core.pipeline.s10_color_recipe.OUTPUT_DIR"):
        monkeypatch.setattr(key, str(tmp_path))
    monkeypatch.setattr("utils.stats.Stats._file", str(tmp_path / "stats.txt"))
    monkeypatch.setenv("LUMINA_VECTOR_PARALLELISM", "1")
    svg = tmp_path / "input.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="50" viewBox="0 0 80 50">'
        '<path fill="#de3023" fill-rule="evenodd" d="M2 2H46V48H2Z M10 10H38V40H10Z"/>'
        '<rect x="55" y="5" width="20" height="35" fill="#f5d831"/></svg>'
    )
    png = tmp_path / "input.png"
    image = Image.new("RGBA", (80, 50))
    draw = ImageDraw.Draw(image)
    draw.rectangle((2, 2, 45, 47), fill="#de3023")
    draw.rectangle((10, 10, 37, 39), fill=(0, 0, 0, 0))
    draw.rectangle((55, 5, 74, 39), fill="#f5d831")
    image.save(png)

    def generate(face, *, vector=True, lut=None, **params):
        split = lut is None
        if split:
            lut = Path(__file__).parent / "fixtures/frozen_assets/luts/4c/Aliz&PLA&4色RYBW&20260211.npy"
        result = convert_image_to_3d(
            image_path=str(svg if vector else png), lut_path=str(lut), target_width_mm=32.,
            spacer_thick=.8, structure_mode="Double-sided" if face == "double" else "Single-sided",
            color_mode="4-Color (RYBW)", add_loop=split, loop_width=4., loop_length=8.,
            loop_hole=2.5, loop_pos=None, modeling_mode=ModelingMode.VECTOR if vector else ModelingMode.HIGH_FIDELITY,
            separate_backing=True, backing_color_id=0, enable_outline=True, outline_width=1.2,
            printer_id="bambu-x1c", face_orientation=None if face == "double" else face,
            backing_output="separate_project" if split else "same_project", enable_cleanup=False,
            enable_base_layer_height_modifier=False, layer_height_mm=.08, **params,
        )
        assert result[0], result[3]
        return result[0]

    return generate


@pytest.mark.parametrize("face", ["up", "down"])
@pytest.mark.parametrize("vector", [False, True])
def test_split_keychain_is_seated_on_model_plate(framed_export, face, vector):
    with zipfile.ZipFile(framed_export(face, vector=vector)) as archive:
        def parts(name):
            scene = trimesh.load_scene(io.BytesIO(archive.read(name)), file_type="3mf", process=False)
            return {mesh.metadata["name"]: mesh for mesh in scene.dump()}

        model = parts("plate_1_model.3mf")
        board, = parts("plate_2_backing.3mf").values()
    assert set(model) == {"Red", "Yellow", "Outline", "Keychain_Loop"}
    for mesh in (model["Outline"], model["Keychain_Loop"]):
        assert mesh.bounds[:, 2] == pytest.approx([0., .4])
        assert _slice_area_at_z(mesh, .04) > 0
    assert board.bounds[:, 2] == pytest.approx([0., .8])
    assert _slice_area_at_z(board, .04) > 0
    # The yellow island can use red for its innermost layer. The two
    # materials together must fill the same footprint down to the bed.
    bounds = np.vstack([model[name].bounds for name in ("Red", "Yellow")])
    assert [bounds[:, 2].min(), bounds[:, 2].max()] == pytest.approx([0., .4])
    red, yellow = (_to_manifold(model[name]) for name in ("Red", "Yellow"))
    footprint = red.slice(.2) + yellow.slice(.2)
    assert footprint.area() > 0
    for i in range(5):
        z = (i + .5) * .08
        r, y = red.slice(z), yellow.slice(z)
        assert (r ^ y).area() < .0001
        section = r + y
        assert (footprint - section).area() + (section - footprint).area() < .0001
        loop = _to_manifold(model["Keychain_Loop"]).slice(z)
        ring = _to_manifold(model["Outline"]).slice(z)
        assert len(loop.to_polygons()) == 2
        assert (loop.offset(.001) ^ ring).area() > .0001


@pytest.mark.parametrize("face", ["down", "up", "double"])
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("through", [False, True])
def test_flat_svg_uses_printed_npz_depth(framed_export, tmp_path, face, explicit, through):
    from config import LUTMetadata, PaletteEntry
    from utils.lut_manager import LUTManager

    lut = tmp_path / "short.npz"
    LUTManager.save_npz_with_metadata(
        str(lut), np.array([[255, 255, 255], [222, 48, 35], [245, 216, 49], [0, 0, 255]], np.uint8),
        np.repeat(np.arange(4)[:, None], 3, axis=1),
        LUTMetadata(color_mode="4-Color (RYBW)", max_color_layers=3, palette=[
            PaletteEntry(color=name, material="PLA") for name in ("White", "Red", "Yellow", "Blue")
        ]),
    )
    output = framed_export(face, lut=lut, outline_through_backing=through, **({"color_layers": 3} if explicit else {}))
    scene = trimesh.load_scene(output, process=False)
    solids = {mesh.metadata["name"]: _to_manifold(mesh) for mesh in scene.dump()}
    layers = 16 if face == "double" else 13
    assert scene.bounds[:, 2] == pytest.approx([0., layers * .08])
    areas = []
    for i in range(layers):
        sections = {name: solid.slice((i + .5) * .08) for name, solid in solids.items()}
        optical = i >= 10 if face == "up" else i < 3 or i >= 13
        expected = {"Red", "Yellow", "Outline"} if optical else {"Board"}
        if through:
            expected.add("Outline")
        assert {name for name, section in sections.items() if section.area() > 0} == expected
        assert (sections["Board"] ^ sections["Outline"]).area() < .001
        areas.append(sum(section.area() for section in sections.values()))
    if not through:
        assert min(areas) == pytest.approx(max(areas), abs=.01)


@pytest.mark.parametrize("face", ["down", "up", "double"])
def test_flat_mixed_recipes_extend_only_local_support(face):
    analysis = _build_vector_analysis(num_layers=5)
    analysis.matched_shapes[0]["recipe"] = [1, 1, 1, -1, -1]
    processor = VectorProcessor.__new__(VectorProcessor)
    processor.color_mode = "4-Color RYBW"
    processor._init_runtime_defaults()
    processor.face_orientation = None if face == "double" else face
    processor.enable_outline = True
    processor.outline_width_mm = 1.
    scene = processor.build_mesh(analysis, thickness_mm=.8, separate_backing=True,
                                 structure_mode="Double-sided" if face == "double" else "Single-sided")
    solids = {name: _to_manifold(mesh) for name, mesh in scene.geometry.items()}
    for i in range(20 if face == "double" else 15):
        z = (i + .5) * .08
        depth = (14 - i if face == "up" else 19 - i if i >= 15 else i)
        if depth < 5:
            assert solids["Blue"].slice(z).area() == pytest.approx(600.)
            assert solids["Red"].slice(z).area() == pytest.approx(900. if depth < 3 else 0.)
            assert solids["Board"].slice(z).area() == pytest.approx(0. if depth < 3 else 900.)


def _relief_scene(kind: str, low: int, high: int, *, coating: bool = False) -> trimesh.Scene:
    heights = {"#dc2828": low * .08, "#f0c81e": high * .08, "#1e5adc": high * .08}
    if kind != "vector":
        return _build_raster_ctx(
            separate_backing=False, enable_relief=True, mesher_kind=kind, face_orientation="up",
            color_height_map=heights, enable_coating=coating,
        )["scene"]
    vp = VectorProcessor.__new__(VectorProcessor)
    vp.color_mode = "4-Color RYBW"
    vp._init_runtime_defaults()
    vp.layer_height_mm = .08
    vp.enable_outline = True
    vp.outline_width_mm = 3.
    vp.enable_coating = coating
    return vp.build_mesh(_build_vector_analysis(), thickness_mm=.8, enable_relief=True,
                         color_height_map=heights)


@pytest.mark.parametrize("kind", ["vector", "pixel", "hifi"])
def test_relief_frame_follows_local_edge_height(kind):
    scene = _relief_scene(kind, 13, 24)
    mesh = scene.geometry["Outline"]
    assert mesh.is_watertight
    ring = _to_manifold(mesh)
    red = _to_manifold(scene.geometry["Red"]).slice(12.5 * .08)
    tall = _to_manifold(scene.geometry["Blue" if kind == "vector" else "Yellow"]).slice(23.5 * .08)
    base, crown = ring.slice(.04), ring.slice(23.5 * .08)
    assert 0 < crown.area() < base.area()
    # The wall beside each colour ends flush with that colour.
    near_red = red.offset(.3, m3d.JoinType.Miter) - tall.offset(.3, m3d.JoinType.Miter)
    near_tall = tall.offset(.3, m3d.JoinType.Miter) - red.offset(.3, m3d.JoinType.Miter)
    assert (ring.slice(12.5 * .08) ^ near_red).area() > 0
    assert (ring.slice(13.5 * .08) ^ near_red).area() == pytest.approx(0, abs=1e-6)
    assert (crown ^ near_tall).area() == pytest.approx((base ^ near_tall).area(), abs=1e-4)
    below = base
    for z in range(1, 24):
        section = ring.slice((z + .5) * .08)
        assert (section - below).area() == pytest.approx(0, abs=1e-5)
        below = section
    for name, part in scene.geometry.items():
        if name != "Outline":
            assert _intersection_volume(mesh, part) == pytest.approx(0, abs=1e-6)


@pytest.mark.parametrize("kind", ["vector", "hifi"])
def test_relief_frame_coating_rests_on_local_height(kind):
    scene = _relief_scene(kind, 13, 24, coating=True)
    ring, coat = _to_manifold(scene.geometry["Outline"]), _to_manifold(scene.geometry["Coating"])
    ledge = ring.slice(12.5 * .08) - ring.slice(13.5 * .08)
    assert ledge.area() > 0
    assert (ledge - coat.slice(13.5 * .08)).area() == pytest.approx(0, abs=1e-3)


def test_uniform_relief_keeps_single_band_frame():
    ctx = _build_raster_ctx(separate_backing=False, enable_relief=True, face_orientation="up",
                            color_height_map={"#dc2828": 1.6, "#f0c81e": 1.6})
    assert ctx["raster_frame"].tops is None
    assert ctx["scene"].geometry["Outline"].bounds[1, 2] == pytest.approx(1.6)


def test_relief_frame_around_enclosed_peak_stops_at_edge_height():
    from core.raster_frame import prepare_raster_frame

    body = np.ones((8, 8), dtype=bool)
    volume = np.full((20, 8, 8), -1)
    volume[:6] = -2
    volume[6:10] = 1
    volume[6:16, 3:5, 3:5] = -2
    volume[16:, 3:5, 3:5] = 1
    frame = prepare_raster_frame({
        "mask_solid": body, "full_matrix": volume, "total_layers": 20, "pixel_scale": .5,
        "enable_outline": True, "outline_width": 1., "separate_backing": True,
        "backing_metadata": {"is_relief": True, "backing_z_range": (0, 15)},
    })
    assert [(b.start, b.stop, b.owner) for b in frame.bands] == [(0, 6, "backing"), (6, 10, "outline")]
    assert frame.mesh("outline", np.eye(4)).bounds[1, 2] == 10
