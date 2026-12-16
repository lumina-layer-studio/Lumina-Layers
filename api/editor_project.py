"""Portable encoding of the existing authoritative editor checkpoint.

将现有权威编辑快照编码为可携带的项目素材，不携带会话路径或可执行对象。
"""

from __future__ import annotations

from copy import deepcopy
import gzip
import hashlib
from io import BytesIO
import json
import math
from pathlib import Path
from typing import Any, BinaryIO
import zlib

import numpy as np

from api.preview_cache_artifacts import hydrate_preview_cache_for_worker
from api.replacement_history import (
    REPLACEMENT_CACHE_METADATA_FIELDS, REPLACEMENT_SESSION_FIELDS,
)
from api.selection_state import pack_applied_region_mask, resolve_recipe_override_masks
from api.session_value_codec import decode_session_value
from api.editor_snapshot_archive import read_snapshot, write_snapshot
from core.edit_projection import EditProjectionGrid
from core.native_svg_adapter import svg_vector_requires_raster_compositing
from config import normalize_svg_pixels_per_mm
from core.material_lut_synthesis import infer_material_archive_base_channel_idx, material_output_names
from utils.lut_manager import LUTManager

EDITOR_PROJECT_MAX_BYTES = 512 * 1024 * 1024
_ARRAY_FIELDS = frozenset({
    "matched_rgb", "material_matrix", "mask_solid", "quantized_image",
    "height_identity_rgb", "original_matched_rgb", "original_material_matrix",
    "original_quantized_image",
})
_METADATA_FIELDS = REPLACEMENT_CACHE_METADATA_FIELDS
_GRID_BINDING_FIELDS = frozenset({"width", "height", "target_width_mm", "pixel_scale", "svg_pixels_per_mm"})


def _cache(session: dict[str, Any]) -> dict[str, Any]:
    cache = session.get("preview_cache")
    if not isinstance(cache, dict):
        raise ValueError("Preview data is unavailable; run preview before saving project edits")
    return hydrate_preview_cache_for_worker(cache, mmap=True)


def _source_sha256(session: dict[str, Any]) -> str:
    # image_path is the working upload: crops and rotations replace its content.
    # Only the digest travels with the checkpoint, never a filename/session path.
    source_path = session.get("image_path")
    if source_path:
        try:
            with open(source_path, "rb") as source:
                return hashlib.file_digest(source, "sha256").hexdigest()
        except OSError as exc:
            raise ValueError("Project edit source image is unavailable; run preview again") from exc
    raise ValueError("Project edit source image is unavailable; run preview again")


def _binding(session: dict[str, Any], cache: dict[str, Any]) -> dict[str, Any]:
    metadata = cache.get("lut_metadata")
    lut_path = session.get("lut_path")
    if session.get("material_source", "lut") == "lut" and lut_path and Path(lut_path).is_file():
        # A vector preview can omit metadata until its first custom recipe;
        # recipes can also append virtual channels. Source identity must come
        # from the owned LUT, not that mutable editor cache.
        _, _, metadata = LUTManager.load_lut_with_metadata(lut_path)
    metadata = metadata.to_dict() if hasattr(metadata, "to_dict") else metadata or {}
    selected_materials = session.get("selected_materials") or []
    if session.get("material_source") == "material_archive":
        # Recipe editing adds LUTMetadata to material caches. Bind both the
        # fresh preview and edited checkpoint to the original material channels.
        outputs = material_output_names(selected_materials, session.get("material_backing_material_dir_name"))
        slot_names = list(cache.get("slot_names") or outputs)[:len(outputs)]
        base_index = session.get("material_backing_material_index")
        if base_index is None:
            base_index = infer_material_archive_base_channel_idx(
                selected_materials, slot_names, cache.get("preview_colors") or {},
            )
        metadata = {
            "palette": {
                str(slot): {"material": str(material)}
                for slot, material in zip(slot_names, outputs, strict=True)
            },
            "base_channel_idx": int(base_index),
            "layer_order": "Top2Bottom",
        }
    binding = {
        "source_sha256": _source_sha256(session),
        "width": cache.get("target_w"),
        "height": cache.get("target_h"),
        "target_width_mm": cache.get("target_width_mm"),
        "pixel_scale": cache.get("pixel_scale"),
        "svg_pixels_per_mm": cache.get("svg_pixels_per_mm"),
        "modeling_mode": cache.get("modeling_mode", session.get("modeling_mode")),
        "material_source": session.get("material_source", "lut"),
        "selected_materials": selected_materials,
        "lut_source_kind": session.get("lut_source_kind", "legacy_single"),
        "palette": metadata.get("palette", {}),
        "base_channel_idx": metadata.get("base_channel_idx", 0),
        "layer_order": metadata.get("layer_order", "Top2Bottom"),
    }
    _binding_shape(binding)
    return binding


