"""Library GLBs must stand alone, including at UV and hard normal seams."""

from dataclasses import replace
import io
import json
from pathlib import Path
import struct
import zipfile

import numpy as np
from PIL import Image
import pytest
import shapely
import trimesh

from core.library import preview_glb as glb
from core.model_surface.footprint import build_surface_footprint


def _read(blob: bytes, euler: int = 2):
    magic, version, size, length, tag = struct.unpack_from("<4sIII4s", blob)
    assert (magic, version, size, tag) == (b"glTF", 2, len(blob), b"JSON")
    assert size <= 4 * 1024**2
    doc = json.loads(blob[20:20 + length])
    assert len(doc["scenes"]) == len(doc["nodes"]) == len(doc["meshes"]) == 1
    assert struct.unpack_from("<I4s", blob, 20 + length) == (size - length - 28, b"BIN\0")
    assert all(s["wrapS"] == s["wrapT"] == 33071 for s in doc["samplers"])

    def view(index):
        item = doc["bufferViews"][index]
        offset = length + 28 + item["byteOffset"]
        return blob[offset:offset + item["byteLength"]]

    def vectors(primitive, key):
        attr = doc["meshes"][0]["primitives"][primitive]["attributes"][key]
        acc = doc["accessors"][attr]
        assert acc["componentType"] == 5126
        return np.frombuffer(view(acc["bufferView"]), "<f4").reshape(acc["count"], -1)

    images = []
    for item in doc["images"]:
        assert item["mimeType"] == "image/png"
        image = Image.open(io.BytesIO(view(item["bufferView"])), formats=["PNG"])
        assert max(image.size) <= 2048
        images.append(np.array(image))
    assert sum(im.shape[0] * im.shape[1] for im in images) <= 4194304
    scene = trimesh.load(io.BytesIO(blob), file_type="glb", force="scene", process=False)
    mesh = scene.to_geometry()
    mesh.merge_vertices(merge_tex=True, merge_norm=True)
    assert mesh.is_watertight and mesh.is_winding_consistent and mesh.volume > 0
    assert mesh.euler_number == euler and len(mesh.faces) <= 150_000
    return mesh, images, vectors


def test_flat_and_printable_hole():
    art = Image.new("RGB", (42, 60), "#a04400")
    mesh, images, vectors = _read(glb.build_flat_preview_glb(120, 169.7, 1.6, art, "#203040"))
    assert len(mesh.faces) == 14
    np.testing.assert_allclose(mesh.extents * 1000, [120, 1.6, 169.7], atol=1e-5)
    assert images[0].shape == (60, 42, 3)
    np.testing.assert_allclose(vectors(0, "TEXCOORD_0"), [[0, 0], [1, 0], [0, 1], [1, 1]])
    ring = shapely.box(0, 0, 20, 30) - shapely.box(4, 5, 9, 6)
    mesh, _, _ = _read(glb.build_flat_preview_glb(20, 30, 2, art, "#FFFFFF", ring), euler=0)
    assert mesh.volume * 1e9 == pytest.approx(1190)


def test_faceted_filters_degenerate_triangles_and_sample_logo_footprint():
    degenerate = np.array([
        [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 0.0, 0.0]],
        [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
    ])
    part = glb._faceted(degenerate, "#FFFFFF")
    assert len(part.faces) == 1
    assert np.isfinite(part.normals).all()
    with pytest.raises(ValueError, match="non-degenerate"):
        glb._faceted(degenerate[:1], "#FFFFFF")

    # Non-rectangular transparent footprint (curved circle with collinear vertex & real sample_logo.png)
    curved = shapely.Point(15, 15).buffer(12, quad_segs=32)
    art = Image.new("RGB", (128, 128), "#2266cc")
    mesh, _, _ = _read(glb.build_flat_preview_glb(30, 30, 1.6, art, "#FFFFFF", curved))
    assert mesh.volume > 0

    logo_path = Path(__file__).resolve().parents[1] / "test_images" / "sample_logo.png"
    if logo_path.exists():
        import cv2
        rgba = np.array(Image.open(logo_path).convert("RGBA"))
        mask = (rgba[:, :, 3] > 0).astype(np.uint8)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        h, w = mask.shape
        scale = 60.0 / w
        polys = []
        for cnt in contours:
            pts = cnt.reshape(-1, 2)
            if len(pts) >= 3:
                poly = shapely.Polygon([(float(x) * scale, float(h - y) * scale) for x, y in pts]).buffer(0)
                if not poly.is_empty and poly.area > 1e-3:
                    polys.append(poly)
        footprint = shapely.unary_union(polys)
        blob = glb.build_flat_preview_glb(60.0, h * scale, 1.6, Image.fromarray(rgba[:, :, :3]), "#FFFFFF", footprint)
        assert len(blob) > 0 and blob[:4] == b"glTF"


