"""Unit tests for ``utils.bambu_3mf_cover``.

中文标题：3MF 封面缩略图模块单元测试

测试覆盖（呼应 task 1 验收点）：

- 5 档目标尺寸（240×180 / 680×510 / 251×188 / 512×512 / 512×512）严格匹配 spec；
- RGBA 半透明图像合成到不透明纯白底，alpha 不会泄漏到输出；
- 占位 PNG 通过 ``PIL.Image.open(...).verify()``；
- letterbox 不裁切（缩放后保留宽高比），剩余区域 RGB 等于 (255, 255, 255)；
- 错误分类映射覆盖六类 ``error_type``，``cover_source is None`` 静默占位；
- WARNING 字段长度上限（``error_type`` ≤ 256、``error_message`` ≤ 2048）与
  ``fallback_action`` 取值；
- 路径来源的运行期缓存按 mtime 失效。

Writer-level export behaviour lives in
``tests/test_bambu_3mf_cover_integration_unit.py``; timing lives in
``tests/test_bambu_3mf_cover_perf_unit.py``.

呼应 Requirements 1.1, 2.1, 2.4, 2.5, 2.6, 2.7, 2.8, 6.1, 6.3, 8.4, 10.1,
10.4 / Property 1, 2, 3, 5, 7。
"""

from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Callable

import numpy as np
import pytest
from hypothesis import HealthCheck, Phase, example, given, settings, strategies as st
from PIL import Image

from utils.bambu_3mf_cover import (
    COVER_PLATE_SPECS,
    COVER_THUMBNAIL_SPECS,
    CoverPngBundle,
    CoverSpec,
    CoverThumbnailBuilder,
)
from utils import bambu_3mf_cover as cover_module


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_ALL_SPECS = COVER_THUMBNAIL_SPECS + COVER_PLATE_SPECS
_ERROR_TYPE_LIMIT = 256
_ERROR_MESSAGE_LIMIT = 2048


def _decode_png(data: bytes) -> Image.Image:
    """Decode PNG bytes into a fully-loaded Pillow image."""
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def _verify_png(data: bytes) -> None:
    """Run ``PIL.Image.open(...).verify()`` and raise on failure."""
    Image.open(io.BytesIO(data)).verify()


def _bundle_field(bundle: CoverPngBundle, spec: CoverSpec) -> bytes:
    """Map a CoverSpec to its corresponding bytes field on the bundle."""
    return {
        "package": bundle.thumbnail_3mf,
        "middle": bundle.thumbnail_middle,
        "small": bundle.thumbnail_small,
        "plate": bundle.plate_main,
        "plate_no_light": bundle.plate_no_light,
    }[spec.logical_name]


# ---------------------------------------------------------------------------
# Module-level constants and dataclasses
# ---------------------------------------------------------------------------


def test_merged_plate_preserves_double_precision_at_pixel_centers() -> None:
    # The left edge lies just beyond the center of column 100. Rounding
    # vertices to float32 would include this column in both output images.
    renderer = cover_module.PlatePreviewRenderer([[0, 0], [512, 0], [512, 512], [0, 512]])
    left = 100.500001
    vertices = np.array([[left, 100, 1], [104, 100, 1], [104, 104, 1], [left, 104, 1]])
    faces = np.array([[0, 1, 2], [2, 3, 0]], dtype=np.uint32)
    renderer.add_mesh(vertices, faces, (30, 60, 90), 0x030201)

    top, pick = renderer.images()
    expected = np.zeros((512, 512, 4), dtype=np.uint8)
    expected[408:412, 101:104] = (30, 60, 90, 255)
    np.testing.assert_array_equal(np.asarray(top), expected)
    expected[408:412, 101:104] = (1, 2, 3, 255)
    np.testing.assert_array_equal(np.asarray(pick), expected)