def _validate_codec(value: Any) -> None:
    """Allow the existing data codec, excluding its trusted-storage pickle escape."""
    if isinstance(value, list):
        for item in value:
            _validate_codec(item)
    elif isinstance(value, dict):
        kind = value.get("__lumina_session_type__")
        if kind == "pickle":
            raise ValueError("Project edit assets cannot contain executable objects")
        if kind == "ndarray" and np.dtype(value["dtype"]).kind not in "biuf":
            raise ValueError("Project edit assets require numeric arrays")
        for item in value.values():
            _validate_codec(item)


def _validate_checkpoint(checkpoint: dict[str, Any], shape: tuple[int, int]) -> None:
    fields = checkpoint["session_fields"]
    arrays = checkpoint["preview_cache_arrays"]
    if not isinstance(fields, dict) or not set(fields).issubset(REPLACEMENT_SESSION_FIELDS):
        raise ValueError("Project edit fields are invalid")
    if not isinstance(arrays, dict) or not set(arrays).issubset(_ARRAY_FIELDS | _METADATA_FIELDS):
        raise ValueError("Project edit arrays are invalid")
    for name, value in arrays.items():
        if name in _METADATA_FIELDS:
            continue
        if not isinstance(value, np.ndarray) or value.dtype.hasobject:
            raise ValueError(f"Project edit array is invalid: {name}")
        if value.shape[:2] != shape:
            raise ValueError(f"Project edit coordinates do not match: {name}")
        if name in {"material_matrix", "original_material_matrix"}:
            valid = value.ndim == 3 and value.dtype.kind in "iu"
        elif name == "mask_solid":
            valid = value.ndim == 2 and value.dtype == np.bool_
        else:
            valid = value.ndim == 3 and value.shape[2] == 3 and value.dtype == np.uint8
        if not valid:
            raise ValueError(f"Project edit array shape or dtype is invalid: {name}")
    if not {"matched_rgb", "material_matrix", "mask_solid"}.issubset(arrays):
        raise ValueError("Project edit asset is missing editable image/material data")
    selection = fields.get("editor_selection_mask")
    if selection is not None and (
        not isinstance(selection, np.ndarray) or selection.shape != shape or selection.dtype != np.bool_
    ):
        raise ValueError("Project selection mask does not match the image")
    resolved = resolve_recipe_override_masks(fields, fields.get("recipe_overrides"), shape)
    fields["recipe_override_count"] = len(fields.get("recipe_overrides") or [])
    fields["recipe_override_applied_masks"] = {
        region: pack_applied_region_mask(mask) for region, mask in resolved.items()
    }


def write_editor_project(session: dict[str, Any], stream: BinaryIO) -> None:
    """Stream a portable checkpoint while the caller holds the editor lock."""
    cache = _cache(session)
    # Export does not mutate the live session; only the outer field map changes
    # during validation. Retain array views instead of cloning the full matrix.
    checkpoint = {
        "session_fields": {key: session[key] for key in REPLACEMENT_SESSION_FIELDS if key in session},
        "preview_cache_arrays": {key: value for key, value in cache.items() if key in _ARRAY_FIELDS | _METADATA_FIELDS},
    }
    _validate_checkpoint(checkpoint, np.asarray(cache["mask_solid"]).shape)
    write_snapshot(stream, _binding(session, cache), checkpoint)


