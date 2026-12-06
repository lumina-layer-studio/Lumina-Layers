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

from core.errors import PuzzleLayoutError, WipeTowerLayoutError


PUZZLE_CLEARANCE_MM = 6.0
MAX_NATIVE_PLATES = 36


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
    if 1 < len(pieces) <= MAX_NATIVE_PLATES:
        # All plates share one validated envelope and native tower profile.
        max_width = max(width for width, _ in sizes)
        max_depth = max(depth for _, depth in sizes)
        separate = [list(transform) for transform in transforms]
        for transform, piece, (width, depth) in zip(separate, pieces, sizes):
            transform[9] = (max_width - width) / 2 - piece.min_x
            transform[10] = (max_depth - depth) / 2 - piece.min_y
        yield separate, True


def puzzle_plate_limit_error(piece_count: int) -> PuzzleLayoutError:
    return PuzzleLayoutError(
        f"{piece_count} 块拼图无法安全放入单盘，按每块一盘需要 {piece_count} 盘，上限为 {MAX_NATIVE_PLATES} 盘。"
        "请减少行列分格、分工程导出或使用大幅面分块。 / "
        f"The {piece_count} pieces do not fit on one plate. One plate per piece needs {piece_count} plates "
        f"and the limit is {MAX_NATIVE_PLATES}. Reduce the row or column count, split the project or use large-format tiling.",
        "plate_limit_exceeded", piece_count=piece_count, required_plates=piece_count, max_plates=MAX_NATIVE_PLATES,
    )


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
    fixed_tower = None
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
        if placement is None:
            continue
        if placement.requires_manual_adjustment:
            if placement.reason == "no_safe_layout_with_fixed_tower":
                fixed_tower = placement.tower_outer_bounds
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
    if max_width > width or max_depth > depth:
        raise PuzzleLayoutError(
            f"拼块所需尺寸最大为 {max_width:.1f} × {max_depth:.1f} mm，超出 {printer} 的 "
            f"{width:.1f} × {depth:.1f} mm 可打印床面。请缩小尺寸、增加分格或使用大幅面分块。 / "
            f"Piece dimensions reach {max_width:.1f} × {max_depth:.1f} mm and exceed the "
            f"{width:.1f} × {depth:.1f} mm {printer} bed. Reduce the size, add grid divisions or use large-format tiling.",
            "piece_exceeds_bed", piece_size_mm=[max_width, max_depth], bed_size_mm=[width, depth],
        )
    if fixed_tower is not None:
        bounds = f"X {fixed_tower.left:.1f}–{fixed_tower.right:.1f}, Y {fixed_tower.bottom:.1f}–{fixed_tower.top:.1f} mm"
        raise PuzzleLayoutError(
            f"固定擦料塔外沿（{bounds}）与 {printer} 可打印区域或拼块间距冲突。请开启自动摆塔，或将塔移至床面内的空位。 / "
            f"The fixed tower envelope ({bounds}) has no safe clearance on the {width:.1f} × {depth:.1f} mm bed. "
            "Enable automatic tower placement or move the tower to a clear position inside the printable bed.",
            "fixed_tower_clearance", tower_bounds_mm=[fixed_tower.left, fixed_tower.bottom, fixed_tower.right, fixed_tower.top],
            bed_size_mm=[width, depth],
        )
    if len(pieces) > MAX_NATIVE_PLATES and slicer in {"OrcaSlicer", "BambuStudio"}:
        raise puzzle_plate_limit_error(len(pieces))
    raise PuzzleLayoutError(
        f"拼块所需包围尺寸 {max_width:.1f} × {max_depth:.1f} mm，机型 {printer} 热床 {width:.1f} × {depth:.1f} mm，"
        "无法留足打印及擦料塔间距。请缩小尺寸、增加分格或使用大幅面分块。 / "
        f"Pieces require up to {max_width:.1f} × {max_depth:.1f} mm on the {width:.1f} × {depth:.1f} mm {printer} bed. "
        "Reduce the size, add grid divisions or use large-format tiling to leave clearance for printing and the tower.",
        "placement_clearance",
        piece_size_mm=[max_width, max_depth], bed_size_mm=[width, depth],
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
