"""Unit tests for S11 geometry normalization helpers."""

from __future__ import annotations

import numpy as np
import pytest
from shapely.geometry import MultiPolygon, Polygon

from config import PrinterConfig
from core.pipeline.s11_glb_preview import _build_backing_plate_mesh, _iter_valid_polygons


def test_iter_valid_polygons_handles_polygon_and_multipolygon() -> None:
    poly_a = Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])
    poly_b = Polygon([(2, 2), (3, 2), (3, 3), (2, 3)])
    multi = MultiPolygon([poly_a, poly_b])

    out = list(_iter_valid_polygons(multi))
    assert len(out) == 2
    assert all(getattr(g, "geom_type", "") == "Polygon" for g in out)


def test_iter_valid_polygons_filters_empty_and_tiny() -> None:
    tiny = Polygon([(0, 0), (1e-4, 0), (1e-4, 1e-4), (0, 1e-4)])
    valid = Polygon([(0, 0), (2, 0), (2, 1), (0, 1)])

    out = list(_iter_valid_polygons(valid.buffer(0).union(tiny)))
    assert len(out) >= 1
    assert any(float(getattr(g, "area", 0.0)) > 1e-4 for g in out)


def test_build_backing_plate_mesh_uses_mask_shape_not_bounding_box() -> None:
    mask = np.array(
        [
            [True, False, False],
            [True, False, False],
            [True, True, True],
        ],
        dtype=bool,
    )

    mesh = _build_backing_plate_mesh(
        mask_solid=mask,
        height=mask.shape[0],
        pixel_scale=1.0,
        rgba=np.array([245, 245, 245, 255], dtype=np.uint8),
    )

    assert mesh is not None
    footprint_area = abs(float(mesh.volume)) / PrinterConfig.LAYER_HEIGHT
    bounds = mesh.bounds
    bbox_area = float((bounds[1, 0] - bounds[0, 0]) * (bounds[1, 1] - bounds[0, 1]))
    assert footprint_area == pytest.approx(float(np.count_nonzero(mask)), rel=0.05)
    assert footprint_area < bbox_area


@pytest.mark.parametrize("optical", [True, False], ids=["optical", "flat"])
def test_custom_printed_glb_keeps_wire_and_previews_the_enamel_recipe(tmp_path, monkeypatch, optical):
    import trimesh
    from shapely.geometry import box
    from core.cloisonne import CloisonneDesign, EnamelCell
    from core.pipeline import s11_glb_preview

    rgb = np.arange(36, dtype=np.uint8).reshape(3, 4, 3)
    cell = EnamelCell(box(0, 0, 4, 3), (0,), (56, 102, 111))
    design = CloisonneDesign([cell], box(0, 0, 1, 1), .64, .4, .64, .64, [cell], optical)
    scene = trimesh.Scene()
    enamel = trimesh.creation.box(extents=(4, 3, 1))
    offset = np.array([122., 106., 0.])
    enamel.apply_translation(offset + (2, 1.5, .5))
    enamel.visual.face_colors = [32, 64, 128, 255]
    enamel.metadata["lumina_print_role"] = "optical_enamel"
    scene.add_geometry(enamel, geom_name="Blue", node_name="Blue")
    wire = trimesh.creation.box()
    wire.visual.face_colors = [218, 165, 32, 255]
    scene.add_geometry(wire, geom_name="Wire", node_name="Wire")
    ctx = dict(scene=scene, cloisonne_parts_built=True, cloisonne_design=design,
               cloisonne_bed_to_artwork=trimesh.transformations.translation_matrix(-offset),
               matched_rgb=rgb, pixel_scale=1., cloisonne_wire_source="custom", cloisonne_fill_mode="printed")
    monkeypatch.setattr(s11_glb_preview, "OUTPUT_DIR", str(tmp_path))

    exported = trimesh.load_scene(s11_glb_preview.run(ctx)["glb_path"], process=False)
    surface = exported.geometry["Blue"]
    np.testing.assert_allclose(surface.triangles, enamel.triangles)
    assert enamel.visual.kind == "face"
    np.testing.assert_array_equal(exported.geometry["Wire"].visual.vertex_colors, wire.visual.vertex_colors)
    atlas = np.asarray(surface.visual.material.baseColorTexture)
    top = surface.face_normals[:, 2] > .99
    weights = np.array([.23, .31, .46])
    uv = np.einsum("i,nij->nj", weights, surface.visual.uv[surface.faces])
    sampled = atlas[(len(atlas) * (1 - uv[:, 1])).astype(int), (4 * uv[:, 0]).astype(int)]
    points = np.einsum("i,nij->nj", weights, surface.triangles[top]) - offset
    expected = rgb[(3 - points[:, 1]).astype(int), points[:, 0].astype(int)] if optical else [cell.rgb] * sum(top)
    np.testing.assert_array_equal(sampled[top], expected)
    assert (sampled[~top] == 255).all()
    colors = surface.visual.vertex_attributes["color"][surface.faces]
    assert (colors[top] == 255).all()
    assert (colors[~top] == [32, 64, 128, 255]).all()
    assert s11_glb_preview._cloisonne_preview_scene({**ctx, "cloisonne_fill_mode": "empty"}) is scene