def build_editor_project(session: dict[str, Any]) -> bytes:
    """Return a binary checkpoint for in-process callers; HTTP uses streaming IO."""
    stream = BytesIO()
    write_editor_project(session, stream)
    return stream.getvalue()


def _binding_shape(binding: dict[str, Any]) -> tuple[int, int]:
    shape = (binding["height"], binding["width"])
    if any(type(value) is not int or value <= 0 for value in shape):
        raise ValueError("Project edit grid dimensions are invalid")
    for name in ("target_width_mm", "pixel_scale"):
        if name == "pixel_scale" and binding.get(name) is None:
            # Raster preview caches (and their v1 assets) predate this field.
            # Their physical grid is defined by width_mm / pixel width.
            binding[name] = binding["target_width_mm"] / binding["width"]
        value = binding[name]
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("Project edit grid scale is invalid")
    return shape


def _read_document(payload: bytes | BinaryIO) -> dict[str, Any]:
    try:
        stream = BytesIO(payload) if isinstance(payload, bytes) else payload
        stream.seek(0)
        signature = stream.read(4)
        stream.seek(0)
        if signature.startswith(b"PK"):
            document = read_snapshot(stream, load_arrays=False)
            _binding_shape(document["binding"])
            return document
        with gzip.GzipFile(fileobj=stream, mode="rb") as compressed:
            raw = compressed.read(EDITOR_PROJECT_MAX_BYTES + 1)
        if len(raw) > EDITOR_PROJECT_MAX_BYTES:
            raise ValueError("Project edit asset expands beyond the size limit")
        document = json.loads(raw)
        if document["format"] != "lumina-editor-checkpoint" or document["version"] != 1:
            raise ValueError("Unsupported project edit asset")
        _binding_shape(document["binding"])
        _validate_codec(document["checkpoint"])
        return document
    except (OSError, EOFError, zlib.error, UnicodeError, KeyError, TypeError, RecursionError) as exc:
        raise ValueError("Project edit asset is damaged or unsupported") from exc


def editor_project_preview_params(
    payload: bytes | BinaryIO, *, image_path: str, modeling_mode: str,
) -> dict[str, float]:
    """Keep the saved editing grid while document/print dimensions change.

    Projection belongs to generation. Resampling the editable checkpoint when
    reopening or refreshing a preview would permanently erase subpixel edits.
    Source/material/footprint validation still runs when the checkpoint restores.
    """
    binding = _read_document(payload)["binding"]
    # Recipes retain the requested mode; checkpoints bind to the actual renderer.
    # Resolve from the incoming source and settings, never from archive claims.
    effective_mode = (
        "high-fidelity"
        if svg_vector_requires_raster_compositing(image_path, modeling_mode)
        else modeling_mode
    )
    if (binding.get("source_sha256") != _source_sha256({"image_path": image_path})
            or binding.get("modeling_mode") != effective_mode):
        raise ValueError("Project edit source or mode does not match the current preview")
    params = {"target_width_mm": float(binding["target_width_mm"])}
    if image_path.lower().endswith(".svg") and effective_mode == "high-fidelity" and binding.get("svg_pixels_per_mm") is not None:
        # Alpha cropping changes pixel_scale; it cannot recover the rasterizer
        # density. Older assets use the recipe's density supplied by the caller.
        params["svg_pixels_per_mm"] = normalize_svg_pixels_per_mm(binding["svg_pixels_per_mm"])
    return params


