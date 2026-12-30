"""Printable cloisonné through the production voxel, mesh and export stages."""
import json
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import numpy as np
import pytest
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from config import ModelingMode
from core.pipeline import s06_voxel_building, s07_mesh_generation, s08_auxiliary_meshes, s09_export_3mf


def _scene(**options) -> dict:
    # These two saturated colors have the same OpenCV luminance (~76).
    yy, xx = np.indices((60, 80))
    labels = (xx >= 40).astype(np.int16)
    labels[(yy > 30) & (xx < 40)] = 2
    labels[15, 17] = 2
    material = np.repeat(labels[..., None], 3, axis=2)
    colors = np.array([[255, 0, 0], [0, 130, 0], [0, 0, 255]], dtype=np.uint8)
    ctx = dict(material_matrix=material, mask_solid=np.ones_like(labels, dtype=bool),
               matched_rgb=colors[labels], target_w=80, target_h=60, pixel_scale=0.2,
               spacer_thick=1.2, layer_height_mm=0.08, structure_mode="Single-sided",
               color_mode="4-Color", modeling_mode=ModelingMode.HIGH_FIDELITY,
               backing_color_id=-2, separate_backing=True, separate_backing_color_id=2,
               slot_names=["Red", "Green", "Blue"], preview_colors={
                   i: [*map(int, color), 255] for i, color in enumerate(colors)},
               enable_cloisonne=True, wire_width_mm=0.64, wire_height_mm=0.64)
    ctx.update(options)
    for stage in (s06_voxel_building, s07_mesh_generation, s08_auxiliary_meshes):
        ctx = stage.run(ctx)
        assert not ctx.get("error"), ctx.get("error")
    return ctx


def _section(mesh, z: float):
    """Positive-volume cross section, including islands and holes."""
    path = mesh.section(plane_normal=[0, 0, 1], plane_origin=[0, 0, z])
    if path is None:
        from shapely.geometry import Polygon
        return Polygon()
    from shapely.geometry import Polygon
    rings = [Polygon(line[:, :2]) for line in path.discrete]
    result = Polygon()
    for ring in rings:
        result = result.symmetric_difference(ring)
    return result


@pytest.mark.parametrize(("nozzle", "width", "expected"), [("0.4", 0.39, 0.45), ("0.2", 0.30, 0.30), ("0.4", 0.64, 0.64)])
def test_wire_is_printable_on_equal_luminance_seam_and_perimeter(nozzle, width, expected):
    ctx = _scene(nozzle_size=nozzle, wire_width_mm=width)
    assert ctx["cloisonne_design"].max_wire_thickness_mm <= 2.2 * width
    wire = _section(ctx["scene"].geometry["Wire"], 1.65)
    assert wire.intersection(LineString([(6, 9), (10, 9)])).length == pytest.approx(expected, abs=0.02)
    assert wire.intersection(LineString([(0, 9), (2, 9)])).length == pytest.approx(expected, abs=0.02)
    assert not wire.contains(Point(3.5, 8.9))  # one-pixel contaminant
    assert wire.contains(Point(8, 5.8))  # three-way node


def test_fill_and_wire_share_interfaces_and_gold_profile_has_a_shoulder():
    geometry = _scene()["scene"].geometry
    wire = geometry["Wire"]
    wall = _section(wire, 1.3)
    enamel = [_section(geometry[name], 1.3) for name in ("Red", "Green", "Blue")]
    assert wall.area > 0
    assert all(wall.intersection(p).area < 1e-5 for p in enamel)
    assert wall.union(unary_union(enamel)).area == pytest.approx(16 * 12, abs=0.001)
    assert _section(wire, 2.05).area < _section(wire, 1.80).area
    crown = _section(wire, wire.bounds[1, 2] - .0001)
    assert crown.intersection(LineString([(6, 9), (10, 9)])).length >= 1.3 * .4 - .001
    assert all(m.is_volume and np.all(np.bincount(m.edges_unique_inverse) == 2) for m in geometry.values())


def test_empty_cells_keep_the_same_continuous_floor_and_perforations():
    solid = np.ones((60, 80), bool)
    solid[20:32, 55:67] = False
    ctx = _scene(mask_solid=solid, cloisonne_fill_mode="empty", cloisonne_wire_profile="flat")
    objects = ctx["scene"].geometry
    assert set(objects) == {"Backing", "Wire"}
    assert all(m.is_volume for m in objects.values())
    assert objects["Wire"].bounds[0, 2] == pytest.approx(objects["Backing"].bounds[1, 2])
    assert not _section(objects["Wire"], 1.4).covers(Point(12, 7))
    assert not _section(objects["Backing"], 0.8).covers(Point(12, 7))
    assert _section(objects["Wire"], 1.3).area == pytest.approx(_section(objects["Wire"], 1.7).area)


@pytest.mark.parametrize("slicer", ["OrcaSlicer", "BambuStudio"])
@pytest.mark.parametrize(("width", "nozzle"), [(.4, "0.2"), (.4, "0.4"), (.64, "0.4"), (.8, "0.4")])
def test_native_project_has_dedicated_gold_slot_and_preserves_backing(
    slicer: str, width: float, nozzle: str, tmp_path: Path,
):
    ctx = _scene(wire_width_mm=width, nozzle_size=nozzle)
    dest = tmp_path / "wire.3mf"
    ctx.update(lut_path="", image_path="fixture.png", printer_id="bambu-x1c", slicer=slicer,
               export_only_3mf_path=str(dest))
    result = s09_export_3mf.run(ctx)
    assert not result.get("error"), result.get("error")
    with ZipFile(dest) as package:
        settings = json.loads(package.read("Metadata/project_settings.config"))
        parts = ET.fromstring(package.read("Metadata/model_settings.config")).findall(".//part")
        assignments = {}
        for part in parts:
            metadata = {m.get("key"): m.get("value") for m in part.findall("metadata")}
            assignments[metadata["name"]] = int(metadata["extruder"])
        palette = settings["filament_colour"]
        assert settings["nozzle_diameter"] == [nozzle]
        assert palette[assignments["Wire"] - 1].upper() == "#DAA520"
        assert assignments["Backing"] == assignments["Blue"]
        assert len(set(assignments[n] for n in ["Red", "Green", "Blue", "Wire"])) == 4


def test_closed_curved_motifs_and_islands_keep_all_their_recipes():
    yy, xx = np.indices((60, 80))
    labels = np.zeros_like(xx, dtype=np.int16)
    for x, y in ((15, 16), (40, 16), (65, 16), (27, 42), (53, 42)):
        labels[(xx-x)**2 + (yy-y)**2 < 64] = 1
    rgb = np.array([[200, 210, 220], [210, 150, 20]], dtype=np.uint8)[labels]
    ctx = _scene(matched_rgb=rgb, material_matrix=np.repeat(labels[..., None], 3, axis=2))
    islands = _section(ctx["scene"].geometry["Green"], 1.31)
    assert len(islands.geoms) == 5


def test_dust_outside_the_silhouette_does_not_create_an_unprintable_gold_part():
    solid = np.ones((60, 80), bool)
    solid[:, :10] = False
    solid[8, 1] = True  # detached 0.2 mm dot, smaller than a 0.4 mm nozzle
    ctx = _scene(mask_solid=solid)
    for mesh in ctx["scene"].geometry.values():
        assert mesh.bounds[0, 0] >= 2.0 - 1e-6


