"""Regression tests for coating height bounds and multi-nozzle first-layer alignment."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from xml.etree import ElementTree
import zipfile
from zipfile import ZipFile

import numpy as np
import pytest
from PIL import Image
import trimesh

from config import ModelingMode, PrinterConfig
from core.export_materials import resolve_coating_material
from core.pipeline import (
    s06_voxel_building,
    s07_mesh_generation,
    s08_auxiliary_meshes,
    s09_export_3mf,
)
from core.print_layers import (
    COATING_HEIGHT_STEP_MM,
    MAX_COATING_HEIGHT_MM,
    MIN_COATING_HEIGHT_MM,
    resolve_coating_height_mm,
)
import utils.bambu_3mf_writer as writer_module
from utils.bambu_3mf_writer import (
    BambuStudio3MFWriter,
    _CoatingRegions,
    _align_project_coating_layers,
    _fit_bottom_coating_layer_height,
)


def _raster_ctx(
    tmp_path: Path,
    *,
    nozzle_size: str,
    coating_height: float,
    structure_mode: str,
    face_orientation: str = "down",
    main_height: float = 0.08,
) -> dict:
    image = tmp_path / "art.png"
    Image.new("RGB", (4, 4), "red").save(image)
    colors = {0: [255, 255, 255, 255], 1: [255, 0, 0, 255]}
    return {
        "image_path": str(image),
        "modeling_mode": ModelingMode.PIXEL,
        "color_mode": "4-Color RYBW",
        "material_matrix": np.broadcast_to([1, 0, 1], (4, 4, 3)).copy(),
        "mask_solid": np.ones((4, 4), dtype=bool),
        "matched_rgb": np.full((4, 4, 3), [255, 0, 0], dtype=np.uint8),
        "target_w": 4,
        "target_h": 4,
        "pixel_scale": 3.0,
        "slot_names": ["White", "Red"],
        "preview_colors": colors,
        "backing_color_id": 0,
        "structure_mode": structure_mode,
        "face_orientation": face_orientation,
        "spacer_thick": 1.0,
        "layer_height_mm": main_height,
        "enable_coating": True,
        "coating_height_mm": coating_height,
        "resolved_coating_material": resolve_coating_material(
            None, slot_names=["White", "Red"], preview_colors=colors, material_types={},
        ),
        "printer_id": "bambu-p1s",
        "nozzle_size": nozzle_size,
        "enable_wipe_tower_auto_placement": False,
    }


def _coating_z_intervals(archive: ZipFile) -> list[tuple[float, float]]:
    config = ElementTree.fromstring(archive.read("Metadata/model_settings.config"))
    coating_ids = {
        part.get("id")
        for part in config.findall("./object/part")
        if any(
            meta.get("value", "").startswith("Coating")
            for meta in part.findall("./metadata[@key='name']")
        )
    }
    boundaries: set[float] = set()
    for member in archive.namelist():
        if not member.startswith("3D/") or not member.endswith(".model"):
            continue
        for obj in ElementTree.fromstring(archive.read(member)).findall("./{*}resources/{*}object"):
            if obj.get("id") not in coating_ids:
                continue
            boundaries.update(
                round(float(v.get("z")), 6)
                for v in obj.findall("./{*}mesh/{*}vertices/{*}vertex")
            )
    ordered = sorted(boundaries)
    return list(zip(ordered[::2], ordered[1::2]))


def _simulate_layer_boundaries(
    project: dict,
    ranges_xml: bytes | None,
    total_height: float,
) -> tuple[set[float], list[float]]:
    main = float(project["layer_height"])
    first = float(project["initial_layer_print_height"])
    ranges: list[tuple[float, float, float]] = []
    if ranges_xml is not None:
        root = ElementTree.fromstring(ranges_xml)
        for span in root.iter("range"):
            height = span.findtext("option[@opt_key='layer_height']")
            if height is not None:
                ranges.append(
                    (float(span.get("min_z")), float(span.get("max_z")), float(height))
                )
    z = first
    boundaries = {0.0, round(z, 6)}
    steps = [first]
    while z < total_height - 1e-6:
        sample_z = z + 1e-4
        step = next((h for lo, hi, h in ranges if lo <= sample_z < hi), main)
        steps.append(step)
        z = round(z + step, 7)
        boundaries.add(round(z, 6))
    return boundaries, steps


class TestResolveCoatingHeightBounds:
    def test_constants_match_contract(self) -> None:
        assert MIN_COATING_HEIGHT_MM == pytest.approx(0.04)
        assert MAX_COATING_HEIGHT_MM == pytest.approx(0.20)
        assert COATING_HEIGHT_STEP_MM == pytest.approx(0.02)

    @pytest.mark.parametrize(
        "raw,expected",
        [
            (0.01, 0.04),
            (0.04, 0.04),
            (0.08, 0.08),
            (0.12, 0.12),
            (0.15, 0.16),
            (0.16, 0.16),
            (0.17, 0.18),
            (0.20, 0.20),
            (0.21, 0.20),
            (0.30, 0.20),
            (0.0, PrinterConfig.LAYER_HEIGHT),
            (-0.1, PrinterConfig.LAYER_HEIGHT),
            (float("nan"), PrinterConfig.LAYER_HEIGHT),
            (float("inf"), PrinterConfig.LAYER_HEIGHT),
            ("invalid", PrinterConfig.LAYER_HEIGHT),
        ],
    )
    def test_snaps_and_clamps_to_single_source_grid(self, raw: object, expected: float) -> None:
        assert resolve_coating_height_mm(raw) == pytest.approx(expected)


class TestBottomCoatingLayerSelectionUnit:
    def test_02_nozzle_splits_016_and_020_within_nozzle_limit(self) -> None:
        assert _fit_bottom_coating_layer_height(0.16, 0.04, 0.14, 0.08) == pytest.approx(0.08)
        assert _fit_bottom_coating_layer_height(0.20, 0.04, 0.14, 0.08) == pytest.approx(0.10)

    def test_04_nozzle_uses_single_first_layer_for_016_and_020(self) -> None:
        assert _fit_bottom_coating_layer_height(0.16, 0.04, 0.28, 0.08) == pytest.approx(0.16)
        assert _fit_bottom_coating_layer_height(0.20, 0.04, 0.28, 0.08) == pytest.approx(0.20)

    def test_align_project_coating_layers_02_nozzle_020_inserts_bottom_range(self) -> None:
        project: dict[str, object] = {"initial_layer_print_height": "0.08"}
        layout = {
            "layer_height": 0.08,
            "initial_layer_height": 0.08,
            "min_layer_height": 0.04,
            "max_layer_height": 0.14,
            "nozzle_diameters": [0.2],
        }
        plan = _align_project_coating_layers(
            project,
            layout,  # type: ignore[arg-type]
            _CoatingRegions(thickness_mm=0.20, on_build_plate=True, top_intervals_mm=()),
            slicer_id="BambuStudio",
            nozzle_mm=0.2,
        )
        assert float(project["initial_layer_print_height"]) == pytest.approx(0.10)
        assert plan.ranges == ((0.0, 0.20, 0.10),)

    def test_align_project_coating_layers_04_nozzle_016_single_layer_no_bottom_range(self) -> None:
        project: dict[str, object] = {"initial_layer_print_height": "0.08"}
        layout = {
            "layer_height": 0.08,
            "initial_layer_height": 0.08,
            "min_layer_height": 0.04,
            "max_layer_height": 0.28,
            "nozzle_diameters": [0.4],
        }
        plan = _align_project_coating_layers(
            project,
            layout,  # type: ignore[arg-type]
            _CoatingRegions(thickness_mm=0.16, on_build_plate=True, top_intervals_mm=()),
            slicer_id="BambuStudio",
            nozzle_mm=0.4,
        )
        assert float(project["initial_layer_print_height"]) == pytest.approx(0.16)
        assert plan.ranges == ()


class TestMultiNozzleCoatingExportAlignment:
    @pytest.mark.parametrize(
        "coat_height,expected_first",
        [(0.14, 0.14), (0.16, 0.08), (0.18, 0.09), (0.20, 0.10)],
    )
    @pytest.mark.parametrize("face_mode", ["down", "up", "double"])
    def test_02_nozzle_exports_new_heights_safely_with_exact_z_alignment(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        coat_height: float,
        expected_first: float,
        face_mode: str,
    ) -> None:
        monkeypatch.setattr(s09_export_3mf, "MODELS_DIR", str(tmp_path))
        structure = "Double-sided" if face_mode == "double" else "Single-sided"
        ctx = _raster_ctx(
            tmp_path,
            nozzle_size="0.2",
            coating_height=coat_height,
            structure_mode=structure,
            face_orientation="up" if face_mode == "up" else "down",
        )
        for stage in (s06_voxel_building, s07_mesh_generation, s08_auxiliary_meshes, s09_export_3mf):
            ctx = stage.run(ctx)
            assert not ctx.get("error")

        with ZipFile(ctx["out_path"]) as archive:
            intervals = _coating_z_intervals(archive)
            project = json.loads(archive.read("Metadata/project_settings.config"))
            ranges_xml = (
                archive.read("Metadata/layer_config_ranges.xml")
                if "Metadata/layer_config_ranges.xml" in archive.namelist()
                else None
            )

        expected_count = 2 if face_mode == "double" else 1
        assert len(intervals) == expected_count
        assert [hi - lo for lo, hi in intervals] == pytest.approx([coat_height] * expected_count)

        first = float(project["initial_layer_print_height"])
        assert first <= 0.14 + 1e-9
        if face_mode in {"down", "double"}:
            assert first == pytest.approx(expected_first)
        assert float(project["initial_layer_line_width"]) == pytest.approx(0.25)
        assert float(project["initial_layer_infill_line_width"]) == pytest.approx(0.25)

        origin_z = float(ctx["scene"].bounds[0, 2])
        total_height = float(ctx["scene"].bounds[1, 2] - origin_z)
        boundaries, steps = _simulate_layer_boundaries(project, ranges_xml, total_height)
        assert all(0.04 - 1e-9 <= step <= 0.14 + 1e-9 for step in steps)
        for lo, hi in intervals:
            assert round(lo - origin_z, 6) in boundaries
            assert round(hi - origin_z, 6) in boundaries
        if face_mode in {"down", "double"}:
            assert round(coat_height + 0.08, 6) in boundaries

    @pytest.mark.parametrize("coat_height", [0.14, 0.16, 0.18, 0.20])
    @pytest.mark.parametrize("face_mode", ["down", "up", "double"])
    def test_04_nozzle_uses_single_first_layer_on_build_plate_and_aligns_body(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        coat_height: float,
        face_mode: str,
    ) -> None:
        monkeypatch.setattr(s09_export_3mf, "MODELS_DIR", str(tmp_path))
        structure = "Double-sided" if face_mode == "double" else "Single-sided"
        ctx = _raster_ctx(
            tmp_path,
            nozzle_size="0.4",
            coating_height=coat_height,
            structure_mode=structure,
            face_orientation="up" if face_mode == "up" else "down",
        )
        for stage in (s06_voxel_building, s07_mesh_generation, s08_auxiliary_meshes, s09_export_3mf):
            ctx = stage.run(ctx)
            assert not ctx.get("error")

        with ZipFile(ctx["out_path"]) as archive:
            intervals = _coating_z_intervals(archive)
            project = json.loads(archive.read("Metadata/project_settings.config"))
            ranges_xml = (
                archive.read("Metadata/layer_config_ranges.xml")
                if "Metadata/layer_config_ranges.xml" in archive.namelist()
                else None
            )

        expected_count = 2 if face_mode == "double" else 1
        assert len(intervals) == expected_count
        assert [hi - lo for lo, hi in intervals] == pytest.approx([coat_height] * expected_count)

        first = float(project["initial_layer_print_height"])
        if face_mode in {"down", "double"}:
            assert first == pytest.approx(coat_height)
        else:
            assert first <= 0.28 + 1e-9

        origin_z = float(ctx["scene"].bounds[0, 2])
        total_height = float(ctx["scene"].bounds[1, 2] - origin_z)
        boundaries, steps = _simulate_layer_boundaries(project, ranges_xml, total_height)
        assert all(0.04 - 1e-9 <= step <= 0.28 + 1e-9 for step in steps)
        for lo, hi in intervals:
            assert round(lo - origin_z, 6) in boundaries
            assert round(hi - origin_z, 6) in boundaries
        if face_mode in {"down", "double"}:
            # Layer 2 starts immediately at z = coat_height with main layer_height = 0.08.
            assert round(coat_height + 0.08, 6) in boundaries


def test_merge_coating_alignment_preserves_distinct_roof_z_across_plates(tmp_path) -> None:
    from utils.merged_bambu_3mf_writer import MaterialSlot, MergedBambu3MFWriter, MergedItem

    plate_a = tmp_path / "plate_a.3mf"
    plate_b = tmp_path / "plate_b.3mf"
    merged_path = tmp_path / "merged.3mf"
    target = None

    for out_path, roof_z in ((plate_a, 1.00), (plate_b, 1.48)):
        writer = BambuStudio3MFWriter(
            str(out_path),
            slicer="BambuStudio",
            printer_id="bambu-p1s",
            face_orientation="up",
            settings={"layer_height": "0.08", "initial_layer_print_height": "0.2"},
            coating_regions=writer_module._CoatingRegions(
                0.14,
                False,
                ((roof_z, roof_z + 0.14), (roof_z + 0.16, roof_z + 0.30)),
            ),
        )
        mesh = trimesh.creation.box(extents=[160.0, 160.0, 0.08])
        writer.add_mesh(mesh, "White", (255, 255, 255))
        writer.export()
        target = writer._select_metadata_target()

    assert target is not None

    def _slot(name: str = "White") -> MaterialSlot:
        return MaterialSlot(
            slot_id=0,
            slot_name=name,
            preview_color="#FFFFFF",
            material_id="MAT00",
        )

    MergedBambu3MFWriter().write_puzzle(
        [
            MergedItem(
                source_filename="plate_a.png",
                source_3mf_path=plate_a,
                slots=(_slot(),),
                tx_mm=10.0,
                ty_mm=10.0,
            ),
            MergedItem(
                source_filename="plate_b.png",
                source_3mf_path=plate_b,
                slots=(_slot(),),
                tx_mm=30.0,
                ty_mm=10.0,
            ),
        ],
        merged_path,
        build_transforms=[
            [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 170.0, 0.0, 0.0],
        ],
        overview_png_bytes=None,
        metadata_target=target,
        printer_id="bambu-p1s",
        nozzle_size="0.4",
        device_profile_id=None,
        build_plate_id=None,
        enable_wipe_tower_auto_placement=True,
        separate_print_positions=True,
    )

    with zipfile.ZipFile(merged_path, "r") as archive:
        raw_meta = json.loads(archive.read(writer_module.COATING_ALIGNMENT_METADATA_PATH))

    entries = raw_meta.get("entries")
    assert isinstance(entries, list) and len(entries) == 2
    roof_zs = sorted(
        round(float(conflict["roof_start_z_mm"]), 2)
        for entry in entries
        for conflict in entry.get("conflicts", [])
    )
    assert roof_zs == [1.00, 1.48]

    # Display layer deduplicates identical warning codes into one notice.
    warnings = writer_module.read_export_warnings(merged_path)
    assert warnings == [
        "coating_stepped_roof_alignment_conflict:target=0.14;deviation=+0.02;recommended=0.12,0.16"
    ]


def test_read_export_warnings_isolates_invalid_utf8_plate_from_valid_plates(tmp_path) -> None:
    valid_plate = tmp_path / "valid_plate.3mf"
    writer = BambuStudio3MFWriter(
        str(valid_plate),
        slicer="BambuStudio",
        printer_id="bambu-p1s",
        face_orientation="up",
        settings={"layer_height": "0.08", "initial_layer_print_height": "0.2"},
        coating_regions=writer_module._CoatingRegions(
            0.14,
            False,
            ((1.00, 1.14), (1.16, 1.30)),
        ),
    )
    writer.add_mesh(trimesh.creation.box(extents=[1, 1, 0.08]), "White", (255, 255, 255))
    writer.export()

    bad_utf8_plate_bytes = BytesIO()
    with zipfile.ZipFile(bad_utf8_plate_bytes, "w") as zf:
        zf.writestr(writer_module.COATING_ALIGNMENT_METADATA_PATH, b"\xff\xfe\x80not-utf8")

    bundle_zip = tmp_path / "plates_bundle.zip"
    with zipfile.ZipFile(bundle_zip, "w") as outer:
        outer.writestr("plate_1_bad_utf8.3mf", bad_utf8_plate_bytes.getvalue())
        outer.writestr("plate_2_corrupt.3mf", b"not-a-zip-archive")
        outer.writestr("plate_3_valid.3mf", valid_plate.read_bytes())

    assert writer_module.read_export_warnings(bundle_zip) == [
        "coating_stepped_roof_alignment_conflict:target=0.14;deviation=+0.02;recommended=0.12,0.16"
    ]

    # Within a single 3MF, invalid UTF-8 in coating alignment metadata must not drop other warnings.
    anycubic_base = tmp_path / "anycubic_base.3mf"
    anycubic_writer = BambuStudio3MFWriter(
        str(anycubic_base),
        slicer="AnycubicSlicerNext",
        printer_id="anycubic-kobra-s1",
        face_orientation="up",
        settings={"layer_height": "0.04"},
    )
    anycubic_writer.add_mesh(trimesh.creation.box(extents=[1, 1, 0.08]), "White", (255, 255, 255))
    anycubic_writer.export()

    single_mixed = tmp_path / "single_mixed.3mf"
    with zipfile.ZipFile(anycubic_base, "r") as src, zipfile.ZipFile(single_mixed, "w") as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item.filename))
        dst.writestr(writer_module.COATING_ALIGNMENT_METADATA_PATH, b"\xff\xfe\x80bad")

    assert writer_module.read_export_warnings(single_mixed) == [
        writer_module.ANYCUBIC_FINE_LAYER_NOTICE
    ]


def test_surface_export_plan_always_emits_initial_layer_and_only_uses_coating_face_down() -> None:
    from core.print_layers import resolve_export_plan

    uncoated = resolve_export_plan({
        "surface_overlay_enabled": True,
        "layer_height_mm": 0.04,
    })
    assert uncoated.layer_settings() == {
        "layer_height": "0.04",
        "initial_layer_height": "0.04",
    }

    coated_down = resolve_export_plan({
        "surface_overlay_enabled": True,
        "layer_height_mm": 0.08,
        "enable_coating": True,
        "coating_height_mm": 0.16,
        "bambu_face_orientation": "down",
    })
    assert coated_down.layer_settings()["initial_layer_height"] == "0.16"

    coated_up = resolve_export_plan({
        "surface_overlay_enabled": True,
        "layer_height_mm": 0.08,
        "enable_coating": True,
        "coating_height_mm": 0.16,
        "bambu_face_orientation": "up",
    })
    assert coated_up.layer_settings()["initial_layer_height"] == "0.08"

