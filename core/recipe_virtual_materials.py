"""Shared virtual-material identity for preflight and raster/vector generation.

预检、光栅与矢量生成共用的虚拟材料身份和通道映射。
"""

from collections.abc import Mapping, Sequence
from typing import Any


def physical_palette_length(source: Mapping[str, Any], recipe_channels: int) -> int:
    """Recipe indices exclude backing-only slots. Matrix indices include them."""
    from core.material_lut_synthesis import material_output_names

    selected = source.get("selected_materials")
    if selected and source.get("material_source") == "material_archive":
        return len(material_output_names(selected, source.get("material_backing_material_dir_name")))
    return recipe_channels


def build_virtual_material_registry(
    recipe_overrides: Sequence[Mapping[str, Any]], native_palette_length: int, *, recipe_channels: int | None = None,
) -> tuple[list[dict[str, str]], dict[str, dict[int, int]]]:
    """Resolve declared virtual materials and stable local-to-global channels.

    按名称和颜色去重虚拟材料，并生成与原生调色板衔接的稳定通道映射。
    """
    if recipe_channels is None:
        recipe_channels = native_palette_length
    registry: list[dict[str, str]] = []
    lookup: dict[tuple[str, str], int] = {}
    region_maps: dict[str, dict[int, int]] = {}
    for item in recipe_overrides:
        if not isinstance(item, Mapping):
            continue
        region_id = str(item.get("region_id", "")).strip()
        local_map: dict[int, int] = {}
        for local_index, material in enumerate(item.get("virtual_materials") or []):
            if not isinstance(material, Mapping):
                continue
            name = str(material.get("name") or "").strip()
            colour = str(material.get("hex") or "").strip()
            if not name or not colour:
                continue
            key = (name.lower(), colour.lower())
            global_index = lookup.get(key)
            if global_index is None:
                global_index = native_palette_length + len(registry)
                registry.append({"name": name, "hex": colour})
                lookup[key] = global_index
            local_map[recipe_channels + local_index] = global_index
        if region_id:
            region_maps[region_id] = local_map
    return registry, region_maps


def extend_virtual_palette(
    cache: dict, physical_count: int, registry: list[dict[str, str]],
) -> None:
    """Publish identical physical slots for live edits, restored previews and generation."""
    if not registry:
        return
    # Copy both views. Standard LUTs can share process-wide ColorSystem data
    # and may only have color_conf until the first override.
    conf = dict(cache.get("color_conf") or {})
    slots = list(conf.get("slots") or [])
    preview = dict(conf.get("preview") or {})
    names = list(cache.get("slot_names") or slots)
    colors = dict(cache.get("preview_colors") or preview)
    for index, material in enumerate(registry, physical_count):
        value = material["hex"].removeprefix("#")
        if len(value) != 6:
            raise ValueError("Invalid virtual material colour")
        rgba = [int(value[i:i + 2], 16) for i in (0, 2, 4)] + [255]
        colors[index] = preview[index] = rgba
        for target in (names, slots):
            while len(target) <= index:
                target.append(f"Slot_{len(target)}")
            target[index] = material["name"]
    conf.update(slots=slots, preview=preview)
    cache["color_conf"] = conf
    cache["slot_names"] = names
    cache["preview_colors"] = colors
