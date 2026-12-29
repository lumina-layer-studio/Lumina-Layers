"""Top-level worker functions for vectorizer CPU tasks.
Vectorizer CPU 任务的顶层工作函数。

These functions run in separate processes via ProcessPoolExecutor.
All arguments must be picklable (file paths, scalars, dicts of scalars).
这些函数通过 ProcessPoolExecutor 在独立进程中运行。
所有参数必须可序列化（文件路径、标量、标量字典）。

Design rules:
- Top-level functions only (no methods) — must be picklable.
- Accept only file paths (str) and scalar parameters.
- Large results (SVG content) are written to temp files; paths are returned.
- All imports of neroued_vectorizer are lazy (inside function body).
"""

import os
import struct
import tempfile
import time
import zlib
from typing import BinaryIO

from api.structured_logging import get_logger

# Accepted upload formats the native loader cannot decode, detected by content.
# 已接受但原生加载器无法解码的格式（按文件内容识别）。
_NATIVE_UNREADABLE_FORMATS = frozenset({"WEBP", "TIFF"})
_TIFF_SIGNATURES = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
_PNG_NATIVE_MODES = frozenset({"1", "L", "LA", "P", "RGB", "RGBA", "I;16"})
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_COPY_BLOCK_SIZE = 1024 * 1024
_TEMP_UNLINK_ATTEMPTS = 3
PENDING_CLEANUP_PATHS = "_pending_cleanup_paths"


def _scan_png_exif(source: BinaryIO, target: BinaryIO | None = None) -> bool:
    """Find EXIF in a complete PNG. With a target, verify CRCs and copy other chunks."""
    file_size = source.seek(0, os.SEEK_END)
    source.seek(0)
    signature = source.read(len(_PNG_SIGNATURE))
    if signature != _PNG_SIGNATURE:
        return False
    if target is not None:
        target.write(signature)
    has_header = has_pixels = has_exif = False
    while True:
        header = source.read(8)
        if len(header) != 8:
            return False
        length, kind = struct.unpack(">I4s", header)
        if length > 0x7fffffff:
            return False
        if kind == b"IHDR":
            if has_header or length != 13:
                return False
            has_header = True
        elif not has_header or (kind == b"IEND" and length != 0):
            return False
        chunk_end = source.tell() + length + 4  # Includes the CRC.
        if chunk_end > file_size:
            return False
        has_pixels |= kind == b"IDAT"
        has_exif |= kind == b"eXIf"
        if target is None:
            source.seek(chunk_end)
        else:
            keep_chunk = kind != b"eXIf"
            if keep_chunk:
                target.write(header)
            crc = zlib.crc32(kind)
            remaining = length
            while remaining:
                block = source.read(min(remaining, _PNG_COPY_BLOCK_SIZE))
                if not block:
                    return False
                crc = zlib.crc32(block, crc)
                if keep_chunk:
                    target.write(block)
                remaining -= len(block)
            encoded_crc = source.read(4)
            if encoded_crc != struct.pack(">I", crc):
                return False
            if keep_chunk:
                target.write(encoded_crc)
        if kind == b"IEND":
            return has_pixels and has_exif and chunk_end == file_size


def _remove_worker_temp(path: str, pending_cleanup_paths: set[str] | None) -> None:
    for attempt in range(_TEMP_UNLINK_ATTEMPTS):
        try:
            os.unlink(path)
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            if attempt + 1 < _TEMP_UNLINK_ATTEMPTS:
                time.sleep(0.01 * (attempt + 1))
                continue
            get_logger(__name__).warning(
                "Failed to clean vectorizer worker temp file",
                extra={
                    "event": "worker_vectorize_temp_cleanup_failed",
                    "temp_path": path,
                    "attempts": _TEMP_UNLINK_ATTEMPTS,
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                },
            )
    if pending_cleanup_paths is not None:
        pending_cleanup_paths.add(path)


def _copy_png_without_exif(
    image_path: str, temp_dir: str, pending_cleanup_paths: set[str] | None,
) -> str | None:
    """Create the handoff only for scanned PNGs with EXIF."""
    fd, png_path = tempfile.mkstemp(suffix=".png", dir=temp_dir)
    copied = False
    try:
        with os.fdopen(fd, "wb") as target, open(image_path, "rb") as source:
            valid = _scan_png_exif(source, target)
        copied = valid  # Closing the output must also have succeeded.
        return png_path if copied else None
    finally:
        if not copied:
            _remove_worker_temp(png_path, pending_cleanup_paths)


