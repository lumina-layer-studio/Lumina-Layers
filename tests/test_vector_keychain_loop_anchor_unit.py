"""Regression tests for vector keychain loop placement."""

import json
from pathlib import Path
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import numpy as np
import pytest

import config
from api.workers.converter_workers import worker_generate_model


def _read_exported_loop_xy(path: Path) -> np.ndarray:
    namespace = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
    with ZipFile(path) as archive:
        settings = ET.fromstring(archive.read("Metadata/model_settings.config"))
        loop = settings.find(".//part/metadata[@key='name'][@value='Keychain_Loop']/..")
        assert loop is not None
        mesh_file = next(
            name for name in archive.namelist() if name.startswith("3D/Objects/") and name.endswith(".model")
        )
        model = ET.fromstring(archive.read(mesh_file))
        vertices = model.findall(f".//m:object[@id='{loop.attrib['id']}']//m:vertex", namespace)
    return np.unique([[float(vertex.attrib[axis]) for axis in "xy"] for vertex in vertices], axis=0)


def test_face_down_vector_ring_is_mirrored_with_artwork(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("LUMINA_VECTOR_SKIP_2D_PREVIEW", "1")
    monkeypatch.setenv("LUMINA_MAX_WORKERS", "1")
    svg = tmp_path / "shape.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 24">'
        '<path fill="#dc143c" d="M 0 0 H 12 V 24 H 0 Z"/>'
        '<path fill="#0064f0" d="M 12 0 H 34 V 7 H 40 V 24 H 12 Z"/>'
        '</svg>',
        encoding="utf-8",
    )
    lut = tmp_path / "palette.json"
    lut.write_text(json.dumps({
        "palette": ["White", "Red", "Yellow", "Blue"],
        "color_mode": "4-Color (RYBW)",
        "layer_order": "Top2Bottom",
        "max_color_layers": 5,
        "layer_height_mm": 0.08,
        "entries": [
            {"rgb": [220, 20, 60], "recipe": ["Red"] * 5},
            {"rgb": [0, 100, 240], "recipe": ["Blue"] * 5},
        ],
    }), encoding="utf-8")
    params = {
        "modeling_mode": config.ModelingMode.VECTOR,
        "target_width_mm": 40,
        "spacer_thick": 1.2,
        "color_mode": "4-Color (RYBW)",
        "add_loop": True,
        "loop_position_preset": "top-left",
        "loop_offset_x": 7.0,
        "loop_offset_y": -1.5,
        "loop_angle": 30.0,
        "loop_width": 6.0,
        "loop_length": 8.0,
        "loop_hole": 2.5,
        "loop_pos": None,
        "printer_id": "bambu-a1",
        "enable_wipe_tower_auto_placement": False,
    }
    rings = {}
    for structure in ("Double-sided", "Single-sided"):
        result = worker_generate_model(str(svg), str(lut), {**params, "structure_mode": structure})
        assert result["threemf_path"], result["status_msg"]
        rings[structure] = _read_exported_loop_xy(Path(result["threemf_path"]))

    # Reflect the complete profile, which checks the anchor, signed offset
    # and rotation together. Ignore Z because the two bodies differ in height.
    expected = np.unique(rings["Double-sided"] * [-1, 1], axis=0)
    np.testing.assert_allclose(rings["Single-sided"], expected, atol=5e-6)


