# -*- coding: utf-8 -*-
"""
Upload temp-file tests for HEIC/HEIF API layer support.

Feature: heic-api-support
Covers the temp-file suffix rules of ``upload_to_tempfile`` and the HEIC
conversion path of ``ensure_png_tempfile`` over their finite input domains.
MIME mapping for HEIC/HEIF lives in ``tests/test_mime_type_properties.py``.
"""

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.file_bridge import upload_to_tempfile, ensure_png_tempfile, HEIC_EXTENSIONS


# ── Helpers ────────────────────────────────────────────────────────────


def _make_upload_file(filename: str, content: bytes = b"test") -> MagicMock:
    """Create a mock UploadFile with given filename and content.
    创建具有指定文件名和内容的模拟 UploadFile。
    """
    mock = MagicMock()
    mock.filename = filename
    # UploadFile.read() is a finite stream.  The SVG upload path reads in
    # bounded chunks, so returning the payload forever would model an
    # infinitely large upload instead of a small in-memory file.
    mock.read = AsyncMock(side_effect=[content, b""])
    return mock


# ── Property 3: Temp file suffix behavior ──────────────────────────────
# Feature: heic-api-support, Property 3: Temp file suffix behavior
# **Validates: Requirements 5.1, 5.2**
@pytest.mark.parametrize("ext", [".heic", ".heif", ".png", ".jpg", ".svg", ""])
@pytest.mark.parametrize("explicit_suffix", [None, ".png", ".jpg", ".tmp", ".heic"])
def test_temp_file_suffix_behavior(ext: str, explicit_suffix) -> None:
    """Explicit suffix wins, then the filename extension, then ``.tmp``.

    **Validates: Requirements 5.1, 5.2**
    """
    mock_file = _make_upload_file(f"照片1{ext}")
    path = asyncio.run(upload_to_tempfile(mock_file, suffix=explicit_suffix))
    try:
        assert path.endswith(explicit_suffix or ext or ".tmp"), path
    finally:
        if os.path.exists(path):
            os.unlink(path)


# ── Property 2: HEIC conversion output path correctness ────────────────
# Feature: heic-api-support, Property 2: HEIC conversion output path
# **Validates: Requirements 3.4**

NON_HEIC_EXTENSIONS = [".png", ".jpg", ".bmp", ".gif", ".webp", ".svg"]


@pytest.mark.parametrize("ext", NON_HEIC_EXTENSIONS)
def test_ensure_png_non_heic_preserves_extension(ext: str) -> None:
    """Non-HEIC files pass through with original extension preserved.
    非 HEIC 文件直接透传，保留原始扩展名。

    Feature: heic-api-support, Property 2: HEIC conversion output path

    **Validates: Requirements 3.4**
    """
    mock_file = _make_upload_file(f"photo{ext}", content=b"fake image data")
    path = asyncio.run(ensure_png_tempfile(mock_file))
    try:
        assert path.endswith(ext), (
            f"Expected {ext} suffix, got {path}"
        )
    finally:
        if os.path.exists(path):
            os.unlink(path)


@pytest.mark.parametrize("ext", sorted(HEIC_EXTENSIONS))
def test_ensure_png_heic_outputs_png(ext: str) -> None:
    """HEIC/HEIF files are converted to PNG output path.
    HEIC/HEIF 文件转换后输出路径以 .png 结尾。

    Feature: heic-api-support, Property 2: HEIC conversion output path

    **Validates: Requirements 3.4**
    """
    # Create a real small PNG image as content (PIL can open it regardless of ext)
    from PIL import Image as PILImage
    import io as _io

    buf = _io.BytesIO()
    PILImage.new("RGB", (2, 2), (255, 0, 0)).save(buf, "PNG")
    png_bytes = buf.getvalue()

    mock_file = _make_upload_file(f"photo{ext}", content=png_bytes)

    # HAS_HEIF must be True for the conversion path to execute
    with patch("api.file_bridge.HAS_HEIF", True):
        path = asyncio.run(ensure_png_tempfile(mock_file))
    try:
        assert path.endswith(".png"), (
            f"Expected .png suffix for HEIC input, got {path}"
        )
    finally:
        if os.path.exists(path):
            os.unlink(path)