def test_tilted_original_faces_with_hole_and_incomplete_match():
    ring = shapely.box(0, 0, 20, 20) - shapely.box(6, 6, 14, 14)
    base = trimesh.creation.extrude_polygon(ring, 3)
    ids = tuple(np.flatnonzero(base.face_normals[:, 2] > .999))
    base.apply_transform(trimesh.transformations.rotation_matrix(.63, [1, 0, 0]))
    fp = build_surface_footprint(base, ids)
    art = Image.new("RGBA", (100, 100), "#12ab34")
    art.paste((255, 255, 255, 0), (30, 30, 70, 70))
    art.paste((0, 0, 0, 0), (2, 2, 6, 6))
    mesh, images, vectors = _read(glb.build_surface_preview_glb(base, fp, art, "#F5F5F5"), euler=0)
    assert len(mesh.faces) == len(base.faces)
    assert tuple(images[0][31, 50]) == (18, 171, 52)
    assert tuple(images[0][4, 4]) == (245, 245, 245)
    np.testing.assert_allclose(np.ptp(vectors(0, "TEXCOORD_0"), axis=0), [1, 1])
    with pytest.raises(ValueError, match="Incomplete"):
        glb.build_surface_preview_glb(base, replace(fp, holes=()), art, "#F5F5F5")


def test_heightfield_wall_matches_physical_schedule_and_texel_centres():
    z = np.tile(np.linspace(.4, 3, 320), (240, 1))
    z[:, -8:] = 3  # Keep a level plateau through area downsampling.
    bands = [dict(start_z_mm=.6, end_z_mm=1.1, color="#FF0000"),
             dict(start_z_mm=1.1, end_z_mm=3., color="#0000FF")]
    mesh, images, vectors = _read(glb.build_heightfield_preview_glb(
        40, 30, z, Image.new("RGB", (320, 240)), "#123456", bands))
    assert mesh.extents[1] * 1000 == pytest.approx(3)
    strip = images[1][:, 0]
    levels = np.linspace(3, 0, len(strip))
    expected = np.full(strip.shape, [18, 52, 86], np.uint8)
    expected[levels >= .6] = [255, 0, 0]
    expected[levels >= 1.1] = [0, 0, 255]
    np.testing.assert_array_equal(strip, expected)
    height = vectors(1, "POSITION")[:, 1] * 1000
    v = vectors(1, "TEXCOORD_0")[:, 1]
    np.testing.assert_allclose(v, (0.5 + (len(strip) - 1) * (1 - height / 3)) / len(strip), atol=1e-6)
    assert v.min() >= .5 / len(strip) and v.max() == 1 - .5 / len(strip)


def test_budget_reduces_noisy_texture_or_rejects_oversize(monkeypatch):
    noise = np.random.default_rng(387).integers(0, 256, (1600, 1600, 3), np.uint8)
    image = Image.fromarray(noise)
    _, images, _ = _read(glb.build_flat_preview_glb(30, 30, 1, image, "#F5F5F5"))
    assert max(images[0].shape) < 1600
    monkeypatch.setattr(glb, "MAX_TRIANGLES", 13)
    with pytest.raises(ValueError, match="triangle"):
        glb.build_flat_preview_glb(30, 30, 1, image, "#FFFFFF")
    monkeypatch.setattr(glb, "MAX_TRIANGLES", 14)
    monkeypatch.setattr(glb, "MAX_BYTES", 30)
    with pytest.raises(ValueError, match="byte"):
        glb.build_flat_preview_glb(30, 30, 1, Image.new("RGB", (8, 8)), "#FFFFFF")


