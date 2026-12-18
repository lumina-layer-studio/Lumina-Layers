"""Unified Workshop v3 creative-form structural assembly for raster & SVG pipelines.

Both ``core/pipeline/s09_export_3mf.py`` (raster/standard pipeline) and
``core/pipeline/vector_branch.py`` (native SVG pipeline) invoke
``assemble_workshop_form_scene(...)`` before final layout and 3MF export so
preview GLB and exported 3MF strictly share the exact same validated pure-data
generation plan, coordinate alignment, and full-palette filament slot identity.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, MutableSequence, Sequence

import numpy as np
import trimesh
from shapely.geometry import Point, box as shapely_box

MAX_ASSEMBLY_PARTS = 128
MAX_EXTENT_MM = 1000.0
MIN_POSITIVE_MM = 0.05


class WorkshopFormPlanError(ValueError):
    """Raised when a Workshop v3 generation plan fails structural validation."""


@dataclass(frozen=True, slots=True)
class WorkshopFormAssemblySummary:
    form_id: str
    provider_id: str
    provider_version: str
    source_revision: int
    positive_face: str
    part_count: int
    hole_count: int
    outer_bounds_mm: tuple[float, float, float]
    material_slots_used: tuple[str, ...]
    holes: tuple[dict[str, Any], ...]


def _require_finite(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WorkshopFormPlanError(f"{label} must be a finite number")
    f = float(value)
    if not math.isfinite(f):
        raise WorkshopFormPlanError(f"{label} must be finite")
    return f


def _require_vec3(value: Any, label: str) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise WorkshopFormPlanError(f"{label} must be a 3-element coordinate tuple")
    return (
        _require_finite(value[0], f"{label}[0]"),
        _require_finite(value[1], f"{label}[1]"),
        _require_finite(value[2], f"{label}[2]"),
    )


def validate_workshop_form_plan(
    plan: Mapping[str, Any],
    *,
    valid_slot_names: Sequence[str],
    bed_bounds_mm: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Validate a pure-data Workshop v3 generation plan before geometry assembly."""

    if not isinstance(plan, Mapping):
        raise WorkshopFormPlanError("Generation plan must be an object")
    if plan.get("planVersion") != 1:
        raise WorkshopFormPlanError(f"Unsupported planVersion: {plan.get('planVersion')}")
    if plan.get("coordinateUnit") != "mm":
        raise WorkshopFormPlanError("Generation plan coordinateUnit must be 'mm'")

    form_id = plan.get("formId")
    provider_id = plan.get("providerId")
    provider_version = plan.get("providerVersion")
    if not isinstance(form_id, str) or not form_id.strip():
        raise WorkshopFormPlanError("formId is required")
    if not isinstance(provider_id, str) or not provider_id.strip():
        raise WorkshopFormPlanError("providerId is required")
    if not isinstance(provider_version, str) or not provider_version.strip():
        raise WorkshopFormPlanError("providerVersion is required")

    source_revision = plan.get("sourceRevision", 1)
    if isinstance(source_revision, bool) or not isinstance(source_revision, int) or source_revision < 0:
        raise WorkshopFormPlanError("sourceRevision must be a non-negative integer")

    positive_face = plan.get("positiveFace", "front")
    if positive_face not in {"front", "back"}:
        raise WorkshopFormPlanError(f"positiveFace must be 'front' or 'back', got {positive_face!r}")

    content_layers = plan.get("contentLayers", [])
    if not isinstance(content_layers, (list, tuple)) or len(content_layers) > MAX_ASSEMBLY_PARTS:
        raise WorkshopFormPlanError("contentLayers must be a bounded list")

    raw_parts = plan.get("parts")
    if not isinstance(raw_parts, (list, tuple)) or len(raw_parts) == 0:
        raise WorkshopFormPlanError("Generation plan requires at least one part")
    if len(raw_parts) > MAX_ASSEMBLY_PARTS:
        raise WorkshopFormPlanError(f"Part count exceeds budget ({MAX_ASSEMBLY_PARTS})")

    if not valid_slot_names:
        raise WorkshopFormPlanError("No valid material slots available for assembly")

    validated_parts: list[dict[str, Any]] = []
    seen_part_ids: set[str] = set()
    min_x = float("inf")
    min_y = float("inf")
    max_x = float("-inf")
    max_y = float("-inf")

    for idx, part in enumerate(raw_parts):
        if not isinstance(part, Mapping):
            raise WorkshopFormPlanError(f"parts[{idx}] must be an object")
        part_id = part.get("partId")
        if not isinstance(part_id, str) or not part_id.strip() or part_id in seen_part_ids:
            raise WorkshopFormPlanError(f"parts[{idx}].partId must be a unique non-empty string")
        seen_part_ids.add(part_id)

        kind = part.get("kind")
        if kind not in {"box", "frame_border", "backplate", "cylindrical_hole"}:
            raise WorkshopFormPlanError(f"Unsupported part kind: {kind}")

        slot_idx = part.get("materialSlotIndex")
        if (
            isinstance(slot_idx, bool)
            or not isinstance(slot_idx, int)
            or slot_idx < 0
            or slot_idx >= len(valid_slot_names)
        ):
            raise WorkshopFormPlanError(
                f"parts[{idx}].materialSlotIndex ({slot_idx}) out of range [0, {len(valid_slot_names) - 1}]"
            )

        origin = _require_vec3(part.get("originMm"), f"parts[{idx}].originMm")
        size = _require_vec3(part.get("sizeMm"), f"parts[{idx}].sizeMm")
        for axis_i, extent in enumerate(size):
            if extent < MIN_POSITIVE_MM or extent > MAX_EXTENT_MM:
                raise WorkshopFormPlanError(
                    f"parts[{idx}].sizeMm[{axis_i}] ({extent}) out of range [{MIN_POSITIVE_MM}, {MAX_EXTENT_MM}]"
                )

        if kind != "cylindrical_hole":
            min_x = min(min_x, origin[0])
            min_y = min(min_y, origin[1])
            max_x = max(max_x, origin[0] + size[0])
            max_y = max(max_y, origin[1] + size[1])
            if bed_bounds_mm is not None:
                if size[0] > bed_bounds_mm[0] + 1e-6 or size[1] > bed_bounds_mm[1] + 1e-6:
                    raise WorkshopFormPlanError(
                        f"parts[{idx}] footprint ({size[0]}x{size[1]}mm) exceeds printer bed ({bed_bounds_mm[0]}x{bed_bounds_mm[1]}mm)"
                    )

        entry: dict[str, Any] = {
            "partId": part_id,
            "kind": kind,
            "materialSlotIndex": slot_idx,
            "originMm": origin,
            "sizeMm": size,
        }
        if kind == "cylindrical_hole":
            dia = _require_finite(part.get("holeDiameterMm", size[0]), f"parts[{idx}].holeDiameterMm")
            if dia < MIN_POSITIVE_MM or dia > MAX_EXTENT_MM:
                raise WorkshopFormPlanError(f"Invalid holeDiameterMm: {dia}")
            center = part.get("holeCenterMm")
            if center is not None:
                if not isinstance(center, (list, tuple)) or len(center) != 2:
                    raise WorkshopFormPlanError(f"parts[{idx}].holeCenterMm must have 2 elements")
                cx = _require_finite(center[0], f"parts[{idx}].holeCenterMm[0]")
                cy = _require_finite(center[1], f"parts[{idx}].holeCenterMm[1]")
            else:
                cx, cy = origin[0], origin[1]
            entry["holeDiameterMm"] = dia
            entry["holeCenterMm"] = (cx, cy)

        validated_parts.append(entry)

    if bed_bounds_mm is not None and math.isfinite(min_x):
        total_w = max_x - min_x
        total_h = max_y - min_y
        if total_w > bed_bounds_mm[0] + 1e-6 or total_h > bed_bounds_mm[1] + 1e-6:
            raise WorkshopFormPlanError(
                f"Assembled form footprint ({total_w:.2f}x{total_h:.2f}mm) exceeds printer bed ({bed_bounds_mm[0]}x{bed_bounds_mm[1]}mm)"
            )

    return {
        "planVersion": 1,
        "formId": form_id,
        "providerId": provider_id,
        "providerVersion": provider_version,
        "sourceRevision": source_revision,
        "positiveFace": positive_face,
        "contentLayers": list(content_layers),
        "parts": validated_parts,
    }