def _project_checkpoint(
    checkpoint: dict[str, Any], cache: dict[str, Any], binding: dict[str, Any],
) -> dict[str, Any]:
    """Replay explicit edits onto fresh analysis using the generation grid mapping."""
    saved = checkpoint["preview_cache_arrays"]
    fields = checkpoint["session_fields"]
    source_solid, target_solid = saved["mask_solid"], np.asarray(cache["mask_solid"])
    grid = EditProjectionGrid(source_solid.shape, target_solid.shape)
    arrays = deepcopy(cache)

    def replay(name: str, edited: np.ndarray) -> np.ndarray:
        pristine = saved.get(f"original_{name}")
        fresh = cache.get(name)
        if not isinstance(pristine, np.ndarray) or not isinstance(fresh, np.ndarray):
            raise ValueError(f"Project edit resize requires the original {name} analysis")
        if not isinstance(edited, np.ndarray) or edited.ndim != 3 or edited.shape[:2] != grid.source_shape:
            raise ValueError(f"Project edit coordinates do not match: {name}")
        if name == "material_matrix":
            if edited.dtype.kind not in "iu":
                raise ValueError("Project edit material data must use integer channels")
            result, _ = grid.replay_materials(
                edited, pristine, fresh, source_solid=source_solid, target_solid=target_solid,
                base_channel_idx=int(binding["base_channel_idx"]), layer_order=binding["layer_order"],
                target_layers=max(edited.shape[2], pristine.shape[2], fresh.shape[2], saved["material_matrix"].shape[2]),
            )
            return result
        elif edited.dtype != np.uint8 or edited.shape[2] != 3:
            raise ValueError(f"Project edit RGB data is invalid: {name}")
        result, _ = grid.replay(
            edited, pristine, fresh, source_solid=source_solid, target_solid=target_solid,
        )
        return result

    for name in ("matched_rgb", "material_matrix", "quantized_image"):
        if name in saved:
            arrays[name] = replay(name, saved[name])
    # Keep fresh originals and height identity: resizing must not turn the old
    # raster into the new source analysis or alter the relief's height regions.
    for name in _METADATA_FIELDS:
        if name in saved and not name.startswith("original_"):
            arrays[name] = deepcopy(saved[name])
    arrays["color_layers"] = arrays["material_matrix"].shape[2]
    for name in ("matched_rgb", "material_matrix"):
        key = f"global_replacement_base_{name}"
        if fields.get(key) is not None:
            fields[key] = replay(name, fields[key])
    masks = resolve_recipe_override_masks(fields, fields.get("recipe_overrides"), grid.source_shape)
    if fields.get("editor_selection_mask") is not None:
        fields["editor_selection_mask"] = grid.project_mask(
            fields["editor_selection_mask"], target_solid=target_solid,
        )
    fields["recipe_override_applied_masks"] = {
        region: pack_applied_region_mask(grid.project_mask(mask, target_solid=target_solid))
        for region, mask in masks.items()
    }
    # An override too small for the new grid must fail before publication,
    # rather than leave a session that can no longer be saved or generated.
    resolve_recipe_override_masks(fields, fields.get("recipe_overrides"), grid.target_shape)
    # Derived segmentation includes pixel bounds; the restore boundary rebuilds
    # it from the restored image instead of publishing old-size region indices.
    fields["gradient_groups"] = None
    fields["gradient_region_id_map"] = None
    return {"session_fields": fields, "preview_cache_arrays": arrays}


def _legacy_backing_binding(saved: dict, fresh: dict, cache: dict) -> bool:
    """Accept only the old main-only palette or a verifiable virtual collision."""
    if fresh["material_source"] != "material_archive":
        return False
    selected = fresh["selected_materials"]
    count = len(selected)
    palette = list(fresh["palette"].items())
    if (not count or len(palette) != count + 1 or fresh["base_channel_idx"] != count
            or type(saved.get("base_channel_idx")) is not int
            or not isinstance(saved.get("palette"), dict)):
        return False
    # Migration never doubles as resize. Check the complete image and grid.
    if (saved.keys() != fresh.keys() or isinstance(saved["svg_pixels_per_mm"], bool)
            or {**saved, "palette": fresh["palette"], "base_channel_idx": count} != fresh):
        return False
    entries = list(saved["palette"].items())
    if entries[:count] != palette[:count]:
        return False
    if len(entries) == count:
        return saved["base_channel_idx"] == infer_material_archive_base_channel_idx(
            selected, list(fresh["palette"])[:count], cache.get("preview_colors") or {},
        )
    # Affected fixed-layer builds paired the first virtual label with
    # the real backing directory. Its declaration and pixels are checked below.
    return (len(entries) == count + 1 and saved["base_channel_idx"] == count
            and entries[-1][1] == palette[-1][1] and entries[-1][0] != palette[-1][0])


