"""High-fragmentation relative invariants for the v2 GLB mesh kernel.

Records (does not gate on absolute thresholds) ``mesh_loop_s`` / GLB size /
vertex count / face count for an adversarial high-fragmentation synthetic
input. Asserts only the relative invariants required by spec R11.6:

* The pipeline does not crash.
* ``mesh.is_watertight == True`` for the largest produced color mesh.
* Volume conservation: per-color volume sum equals
  ``count_nonzero(mask_solid) * pixel_scale**2 * total_layers * LAYER_HEIGHT``
  within 0.5 %.
* XY placement: the union of each color mesh's upward-facing triangles,
  projected onto XY, matches that color's source pixels (and all colors
  together match ``mask_solid``) with IoU >= 0.999 in world millimetres,
  and no two color footprints overlap. Shifted, mirrored or stacked meshes
  fail even when their volumes are right.

This test does NOT compare against the Reference_Image absolute thresholds —
those are reserved for ``profile_stage3.py`` (task 17). Skipped if v2 deps
absent.

Feature: glb-preview-mesh-kernel-optimization (v2)
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pytest
import shapely
import trimesh
from shapely.geometry import box


def _v2_deps_present() -> bool:
    return bool(
        importlib.util.find_spec("rasterio.features")
        and importlib.util.find_spec("manifold3d")
    )


_skip_no_v2 = pytest.mark.skipif(
    not _v2_deps_present(),
    reason="optional v2 deps (rasterio + manifold3d) not installed in this venv",
)


def _build_high_fragmentation_cache(seed: int = 11) -> dict:
    """Build a high-fragmentation synthetic image: >= 50 colors, >= 500 components.

    H/W chosen so the matched_rgb stays under the s11 SIMPLIFY_THRESHOLD
    (500_000 px) — we want the kernel hot path, not the downsample path.
    """
    rng = np.random.default_rng(seed)
    H, W = 256, 256
    matched_rgb = np.zeros((H, W, 3), dtype=np.uint8)
    # 60 distinct colors; sprinkle small 2x2..4x4 blobs so each color
    # contributes ~10 connected components.
    palette = []
    for i in range(60):
        r = int((i * 17) % 200 + 30)
        g = int((i * 53) % 200 + 30)
        b = int((i * 91) % 200 + 30)
        palette.append((r, g, b))
    placed = 0
    for color in palette:
        for _ in range(12):
            cw = int(rng.integers(2, 5))
            ch = int(rng.integers(2, 5))
            x0 = int(rng.integers(0, W - cw))
            y0 = int(rng.integers(0, H - ch))
            matched_rgb[y0 : y0 + ch, x0 : x0 + cw] = color
            placed += 1
    # Some single-pixel colored sprinkles for adversarial topology.
    for _ in range(200):
        y = int(rng.integers(0, H))
        x = int(rng.integers(0, W))
        c = palette[int(rng.integers(0, len(palette)))]
        matched_rgb[y, x] = c
    mask_solid = np.any(matched_rgb != 0, axis=2)
    return {
        "matched_rgb": matched_rgb,
        "mask_solid": mask_solid,
        "target_w": W,
        "target_h": H,
        "target_width_mm": 100.0,
    }


def _pixel_footprint(mask: np.ndarray, pixel_scale: float):
    """World-XY polygon of ``mask``; image row 0 is the top (largest world Y)."""
    height = mask.shape[0]
    boxes = []
    for row in range(height):
        edges = np.diff(np.concatenate(([0], mask[row].astype(np.int8), [0])))
        starts, stops = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
        y_low, y_high = (height - row - 1) * pixel_scale, (height - row) * pixel_scale
        boxes.extend(
            box(start * pixel_scale, y_low, stop * pixel_scale, y_high)
            for start, stop in zip(starts, stops)
        )
    return shapely.union_all(boxes)


def _top_face_footprint(mesh: trimesh.Trimesh):
    """Union of the mesh's upward-facing triangles projected onto XY."""
    upward = mesh.face_normals[:, 2] > 0.5
    return shapely.union_all(shapely.polygons(mesh.triangles[upward][:, :, :2]))


def _iou(left, right) -> float:
    return float(left.intersection(right).area / left.union(right).area)


