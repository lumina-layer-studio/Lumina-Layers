"""Preflight ZIP sizes and account for bytes emitted by the decompressor."""

from collections.abc import Iterator
from copy import copy
from dataclasses import dataclass
import lzma
import sys
from zipfile import BadZipFile, ZipFile, ZipInfo
import zlib

from core.errors import CoreError


class ZipBudgetError(CoreError):
    """A ZIP upload exceeded a compressed, expanded, or entry budget."""


def check_zip_archive_size(size: int, limit: int) -> None:
    if size > limit:
        raise ZipBudgetError(f"ZIP compressed size exceeds {limit} bytes.", "zip_archive_too_large")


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
        if len(entries) > self.max_entries:
            raise ZipBudgetError(f"ZIP contains more than {self.max_entries} entries.", "zip_too_many_entries")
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
        except (EOFError, RuntimeError, lzma.LZMAError, zlib.error) as exc:
            raise BadZipFile("Unreadable ZIP member") from exc
        except OSError as exc:
            if exc.errno is not None:
                raise
            raise BadZipFile("Unreadable ZIP member") from exc
        if size != member.file_size:
            raise BadZipFile("ZIP member expanded size differs from its declaration")
