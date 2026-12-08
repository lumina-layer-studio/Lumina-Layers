"""Real writer-produced puzzle sources through the shared Fat Cat merge path.

Replaces hand-built legacy template fixtures: geometry, material identity,
unknown user fields, range XML, and final package descriptors all come from
actual supported source exports.
"""
from __future__ import annotations

import json
import io
from PIL import Image
from pathlib import Path
import zipfile
import xml.etree.ElementTree as ET

import pytest
import trimesh

from core.puzzle_3mf import PuzzlePiece3MFSource, assemble_puzzle_3mf
from utils.bambu_3mf_writer import BambuStudio3MFWriter
from utils.fatcat_metadata import (
    build_builtin_project_settings_request, compose_builtin_project_settings,
    read_source_metadata, select_metadata_target,
)
from utils.merged_bambu_3mf_writer import MaterialSlot

TARGETS = [('BambuStudio', 'bambu-h2d'), ('OrcaSlicer', 'bambu-h2d'),
           ('SnapmakerOrca', 'snapmaker-u1')]
PALETTE = ['Color', 'Unused', 'Backing']
COLORS = [(255, 0, 0), (0, 0, 0), (255, 255, 255)]


def _write_piece(path: Path, *, slicer: str, printer: str, density: int,
                 modifier: bool, user_source: bool = True, layer_height_mm: float = 0.08,
                 prime_volume: str | None = None, size: float = 16., fixed_tower_y: float | None = None) -> None:
    target = select_metadata_target(slicer=slicer, printer_id=printer,
        nozzle_size='0.4', device_profile_id=None, build_plate_id=None)
    materials = [{'name': name, 'colour': '#%02X%02X%02X' % color, 'material_type': 'PLA'}
                 for name, color in zip(PALETTE, COLORS)]
    project = json.loads(compose_builtin_project_settings(
        build_builtin_project_settings_request({}, materials, target=target))['project_settings_json'])
    # Each Bambu/Orca material can own multiple native variants. Set distinct
    # per-material values on those rows without corrupting the owner table.
    owners = project.get('filament_self_index')
    for key, values in (
        ('nozzle_temperature', ['217', '226', '235']),
        ('filament_flow_ratio', ['0.97', '1.03', '1.01']),
    ):
        project[key] = (
            [values[int(owner) - 1] for owner in owners]
            if owners else values
        )
    project['vendor_opaque_process'] = {'custom': ['retain', 17]}
    project['vendor_opaque_array'] = ['a', 'b', 'c']
    project['precise_outer_wall'] = '1'
    if prime_volume is not None:
        project['prime_volume'] = prime_volume
    if fixed_tower_y is not None:
        project.update(wipe_tower_x=['10'], wipe_tower_y=[str(fixed_tower_y)])
    writer = BambuStudio3MFWriter(output_path=str(path), settings={
        'layer_height': layer_height_mm, 'initial_layer_print_height': layer_height_mm,
    },
        printer_id=printer, slicer=slicer, nozzle_size='0.4',
        base_height_mm=4.8, color_height_mm=0.4, face_orientation='down',
        backing_infill_density_percent=density,
        enable_base_layer_height_modifier=modifier, enable_wipe_tower_auto_placement=fixed_tower_y is None)
    if user_source:
        writer._custom_template = project
    writer._set_project_palette(PALETTE, dict(zip(PALETTE, COLORS)))
    color = trimesh.creation.box(extents=(size, size, .4))
    color.apply_translation((size / 2, size / 2, .2))
    backing = trimesh.creation.box(extents=(size, size, 4.8))
    backing.apply_translation((size / 2, size / 2, 2.8))
    writer.add_mesh(color, PALETTE[0], COLORS[0])
    writer.add_mesh(backing, PALETTE[2], COLORS[2])
    writer.export()


def _overview():
    buffer = io.BytesIO()
    Image.new('RGB', (32, 32), (230, 180, 90)).save(buffer, format='PNG')
    return buffer.getvalue()


def _project(path):
    with zipfile.ZipFile(path) as archive:
        return json.loads(archive.read('Metadata/project_settings.config'))


def _ranges(path):
    with zipfile.ZipFile(path) as archive:
        if 'Metadata/layer_config_ranges.xml' not in archive.namelist():
            return None
        return ET.fromstring(archive.read('Metadata/layer_config_ranges.xml'))