def test_material_archive_uses_the_selected_nonzero_backing_and_actual_source_recipes():
    ctx = _scene(material_source="material_archive", backing_color_id=2, separate_backing=False,
                 material_base_channel_idx=2, slot_names=["珊瑚", "松绿", "瓷白"],
                 preview_colors={0: [225, 40, 35, 255], 1: [22, 143, 111, 255], 2: [237, 238, 234, 255]})
    objects = ctx["scene"].geometry
    assert set(objects) == {"珊瑚", "松绿", "瓷白", "Wire"}
    assert _section(objects["瓷白"], 0.6).area == pytest.approx(192)
    assert all(m.is_volume for m in objects.values())


def test_api_defaults_and_manual_fill_forward_without_changing_existing_calls():
    from api.routers.converter.generation_params import build_generation_worker_params
    from api.schemas.converter import ConvertGenerateRequest
    from pydantic import ValidationError
    data = dict(session_id="test", lut_name="test")
    old = ConvertGenerateRequest(**data)
    assert not old.enable_cloisonne
    assert (old.cloisonne_fill_mode, old.cloisonne_wire_profile) == ("printed", "bevel")
    new = ConvertGenerateRequest(**data, enable_cloisonne=True, cloisonne_fill_mode="empty",
                                 cloisonne_wire_profile="flat")
    params = build_generation_worker_params(new)
    assert (params["cloisonne_fill_mode"], params["cloisonne_wire_profile"]) == ("empty", "flat")
    with pytest.raises(ValidationError):
        ConvertGenerateRequest(**data, cloisonne_fill_mode="typo")


def test_unfillable_stroke_inside_a_petal_is_absorbed_into_its_enamel():
    labels = np.zeros((60, 80), dtype=np.int16)
    labels[10:50, 10:70] = 1
    labels[10:36, 39:41] = 0  # 5.2 mm ink stroke, 0.4 mm wide and linked to the ground
    colors = np.array([[30, 85, 60], [245, 230, 170]], dtype=np.uint8)
    ctx = _scene(matched_rgb=colors[labels], material_matrix=np.repeat(labels[..., None], 3, axis=2))
    wire = _section(ctx["scene"].geometry["Wire"], 1.8)
    assert not wire.covers(Point(8, 7))
    assert not wire.covers(Point(6, 7))