def _repad_dynamic_materials(arrays: dict, count: int, collision: bool) -> None:
    from core.recipe_order import pad_recipe_to_layer_count

    solid = arrays["mask_solid"]
    # Dynamic checkpoints record the optical depth for each target. Never
    # infer it from a trailing run of the former base (also a real colour).
    for prefix in ("", "original_"):
        info = arrays.get(prefix + "material_dynamic_layer_info")
        if not info:
            continue
        if not isinstance(info, dict) or collision:
            raise ValueError("Invalid legacy dynamic material metadata")
        target = arrays[prefix + "quantized_image"]
        layers = arrays[prefix + "material_matrix"]
        for color in info.get("colors", []):
            for option in [color, *color.get("layer_cap_options", [])]:
                actual = option["actual_recipe_top_to_bottom"]
                if (not isinstance(actual, list) or not 0 < len(actual) <= layers.shape[2]
                        or any(type(ch) is not int or not 0 <= ch < count for ch in actual)):
                    raise ValueError("Invalid legacy dynamic material recipe")
                option["print_recipe_top_to_bottom"] = pad_recipe_to_layer_count(actual, layers.shape[2], count)
            mask = solid & np.all(target == color["target_srgb"], axis=-1)
            layers[mask, len(color["actual_recipe_top_to_bottom"]):] = count


def _restore_material_palette(checkpoint: dict, binding: dict, legacy: dict | None) -> None:
    from core.recipe_order import convert_recipe_between_orders, pad_recipe_to_layer_count
    from core.recipe_virtual_materials import build_virtual_material_registry, extend_virtual_palette

    arrays = checkpoint["preview_cache_arrays"]
    fields = checkpoint["session_fields"]
    overrides = fields.get("recipe_overrides") or []
    count = len(binding["selected_materials"])
    slots = len(binding["palette"])
    registry, mappings = build_virtual_material_registry(overrides, slots, recipe_channels=count)
    extend_virtual_palette(arrays, slots, registry)
    if legacy is None:
        return

    collision = len(legacy["palette"]) == slots
    if collision and (not registry or next(reversed(legacy["palette"])) != registry[0]["name"]):
        raise ValueError("Project virtual material does not match the saved backing slot")
    solid = arrays["mask_solid"]
    matrix = arrays["material_matrix"]
    masks = resolve_recipe_override_masks(fields, overrides, solid.shape)
    _repad_dynamic_materials(arrays, count, collision)
    original = arrays.get("original_material_matrix")
    if original is not None:
        for layers in (matrix, fields.get("global_replacement_base_material_matrix")):
            if layers is None:
                continue
            if not isinstance(layers, np.ndarray) or layers.ndim != 3 or layers.shape[:2] != solid.shape:
                raise ValueError("Invalid legacy material matrix")
            if layers.shape[2] > original.shape[2]:
                layers[solid, original.shape[2]:] = count
    # Rebuild only explicit recipe footprints and substrate-side padding.
    # Main channels (including channel zero) remain valid colour layers.
    verified_collision = False
    for item in overrides:
        recipe = item["recipe"]
        mapping = mappings[item["region_id"]]
        if (not isinstance(recipe, list) or not 0 < len(recipe) <= matrix.shape[2]
                or item["layer_order"] not in ("Top2Bottom", "Bottom2Top")
                or any(type(ch) is not int or (not 0 <= ch < count and ch not in mapping) for ch in recipe)):
            raise ValueError("Invalid legacy material recipe")
        ordered = convert_recipe_between_orders(recipe, item["layer_order"], "Top2Bottom")
        mask = masks[item["region_id"]] & solid
        if collision and count in ordered:
            if not np.any(mask) or not np.all(matrix[mask, :len(ordered)] == ordered):
                raise ValueError("Project virtual material does not match the saved pixels")
            verified_collision = True
        physical = [mapping.get(channel, channel) for channel in ordered]
        padded = pad_recipe_to_layer_count(physical, matrix.shape[2], count)
        matrix[mask] = padded
        if "print_recipe_top_to_bottom" in item:
            item["print_recipe_top_to_bottom"] = padded
    if collision and not verified_collision:
        raise ValueError("Project backing mismatch has no matching virtual recipe")


