"""Property-based tests for MIME type inference correctness (Property 10).

Verifies that _guess_media_type() returns the correct MIME type for every
known file extension in any letter case (exact table, including HEIC/HEIF),
and falls back to application/octet-stream for generated unknown extensions.

**Validates: Requirements 2.4**
"""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from api.file_bridge import _guess_media_type

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

EXPECTED_MIME: dict[str, str] = {
    ".3mf": "application/vnd.ms-package.3dmanufacturing-3dmodel+xml",
    ".glb": "model/gltf-binary",
    ".zip": "application/zip",
    ".npy": "application/octet-stream",
    ".npz": "application/octet-stream",
    ".json": "application/json",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jfif": "image/jpeg",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".svg": "image/svg+xml",
    ".dng": "image/x-adobe-dng",
    ".cr2": "image/x-canon-cr2",
    ".cr3": "image/x-canon-cr3",
    ".nef": "image/x-nikon-nef",
    ".arw": "image/x-sony-arw",
    ".orf": "image/x-olympus-orf",
    ".rw2": "image/x-panasonic-rw2",
    ".raf": "image/x-fuji-raf",
    ".pef": "image/x-pentax-pef",
    ".srw": "image/x-samsung-srw",
    ".raw": "image/x-raw",
}

KNOWN_EXTENSIONS: list[str] = list(EXPECTED_MIME.keys())

# Extensions that should NOT match any known mapping
UNKNOWN_EXTENSIONS: list[str] = [
    ".txt", ".csv", ".pdf", ".doc", ".html", ".xml", ".yaml",
    ".mp3", ".mp4", ".avi", ".bmp", ".tiff", ".webp", ".obj",
]

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

# Random filename base: non-empty alphanumeric strings
filename_bases = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N")),
    min_size=1,
    max_size=30,
)

# Random unknown extensions: dot + 1-6 lowercase letters, filtered to exclude known
random_unknown_ext = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz",
    min_size=1,
    max_size=6,
).map(lambda s: f".{s}").filter(lambda e: e not in EXPECTED_MIME)


# ---------------------------------------------------------------------------
# Property 10: MIME type inference correctness
# ---------------------------------------------------------------------------


# **Validates: Requirements 2.1, 2.2, 2.4**
@pytest.mark.parametrize("ext", KNOWN_EXTENSIONS)
@pytest.mark.parametrize("spelling", [str.lower, str.upper, str.capitalize], ids=["lower", "upper", "mixed"])
def test_known_extensions_return_correct_mime_in_any_case(ext: str, spelling) -> None:
    """Every known extension maps to its MIME type whatever its letter case."""
    path = f"/tmp/photo 1.{spelling(ext[1:])}"
    assert _guess_media_type(path) == EXPECTED_MIME[ext]


# **Validates: Requirements 2.4**
@given(ext=random_unknown_ext, base=filename_bases)
@settings(max_examples=200)
def test_unknown_extensions_return_octet_stream(ext: str, base: str) -> None:
    """For unknown extensions, _guess_media_type falls back to application/octet-stream."""
    path = f"{base}{ext}" if base else f"file{ext}"
    result = _guess_media_type(path)
    assert result == "application/octet-stream", (
        f"Unknown extension {ext!r}: expected 'application/octet-stream', got {result!r}"
    )