def _read_named_exported_parts(path: Path) -> dict[str, list[tuple[np.ndarray, np.ndarray]]]:
    namespace = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
    parts: dict[str, list[tuple[np.ndarray, np.ndarray]]] = {}
    with ZipFile(path) as archive:
        assert archive.testzip() is None
        settings = ET.fromstring(archive.read("Metadata/model_settings.config"))
        names = {
            part.attrib["id"]: part.find("metadata[@key='name']").attrib["value"]
            for part in settings.findall(".//part")
        }
        model = ET.fromstring(archive.read("3D/3dmodel.model"))
        for item in model.findall("{*}build/{*}item"):
            item_matrix = (
                np.fromstring(item.attrib["transform"], sep=" ").reshape(4, 3)
                if "transform" in item.attrib
                else None
            )
            assembly = model.find(f"{{*}}resources/{{*}}object[@id='{item.attrib['objectid']}']")
            assert assembly is not None
            for component in assembly.findall("{*}components/{*}component"):
                mesh_id = component.attrib["objectid"]
                mesh_path = next(
                    value for key, value in component.attrib.items() if key.endswith("}path")
                )
                source = ET.fromstring(archive.read(mesh_path.lstrip("/")))
                mesh = source.find(f".//m:object[@id='{mesh_id}']//m:mesh", namespace)
                assert mesh is not None
                points = np.array([
                    [float(vertex.attrib[axis]) for axis in "xyz"]
                    for vertex in mesh.findall("m:vertices/m:vertex", namespace)
                ])
                if "transform" in component.attrib:
                    comp_matrix = np.fromstring(component.attrib["transform"], sep=" ").reshape(4, 3)
                    points = points @ comp_matrix[:3] + comp_matrix[3]
                if item_matrix is not None:
                    points = points @ item_matrix[:3] + item_matrix[3]
                faces = np.array([
                    [int(face.attrib[key]) for key in ("v1", "v2", "v3")]
                    for face in mesh.findall("m:triangles/m:triangle", namespace)
                ])
                parts.setdefault(names[mesh_id], []).append((points, faces))
    return parts