@pytest.mark.parametrize("unavailable", ["cloisonne_design", "matched_rgb", "pixel_scale", "optical_enamel"])
def test_printed_preview_preserves_the_original_scene_without_optical_inputs(unavailable):
    import trimesh
    from types import SimpleNamespace
    from core.pipeline.s11_glb_preview import _cloisonne_preview_scene

    mesh = trimesh.creation.box()
    mesh.metadata["lumina_print_role"] = "backing" if unavailable == "optical_enamel" else "optical_enamel"
    scene = trimesh.Scene(mesh)
    ctx = dict(scene=scene, cloisonne_parts_built=True, cloisonne_wire_source="custom", cloisonne_fill_mode="printed",
               cloisonne_design=SimpleNamespace(pixel_recipes=True), matched_rgb=np.zeros((2, 2, 3), np.uint8),
               pixel_scale=0.2)
    ctx.pop(unavailable, None)
    assert _cloisonne_preview_scene(ctx) is scene

@pytest.mark.parametrize(("mode", "role"), [
    ("printed", "wire"), ("empty", "empty_lineart_wire"), ("empty", "custom_empty_wire"), ("printed", "custom_flat_wire"),
])
def test_wire_glb_has_clean_gold_and_crisp_shoulders(tmp_path, monkeypatch, mode, role):
    import json
    import struct
    import trimesh
    from core.pipeline import s11_glb_preview

    wire = trimesh.creation.cylinder(radius=1., height=.64, sections=8)
    wire.metadata["lumina_print_role"] = role
    wire.visual.face_colors = [218, 165, 32, 255]
    baseline = wire.triangles.copy()
    scene = trimesh.Scene()
    scene.add_geometry(wire, geom_name="Custom wire slot")
    monkeypatch.setattr(s11_glb_preview, "OUTPUT_DIR", str(tmp_path))
    ctx = s11_glb_preview.run(dict(scene=scene, cloisonne_parts_built=True, cloisonne_fill_mode=mode))
    with open(ctx["glb_path"], "rb") as stream:
        stream.seek(12)
        length, _ = struct.unpack("<II", stream.read(8))
        gltf = json.loads(stream.read(length))
    primitive = gltf["meshes"][0]["primitives"][0]
    assert "COLOR_0" not in primitive["attributes"]
    assert "NORMAL" in primitive["attributes"]
    material = gltf["materials"][primitive["material"]]
    assert material["name"] == "CloisonneWireGold"
    pbr = material["pbrMetallicRoughness"]
    assert pbr["baseColorFactor"] == pytest.approx([.91, .74, .35, 1.], abs=1/255)
    assert (pbr["metallicFactor"], pbr["roughnessFactor"]) == pytest.approx((.88, .25))
    shown = trimesh.load_scene(ctx["glb_path"], process=False).geometry["Custom wire slot"]
    np.testing.assert_allclose(shown.triangles, baseline, atol=1e-6)
    for corner in range(3):
        np.testing.assert_allclose(shown.vertex_normals[shown.faces[:, corner]], shown.face_normals, atol=1e-6)
    np.testing.assert_array_equal(wire.triangles, baseline)
    assert (wire.visual.face_colors == [218, 165, 32, 255]).all()


def test_preview_glb_reuse_requires_matching_signature_and_intact_file(tmp_path) -> None:
    from core.pipeline import s11_glb_preview

    path = tmp_path / "preview.glb"
    path.write_bytes(b"glTF" + (2).to_bytes(4, "little") + (20).to_bytes(4, "little") + b"\x00" * 8)
    ctx = {
        "matched_rgb": np.full((2, 2, 3), 7, dtype=np.uint8),
        "mask_solid": np.ones((2, 2), dtype=bool),
        "pixel_scale": 0.5,
        "layer_height_mm": 0.08,
    }
    signature = s11_glb_preview.preview_glb_input_signature(ctx)
    ctx["preview_glb_signature"] = signature
    assert s11_glb_preview.preview_glb_reuse_allowed(ctx, str(path))
    ctx["matched_rgb"] = np.full((2, 2, 3), 8, dtype=np.uint8)
    assert not s11_glb_preview.preview_glb_reuse_allowed(ctx, str(path))
    ctx["matched_rgb"] = np.full((2, 2, 3), 7, dtype=np.uint8)
    ctx["batch_preview"] = True
    assert not s11_glb_preview.preview_glb_reuse_allowed(ctx, str(path))
    path.write_bytes(b"broken")
    ctx["batch_preview"] = False
    assert not s11_glb_preview.preview_glb_reuse_allowed(ctx, str(path))
