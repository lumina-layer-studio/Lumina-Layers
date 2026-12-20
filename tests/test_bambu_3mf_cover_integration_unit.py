"""Writer-level integration tests for the 3MF cover-thumbnail contract.

中文标题：3MF 封面缩略图 writer 导出集成测试

``BambuStudio3MFWriter.export()`` must, for every ``cover_source`` it can be
given and for every supported slicer:

- write the three ``Auxiliaries/.thumbnails/*.png`` parts at spec size in RGB,
  byte-equal to the writer's ``CoverPngBundle``;
- rewrite ``_rels/.rels`` to the ``/3D/3dmodel.model`` relationship plus three
  cover relationships (``cover-rel-1..3``, slicer-native Type URIs, absolute
  Targets, unique Ids);
- keep exactly one ``png`` Default in ``[Content_Types].xml``;
- keep every PNG in the package valid under ``PIL.Image.open(...).verify()``;
- stay silent for ``cover_source=None`` (calibration / kit / recipe swatch
  callers) and emit exactly one ``bambu_3mf_cover_thumbnail_failed`` WARNING,
  with four non-empty capped fields, for a provided but unusable source;
- leave ``Metadata/*.config`` and every non-cover part independent of
  ``cover_source``.

Each logical export is written once per module and shared by the assertions
that inspect it. Builder-level behaviour lives in
``tests/test_bambu_3mf_cover_unit.py``.

Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5, 3.1, 3.4, 3.5, 6.1, 6.2, 6.3,
6.4, 6.5, 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 10.1, 10.2, 10.5 / Properties 1, 2, 3,
4, 5, 6, 7, 8, 9.
"""

from __future__ import annotations

import io
import logging
import xml.etree.ElementTree as ET
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Optional

import numpy as np
import pytest
import trimesh
from PIL import Image

from utils.bambu_3mf_cover import (
    COVER_PLATE_SPECS,
    COVER_THUMBNAIL_SPECS,
    CoverPngBundle,
)
from utils.bambu_3mf_writer import (
    BambuStudio3MFWriter,
    export_scene_with_bambu_metadata,
)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------


_RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_3DMODEL_TYPE = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"
_PRODUCTION_UUID = (
    "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}UUID"
)
_OPC_THUMBNAIL_TYPE = (
    "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"
)
_BAMBU_COVER_TYPES = (
    _OPC_THUMBNAIL_TYPE,
    "http://schemas.bambulab.com/package/2021/cover-thumbnail-middle",
    "http://schemas.bambulab.com/package/2021/cover-thumbnail-small",
)
_QIDI_COVER_TYPES = (
    _OPC_THUMBNAIL_TYPE,
    "http://schemas.qiditech.com/package/2021/cover-thumbnail-middle",
    "http://schemas.qiditech.com/package/2021/cover-thumbnail-small",
)
_COVER_TARGETS = (
    "/Auxiliaries/.thumbnails/thumbnail_3mf.png",
    "/Auxiliaries/.thumbnails/thumbnail_middle.png",
    "/Auxiliaries/.thumbnails/thumbnail_small.png",
)

_WRITER_LOGGER_NAME = "lumina.utils.bambu_3mf_writer"
_COVER_FAILED_EVENT = "bambu_3mf_cover_thumbnail_failed"
_WARNING_FIELDS = ("path", "error_type", "error_message", "fallback_action")
_WARNING_FIELD_LIMITS = {"path": 1024, "error_type": 256, "error_message": 2048}

# (printer_id, slicer) for the seven slicer IDs accepted by
# ``BambuStudio3MFWriter._get_app_version_str``; each printer ships a template.
SLICER_MATRIX: list[tuple[str, str]] = [
    ("bambu-p1s", "BambuStudio"),
    ("bambu-p1s", "OrcaSlicer"),
    ("snapmaker-u1", "SnapmakerOrca"),
    ("elegoo-cc2", "ElegooSlicer"),
    ("anycubic-kobra-x", "AnycubicSlicerNext"),
    ("flashforge-ad5x", "FlashStudio"),
    ("qidi-q2", "QIDIStudio"),
]
_SLICER_IDS = [slicer for _, slicer in SLICER_MATRIX]

_METADATA_CONFIG_PATHS = (
    "Metadata/model_settings.config",
    "Metadata/project_settings.config",
    "Metadata/slice_info.config",
)
# Parts allowed to differ when ``cover_source`` switches between ``None``
# (white placeholder plus native projection) and a real image.
_COVER_DRIVEN_PNG_PATHS = frozenset(
    {
        "Metadata/plate_1.png",
        "Metadata/plate_1_small.png",
        "Metadata/plate_no_light_1.png",
        *(spec.zip_path for spec in COVER_THUMBNAIL_SPECS),
    }
)


