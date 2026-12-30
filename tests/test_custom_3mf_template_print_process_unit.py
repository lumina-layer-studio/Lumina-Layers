"""Unit tests for custom 3MF template print-process metadata parsing."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from core.custom_3mf_templates import extract_print_process, list_templates
from core.print_layers import resolve_export_plan
from utils.slicer_3mf_support import export_process_settings


def test_extract_print_process_reads_percent_and_absolute_widths() -> None:
    process = extract_print_process(
        {
            "wall_generator": "arachne",
            "nozzle_diameter": ["0.4"],
            "initial_layer_line_width": "105%",
            "line_width": "0.42",
            "min_feature_size": "10%",
            "min_bead_width": "85%",
        }
    )
    assert process["wall_generator"] == "arachne"
    assert process["initial_layer_line_width_mm"] == 0.42
    assert process["min_feature_size_pct"] == 10.0
    assert process["min_bead_width_pct"] == 85.0


def test_extract_print_process_falls_back_to_line_width_and_classic() -> None:
    process = extract_print_process(
        {
            "wall_generator": ["classic"],
            "nozzle_diameter": ["0.4"],
            "line_width": "0.45",
            "min_feature_size": "25%",
        }
    )
    assert process["wall_generator"] == "classic"
    assert process["initial_layer_line_width_mm"] == 0.45
    assert process["min_feature_size_pct"] == 25.0
    assert process["min_bead_width_pct"] is None


def test_extract_print_process_keeps_literal_one_percent() -> None:
    process = extract_print_process({"min_feature_size": "1%", "min_bead_width": "1%"})
    assert process["min_feature_size_pct"] == 1.0
    assert process["min_bead_width_pct"] == 1.0


def test_planar_export_uses_single_face_optical_shells() -> None:
    common = {"layer_height_mm": 0.08, "bambu_color_height_mm": 0.40}
    down = resolve_export_plan({**common, "bambu_face_orientation": "down"})
    up = resolve_export_plan({**common, "bambu_face_orientation": "up"})
    double = resolve_export_plan({**common, "bambu_face_orientation": "double"})
    assert down.layer_settings()["bottom_shell_layers"] == "5"
    assert up.layer_settings()["top_shell_layers"] == "5"
    assert double.layer_settings()["top_shell_layers"] == "5"
    assert double.layer_settings()["bottom_shell_layers"] == "5"
    for plan in (down, up, double):
        settings = plan.layer_settings()
        assert settings["infill_direction"] == "0"
        assert settings["internal_solid_infill_pattern"] == "monotonic"
        assert settings["top_shell_thickness"] == "0"
        assert settings["bottom_shell_thickness"] == "0"


def test_relief_keeps_existing_shell_contract() -> None:
    for extra in (
        {"bambu_face_orientation": "up", "enable_relief": True},
        {"enable_cloisonne": True},
        {"color_mode": "5-Color Extended"},
        {"surface_overlay_enabled": True},
    ):
        plan = resolve_export_plan({
            "layer_height_mm": 0.08,
            "bambu_color_height_mm": 0.40,
            **extra,
        })
        settings = plan.layer_settings()
        assert "internal_solid_infill_pattern" not in settings
        assert "top_shell_thickness" not in settings

    coated = resolve_export_plan({
        "layer_height_mm": 0.08,
        "color_layers": 5,
        "enable_coating": True,
        "coating_height_mm": 0.16,
    })
    assert coated.layer_settings()["bottom_shell_layers"] == "7"


def test_planar_settings_survive_all_supported_slicer_adapters(tmp_path: Path) -> None:
    import zipfile
    import trimesh
    from core.machine_process_overlay import apply_native_post_compose_settings, strip_native_post_compose_settings
    from utils.bambu_3mf_writer import export_scene_with_slicer_metadata

    plan = resolve_export_plan({
        "layer_height_mm": 0.08,
        "bambu_color_height_mm": 0.40,
        "bambu_face_orientation": "up",
    })
    supported = (
        "BambuStudio", "OrcaSlicer", "PrusaSlicer", "AnycubicSlicerNext",
        "QIDIStudio", "ElegooSlicer", "SnapmakerOrca", "FlashStudio",
    )
    for slicer in supported:
        settings = export_process_settings(slicer, {}, plan.layer_settings(), 100)
        compose_only, native_post = strip_native_post_compose_settings(settings)
        assert "infill_direction" not in compose_only
        assert native_post == {
            "infill_direction": "0",
            "internal_solid_infill_pattern": "monotonic",
            "bottom_shell_thickness": "0",
            "top_shell_thickness": "0",
        }
        assert compose_only["top_shell_layers"] == "5"

    prusa_project = {"config_containers": [{"configuration": {"print_settings": {"fill_angle": 45}}}]}
    apply_native_post_compose_settings(prusa_project, native_post, "PrusaSlicer")
    prusa_ps = prusa_project["config_containers"][0]["configuration"]["print_settings"]
    assert prusa_ps["fill_angle"] == 0
    assert prusa_ps["bottom_solid_min_thickness"] == 0.0
    assert prusa_ps["top_solid_min_thickness"] == 0.0

    box = trimesh.creation.box(extents=[20.0, 20.0, 1.2])
    box.apply_translation([10.0, 10.0, 0.6])
    scene = trimesh.Scene()
    scene.add_geometry(box, node_name="White", geom_name="White")
    for slicer, expect_solid_dir in (("BambuStudio", False), ("OrcaSlicer", True)):
        out = tmp_path / f"planar_{slicer.lower()}.3mf"
        export_scene_with_slicer_metadata(
            scene, str(out), ["White"], preview_colors={"White": (255, 255, 255)},
            settings=plan.layer_settings(), printer_id="bambu_a1", slicer=slicer,
            nozzle_size="0.4", face_orientation="up", base_height_mm=0.8, color_height_mm=0.4,
        )
        with zipfile.ZipFile(out) as zf:
            cfg = json.loads(zf.read("Metadata/project_settings.config"))
        diff0 = set((cfg.get("different_settings_to_system") or [""])[0].split(";"))
        assert cfg["infill_direction"] == "0"
        assert cfg["internal_solid_infill_pattern"] == "monotonic"
        assert cfg["top_shell_layers"] == "5"
        assert cfg["top_shell_thickness"] == "0"
        assert cfg["bottom_shell_thickness"] == "0"
        assert {"infill_direction", "internal_solid_infill_pattern", "top_shell_thickness"} <= diff0
        if expect_solid_dir:
            assert cfg["solid_infill_direction"] == "0"
            assert "solid_infill_direction" in diff0
        else:
            assert "solid_infill_direction" not in cfg


def test_list_templates_lazily_parses_legacy_json_without_print_process(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr("core.custom_3mf_templates._root", lambda: tmp_path)
    template_id = uuid4().hex
    (tmp_path / f"{template_id}.json").write_text(
        json.dumps(
            {
                "metadata": {
                    "id": template_id,
                    "name": "Legacy tuned template",
                    "printer_model": "Bambu Lab P1S",
                    "slicer": "BambuStudio",
                    "nozzle_diameter": ["0.4"],
                    "filament_count": 4,
                },
                "settings": {
                    "wall_generator": "arachne",
                    "nozzle_diameter": ["0.4"],
                    "initial_layer_line_width": "0.42",
                    "min_feature_size": "15%",
                    "min_bead_width": "80%",
                },
            }
        ),
        encoding="utf-8",
    )

    listed = list_templates()
    assert len(listed) == 1
    process = listed[0]["print_process"]
    assert process["wall_generator"] == "arachne"
    assert process["initial_layer_line_width_mm"] == 0.42
    assert process["min_feature_size_pct"] == 15.0
    assert process["min_bead_width_pct"] == 80.0


def test_custom_template_planar_export_applies_post_compose_protocol_without_clobbering_user_tuning(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from io import BytesIO
    from zipfile import ZipFile
    import trimesh
    from core import custom_3mf_templates
    from utils.bambu_3mf_writer import BambuStudio3MFWriter, export_scene_with_slicer_metadata

    monkeypatch.setattr(custom_3mf_templates, "_root", lambda: tmp_path / "templates")
    seed_writer = BambuStudio3MFWriter(
        str(tmp_path / "seed.3mf"),
        printer_id="bambu-p1s",
        slicer="OrcaSlicer",
        nozzle_size="0.4",
        device_profile_id="OrcaSlicer:bbl:bambu-lab-p1s:0.4",
        enable_wipe_tower_auto_placement=False,
    )
    seed_writer.add_mesh(trimesh.creation.box((12, 12, 1.2)), "White", (255, 255, 255))
    source = seed_writer._get_base_config_template()
    source.update(
        initial_layer_infill_line_width="0.36",
        bottom_surface_pattern="archimedeanchords",
        sparse_infill_pattern="gyroid",
        infill_direction="45",
        internal_solid_infill_pattern="rectilinear",
    )
    tokens = set(source["different_settings_to_system"][0].split(";")) | {
        "initial_layer_infill_line_width",
        "bottom_surface_pattern",
        "sparse_infill_pattern",
        "infill_direction",
        "internal_solid_infill_pattern",
    }
    source["different_settings_to_system"][0] = ";".join(sorted(tokens - {""}))
    payload = BytesIO()
    with ZipFile(payload, "w") as package:
        package.writestr("Metadata/project_settings.config", json.dumps(source))
        package.writestr("3D/3dmodel.model", '<model><metadata name="OrcaSlicer">2.4.2</metadata></model>')
    record = custom_3mf_templates.import_template(payload.getvalue(), "User tuned Orca")

    scene = trimesh.Scene()
    box = trimesh.creation.box((20.0, 20.0, 1.28))
    box.apply_translation((10.0, 10.0, 0.64))
    scene.add_geometry(box, node_name="White", geom_name="White")

    plan_up = resolve_export_plan({
        "layer_height_mm": 0.08,
        "bambu_color_height_mm": 0.48,
        "bambu_face_orientation": "up",
    })
    planar_out = tmp_path / "custom_planar_up.3mf"
    export_scene_with_slicer_metadata(
        scene,
        str(planar_out),
        ["White"],
        preview_colors={"White": (255, 255, 255)},
        settings=plan_up.layer_settings(),
        printer_id="bambu-p1s",
        slicer="OrcaSlicer",
        nozzle_size="0.4",
        device_profile_id="OrcaSlicer:bbl:bambu-lab-p1s:0.4",
        custom_3mf_template_id=record["id"],
        face_orientation="up",
        base_height_mm=0.8,
        color_height_mm=0.48,
        enable_wipe_tower_auto_placement=False,
    )
    with ZipFile(planar_out) as zf:
        planar_cfg = json.loads(zf.read("Metadata/project_settings.config"))

    assert planar_cfg["top_shell_layers"] == "6"
    assert planar_cfg["top_surface_pattern"] == "monotonicline"
    assert planar_cfg["infill_direction"] == "0"
    assert planar_cfg["solid_infill_direction"] == "0"
    assert planar_cfg["internal_solid_infill_pattern"] == "monotonic"
    assert planar_cfg["bottom_shell_thickness"] == "0"
    assert planar_cfg["top_shell_thickness"] == "0"
    assert planar_cfg["initial_layer_infill_line_width"] == "0.36"
    assert planar_cfg["bottom_surface_pattern"] == "archimedeanchords"
    assert planar_cfg["sparse_infill_pattern"] == "gyroid"

    plan_relief = resolve_export_plan({
        "layer_height_mm": 0.08,
        "bambu_color_height_mm": 0.48,
        "bambu_face_orientation": "up",
        "enable_relief": True,
    })
    relief_out = tmp_path / "custom_relief.3mf"
    export_scene_with_slicer_metadata(
        scene,
        str(relief_out),
        ["White"],
        preview_colors={"White": (255, 255, 255)},
        settings=plan_relief.layer_settings(),
        printer_id="bambu-p1s",
        slicer="OrcaSlicer",
        nozzle_size="0.4",
        device_profile_id="OrcaSlicer:bbl:bambu-lab-p1s:0.4",
        custom_3mf_template_id=record["id"],
        enable_relief=True,
        face_orientation="up",
        enable_wipe_tower_auto_placement=False,
    )
    with ZipFile(relief_out) as zf:
        relief_cfg = json.loads(zf.read("Metadata/project_settings.config"))
    assert relief_cfg["infill_direction"] == "45"
    assert relief_cfg["internal_solid_infill_pattern"] == "rectilinear"
    assert relief_cfg["initial_layer_infill_line_width"] == "0.36"