@pytest.mark.parametrize('slicer,printer', TARGETS)
@pytest.mark.parametrize('modifier', [False, True])
@pytest.mark.parametrize('density', [20, 100])
def test_real_puzzle_preserves_user_process_slots_and_local_height_ranges(
    tmp_path, slicer, printer, modifier, density,
):
    """XY assembly cannot discard Z ranges or reconstruct materials from names."""
    sources = [tmp_path/'A1.3mf', tmp_path/'A2.3mf']
    for path in sources:
        _write_piece(path, slicer=slicer, printer=printer, density=density, modifier=modifier, layer_height_mm=0.04)
    output = tmp_path/'puzzle.3mf'
    target = select_metadata_target(slicer=slicer, printer_id=printer,
        nozzle_size='0.4', device_profile_id=None, build_plate_id=None)
    assemble_puzzle_3mf(
        piece_sources=[PuzzlePiece3MFSource('A1', str(sources[0]), 0, 0),
         PuzzlePiece3MFSource('A2', str(sources[1]), 20, 0)],
        piece_slots=[tuple(MaterialSlot(**slot)
            for slot in read_source_metadata(path, target=target)['slots'])
            for path in sources],
        output_path=str(output), preview_colors=dict(zip(PALETTE, COLORS)),
        slot_names=PALETTE, printer_id=printer, nozzle_size='0.4',
        slot_index_by_name=None, device_profile_id=None, build_plate_id=None,
        metadata_target=target,
        overview_png_bytes=_overview(),
    )
    first, final = _project(sources[0]), _project(output)
    assert float(final['layer_height']) == 0.04
    assert float(final['initial_layer_print_height']) == 0.04
    for key in ['nozzle_temperature', 'filament_flow_ratio', 'vendor_opaque_process',
                'vendor_opaque_array', 'precise_outer_wall', 'sparse_infill_density']:
        assert final[key] == first[key], key
    assert final['sparse_infill_density'] == f'{density}%'
    assert len(final['filament_settings_id']) == 3
    assert final['filament_colour'] == ['#FF0000', '#000000', '#FFFFFF']
    before, after = _ranges(sources[0]), _ranges(output)
    if before is None:
        assert after is None
    else:
        assert after is not None
        source_ranges = [ET.tostring(r) for r in before.find('object').findall('range')]
        objects = after.findall('object')
        assert len(objects) == 2
        assert len({o.get('id') for o in objects}) == 2
        for obj in objects:
            assert [ET.tostring(r) for r in obj.findall('range')] == source_ranges
        if density < 100:
            assert any(o.text == '100%' for o in after.findall('.//option[@opt_key="sparse_infill_density"]'))
        assert any(float(option.text) > .08 + 1e-6
                   for option in after.findall('.//option[@opt_key="layer_height"]')) is modifier
    with zipfile.ZipFile(output) as archive:
        root = ET.fromstring(archive.read('Metadata/model_settings.config'))
        parts = root.findall('.//part')
        assert len(parts) == 4
        # Each backing uses original palette slot 2 => native extruder 3.
        extruders = [m.get('value') for m in root.findall('.//part/metadata[@key="extruder"]')]
        assert extruders.count('3') == 2
        assert extruders.count('1') == 2
        assert 'Metadata/plate_1.png' in archive.namelist()
        model = ET.fromstring(archive.read('3D/3dmodel.model'))
        items = model.findall('.//{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}item')
        assert len(items) == 2
        assert len({i.get('objectid') for i in items}) == 2
        translations = [list(map(float, i.get('transform').split()))[-3:] for i in items]
        assert translations[1][0] - translations[0][0] == pytest.approx(20)
        assert all(t[2] == 0 for t in translations)


@pytest.mark.parametrize('slicer,printer', TARGETS)
def test_real_puzzle_can_disable_final_tower_planning(tmp_path, slicer, printer):
    source, output = tmp_path/'piece.3mf', tmp_path/'puzzle.3mf'
    _write_piece(source, slicer=slicer, printer=printer, density=20, modifier=True)
    target = select_metadata_target(slicer=slicer, printer_id=printer,
        nozzle_size='0.4', device_profile_id=None, build_plate_id=None)
    assemble_puzzle_3mf(piece_sources=[PuzzlePiece3MFSource('A1', str(source), 0, 0)],
        piece_slots=[tuple(MaterialSlot(**slot)
            for slot in read_source_metadata(source, target=target)['slots'])],
        output_path=str(output), preview_colors=dict(zip(PALETTE, COLORS)),
        slot_names=PALETTE, printer_id=printer, nozzle_size='0.4',
        slot_index_by_name=None, device_profile_id=None, build_plate_id=None,
        overview_png_bytes=None, metadata_target=target,
        enable_wipe_tower_auto_placement=False)
    with zipfile.ZipFile(output) as archive:
        placement = json.loads(archive.read('Metadata/lumina_wipe_tower_placement.json'))
    assert placement['enabled'] is False
    assert _project(output)['enable_prime_tower'] == '1'
    assert _ranges(output) is not None