def _extrude_box_with_holes(
    origin: tuple[float, float, float],
    size: tuple[float, float, float],
    holes: Sequence[dict[str, Any]],
) -> trimesh.Trimesh:
    ox, oy, oz = origin
    sx, sy, sz = size
    footprint = shapely_box(ox, oy, ox + sx, oy + sy)
    for hole in holes:
        h_oz = hole["originMm"][2]
        h_sz = hole["sizeMm"][2]
        # Only cut holes whose Z span overlaps this solid part
        if h_oz + h_sz <= oz + 1e-6 or h_oz >= oz + sz - 1e-6:
            continue
        cx, cy = hole["holeCenterMm"]
        radius = hole["holeDiameterMm"] / 2.0
        circle = Point(cx, cy).buffer(radius, resolution=24)
        if footprint.intersects(circle):
            footprint = footprint.difference(circle)

    if footprint.is_empty:
        raise WorkshopFormPlanError("Hole cut removed entire part geometry")

    if footprint.geom_type == "Polygon":
        mesh = trimesh.creation.extrude_polygon(footprint, height=sz)
    else:
        meshes = [
            trimesh.creation.extrude_polygon(poly, height=sz)
            for poly in getattr(footprint, "geoms", [])
            if not poly.is_empty
        ]
        if not meshes:
            raise WorkshopFormPlanError("No valid polygons remained after hole cut")
        mesh = trimesh.util.concatenate(meshes)

    if oz != 0.0:
        mesh.apply_translation([0.0, 0.0, oz])
    return mesh