def _transcode_for_native_loader(
    image_path: str, temp_dir: str, *, ignore_native_exif: bool = False,
    pending_cleanup_paths: set[str] | None = None,
) -> str | None:
    """Return an owned PNG path when the native loader needs a handoff.

    Preserve full unsigned 16-bit samples and clamp negative signed samples.
    Pillow applies TIFF Orientation when decoding. Strip EXIF before V3 can
    rotate the stored pixels of PNG and JPEG. If Pillow cannot open or decode
    the file, keep the native path.
    """
    try:
        with open(image_path, "rb", buffering=0) as source:
            head = source.read(12)
            is_png = ignore_native_exif and head.startswith(_PNG_SIGNATURE)
            if is_png and not _scan_png_exif(source):
                return None
    except OSError:
        return None
    if is_png:
        # Keep compressed pixels and strip every EXIF chunk. Pillow would
        # decode the full image and can reduce truecolor PNGs to 8 bit.
        return _copy_png_without_exif(image_path, temp_dir, pending_cleanup_paths)

    is_webp = head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    check_exif = ignore_native_exif and head.startswith(b"\xff\xd8")
    if not (is_webp or head[:4] in _TIFF_SIGNATURES or check_exif):
        return None

    from PIL import Image, UnidentifiedImageError

    try:
        img = Image.open(image_path)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError):
        return None

    with img:
        if img.format not in _NATIVE_UNREADABLE_FORMATS:
            if not check_exif or img.format != "JPEG":
                return None
            try:
                needs_exif_removal = img.getexif().get(274, 1) != 1
            except (struct.error, ValueError, TypeError, SyntaxError, OSError, Image.DecompressionBombError):
                return None
            if not needs_exif_removal:
                return None

        try:
            img.load()
        except (Image.DecompressionBombError, OSError, SyntaxError):
            return None
        if (
            img.format == "TIFF"
            and img.mode == "I"
            and img.tag_v2.get(258) == (16,)  # BitsPerSample
            and img.tag_v2.get(339) == (2,)  # SampleFormat: signed integer
        ):
            # Pillow decodes signed 16-bit grey as I. PNG cannot store signed
            # samples; clamp negatives to zero and retain positive values so
            # the native loader can normalize them at their original precision.
            img = img.convert("I;16")
        elif img.mode.startswith("I;16") and img.mode != "I;16":
            # Other 16-bit grey byte orders (e.g. big-endian I;16B) clip at 255
            # when converted directly; go through 32-bit I to keep 0..65535.
            # 其他字节序的 16 位灰度直接转换会截断到 255，经 I 中转以保留完整范围。
            img = img.convert("I").convert("I;16")
        elif img.mode not in _PNG_NATIVE_MODES:
            img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
        fd, png_path = tempfile.mkstemp(suffix=".png", dir=temp_dir)
        try:
            os.close(fd)
            img.save(png_path, "PNG", exif=b"")
        except Exception:
            _remove_worker_temp(png_path, pending_cleanup_paths)
            raise
    return png_path


_NATIVE_FORMAT_RETRY_MESSAGES = frozenset({
    "failed to decode image buffer",
    "failed to decode gif image buffer",
    "unsupported pixel format",
    "image samples must be uint8 or uint16",
    "image must be a 2d gray, bgr, or bgra image",
})


def _should_retry_native_with_pillow(exc: Exception) -> bool:
    """Retry only when the native decoder rejected a file Pillow may still read."""
    message = str(exc).strip().lower()
    return message in _NATIVE_FORMAT_RETRY_MESSAGES or message.startswith("failed to read image:")


def _pillow_png_handoff(
    image_path: str, temp_dir: str, pending_cleanup_paths: set[str] | None,
) -> str | None:
    """Decode with Pillow and write a PNG the native loader can consume."""
    from PIL import Image, UnidentifiedImageError

    try:
        img = Image.open(image_path)
    except Image.DecompressionBombError:
        raise
    except (UnidentifiedImageError, OSError):
        return None

    with img:
        try:
            img.load()
        except Image.DecompressionBombError:
            raise
        except (OSError, SyntaxError):
            return None
        if img.mode.startswith("I;16") and img.mode != "I;16":
            img = img.convert("I").convert("I;16")
        elif img.mode not in _PNG_NATIVE_MODES:
            has_alpha = "A" in img.getbands() or "transparency" in img.info
            img = img.convert("RGBA" if has_alpha else "RGB")
        fd, png_path = tempfile.mkstemp(suffix=".png", dir=temp_dir)
        try:
            os.close(fd)
            img.save(png_path, "PNG", exif=b"")
        except Exception:
            _remove_worker_temp(png_path, pending_cleanup_paths)
            raise
    return png_path