def test_a_bundle_of_high_contrast_hairlines_cannot_become_a_gold_plate():
    import shapely
    from core.cloisonne import build_design

    y, x = np.indices((120, 160))
    ids = np.zeros_like(x)
    ids[:, 88:] = 1
    band = (x > 40) & (x < 112) & (y > 12) & (y < 92)
    ids[band] = 2 + ((x[band] + y[band] // 3) // 3) % 3
    colors = np.array([[218, 181, 140], [50, 115, 136], [55, 105, 119],
                       [202, 214, 216], [112, 151, 160]], np.uint8)
    design = build_design(colors[ids], np.ones_like(x, bool), ids[..., None], .1, .64, .4)
    diameter = 2 * shapely.maximum_inscribed_circle(design.wire, tolerance=.005).length
    assert diameter <= 2.2 * design.width
    assert design.max_wire_thickness_mm <= 2.2 * design.width
    assert 0 < design.wire.area < .25 * 16 * 12
    assert len(design.cells) >= 2


def test_printed_shading_survives_inside_a_single_enamel_cell_without_an_extra_wire(tmp_path):
    from core.cloisonne import build_design
    from PIL import Image
    ids = np.zeros((70, 90), np.int16)
    ids[:, 45:] = 1
    rgb = np.array([[76, 139, 155], [52, 109, 129]], np.uint8)[ids]
    guide = np.full_like(rgb, [88, 140, 151])
    design = build_design(rgb, np.ones(ids.shape, bool), ids[..., None], .1, .64, .4,
                          source_rgb=guide)
    assert len(design.cells) == 1
    assert {p.recipe for p in design.fills} == {(0,), (1,)}
    assert not design.wire.covers(Point(4.5, 3.5))
    assert unary_union([p.footprint for p in design.fills]).symmetric_difference(
        design.cells[0].footprint).area < 1e-6

    source = tmp_path / "unmatched.png"
    Image.fromarray(guide).save(source)
    ctx = _scene(matched_rgb=rgb, material_matrix=np.repeat(ids[..., None], 3, axis=2),
                 target_w=90, target_h=70, mask_solid=np.ones(ids.shape, bool), pixel_scale=.1,
                 image_path=source)
    assert _section(ctx["scene"].geometry["Red"], 1.3).covers(Point(2.5, 3.5))
    assert _section(ctx["scene"].geometry["Green"], 1.3).covers(Point(6.5, 3.5))


def test_detached_silhouette_without_room_for_an_enamel_cell_is_reported():
    from core.cloisonne import build_design
    mask = np.zeros((60, 80), bool)
    mask[:, :50] = True
    mask[20:27, 64:76] = True
    with pytest.raises(ValueError, match="too narrow"):
        build_design(np.zeros((*mask.shape, 3), np.uint8), mask,
                     np.zeros((*mask.shape, 1), np.int16), .1, .64, .4)


def test_main_source_contour_survives_when_two_hues_match_the_same_filament_recipe():
    from core.cloisonne import build_design
    rgb = np.full((80, 100, 3), [164, 159, 147], np.uint8)
    guide = np.full_like(rgb, [52, 139, 169])
    guide[:, 50:] = [225, 171, 136]
    design = build_design(rgb, np.ones(rgb.shape[:2], bool), np.zeros((80, 100, 3), np.int16),
                          .1, .64, .4, source_rgb=guide)
    assert len(design.cells) == 2
    assert design.wire.covers(Point(5, 4))


def test_swapping_optical_layers_at_four_way_pigment_junction_keeps_closed_print_parts(tmp_path):
    from PIL import Image
    y, x = np.indices((60, 80))
    quadrants = (x >= 40).astype(int) + 2 * (y >= 30)
    palette = np.array([[32, 109, 211], [201, 120, 52], [180, 57, 95], [56, 146, 120]], np.uint8)
    recipes = np.array([[0, 1], [1, 0], [1, 0], [0, 1]], np.int16)
    original = tmp_path / "flat.png"
    Image.fromarray(np.full((60, 80, 3), 140, np.uint8)).save(original)
    ctx = _scene(image_path=original, matched_rgb=palette[quadrants], material_matrix=recipes[quadrants])
    assert len(ctx["cloisonne_design"].cells) == 1
    obj = ctx["scene"].geometry
    for name in ("Red", "Green"):
        mesh = obj[name]
        exported = mesh.vertices.astype(np.float32)
        assert mesh.is_volume and len(np.unique(exported, axis=0)) == len(exported)
    for z in (1.24, 1.32):
        red, green, wire = [_section(obj[name], z) for name in ("Red", "Green", "Wire")]
        assert red.intersection(green).area < 1e-5
        assert unary_union((red, green, wire)).area == pytest.approx(192., abs=.001)


def test_pinched_color_face_splits_into_two_printable_cells_with_a_full_width_septum():
    from core.cloisonne import _printable_panes
    face = Polygon([(0, 0), (2, 0), (3, .94), (4, 0), (6, 0), (6, 2),
                    (4, 2), (3, 1.06), (2, 2), (0, 2)])
    panes = _printable_panes(face, .64, .4, .1)
    assert len(panes) == 2
    assert panes[0].distance(panes[1]) >= .63
    assert all(p.area > 4 for p in panes)


def test_fine_nozzle_omits_a_cell_smaller_than_the_source_sampling_footprint():
    from core.cloisonne import _printable_panes
    # At 0.1 mm source sampling this 0.05 mm² cell was flooded by a real
    # 0.2 mm nozzle toolpath. A larger cell next to it remains usable.
    tiny = Point(0, 0).buffer(.13)
    real = Point(3, 0).buffer(.30)
    panes = _printable_panes(tiny.union(real), .30, .2, .1)
    assert len(panes) == 1
    assert panes[0].covers(Point(3, 0))


def test_four_way_junction_has_a_single_solid_center_and_four_closed_panes():
    y, x = np.indices((60, 80))
    ids = (x >= 40).astype(np.int16) + 2 * (y >= 30)
    colors = np.array([[237, 50, 25], [47, 192, 51], [34, 71, 203], [222, 207, 11]], np.uint8)
    ctx = _scene(matched_rgb=colors[ids], material_matrix=np.repeat((ids % 3)[..., None], 3, axis=2))
    assert len(ctx["cloisonne_design"].cells) == 4
    assert .64 < ctx["cloisonne_design"].max_junction_diameter_mm <= 2.2 * .64
    section = _section(ctx["scene"].geometry["Wire"], 1.75)
    assert section.covers(Point(8, 6).buffer(.31))
    assert len(section.interiors) == 4


def test_optional_clear_coat_follows_the_external_frame_and_top_of_wire():
    from types import SimpleNamespace
    ctx = _scene(enable_outline=True, outline_width=.6, enable_coating=True, coating_height_mm=.08,
                 resolved_coating_material=SimpleNamespace(name="Clear", rgb=[220, 230, 240]))
    objects = ctx["scene"].geometry
    coat = objects["Coating"]
    assert coat.is_volume
    assert _section(coat, 2.12).covers(Point(-.2, 6))
    assert _section(coat, 2.12).covers(Point(8, 8))
    assert _section(coat, 1.48).covers(Point(3, 8))


@pytest.mark.parametrize("archive", [False, True])
def test_native_svg_request_exports_the_wire_with_lut_and_material_archive(archive, tmp_path, monkeypatch):
    from core.converter import convert_image_to_3d
    path = tmp_path / "petal.svg"
    path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="80" height="60">'
                    '<rect width="80" height="60" fill="#006633"/>'
                    '<circle cx="32" cy="28" r="17" fill="#eeeeff"/></svg>')
    fixtures = Path(__file__).parent / "fixtures"
    monkeypatch.setenv("LUMINA_RUNTIME_CACHE_DIR", str(tmp_path / "cache"))
    dest = tmp_path / "wire.3mf"
    material = (dict(material_source="material_archive", selected_materials=["blue", "white", "red"],
                     materials_dir=str(fixtures / "dynamic_material_materials"),
                     material_layer_count=3, material_layer_height_mm=.08) if archive else {})
    result = convert_image_to_3d(
        str(path), str(fixtures / "lut_regression/bambulab_pla_basic_rybw.npy"),
        16, 1.2, "Single-sided", "4-Color", False, 4., 8., 2.5, None,
        modeling_mode=ModelingMode.VECTOR, enable_cloisonne=True, wire_width_mm=.64,
        separate_backing=True, printer_id="bambu-x1c", slicer="OrcaSlicer",
        export_only_3mf_path=str(dest), **material)
    assert dest.exists(), result
    with ZipFile(dest) as package:
        parts = ET.fromstring(package.read("Metadata/model_settings.config")).findall(".//part")
        names = {p.find("metadata[@key='name']").get("value") for p in parts}
    assert {"Backing", "Wire"} < names


def test_manually_assigned_equal_rgb_recipes_and_free_material_remain_distinct():
    rgb = np.full((60, 80, 3), [129, 140, 151], np.uint8)
    stacks = np.zeros((60, 80, 3), np.int16)
    stacks[:, 40:] = 2
    assigned = np.zeros(rgb.shape[:2], bool)
    assigned[:, 40:] = True
    ctx = _scene(matched_rgb=rgb, material_matrix=stacks, cloisonne_recipe_mask=assigned)
    assert _section(ctx["scene"].geometry["Blue"], 1.3).covers(Point(12, 6))
    assert _section(ctx["scene"].geometry["Red"], 1.3).covers(Point(4, 6))
    rgb[:, 40:] = [131, 140, 151]
    ctx = _scene(matched_rgb=rgb, material_matrix=stacks, free_color_set={"#838c97"})
    assert _section(ctx["scene"].geometry["Free_838c97"], 1.3).covers(Point(12, 6))
    assert "Blue" not in ctx["scene"].geometry


def test_legacy_mask_keeps_numeric_rgb_input_and_bool_grid_contract():
    from core.pipeline.processing_ops.wireframe_extractor import extract_wireframe_mask
    image = np.zeros((36, 40, 3), dtype=np.int32)
    image[:, 20:] = (235, 27, 91)
    mask = extract_wireframe_mask(image, .2, .6)
    assert mask.dtype == np.bool_ and mask.shape == (36, 40)
    assert mask[18, 0] and mask[18, 20] and not mask[18, 8]


def test_wire_slot_never_recolors_a_user_material_with_the_same_name():
    ctx = _scene(slot_names=["Wire", "Cloisonne Wire", "Blue"])
    geom = ctx["scene"].geometry
    assert set(geom) == {"Wire", "Cloisonne Wire", "Blue", "Backing", "Cloisonne Wire (2)"}
    assert geom["Wire"].visual.face_colors[0].tolist() == [255, 0, 0, 255]
    assert geom["Cloisonne Wire (2)"].visual.face_colors[0].tolist() == [218, 165, 32, 255]


def test_keychain_loop_seats_against_the_backing_wire_and_outline_with_an_open_bore():
    ctx = _scene(add_loop=True, enable_outline=True, outline_width=.6,
                 loop_info=dict(width_mm=6, length_mm=8, hole_dia_mm=2.5,
                                attach_x_mm=8, attach_y_mm=11.6, angle_deg=0, color_id=2))
    geometry = ctx["scene"].geometry
    loop = geometry["Keychain_Loop"]
    assert loop.is_volume and loop.metadata["bambu_material_name"] == "Blue"
    for z in (.6, 1.4, 1.8):
        section = _section(loop, z)
        solids = unary_union([_section(mesh, z) for name, mesh in geometry.items() if name != "Keychain_Loop"])
        assert section.intersection(solids).area < 1e-6
        assert section.distance(solids) < .001
        assert not section.covers(Point(8, 16.6))
        assert section.covers(Point(9.4, 16.6))


def test_keychain_loop_without_outline_avoids_optical_overlap_and_stays_joined():
    ctx = _scene(add_loop=True, enable_outline=False,
                 loop_info=dict(width_mm=6, length_mm=8, hole_dia_mm=2.5,
                                attach_x_mm=8, attach_y_mm=11.6, angle_deg=0, color_id=2))
    geometry = ctx["scene"].geometry
    loop = geometry["Keychain_Loop"]
    assert loop.is_volume
    for z in (.6, 1.4, 1.8):
        if not (loop.bounds[0, 2] < z < loop.bounds[1, 2]):
            continue
        section = _section(loop, z)
        solids = unary_union([_section(mesh, z) for name, mesh in geometry.items() if name != "Keychain_Loop"])
        colors = unary_union([
            _section(mesh, z) for name, mesh in geometry.items()
            if name not in {"Keychain_Loop", "Backing", "Wire", "Outline", "Coating"}
        ])
        assert section.intersection(colors).area < 1e-6
        assert section.distance(solids) < .001
        assert section.boundary.intersection(solids.boundary.buffer(.0002)).length >= .4


@pytest.mark.parametrize(("highlight", "visible"), [(125, True), (93, False)])
def test_compact_eye_mark_survives_local_contrast_but_soft_shading_merges(highlight, visible):
    from core.cloisonne import build_design

    y, x = np.indices((80, 120))
    labels = (x // 40).astype(np.int16)
    labels[(x - 20) ** 2 + (y - 40) ** 2 <= 10 ** 2] = 3
    colors = np.uint8([[85, 85, 85], [60, 128, 140], [180, 135, 60], [highlight] * 3])
    design = build_design(colors[labels], np.ones(labels.shape, bool), labels[..., None],
                          .1, .4, .2)
    marking = [cell for cell in design.cells if cell.footprint.covers(Point(2.05, 3.95))]
    assert len(marking) == 1
    assert (marking[0].recipe == (3,)) == visible


@pytest.mark.parametrize("field", ["solid", "stacks", "source_rgb", "recipe_mask", "rgb"])
def test_mismatched_or_empty_input_planes_explain_the_bad_field(field):
    from core.cloisonne import build_design

    args = dict(rgb=np.zeros((12, 18, 3), np.uint8), solid=np.ones((12, 18), bool),
                stacks=np.zeros((12, 18, 2), np.int16), pitch=.1, requested_width=.4, nozzle=.2)
    args[field] = {"solid": np.ones((12, 17), bool), "stacks": np.zeros((12, 18, 0), np.int16),
                   "source_rgb": np.zeros((12, 16, 3), np.uint8), "recipe_mask": np.ones((12, 15), bool),
                   "rgb": np.zeros((12, 18, 4), np.uint8)}[field]
    with pytest.raises(ValueError, match=field):
        build_design(**args)


@pytest.mark.parametrize("nozzle", ["NaN", "inf", "0", "-0.2", "fine"])
def test_cloisonne_api_rejects_unusable_nozzle_before_dispatch(nozzle):
    from api.schemas.converter import ConvertGenerateRequest
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="nozzle_size"):
        ConvertGenerateRequest(session_id="s", lut_name="lut", enable_cloisonne=True,
                               nozzle_size=nozzle)


def test_bead_wider_than_requested_thickness_cap_is_rejected_at_both_entry_points():
    from api.schemas.converter import ConvertGenerateRequest
    from core.cloisonne import build_design
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="wire_width_mm.*smaller nozzle"):
        ConvertGenerateRequest(session_id="s", lut_name="lut", enable_cloisonne=True,
                               wire_width_mm=.2)  # default 0.4 mm nozzle
    with pytest.raises(ValueError, match="wire_width_mm.*smaller nozzle"):
        build_design(np.zeros((40, 40, 3), np.uint8), np.ones((40, 40), bool),
                     np.zeros((40, 40, 1), np.int16), .2, .2, .4)


