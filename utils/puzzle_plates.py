"""Print-bed packing and native plate membership for separated puzzle pieces."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from copy import deepcopy
import json
import math
import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from core.wipe_tower_placement import WipeTowerPlacementResult
    from utils.merged_bambu_3mf_writer import _SourceAssembly

from core.errors import WipeTowerLayoutError


PUZZLE_CLEARANCE_MM = 6.0
_MAX_NATIVE_PLATES = 36


def _puzzle_packings(
    pieces: Sequence[_SourceAssembly], transforms: Sequence[Sequence[float]], bed_width: float,
) -> Iterator[tuple[Sequence[Sequence[float]], bool]]:
    """Try the assembly rows, compact shelves, then individual native plates."""
    yield transforms, False
    sizes = [(piece.max_x - piece.min_x, piece.max_y - piece.min_y) for piece in pieces]
    shelf = [list(transform) for transform in transforms]
    x = y = row_height = 0.0
    for index in sorted(range(len(pieces)), key=lambda i: sizes[i][1], reverse=True):
        width, depth = sizes[index]
        if x and x + width > bed_width:
            y += row_height + PUZZLE_CLEARANCE_MM
            x = row_height = 0.0
        piece = pieces[index]
        shelf[index][9:11] = [x - piece.min_x, y - piece.min_y]
        x += width + PUZZLE_CLEARANCE_MM
        row_height = max(row_height, depth)
    if shelf != transforms:
        yield shelf, False
    if 1 < len(pieces) <= _MAX_NATIVE_PLATES:
        # All plates share one validated envelope and native tower profile.
        max_width = max(width for width, _ in sizes)
        max_depth = max(depth for _, depth in sizes)
        separate = [list(transform) for transform in transforms]
        for transform, piece, (width, depth) in zip(separate, pieces, sizes):
            transform[9] = (max_width - width) / 2 - piece.min_x
            transform[10] = (max_depth - depth) / 2 - piece.min_y
        yield separate, True


def checked_puzzle_layout(
    pieces: Sequence[_SourceAssembly], transforms: Sequence[Sequence[float]], layout: Mapping[str, Any],
    printer: str, slicer: str,
    solve: Callable[[Sequence[Sequence[float]]], tuple[WipeTowerPlacementResult | None, tuple[float, float]]],
) -> tuple[list[list[float]], WipeTowerPlacementResult, list[tuple[float, float]]]:
    area = layout["printable_area"]
    if len(area) < 3:
        raise WipeTowerLayoutError(f"{printer} 缺少可打印床面。请选择有效机型。 / Select a printer with a printable bed.")
    xs, ys = zip(*area)
    width, depth = max(xs) - min(xs), max(ys) - min(ys)
    for candidate, split in _puzzle_packings(pieces, transforms, width):
        if split and slicer not in {"OrcaSlicer", "BambuStudio"}:
            break
        extent_x = max(p.max_x + t[9] for p, t in zip(pieces, candidate)) - min(
            p.min_x + t[9] for p, t in zip(pieces, candidate))
        extent_y = max(p.max_y + t[10] for p, t in zip(pieces, candidate)) - min(
            p.min_y + t[10] for p, t in zip(pieces, candidate))
        if extent_x > width + 1e-6 or extent_y > depth + 1e-6:
            continue
        # The native solver validates both outer footprints against the actual
        # printable polygon, extruder-specific areas and bed exclusions.
        placement, _ = solve(candidate)
        if placement is None or placement.requires_manual_adjustment:
            continue
        dx, dy = placement.model_translation
        origins = []
        if split:
            cols = math.ceil(math.sqrt(len(candidate)))
            # Bambu and Orca PartPlateList use a 1/5 bed gap and negative Y rows.
            origins = [(i % cols * width * 1.2, -(i // cols) * depth * 1.2) for i in range(len(candidate))]
        positioned = [list(t) for t in candidate]
        for i, transform in enumerate(positioned):
            ox, oy = origins[i] if origins else (0., 0.)
            transform[9] += dx + ox
            transform[10] += dy + oy
        return positioned, placement, origins
    max_width = max(piece.max_x - piece.min_x for piece in pieces)
    max_depth = max(piece.max_y - piece.min_y for piece in pieces)
    raise WipeTowerLayoutError(
        f"拼块所需包围尺寸 {max_width:.1f} × {max_depth:.1f} mm，机型 {printer} 热床 {width:.1f} × {depth:.1f} mm，"
        "无法留足打印及擦料塔间距。请缩小尺寸、增加分格或使用大幅面分块。 / "
        f"Pieces require up to {max_width:.1f} × {max_depth:.1f} mm on the {width:.1f} × {depth:.1f} mm {printer} bed. "
        "Reduce the size, add grid divisions or use large-format tiling to leave clearance for printing and the tower."
    )


def separate_plate_metadata(result: dict, plate_resources: list[dict], resources: dict) -> None:
    """Expand the FatCat single-plate records using the actual per-plate previews."""
    count = len(plate_resources)
    for part in list(result["parts"]):
        if part.get("role") == "model_settings":
            root = ET.fromstring(part["content"])
            first = root.find("plate")
            instances = first.findall("model_instance")
            for instance in instances:
                first.remove(instance)
            for i, instance in enumerate(instances):
                plate = deepcopy(first)
                plate.append(instance)
                for entry in plate.findall("metadata"):
                    key = entry.get("key", "")
                    if key == "plater_id":
                        entry.set("value", str(i + 1))
                    elif key.endswith("_file"):
                        entry.set("value", entry.get("value", "").replace("_1.", f"_{i + 1}."))
                root.insert(list(root).index(first), plate)
            root.remove(first)
            part["content"] = ET.tostring(root, encoding="unicode", xml_declaration=True)
        elif part["path"].endswith("filament_sequence.json"):
            seq = json.loads(part["content"])
            part["content"] = json.dumps({f"plate_{i+1}": seq["plate_1"] for i in range(count)})
        elif "_1." in part["path"] and (role := part.get("resource_role")) in resources:
            resources[role] = plate_resources[0][role]
            for i in range(1, count):
                key = f"{role}_{i+1}"
                resources[key] = plate_resources[i][role]
                result["parts"].append({**part, "path": part["path"].replace("_1.", f"_{i+1}."), "resource_role": key})