def test_vector_keychain_loop_with_outline_exports_both_parts_and_open_bore(
    tmp_path, monkeypatch,
) -> None:
    """Enabling both keychain loop and vector outline must share one structure plan."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    monkeypatch.setattr(config, "MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("LUMINA_VECTOR_SKIP_2D_PREVIEW", "1")
    monkeypatch.setenv("LUMINA_MAX_WORKERS", "1")
    svg = tmp_path / "badge.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 50 22">'
        '<rect x="2" y="2" width="46" height="18" rx="3" fill="#dc143c"/>'
        '<circle cx="16" cy="11" r="5" fill="#f0c800"/>'
        '<path fill="#0064f0" d="M28 5 H44 V17 H28 Z"/>'
        "</svg>",
        encoding="utf-8",
    )
    lut = tmp_path / "palette.json"
    lut.write_text(
        json.dumps(
            {
                "palette": ["White", "Red", "Yellow", "Blue"],
                "color_mode": "4-Color (RYBW)",
                "layer_order": "Top2Bottom",
                "max_color_layers": 5,
                "layer_height_mm": 0.08,
                "entries": [
                    {"rgb": [255, 255, 255], "recipe": ["White"] * 5},
                    {"rgb": [220, 20, 60], "recipe": ["Red"] * 5},
                    {"rgb": [240, 200, 0], "recipe": ["Yellow"] * 5},
                    {"rgb": [0, 100, 240], "recipe": ["Blue"] * 5},
                ],
            }
        ),
        encoding="utf-8",
    )
    base_params = {
        "modeling_mode": config.ModelingMode.VECTOR,
        "target_width_mm": 50.0,
        "spacer_thick": 1.2,
        "color_mode": "4-Color (RYBW)",
        "add_loop": True,
        "loop_position_preset": "top-center",
        "loop_width": 4.0,
        "loop_length": 8.0,
        "loop_hole": 2.5,
        "loop_angle": 0.0,
        "loop_pos": None,
        "enable_outline": True,
        "outline_width": 2.0,
        "printer_id": "bambu-a1",
        "enable_wipe_tower_auto_placement": False,
    }

    for extra in (
        {"structure_mode": "Single-sided"},
        {"structure_mode": "Double-sided"},
        {"structure_mode": "Single-sided", "enable_relief": True, "height_mode": "color"},
    ):
        result = worker_generate_model(str(svg), str(lut), {**base_params, **extra})
        assert result["threemf_path"], result["status_msg"]
        parts = _read_named_exported_parts(Path(result["threemf_path"]))
        assert "Outline" in parts
        assert "Keychain_Loop" in parts

        loop_pts, loop_faces = parts["Keychain_Loop"][0]
        loop_footprint = unary_union([
            poly
            for tri in loop_pts[loop_faces][:, :, :2]
            if (poly := Polygon(tri)).area > 1e-9
        ]).buffer(0)
        assert isinstance(loop_footprint, Polygon) and len(loop_footprint.interiors) == 1
        bore = Polygon(loop_footprint.interiors[0])

        non_loop_footprint = unary_union([
            poly
            for name, entries in parts.items()
            if name != "Keychain_Loop"
            for pts, faces in entries
            for tri in pts[faces][:, :, :2]
            if (poly := Polygon(tri)).area > 1e-9
        ]).buffer(0)
        # The attachment can extend over the wall above its last layer.
        # Compare material at the same print height after both transforms.
        import trimesh
        from core.cloisonne_mesh import _from_mesh
        from core.cloisonne_optics import _polygons

        attachment = _from_mesh(trimesh.Trimesh(loop_pts, loop_faces, process=False))
        walls = [_from_mesh(trimesh.Trimesh(pts, faces, process=False))
                 for pts, faces in parts["Outline"]]
        top = max(wall.bounding_box()[5] for wall in walls)
        assert top > .04
        for z in np.arange(.04, top, .08):
            foot = _polygons(attachment.slice(z))
            wall = unary_union([_polygons(solid.slice(z)) for solid in walls])
            assert foot.intersection(wall).area == pytest.approx(0., abs=1e-6)
            assert foot.boundary.intersection(wall.boundary.buffer(.0002)).length >= .4
        assert bore.difference(non_loop_footprint).area == pytest.approx(bore.area, abs=1e-9)


def test_vector_keychain_manual_position_blocked_by_wide_outline_raises_validation_error(
    tmp_path, monkeypatch,
) -> None:
    """An outline wide enough to cover the keychain bore must raise KeychainPlacementError."""
    import pytest
    from core.errors import KeychainPlacementError

    monkeypatch.setattr(config, "MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("LUMINA_VECTOR_SKIP_2D_PREVIEW", "1")
    monkeypatch.setenv("LUMINA_MAX_WORKERS", "1")
    svg = tmp_path / "box.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 20">'
        '<rect x="0" y="0" width="40" height="20" fill="#dc143c"/>'
        "</svg>",
        encoding="utf-8",
    )
    lut = tmp_path / "palette.json"
    lut.write_text(
        json.dumps(
            {
                "palette": ["White", "Red", "Yellow", "Blue"],
                "color_mode": "4-Color (RYBW)",
                "layer_order": "Top2Bottom",
                "max_color_layers": 5,
                "layer_height_mm": 0.08,
                "entries": [{"rgb": [220, 20, 60], "recipe": ["Red"] * 5}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(KeychainPlacementError, match="完全堵住"):
        worker_generate_model(
            str(svg),
            str(lut),
            {
                "modeling_mode": config.ModelingMode.VECTOR,
                "target_width_mm": 40.0,
                "spacer_thick": 1.2,
                "structure_mode": "Single-sided",
                "color_mode": "4-Color (RYBW)",
                "add_loop": True,
                "loop_position_preset": "top-center",
                "loop_width": 4.0,
                "loop_length": 6.0,
                "loop_hole": 2.0,
                "loop_angle": 0.0,
                "loop_pos": (20., 0.),
                "enable_outline": True,
                "outline_width": 8.0,
                "printer_id": "bambu-a1",
                "enable_wipe_tower_auto_placement": False,
            },
        )


def test_worker_keychain_anchor_aligns_vector_anchor_to_segmented_preview_mask_center(
    tmp_path: Path,
) -> None:
    import shapely
    from shapely.geometry import box
    from shapely.ops import unary_union
    from api.workers.keychain import worker_keychain_anchor
    from core.keychain_attachment import LoopProfile, solve_vector_loop

    # Main artwork sits at X=[10, 60], Y_screen=[10, 60] (center 35, -35),
    # while a sub-pixel corner remnant at [69.95, 70] shifts vector body bounds
    # center to (40, -40) without appearing in the 10 px/mm raster preview mask.
    body_svg = unary_union([box(10.0, 10.0, 60.0, 60.0), box(69.95, 69.95, 70.0, 70.0)])
    body_path = tmp_path / "keychain_vector_body.npy"
    np.save(body_path, np.frombuffer(shapely.to_wkb(body_svg), dtype=np.uint8))

    mask = np.zeros((700, 700), dtype=bool)
    mask[100:600, 100:600] = True
    mask_path = tmp_path / "mask_solid.npy"
    np.save(mask_path, mask)
    backing_path = tmp_path / "backing_mask.npy"
    np.save(backing_path, mask)

    profile = LoopProfile(width=4.0, length=5.5, hole=2.5, angle=0.0)
    body_mm = shapely.affinity.scale(body_svg, 1.0, -1.0, origin=(0, 0))
    expected_x, expected_y = solve_vector_loop(body_mm, profile, "top-center")

    segmented_ax, segmented_ay = worker_keychain_anchor(
        str(body_path),
        str(backing_path),
        0.1,
        1.0,
        profile,
        "top-center",
        preview_mask_path=str(mask_path),
        use_raster_preview_center=True,
    )
    # Segmented GLB center in world space is (35.0, 35.0); canvas height is 70.0,
    # so artwork coordinate (x, y) lives at world (x, y + 70.0).
    assert 35.0 + segmented_ax == pytest.approx(expected_x, abs=1e-6)
    assert 35.0 + segmented_ay == pytest.approx(expected_y + 70.0, abs=1e-6)

    analytic_ax, analytic_ay = worker_keychain_anchor(
        str(body_path),
        str(backing_path),
        0.1,
        1.0,
        profile,
        "top-center",
        preview_mask_path=str(mask_path),
        use_raster_preview_center=False,
    )
    assert 40.0 + analytic_ax == pytest.approx(expected_x, abs=1e-6)
    assert 30.0 + analytic_ay == pytest.approx(expected_y + 70.0, abs=1e-6)


def test_resolve_keychain_anchor_endpoint_switches_center_by_active_vector_glb_renderer(
    tmp_path: Path,
) -> None:
    import shapely
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from shapely.geometry import box
    from shapely.ops import unary_union
    from api.dependencies import get_file_registry, get_session_store, get_worker_pool
    from api.file_registry import FileRegistry
    from api.preview_cache_artifacts import externalize_preview_cache
    from api.routers.converter import preview as preview_router
    from api.session_store import SessionStore
    from core.keychain_attachment import LoopProfile, solve_vector_loop

    class _InlinePool:
        async def submit(self, worker, *args):
            return worker(*args)

    store = SessionStore(ttl=600)
    registry = FileRegistry()
    app = FastAPI()
    app.include_router(preview_router.router, prefix="/api/convert")
    app.dependency_overrides[get_session_store] = lambda: store
    app.dependency_overrides[get_file_registry] = lambda: registry
    app.dependency_overrides[get_worker_pool] = _InlinePool

    body_svg = unary_union([box(10.0, 10.0, 60.0, 60.0), box(69.95, 69.95, 70.0, 70.0)])
    mask = np.zeros((700, 700), dtype=bool)
    mask[100:600, 100:600] = True
    profile = LoopProfile(width=4.0, length=5.5, hole=2.5, angle=0.0)
    body_mm = shapely.affinity.scale(body_svg, 1.0, -1.0, origin=(0, 0))
    expected_x, expected_y = solve_vector_loop(body_mm, profile, "top-center")

    def _make_session(glb_renderer: str) -> str:
        session_id = store.create()
        raw_cache = {
            "modeling_mode": config.ModelingMode.VECTOR,
            "glb_renderer": glb_renderer,
            "target_width_mm": 70.0,
            "target_w": 700,
            "target_h": 700,
            "pixel_scale": 0.1,
            "mask_solid": mask,
            "backing_mask": mask,
            "keychain_vector_body": np.frombuffer(shapely.to_wkb(body_svg), dtype=np.uint8),
            "keychain_vector_mm_per_unit": 1.0,
        }
        store.put(
            session_id,
            "preview_cache",
            externalize_preview_cache(session_id, store, raw_cache, root_dir=tmp_path),
        )
        return session_id

    try:
        with TestClient(app) as client:
            seg_session = _make_session("segmented")
            resp_seg = client.post(
                "/api/convert/keychain-anchor",
                json={
                    "session_id": seg_session,
                    "width": 4.0,
                    "length": 5.5,
                    "hole": 2.5,
                    "angle": 0.0,
                    "preset": "top-center",
                },
            )
            assert resp_seg.status_code == 200, resp_seg.text
            seg = resp_seg.json()
            assert 35.0 + seg["x"] == pytest.approx(expected_x, abs=1e-6)
            assert 35.0 + seg["y"] == pytest.approx(expected_y + 70.0, abs=1e-6)

            ana_session = _make_session("vector_analytic")
            resp_ana = client.post(
                "/api/convert/keychain-anchor",
                json={
                    "session_id": ana_session,
                    "width": 4.0,
                    "length": 5.5,
                    "hole": 2.5,
                    "angle": 0.0,
                    "preset": "top-center",
                },
            )
            assert resp_ana.status_code == 200, resp_ana.text
            ana = resp_ana.json()
            assert 40.0 + ana["x"] == pytest.approx(expected_x, abs=1e-6)
            assert 30.0 + ana["y"] == pytest.approx(expected_y + 70.0, abs=1e-6)
    finally:
        store.clear_all()
        registry.clear_all()


def test_native_vector_keychain_loop_ignores_near_transparent_corner_ghost(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default native SVG path must exclude < 0.01 opacity ghosts from 3MF keychain placement."""
    monkeypatch.setattr(config, "MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("LUMINA_VECTOR_SKIP_2D_PREVIEW", "1")
    monkeypatch.setenv("LUMINA_MAX_WORKERS", "1")
    svg = tmp_path / "badge_with_ghost.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 70 70">'
        '  <rect x="10" y="10" width="25" height="25" fill="#dc143c"/>'
        '  <path d="M69 70 L70 69 L70 70 Z" fill="rgb(95%,92%,91%)" fill-opacity="0.007843"/>'
        "</svg>",
        encoding="utf-8",
    )
    lut = tmp_path / "palette.json"
    lut.write_text(
        json.dumps(
            {
                "palette": ["White", "Red", "Yellow", "Blue"],
                "color_mode": "4-Color (RYBW)",
                "layer_order": "Top2Bottom",
                "max_color_layers": 5,
                "layer_height_mm": 0.08,
                "entries": [
                    {"rgb": [255, 255, 255], "recipe": ["White"] * 5},
                    {"rgb": [220, 20, 60], "recipe": ["Red"] * 5},
                ],
            }
        ),
        encoding="utf-8",
    )
    result = worker_generate_model(
        str(svg),
        str(lut),
        {
            "modeling_mode": config.ModelingMode.VECTOR,
            "target_width_mm": 70.0,
            "spacer_thick": 1.2,
            "structure_mode": "Double-sided",
            "color_mode": "4-Color (RYBW)",
            "add_loop": True,
            "loop_position_preset": "top-center",
            "loop_width": 4.0,
            "loop_length": 5.5,
            "loop_hole": 2.5,
            "loop_angle": 0.0,
            "loop_pos": None,
            "printer_id": "bambu-a1",
            "enable_wipe_tower_auto_placement": False,
        },
    )
    assert result["threemf_path"], result["status_msg"]
    parts = _read_named_exported_parts(Path(result["threemf_path"]))
    assert "Keychain_Loop" in parts
    non_loop_xy = np.vstack(
        [pts[:, :2] for name, entries in parts.items() if name != "Keychain_Loop" for pts, _ in entries]
    )
    loop_xy = parts["Keychain_Loop"][0][0][:, :2]
    body_cx = float(non_loop_xy[:, 0].min() + non_loop_xy[:, 0].max()) / 2.0
    body_span_x = float(non_loop_xy[:, 0].max() - non_loop_xy[:, 0].min())
    loop_cx = float(loop_xy[:, 0].min() + loop_xy[:, 0].max()) / 2.0
    # Main badge is 25 mm wide (+0.15 mm backing margin per side = 25.3 mm);
    # without filtering the corner ghost it would span ~60.3 mm and pull the
    # top-center loop toward the badge's top-right corner.
    assert body_span_x < 26.0
    assert loop_cx == pytest.approx(body_cx, abs=0.05)