@pytest.mark.parametrize("width", [.40, .64, .80])
@pytest.mark.parametrize("nozzle", [.2, .4])
def test_requested_diameter_cap_on_multiway_junction(width, nozzle):
    y, x = np.indices((60, 80))
    labels = (x >= 40).astype(np.int16) + 2 * (y >= 30)
    colors = np.uint8([[255, 20, 0], [0, 195, 50], [30, 50, 225], [225, 211, 20]])
    ctx = _scene(matched_rgb=colors[labels], material_matrix=(labels % 3)[..., None],
                 wire_width_mm=width, nozzle_size=str(nozzle))
    assert len(ctx["cloisonne_design"].cells) == 4
    assert ctx["cloisonne_design"].max_wire_thickness_mm <= 2.2 * width


def test_transparent_banner_keeps_disconnected_backings_and_their_frames_registered():
    from core.cloisonne import build_design

    solid = np.zeros((26, 160), bool)
    solid[1:-1, 2:126] = True
    solid[4:-4, 135:156] = True
    y, x = np.indices(solid.shape)
    labels = ((x // 24 + y // 11) % 3).astype(np.int16)
    palette = np.uint8([[211, 186, 152], [45, 115, 121], [179, 192, 151]])
    rgb = palette[labels]
    args = dict(solid=solid, stacks=labels[..., None], pitch=.2, requested_width=.4, nozzle=.2)
    before = build_design(rgb, **args)
    rgb[~solid] = np.random.default_rng(17).integers(256, size=(int((~solid).sum()), 3))
    after = build_design(rgb, **args)
    assert before.wire.equals(after.wire)
    ctx = _scene(mask_solid=solid, target_w=160, target_h=26, matched_rgb=rgb,
                 material_matrix=labels[..., None], nozzle_size="0.2", wire_width_mm=.4)
    parts = ctx["scene"].geometry
    backing = _section(parts["Backing"], .6)
    wire = _section(parts["Wire"], 1.3)
    assert len(backing.geoms) == 2
    assert wire.difference(backing).area < 1e-6
    assert all(piece.intersection(wire).area > 0 for piece in backing.geoms)


def test_all_transparent_input_gives_an_actionable_error():
    from core.cloisonne import build_design

    with pytest.raises(ValueError, match="solid pixels"):
        build_design(np.zeros((8, 20, 3), np.uint8), np.zeros((8, 20), bool),
                     np.zeros((8, 20, 2), np.int16), .1, .4, .2)


def test_single_bead_branch_widens_only_as_it_joins_the_trunk():
    ctx = _scene(wire_width_mm=.4, nozzle_size="0.4")
    wire = _section(ctx["scene"].geometry["Wire"], 1.79)
    straight = wire.intersection(LineString([(7, 8), (9, 8)])).length
    landing = wire.intersection(LineString([(7, 6.2), (9, 6.2)])).length
    assert straight == pytest.approx(.45, abs=.01)
    assert 1.3 * .4 < landing < 2.2 * .4


def test_flat_generate_contract_exposes_bounds_defaults_and_round_trips():
    from api.routers.converter.generation_params import build_generation_worker_params
    from api.schemas.converter import ConvertGenerateRequest

    schema = ConvertGenerateRequest.model_json_schema()["properties"]
    for key, default, low, high in [("wire_width_mm", .4, .2, 1.2),
                                    ("wire_height_mm", .4, .04, 1.)]:
        assert (schema[key]["default"], schema[key]["minimum"], schema[key]["maximum"]) == (default, low, high)
    values = dict(enable_cloisonne=True, wire_width_mm=.8, wire_height_mm=.64,
                  cloisonne_fill_mode="empty", cloisonne_wire_profile="flat")
    request = ConvertGenerateRequest(session_id="s", lut_name="lut", nozzle_size="0.2 mm", **values)
    restored = ConvertGenerateRequest.model_validate_json(request.model_dump_json())
    params = build_generation_worker_params(restored)
    assert params["nozzle_size"] == "0.2"
    assert {k: params[k] for k in values} == values


@pytest.mark.parametrize("source", ["lineart", "structural", "svg", "palette"])
def test_wire_source_and_enamel_modes_reach_worker(source):
    from api.routers.converter.generation_params import build_generation_worker_params
    from api.schemas.converter import ConvertGenerateRequest
    from pydantic import ValidationError

    options = dict(session_id="r4", lut_name="test", enable_cloisonne=True)
    request = ConvertGenerateRequest(**options, cloisonne_wire_source=source, cloisonne_enamel_mode="optical")
    params = build_generation_worker_params(request)
    assert params["cloisonne_wire_source"] == source
    assert params["cloisonne_enamel_mode"] == "optical"
    for field in ("cloisonne_enamel_mode", "cloisonne_wire_source"):
        with pytest.raises(ValidationError):
            ConvertGenerateRequest(**options, **{field: "typo"})


def test_structural_wire_skips_smooth_ramp_and_encloses_three_disks():
    from core.cloisonne import build_design

    y, x = np.indices((180, 180))
    rgb = np.stack((x+32, y+40, 210-x//2), axis=-1).astype(np.uint8)
    for cx, cy in [(44, 55), (135, 55), (120, 135)]:
        rgb[(x-cx)**2 + (y-cy)**2 < 16**2] = [16, 20, 225]
    design = build_design(rgb, np.ones(x.shape, bool), x[..., None]*0, .2, .64, .4,
                          wire_source="structural", printed_fill=False)
    assert len(design.cells) == 4
    assert not design.wire.intersects(LineString([(2, 16), (34, 16)]))
    for cx, cy in [(44, 55), (135, 55), (120, 135)]:
        axis = LineString([(.2*cx, .2*(180-cy)), (.2*(cx+24), .2*(180-cy))])
        assert design.wire.intersection(axis).length == pytest.approx(.64, abs=.15)


def test_dark_brush_builds_one_wire_and_preserves_open_strokes():
    from core.cloisonne import build_design

    rgb = np.full((120, 140, 3), [220, 175, 125], dtype=np.uint8)
    rgb[25:36, 18:120] = 12
    rgb[25:36, 65] = [220, 175, 125]  # break smaller than half a bead
    design = build_design(rgb, np.ones(rgb.shape[:2], bool), rgb[:, :, :1]*0, .15, .64, .4,
                          wire_source="lineart", printed_fill=False)
    for x in (6.3, 9.8, 13.5):
        assert design.wire.intersection(LineString([(x, 10), (x, 16)])).length == pytest.approx(.64, abs=.08)


def test_optical_stack_survives_within_one_pane_in_actual_material_meshes():
    import shapely
    import manifold3d as m3d

    y, x = np.indices((60, 80))
    # Same visible RGB, three independent layer patterns, alternating pixels.
    recipes = np.stack((x % 2, y % 3, (x+y) % 3), axis=-1).astype(np.int16)
    flat = np.full((60, 80, 3), 215, dtype=np.uint8)
    ctx = _scene(matched_rgb=flat, material_matrix=recipes, cloisonne_wire_source="lineart")
    assert len(ctx["cloisonne_design"].cells) == 1
    inside = (x > 6) & (x < 73) & (y > 6) & (y < 53)
    px, py = (x[inside]+.5)*.2, (59.5-y[inside])*.2
    from core.cloisonne_optics import _polygons
    for slot, name in enumerate(ctx["slot_names"]):
        mesh = ctx["scene"].geometry[name]
        body = m3d.Manifold(m3d.Mesh64(np.array(mesh.vertices), np.uint64(mesh.faces)))
        for z in range(3):
            shape = _polygons(body.slice(1.2 + (2.5-z)*.08))
            actual = shapely.intersects_xy(shape, px, py)
            np.testing.assert_array_equal(actual, recipes[inside, z] == slot)

    painted = _scene(matched_rgb=flat, material_matrix=recipes, cloisonne_wire_source="lineart",
                     cloisonne_enamel_mode="flat")
    assert len(painted["cloisonne_design"].fills) == 1


def test_native_svg_follows_transformed_open_stroke_and_hole(tmp_path):
    from core.cloisonne import build_design

    path = tmp_path / "badge.svg"
    path.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 60 60">'
                    '<rect width="60" height="60" fill="red"/>'
                    '<path fill="blue" fill-rule="evenodd" d="M8 8H40V40H8Z M16 16H32V32H16Z"/>'
                    '<path transform="translate(0 6)" d="M8 44Q24 52 40 44" stroke="black" '
                    'stroke-width="4" fill="none"/></svg>')
    rgb = np.zeros((120, 120, 3), np.uint8)
    design = build_design(rgb, np.ones((120,120), bool), rgb[:,:,:1], .25, .64, .4,
                          wire_source="svg", svg_path=str(path), printed_fill=False)
    assert len(design.cells) == 3
    # At the Bézier midpoint the broad painted stroke becomes one requested bead.
    assert design.wire.covers(Point(12, 3))
    assert design.wire.intersection(LineString([(12, 1), (12, 6)])).length == pytest.approx(.64, abs=.03)
    with pytest.raises(ValueError, match="requires an SVG"):
        build_design(rgb, np.ones((120,120), bool), rgb[:,:,:1], .25, .64, .4, wire_source="svg")


def test_wire_geometry_is_independent_of_the_matched_pixel_stacks():
    from core.cloisonne import build_design

    y, x = np.indices((100, 140))
    source = np.full((100, 140, 3), 235, dtype=np.uint8)
    source[15:85, 35:105] = [30, 150, 120]
    mask = np.ones(x.shape, bool)
    recipes = (x % 3).astype(np.int16)[..., None]
    options = dict(pitch=.18, requested_width=.64, nozzle=.4, wire_source="structural", source_rgb=source)
    first = build_design(source, mask, recipes, **options)
    second = build_design(255-source, mask, 2-recipes, **options)
    assert len(first.cells) > 1
    assert first.wire.equals(second.wire)


def test_native_svg_round_hole_has_matching_vector_floor(tmp_path):
    path = tmp_path / "perforated.svg"
    path.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 60">'
                    '<path fill="red" fill-rule="evenodd" d="M0 0H80V60H0Z '
                    'M50 30a10 10 0 1 0 -20 0a10 10 0 1 0 20 0Z"/></svg>')
    y, x = np.indices((60, 80))
    solid = (x+0.5-40)**2 + (y+0.5-30)**2 >= 100
    ctx = _scene(image_path=str(path), target_width_mm=16, mask_solid=solid,
                 cloisonne_wire_source="svg", cloisonne_fill_mode="empty")
    floor = _section(ctx["scene"].geometry["Backing"], .5)
    metal = _section(ctx["scene"].geometry["Wire"], 1.5)
    assert metal.difference(floor).area < .0005
    assert 192-floor.area == pytest.approx(np.pi*2**2, abs=.12)
    assert not floor.contains(Point(8,6))


@pytest.mark.parametrize(("source", "enamel"), [
    ("structural", "optical"), ("structural", "flat"), ("svg", "auto"),
])
def test_printed_enamel_preview_tracks_the_exported_artwork(source, enamel, tmp_path, monkeypatch):
    import trimesh
    from core.pipeline import s11_glb_preview

    image = tmp_path / "art.svg"
    image.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 60">'
                     '<rect width="80" height="60" fill="red"/><circle cx="40" cy="30" r="15" fill="blue"/></svg>')
    ctx = _scene(image_path=str(image) if source == "svg" else None, target_width_mm=16,
                 modeling_mode=ModelingMode.VECTOR if source == "svg" else ModelingMode.HIGH_FIDELITY,
                 cloisonne_wire_source=source, cloisonne_enamel_mode=enamel, cloisonne_fill_mode="printed")
    original = ctx["scene"]
    wire = original.geometry["Wire"]
    artwork_vertices = wire.vertices.copy()
    output = tmp_path / "printed.3mf"
    ctx.update(image_path=str(image), export_only_3mf_path=str(output), printer_id="bambu-x1c")
    assert not s09_export_3mf.run(ctx).get("error")
    np.testing.assert_allclose(trimesh.transform_points(wire.vertices, ctx["cloisonne_bed_to_artwork"]),
                               artwork_vertices, atol=1e-10)
    printed_bytes = output.read_bytes()
    monkeypatch.setattr(s11_glb_preview, "OUTPUT_DIR", str(tmp_path))
    preview = trimesh.load_scene(s11_glb_preview.run(ctx)["glb_path"], process=False)
    assert output.read_bytes() == printed_bytes
    assert preview.geometry.keys() == original.geometry.keys()
    optical_parts = {name for name, mesh in original.geometry.items()
                     if mesh.metadata.get("lumina_print_role") == "optical_enamel"}
    assert bool(optical_parts) == (enamel != "flat")
    assert any(mesh.metadata.get("lumina_print_role") == "flat_enamel"
               for mesh in original.geometry.values()) == (enamel == "flat")
    for name, mesh in original.geometry.items():
        shown = preview.geometry[name]
        np.testing.assert_allclose(shown.triangles, mesh.triangles, atol=1e-5)
        if name in optical_parts:
            atlas = np.asarray(shown.visual.material.baseColorTexture)
            np.testing.assert_array_equal(atlas[:ctx["target_h"]], ctx["matched_rgb"])
            top = shown.faces[shown.face_normals[:, 2] > .9999]
            uv = shown.visual.uv[top].mean(axis=1)
            artwork_xy = trimesh.transform_points(shown.vertices[top].mean(axis=1), ctx["cloisonne_bed_to_artwork"])
            pixel_xy = uv * [atlas.shape[1], atlas.shape[0]] - [0, len(atlas) - ctx["target_h"]]
            np.testing.assert_allclose(pixel_xy * ctx["pixel_scale"], artwork_xy[:, :2], atol=2e-5)
        elif name == "Wire":
            assert shown.visual.material.name == "CloisonneWireGold"
        elif mesh.metadata.get("lumina_print_role") == "flat_enamel":
            material = shown.visual.material
            assert material.name == "FlatEnamel"
            assert (material.metallicFactor, material.roughnessFactor) == (0.0, 0.65)
            np.testing.assert_array_equal(material.baseColorFactor, mesh.visual.face_colors[0])
        else:
            np.testing.assert_array_equal(shown.visual.vertex_colors, mesh.visual.vertex_colors)


@pytest.mark.parametrize(("source", "width", "fine_resolution"),
                         [("structural", .64, True), ("lineart", .4, False)])
def test_bambu_separates_enamel_infill_from_arachne_wire(tmp_path, source, width, fine_resolution):
    ctx = _scene(cloisonne_wire_source=source, wire_width_mm=width)
    dest = tmp_path / "optical.3mf"
    ctx.update(lut_path="", image_path="fixture.png", printer_id="bambu-x1c", slicer="BambuStudio",
               export_only_3mf_path=str(dest))
    assert not s09_export_3mf.run(ctx).get("error")
    with ZipFile(dest) as package:
        settings = json.loads(package.read("Metadata/project_settings.config"))
        assert settings["wall_generator"] == "arachne"
        assert settings["detect_floating_vertical_shell"] == "0"
        assert (float(settings["resolution"]) <= .0005) == fine_resolution
        root = ET.fromstring(package.read("Metadata/model_settings.config"))
    for part in root.findall(".//part"):
        fields = {m.get("key"): m.get("value") for m in part.findall("metadata")}
        if fields["name"] in ("Wire", "Backing"):
            assert "wall_loops" not in fields
        else:
            assert fields["wall_loops"] == "0"


def test_optical_enamel_and_floor_share_a_slot_with_independent_wall_settings(tmp_path):
    ctx = _scene(cloisonne_wire_source="structural", separate_backing=False, backing_color_id=0)
    dest = tmp_path / "merged.3mf"
    ctx.update(lut_path="", image_path="fixture.png", printer_id="bambu-x1c", slicer="BambuStudio",
               export_only_3mf_path=str(dest))
    assert not s09_export_3mf.run(ctx).get("error")
    with ZipFile(dest) as package:
        fields = [{m.get("key"): m.get("value") for m in part.findall("metadata")}
                  for part in ET.fromstring(package.read("Metadata/model_settings.config")).findall(".//part")]
    parts = {f["name"]: f for f in fields}
    assert parts["Backing"]["extruder"] == parts["Red"]["extruder"]
    assert parts["Red"]["wall_loops"] == "0"
    assert "wall_loops" not in parts["Backing"]
    assert "wall_loops" not in parts["Wire"]


@pytest.mark.parametrize(("slicer", "style"), [("BambuStudio", "classic"), ("OrcaSlicer", "arachne")])
def test_empty_lineart_selects_slicer_wall_strategy(tmp_path, slicer, style):
    ctx = _scene(cloisonne_wire_source="lineart", cloisonne_fill_mode="empty")
    dest = tmp_path / "empty.3mf"
    ctx.update(lut_path="", image_path="fixture.png", printer_id="bambu-x1c", slicer=slicer,
               export_only_3mf_path=str(dest))
    assert not s09_export_3mf.run(ctx).get("error")
    with ZipFile(dest) as package:
        assert json.loads(package.read("Metadata/project_settings.config"))["wall_generator"] == style


def test_optical_section_ignores_lower_dimensional_piece_contacts():
    from core.cloisonne_mesh import _section as section
    from shapely.geometry import GeometryCollection, box

    lines = GeometryCollection([Point(5, 8), LineString([(1, 1), (2, 3)])])
    assert section(lines).is_empty()
    mixed = GeometryCollection([lines, GeometryCollection([box(0, 0, 2, 3), Point(4, 4)])])
    assert section(mixed).extrude(1.).volume() == pytest.approx(6.)


def test_legacy_mask_accepts_too_small_artwork_while_print_export_reports_the_field():
    import pickle
    from core.cloisonne import build_design
    from core.errors import CloisonneChamberError
    from core.pipeline.processing_ops.wireframe_extractor import extract_wireframe_mask

    rgb = np.zeros((3, 3, 3), dtype=np.uint8)
    mask = extract_wireframe_mask(rgb, .1, .64)
    assert mask.dtype == bool and mask.shape == (3, 3) and not mask.any()
    with pytest.raises(CloisonneChamberError) as caught:
        build_design(rgb, np.ones(rgb.shape[:2], bool), rgb[..., :1], .1, .64, .4)
    restored = pickle.loads(pickle.dumps(caught.value))
    assert restored.error_type == "cloisonne_no_printable_chamber"


def test_generation_limits_grid_and_curve_work_before_allocating(monkeypatch):
    from types import SimpleNamespace
    from core import cloisonne
    from core.cloisonne_structure import _stroke_path
    from core.errors import CloisonneBudgetError
    from shapely.geometry import box

    monkeypatch.setattr(cloisonne, "_MAX_GUIDE_PIXELS", 99)
    with pytest.raises(CloisonneBudgetError):
        cloisonne._check_image_budget((10, 10))
    monkeypatch.setattr(cloisonne, "_MAX_PARTITION_BYTES", 63)
    with pytest.raises(CloisonneBudgetError):
        cloisonne._repartition(box(0, 0, 1, 1), [], .64, .4, .1, np.zeros((1, 1, 3)), 0.)
    curve = SimpleNamespace(matrix=(1, 0, 0, 1, 0, 0), path_verbs=["move_to", "cubic_to", "line_to"],
                            path_points=[(0, 0), (1, 1), (1, 2), (2, 1), (3, 2)])
    with pytest.raises(CloisonneBudgetError):
        _stroke_path(curve, 1., .02, remaining=5)


def test_svg_generation_guide_obeys_the_render_budget(tmp_path, monkeypatch):
    from core import cloisonne
    from core.errors import CloisonneBudgetError

    path = tmp_path / "test.svg"
    path.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2 8"><rect width="2" height="8"/></svg>')
    monkeypatch.setattr(cloisonne, "_MAX_GUIDE_EDGE", 2)
    with pytest.raises(CloisonneBudgetError, match="viewBox"):
        cloisonne.source_guide({"image_path": str(path), "target_width_mm": 10}, (1, 1))


@pytest.mark.parametrize("source", ["lineart", "custom"])
def test_fitted_empty_loop_keeps_an_open_bore_and_watertight_serialized_faces(tmp_path, source):
    from PIL import Image, ImageDraw

    guide = tmp_path / "ink.png"
    ink = Image.new("L", (80, 60), "white")
    ImageDraw.Draw(ink).ellipse((12, 6, 67, 52), outline="black", width=3)
    ink.save(guide)
    ctx = _scene(cloisonne_wire_source=source, cloisonne_wire_map_path=str(guide), cloisonne_fill_mode="empty",
                 separate_backing=False, backing_color_id=0, add_loop=True,
                 loop_info=dict(width_mm=6, length_mm=8, hole_dia_mm=2.5,
                                attach_x_mm=8, attach_y_mm=11.6, angle_deg=0, color_id=0))
    dest = tmp_path / "loop.3mf"
    ctx.update(lut_path="", image_path="fixture.png", printer_id="bambu-x1c", slicer="BambuStudio",
               export_only_3mf_path=str(dest))
    assert not s09_export_3mf.run(ctx).get("error")
    with ZipFile(dest) as package:
        config = ET.fromstring(package.read("Metadata/model_settings.config"))
        part = next(p for p in config.findall(".//part")
                    if p.find("metadata[@key='name']").get("value") == "Keychain_Loop")
        mesh = next(obj.find("{*}mesh") for name in package.namelist() if "/Objects/" in name
                    for obj in ET.fromstring(package.read(name)).findall(".//{*}object")
                    if obj.get("id") == part.get("id"))
        v = np.asarray([[a.get(k) for k in ("x", "y", "z")] for a in mesh.findall(".//{*}vertex")], float)
        f = np.asarray([[a.get(k) for k in ("v1", "v2", "v3")] for a in mesh.findall(".//{*}triangle")], int)
    import trimesh
    exported = trimesh.Trimesh(v, f, process=False)
    assert exported.is_volume
    section = _section(exported, float(exported.bounds[:, 2].mean()))
    assert len(section.interiors) == 1
    predicates = pytest.importorskip("igl.predicates", reason="optional exact mesh audit")
    assert not len(predicates.find_self_intersections(v, f)[1])

@pytest.mark.parametrize("limit", [4, 24])
def test_native_wire_budget_precedes_native_polygon_analysis(tmp_path, monkeypatch, limit):
    from core import cloisonne_svg_budget, native_svg_adapter
    from core.cloisonne_structure import native_lines
    from core.errors import CloisonneBudgetError

    svg = tmp_path / "badge.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">'
                   '<circle cx="10" cy="10" r="9"/></svg>')
    monkeypatch.setattr(cloisonne_svg_budget, "MAX_SEGMENTS", limit)
    monkeypatch.setattr(native_svg_adapter, "analyze_native_svg", lambda *a, **kw: pytest.fail("allocated polygons"))
    if limit == 4:
        import lumina_svg_core
        monkeypatch.setattr(lumina_svg_core, "record_paint_commands", lambda *a: pytest.fail("allocated commands"))
    with pytest.raises(CloisonneBudgetError):
        native_lines(str(svg), 20, 20, 0.4)


