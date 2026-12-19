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
    *,
    exclude_xy: Any | None = None,
) -> trimesh.Trimesh:
    ox, oy, oz = origin
    sx, sy, sz = size
    footprint = shapely_box(ox, oy, ox + sx, oy + sy)
    if exclude_xy is not None and not exclude_xy.is_empty and footprint.intersects(exclude_xy):
        footprint = footprint.difference(exclude_xy)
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


def _normalize_rgba(raw: Any) -> list[int] | None:
    if isinstance(raw, (list, tuple, np.ndarray)) and len(raw) >= 3:
        r, g, b = int(raw[0]), int(raw[1]), int(raw[2])
        a = int(raw[3]) if len(raw) >= 4 else 255
        return [
            max(0, min(255, r)),
            max(0, min(255, g)),
            max(0, min(255, b)),
            max(0, min(255, a)),
        ]
    return None


def _resolve_slot_rgba(
    slot_name: str,
    preview_colors: Mapping[Any, Any] | None,
    *,
    slot_index: int | None = None,
    valid_slot_names: Sequence[str] | None = None,
    strict: bool = False,
) -> list[int]:
    if isinstance(preview_colors, Mapping) and len(preview_colors) > 0:
        if slot_name in preview_colors:
            parsed = _normalize_rgba(preview_colors[slot_name])
            if parsed is not None:
                return parsed
        resolved_idx = slot_index
        if resolved_idx is None and valid_slot_names is not None:
            try:
                resolved_idx = list(valid_slot_names).index(slot_name)
            except ValueError:
                resolved_idx = None
        if resolved_idx is not None:
            for key in (resolved_idx, str(resolved_idx)):
                if key in preview_colors:
                    parsed = _normalize_rgba(preview_colors[key])
                    if parsed is not None:
                        return parsed
        if strict:
            raise WorkshopFormPlanError(
                f"Missing preview color for material slot '{slot_name}' (index={resolved_idx})"
            )
    return [210, 210, 210, 255]


def _apply_uniform_face_color(mesh: trimesh.Trimesh, rgba: list[int]) -> None:
    if len(mesh.faces) == 0:
        return
    colors = np.tile(np.asarray(rgba, dtype=np.uint8), (len(mesh.faces), 1))
    mesh.visual = trimesh.visual.ColorVisuals(mesh=mesh, face_colors=colors)


def _merge_same_slot_parts(part_meshes: list[trimesh.Trimesh]) -> trimesh.Trimesh:
    if len(part_meshes) == 1:
        return part_meshes[0]
    try:
        unioned = trimesh.boolean.union(part_meshes, engine="manifold")
        if isinstance(unioned, trimesh.Trimesh) and len(unioned.faces) > 0:
            return unioned
    except Exception:
        pass
    return trimesh.util.concatenate(part_meshes)