class TestCoverSpecConstants:
    """Lock spec constants against design.md and the reference 3MF sample."""

    def test_thumbnail_specs_have_three_entries(self) -> None:
        assert len(COVER_THUMBNAIL_SPECS) == 3

    def test_plate_specs_have_two_entries(self) -> None:
        assert len(COVER_PLATE_SPECS) == 2

    def test_thumbnail_spec_dimensions_match_design(self) -> None:
        sizes = [(s.logical_name, s.width, s.height) for s in COVER_THUMBNAIL_SPECS]
        assert sizes == [
            ("package", 240, 180),
            ("middle", 680, 510),
            ("small", 251, 188),
        ]

    def test_plate_spec_dimensions_are_512_square(self) -> None:
        for spec in COVER_PLATE_SPECS:
            assert (spec.width, spec.height) == (512, 512)
            assert spec.relationship_type is None

    def test_thumbnail_spec_zip_paths_match_reference_sample(self) -> None:
        # Paths must match `元数据分析/ferris+wheel+electric3.3mf` exactly,
        # including the `.thumbnails` directory casing.
        zip_paths = [s.zip_path for s in COVER_THUMBNAIL_SPECS]
        assert zip_paths == [
            "Auxiliaries/.thumbnails/thumbnail_3mf.png",
            "Auxiliaries/.thumbnails/thumbnail_middle.png",
            "Auxiliaries/.thumbnails/thumbnail_small.png",
        ]

    def test_thumbnail_spec_relationship_types_match_glossary(self) -> None:
        rel_types = [s.relationship_type for s in COVER_THUMBNAIL_SPECS]
        assert rel_types == [
            (
                "http://schemas.openxmlformats.org/package/2006/"
                "relationships/metadata/thumbnail"
            ),
            "http://schemas.bambulab.com/package/2021/cover-thumbnail-middle",
            "http://schemas.bambulab.com/package/2021/cover-thumbnail-small",
        ]

    def test_plate_spec_zip_paths_match_design(self) -> None:
        zip_paths = [s.zip_path for s in COVER_PLATE_SPECS]
        assert zip_paths == [
            "Metadata/plate_1.png",
            "Metadata/plate_no_light_1.png",
        ]

    def test_cover_spec_is_frozen(self) -> None:
        spec = COVER_THUMBNAIL_SPECS[0]
        with pytest.raises((AttributeError, Exception)):
            spec.width = 999  # type: ignore[misc]


class TestCoverPngBundleShape:
    """Bundle dataclass fields are immutable bytes + warning metadata."""

    def test_bundle_is_frozen(self) -> None:
        bundle = CoverThumbnailBuilder().build(None)
        with pytest.raises((AttributeError, Exception)):
            bundle.is_placeholder = False  # type: ignore[misc]

    def test_bundle_fields_are_bytes(self) -> None:
        bundle = CoverThumbnailBuilder().build(None)
        for field_name in (
            "thumbnail_3mf",
            "thumbnail_middle",
            "thumbnail_small",
            "plate_main",
            "plate_no_light",
        ):
            assert isinstance(getattr(bundle, field_name), bytes)


# ---------------------------------------------------------------------------
# Successful build path
# ---------------------------------------------------------------------------


