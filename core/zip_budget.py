"""Preflight ZIP sizes and account for bytes emitted by the decompressor."""

from collections.abc import Iterator
from copy import copy
from dataclasses import dataclass
from struct import Struct
import sys
from typing import BinaryIO
import zipfile
from zipfile import BadZipFile, ZipFile, ZipInfo
import zlib

from core.errors import CoreError

ZIP_MAX_CENTRAL_DIRECTORY_BYTES = 8 * 1024**2
_CENTRAL_DIRECTORY_HEADER = Struct("<4s24xHHH12x")


class ZipBudgetError(CoreError):
    """A ZIP upload exceeded a compressed, expanded, or entry budget."""


def check_zip_archive_size(size: int, limit: int) -> None:
    if size > limit:
        raise ZipBudgetError(f"ZIP compressed size exceeds {limit} bytes.", "zip_archive_too_large")


def _check_entry_count(count: int, limit: int) -> None:
    if count > limit:
        raise ZipBudgetError(f"ZIP contains more than {limit} entries.", "zip_too_many_entries")


def preflight_zip_directory(stream: BinaryIO, max_entries: int) -> None:
    """Bound central directory bytes and record count before ZipFile allocates them."""
    # Use the same bounded EOCD/ZIP64 lookup as ZipFile, including its handling
    # of archive comments and prepended data, so both passes inspect the same directory.
    try:
        end = zipfile._EndRecData(stream)
    except OSError as exc:
        raise BadZipFile("Unreadable ZIP end record") from exc
    if end is None:
        raise BadZipFile("ZIP end record not found")
    _check_entry_count(end[zipfile._ECD_ENTRIES_TOTAL], max_entries)
    size = end[zipfile._ECD_SIZE]
    if size > ZIP_MAX_CENTRAL_DIRECTORY_BYTES:
        raise ZipBudgetError(
            f"ZIP central directory exceeds {ZIP_MAX_CENTRAL_DIRECTORY_BYTES} bytes.",
            "zip_central_directory_too_large",
        )

    directory_end = end[zipfile._ECD_LOCATION]
    if end[zipfile._ECD_SIGNATURE] == zipfile.stringEndArchive64:
        stream.seek(directory_end)
        if stream.read(4) == zipfile.stringEndArchive:
            # Older Python patch releases leave the location at the classic EOCD.
            directory_end -= zipfile.sizeEndCentDir64 + zipfile.sizeEndCentDir64Locator
    position = directory_end - size
    if position < 0:
        raise BadZipFile("Invalid ZIP central directory offset")

    # The EOCD count is a declaration. Check actual headers without reading
    # their variable-length fields or allocating any ZipInfo objects.
    count = 0
    while position < directory_end:
        stream.seek(position)
        header = stream.read(_CENTRAL_DIRECTORY_HEADER.size)
        if len(header) != _CENTRAL_DIRECTORY_HEADER.size:
            raise BadZipFile("Truncated ZIP central directory header")
        signature, filename_size, extra_size, comment_size = _CENTRAL_DIRECTORY_HEADER.unpack(header)
        position += _CENTRAL_DIRECTORY_HEADER.size + filename_size + extra_size + comment_size
        if signature != zipfile.stringCentralDir or position > directory_end:
            raise BadZipFile("Invalid ZIP central directory header")
        count += 1
        _check_entry_count(count, max_entries)


def _check_entry_size(size: int, limit: int) -> None:
    if size > limit:
        raise ZipBudgetError(f"ZIP entry expanded size exceeds {limit} bytes.", "zip_entry_too_large")


@dataclass
class ZipBudget:
    max_entries: int
    max_entry_bytes: int
    max_expanded_bytes: int
    expanded_bytes: int = 0

    def _check_expanded_size(self, size: int) -> None:
        if size > self.max_expanded_bytes:
            raise ZipBudgetError(
                f"ZIP total expanded size exceeds {self.max_expanded_bytes} bytes.",
                "zip_expanded_too_large",
            )

    def preflight(self, entries: list[ZipInfo], *, selected_parts: set[str] | None = None) -> None:
        _check_entry_count(len(entries), self.max_entries)
        total = 0
        for member in entries:
            if selected_parts is None or member.filename in selected_parts:
                _check_entry_size(member.file_size, self.max_entry_bytes)
            else:
                # Skipped parts count toward the archive budget at their declared size.
                self.expanded_bytes += member.file_size
            total += member.file_size
            self._check_expanded_size(total)

    def chunks(self, archive: ZipFile, member: ZipInfo) -> Iterator[bytes]:
        # ZipExtFile truncates output at ZipInfo.file_size. Keep the original
        # declaration for validation, but read through to the compressed end.
        stream_info = copy(member)
        stream_info.file_size = sys.maxsize
        size = 0
        try:
            with archive.open(stream_info) as source:
                while True:
                    read_size = min(
                        128 * 1024,
                        self.max_entry_bytes - size + 1,
                        self.max_expanded_bytes - self.expanded_bytes + 1,
                    )
                    block = source.read1(read_size)
                    if not block:
                        break
                    size += len(block)
                    self.expanded_bytes += len(block)
                    _check_entry_size(size, self.max_entry_bytes)
                    self._check_expanded_size(self.expanded_bytes)
                    yield block
        except (EOFError, RuntimeError, zlib.error) as exc:
            raise BadZipFile("Unreadable ZIP member") from exc
        except OSError as exc:
            if exc.errno is not None:
                raise
            raise BadZipFile("Unreadable ZIP member") from exc
        if size != member.file_size:
            raise BadZipFile("ZIP member expanded size differs from its declaration")