def test_anycubic_puzzle_preserves_machine_scope_for_thin_layers(tmp_path: Path) -> None:
    slicer, printer = "AnycubicSlicerNext", "anycubic-kobra-x"
    source, output = tmp_path / "piece.3mf", tmp_path / "puzzle.3mf"
    _write_piece(source, slicer=slicer, printer=printer, density=100, modifier=False,
                 layer_height_mm=.04, user_source=False)
    target = select_metadata_target(slicer=slicer, printer_id=printer, nozzle_size="0.4",
                                    device_profile_id=None, build_plate_id=None)
    slots = tuple(MaterialSlot(**slot) for slot in read_source_metadata(source, target=target)["slots"])
    assemble_puzzle_3mf(
        piece_sources=[PuzzlePiece3MFSource(name, str(source), x, 0) for name, x in (("A1", 0), ("A2", 20))],
        piece_slots=[slots, slots], output_path=str(output), slot_names=PALETTE,
        preview_colors=dict(zip(PALETTE, COLORS)), slot_index_by_name=None, printer_id=printer,
        nozzle_size="0.4", device_profile_id=None, build_plate_id=None, metadata_target=target, overview_png_bytes=None,
    )
    project = _project(output)
    scopes = project["different_settings_to_system"]
    assert project["min_layer_height"] == ["0.04"]
    assert len(scopes) == len(project["filament_colour"]) + 2
    assert "min_layer_height" in scopes[-1].split(";")
    assert all("min_layer_height" not in scope.split(";") for scope in scopes[:-1])


def test_orca_puzzle_places_tower_using_native_default_or_selected_prime_volume(tmp_path: Path) -> None:
    slicer, printer = "OrcaSlicer", "bambu-p1s"
    target = select_metadata_target(
        slicer=slicer, printer_id=printer, nozzle_size="0.4", device_profile_id=None, build_plate_id=None,
    )
    tower_depths = {}
    for prime_volume in (None, "45", "30"):
        source, output = tmp_path / f"piece-{prime_volume}.3mf", tmp_path / f"puzzle-{prime_volume}.3mf"
        _write_piece(source, slicer=slicer, printer=printer, density=100, modifier=False, prime_volume=prime_volume)
        slots = tuple(MaterialSlot(**slot) for slot in read_source_metadata(source, target=target)["slots"])
        assemble_puzzle_3mf(
            piece_sources=[PuzzlePiece3MFSource(label, str(source), x, 0) for label, x in (("A1", 0), ("A2", 20))],
            piece_slots=[slots, slots], output_path=str(output), slot_names=PALETTE,
            preview_colors=dict(zip(PALETTE, COLORS)), slot_index_by_name=None,
            printer_id=printer, nozzle_size="0.4", device_profile_id=None, build_plate_id=None,
            metadata_target=target, overview_png_bytes=None,
        )
        with zipfile.ZipFile(output) as archive:
            placement = json.loads(archive.read("Metadata/lumina_wipe_tower_placement.json"))
        assert placement["placement_applied"]
        assert _project(output).get("prime_volume") == _project(source).get("prime_volume")
        if prime_volume is not None:
            assert _project(output)["prime_volume"] == prime_volume
        tower_depths[prime_volume] = placement["tower"]["estimated_depth_mm"]

    assert tower_depths[None] == tower_depths["45"] > tower_depths["30"]


_NS = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}

def test_unused_named_palette_slot_does_not_steal_another_material():
    from core.puzzle_3mf import _select_puzzle_palette_slots
    slots = [MaterialSlot(index, name, "#FFFFFF", "PLA") for index, name in enumerate(["Red", "Slot 2", "Blue", "White"])]
    result = _select_puzzle_palette_slots(
        piece_slots=[slots], slot_names=["Red", "Yellow", "Blue", "White"],
        preview_colors={}, slot_index_by_name={"White": 0, "Red": 1, "Yellow": 2, "Blue": 3},
    )[0]
    assert [slot.source_slot_index for slot in result] == [0, 1, 2, 3]
    assert [slot.slot_name for slot in result] == ["Red", "Yellow", "Blue", "White"]

def _metadata_value(element, key):
    return next((row.get("value") for row in element.findall("metadata") if row.get("key") == key), None)