def test_cold_svg_processor_rejects_before_rgba_allocation(tmp_path, monkeypatch):
    from core import cloisonne
    from core.errors import CloisonneBudgetError
    from core.pipeline.processing_ops.svg_rasterizer import resvg_py
    from core.pipeline import s02_image_processing

    svg = tmp_path / "badge.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"><circle r="1"/></svg>')
    monkeypatch.setattr(cloisonne, "_MAX_GUIDE_EDGE", 5)
    monkeypatch.setattr(resvg_py, "svg_to_bytes", lambda **kw: pytest.fail("allocated RGBA"))
    ctx = {"image_path": str(svg), "actual_lut_path": str(Path(__file__).parent / "fixtures/lut_regression/bambulab_pla_basic_rybw.npy"),
           "color_mode": "4-Color", "modeling_mode": ModelingMode.HIGH_FIDELITY,
           "target_width_mm": 20, "enable_cloisonne": True}
    with pytest.raises(CloisonneBudgetError):
        s02_image_processing.run(ctx)

def test_reused_svg_paths_share_one_command_budget(tmp_path, monkeypatch):
    from core import cloisonne_svg_budget as budget
    from core.errors import CloisonneBudgetError

    svg = tmp_path / "pair.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"><defs><circle id="eye" r="2"/></defs>'
                   '<use href="#eye" x="4"/><use href="#eye" x="12"/></svg>')
    monkeypatch.setattr(budget, "MAX_SEGMENTS", 20)
    with pytest.raises(CloisonneBudgetError):
        budget.check_svg_source(str(svg))