def _section_overlap_and_gap(path: Path) -> tuple[float, float, float]:
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    import trimesh
    from core.cloisonne_mesh import _from_mesh
    from core.cloisonne_optics import _polygons

    parts = _read_named_exported_parts(path)
    loop_pts, loop_faces = parts["Keychain_Loop"][0]
    loop = trimesh.Trimesh(loop_pts, loop_faces, process=False)
    z = 0.5 * (loop.bounds[0, 2] + loop.bounds[1, 2])
    loop_sec = _polygons(_from_mesh(loop).slice(z))
    body_secs = []
    color_secs = []
    for name, entries in parts.items():
        if name == "Keychain_Loop":
            continue
        for pts, faces in entries:
            mesh = trimesh.Trimesh(pts, faces, process=False)
            if mesh.bounds[0, 2] - 1e-6 <= z <= mesh.bounds[1, 2] + 1e-6:
                sec = _polygons(_from_mesh(mesh).slice(z))
                body_secs.append(sec)
                if name not in {"Backing", "Outline", "Wire", "Coating"}:
                    color_secs.append(sec)
    body = unary_union(body_secs)
    color = unary_union(color_secs) if color_secs else Polygon()
    return (
        float(loop_sec.intersection(color).area) if not color.is_empty else 0.0,
        float(loop_sec.distance(body)),
        float(loop_sec.boundary.intersection(body.boundary.buffer(0.0002)).length),
    )


