from __future__ import annotations

import pytest
import trimesh

from core.model_surface.footprint import build_surface_footprint
from core.model_surface.selection import (
    list_planar_surface_candidates,
    select_planar_component,
)


def test_select_planar_component_finds_top_box_face():
    mesh = trimesh.creation.box(extents=(20.0, 10.0, 2.0))
    face_index = int(max(range(len(mesh.faces)), key=lambda i: mesh.face_normals[i][2]))

    selection = select_planar_component(mesh, face_index)

    assert selection.face_count == 2
    assert selection.area_mm2 == pytest.approx(200.0)
    assert selection.normal == pytest.approx((0.0, 0.0, 1.0))


def test_surface_footprint_preserves_rectangular_bounds():
    mesh = trimesh.creation.box(extents=(20.0, 10.0, 2.0))
    face_index = int(max(range(len(mesh.faces)), key=lambda i: mesh.face_normals[i][2]))
    selection = select_planar_component(mesh, face_index)

    footprint = build_surface_footprint(mesh, selection.face_indices)

    assert footprint.bounds_width_mm == pytest.approx(20.0)
    assert footprint.bounds_height_mm == pytest.approx(10.0)
    assert footprint.area_mm2 == pytest.approx(200.0)
    assert footprint.hole_count == 0


def test_surface_footprint_preserves_inner_hole():
    mesh = _flat_square_frame_mesh()

    footprint = build_surface_footprint(mesh, tuple(range(len(mesh.faces))))

    assert footprint.bounds_width_mm == pytest.approx(20.0)
    assert footprint.bounds_height_mm == pytest.approx(20.0)
    assert footprint.area_mm2 == pytest.approx(336.0)
    assert footprint.hole_count == 1


def test_surface_candidates_keep_slicer_style_pick_limit():
    mesh = _many_disconnected_plates_mesh(count=40)

    candidates = list_planar_surface_candidates(mesh)

    assert len(candidates) == 80
    assert candidates[0].area_mm2 >= candidates[-1].area_mm2

    pad = trimesh.creation.box(extents=(1, 1, .4)).apply_translation((-5, 0, 0))
    crowded = list_planar_surface_candidates(trimesh.util.concatenate([mesh, pad]))
    assert sum(c.area_mm2 == 1 for c in crowded) == 2


def _flat_square_frame_mesh() -> trimesh.Trimesh:
    rectangles = [
        (-10.0, -10.0, 10.0, -4.0),
        (-10.0, 4.0, 10.0, 10.0),
        (-10.0, -4.0, -4.0, 4.0),
        (4.0, -4.0, 10.0, 4.0),
    ]
    vertices: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    for minx, miny, maxx, maxy in rectangles:
        base = len(vertices)
        vertices.extend(
            [
                (minx, miny, 0.0),
                (maxx, miny, 0.0),
                (maxx, maxy, 0.0),
                (minx, maxy, 0.0),
            ]
        )
        faces.extend([(base, base + 1, base + 2), (base, base + 2, base + 3)])
    return trimesh.Trimesh(vertices=vertices, faces=faces, process=True)


def _many_disconnected_plates_mesh(count: int) -> trimesh.Trimesh:
    plates = []
    for index in range(count):
        plate = trimesh.creation.box(extents=(3.0, 3.0, 1.0))
        plate.apply_translation((index * 6.0, 0.0, 0.0))
        plates.append(plate)
    return trimesh.util.concatenate(plates)


def test_rank_thick_exterior_above_larger_thin_flange():
    from core.model_surface.assembly import OverlaySceneResult, orient_overlay_scene_for_print

    body = trimesh.creation.box(extents=(20, 20, 4))
    flange = trimesh.creation.box(extents=(24, 20, 0.2)).apply_translation((21, 0, -1.9))
    mesh = trimesh.boolean.union([body, flange], engine="manifold")
    best = list_planar_surface_candidates(mesh, max_candidates=1)[0]
    assert best.normal == pytest.approx((0, 0, 1))
    assert best.area_mm2 == pytest.approx(400)
    assert any(c.area_mm2 > 440 for c in list_planar_surface_candidates(mesh))

    scene = OverlaySceneResult(trimesh.Scene({"surface_base": mesh}), ["surface_base"], {})
    oriented = orient_overlay_scene_for_print(scene, "down", footprint=best.footprint)
    assert oriented.scene.metadata["model_surface_effective_face_orientation"] == "up"


def test_footprint_filters_only_island_dust_and_preserves_each_hole():
    import numpy as np
    import shapely

    ring = shapely.box(-5, -5, 5, 5) - shapely.box(-1, -1, 1, 1)
    left = trimesh.creation.extrude_polygon(ring, 2)
    right = left.copy().apply_translation((20, 0, 0))
    dust = trimesh.creation.box(extents=(.2, .2, 2)).apply_translation((40, 0, 1))
    mesh = trimesh.util.concatenate([left, right, dust])
    fp = build_surface_footprint(mesh, tuple(np.flatnonzero(mesh.face_normals[:, 2] > .99)))
    assert fp.hole_count == 2
    assert fp.bounds_width_mm == pytest.approx(30)
    assert fp.area_mm2 == pytest.approx(192)
    assert [len(part.interiors) for part in fp.to_shapely().geoms] == [1, 1]
