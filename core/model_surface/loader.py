from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from core.model_surface.cleanup import clean_model_surface_mesh_with_map
from core.model_surface.types import (
    MODEL_SURFACE_FATAL_ERRORS,
    MODEL_SURFACE_SELECTION_TOO_COMPLEX,
    LoadedSurfaceMesh,
    MeshSummary,
    ModelSurfaceError,
)
from core.model_surface.validation import MODEL_SURFACE_EMPTY_GEOMETRY

if TYPE_CHECKING:
    import trimesh

SUPPORTED_MODEL_EXTENSIONS = {".stl", ".obj"}
_MAX_MODEL_SURFACE_VERTICES = 2_000_000
_MAX_MODEL_SURFACE_FACES = 2_000_000


def load_model_surface_mesh(path: str | Path) -> LoadedSurfaceMesh:
    """Load an STL/OBJ model and return geometry with a quality summary.

    载入 STL/OBJ 模型，并返回几何体和质量摘要。

    Args:
        path: STL or OBJ file path.
            STL 或 OBJ 文件路径。

    Returns:
        Loaded mesh and a millimeter-based quality summary.
        已加载网格以及基于毫米单位的质量摘要。

    Raises:
        ModelSurfaceError: If the file is missing, unsupported, empty, or cannot
            be converted into a triangle mesh.
            当文件缺失、格式不支持、为空或无法转换为三角网格时抛出。
    """

    import trimesh

    model_path = Path(path)
    suffix = model_path.suffix.lower()
    if suffix not in SUPPORTED_MODEL_EXTENSIONS:
        raise ModelSurfaceError("Only STL and OBJ model files are supported.")
    if not model_path.exists():
        raise ModelSurfaceError(f"Model file does not exist: {model_path}")

    try:
        if suffix == ".obj":
            mesh = _load_obj_preserving_face_order(model_path)
        else:
            loaded: Any = trimesh.load_mesh(model_path, process=False, force="mesh")
            mesh = _coerce_trimesh(loaded)
    except MODEL_SURFACE_FATAL_ERRORS:
        raise
    except ModelSurfaceError:
        raise
    except Exception as exc:  # pragma: no cover - delegated parser failures vary
        raise ModelSurfaceError(f"Could not load model file: {exc}") from exc

    if mesh.vertices.size == 0 or mesh.faces.size == 0:
        raise ModelSurfaceError(MODEL_SURFACE_EMPTY_GEOMETRY)
    if (
        len(mesh.vertices) > _MAX_MODEL_SURFACE_VERTICES
        or len(mesh.faces) > _MAX_MODEL_SURFACE_FACES
    ):
        raise ModelSurfaceError(MODEL_SURFACE_SELECTION_TOO_COMPLEX)

    mesh, cleanup_report, face_map = clean_model_surface_mesh_with_map(mesh)
    if mesh.vertices.size == 0 or mesh.faces.size == 0:
        raise ModelSurfaceError(MODEL_SURFACE_EMPTY_GEOMETRY)
    if (
        len(mesh.vertices) > _MAX_MODEL_SURFACE_VERTICES
        or len(mesh.faces) > _MAX_MODEL_SURFACE_FACES
    ):
        raise ModelSurfaceError(MODEL_SURFACE_SELECTION_TOO_COMPLEX)

    bounds = np.asarray(mesh.bounds, dtype=float)
    extents = np.asarray(mesh.extents, dtype=float)
    if bounds.shape != (2, 3) or extents.shape != (3,) or not np.all(np.isfinite(bounds)):
        raise ModelSurfaceError("Model bounds are invalid.")

    summary = MeshSummary(
        vertex_count=int(len(mesh.vertices)),
        face_count=int(len(mesh.faces)),
        bounds_min_mm=_as_float_tuple(bounds[0]),
        bounds_max_mm=_as_float_tuple(bounds[1]),
        extents_mm=_as_float_tuple(extents),
        is_watertight=bool(mesh.is_watertight),
        is_winding_consistent=bool(mesh.is_winding_consistent),
        body_count=_count_mesh_bodies(mesh),
        unit_warning=_infer_unit_warning(extents),
        cleanup=cleanup_report.to_public_dict() if cleanup_report.modified else None,
    )
    cleaned_to_original = np.flatnonzero(face_map >= 0).astype(np.int64, copy=False)
    return LoadedSurfaceMesh(
        path=model_path,
        mesh=mesh,
        summary=summary,
        original_to_cleaned_face_map=face_map,
        cleaned_to_original_face_map=cleaned_to_original,
    )