@pytest.mark.parametrize("mode", [config.ModelingMode.HIGH_FIDELITY, config.ModelingMode.PIXEL, config.ModelingMode.VECTOR])
@pytest.mark.parametrize("structure", ["Single-sided", "Double-sided"])
@pytest.mark.parametrize("enable_outline", [False, True])
def test_keychain_loop_without_cloisonne_avoids_optical_overlap(
    tmp_path, monkeypatch, mode, structure, enable_outline,
) -> None:
    """A keychain loop must seat on the body without covering optical color layers."""
    monkeypatch.setattr(config, "MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("LUMINA_VECTOR_SKIP_2D_PREVIEW", "1")
    monkeypatch.setenv("LUMINA_MAX_WORKERS", "1")
    lut = tmp_path / "palette.json"
    lut.write_text(json.dumps({
        "palette": ["White", "Red", "Yellow", "Blue"],
        "color_mode": "4-Color (RYBW)",
        "layer_order": "Top2Bottom",
        "max_color_layers": 5,
        "layer_height_mm": 0.08,
        "entries": [
            {"rgb": [220, 20, 60], "recipe": ["Red"] * 5},
            {"rgb": [0, 100, 240], "recipe": ["Blue"] * 5},
        ],
    }), encoding="utf-8")
    if mode == config.ModelingMode.VECTOR:
        source = tmp_path / "shape.svg"
        source.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 24">'
            '<path fill="#dc143c" d="M 0 0 H 16 V 24 H 0 Z"/>'
            '<path fill="#0064f0" d="M 16 0 H 40 V 24 H 16 Z"/>'
            "</svg>",
            encoding="utf-8",
        )
    else:
        source = tmp_path / "shape.png"
        rgba = np.zeros((24, 40, 4), dtype=np.uint8)
        rgba[:, :16] = (220, 20, 60, 255)
        rgba[:, 16:] = (0, 100, 240, 255)
        from PIL import Image
        Image.fromarray(rgba).save(source)
    result = worker_generate_model(
        str(source),
        str(lut),
        {
            "modeling_mode": mode,
            "target_width_mm": 40.0,
            "spacer_thick": 1.2,
            "structure_mode": structure,
            "color_mode": "4-Color (RYBW)",
            "add_loop": True,
            "loop_position_preset": "top-center",
            "loop_width": 6.0,
            "loop_length": 8.0,
            "loop_hole": 2.5,
            "loop_angle": 0.0,
            "loop_pos": None,
            "enable_outline": enable_outline,
            "outline_width": 1.2,
            "printer_id": "bambu-a1",
            "enable_wipe_tower_auto_placement": False,
        },
    )
    assert result["threemf_path"], result["status_msg"]
    parts = _read_named_exported_parts(Path(result["threemf_path"]))
    assert "Keychain_Loop" in parts
    if enable_outline:
        assert "Outline" in parts
    overlap, gap, contact = _section_overlap_and_gap(Path(result["threemf_path"]))
    assert overlap < 1e-4
    assert gap < 1e-3
    assert contact >= 0.4
    loop_mesh_pts, loop_mesh_faces = parts["Keychain_Loop"][0]
    import trimesh
    loop_mesh = trimesh.Trimesh(loop_mesh_pts, loop_mesh_faces, process=False)
    assert loop_mesh.is_volume