@pytest.mark.parametrize("material_index", [1, 2, 3])
@pytest.mark.parametrize("numbered_names", [False, True])
@pytest.mark.parametrize("slicer,printer_id", [
    ("BambuStudio", "bambu-h2d"),
    ("OrcaSlicer", "bambu-h2d"),
    ("SnapmakerOrca", "snapmaker-u1"),
])
def test_single_material_piece_object_uses_its_global_extruder(
    tmp_path: Path, material_index: int, numbered_names: bool, slicer: str, printer_id: str,
) -> None:
    """Slicers must retain the material when collapsing a one-volume object."""

    slot_names = ["赛纳PLA蓝色", "纵维立方PLA红色", "赛纳PLA黄色", "Bambu PLA Basic 玉石白"]
    if numbered_names:
        # A merged palette can retain slot numbers from its original LUTs.
        slot_names = [f"Slot {4 - index} ({name})" for index, name in enumerate(slot_names)]
    palette = [(47, 49, 129), (182, 61, 68), (248, 224, 65), (255, 254, 252)]
    material_name = slot_names[material_index]
    piece_path = tmp_path / "single-material-piece.3mf"
    output_path = tmp_path / "puzzle.3mf"
    writer = BambuStudio3MFWriter(
        str(piece_path), printer_id=printer_id, slicer=slicer,
        enable_base_layer_height_modifier=False,
        enable_wipe_tower_auto_placement=False,
    )
    writer.add_mesh(trimesh.creation.box(extents=(10, 10, 2)), material_name, palette[material_index])
    writer.export()

    target = select_metadata_target(slicer=slicer, printer_id=printer_id,
        nozzle_size='0.4', device_profile_id=None, build_plate_id=None)
    assemble_puzzle_3mf(
        piece_sources=[PuzzlePiece3MFSource(
            label="C11", threemf_path=str(piece_path), offset_x_mm=10, offset_y_mm=10,
        )],
        output_path=str(output_path),
        piece_slots=[tuple(MaterialSlot(**slot)
            for slot in read_source_metadata(piece_path, target=target)['slots'])],
        preview_colors={index: (*rgb, 255) for index, rgb in enumerate(palette)},
        slot_names=slot_names, printer_id=printer_id, nozzle_size='0.4',
        slot_index_by_name=None, device_profile_id=None, build_plate_id=None,
        overview_png_bytes=None, metadata_target=target,
        enable_wipe_tower_auto_placement=False,
    )
    with zipfile.ZipFile(output_path) as archive:
        project = json.loads(archive.read("Metadata/project_settings.config"))
        settings = ET.fromstring(archive.read("Metadata/model_settings.config"))
        meshes = ET.fromstring(archive.read("3D/Objects/object_1.model"))
    assert project["filament_colour"] == ["#%02X%02X%02X" % rgb for rgb in palette]
    obj = settings.find("object")
    assert obj is not None
    parts = obj.findall("part")
    assert len(parts) == 1
    expected_extruder = str(material_index + 1)
    assert _metadata_value(parts[0], "name") == material_name
    assert _metadata_value(parts[0], "extruder") == expected_extruder
    assert _metadata_value(obj, "extruder") == expected_extruder
    mesh = meshes.find("m:resources/m:object", _NS)
    assert mesh is not None and mesh.get("pindex") == str(material_index)


@pytest.mark.parametrize("slicer,printer", TARGETS)
def test_separated_custom_puzzle_keeps_assembly_coordinates(tmp_path, slicer, printer):
    source, output = tmp_path / "piece.3mf", tmp_path / "plate.3mf"
    _write_piece(source, slicer=slicer, printer=printer, density=100, modifier=False)
    target = select_metadata_target(slicer=slicer, printer_id=printer,
        nozzle_size="0.4", device_profile_id=None, build_plate_id=None)
    slots = tuple(MaterialSlot(**slot) for slot in read_source_metadata(source, target=target)["slots"])
    assemble_puzzle_3mf(
        piece_sources=[PuzzlePiece3MFSource(label, str(source), x, 0) for label, x in (("A1", 0), ("A2", 13))],
        piece_slots=[slots, slots], output_path=str(output), slot_names=PALETTE,
        preview_colors=dict(zip(PALETTE, COLORS)), slot_index_by_name=None,
        printer_id=printer, nozzle_size="0.4", device_profile_id=None, build_plate_id=None,
        metadata_target=target, overview_png_bytes=None, separate_print_positions=True,
    )
    with zipfile.ZipFile(output) as archive:
        model = ET.fromstring(archive.read("3D/3dmodel.model"))
        metadata = ET.fromstring(archive.read("Metadata/model_settings.config"))
        placement = json.loads(archive.read("Metadata/lumina_wipe_tower_placement.json"))
    printed = [float(item.attrib["transform"].split()[9]) for item in model.findall("m:build/m:item", _NS)]
    assembled = [float(item.attrib["transform"].split()[9]) for item in metadata.findall("assemble/assemble_item")]
    assert printed[1] - printed[0] >= 16 + 6
    assert assembled == [0, 13]
    assert placement["placement_applied"]

