"""Private, request-lifetime filesystem inputs for queued exports."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import ExitStack
import os
from pathlib import Path
import shutil
from typing import TypeVar

from anyio import CancelScope

from api.errors import preview_session_expired
from api.worker_pool import WorkerQueueCancellation, worker_queue_cancellation


_Result = TypeVar("_Result")


async def await_input_consumer(
    worker: Awaitable[_Result], *, discard: Callable[[_Result], None] | None = None,
) -> _Result:
    """Withdraw queued work or drain a running child before releasing its inputs."""
    cancellation = WorkerQueueCancellation()
    token = worker_queue_cancellation.set(cancellation)
    try:
        pending = asyncio.ensure_future(worker)
    finally:
        worker_queue_cancellation.reset(token)
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        cancellation.cancel_queued()
        # Repeated request cancellation must not interrupt file ownership.
        with CancelScope(shield=True):
            while not pending.done():
                try:
                    await asyncio.wait((pending,))
                except asyncio.CancelledError:
                    continue
            if not pending.cancelled() and pending.exception() is None and discard is not None:
                discard(pending.result())
        raise


async def export_resources() -> AsyncIterator[ExitStack]:
    with ExitStack() as stack:
        yield stack


def link_or_copy(source: str | Path, target: str | Path) -> str:
    try:
        os.link(source, target)
    except FileNotFoundError:
        raise
    except OSError:
        shutil.copyfile(source, target)
    return str(target)


class ExportInputs:
    """Detach only inputs whose lifetime is owned by the current session."""

    def __init__(self, directory: Path, owned: Iterable[str]) -> None:
        self.directory = directory
        self.owned = {Path(path).resolve() for path in owned}
        self.pinned: dict[Path, str] = {}

    def pin(self, path: str | None, *, lut: bool = False, editable: bool = False) -> str | None:
        if not path or path == "__material_archive__":
            return path
        source = Path(path).resolve()
        if source in self.pinned:
            return self.pinned[source]
        inside_owned_directory = not self.owned.isdisjoint(source.parents)
        owned = source in self.owned or inside_owned_directory
        if not owned and not editable:
            return path
        target = self.directory / str(len(self.pinned)) / source.name
        target.parent.mkdir()
        try:
            if source.is_dir():
                shutil.copytree(source, target, copy_function=link_or_copy)
            elif lut and inside_owned_directory and (source.parent / "dependencies").is_dir():
                # Restored LUTs embed absolute native database paths. Rebind those paths to this export.
                from core.projects.dependencies import pack_lut_source, unpack_lut_source

                target = Path(unpack_lut_source(pack_lut_source(str(source)), target.parent))
            elif editable:
                shutil.copyfile(source, target)
            else:
                link_or_copy(source, target)
        except FileNotFoundError as exc:
            raise preview_session_expired("An export input expired. Re-run preview and generate again.") from exc
        self.pinned[source] = str(target)
        return str(target)

    def worker_params(self, params: dict) -> dict:
        result = dict(params)
        for key, value in params.items():
            if isinstance(value, str) and (key.endswith("_path") or key == "materials_dir"):
                result[key] = self.pin(value)
        if "converter_params" in params:
            result["converter_params"] = self.worker_params(params["converter_params"])
        return result