def decode_editor_project(
    payload: bytes | BinaryIO, session: dict[str, Any], *, allow_resize: bool = False,
) -> dict[str, Any]:
    """Validate a portable checkpoint and bind it to a fresh source preview.

    校验可携带快照并绑定新会话的原始预览；保留新会话资源身份，不信任旧路径。

    Args:
        payload: Embedded compressed checkpoint. 内嵌压缩快照。
        session: Newly generated source preview. 新生成的原始预览会话。
        allow_resize: Explicitly project edits when only the working grid changed.

    Returns:
        Validated checkpoint using the fresh session's cache resources.
        复用新会话缓存资源的已校验快照。
    """
    try:
        document = _read_document(payload)
        cache = _cache(session)
        saved_binding, fresh_binding = document["binding"], _binding(session, cache)
        saved_binding.setdefault("svg_pixels_per_mm", fresh_binding["svg_pixels_per_mm"])
        if type(saved_binding.get("base_channel_idx")) is not int:
            raise ValueError("Invalid project base channel")
        if (fresh_binding["material_source"] == "lut" and not saved_binding.get("palette")
                and not cache.get("lut_metadata")):
            # Early v1 vector checkpoints had no palette before the first
            # recipe edit. Retain their original, weaker palette binding.
            fresh_binding["palette"] = {}
        migrate = saved_binding != fresh_binding and _legacy_backing_binding(saved_binding, fresh_binding, cache)
        resized = saved_binding != fresh_binding and not migrate
        compatible = isinstance(saved_binding, dict) and saved_binding.keys() == fresh_binding.keys() and all(
            saved_binding[key] == value for key, value in fresh_binding.items() if key not in _GRID_BINDING_FIELDS
        )
        if resized and not (allow_resize and compatible):
            raise ValueError("Project edit source or coordinates do not match the current preview")
        checkpoint = (read_snapshot(payload)["checkpoint"] if document["version"] == 2
                      else decode_session_value(document["checkpoint"]))
        shape = np.asarray(cache["mask_solid"]).shape
        if _binding_shape(fresh_binding) != shape:
            raise ValueError("Project edit coordinates do not match the current preview")
        _validate_checkpoint(checkpoint, _binding_shape(saved_binding))
        if resized:
            checkpoint = _project_checkpoint(checkpoint, cache, saved_binding)
        elif not np.array_equal(checkpoint["preview_cache_arrays"]["mask_solid"], cache["mask_solid"]):
            raise ValueError("Project edit image footprint does not match the current preview")
        if not resized:
            arrays = checkpoint["preview_cache_arrays"]
            arrays.update({key: deepcopy(value) for key, value in cache.items() if key not in arrays})
        if fresh_binding["material_source"] == "material_archive":
            _restore_material_palette(checkpoint, fresh_binding, saved_binding if migrate else None)
    except (OSError, EOFError, zlib.error, UnicodeError, json.JSONDecodeError, KeyError, TypeError,
            AttributeError, OverflowError, RecursionError) as exc:
        raise ValueError("Project edit asset is damaged or unsupported") from exc
    return {
        "label": "project", "kind": "content",
        "session_fields": checkpoint["session_fields"],
        "preview_cache_arrays": checkpoint["preview_cache_arrays"],
    }
