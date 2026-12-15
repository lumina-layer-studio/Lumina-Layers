"""Session-owned project resources; never install into the user's library."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
import shutil
import tempfile
import zipfile
from typing import Any, Callable, TypeVar

from fastapi import HTTPException, UploadFile

from api.structured_logging import get_logger
from config import TEMP_DIR
from core.material_lut_synthesis import load_multiple_materials
from core.projects.dependencies import MAX_DEPENDENCY_BYTES, unpack_lut_source
from core.projects.materials import MaterialSourceError, unpack_material_source
from core.single_stage.material_files import MaterialNotInProject

_log = get_logger(__name__)


def material_resource_error(exc: Exception, operation: str) -> HTTPException:
    if isinstance(exc, MaterialSourceError):
        code = exc.code
    elif isinstance(exc, MaterialNotInProject):
        code = "material_not_in_project"
    elif isinstance(exc, FileNotFoundError) and operation == "save":
        code = "missing_material_file"
    elif isinstance(exc, OSError):
        code = "filesystem_error"
    else:
        code = "corrupt_archive"
    _log.warning("Project material resource failed", extra={
        "event": "project_material_error", "error_code": code, "operation": operation,
        "error_type": type(exc).__name__, "errno": getattr(exc, "errno", None),
        "winerror": getattr(exc, "winerror", None),
    })
    return HTTPException(422, {"stage": "project_material", "code": code})


@dataclass(frozen=True)
class ProjectResources:
    root: str
    lut_path: str | None
    materials_dir: str | None


async def _read_resource(upload: UploadFile) -> bytes:
    data = await upload.read(MAX_DEPENDENCY_BYTES + 1)
    if len(data) > MAX_DEPENDENCY_BYTES:
        raise HTTPException(413, "Project resource exceeds its size limit")
    return data


_T = TypeVar("_T")


async def _stage_in_thread(function: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    # A cancelled await does not stop the executor. Join the writer before
    # removing its session tree, including on Windows with open file handles.
    job = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        # A second cancellation must not cancel the join or its executor task.
        joined = asyncio.gather(job, return_exceptions=True)
        while not joined.done():
            try:
                await asyncio.shield(joined)
            except asyncio.CancelledError:
                continue
        raise


async def stage_project_resources(
    lut: UploadFile | None,
    materials: UploadFile | None,
    selected_materials: list[str],
) -> ProjectResources | None:
    if lut is None and materials is None:
        return None
    try:
        root = Path(tempfile.mkdtemp(prefix="project_resources_", dir=TEMP_DIR))
    except OSError as exc:
        if materials is not None:
            raise material_resource_error(exc, "create") from exc
        raise HTTPException(422, "Cannot create project resource directory") from exc
    try:
        lut_path = None
        materials_dir = None
        if lut is not None:
            try:
                lut_path = await _stage_in_thread(unpack_lut_source, await _read_resource(lut), root / "lut")
            except (ValueError, KeyError, OSError, zipfile.BadZipFile) as exc:
                raise HTTPException(422, f"Invalid project color resources: {exc}") from exc
        if materials is not None:
            try:
                materials_dir = await _stage_in_thread(
                    unpack_material_source, await _read_resource(materials), root / "materials", selected_materials,
                )
                await _stage_in_thread(load_multiple_materials, selected_materials, materials_dir=materials_dir)
            except (ValueError, OSError) as exc:
                raise material_resource_error(exc, "open") from exc
        return ProjectResources(str(root), lut_path, materials_dir)
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise


def discard_project_resources(resources: ProjectResources | None) -> None:
    if resources is not None:
        shutil.rmtree(resources.root, ignore_errors=True)