def _resolve_slot_rgba(
    slot_name: str,
    preview_colors: Mapping[str, Any] | None,
) -> list[int]:
    if isinstance(preview_colors, Mapping) and slot_name in preview_colors:
        raw = preview_colors[slot_name]
        if isinstance(raw, (list, tuple, np.ndarray)) and len(raw) >= 3:
            r, g, b = int(raw[0]), int(raw[1]), int(raw[2])
            a = int(raw[3]) if len(raw) >= 4 else 255
            return [r, g, b, a]
    return [210, 210, 210, 255]


def _apply_uniform_face_color(mesh: trimesh.Trimesh, rgba: list[int]) -> None:
    if len(mesh.faces) == 0:
        return
    colors = np.tile(np.asarray(rgba, dtype=np.uint8), (len(mesh.faces), 1))
    mesh.visual = trimesh.visual.ColorVisuals(mesh=mesh, face_colors=colors)


def assemble_workshop_form_scene(
    scene: trimesh.Scene,
    ctx: dict[str, Any],
    *,
    valid_slot_names: Sequence[str],
    export_slot_names: MutableSequence[str] | None = None,
    preview_colors: Mapping[str, Any] | None = None,
    bed_bounds_mm: tuple[float, float] | None = None,
) -> WorkshopFormAssemblySummary | None:
    """Validate and assemble a Workshop v3 creative-form plan onto ``scene`` in-place.

    - Resolves ``materialSlotIndex`` against the full palette ``valid_slot_names``.
    - Aligns the form's artwork origin ``(0, 0, 0)`` to the existing artwork bounds
      ``(min_x, min_y, min_z)`` so raster (PIXEL) and native SVG (VECTOR) produce
      identical outer dimensions and hole positions.
    - Merges each assembled part directly into ``scene.geometry[slot_name]`` and
      appends ``slot_name`` to ``export_slot_names`` (when provided) so the real
      ``bambu_3mf_writer`` exports all form parts in their exact filament slots.
    - Idempotent per scene.
    """

    raw_plan = ctx.get("workshop_form_plan")
    if raw_plan is None:
        return None
    if ctx.get("_workshop_form_assembled"):
        return ctx.get("workshop_form_assembly_summary")

    validated = validate_workshop_form_plan(
        raw_plan,
        valid_slot_names=valid_slot_names,
        bed_bounds_mm=bed_bounds_mm,
    )

    # Align plan's (0, 0, 0) artwork origin with the existing scene's artwork min bounds
    # (unifies raster/PIXEL [0..w, 0..h] and native SVG/VECTOR coordinate frames).
    offset_xyz = np.zeros(3, dtype=np.float64)
    if len(scene.geometry) > 0:
        existing_bounds = np.asarray(scene.bounds, dtype=np.float64)
        if existing_bounds.shape == (2, 3) and np.all(np.isfinite(existing_bounds)):
            offset_xyz = existing_bounds[0].copy()

    holes = [p for p in validated["parts"] if p["kind"] == "cylindrical_hole"]
    solids = [p for p in validated["parts"] if p["kind"] != "cylindrical_hole"]

    meshes_by_slot: dict[str, list[trimesh.Trimesh]] = {}
    for part in solids:
        slot_name = str(valid_slot_names[part["materialSlotIndex"]])
        mesh = _extrude_box_with_holes(part["originMm"], part["sizeMm"], holes)
        if not np.allclose(offset_xyz, 0.0):
            mesh.apply_translation(offset_xyz)
        meshes_by_slot.setdefault(slot_name, []).append(mesh)

    for slot_name, part_meshes in meshes_by_slot.items():
        combined = (
            part_meshes[0]
            if len(part_meshes) == 1
            else trimesh.util.concatenate(part_meshes)
        )
        rgba = _resolve_slot_rgba(slot_name, preview_colors)
        _apply_uniform_face_color(combined, rgba)

        if slot_name in scene.geometry:
            existing = scene.geometry[slot_name]
            merged = trimesh.util.concatenate([existing, combined])
            scene.geometry[slot_name] = merged
        else:
            scene.add_geometry(combined, node_name=slot_name, geom_name=slot_name)
        if export_slot_names is not None and slot_name not in export_slot_names:
            export_slot_names.append(slot_name)

    extents = scene.extents if len(scene.geometry) > 0 else np.zeros(3)
    summary = WorkshopFormAssemblySummary(
        form_id=validated["formId"],
        provider_id=validated["providerId"],
        provider_version=validated["providerVersion"],
        source_revision=validated["sourceRevision"],
        positive_face=validated["positiveFace"],
        part_count=len(solids),
        hole_count=len(holes),
        outer_bounds_mm=(
            round(float(extents[0]), 4),
            round(float(extents[1]), 4),
            round(float(extents[2]), 4),
        ),
        material_slots_used=tuple(sorted(meshes_by_slot.keys())),
        holes=tuple(
            {
                "partId": h["partId"],
                "diameterMm": h["holeDiameterMm"],
                "centerMm": [
                    round(float(h["holeCenterMm"][0] + offset_xyz[0]), 4),
                    round(float(h["holeCenterMm"][1] + offset_xyz[1]), 4),
                ],
            }
            for h in holes
        ),
    )
    ctx["_workshop_form_assembled"] = True
    ctx["workshop_form_assembly_summary"] = summary
    return summary


def export_workshop_form_preview_glb(
    scene: trimesh.Scene,
    output_path: str,
    *,
    preview_colors: Mapping[str, Any] | None = None,
) -> str:
    """Export an assembled Workshop v3 form scene to GLB with slot preview colors."""

    preview_scene = trimesh.Scene()
    for geom_name, geom in scene.geometry.items():
        if not isinstance(geom, trimesh.Trimesh) or len(geom.faces) == 0:
            continue
        cloned = geom.copy()
        rgba = _resolve_slot_rgba(str(geom_name), preview_colors)
        _apply_uniform_face_color(cloned, rgba)
        preview_scene.add_geometry(cloned, node_name=str(geom_name), geom_name=str(geom_name))
    if len(preview_scene.geometry) == 0:
        raise WorkshopFormPlanError("Assembled Workshop v3 scene has no geometry to export as GLB")
    preview_scene.export(output_path, file_type="glb")
    return output_path
