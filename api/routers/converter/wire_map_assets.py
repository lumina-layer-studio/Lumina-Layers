"""Ownership of the active wire guide and immutable per-export inputs."""

import asyncio
from collections.abc import AsyncIterator, Awaitable
from contextlib import ExitStack
import errno
import os
from pathlib import Path
import shutil
import tempfile
from typing import TypeVar

from anyio import CancelScope

from api.errors import preview_session_expired, to_http_exception
from api.file_registry import FileRegistry
from api.schemas.converter import CloisonneOptions
from api.session_store import SessionStore, session_asset_lock
from core.errors import WireMapRequiredError

from .generation_params import session_wire_map_params


_FIELDS = tuple(f"cloisonne_wire_map_{key}" for key in ("path", "kind", "size", "filename", "thumbnail_url"))


def wire_map_thumbnail_id(session: dict) -> str:
    return (session.get("cloisonne_wire_map_thumbnail_url") or "").removeprefix("/api/files/")


def swap_wire_map(store: SessionStore, sid: str, values: dict) -> tuple[str | None, str]:
    """Publish the new guide and return the pair previously owned by this session."""
    previous = store.get(sid) or {}
    old_path = previous.get("cloisonne_wire_map_path")
    old_thumbnail = wire_map_thumbnail_id(previous)
    if not store.update_active_fields(sid, values, remove=_FIELDS,
                                      temp_path=values.get("cloisonne_wire_map_path"), retire_path=old_path):
        raise preview_session_expired("请重新预览后上传掐丝图。 / Re-run preview before uploading a wire map.")
    return old_path, old_thumbnail


def retire_wire_map(store: SessionStore, registry: FileRegistry, sid: str, old_path: str | None, old_thumbnail: str) -> None:
    if old_path and not registry.unlink_if_unreferenced(old_path):
        # Retry a temporarily busy filesystem entry during session cleanup.
        store.register_temp_file(sid, old_path)
    if old_thumbnail:
        registry.cleanup_file(old_thumbnail)


_Result = TypeVar("_Result")


async def await_input_consumer(worker: Awaitable[_Result]) -> _Result:
    """Drain a running worker before its request releases the input workspace."""
    pending = asyncio.ensure_future(worker)
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        with CancelScope(shield=True):
            while not pending.done():
                try:
                    await asyncio.shield(pending)
                except asyncio.CancelledError:
                    continue
        raise


async def export_resources() -> AsyncIterator[ExitStack]:
    with ExitStack() as stack:
        yield stack


def pin_wire_map(path: str, directory: Path) -> str:
    """A filesystem link keeps the selected bytes alive until the export workspace closes."""
    source = Path(path)
    target = directory / ("guide" + source.suffix)
    try:
        os.link(source, target, follow_symlinks=False)
    except OSError as exc:
        if exc.errno in {errno.EXDEV, errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS}:
            shutil.copyfile(source, target)
            return str(target)
        if exc.errno != errno.ENOENT:
            raise
        raise to_http_exception(WireMapRequiredError(), "cloisonne") from exc
    return str(target)


def pin_session_wire_map(request: CloisonneOptions, store: SessionStore, sid: str, *,
                         resources: ExitStack | None = None, directory: Path | None = None) -> dict:
    if not request.enable_cloisonne or request.cloisonne_wire_source != "custom":
        return {}
    with session_asset_lock(sid):
        params = session_wire_map_params(request, store.get(sid) or {})
        source = params["cloisonne_wire_map_path"]
        if directory is None:
            assert resources is not None
            directory = Path(resources.enter_context(tempfile.TemporaryDirectory(dir=Path(source).parent)))
        return {"cloisonne_wire_map_path": pin_wire_map(source, directory)}