@pytest.mark.parametrize("mode", ["flat", "heightmap", "vector", "failed_preview", "flat_outline", "vector_outline"])
def test_worker_keeps_print_export_independent(tmp_path, monkeypatch, mode):
    from api.workers.converter_workers import worker_generate_model
    from config import ModelingMode
    from core.pipeline import library_preview, s09_export_3mf

    monkeypatch.setattr(library_preview, "TEMP_DIR", str(tmp_path))
    monkeypatch.setattr(s09_export_3mf, "MODELS_DIR", str(tmp_path))
    monkeypatch.setattr("config.MODELS_DIR", str(tmp_path))
    image = tmp_path / "art.png"
    Image.new("RGB", (20, 12), "#FF0000").save(image)
    params = dict(target_width_mm=20, spacer_thick=1.2, structure_mode="Single-sided",
                  color_mode="4-Color (RYBW)", color_layers=7, layer_height_mm=.08,
                  add_loop=False, loop_width=2, loop_length=2, loop_hole=1, loop_pos=None,
                  modeling_mode=ModelingMode.HIGH_FIDELITY)
    if mode == "failed_preview":
        def fail(*args):
            raise RuntimeError("GLB failed")
        monkeypatch.setattr(glb, "build_flat_preview_glb", fail)
    if mode == "heightmap":
        heights = tmp_path / "height.png"
        Image.fromarray(np.tile(np.linspace(10, 245, 20).astype("u1"), (12, 1))).save(heights)
        params.update(enable_relief=True, height_mode="heightmap", heightmap_path=str(heights),
                      heightmap_max_height=3.)
    if mode.endswith("_outline"):
        params.update(enable_outline=True, outline_width=1, enable_inner_outline=True, inner_outline_width=1)
        rgba = Image.new("RGBA", (20, 12), "#ff0000")
        rgba.paste((0, 0, 0, 0), (6, 3, 14, 9))
        rgba.save(image)
    if mode.startswith("vector"):
        hole = "M6 3H14V9H6Z" if mode.endswith("_outline") else ""
        image = tmp_path / "art.svg"
        image.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20" height="12">'
                         f'<path fill-rule="evenodd" d="M0 0H20V12H0Z {hole}" fill="#ff0000"/></svg>')
        params.update(modeling_mode=ModelingMode.VECTOR)
    lut = Path(__file__).parent / "fixtures/lut_regression/快造&4色PLA&RYBW.npy"
    result = worker_generate_model(str(image), str(lut), params)
    try:
        with zipfile.ZipFile(result["threemf_path"]) as archive:
            assert "3D/3dmodel.model" in archive.namelist()
            assert not any(n.endswith(".glb") for n in archive.namelist())
        if mode == "failed_preview":
            assert not result.get("library_preview_path")
        else:
            assert result["glb_path"] != result["library_preview_path"]
            outlined = mode.endswith("_outline")
            mesh, images, _ = _read(Path(result["library_preview_path"]).read_bytes(), euler=0 if outlined else 2)
            if outlined:
                printed = trimesh.load_scene(result["threemf_path"], process=False)
                np.testing.assert_allclose(mesh.extents[[0, 2]] * 1000, printed.extents[:2], atol=0.01)
                # SVG backing expands by 0.15 source units on each side before outlining.
                extra = .3 if mode == "vector_outline" else 0
                area = (22 + extra) * (14 + extra) - (6 - extra) * (4 - extra)
                assert mesh.volume / mesh.extents[1] * 1e6 == pytest.approx(area, abs=2)
                texture = images[0]
                assert not np.array_equal(texture[0, 0], texture[len(texture) // 2, texture.shape[1] // 5])
            elif mode == "heightmap":
                assert mesh.extents[1] * 1000 > 2.5
            else:
                assert len(mesh.faces) == 14
                if mode == "flat":
                    assert mesh.extents[1] * 1000 == pytest.approx(1.6)
    finally:
        for name in ("glb_path", "threemf_path", "library_preview_path"):
            if result.get(name):
                Path(result[name]).unlink(missing_ok=True)