def test_core_rejects_conflicting_wire_and_hole_compensation_before_loading_files():
    from core.errors import CloisonneHoleCompensationError
    from core.pipeline import coordinator, s01_input_validation

    ctx = {"image_path": "flower.svg", "lut_path": "palette.npy", "color_mode": "4-Color",
           "modeling_mode": ModelingMode.VECTOR, "enable_cloisonne": True, "svg_hole_compensation_enabled": True}
    for validate in (s01_input_validation.run, coordinator.run_raster_pipeline):
        with pytest.raises(CloisonneHoleCompensationError) as failure:
            validate(dict(ctx))
        assert failure.value.error_type == "cloisonne_svg_hole_compensation_conflict"


@pytest.mark.parametrize(("fill", "enamel"), [("printed", "auto"), ("printed", "flat"), ("empty", "auto")])
def test_custom_map_owns_wire_but_artwork_owns_enamel(tmp_path, fill, enamel):
    from PIL import Image, ImageDraw

    ink = Image.new("L", (80, 60), "white")
    ImageDraw.Draw(ink).line((20, 0, 20, 59), fill="black", width=3)
    path = tmp_path / "guide.png"
    ink.save(path)
    ctx = _scene(cloisonne_wire_source="custom", cloisonne_wire_map_path=str(path),
                 cloisonne_fill_mode=fill, cloisonne_enamel_mode=enamel)
    design = ctx["cloisonne_design"]
    assert len(design.cells) == 2
    assert design.pixel_recipes == (fill == "printed" and enamel == "auto")
    if fill == "empty":
        assert set(ctx["scene"].geometry) <= {"Backing", "Wire"}
    else:
        colors = {tuple(cell.rgb) for cell in design.fills}
        assert colors <= {(255, 0, 0), (0, 130, 0), (0, 0, 255)}
        assert len(colors) >= 2
    assert np.any(design.wire_mask((60, 80), .2)[30, 18:23])


