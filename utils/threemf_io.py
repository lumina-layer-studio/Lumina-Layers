"""Publish native 3MF output only after its complete archive has been written."""

from __future__ import annotations

from contextlib import suppress
import errno
import os
from pathlib import Path
import shutil
import uuid
from typing import TYPE_CHECKING

from api.structured_logging import get_logger
from core.errors import ExportStorageError

if TYPE_CHECKING:
    import neroued_3mf as n3mf

log = get_logger(__name__)


def export_storage_error(target: Path, stage: str, exc: OSError, native: bool = False) -> ExportStorageError:
    directory = target.absolute().parent
    while not directory.exists() and directory != directory.parent:
        directory = directory.parent
    available = None
    with suppress(OSError):
        available = shutil.disk_usage(directory).free
    volume = directory
    while not volume.is_mount() and volume != volume.parent:
        volume = volume.parent
    winerror = getattr(exc, "winerror", None)
    # The native ZIP writer can omit errno when a full volume rejects the final write.
    if exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)) or winerror in (39, 112) or (
        native and stage == "write" and exc.errno is None and winerror is None
        and available is not None and available < 128 * 1024 ** 2
    ):
        code = "export_insufficient_storage"
    elif winerror in (32, 33) or exc.errno in (errno.EBUSY, getattr(errno, "ETXTBSY", -1)):
        code = "export_file_in_use"
    elif winerror == 5 or exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        code = "export_permission_denied"
    else:
        code = "export_write_failed"
    return ExportStorageError(code, str(target), stage, volume.drive or volume.name or volume.anchor,
                              available, exc.errno, winerror)


def write_3mf_document(
    output_path: str | Path, document: n3mf.Document, options: n3mf.WriteOptions,
) -> None:
    """Clean interrupted writes and preserve an existing complete destination."""
    import neroued_3mf as n3mf

    target = Path(output_path)
    temporary = None
    stage = "mkdir"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        stage = "mkstemp"
        candidate = target.with_name(f".lumina-3mf-{uuid.uuid4().hex}.tmp")
        with candidate.open("xb") as stream:
            temporary = candidate
            stage = "write"
            data = n3mf.write_to_buffer(document, options)
            if not data or stream.write(data) != len(data):
                raise OSError(errno.EIO, "Empty or incomplete 3MF archive")
        stage = "replace"
        os.replace(temporary, target)
    except OSError as exc:
        error = export_storage_error(target, stage, exc, isinstance(exc, n3mf.IOError))
        partial_bytes = None
        if temporary is not None:
            with suppress(OSError):
                partial_bytes = temporary.stat().st_size
        log.exception(
            "Could not save the 3MF. Check available disk space and write access to the output folder.",
            extra={
                "event": "native_3mf_write_failed", "path": str(target),
                "stage": stage, "error_type": type(exc).__name__, "error_message": str(exc),
                "os_error_number": exc.errno, "available_bytes": error.available_bytes,
                "partial_bytes": partial_bytes,
            },
        )
        raise error from exc
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