def _native_image_input(image_path: str) -> str | bytes:
    """Return the input to hand to the native loader for ``image_path``.
    返回交给原生加载器的输入。

    The native path loader opens files with a narrow (non-Unicode) API on
    Windows, so a path with non-ASCII characters (e.g. a Chinese user name in
    TEMP_DIR) fails with "Failed to load image". For such paths the file is
    read in Python and passed as encoded bytes, which the native library
    decodes with the same flags as its path loader. ASCII paths, and files
    Python cannot read, keep the original path handoff and native errors.
    原生路径加载器在 Windows 上使用非 Unicode 接口打开文件，含非 ASCII 字符的
    路径（如 TEMP_DIR 中的中文用户名）会报 "Failed to load image"。此类路径在
    Python 中读取后以编码字节传入，原生库按与路径加载相同的标志解码。ASCII
    路径以及 Python 无法读取的文件保持原路径传入和原生错误。

    Args:
        image_path (str): Uploaded image temp path. (上传图像临时路径)

    Returns:
        str | bytes: The original path, or the file's encoded bytes.
            (原路径，或文件的编码字节)
    """
    if image_path.isascii():
        return image_path
    try:
        with open(image_path, "rb") as f:
            return f.read()
    except OSError:
        return image_path


def worker_vectorize(image_path: str, params: dict) -> dict:
    """Execute image vectorization in a worker process.
    在工作进程中执行图像矢量化。

    Calls ``neroued_vectorizer.vectorize()`` with the supplied parameters,
    writes the SVG output to a temporary file, and returns a dict of
    results including file path and statistics.

    Args:
        image_path (str): Path to the input image file. (输入图像文件路径)
        params (dict): Validated legacy settings and optional V3 overrides.

    Returns:
        dict: Result dictionary with keys: (结果字典，包含以下键)
            - svg_path (str): Path to the generated SVG file.
            - width (int): Source image width in pixels.
            - height (int): Source image height in pixels.
            - num_shapes (int): Number of shapes in the SVG.
            - num_colors (int): Number of resolved colors.
            - palette (list[str]): Hex color strings of the palette.
    """
    import re

    import neroued_vectorizer as nv
    from api.workers.vectorizer_compat import build_vectorizer_config, read_vectorizer_result

    log = get_logger(__name__)

    native_input_path: str | None = None
    pending_cleanup_paths: set[str] = set()
    payload: dict = {}
    failure: Exception | None = None
    try:
        from config import TEMP_DIR

        config, is_v3, warnings = build_vectorizer_config(nv, params)

        log.info(
            "Worker vectorization started",
            extra={
                "event": "worker_vectorize_started",
                "image_path": image_path,
                "params": params,
            },
        )

        native_input_path = _transcode_for_native_loader(
            image_path, TEMP_DIR, ignore_native_exif=is_v3,
            pending_cleanup_paths=pending_cleanup_paths,
        )
        try:
            result = nv.vectorize(_native_image_input(native_input_path or image_path), config)
        except Exception as native_exc:
            if native_input_path is not None or not _should_retry_native_with_pillow(native_exc):
                raise
            retry_path = _pillow_png_handoff(image_path, TEMP_DIR, pending_cleanup_paths)
            if retry_path is None:
                raise
            native_input_path = retry_path
            result = nv.vectorize(_native_image_input(native_input_path), config)

        svg_content, palette_hex, metadata = read_vectorizer_result(result, is_v3, warnings)
        if "data-lumina-origin=" not in svg_content:
            svg_content = re.sub(
                r"(<svg\b)",
                r'\1 data-lumina-origin="image-vectorizer"',
                svg_content,
                count=1,
                flags=re.IGNORECASE,
            )

        payload = {
            "width": result.width,
            "height": result.height,
            "num_shapes": result.num_shapes,
            "num_colors": result.resolved_num_colors,
            "palette": palette_hex,
            **metadata,
        }
        fd, svg_path = tempfile.mkstemp(suffix=".svg", dir=TEMP_DIR)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(svg_content)
        except Exception:
            _remove_worker_temp(svg_path, pending_cleanup_paths)
            raise
        payload["svg_path"] = svg_path
    except Exception as exc:
        failure = exc
        raise
    finally:
        for path in (image_path, native_input_path):
            if path is not None:
                _remove_worker_temp(path, pending_cleanup_paths)
        if pending_cleanup_paths:
            pending = sorted(pending_cleanup_paths)
            if failure is None:
                payload[PENDING_CLEANUP_PATHS] = pending
            else:
                setattr(failure, PENDING_CLEANUP_PATHS, pending)
    return payload