@pytest.mark.parametrize(("mode", "tiled", "wall", "closing"), [
    ("flat", False, "classic", None), ("flat", True, "classic", None), ("optical", False, "arachne", None), ("optical", True, "arachne", "0.0001"),
])
def test_bambu_custom_wire_slicing_preserves_chamber_interfaces(tmp_path, mode, tiled, wall, closing):
    from PIL import Image, ImageDraw

    path = tmp_path / "ink.png"
    guide = Image.new("L", (160, 60), "white")
    ImageDraw.Draw(guide).line((40, 0, 40, 59), fill="black", width=3)
    guide.save(path)
    ctx = _scene(cloisonne_wire_source="custom", cloisonne_wire_map_path=str(path),
                 cloisonne_enamel_mode=mode, cloisonne_tiled_export=tiled, cloisonne_wire_map_box=(0, 0, .5, 1))
    dest = tmp_path / "custom.3mf"
    ctx.update(lut_path="", image_path="fixture.png", printer_id="bambu-x1c", slicer="BambuStudio",
               export_only_3mf_path=str(dest))
    assert not s09_export_3mf.run(ctx).get("error")
    with ZipFile(dest) as package:
        settings = json.loads(package.read("Metadata/project_settings.config"))
        assert settings["wall_generator"] == wall
        assert settings.get("slice_closing_radius") == closing


