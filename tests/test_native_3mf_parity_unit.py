"""Native preview, root metadata and assembly contracts for exported projects."""

from datetime import date
import io
from pathlib import Path
import xml.etree.ElementTree as ET
import zipfile

import numpy as np
from PIL import Image
import pytest
import trimesh

from utils.bambu_3mf_writer import BambuStudio3MFWriter


SLICERS = [
    ("BambuStudio", "bambu-a1"), ("OrcaSlicer", "bambu-a1"),
    ("QIDIStudio", "qidi-q2"), ("ElegooSlicer", "elegoo-cc2"),
    ("AnycubicSlicerNext", "anycubic-kobra-x"), ("FlashStudio", "flashforge-ad5x"),
    ("SnapmakerOrca", "snapmaker-u1"), ("PrusaSlicer", "prusa-mk4s"),
]


def make_writer(output: Path, *, slicer="BambuStudio", printer="bambu-a1", **kwargs):
    writer = BambuStudio3MFWriter(
        str(output), slicer=slicer, printer_id=printer,
        enable_wipe_tower_auto_placement=False, **kwargs,
    )
    for i, color in enumerate(((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255))):
        if slicer == "PrusaSlicer" and i:
            break
        mesh = trimesh.creation.box((10, 10, .64))
        mesh.apply_translation((5 + 10 * (i % 2), 5 + 10 * (i // 2), .32))
        writer.add_mesh(mesh, f"Color {i}", color)
    return writer


def read_image(archive, name):
    image = Image.open(io.BytesIO(archive.read(name)))
    image.load()
    assert image.format == "PNG"
    assert image.size == (512, 512)
    return np.asarray(image.convert("RGBA"))


@pytest.mark.parametrize("cover", [None, Image.new("RGB", (240, 80), "red")])
def test_native_top_and_pick_share_bed_projection_with_or_without_cover(tmp_path, cover):
    output = tmp_path / "four colors.3mf"
    make_writer(output, cover_source=cover).export()
    with zipfile.ZipFile(output) as archive:
        top = read_image(archive, "Metadata/top_1.png")
        pick = read_image(archive, "Metadata/pick_1.png")
        assert np.array_equal(top[:, :, 3] > 0, pick[:, :, 3] > 0)
        assert np.array_equal(np.unique(pick.reshape(-1, 4), axis=0), [[0, 0, 0, 0], [1, 0, 0, 255]])
        assert len(np.unique(top.reshape(-1, 4), axis=0)) >= 5
        # A1 is 256 mm square: geometry centered at (128,128) spans 40 pixels.
        ys, xs = np.nonzero(pick[:, :, 3])
        assert (xs.min(), xs.max(), ys.min(), ys.max()) == (236, 275, 236, 275)
        if cover is None:
            for name in ("plate_1", "plate_no_light_1"):
                plate = read_image(archive, f"Metadata/{name}.png")
                assert len(np.unique(plate.reshape(-1, 4), axis=0)) >= 5


@pytest.mark.parametrize("slicer,printer", SLICERS)
def test_native_metadata_and_assembly_are_dialect_scoped(tmp_path, slicer, printer):
    output = tmp_path / "四色样件.3mf"
    writer = make_writer(output, slicer=slicer, printer=printer, metadata_date=date(2026, 12, 2))
    writer.export()
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None
        root = ET.fromstring(archive.read("3D/3dmodel.model"))
        values = {n.get("name"): n.text for n in root.findall("{*}metadata")}
        assert values["Application"]
        if slicer == "PrusaSlicer":
            assert "Thumbnail_Middle" not in values
            assert "Metadata/model_settings.config" not in archive.namelist()
            return
        assert values["CreationDate"] == values["ModificationDate"] == "2026-12-02"
        assert values["Title"] == "四色样件"
        for name in ("Thumbnail_Middle", "Thumbnail_Small"):
            assert values[name].lstrip("/") in archive.namelist()
        assert not any(values.get(name) for name in ("DesignModelId", "DesignProfileId", "DesignerUserId"))
        settings = ET.fromstring(archive.read("Metadata/model_settings.config"))
        items = settings.findall("assemble/assemble_item")
        assert len(items) == 1
        build = root.find("{*}build/{*}item")
        assert items[0].get("object_id") == build.get("objectid")
        assert items[0].get("instance_id") == "0"
        assert items[0].get("offset") == "0 0 0"
        assert np.array_equal(np.fromstring(items[0].get("transform"), sep=" "),
                              np.fromstring(build.get("transform"), sep=" "))


def test_projection_resolves_depth_holes_and_native_pick_bytes():
    from utils.bambu_3mf_cover import PlatePreviewRenderer

    renderer = PlatePreviewRenderer([[0, 0], [256, 0], [256, 256], [0, 256]])
    # Two crossing slopes require a per-pixel depth test, not part sorting.
    faces = np.array([[0, 1, 2]])
    first = np.array([[20, 20, 0], [100, 20, 8], [20, 100, 0]])
    second = np.array([[20, 20, 6], [100, 20, 0], [20, 100, 6]])
    for points, color, pick_id in ((first, (255, 0, 0), 0x040201), (second, (0, 0, 255), 9)):
        renderer.add_mesh(points, faces, color, pick_id)
    top, pick = renderer.images()
    top, pick = np.asarray(top), np.asarray(pick)
    assert tuple(pick[460, 50]) == (9, 0, 0, 255)
    assert tuple(pick[460, 170]) == (1, 2, 4, 255)
    assert tuple(top[460, 170]) == (255, 0, 0, 255)
    # Outside the triangle but inside its bounding box stays transparent.
    assert tuple(pick[330, 170]) == (0, 0, 0, 0)


def test_metadata_compatibility_preserves_native_assembly_and_real_resource_paths():
    from utils.slicer_3mf_metadata import complete_native_metadata

    xml = '<config><assemble><assemble_item object_id="5" instance_id="0" transform="1 0 0 0 1 0 0 0 1 4 6 8" offset="0 0 0" /></assemble></config>'
    description = {"root_model": {"metadata": [{"name": "Application", "value": "Native"}]},
                   "parts": [{"role": "model_settings", "path": "Metadata/model_settings.config", "content": xml},
                             {"resource_role": "thumbnail_middle", "path": "Custom/middle.png"}]}
    complete_native_metadata(description, {"assembly_id": 5}, {"thumbnail_middle": b"png"},
                             output_path="example.3mf", metadata_date=date(2026, 1, 2), title="Explicit title")
    assert description["parts"][0]["content"] == xml
    values = {m["name"]: m["value"] for m in description["root_model"]["metadata"]}
    assert values["Thumbnail_Middle"] == "/Custom/middle.png"
    assert "Thumbnail_Small" not in values
    assert values["Title"] == "Explicit title"
    assert values["Application"] == "Native"
    complete_native_metadata(description, {"assembly_id": 5}, {"thumbnail_middle": b"png"},
                             output_path="example.3mf", metadata_date=date(2026, 1, 2), title="Explicit title")
    assert len(description["root_model"]["metadata"]) == len(values)


@pytest.mark.parametrize("xml", ['<config><assemble /></config>', '<config><assemble><!--native--></assemble></config>'])
def test_existing_empty_native_assembly_is_preserved_byte_for_byte(xml):
    from utils.slicer_3mf_metadata import complete_native_metadata

    description = {"root_model": {"metadata": []}, "parts": [
        {"role": "model_settings", "path": "Metadata/model_settings.config", "content": xml}]}
    complete_native_metadata(description, {"assembly_id": 4}, {}, output_path="part.3mf")
    assert description["parts"][0]["content"] == xml


@pytest.mark.parametrize("transform", [[1, 0], [float("nan")] * 12, [float("inf")] * 12])
def test_legacy_assembly_rejects_invalid_coordinate_contract(transform):
    from utils.slicer_3mf_metadata import complete_native_metadata

    description = {"root_model": {"metadata": []}, "parts": [
        {"role": "model_settings", "path": "Metadata/model_settings.config", "content": '<config />'}]}
    with pytest.raises(ValueError, match="finite"):
        complete_native_metadata(description, {"assembly_id": 4, "transform": transform, "offset_mm": [0, 0, 0]},
                                 {}, output_path="part.3mf")


def test_projection_applies_rotation_translation_and_letterboxes_rectangular_bed():
    from utils.bambu_3mf_cover import PlatePreviewRenderer

    renderer = PlatePreviewRenderer([[0, 0], [256, 0], [256, 128], [0, 128]])
    mesh = trimesh.creation.box((20, 10, 1))
    renderer.add_mesh(mesh.vertices, mesh.faces, (120, 180, 20), 3,
                      [0, 1, 0, -1, 0, 0, 0, 0, 1, 128, 64, 0])
    _, pick = renderer.images()
    ys, xs = np.nonzero(np.asarray(pick)[:, :, 3])
    assert (xs.min(), xs.max(), ys.min(), ys.max()) == (246, 265, 236, 275)


def test_merged_export_renders_each_instance_with_distinct_pick_id(tmp_path):
    from utils.merged_bambu_3mf_writer import MergedBambu3MFWriter, MergedItem, MaterialSlot

    source = tmp_path / "source.3mf"
    make_writer(source).export()
    slots = tuple(MaterialSlot(i, f"Color {i}", color, "GFL00") for i, color in
                  enumerate(("#FF0000", "#00FF00", "#0000FF", "#FFFFFF")))
    output = tmp_path / "merged.3mf"
    items = [MergedItem(source_filename=f"piece {i}", source_3mf_path=source, slots=slots,
                        tx_mm=40.0 + i * 40, ty_mm=50.0) for i in range(2)]
    MergedBambu3MFWriter().write(items, output, printer_id="bambu-a1",
                               plate_width_mm=256, plate_depth_mm=256,
                               enable_wipe_tower_auto_placement=False)
    with zipfile.ZipFile(output) as archive:
        top = read_image(archive, "Metadata/top_1.png")
        pick = read_image(archive, "Metadata/pick_1.png")
        assert np.array_equal(top[:, :, 3] > 0, pick[:, :, 3] > 0)
        assert np.array_equal(np.unique(pick.reshape(-1, 4), axis=0),
                              [[0, 0, 0, 0], [1, 0, 0, 255], [2, 0, 0, 255]])
        root = ET.fromstring(archive.read("3D/3dmodel.model"))
        values = {n.get("name"): n.text for n in root.findall("{*}metadata")}
        assert values["Title"] == "merged"
        settings = ET.fromstring(archive.read("Metadata/model_settings.config"))
        assert len(settings.findall("assemble/assemble_item")) == 2


@pytest.mark.parametrize("vertices,faces", [
    ([], []), (np.array([]), np.array([])),
    (np.empty((0, 3)), np.empty((0, 3), dtype=int)),
    (np.zeros((3, 3)), []), ([], np.array([[0, 1, 2]])),
])
def test_empty_mesh_projection_is_a_noop(vertices, faces):
    from utils.bambu_3mf_cover import PlatePreviewRenderer

    renderer = PlatePreviewRenderer([[0, 0], [256, 0], [256, 256], [0, 256]])
    mesh = trimesh.creation.box((20, 20, 1))
    mesh.apply_translation((128, 128, 0))
    renderer.add_mesh(mesh.vertices, mesh.faces, (255, 0, 0), 1)
    before = renderer.png_bytes()
    renderer.add_mesh(vertices, faces, (0, 255, 0), 2)
    assert renderer.png_bytes() == before


@pytest.mark.parametrize("vertices,faces,field", [
    ([0, 0, 0], [[0, 0, 0]], "vertices"),
    ([[0, 0]], [[0, 0, 0]], "vertices"),
    (np.zeros((1, 3, 1)), [[0, 0, 0]], "vertices"),
    ([[0, 0, 0]], [0, 0, 0], "faces"),
    ([[0, 0, 0]], [[0, 0]], "faces"),
    ([[0, 0, 0]], np.zeros((1, 3, 1), dtype=int), "faces"),
])
def test_nonempty_mesh_projection_rejects_invalid_array_shapes(vertices, faces, field):
    from utils.bambu_3mf_cover import PlatePreviewRenderer

    renderer = PlatePreviewRenderer([[0, 0], [256, 0], [256, 256], [0, 256]])
    with pytest.raises(ValueError, match=rf"{field}.*\(N, 3\)"):
        renderer.add_mesh(vertices, faces, (255, 0, 0), 1)


@pytest.mark.parametrize("missing", [("transform",), ("offset_mm",), ("transform", "offset_mm")])
def test_legacy_assembly_reports_missing_coordinate_fields(missing):
    from utils.slicer_3mf_metadata import complete_native_metadata

    description = {"root_model": {"metadata": []}, "parts": [
        {"role": "model_settings", "path": "Metadata/model_settings.config", "content": '<config />'}]}
    request = {"assembly_id": 4, "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0],
               "offset_mm": [0, 0, 0]}
    for name in missing:
        request.pop(name)
    with pytest.raises(ValueError, match="Assembly.*missing") as error:
        complete_native_metadata(description, request, {}, output_path="part.3mf")
    assert all(name in str(error.value) for name in missing)
    assert description["parts"][0]["content"] == '<config />'


@pytest.mark.parametrize("cover", [None, Image.new("RGB", (240, 80), "red")])
@pytest.mark.parametrize("area", [None, [], ["invalid"]])
def test_missing_bed_keeps_cover_and_uses_unpickable_previews(tmp_path, cover, area):
    from utils.bambu_3mf_cover import CoverThumbnailBuilder
    from utils.bambu_3mf_writer import read_wipe_tower_placement_warnings

    output = tmp_path / "no-bed.3mf"
    writer = make_writer(output, cover_source=cover)
    writer.enable_wipe_tower_auto_placement = True
    template = writer._get_base_config_template()
    if area is None:
        template.pop("printable_area", None)
    else:
        template["printable_area"] = area
    writer._custom_template = template
    writer.export()

    assert read_wipe_tower_placement_warnings(output) == ["wipe_tower_manual_adjustment_required"]
    cover_bundle = CoverThumbnailBuilder().build(cover)
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None
        for name in ("top_1", "pick_1"):
            assert not read_image(archive, f"Metadata/{name}.png").any()
        assert archive.read("Metadata/plate_1.png") == cover_bundle.plate_main
        assert archive.read("Metadata/plate_no_light_1.png") == cover_bundle.plate_no_light
        root = ET.fromstring(archive.read("3D/3dmodel.model"))
        metadata = {n.get("name"): n.text for n in root.findall("{*}metadata")}
        assert metadata["Title"] == "no-bed"
        assert metadata["Thumbnail_Middle"].lstrip("/") in archive.namelist()
        assert ET.fromstring(archive.read("Metadata/model_settings.config")).find("assemble/assemble_item") is not None


@pytest.mark.parametrize("area", [
    None, [], np.empty((0, 2)), [[0, 0]], [[0, 0], [256, 256]],
    [[0, 0], [0, 0], [0, 0]], [[0, 0], [128, 0], [256, 0]],
    [[0, 0], [256, 0], [256, float("nan")]],
    [[0, 0], [256, 0], [256, float("inf")]],
])
def test_preview_rejects_unavailable_or_degenerate_bed_coordinates(area):
    from utils.bambu_3mf_cover import PlatePreviewRenderer

    with pytest.raises(ValueError, match="printable area"):
        PlatePreviewRenderer(area)