@_skip_no_v2
def test_high_fragmentation_relative_invariants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    from core.pipeline.s11_glb_preview import generate_segmented_glb
    from core.pipeline import s11_glb_preview as s11
    from config import PrinterConfig

    monkeypatch.setattr(s11, "_V2_IMPORT_OK", None, raising=True)
    monkeypatch.setenv("LUMINA_GLB_KERNEL", "v2")

    cache = _build_high_fragmentation_cache()
    mask_pixel_count = int(cache["mask_solid"].sum())
    width = cache["target_w"]
    target_width_mm = cache["target_width_mm"]
    pixel_scale = target_width_mm / width  # mm/pixel
    # Preview_Native_Layers is hard-coded inside generate_segmented_glb to 25.
    preview_native_layers = 25
    layer_height_mm = float(PrinterConfig.LAYER_HEIGHT)

    out_path = tmp_path / "high_frag_v2.glb"
    glb_path = generate_segmented_glb(cache, str(out_path))
    assert glb_path is not None, "generate_segmented_glb returned no path"
    assert Path(glb_path).exists(), f"missing GLB: {glb_path}"
    glb_size = Path(glb_path).stat().st_size

    # Pull timings written back into cache.
    timings = cache.get("_segmented_glb_timings") or {}
    mesh_loop_s = float(timings.get("mesh_loop_s", 0.0))
    total_s = float(timings.get("total_s", 0.0))

    # Load back to count vertices / faces and inspect named meshes.
    scene = trimesh.load(glb_path, force="scene")
    total_vertex_count = 0
    total_face_count = 0
    color_meshes: list[trimesh.Trimesh] = []
    color_nodes: list[str] = []
    backing_mesh = None
    # ``nodes_geometry`` excludes the root and transform-only nodes.
    for node in scene.graph.nodes_geometry:
        transform, geom_name = scene.graph[node]
        geom = scene.geometry[geom_name].copy()
        geom.apply_transform(transform)
        total_vertex_count += int(len(geom.vertices))
        total_face_count += int(len(geom.faces))
        if node.startswith("color_"):
            color_meshes.append(geom)
            color_nodes.append(node)
        elif node == "backing_plate":
            backing_mesh = geom

    # === Recorded metrics (don't gate on absolute, just print for archive) ===
    metrics = {
        "mask_pixel_count": mask_pixel_count,
        "color_meshes": len(color_meshes),
        "mesh_loop_s": round(mesh_loop_s, 4),
        "total_s": round(total_s, 4),
        "glb_size_bytes": glb_size,
        "vertex_count": total_vertex_count,
        "face_count": total_face_count,
    }
    with capsys.disabled():
        print(f"\nhigh_fragmentation v2 metrics: {metrics}")

    # === Relative invariants (the only assertions) ===

    assert color_meshes, "expected at least one color_<hex> mesh"
    assert backing_mesh is not None, "expected backing_plate mesh"

    # R7.1: backing watertight + volume.
    expected_backing_volume = (
        mask_pixel_count * (pixel_scale ** 2) * layer_height_mm
    )
    backing_diff = abs(backing_mesh.volume - expected_backing_volume) / expected_backing_volume
    assert backing_mesh.is_watertight, "backing_plate must be watertight"
    assert backing_diff <= 0.005, (
        f"backing volume diff {backing_diff:.4%}: "
        f"got {backing_mesh.volume}, expected {expected_backing_volume}"
    )

    # R7.2: per-color watertight + summed volume.
    summed_color_volume = float(sum(m.volume for m in color_meshes))
    expected_color_volume = (
        mask_pixel_count * (pixel_scale ** 2) * preview_native_layers * layer_height_mm
    )
    color_vol_diff = abs(summed_color_volume - expected_color_volume) / expected_color_volume
    assert color_vol_diff <= 0.005, (
        f"summed color volume diff {color_vol_diff:.4%}: "
        f"got {summed_color_volume}, expected {expected_color_volume}"
    )
    for m in color_meshes:
        assert m.is_watertight, f"color mesh not watertight: vertices={len(m.vertices)}"

    # R7.3: real XY placement. Each color's projected top faces must sit on
    # exactly that color's source pixels, footprints must not overlap, and
    # together they must reproduce mask_solid.
    # Completeness first: every RGB present in mask_solid owns a color node, so
    # a rare few-pixel colour cannot vanish inside the 0.1% area tolerance below.
    source_colors = {
        "%02x%02x%02x" % tuple(int(v) for v in rgb)
        for rgb in np.unique(cache["matched_rgb"][cache["mask_solid"]], axis=0)
    }
    exported_colors = {node.removeprefix("color_")[:6].lower() for node in color_nodes}
    assert exported_colors == source_colors, (
        f"missing color nodes: {sorted(source_colors - exported_colors)}; "
        f"unexpected color nodes: {sorted(exported_colors - source_colors)}"
    )
    footprints = []
    for node, mesh in zip(color_nodes, color_meshes):
        hex_code = node.removeprefix("color_")[:6]
        rgb = np.array([int(hex_code[i : i + 2], 16) for i in (0, 2, 4)], dtype=np.uint8)
        source = _pixel_footprint(np.all(cache["matched_rgb"] == rgb, axis=2), pixel_scale)
        footprint = _top_face_footprint(mesh)
        assert not source.is_empty, f"{node} has no source pixels of colour {rgb.tolist()}"
        iou = _iou(footprint, source)
        assert iou >= 0.999, f"{node} XY footprint IoU vs its source pixels = {iou:.5f}"
        footprints.append(footprint)

    union = shapely.union_all(footprints)
    summed_area = float(sum(footprint.area for footprint in footprints))
    assert summed_area == pytest.approx(union.area, rel=1e-6), "color footprints overlap"
    expected_xy = _pixel_footprint(cache["mask_solid"], pixel_scale)
    assert expected_xy.area == pytest.approx(mask_pixel_count * pixel_scale ** 2, rel=1e-9)
    assert _iou(union, expected_xy) >= 0.999
    assert union.symmetric_difference(expected_xy).area <= 1e-3 * expected_xy.area