@pytest.mark.parametrize("slicer", ["OrcaSlicer", "BambuStudio"])
@pytest.mark.parametrize(("printer", "piece_size", "auto_tower", "reason"), [
    ("bambu-x1c", 140., True, None),
    ("bambu-x1c", 260., True, "piece_exceeds_bed"),
    ("bambu-a1-mini", 200., True, "piece_exceeds_bed"),
    ("bambu-x1c", 32., False, "fixed_tower_clearance"),
])
def test_custom_puzzle_checks_the_native_bed_before_writing(tmp_path, slicer, printer, piece_size, auto_tower, reason):
    from core.errors import PuzzleLayoutError

    source, output = tmp_path / "source.3mf", tmp_path / "puzzle.3mf"
    _write_piece(source, slicer=slicer, printer=printer, density=100, modifier=False, size=piece_size,
                 fixed_tower_y=None if auto_tower else 255.)
    target = select_metadata_target(slicer=slicer, printer_id=printer,
                                    nozzle_size="0.4", device_profile_id=None, build_plate_id=None)
    slots = tuple(MaterialSlot(**slot) for slot in read_source_metadata(source, target=target)["slots"])
    args = dict(piece_sources=[PuzzlePiece3MFSource(label, str(source), x, 0)
                               for label, x in (("A1", 0), ("A2", piece_size))],
                piece_slots=[slots, slots], output_path=str(output), slot_names=PALETTE,
                preview_colors=dict(zip(PALETTE, COLORS)), slot_index_by_name=None,
                printer_id=printer, nozzle_size="0.4", device_profile_id=None, build_plate_id=None,
                metadata_target=target, overview_png_bytes=None, separate_print_positions=True)
    if reason:
        with pytest.raises(PuzzleLayoutError) as error:
            assemble_puzzle_3mf(**args, enable_wipe_tower_auto_placement=auto_tower)
        assert error.value.reason == reason
        if reason == "fixed_tower_clearance":
            assert "自动摆塔" in error.value.detail and "Enable automatic tower placement" in error.value.detail
        else:
            assert error.value.measurements["piece_size_mm"] == [piece_size, piece_size]
            assert "增加分格" in error.value.detail and "add grid divisions" in error.value.detail
        assert not output.exists()
        return

    assemble_puzzle_3mf(**args)
    with zipfile.ZipFile(output) as archive:
        model = ET.fromstring(archive.read("3D/3dmodel.model"))
        metadata = ET.fromstring(archive.read("Metadata/model_settings.config"))
        config = json.loads(archive.read("Metadata/project_settings.config"))
        plates = metadata.findall("plate")
        assert len(plates) == 2
        assert len(config["wipe_tower_x"]) == len(config["wipe_tower_y"]) == 2
        build = {v.get("objectid"): list(map(float, v.get("transform").split())) for v in
                 model.findall("m:build/m:item", _NS)}
        for i, plate in enumerate(plates):
            assert plate.find("metadata[@key='plater_id']").get("value") == str(i + 1)
            instance, = plate.findall("model_instance")
            placement = build[instance.find("metadata[@key='object_id']").get("value")]
            assert 0 <= placement[9] - i * 307.2 <= 256 - piece_size
            assert 0 <= placement[10] <= 256 - piece_size
            for item in plate.findall("metadata"):
                if item.get("key").endswith("_file"):
                    assert item.get("value") in archive.namelist()
        assembled = [float(a.get("transform").split()[9]) for a in metadata.findall("assemble/assemble_item")]
        assert assembled == [0, piece_size]


def test_puzzle_preserves_coating_free_color_and_standalone_backing_slots(tmp_path: Path) -> None:
    """Puzzle assembly must preserve auxiliary and Free Color base materials without KeyError."""
    from utils.bambu_3mf_writer import export_scene_with_slicer_metadata

    target = select_metadata_target(
        slicer="BambuStudio", printer_id="bambu-p1s",
        nozzle_size="0.4", device_profile_id=None, build_plate_id=None,
    )
    optical_palette = ["White", "Red", "Yellow", "Blue"]
    preview_colors = {
        0: [255, 255, 255, 255],
        1: [220, 20, 60, 255],
        2: [255, 230, 0, 255],
        3: [0, 100, 240, 255],
        "Backing": [255, 255, 255, 255],
        "Coating": [200, 200, 200, 255],
        "Free_22aa44": [34, 170, 68, 255],
    }

    def _make_piece(path: Path, *, include_free_color: bool, bind_backing_to_white: bool) -> None:
        scene = trimesh.Scene()
        valid_slots: list[str] = []
        for idx, name in enumerate(optical_palette):
            mesh = trimesh.creation.box(extents=(10.0, 10.0, 0.2))
            mesh.apply_translation((5.0, 5.0, 0.1 + idx * 0.2))
            scene.add_geometry(mesh, node_name=name, geom_name=name)
            valid_slots.append(name)
        backing = trimesh.creation.box(extents=(10.0, 10.0, 1.0))
        backing.apply_translation((5.0, 5.0, -0.5))
        backing.metadata["name"] = "Backing"
        backing.metadata["lumina_print_role"] = "backing"
        if bind_backing_to_white:
            backing.metadata["bambu_material_name"] = "White"
        scene.add_geometry(backing, node_name="Backing", geom_name="Backing")
        valid_slots.append("Backing")
        if include_free_color:
            free_mesh = trimesh.creation.box(extents=(4.0, 4.0, 0.2))
            free_mesh.apply_translation((5.0, 5.0, 0.9))
            free_mesh.metadata["name"] = "Free_22aa44"
            scene.add_geometry(free_mesh, node_name="Free_22aa44", geom_name="Free_22aa44")
            valid_slots.append("Free_22aa44")
        coating = trimesh.creation.box(extents=(10.0, 10.0, 0.08))
        coating.apply_translation((5.0, 5.0, 1.04))
        coating.metadata["name"] = "Coating"
        coating.metadata["bambu_material_name"] = "Coating"
        scene.add_geometry(coating, node_name="Coating", geom_name="Coating")
        valid_slots.append("Coating")
        export_scene_with_slicer_metadata(
            scene=scene,
            output_path=str(path),
            slot_names=valid_slots,
            preview_colors=preview_colors,
            project_slot_names=optical_palette,
            material_types={name: "PLA" for name in (*optical_palette, "Coating")},
            color_mode="4-Color (RYBW)",
            printer_id="bambu-p1s",
            slicer="BambuStudio",
            nozzle_size="0.4",
            coating_height_mm=0.08,
        )

    piece_a = tmp_path / "A1.3mf"
    piece_b = tmp_path / "A2.3mf"
    _make_piece(piece_a, include_free_color=True, bind_backing_to_white=True)
    _make_piece(piece_b, include_free_color=False, bind_backing_to_white=False)

    piece_slots = [
        tuple(MaterialSlot(**slot) for slot in read_source_metadata(path, target=target)["slots"])
        for path in (piece_a, piece_b)
    ]
    output = tmp_path / "combined_aux_puzzle.3mf"
    assemble_puzzle_3mf(
        piece_sources=[
            PuzzlePiece3MFSource("A1", str(piece_a), 0.0, 0.0),
            PuzzlePiece3MFSource("A2", str(piece_b), 20.0, 0.0),
        ],
        piece_slots=piece_slots,
        output_path=str(output),
        slot_names=optical_palette,
        preview_colors=preview_colors,
        slot_index_by_name={name: idx for idx, name in enumerate(optical_palette)},
        printer_id="bambu-p1s",
        nozzle_size="0.4",
        device_profile_id=None,
        build_plate_id=None,
        overview_png_bytes=None,
        metadata_target=target,
    )

    with zipfile.ZipFile(output) as archive:
        model_settings = ET.fromstring(archive.read("Metadata/model_settings.config"))
        parts_by_name: dict[str, list[str]] = {}
        for part in model_settings.findall(".//part"):
            name = _metadata_value(part, "name")
            extruder = _metadata_value(part, "extruder")
            assert name is not None and extruder is not None
            parts_by_name.setdefault(name, []).append(extruder)
        object_models = [n for n in archive.namelist() if n.startswith("3D/") and n.endswith(".model")]
        base_names: list[str] = []
        for model_name in object_models:
            root = ET.fromstring(archive.read(model_name))
            for base in root.findall(".//{http://schemas.microsoft.com/3dmanufacturing/material/2015/02}base"):
                pass
            for base in root.findall(".//m:basematerials/m:base", _NS):
                base_names.append(base.get("name") or "")

    assert "Coating" in base_names
    assert "Free_22aa44" in base_names
    assert "Backing" in base_names
    # Coating, Free_22aa44, and standalone Backing must never collapse onto slot 0 (extruder 1).
    assert parts_by_name["Coating"] == [str(base_names.index("Coating") + 1)] * 2
    assert parts_by_name["Free_22aa44"] == [str(base_names.index("Free_22aa44") + 1)]
    # Piece A1 bound Backing to White (extruder 1); Piece A2 used standalone Backing.
    assert sorted(parts_by_name["Backing"]) == sorted(["1", str(base_names.index("Backing") + 1)])