def assemble_workshop_form_scene(
    scene: trimesh.Scene,
    ctx: dict[str, Any],
    *,
    valid_slot_names: Sequence[str],
    export_slot_names: MutableSequence[str] | None = None,
    preview_colors: Mapping[Any, Any] | None = None,
    bed_bounds_mm: tuple[float, float] | None = None,
) -> WorkshopFormAssemblySummary | None:
    """Validate and assemble a Workshop v3 creative-form plan onto ``scene`` in-place.

    - Resolves ``materialSlotIndex`` against the full palette ``valid_slot_names``.
    - Aligns the form's artwork origin ``(0, 0, 0)`` to the existing artwork bounds
      ``(min_x, min_y, min_z)`` so raster (PIXEL) and native SVG (VECTOR) produce
      identical outer dimensions and hole positions.
    - Stacks backplates strictly behind the artwork according to ``positiveFace``
      (``front`` = face-up: backplate at Z=0..backplate_h, artwork at Z=backplate_h..;
      ``back`` = face-down: artwork at Z=0..art_z, backplate at Z=art_z..art_z+backplate_h)
      and excludes the artwork XY aperture from surrounding frame borders so cross-material
      volumes never intersect.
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
    offset_xy = np.zeros(2, dtype=np.float64)
    art_min_z = 0.0
    art_z = 0.0
    art_local_xy_box = None
    has_artwork = len(scene.geometry) > 0
    if has_artwork:
        existing_bounds = np.asarray(scene.bounds, dtype=np.float64)
        if existing_bounds.shape == (2, 3) and np.all(np.isfinite(existing_bounds)):
            offset_xy = existing_bounds[0, :2].copy()
            art_min_z = float(existing_bounds[0, 2])
            art_z = max(0.0, float(existing_bounds[1, 2] - existing_bounds[0, 2]))
            art_w_actual = max(0.0, float(existing_bounds[1, 0] - existing_bounds[0, 0]))
            art_h_actual = max(0.0, float(existing_bounds[1, 1] - existing_bounds[0, 1]))
            if art_w_actual > 1e-6 and art_h_actual > 1e-6:
                art_local_xy_box = shapely_box(0.0, 0.0, art_w_actual, art_h_actual)

    holes = [dict(p) for p in validated["parts"] if p["kind"] == "cylindrical_hole"]
    solids = [p for p in validated["parts"] if p["kind"] != "cylindrical_hole"]
    backplates = [p for p in solids if p["kind"] == "backplate"]
    borders = [p for p in solids if p["kind"] == "frame_border"]
    positive_face = validated["positiveFace"]
    backplate_h = max((float(p["sizeMm"][2]) for p in backplates), default=0.0)
    planned_border_h = max((float(p["sizeMm"][2]) for p in borders), default=0.0)

    # Determine non-overlapping Z placement for artwork, backplates, and borders.
    if backplates and has_artwork and art_z > 1e-6:
        if positive_face == "front":
            # Face-up: visible artwork faces +Z. Backplate at [0, backplate_h],
            # artwork shifted to [backplate_h, backplate_h + art_z],
            # borders at [backplate_h, backplate_h + max(planned_border_h, art_z)].
            art_z_shift = backplate_h - art_min_z
            border_z0 = backplate_h
            border_h = max(planned_border_h, art_z)
            backplate_z0 = 0.0
            total_z = backplate_h + border_h
        else:
            # Face-down: visible artwork sits on build plate Z=0.
            # Artwork at [0, art_z], borders flush at [0, art_z],
            # backplate behind both at [art_z, art_z + backplate_h].
            art_z_shift = -art_min_z
            border_z0 = 0.0
            border_h = art_z
            backplate_z0 = art_z
            total_z = art_z + backplate_h

        if abs(art_z_shift) > 1e-9:
            for geom in scene.geometry.values():
                if isinstance(geom, trimesh.Trimesh) and len(geom.vertices) > 0:
                    geom.apply_translation([0.0, 0.0, art_z_shift])

        # Ensure through-holes span the full assembled Z depth.
        for hole in holes:
            hole["originMm"] = (hole["originMm"][0], hole["originMm"][1], 0.0)
            hole["sizeMm"] = (hole["sizeMm"][0], hole["sizeMm"][1], total_z)
    else:
        backplate_z0 = None
        border_z0 = None
        border_h = None

    meshes_by_slot: dict[str, tuple[int, list[trimesh.Trimesh]]] = {}
    for part in solids:
        slot_idx = int(part["materialSlotIndex"])
        slot_name = str(valid_slot_names[slot_idx])
        ox, oy, oz = part["originMm"]
        sx, sy, sz = part["sizeMm"]
        exclude_xy = None

        if backplate_z0 is not None:
            if part["kind"] == "backplate":
                oz = backplate_z0
            elif part["kind"] == "frame_border":
                oz = border_z0
                sz = border_h
                exclude_xy = art_local_xy_box
            else:
                oz = oz + (backplate_h if positive_face == "front" else 0.0)
        else:
            oz = oz + art_min_z
            if part["kind"] == "frame_border":
                exclude_xy = art_local_xy_box

        mesh = _extrude_box_with_holes(
            (ox, oy, oz),
            (sx, sy, sz),
            holes,
            exclude_xy=exclude_xy,
        )
        if not np.allclose(offset_xy, 0.0):
            mesh.apply_translation([offset_xy[0], offset_xy[1], 0.0])
        if slot_name not in meshes_by_slot:
            meshes_by_slot[slot_name] = (slot_idx, [])
        meshes_by_slot[slot_name][1].append(mesh)

    strict_color = isinstance(preview_colors, Mapping) and len(preview_colors) > 0
    for slot_name, (slot_idx, part_meshes) in meshes_by_slot.items():
        combined = _merge_same_slot_parts(part_meshes)
        rgba = _resolve_slot_rgba(
            slot_name,
            preview_colors,
            slot_index=slot_idx,
            valid_slot_names=valid_slot_names,
            strict=strict_color,
        )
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
        positive_face=positive_face,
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
                    round(float(h["holeCenterMm"][0] + offset_xy[0]), 4),
                    round(float(h["holeCenterMm"][1] + offset_xy[1]), 4),
                ],
            }
            for h in holes
        ),
    )
    ctx["_workshop_form_assembled"] = True
    ctx["workshop_form_assembly_summary"] = summary
    return summary


def _extract_uniform_rgba(geom: trimesh.Trimesh) -> list[int] | None:
    visual = getattr(geom, "visual", None)
    if visual is None or not getattr(visual, "defined", False):
        return None
    if isinstance(visual, trimesh.visual.ColorVisuals):
        if visual.kind == "face" and visual.face_colors is not None and len(visual.face_colors) > 0:
            arr = np.asarray(visual.face_colors, dtype=np.uint8)
            if arr.ndim == 2 and arr.shape[1] >= 3 and np.all(arr == arr[0]):
                return [int(arr[0, 0]), int(arr[0, 1]), int(arr[0, 2]), int(arr[0, 3]) if arr.shape[1] >= 4 else 255]
        if visual.kind == "vertex" and visual.vertex_colors is not None and len(visual.vertex_colors) > 0:
            arr = np.asarray(visual.vertex_colors, dtype=np.uint8)
            if arr.ndim == 2 and arr.shape[1] >= 3 and np.all(arr == arr[0]):
                return [int(arr[0, 0]), int(arr[0, 1]), int(arr[0, 2]), int(arr[0, 3]) if arr.shape[1] >= 4 else 255]
    return None


def _has_defined_visual(geom: trimesh.Trimesh) -> bool:
    visual = getattr(geom, "visual", None)
    if visual is None:
        return False
    if isinstance(visual, trimesh.visual.TextureVisuals):
        return visual.material is not None
    return bool(getattr(visual, "defined", False))


def _apply_pbr_color(geom: trimesh.Trimesh, rgba: list[int]) -> None:
    factor = [c / 255.0 for c in rgba]
    geom.visual = trimesh.visual.TextureVisuals(
        material=trimesh.visual.material.PBRMaterial(
            baseColorFactor=factor,
            metallicFactor=0.0,
            roughnessFactor=0.65,
        )
    )


def export_workshop_form_preview_glb(
    scene: trimesh.Scene,
    output_path: str,
    *,
    preview_colors: Mapping[Any, Any] | None = None,
    valid_slot_names: Sequence[str] | None = None,
) -> str:
    """Export an assembled Workshop v3 form scene to GLB while preserving existing materials."""

    preview_scene = trimesh.Scene()
    for geom_name, geom in scene.geometry.items():
        if not isinstance(geom, trimesh.Trimesh) or len(geom.faces) == 0:
            continue
        cloned = geom.copy()
        if _has_defined_visual(cloned):
            uniform_rgba = _extract_uniform_rgba(cloned)
            if uniform_rgba is not None:
                _apply_pbr_color(cloned, uniform_rgba)
        else:
            rgba = _resolve_slot_rgba(
                str(geom_name),
                preview_colors,
                valid_slot_names=valid_slot_names,
                strict=False,
            )
            _apply_pbr_color(cloned, rgba)
        preview_scene.add_geometry(cloned, node_name=str(geom_name), geom_name=str(geom_name))
    if len(preview_scene.geometry) == 0:
        raise WorkshopFormPlanError("Assembled Workshop v3 scene has no geometry to export as GLB")
    preview_scene.export(output_path, file_type="glb")
    return output_path