# ---------------------------------------------------------------------------
# Cover sources
# ---------------------------------------------------------------------------


def _png_bytes(mode: str, size: tuple[int, int], fill) -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, fill).save(buf, format="PNG")
    return buf.getvalue()


def _file_with(data: bytes, name: str) -> Callable[[Path], object]:
    def make(root: Path) -> str:
        path = root / name
        path.write_bytes(data)
        return str(path)

    return make


# Readable sources: the writer embeds a letterboxed cover and stays silent.
_GOOD_SOURCES: dict[str, Callable[[Path], object]] = {
    "red_png_path": _file_with(_png_bytes("RGB", (200, 100), (220, 30, 40)), "red.png"),
    "rgba_png_bytes": lambda root: _png_bytes("RGBA", (37, 5), (10, 200, 90, 77)),
    "gray_png_bytes": lambda root: _png_bytes("L", (1, 64), 13),
}

# Provided but unusable sources: placeholder cover plus one WARNING.
_FALLBACK_SOURCES: dict[str, tuple[Callable[[Path], object], str]] = {
    "missing_path": (lambda root: str(root / "no_such_file.png"), "source_unavailable"),
    "empty_file": (_file_with(b"", "empty.png"), "source_empty"),
    "empty_bytes": (lambda root: b"", "source_empty"),
    "unsupported_type": (lambda root: 12345, "source_unsupported_type"),
    "decode_error": (lambda root: b"not really a png", "source_decode_error"),
}

_SOURCES: dict[str, Callable[[Path], object]] = {
    "none": lambda root: None,
    **_GOOD_SOURCES,
    **{name: make for name, (make, _) in _FALLBACK_SOURCES.items()},
}


# ---------------------------------------------------------------------------
# Export helpers
# ---------------------------------------------------------------------------


def _make_writer(
    output_path: Path,
    *,
    cover_source: object,
    printer_id: str = "bambu-p1s",
    slicer: str = "BambuStudio",
) -> BambuStudio3MFWriter:
    """Build a minimal writer with two distinct meshes."""

    writer = BambuStudio3MFWriter(
        str(output_path),
        settings={},
        color_mode="4-Color",
        printer_id=printer_id,
        slicer=slicer,
        nozzle_size="0.4",
        cover_source=cover_source,
    )
    a = trimesh.creation.box(extents=[2, 2, 2])
    a.metadata["bambu_material_name"] = "White"
    writer.add_mesh(a, "White", (255, 255, 255))
    b = trimesh.creation.box(extents=[2, 2, 2])
    b.apply_translation([4, 0, 0])
    b.metadata["bambu_material_name"] = "Red"
    writer.add_mesh(b, "Red", (220, 30, 40))
    return writer