def test_merged_writer_resolves_mapped_base_material_alias_and_rejects_unmapped(tmp_path: Path) -> None:
    """Merged writer honors explicit source_slot_mappings for renamed base entries and fails closed when unmapped."""
    from utils.merged_bambu_3mf_writer import MergedBambu3MFWriter, MergedItem, MergedWriteError

    target = select_metadata_target(
        slicer="BambuStudio", printer_id="bambu-p1s",
        nozzle_size="0.4", device_profile_id=None, build_plate_id=None,
    )
    source = tmp_path / "source_piece.3mf"
    _write_piece(source, slicer="BambuStudio", printer="bambu-p1s", density=100, modifier=False)

    # Rewrite the source 3MF's <base> name at index 2 from "Backing" to a placeholder label "Slot 3".
    rewritten = tmp_path / "rewritten_piece.3mf"
    with zipfile.ZipFile(source, "r") as zin, zipfile.ZipFile(rewritten, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename.endswith(".model"):
                text = data.decode("utf-8").replace('name="Backing"', 'name="Slot 3"')
                data = text.encode("utf-8")
            zout.writestr(info, data)

    slots = tuple(MaterialSlot(**slot) for slot in read_source_metadata(source, target=target)["slots"])
    mapped_item = MergedItem(
        source_filename="A1",
        source_3mf_path=rewritten,
        slots=slots,
        tx_mm=0.0,
        ty_mm=0.0,
    )
    source_materials = [
        {"name": name, "colour": "#%02X%02X%02X" % color, "material_type": "PLA"}
        for name, color in zip(PALETTE, COLORS)
    ]

    output_ok = tmp_path / "merged_mapped.3mf"
    MergedBambu3MFWriter().write_puzzle(
        [mapped_item],
        output_ok,
        build_transforms=[[1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]],
        overview_png_bytes=None,
        metadata_target=target,
        printer_id="bambu-p1s",
        nozzle_size="0.4",
        device_profile_id=None,
        build_plate_id=None,
        enable_wipe_tower_auto_placement=True,
        source_materials=source_materials,
    )
    with zipfile.ZipFile(output_ok) as archive:
        model_settings = ET.fromstring(archive.read("Metadata/model_settings.config"))
        extruders = [m.get("value") for m in model_settings.findall(".//part/metadata[@key='extruder']")]
    assert sorted(extruders) == ["1", "3"]

    # Genuinely absent material (not in source_materials and not in item.slots) must still fail closed.
    incomplete_slots = tuple(slot for slot in slots if slot.slot_id != 2)
    unmapped_item = MergedItem(
        source_filename="A1",
        source_3mf_path=rewritten,
        slots=incomplete_slots,
        tx_mm=0.0,
        ty_mm=0.0,
    )
    with pytest.raises(MergedWriteError, match="Source base material is absent from the selected palette"):
        MergedBambu3MFWriter().write_puzzle(
            [unmapped_item],
            tmp_path / "merged_fail.3mf",
            build_transforms=[[1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]],
            overview_png_bytes=None,
            metadata_target=target,
            printer_id="bambu-p1s",
            nozzle_size="0.4",
            device_profile_id=None,
            build_plate_id=None,
            enable_wipe_tower_auto_placement=True,
            source_materials=source_materials[:2],
        )


def test_puzzle_4color_white_bound_backing_corner_piece_keeps_four_spools(tmp_path: Path) -> None:
    """A corner piece containing only a White-bound Backing mesh must not invent a 5th Backing spool."""
    from utils.bambu_3mf_writer import export_scene_with_slicer_metadata

    target = select_metadata_target(
        slicer="BambuStudio", printer_id="bambu-p1s",
        nozzle_size="0.4", device_profile_id=None, build_plate_id=None,
    )
    optical_palette = ["White", "Red", "Yellow", "Blue"]
    preview_colors = {
        0: [255, 255, 255, 255],
        1: [220, 20, 60, 255],
        2: [255, 230, 0, 255],
        3: [0, 100, 240, 255],
        "Backing": [255, 255, 255, 255],
    }

    def _make_piece(path: Path, *, backing_only: bool) -> None:
        scene = trimesh.Scene()
        valid_slots: list[str] = []
        if not backing_only:
            for idx, name in enumerate(optical_palette):
                mesh = trimesh.creation.box(extents=(10.0, 10.0, 0.2))
                mesh.apply_translation((5.0, 5.0, 0.1 + idx * 0.2))
                scene.add_geometry(mesh, node_name=name, geom_name=name)
                valid_slots.append(name)
        backing = trimesh.creation.box(extents=(10.0, 10.0, 1.0))
        backing.apply_translation((5.0, 5.0, -0.5))
        backing.metadata["name"] = "Backing"
        backing.metadata["lumina_print_role"] = "backing"
        backing.metadata["bambu_material_name"] = "White"
        scene.add_geometry(backing, node_name="Backing", geom_name="Backing")
        valid_slots.append("Backing")
        export_scene_with_slicer_metadata(
            scene=scene,
            output_path=str(path),
            slot_names=valid_slots,
            preview_colors=preview_colors,
            project_slot_names=optical_palette,
            material_types={name: "PLA" for name in optical_palette},
            color_mode="4-Color (RYBW)",
            printer_id="bambu-p1s",
            slicer="BambuStudio",
            nozzle_size="0.4",
        )

    piece_center = tmp_path / "center.3mf"
    piece_corner = tmp_path / "corner.3mf"
    _make_piece(piece_center, backing_only=False)
    _make_piece(piece_corner, backing_only=True)

    piece_slots = [
        tuple(MaterialSlot(**slot) for slot in read_source_metadata(path, target=target)["slots"])
        for path in (piece_center, piece_corner)
    ]
    # Confirm the corner piece's part-derived slot 0 label is "Backing" while its <base> is "White".
    assert piece_slots[1][0].slot_name == "Backing"

    output = tmp_path / "rybw_corner_backing.3mf"
    assemble_puzzle_3mf(
        piece_sources=[
            PuzzlePiece3MFSource("A1", str(piece_center), 0.0, 0.0),
            PuzzlePiece3MFSource("A2", str(piece_corner), 20.0, 0.0),
        ],
        piece_slots=piece_slots,
        output_path=str(output),
        slot_names=optical_palette,
        preview_colors=preview_colors,
        slot_index_by_name={name: idx for idx, name in enumerate(optical_palette)},
        printer_id="bambu-p1s",
        nozzle_size="0.4",
        device_profile_id=None,
        build_plate_id=None,
        overview_png_bytes=None,
        metadata_target=target,
    )

    project = _project(output)
    assert len(project["filament_colour"]) == 4
    with zipfile.ZipFile(output) as archive:
        model_settings = ET.fromstring(archive.read("Metadata/model_settings.config"))
        backing_extruders = [
            _metadata_value(part, "extruder")
            for part in model_settings.findall(".//part")
            if _metadata_value(part, "name") == "Backing"
        ]
    assert backing_extruders == ["1", "1"]


def test_puzzle_auxiliary_slot_ignores_air_and_propagates_material_type(tmp_path: Path) -> None:
    """Auxiliary detection ignores Air placeholders and propagates source filament_type."""
    from core.puzzle_3mf import _resolve_puzzle_auxiliary_slots
    from utils.bambu_3mf_writer import export_scene_with_slicer_metadata

    target = select_metadata_target(
        slicer="BambuStudio", printer_id="bambu-p1s",
        nozzle_size="0.4", device_profile_id=None, build_plate_id=None,
    )
    optical_palette = ["White", "Red"]
    preview_colors = {0: [255, 255, 255, 255], 1: [220, 20, 60, 255], "Coating": [200, 200, 200, 255]}
    scene = trimesh.Scene()
    for idx, name in enumerate(optical_palette):
        mesh = trimesh.creation.box(extents=(8.0, 8.0, 0.2))
        mesh.apply_translation((4.0, 4.0, 0.1 + idx * 0.2))
        scene.add_geometry(mesh, node_name=name, geom_name=name)
    coating = trimesh.creation.box(extents=(8.0, 8.0, 0.08))
    coating.apply_translation((4.0, 4.0, 0.54))
    coating.metadata["name"] = "Coating"
    coating.metadata["bambu_material_name"] = "Coating"
    scene.add_geometry(coating, node_name="Coating", geom_name="Coating")

    piece_path = tmp_path / "petg_coating.3mf"
    export_scene_with_slicer_metadata(
        scene=scene,
        output_path=str(piece_path),
        slot_names=[*optical_palette, "Coating"],
        preview_colors=preview_colors,
        project_slot_names=optical_palette,
        material_types={"White": "PETG", "Red": "PETG", "Coating": "PETG"},
        color_mode="BW",
        printer_id="bambu-p1s",
        slicer="BambuStudio",
        nozzle_size="0.4",
        coating_height_mm=0.08,
    )
    raw_slots = tuple(MaterialSlot(**slot) for slot in read_source_metadata(piece_path, target=target)["slots"])
    slots_with_air = (*raw_slots, MaterialSlot(9, "Air", "#000000", "PLA"), MaterialSlot(10, "空气", "#000000", "PLA"))
    aux_names, _normalized, aux_types = _resolve_puzzle_auxiliary_slots(
        [PuzzlePiece3MFSource("A1", str(piece_path), 0.0, 0.0)],
        [slots_with_air],
        optical_palette,
    )
    assert "Air" not in aux_names
    assert "空气" not in aux_names
    assert "Coating" in aux_names
    assert aux_types.get("Coating") == "PETG"


def test_merged_writer_mapping_priority_dedup_and_strict_validation() -> None:
    """Explicit mappings override names; duplicate names do not drift; invalid targets raise MergedWriteError."""
    from types import SimpleNamespace
    import neroued_3mf as n3mf
    from utils.merged_bambu_3mf_writer import MergedBambu3MFWriter, MergedWriteError

    def _group(names: list[str]) -> ET.Element:
        grp = ET.Element(f"{{{_NS['m']}}}basematerials", {"id": "1"})
        for name in names:
            ET.SubElement(grp, f"{{{_NS['m']}}}base", {"name": name, "displaycolor": "#FFFFFF"})
        return grp

    def _assembly(names: list[str]) -> SimpleNamespace:
        return SimpleNamespace(base_material_groups=(_group(names),))

    # 1. Explicit source_slot_mappings must take priority over name match.
    source_materials = [
        {"name": "Red", "colour": "#FF0000"},
        {"name": "Green", "colour": "#00FF00"},
        {"name": "Blue", "colour": "#0000FF"},
    ]
    mappings = MergedBambu3MFWriter._queue_material_groups(
        n3mf.DocumentBuilder(),
        [_assembly(["Red", "Blue"])],
        source_materials,
        source_slot_mappings={"0": {0: 2, 1: 0}},
    )
    assert mappings[0].property_index("1", 0) == 2
    assert mappings[0].property_index("1", 1) == 0

    # 2. Duplicate palette names or duplicate normalized source names must not silently bind.
    dup_palette = [
        {"name": "PLA White", "colour": "#FFFFFF"},
        {"name": "PLA White", "colour": "#F8F8F8"},
    ]
    dup_mappings = MergedBambu3MFWriter._queue_material_groups(
        n3mf.DocumentBuilder(),
        [_assembly(["PLA White"])],
        dup_palette,
    )
    with pytest.raises(MergedWriteError, match="Source base material is absent from the selected palette"):
        dup_mappings[0].property_index("1", 0)

    dup_source_mappings = MergedBambu3MFWriter._queue_material_groups(
        n3mf.DocumentBuilder(),
        [_assembly(["red", "Red "])],
        source_materials,
    )
    with pytest.raises(MergedWriteError, match="Source base material is absent from the selected palette"):
        dup_source_mappings[0].property_index("1", 0)

    # 3. Invalid or out-of-range explicit targets (bool, float, str, negative, >= palette_size) raise MergedWriteError.
    for bad_target in (False, True, 1.0, "0", -1, 3):
        with pytest.raises(MergedWriteError):
            MergedBambu3MFWriter._queue_material_groups(
                n3mf.DocumentBuilder(),
                [_assembly(["Red"])],
                source_materials,
                source_slot_mappings={"0": {0: bad_target}},
            )