@pytest.mark.parametrize(("slicer", "profile", "width", "expected"), [
    ("BambuStudio", "bevel", .74, "0.0001"), ("BambuStudio", "flat", .74, None),
    ("BambuStudio", "bevel", .64, None), ("OrcaSlicer", "bevel", .74, None),
])
def test_structural_optical_crown_preserves_separate_slice_contours(tmp_path, slicer, profile, width, expected):
    ctx = _scene(cloisonne_wire_source="structural", cloisonne_wire_profile=profile,
                 wire_width_mm=width, wire_height_mm=.40, slicer=slicer)
    dest = tmp_path / "structural.3mf"
    ctx.update(image_path="artwork.png", printer_id="bambu-x1c", export_only_3mf_path=str(dest))
    assert not s09_export_3mf.run(ctx).get("error")
    with ZipFile(dest) as package:
        settings = json.loads(package.read("Metadata/project_settings.config"))
    assert settings["wall_generator"] == "arachne"
    assert settings.get("slice_closing_radius") == expected


@pytest.mark.parametrize("source", ["structural", "palette"])
@pytest.mark.parametrize("slicer", ["BambuStudio", "OrcaSlicer"])
def test_non_custom_optical_crop_retains_native_closing_radius(tmp_path, source, slicer):
    from PIL import Image
    from core.converter import convert_image_to_3d

    pixels = np.full((32, 32, 3), (255, 64, 0), dtype=np.uint8)
    pixels[:, :16] = (0, 132, 202)
    artwork, dest = tmp_path / "input.png", tmp_path / "crop.3mf"
    Image.fromarray(pixels).save(artwork)
    result = convert_image_to_3d(
        image_path=str(artwork), lut_path=str(Path(__file__).parent / "fixtures/lut_regression/bambulab_pla_basic_rybw.npy"),
        target_width_mm=24, spacer_thick=1.2, structure_mode="Single-sided", color_mode="4-Color (RYBW)",
        add_loop=False, loop_width=4, loop_length=8, loop_hole=2.5, loop_pos=None,
        modeling_mode=ModelingMode.HIGH_FIDELITY, printer_id="bambu-x1c", slicer=slicer, enable_cloisonne=True,
        cloisonne_wire_source=source, cloisonne_enamel_mode="optical", cloisonne_wire_map_box=(0, 0, .5, 1),
        wire_width_mm=.74, cloisonne_wire_profile="bevel",
        export_only_3mf_path=str(dest),
    )
    assert result[0], result[3]
    with ZipFile(dest) as package:
        assert json.loads(package.read("Metadata/project_settings.config")).get("slice_closing_radius") != "0.0001"


@pytest.mark.parametrize("piece", ["A2", "D2"])
def test_clipped_puzzle_bevel_keeps_a_closed_sloping_crown(piece):
    import shapely
    from core.cloisonne_mesh import _mesh, _wire_solid
    # Actual S06 wire footprints for the 212 mm, seed-zero 6 × 7 halo puzzle.
    fixture = Path(__file__).parent / "fixtures/cloisonne/puzzle_wire_6x7.json"
    shape = shapely.set_precision(shapely.geometry.shape(json.loads(fixture.read_text())[piece]), .0001)
    solid = _wire_solid(shape, .8, .06).simplify(.0002)
    mesh = _mesh(solid)
    assert mesh.is_volume and np.all(np.bincount(mesh.edges_unique_inverse) == 2)
    assert solid.slice(.799).area() < solid.slice(.741).area() < solid.slice(.73).area()
    predicates = pytest.importorskip("igl.predicates", reason="optional exact mesh audit")
    import igl
    vertices = mesh.vertices.astype(np.float32).astype(np.float64)
    assert igl.is_vertex_manifold(mesh.faces).all()
    assert not len(predicates.find_self_intersections(vertices, mesh.faces)[1])


def test_invalid_wire_geometry_has_an_actionable_domain_error():
    from core.cloisonne_mesh import _wire_solid
    from core.errors import CloisonneSolidError
    with pytest.raises(CloisonneSolidError, match="Self-intersection"):
        _wire_solid(Polygon([(0, 0), (1, 1), (0, 1), (1, 0)]), .8, .06)