class TestSuccessfulBuild:
    """End-to-end: an opaque RGB image yields five real PNGs at the right sizes."""

    @pytest.fixture
    def red_rgb_image(self) -> Image.Image:
        return Image.new("RGB", (100, 100), (200, 30, 40))

    def test_build_returns_real_bundle_for_rgb_input(
        self, red_rgb_image: Image.Image
    ) -> None:
        bundle = CoverThumbnailBuilder().build(red_rgb_image)
        assert bundle.is_placeholder is False
        assert bundle.warning is None

    @pytest.mark.parametrize(
        "spec",
        _ALL_SPECS,
        ids=[s.logical_name for s in _ALL_SPECS],
    )
    def test_each_field_decodes_to_exact_target_size_and_rgb_mode(
        self, red_rgb_image: Image.Image, spec: CoverSpec
    ) -> None:
        bundle = CoverThumbnailBuilder().build(red_rgb_image)
        decoded = _decode_png(_bundle_field(bundle, spec))
        assert decoded.size == (spec.width, spec.height)
        assert decoded.mode == "RGB"

    @pytest.mark.parametrize(
        "spec",
        _ALL_SPECS,
        ids=[s.logical_name for s in _ALL_SPECS],
    )
    def test_each_field_passes_pil_verify(
        self, red_rgb_image: Image.Image, spec: CoverSpec
    ) -> None:
        bundle = CoverThumbnailBuilder().build(red_rgb_image)
        _verify_png(_bundle_field(bundle, spec))

    def test_plate_main_and_plate_no_light_are_byte_equal_for_same_source(
        self, red_rgb_image: Image.Image
    ) -> None:
        # Both plate specs are 512×512 with the same letterbox parameters; the
        # two outputs must be byte-identical for the same source (R8.4 implies
        # this because the source is decoded once and `_letterbox_fit` is
        # deterministic).
        bundle = CoverThumbnailBuilder().build(red_rgb_image)
        assert bundle.plate_main == bundle.plate_no_light

    def test_build_decodes_source_only_once(
        self, red_rgb_image: Image.Image, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Property 9 (one decode shared by every image size). Wraps the module-level
        # helpers via monkeypatch to count invocations.
        decode_calls = _count_decodes(monkeypatch)
        CoverThumbnailBuilder().build(red_rgb_image)
        assert len(decode_calls) == 1

    def test_build_resizes_and_encodes_each_distinct_size_once(
        self, red_rgb_image: Image.Image, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        encode_calls: list = []
        letterbox_calls: list = []
        original_letterbox = cover_module._letterbox_fit
        original_encode = cover_module._encode_png

        def counting_letterbox(image, target):
            letterbox_calls.append(target)
            return original_letterbox(image, target)

        def counting_encode(image):
            encode_calls.append(image.size)
            return original_encode(image)

        monkeypatch.setattr(cover_module, "_letterbox_fit", counting_letterbox)
        monkeypatch.setattr(cover_module, "_encode_png", counting_encode)

        CoverThumbnailBuilder().build(red_rgb_image)
        assert len(letterbox_calls) == 4
        assert encode_calls == letterbox_calls
        assert set(letterbox_calls) == {
            (240, 180),
            (680, 510),
            (251, 188),
            (512, 512),
        }


class TestBuildOverInputSpace:
    """Every source size and mode yields five verified RGB PNGs at spec size.

    Fill colour does not affect the output geometry, so each example is a
    uniform image; the arms bias toward tiny and typical sizes while still
    reaching the ``4096`` edge of the accepted range.
    """

    _DIMS = st.one_of(
        st.integers(min_value=1, max_value=8),
        st.integers(min_value=9, max_value=300),
        st.sampled_from([512, 1024, 2048, 4096]),
    )

    @settings(
        max_examples=50,
        deadline=None,
        phases=tuple(p for p in Phase if p != Phase.shrink),
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
    )
    @given(
        width=_DIMS,
        height=_DIMS,
        mode=st.sampled_from(["RGB", "RGBA", "L"]),
        level=st.integers(0, 255),
    )
    @example(width=1, height=4096, mode="L", level=0)
    @example(width=4096, height=1, mode="RGBA", level=7)
    def test_build_outputs_match_spec_sizes_rgb_mode_and_verify(
        self, width: int, height: int, mode: str, level: int
    ) -> None:
        fill = {"RGB": (level, 255 - level, 64), "RGBA": (level, 40, 200, level), "L": level}[mode]
        bundle = CoverThumbnailBuilder().build(Image.new(mode, (width, height), fill))
        for spec in _ALL_SPECS:
            data = _bundle_field(bundle, spec)
            _verify_png(data)
            decoded = _decode_png(data)
            assert decoded.size == (spec.width, spec.height), spec.logical_name
            assert decoded.mode == "RGB", spec.logical_name

    @pytest.mark.parametrize(
        "source_size, white_corners",
        [
            ((4, 3), (False, False, False, False)),
            ((257, 193), (False, True, False, True)),
            ((680, 509), (False, False, True, True)),
            ((100, 100), (True, True, True, True)),
        ],
    )
    def test_letterbox_corners_preserve_content_and_white_padding(
        self,
        source_size: tuple[int, int],
        white_corners: tuple[bool, bool, bool, bool],
    ) -> None:
        """Check exact fit, one-pixel bands and padding on both sides."""
        content = (154, 37, 12)
        bundle = CoverThumbnailBuilder().build(Image.new("RGB", source_size, content))
        decoded = _decode_png(bundle.thumbnail_middle)
        assert decoded.size == (680, 510)
        corners = [
            decoded.getpixel((0, 0)),
            decoded.getpixel((679, 0)),
            decoded.getpixel((0, 509)),
            decoded.getpixel((679, 509)),
        ]
        assert corners == [(255, 255, 255) if white else content for white in white_corners]


# ---------------------------------------------------------------------------
# Letterbox semantics
# ---------------------------------------------------------------------------


class TestLetterboxFit:
    """Direct tests on ``_letterbox_fit`` covering R2.4/R2.5/R2.6/R2.7."""

    def test_letterbox_returns_target_size_rgb_mode(self) -> None:
        src = Image.new("RGB", (100, 100), (10, 20, 30))
        out = cover_module._letterbox_fit(src, (240, 180))
        assert out.size == (240, 180)
        assert out.mode == "RGB"

    def test_letterbox_does_not_crop_wide_source(self) -> None:
        # Source 200×50 (4:1) into 100×100 — height becomes 25, width 100.
        # Pixels along the horizontal stripe should match source color, top
        # and bottom borders should be opaque white.
        src = Image.new("RGB", (200, 50), (10, 200, 50))
        out = cover_module._letterbox_fit(src, (100, 100))

        # Top-left corner is in the white letterbox area (since target h=100
        # but scaled image only covers rows ~37..62).
        assert out.getpixel((0, 0)) == (255, 255, 255)
        assert out.getpixel((99, 0)) == (255, 255, 255)
        assert out.getpixel((0, 99)) == (255, 255, 255)
        assert out.getpixel((99, 99)) == (255, 255, 255)

        # Center pixel falls inside the source content area.
        center = out.getpixel((50, 50))
        # LANCZOS is exact on a uniform-color rectangle.
        assert center == (10, 200, 50)

    def test_letterbox_does_not_crop_tall_source(self) -> None:
        src = Image.new("RGB", (50, 200), (200, 30, 40))
        out = cover_module._letterbox_fit(src, (100, 100))
        # Left and right vertical strips should be white letterbox.
        assert out.getpixel((0, 50)) == (255, 255, 255)
        assert out.getpixel((99, 50)) == (255, 255, 255)
        # Center column is content.
        assert out.getpixel((50, 50)) == (200, 30, 40)

    def test_letterbox_preserves_uniform_color_for_same_aspect_ratio(self) -> None:
        # Square source into square target: no letterbox bands.
        src = Image.new("RGB", (200, 200), (123, 200, 50))
        out = cover_module._letterbox_fit(src, (100, 100))
        # Sample interior pixels far from edges; LANCZOS resampling on a
        # uniform color preserves the exact color in the interior.
        assert out.getpixel((50, 50)) == (123, 200, 50)
        assert out.getpixel((10, 10)) == (123, 200, 50)


class TestRgbaCompositeToWhite:
    """RGBA / half-transparent input must composite to opaque white."""

    def test_fully_transparent_rgba_yields_pure_white_output(self) -> None:
        # 100×100 image with alpha=0 everywhere. After compositing, every
        # pixel of the letterboxed output should be (255, 255, 255).
        src = Image.new("RGBA", (100, 100), (0, 200, 50, 0))
        bundle = CoverThumbnailBuilder().build(src)
        decoded = _decode_png(bundle.thumbnail_3mf)
        # Sample interior pixels — borders are white via letterbox, interior
        # must also be white because the original was fully transparent.
        for x, y in [(120, 90), (60, 90), (200, 90), (120, 30), (120, 150)]:
            if 0 <= x < decoded.width and 0 <= y < decoded.height:
                assert decoded.getpixel((x, y)) == (255, 255, 255)

    def test_half_transparent_rgba_blends_toward_white(self) -> None:
        # Source: 100×100 image, fully covered by green at alpha=128. After
        # compositing onto opaque white the interior should be roughly halfway
        # between (0, 200, 50) and (255, 255, 255), i.e. ≈ (128, 228, 153).
        src = Image.new("RGBA", (100, 100), (0, 200, 50, 128))
        bundle = CoverThumbnailBuilder().build(src)
        decoded = _decode_png(bundle.thumbnail_3mf)
        # Center pixel is inside the scaled content area.
        cx, cy = decoded.width // 2, decoded.height // 2
        r, g, b = decoded.getpixel((cx, cy))
        # Tolerance covers PNG quantization + LANCZOS resampling.
        assert 110 <= r <= 145, f"r={r} not in [110,145]"
        assert 215 <= g <= 240, f"g={g} not in [215,240]"
        assert 140 <= b <= 170, f"b={b} not in [140,170]"

    def test_rgba_path_outputs_rgb_mode_no_alpha(self) -> None:
        src = Image.new("RGBA", (100, 100), (10, 20, 30, 200))
        bundle = CoverThumbnailBuilder().build(src)
        for spec in _ALL_SPECS:
            decoded = _decode_png(_bundle_field(bundle, spec))
            assert decoded.mode == "RGB"


# ---------------------------------------------------------------------------
# Placeholder paths and error classification
# ---------------------------------------------------------------------------


class TestSilentPlaceholder:
    """``cover_source is None`` is the silent calibration / kit path."""

    def test_none_source_returns_placeholder_without_warning(self) -> None:
        bundle = CoverThumbnailBuilder().build(None)
        assert bundle.is_placeholder is True
        assert bundle.warning is None

    def test_placeholder_pngs_pass_pil_verify(self) -> None:
        bundle = CoverThumbnailBuilder().build(None)
        for spec in _ALL_SPECS:
            _verify_png(_bundle_field(bundle, spec))

    def test_placeholder_pngs_have_correct_sizes_and_rgb_mode(self) -> None:
        bundle = CoverThumbnailBuilder().build(None)
        for spec in _ALL_SPECS:
            decoded = _decode_png(_bundle_field(bundle, spec))
            assert decoded.size == (spec.width, spec.height)
            assert decoded.mode == "RGB"

    def test_placeholder_pngs_are_pure_white(self) -> None:
        bundle = CoverThumbnailBuilder().build(None)
        for spec in _ALL_SPECS:
            decoded = _decode_png(_bundle_field(bundle, spec))
            assert decoded.getpixel((decoded.width // 2, decoded.height // 2)) == (
                255,
                255,
                255,
            )

    def test_placeholder_cache_is_reused_across_builds(self) -> None:
        # Process-lifetime cache: same bytes object identity for the same size.
        b1 = CoverThumbnailBuilder().build(None)
        b2 = CoverThumbnailBuilder().build(None)
        assert b1.thumbnail_3mf is b2.thumbnail_3mf
        assert b1.plate_main is b2.plate_main


def _write_bytes(path: Path, data: bytes) -> str:
    path.write_bytes(data)
    return str(path)


_ERROR_CASES: list[tuple[str, Callable[[Path], object], str]] = [
    ("missing_path", lambda tmp: str(tmp / "no_such.png"), "source_unavailable"),
    ("zero_byte_file", lambda tmp: _write_bytes(tmp / "empty.png", b""), "source_empty"),
    ("empty_bytes", lambda tmp: b"", "source_empty"),
    ("corrupt_bytes", lambda tmp: b"not a png at all", "source_decode_error"),
    (
        "corrupt_file",
        lambda tmp: _write_bytes(tmp / "bad.png", b"not really a png file"),
        "source_decode_error",
    ),
    ("unsupported_type", lambda tmp: 12345, "source_unsupported_type"),
]


class TestErrorClassification:
    """``error_type`` mapping covers the documented source categories."""

    @pytest.mark.parametrize(
        "make_source, expected_error_type",
        [case[1:] for case in _ERROR_CASES],
        ids=[case[0] for case in _ERROR_CASES],
    )
    def test_bad_source_yields_classified_placeholder_warning(
        self,
        tmp_path: Path,
        make_source: Callable[[Path], object],
        expected_error_type: str,
    ) -> None:
        bundle = CoverThumbnailBuilder().build(make_source(tmp_path))
        assert bundle.is_placeholder is True
        assert bundle.warning is not None
        assert bundle.warning["error_type"] == expected_error_type
        assert bundle.warning["fallback_action"] == "placeholder_written"
        message = bundle.warning["error_message"]
        assert isinstance(message, str) and 0 < len(message) <= _ERROR_MESSAGE_LIMIT

    def test_valid_path_returns_real_bundle(self, tmp_path: Path) -> None:
        path = tmp_path / "good.png"
        Image.new("RGB", (100, 100), (10, 200, 50)).save(path, format="PNG")
        bundle = CoverThumbnailBuilder().build(str(path))
        assert bundle.is_placeholder is False
        assert bundle.warning is None

    def test_valid_bytes_returns_real_bundle(self) -> None:
        buf = io.BytesIO()
        Image.new("RGB", (100, 100), (10, 200, 50)).save(buf, format="PNG")
        bundle = CoverThumbnailBuilder().build(buf.getvalue())
        assert bundle.is_placeholder is False
        assert bundle.warning is None


class TestWarningFieldLengths:
    """R6.3 caps: ``error_type`` ≤ 256 and ``error_message`` ≤ 2048 characters."""

    @pytest.mark.parametrize(
        "value, limit, expected",
        [
            ("hello", 2048, "hello"),
            ("hello", 5, "hello"),
            ("x" * 256, 256, "x" * 256),
            ("x" * 5000, 2048, "x" * 2045 + "..."),
            ("y" * 1000, 256, "y" * 253 + "..."),
            ("z" * 4096, 1024, "z" * 1021 + "..."),
            ("abcdef", 3, "abc"),
        ],
        ids=["short", "short-at-limit", "at-limit", "message", "error-type", "path", "no-room-for-suffix"],
    )
    def test_truncate_cuts_with_ellipsis_only_when_over_limit(
        self, value: str, limit: int, expected: str
    ) -> None:
        assert cover_module._truncate(value, limit) == expected

    def test_make_warning_caps_long_error_message(self) -> None:
        warning = cover_module._make_warning("source_decode_error", "x" * 5000)
        assert len(warning["error_message"]) == _ERROR_MESSAGE_LIMIT
        assert warning["error_message"].endswith("...")
        assert warning["fallback_action"] == "placeholder_written"

    def test_make_warning_caps_long_error_type(self) -> None:
        warning = cover_module._make_warning("y" * 1000, "boom")
        assert len(warning["error_type"]) == _ERROR_TYPE_LIMIT
        assert warning["error_type"].endswith("...")

    def test_builder_clamps_message_for_overlong_missing_path(
        self, tmp_path: Path
    ) -> None:
        # The synthesized "no such file" message exceeds the cap; the path
        # never has to exist on disk.
        bundle = CoverThumbnailBuilder().build(str(tmp_path / f"{'x' * 3000}.png"))
        assert bundle.is_placeholder is True
        assert bundle.warning is not None
        assert bundle.warning["error_type"] == "source_unavailable"
        assert len(bundle.warning["error_message"]) == _ERROR_MESSAGE_LIMIT
        assert bundle.warning["error_message"].endswith("...")
        assert bundle.warning["fallback_action"] == "placeholder_written"


class TestEncodeFailureFallback:
    """If ``_encode_png`` raises mid-build, the whole bundle is placeholder."""

    def test_encode_failure_downgrades_to_placeholder(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(image):
            raise RuntimeError("synthetic encode failure")

        monkeypatch.setattr(cover_module, "_encode_png", boom)
        bundle = CoverThumbnailBuilder().build(Image.new("RGB", (100, 100), 0))
        # Encode failure should map to cover_encode_error and a placeholder
        # bundle. Since _encode_png is also used by the placeholder helper,
        # the placeholder bundle will rely on the cache populated during
        # earlier tests; if the cache is empty in this isolated test run we
        # still expect the build to fall back without raising.
        assert bundle.is_placeholder is True
        assert bundle.warning is not None
        assert bundle.warning["error_type"] == "cover_encode_error"
        assert bundle.warning["fallback_action"] == "placeholder_written"


class TestMemoryFailurePropagation:
    """Allocator failures must stop export instead of entering placeholders."""

    def test_decode_memory_error_is_not_downgraded(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            cover_module,
            "_composite_to_white",
            lambda _image: (_ for _ in ()).throw(
                MemoryError("cover decode allocation failed")
            ),
        )

        with pytest.raises(MemoryError, match="cover decode allocation failed"):
            CoverThumbnailBuilder().build(Image.new("RGB", (100, 100), 0))

    def test_encode_memory_error_is_not_downgraded(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            cover_module,
            "_encode_png",
            lambda _image: (_ for _ in ()).throw(
                MemoryError("cover encode allocation failed")
            ),
        )

        with pytest.raises(MemoryError, match="cover encode allocation failed"):
            CoverThumbnailBuilder().build(Image.new("RGB", (100, 100), 0))

    def test_png_verify_memory_error_is_not_wrapped(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            cover_module.Image,
            "open",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                MemoryError("cover verify allocation failed")
            ),
        )

        with pytest.raises(MemoryError, match="cover verify allocation failed"):
            cover_module._encode_png(Image.new("RGB", (8, 8), 0))


# ---------------------------------------------------------------------------
# RGB-mode invariant on output PNGs
# ---------------------------------------------------------------------------


class TestEncodedPngsAreRgbWithoutAlpha:
    """Every encoded PNG must decode to mode ``"RGB"`` (R2.6 — no alpha)."""

    @pytest.mark.parametrize(
        "mode, fill",
        [("RGB", 128), ("RGBA", (10, 20, 30, 200)), ("L", 100)],
    )
    def test_every_source_mode_encodes_rgb_outputs(self, mode: str, fill) -> None:
        bundle = CoverThumbnailBuilder().build(Image.new(mode, (50, 50), fill))
        for spec in _ALL_SPECS:
            assert _decode_png(_bundle_field(bundle, spec)).mode == "RGB"


def test_encoded_roles_preserve_direct_lanczos_pixels_on_translucent_edges():
    source = Image.new("RGBA", (23, 31), (51, 220, 149, 0))
    source.paste((110, 57, 251, 127), (2, 1, 20, 29))
    opaque = Image.alpha_composite(Image.new("RGBA", source.size, "white"), source).convert("RGB")
    bundle = CoverThumbnailBuilder().build(source)
    for spec in _ALL_SPECS:
        scale = min(spec.width / source.width, spec.height / source.height)
        size = (round(scale * source.width), round(scale * source.height))
        expected = Image.new("RGB", (spec.width, spec.height), "white")
        expected.paste(opaque.resize(size, Image.Resampling.LANCZOS),
                       ((spec.width - size[0]) // 2, (spec.height - size[1]) // 2))
        assert _decode_png(_bundle_field(bundle, spec)).tobytes() == expected.tobytes()


# ---------------------------------------------------------------------------
# Runtime cache for path sources
# ---------------------------------------------------------------------------


def _count_decodes(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    calls: list[object] = []
    original_decode = cover_module._decode_source

    def counting_decode(source):
        calls.append(source)
        return original_decode(source)

    monkeypatch.setattr(cover_module, "_decode_source", counting_decode)
    return calls


def test_cover_thumbnail_builder_reuses_cached_path_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repeated unchanged path sources should not be decoded again."""
    cover_path = tmp_path / "cover.png"
    Image.new("RGB", (32, 24), (255, 0, 0)).save(cover_path)
    cover_module.clear_cover_thumbnail_cache()
    calls = _count_decodes(monkeypatch)

    builder = CoverThumbnailBuilder()
    first = builder.build(str(cover_path))
    second = builder.build(str(cover_path))

    assert len(calls) == 1
    assert first.thumbnail_3mf == second.thumbnail_3mf
    assert first.plate_main == second.plate_main


def test_cover_thumbnail_builder_invalidates_cached_path_when_file_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A changed cover image at the same path must rebuild the PNG bundle."""
    cover_path = tmp_path / "cover.png"
    Image.new("RGB", (32, 24), (255, 0, 0)).save(cover_path)
    first_mtime_ns = os.stat(cover_path).st_mtime_ns
    cover_module.clear_cover_thumbnail_cache()
    calls = _count_decodes(monkeypatch)

    builder = CoverThumbnailBuilder()
    first = builder.build(str(cover_path))
    Image.new("RGB", (32, 24), (0, 0, 255)).save(cover_path)
    changed_mtime_ns = first_mtime_ns + 1_000_000_000
    os.utime(cover_path, ns=(changed_mtime_ns, changed_mtime_ns))
    second = builder.build(str(cover_path))

    assert len(calls) == 2
    assert first.thumbnail_3mf != second.thumbnail_3mf