class _RecordList(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@contextmanager
def _cover_failed_warnings() -> Iterator[list[logging.LogRecord]]:
    """Collect ``bambu_3mf_cover_thumbnail_failed`` records from the writer logger.

    The handler is attached to the writer's own logger so the capture does not
    depend on propagation to the root logger.
    """

    target = logging.getLogger(_WRITER_LOGGER_NAME)
    handler = _RecordList()
    original_level = target.level
    target.addHandler(handler)
    target.setLevel(logging.WARNING)
    failed: list[logging.LogRecord] = []
    try:
        yield failed
    finally:
        target.removeHandler(handler)
        target.setLevel(original_level)
        failed.extend(
            record
            for record in handler.records
            if record.levelno == logging.WARNING
            and getattr(record, "event", None) == _COVER_FAILED_EVENT
        )


@dataclass(frozen=True)
class _Export:
    path: Path
    bundle: Optional[CoverPngBundle]
    warnings: tuple[logging.LogRecord, ...]


ExportFn = Callable[..., _Export]


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> ExportFn:
    """Return a memoised ``export(source_name, slicer=...)`` for this module.

    Every export lands in its own directory under the same basename so the
    ``source_file`` metadata key is identical across variants.
    """

    root = tmp_path_factory.mktemp("cover_exports")
    cache: dict[tuple[str, str], _Export] = {}
    printers = {slicer: printer for printer, slicer in SLICER_MATRIX}

    def run(source_name: str, slicer: str = "BambuStudio") -> _Export:
        key = (source_name, slicer)
        if key not in cache:
            out_dir = root / slicer / source_name
            out_dir.mkdir(parents=True)
            source = _SOURCES[source_name](out_dir.parent)
            writer = _make_writer(
                out_dir / "out.3mf",
                cover_source=source,
                printer_id=printers[slicer],
                slicer=slicer,
            )
            with _cover_failed_warnings() as warnings:
                writer.export()
            cache[key] = _Export(out_dir / "out.3mf", writer.cover_bundle, tuple(warnings))
        return cache[key]

    return run


def _decode_png(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def _verify_png(data: bytes) -> None:
    Image.open(io.BytesIO(data)).verify()


def _relationships(zf: zipfile.ZipFile) -> list[ET.Element]:
    root = ET.fromstring(zf.read("_rels/.rels"))
    return root.findall(f"{{{_RELS_NS}}}Relationship") or root.findall("Relationship")


def _cover_relationships(zf: zipfile.ZipFile) -> list[ET.Element]:
    return [
        rel
        for rel in _relationships(zf)
        if (rel.get("Target") or "").startswith("/Auxiliaries/.thumbnails/")
    ]


def _expected_cover_types(slicer: str) -> tuple[str, str, str]:
    return _QIDI_COVER_TYPES if slicer == "QIDIStudio" else _BAMBU_COVER_TYPES


def _assert_package_contract(path: Path, slicer: str) -> None:
    """Relationships, content types and PNG validity shared by every export."""

    with zipfile.ZipFile(path) as zf:
        rels = _relationships(zf)
        ids = [rel.get("Id") for rel in rels]
        assert len(rels) == 4, ids
        assert len(set(ids)) == 4 and all(ids), f"{slicer}: Ids {ids}"

        model_rels = [rel for rel in rels if rel.get("Target") == "/3D/3dmodel.model"]
        assert len(model_rels) == 1
        assert model_rels[0].get("Type") == _3DMODEL_TYPE

        cover = {rel.get("Type"): rel for rel in _cover_relationships(zf)}
        expected_types = _expected_cover_types(slicer)
        assert set(cover) == set(expected_types), f"{slicer}: {sorted(cover)}"
        for rel_type, target in zip(expected_types, _COVER_TARGETS):
            assert cover[rel_type].get("Target") == target
        assert sorted(rel.get("Id") for rel in cover.values()) == [
            "cover-rel-1",
            "cover-rel-2",
            "cover-rel-3",
        ]

        content_types = ET.fromstring(zf.read("[Content_Types].xml"))
        png_defaults = [
            child
            for child in content_types.findall(f"{{{_CT_NS}}}Default")
            if child.get("Extension", "").lower() == "png"
        ]
        assert len(png_defaults) == 1, f"{slicer}: {len(png_defaults)} png Defaults"
        assert png_defaults[0].get("ContentType") == "image/png"

        names = set(zf.namelist())
        for spec in COVER_THUMBNAIL_SPECS + COVER_PLATE_SPECS:
            assert spec.zip_path in names, f"{slicer}: missing {spec.zip_path}"
        for name in names:
            if name.lower().endswith(".png"):
                _verify_png(zf.read(name))
        for spec in COVER_THUMBNAIL_SPECS:
            decoded = _decode_png(zf.read(spec.zip_path))
            assert decoded.size == (spec.width, spec.height), spec.logical_name
            assert decoded.mode == "RGB", spec.logical_name


# ---------------------------------------------------------------------------
# Every cover_source variant (BambuStudio)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("source_name", list(_SOURCES))
def test_every_cover_source_writes_a_complete_package(
    export: ExportFn, source_name: str
) -> None:
    result = export(source_name)
    _assert_package_contract(result.path, "BambuStudio")
    assert result.bundle is not None
    with zipfile.ZipFile(result.path) as zf:
        assert zf.read(COVER_THUMBNAIL_SPECS[0].zip_path) == result.bundle.thumbnail_3mf
        assert zf.read(COVER_THUMBNAIL_SPECS[1].zip_path) == result.bundle.thumbnail_middle
        assert zf.read(COVER_THUMBNAIL_SPECS[2].zip_path) == result.bundle.thumbnail_small


@pytest.mark.parametrize("source_name", ["none", *_GOOD_SOURCES])
def test_absent_or_readable_source_is_silent(export: ExportFn, source_name: str) -> None:
    result = export(source_name)
    assert result.warnings == ()
    assert result.bundle is not None
    assert result.bundle.is_placeholder is (source_name == "none")


@pytest.mark.parametrize(
    "source_name, expected_error_type",
    [(name, error_type) for name, (_, error_type) in _FALLBACK_SOURCES.items()],
)
def test_unusable_source_emits_exactly_one_structured_warning(
    export: ExportFn, source_name: str, expected_error_type: str
) -> None:
    result = export(source_name)
    assert len(result.warnings) == 1, f"{source_name}: {len(result.warnings)} warnings"
    record = result.warnings[0]
    for field in _WARNING_FIELDS:
        value = getattr(record, field, None)
        assert isinstance(value, str) and value, f"{source_name}: {field}={value!r}"
        assert len(value) <= _WARNING_FIELD_LIMITS.get(field, len(value))
    assert getattr(record, "error_type") == expected_error_type
    assert getattr(record, "fallback_action") == "placeholder_written"
    assert getattr(record, "path").endswith(".3mf")
    assert result.bundle is not None and result.bundle.is_placeholder is True


def test_real_cover_drives_plate_previews(export: ExportFn) -> None:
    result = export("red_png_path")
    with zipfile.ZipFile(result.path) as zf:
        plate_main = zf.read("Metadata/plate_1.png")
        plate_no_light = zf.read("Metadata/plate_no_light_1.png")
    assert plate_main == plate_no_light
    decoded = _decode_png(plate_main)
    assert decoded.size == (512, 512)
    assert decoded.mode == "RGB"


def test_top_and_pick_are_aligned_native_projections(export: ExportFn) -> None:
    with zipfile.ZipFile(export("red_png_path").path) as zf:
        top = _decode_png(zf.read("Metadata/top_1.png"))
        pick = _decode_png(zf.read("Metadata/pick_1.png"))
    assert top.size == pick.size == (512, 512)
    assert top.mode == pick.mode == "RGBA"
    assert top.getchannel("A").tobytes() == pick.getchannel("A").tobytes()
    assert len(top.getcolors(512 * 512)) > 1
    assert {color for _, color in pick.getcolors(512 * 512)} == {
        (0, 0, 0, 0),
        (1, 0, 0, 255),
    }


def test_model_settings_keep_plate_thumbnail_keys(export: ExportFn) -> None:
    with zipfile.ZipFile(export("red_png_path").path) as zf:
        root = ET.fromstring(zf.read("Metadata/model_settings.config"))
    plate = root.find("./plate")
    assert plate is not None
    meta = {m.attrib["key"]: m.attrib["value"] for m in plate.findall("metadata")}
    assert meta["thumbnail_file"] == "Metadata/plate_1.png"
    assert meta["thumbnail_no_light_file"] == "Metadata/plate_no_light_1.png"
    assert meta["top_file"] == "Metadata/top_1.png"
    assert meta["pick_file"] == "Metadata/pick_1.png"


@pytest.mark.parametrize("source_name", ["none", "red_png_path", "missing_path"])
def test_export_leaves_no_intermediate_files(export: ExportFn, source_name: str) -> None:
    out = export(source_name).path
    assert sorted(p.name for p in out.parent.iterdir()) == ["out.3mf"]


def test_overlong_output_path_is_capped_in_warning(tmp_path: Path) -> None:
    # ``_ensure_cover_bundle`` only formats ``output_path``; nothing is written,
    # so the OS path limit never applies.
    fake_output = str(tmp_path / f"{'p' * 1500}.3mf")
    writer = BambuStudio3MFWriter(
        fake_output,
        settings={},
        color_mode="4-Color",
        printer_id="bambu-p1s",
        slicer="BambuStudio",
        nozzle_size="0.4",
        cover_source=str(tmp_path / "definitely_missing.png"),
    )
    with _cover_failed_warnings() as warnings:
        writer._ensure_cover_bundle()
    assert len(warnings) == 1
    record = warnings[0]
    assert getattr(record, "path") == fake_output[:1024]
    for field, limit in _WARNING_FIELD_LIMITS.items():
        assert len(getattr(record, field)) <= limit
    assert getattr(record, "fallback_action") == "placeholder_written"


# ---------------------------------------------------------------------------
# Cross-slicer structure and cover-source independence
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("printer_id", "slicer"), SLICER_MATRIX, ids=_SLICER_IDS)
@pytest.mark.parametrize("source_name", ["red_png_path", "none"])
def test_every_slicer_writes_a_complete_package(
    export: ExportFn, printer_id: str, slicer: str, source_name: str
) -> None:
    _assert_package_contract(export(source_name, slicer).path, slicer)


@pytest.mark.parametrize(("printer_id", "slicer"), SLICER_MATRIX, ids=_SLICER_IDS)
def test_silent_placeholder_thumbnails_are_pure_white(
    export: ExportFn, printer_id: str, slicer: str
) -> None:
    result = export("none", slicer)
    assert result.warnings == ()
    with zipfile.ZipFile(result.path) as zf:
        for spec in COVER_THUMBNAIL_SPECS:
            pixels = np.asarray(_decode_png(zf.read(spec.zip_path)))
            assert pixels.shape == (spec.height, spec.width, 3)
            assert np.all(pixels == 255), (
                f"{slicer}/{spec.logical_name}: placeholder is not pure white "
                f"(min={int(pixels.min())}, max={int(pixels.max())})"
            )


@pytest.mark.parametrize(("printer_id", "slicer"), SLICER_MATRIX, ids=_SLICER_IDS)
def test_only_cover_driven_parts_depend_on_cover_source(
    export: ExportFn, printer_id: str, slicer: str
) -> None:
    with_cover = export("red_png_path", slicer).path
    silent = export("none", slicer).path

    with zipfile.ZipFile(with_cover) as a_zf, zipfile.ZipFile(silent) as b_zf:
        a_names = set(a_zf.namelist())
        assert a_names == set(b_zf.namelist()), f"{slicer}: entry sets differ"
        for config in _METADATA_CONFIG_PATHS:
            assert config in a_names, f"{slicer}: missing {config}"
            assert a_zf.read(config) == b_zf.read(config), (
                f"{slicer}: {config} depends on cover_source"
            )

        differing: set[str] = set()
        for name in sorted(a_names):
            a_bytes, b_bytes = a_zf.read(name), b_zf.read(name)
            if name.endswith(".model"):
                # Normalize per-export Production UUIDs only.
                roots = [ET.fromstring(payload) for payload in (a_bytes, b_bytes)]
                for root in roots:
                    for element in root.iter():
                        element.attrib.pop(_PRODUCTION_UUID, None)
                a_bytes, b_bytes = (ET.tostring(root) for root in roots)
            if a_bytes != b_bytes:
                differing.add(name)

    assert differing - _COVER_DRIVEN_PNG_PATHS == set(), (
        f"{slicer}: unexpected differences {sorted(differing - _COVER_DRIVEN_PNG_PATHS)}"
    )


# ---------------------------------------------------------------------------
# Real call sites that pass cover_source=None
# ---------------------------------------------------------------------------


def _build_minimal_scene() -> trimesh.Scene:
    """Build a 2-mesh scene that mirrors what calibration call sites pass."""

    scene = trimesh.Scene()
    a = trimesh.creation.box(extents=[2, 2, 2])
    a.visual.face_colors = (255, 255, 255, 255)
    a.metadata["name"] = "White"
    scene.add_geometry(a, node_name="White", geom_name="White")
    b = trimesh.creation.box(extents=[2, 2, 2])
    b.apply_translation([4, 0, 0])
    b.visual.face_colors = (220, 30, 40, 255)
    b.metadata["name"] = "Red"
    scene.add_geometry(b, node_name="Red", geom_name="Red")
    return scene


def test_export_scene_with_cover_source_none_is_silent_and_complete(
    tmp_path: Path,
) -> None:
    out = tmp_path / "silent_none.3mf"
    with _cover_failed_warnings() as warnings:
        export_scene_with_bambu_metadata(
            scene=_build_minimal_scene(),
            output_path=str(out),
            slot_names=["White", "Red"],
            preview_colors={0: (255, 255, 255, 255), 1: (220, 30, 40, 255)},
            settings={"layer_height": "0.08", "initial_layer_height": "0.08"},
            color_mode="4-Color",
            printer_id="bambu-p1s",
            slicer="BambuStudio",
            nozzle_size="0.4",
            cover_source=None,
        )
    assert warnings == []
    _assert_package_contract(out, "BambuStudio")


def test_bw_calibration_board_does_not_emit_cover_failed_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from core.calibration import generate_bw_calibration_board

    monkeypatch.setattr("core.calibration.MODELS_DIR", str(tmp_path))
    with _cover_failed_warnings() as warnings:
        generate_bw_calibration_board(
            block_size_mm=3.0,
            gap_mm=0.4,
            backing_thickness_mm=0.4,
            printer_id="bambu-p1s",
            slicer="OrcaSlicer",
            nozzle_size="0.2",
        )
    assert warnings == []