def _load_obj_preserving_face_order(model_path: Path) -> trimesh.Trimesh:
    """Parse Wavefront OBJ preserving exact file triangle declaration order.

    Trimesh's built-in ``load_obj`` groups chunks by ``usemtl`` and consumes
    chunks via ``pop()`` from the tail, reversing multi-material objects relative
    to Three.js ``OBJLoader``. Reading ``v`` and ``f`` lines directly with fan
    triangulation keeps global triangle indices 1:1 identical to the frontend.
    """

    import trimesh

    raw_bytes = model_path.read_bytes()
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw_bytes.decode("latin-1")
    text = text.lstrip("\ufeff")

    if "\\\n" in text or "\\\r\n" in text:
        text = text.replace("\\\r\n", " ").replace("\\\n", " ")

    vertices: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "#" in line:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
        if len(line) < 2 or line[1] not in (" ", "\t"):
            continue
        tag = line[0]
        if tag == "v":
            parts = line.split()
            if len(parts) < 4:
                continue
            vertices.append((float(parts[1]), float(parts[2]), float(parts[3])))
            if len(vertices) > _MAX_MODEL_SURFACE_VERTICES:
                raise ModelSurfaceError(MODEL_SURFACE_SELECTION_TOO_COMPLEX)
        elif tag == "f":
            parts = line.split()[1:]
            if len(parts) < 3:
                continue
            v_count = len(vertices)
            poly_indices: list[int] = []
            for token in parts:
                slash_pos = token.find("/")
                idx_str = token if slash_pos < 0 else token[:slash_pos]
                raw_idx = int(idx_str)
                if raw_idx > 0:
                    resolved = raw_idx - 1
                elif raw_idx < 0:
                    resolved = v_count + raw_idx
                else:
                    raise ModelSurfaceError("Invalid OBJ face vertex index 0.")
                if resolved < 0 or resolved >= v_count:
                    raise ModelSurfaceError("OBJ face vertex index is out of range.")
                poly_indices.append(resolved)
            v0 = poly_indices[0]
            for i in range(1, len(poly_indices) - 1):
                faces.append((v0, poly_indices[i], poly_indices[i + 1]))
            if len(faces) > _MAX_MODEL_SURFACE_FACES:
                raise ModelSurfaceError(MODEL_SURFACE_SELECTION_TOO_COMPLEX)

    if not vertices or not faces:
        raise ModelSurfaceError(MODEL_SURFACE_EMPTY_GEOMETRY)

    return trimesh.Trimesh(
        vertices=np.asarray(vertices, dtype=np.float64),
        faces=np.asarray(faces, dtype=np.int64),
        process=False,
    )


def _coerce_trimesh(loaded: Any) -> trimesh.Trimesh:
    import trimesh

    if isinstance(loaded, trimesh.Trimesh):
        return loaded
    if isinstance(loaded, trimesh.Scene):
        meshes = [
            geometry
            for geometry in loaded.geometry.values()
            if isinstance(geometry, trimesh.Trimesh) and len(geometry.faces) > 0
        ]
        if meshes:
            return trimesh.util.concatenate(meshes)
    raise ModelSurfaceError(MODEL_SURFACE_EMPTY_GEOMETRY)


def _count_mesh_bodies(mesh: trimesh.Trimesh) -> int:
    try:
        parts = mesh.split(only_watertight=False)
    except MODEL_SURFACE_FATAL_ERRORS:
        raise
    except Exception:
        return 1
    return max(1, len(parts))


def _infer_unit_warning(extents: np.ndarray) -> str | None:
    positive = extents[extents > 0.0]
    if positive.size == 0:
        return None
    longest = float(np.max(positive))
    shortest = float(np.min(positive))
    if longest <= 12.0 and shortest > 0.01:
        return "model_dimensions_look_like_inches"
    if longest >= 1200.0:
        return "model_dimensions_look_too_large_for_mm"
    return None


def _as_float_tuple(values: np.ndarray) -> tuple[float, float, float]:
    return tuple(float(value) for value in values[:3])
