"""
S06 — Voxel matrix building (5 modes).
S06 — 体素矩阵构建（5 种模式）。

从 converter.py 搬入的体素构建函数：
- _normalize_color_height_map: hex 键归一化
- _build_voxel_matrix: 标准体素矩阵（双面/单面）
- _build_voxel_matrix_6layer: 6 层体素矩阵（5-Color Extended）
- _build_voxel_matrix_faceup: 面朝上体素矩阵（5-Color Extended）
- _build_relief_voxel_matrix: 2.5D 浮雕体素矩阵
- _build_cloisonne_voxel_matrix: 掐丝珐琅体素矩阵
"""

from api.structured_logging import get_logger
import time
import numpy as np
from core.errors import CloisonneChamberError

from config import PrinterConfig, get_source_kind
from core.color_similarity import parse_hex_color
from core.print_layers import backing_layers, magnet_layer_counts, relief_layer_counts, resolve_export_plan

_log = get_logger(__name__)


def _update_bambu_base_layer_ctx_from_voxels(
    ctx: dict,
    *,
    color_mode: str,
    structure_mode: str,
    num_layers: int,
    thickness_mm: float,
    face_orientation_override: str | None = None,
) -> None:
    """Populate Bambu base-layer modifier values from voxel-stage inputs.
    根据体素阶段输入填充 Bambu 底板粗层高相关上下文值。

    Args:
        ctx (dict): Pipeline context updated in place.
            （就地更新的流水线上下文字典）
        color_mode (str): Effective color mode for the current build.
            （当前构建使用的颜色模式）
        structure_mode (str): Effective structure mode after stage-level normalization.
            （阶段归一化后的结构模式）
        num_layers (int): Optical color-layer count before backing is added.
            （添加底板前的彩色光学层层数）
        thickness_mm (float): Requested or quantized backing thickness in millimetres.
            （请求值或量化后的底板厚度，单位毫米）
    """
    plan = resolve_export_plan({
        **ctx, "structure_mode": structure_mode, "color_mode": color_mode,
        "color_layers": num_layers, "spacer_thick": thickness_mm,
        "bambu_face_orientation": face_orientation_override,
    })
    ctx.update(plan.mesh_metadata())


def _normalize_color_height_map(color_height_map: dict[str, float]) -> dict[str, float]:
    """Normalize hex keys to '#rrggbb' format.
    将 hex 键归一化为 '#rrggbb' 格式。

    Args:
        color_height_map (dict[str, float]): Mapping of hex color keys to height values.
            Keys may or may not have '#' prefix. (颜色到高度的映射，键可能带或不带 '#' 前缀)

    Returns:
        dict[str, float]: New dict with all keys normalized to '#rrggbb' format.
            (所有键归一化为 '#rrggbb' 格式的新字典)
    """
    normalized = {}
    for key, value in color_height_map.items():
        if not key.startswith("#"):
            normalized[f"#{key}"] = value
        else:
            normalized[key] = value
    return normalized


def _mask_solid_bounds_mm(mask_solid: np.ndarray, pixel_scale: float) -> tuple[float, float, float, float] | None:
    """Return solid silhouette bounds in model-space millimeters."""
    if pixel_scale <= 0:
        return None

    solid_rows = np.any(mask_solid, axis=1)
    solid_cols = np.any(mask_solid, axis=0)
    if not np.any(solid_rows) or not np.any(solid_cols):
        return None

    row_indices = np.where(solid_rows)[0]
    col_indices = np.where(solid_cols)[0]
    min_row = int(row_indices[0])
    max_row = int(row_indices[-1])
    min_col = int(col_indices[0])
    max_col = int(col_indices[-1])
    target_h = mask_solid.shape[0]

    min_x_mm = min_col * pixel_scale
    max_x_mm = (max_col + 1) * pixel_scale
    min_y_mm = (target_h - (max_row + 1)) * pixel_scale
    max_y_mm = (target_h - min_row) * pixel_scale
    return (min_x_mm, min_y_mm, max_x_mm, max_y_mm)


def _convert_centered_fridge_coords_to_raw_mm(
    mask_solid: np.ndarray,
    pixel_scale: float,
    center_x_mm: float,
    center_y_mm: float,
) -> tuple[float, float]:
    """Convert centered preview-space magnet coordinates to raw model-space mm."""
    bounds = _mask_solid_bounds_mm(mask_solid, pixel_scale)
    if bounds is None:
        target_h, target_w = mask_solid.shape
        center_raw_x = (target_w / 2.0) * pixel_scale
        center_raw_y = (target_h / 2.0) * pixel_scale
    else:
        min_x_mm, min_y_mm, max_x_mm, max_y_mm = bounds
        center_raw_x = (min_x_mm + max_x_mm) / 2.0
        center_raw_y = (min_y_mm + max_y_mm) / 2.0

    return (center_raw_x + float(center_x_mm), center_raw_y + float(center_y_mm))


def _build_fridge_magnet_footprint_mask(mask_solid: np.ndarray, pixel_scale: float, magnet: dict) -> np.ndarray:
    """Build a 2D raster mask for a fridge-magnet cavity footprint."""
    target_h, target_w = mask_solid.shape
    if pixel_scale <= 0:
        return np.zeros_like(mask_solid, dtype=bool)

    center_raw_x, center_raw_y = _convert_centered_fridge_coords_to_raw_mm(
        mask_solid,
        pixel_scale,
        float(magnet.get("center_x_mm", 0.0) or 0.0),
        float(magnet.get("center_y_mm", 0.0) or 0.0),
    )

    xs_mm = (np.arange(target_w, dtype=np.float64) + 0.5) * pixel_scale
    ys_mm = (target_h - np.arange(target_h, dtype=np.float64) - 0.5) * pixel_scale
    dx = xs_mm[np.newaxis, :] - center_raw_x
    dy = ys_mm[:, np.newaxis] - center_raw_y

    shape = str(magnet.get("shape", "") or "").lower()
    if shape == "round":
        diameter_mm = float(magnet.get("diameter_mm") or 0.0)
        if diameter_mm <= 0:
            return np.zeros_like(mask_solid, dtype=bool)
        radius_mm = diameter_mm / 2.0
        footprint_mask = dx**2 + dy**2 <= radius_mm**2 + 1e-12
    elif shape == "rect":
        width_mm = float(magnet.get("width_mm") or 0.0)
        height_mm = float(magnet.get("height_mm") or 0.0)
        if width_mm <= 0 or height_mm <= 0:
            return np.zeros_like(mask_solid, dtype=bool)
        half_width_mm = width_mm / 2.0
        half_height_mm = height_mm / 2.0
        footprint_mask = (
            (np.abs(dx) <= half_width_mm + 1e-9)
            & (np.abs(dy) <= half_height_mm + 1e-9)
        )
    else:
        return np.zeros_like(mask_solid, dtype=bool)

    return footprint_mask & mask_solid


def _resolve_fridge_cavity_z_range(
    backing_z_range: tuple[int, int],
    shell_layers: int,
    cavity_layers: int,
) -> tuple[int, int] | None:
    """Resolve the blind cavity Z range inside the backing block."""
    backing_z_start, backing_z_end = backing_z_range
    if cavity_layers <= 0 or shell_layers <= 0:
        return None

    backing_layer_count = backing_z_end - backing_z_start + 1
    if backing_layer_count <= 0 or shell_layers + cavity_layers > backing_layer_count:
        return None

    if backing_z_start == 0:
        cavity_z_start = backing_z_start + shell_layers
        cavity_z_end = cavity_z_start + cavity_layers - 1
    else:
        cavity_z_end = backing_z_end - shell_layers
        cavity_z_start = cavity_z_end - cavity_layers + 1

    if cavity_z_start < backing_z_start or cavity_z_end > backing_z_end:
        return None
    return (cavity_z_start, cavity_z_end)


def _build_uniform_backing_z_maps(
    mask_solid: np.ndarray,
    backing_z_start: int,
    backing_z_end: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Build per-pixel backing Z bounds for uniform-thickness backing."""
    backing_z_min_map = np.full(mask_solid.shape, -1, dtype=int)
    backing_z_max_map = np.full(mask_solid.shape, -1, dtype=int)
    if backing_z_end < backing_z_start:
        return backing_z_min_map, backing_z_max_map

    backing_z_min_map[mask_solid] = backing_z_start
    backing_z_max_map[mask_solid] = backing_z_end
    return backing_z_min_map, backing_z_max_map


def _carve_fridge_magnet_cavities(
    full_matrix: np.ndarray,
    mask_solid: np.ndarray,
    pixel_scale: float,
    backing_metadata: dict,
    fridge_magnets: list[dict] | None,
    *,
    layer_height_mm: float = PrinterConfig.LAYER_HEIGHT,
) -> np.ndarray:
    """Cut backing at physical layer boundaries, including inside a compact slab."""
    if not fridge_magnets:
        return full_matrix

    backing_z_min_map = backing_metadata.get("backing_z_min_map")
    backing_z_max_map = backing_metadata.get("backing_z_max_map")
    if backing_z_min_map is None or backing_z_max_map is None:
        backing_z_min_map, backing_z_max_map = _build_uniform_backing_z_maps(
            mask_solid,
            int(backing_metadata["backing_z_range"][0]),
            int(backing_metadata["backing_z_range"][1]),
        )

    cuts: list[tuple[int, int, dict]] = []
    for magnet in fridge_magnets:
        thickness_mm = float(magnet.get("thickness_mm") or 0.0)
        shell_layers, cavity_layers = magnet_layer_counts(thickness_mm, layer_height_mm)
        cavity_z_range = _resolve_fridge_cavity_z_range(
            backing_metadata["backing_z_range"],
            shell_layers,
            cavity_layers,
        )
        if cavity_z_range is not None:
            start, end = cavity_z_range
            cuts.append((start, end + 1, magnet))

    edges = backing_metadata.get("voxel_z_edges")
    if edges is None:
        edges = np.arange(len(full_matrix) + 1)
    elif cuts:
        # Variable-height relief is still dense here. Uniform backing needs
        # a new boundary at each cavity floor or roof inside its slab.
        cut_edges = [z for start, stop, _ in cuts for z in (start, stop)]
        split_edges = np.union1d(edges, cut_edges)
        if len(split_edges) != len(edges):
            source_planes = np.searchsorted(edges, split_edges[:-1], side="right") - 1
            full_matrix = full_matrix[source_planes]
            edges = split_edges
            backing_metadata["voxel_z_edges"] = edges

    for start, stop, magnet in cuts:
        footprint_mask = _build_fridge_magnet_footprint_mask(mask_solid, pixel_scale, magnet)
        footprint_mask &= backing_z_min_map >= 0
        if not np.any(footprint_mask):
            continue
        first, past_last = np.searchsorted(edges, (start, stop))
        for plane in range(first, past_last):
            z = edges[plane]
            in_backing = (backing_z_min_map <= z) & (z <= backing_z_max_map)
            full_matrix[plane, footprint_mask & in_backing] = -1

    return full_matrix


def _coalesce_carved_planes(volume: np.ndarray, backing_metadata: dict) -> np.ndarray:
    """Store one complete label plane per consecutive run after all cuts."""
    starts = [0]
    for index in range(1, len(volume)):
        if not np.array_equal(volume[index], volume[index - 1]):
            starts.append(index)
    if len(starts) == len(volume):
        return volume

    edges = backing_metadata.get("voxel_z_edges")
    boundaries = np.asarray([*starts, len(volume)], dtype=np.int64)
    backing_metadata["voxel_z_edges"] = boundaries if edges is None else edges[boundaries]
    return volume[starts]


def _compact_label_dtype(material_matrix: np.ndarray, backing_color_id: int) -> np.dtype:
    """Preserve signed material labels, widening only for a larger backing ID."""
    dtype = material_matrix.dtype
    if dtype.kind != "i":
        return np.dtype(int)
    limits = np.iinfo(dtype)
    if limits.min <= backing_color_id <= limits.max:
        return dtype
    return np.promote_types(dtype, np.min_scalar_type(backing_color_id))


def _resolve_generation_backing_color_id(
    backing_color_id: int,
    lut_metadata,
) -> int:
    """Resolve the backing fill id for actual generation.
    解析实际生成时使用的底板填充编号。
    """
    # Negative labels reserve a separate mesh; its material is assigned at export.
    if backing_color_id < 0 or lut_metadata is None:
        return int(backing_color_id)

    if get_source_kind(lut_metadata) == "legacy_lookup":
        return int(backing_color_id)

    base_channel_idx = int(getattr(lut_metadata, "base_channel_idx", backing_color_id))
    if base_channel_idx >= 0:
        return base_channel_idx

    _log.warning(
        "Invalid metadata base_channel_idx=%s for generation, falling back to backing_color_id=%s",
        base_channel_idx,
        backing_color_id,
    )
    return int(backing_color_id)


def _resolve_backing_mask(
    backing_mask: np.ndarray | None, mask_solid: np.ndarray,
) -> np.ndarray:
    """Use the physical backing footprint, falling back to the color mask."""
    if backing_mask is None:
        return mask_solid
    backing_arr = np.asarray(backing_mask, dtype=bool)
    if backing_arr.shape != mask_solid.shape:
        raise ValueError(
            f"backing_mask shape {backing_arr.shape} does not match mask_solid shape {mask_solid.shape}"
        )
    return backing_arr


def _build_voxel_matrix(
    material_matrix: np.ndarray,
    mask_solid: np.ndarray,
    spacer_thick: float,
    structure_mode: str,
    backing_color_id: int = 0,
    backing_mask: np.ndarray | None = None,
    *,
    compact_backing: bool = False,
    layer_height_mm: float = PrinterConfig.LAYER_HEIGHT,
) -> tuple[np.ndarray, dict]:
    """Build complete voxel matrix with backing layer marked using special material_id.
    构建带底板标记的完整体素矩阵。

    Args:
        material_matrix (np.ndarray): (H, W, N) material matrix (N optical layers)
            (材料矩阵，N 个光学层)
        mask_solid (np.ndarray): (H, W) solid pixel mask (实体像素掩码)
        spacer_thick (float): backing thickness (mm) (底板厚度)
        structure_mode (str): "双面" or "单面" (Double-sided or Single-sided)
        backing_color_id (int): backing material ID (0-7), default is 0 (White)
        backing_mask (np.ndarray | None): Optional 2D backing footprint mask.
        compact_backing (bool): Store a uniform backing as one label plane.
            Metadata then supplies voxel_z_edges in original layer coordinates;
            backing_z_range and the per-pixel maps retain logical layer indices.

    Returns:
        tuple: (full_matrix, backing_metadata)
            - full_matrix: (Z, H, W) voxel matrix
            - backing_metadata: dict with keys:
                - 'backing_color_id': int
                - 'backing_z_range': tuple (start_z, end_z)
    """
    if material_matrix.ndim != 3:
        raise ValueError(f"material_matrix must be 3D (H, W, N), got shape={material_matrix.shape}")
    target_h, target_w, optical_layers = material_matrix.shape
    backing_mask_arr = _resolve_backing_mask(backing_mask, mask_solid)

    bottom_voxels = np.transpose(material_matrix, (2, 0, 1))

    spacer_layers = backing_layers(spacer_thick, layer_height_mm)
    stored_spacer_layers = 1 if compact_backing else spacer_layers
    label_dtype = _compact_label_dtype(material_matrix, backing_color_id) if compact_backing else int

    if "双面" in structure_mode or "Double" in structure_mode:
        top_voxels = np.transpose(material_matrix[..., ::-1], (2, 0, 1))
        total_layers = optical_layers + spacer_layers + optical_layers
        stored_layers = optical_layers * 2 + stored_spacer_layers
        full_matrix = np.full((stored_layers, target_h, target_w), -1, dtype=label_dtype)

        full_matrix[0:optical_layers] = bottom_voxels

        # Use backing_color_id parameter to mark backing layer
        spacer = np.full((target_h, target_w), -1, dtype=int)
        spacer[backing_mask_arr] = backing_color_id
        for z in range(optical_layers, optical_layers + stored_spacer_layers):
            full_matrix[z] = spacer

        full_matrix[optical_layers + stored_spacer_layers :] = top_voxels

        backing_z_range = (optical_layers, optical_layers + spacer_layers - 1)
    else:
        total_layers = optical_layers + spacer_layers
        stored_layers = optical_layers + stored_spacer_layers
        full_matrix = np.full((stored_layers, target_h, target_w), -1, dtype=label_dtype)

        full_matrix[0:optical_layers] = bottom_voxels

        # Use backing_color_id parameter to mark backing layer
        spacer = np.full((target_h, target_w), -1, dtype=int)
        spacer[backing_mask_arr] = backing_color_id
        for z in range(optical_layers, stored_layers):
            full_matrix[z] = spacer

        backing_z_range = (optical_layers, total_layers - 1)

    backing_z_min_map, backing_z_max_map = _build_uniform_backing_z_maps(
        backing_mask_arr,
        backing_z_range[0],
        backing_z_range[1],
    )
    backing_metadata = {
        "backing_color_id": backing_color_id,
        "backing_z_range": backing_z_range,
        "backing_z_min_map": backing_z_min_map,
        "backing_z_max_map": backing_z_max_map,
    }
    if compact_backing:
        widths = [1] * optical_layers + [spacer_layers]
        if "双面" in structure_mode or "Double" in structure_mode:
            widths.extend([1] * optical_layers)
        backing_metadata["voxel_z_edges"] = np.concatenate(([0], np.cumsum(widths, dtype=np.int64)))

    return full_matrix, backing_metadata


def _build_voxel_matrix_6layer(
    material_matrix,
    mask_solid,
    spacer_thick,
    structure_mode,
    backing_color_id=0,
    backing_mask=None,
    *,
    layer_height_mm: float = PrinterConfig.LAYER_HEIGHT,
):
    """Build complete voxel matrix for 6-layer structures (5-Color Extended mode).
    构建 6 层体素矩阵（5-Color Extended 模式）。

    Args:
        material_matrix (np.ndarray): (H, W, 6) material matrix for 6 layers
        mask_solid (np.ndarray): (H, W) solid pixel mask
        spacer_thick (float): backing thickness (mm)
        structure_mode (str): "双面" or "单面"
        backing_color_id (int): backing material ID (0-7), default is 0

    Returns:
        tuple: (full_matrix, backing_metadata)
    """
    return _build_voxel_matrix(
        material_matrix,
        mask_solid,
        spacer_thick,
        structure_mode,
        backing_color_id=backing_color_id,
        backing_mask=backing_mask,
        layer_height_mm=layer_height_mm,
    )


def _build_voxel_matrix_faceup(
    material_matrix: np.ndarray,
    mask_solid: np.ndarray,
    spacer_thick: float,
    backing_color_id: int = 0,
    *,
    backing_mask: np.ndarray | None = None,
    compact_backing: bool = False,
    layer_height_mm: float = PrinterConfig.LAYER_HEIGHT,
) -> tuple[np.ndarray, dict]:
    """Build a flat face-up stack on the backing.

    Orientation: backing at the bottom (print-bed side), viewing surface at the
    top.  The model is printed right-side-up -- no post-print flipping required.
    方向：底板在底部（打印床侧），观赏面在顶部。模型正面朝上打印，无需翻转。

    material_matrix convention (top-to-bottom):
        index 0 = viewing surface (outermost)
        index N-1 = near backing (innermost)

    For base 1024 stacks, index 0 = -1 (air padding) so their viewing surface
    sits 1 Z below the extended stacks, keeping each Z <= 4 materials.

    Layer structure (bottom -> top, Z ascending):
        Z = 0 .. spacer-1  : Solid backing (backing_color_id)
        Z = spacer .. +5   : Optical layers (reversed: index N-1 -> lowest Z,
                             index 0 -> highest Z)
        -1 values stay as air in the voxel matrix.

    Args:
        material_matrix (np.ndarray): (H, W, N) 材料矩阵
        mask_solid (np.ndarray): (H, W) bool 实体掩码
        spacer_thick (float): 底板厚度 (mm)
        backing_color_id (int): 底板材料 ID
        backing_mask (np.ndarray | None): Optional footprint of the backing layers.
        compact_backing (bool): Store the backing as one representative plane
            and report its original layer boundaries in voxel_z_edges.

    Returns:
        tuple: (full_matrix, backing_metadata)
    """
    target_h, target_w, optical_layers = material_matrix.shape
    footprint = _resolve_backing_mask(backing_mask, mask_solid)
    spacer_layers = backing_layers(spacer_thick, layer_height_mm)
    stored_spacer_layers = 1 if compact_backing else spacer_layers
    label_dtype = _compact_label_dtype(material_matrix, backing_color_id) if compact_backing else int
    full_matrix = np.full((stored_spacer_layers + optical_layers, target_h, target_w), -1, dtype=label_dtype)

    # Backing: solid block at the bottom
    spacer = np.where(footprint, backing_color_id, -1).astype(int)
    full_matrix[:stored_spacer_layers] = spacer[np.newaxis, :, :]

    # Optical: reversed order so index 0 (viewing surface) -> highest Z
    for i in range(optical_layers):
        layer = material_matrix[:, :, optical_layers - 1 - i]
        z = stored_spacer_layers + i
        full_matrix[z] = np.where(mask_solid, layer, -1)

    backing_z_range = (0, spacer_layers - 1)
    backing_z_min_map, backing_z_max_map = _build_uniform_backing_z_maps(
        footprint,
        backing_z_range[0],
        backing_z_range[1],
    )
    backing_metadata = {
        "backing_color_id": backing_color_id,
        "backing_z_range": backing_z_range,
        "backing_z_min_map": backing_z_min_map,
        "backing_z_max_map": backing_z_max_map,
    }
    if compact_backing:
        backing_metadata["voxel_z_edges"] = np.concatenate(
            ([0], np.cumsum([spacer_layers] + [1] * optical_layers, dtype=np.int64)),
        )
    return full_matrix, backing_metadata


def relief_columns(
    matched_rgb: np.ndarray, material_matrix: np.ndarray, mask_solid: np.ndarray,
    color_height_map: dict[str, float], default_height: float, layer_height_mm: float, *,
    height_identity_rgb: np.ndarray | None = None, height_matrix: np.ndarray | None = None,
    minimum_backing_layers: int = 0, global_max_height: float | None = None,
    backing_mask: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, int, float]:
    """Quantize the column heights once without allocating a three-dimensional volume."""
    color_height_map = _normalize_color_height_map(color_height_map)

    target_h, target_w = material_matrix.shape[:2]
    footprint = _resolve_backing_mask(backing_mask, mask_solid)
    height_lookup_rgb = (
        np.asarray(height_identity_rgb, dtype=np.uint8)
        if height_identity_rgb is not None
        else np.asarray(matched_rgb, dtype=np.uint8)
    )
    if height_lookup_rgb.shape != (target_h, target_w, 3):
        raise ValueError(
            "height_identity_rgb shape must match the material matrix grid"
        )

    # Material archives can use more than the legacy 5 optical layers. Relief
    # must preserve the full recipe depth instead of truncating to 5.
    OPTICAL_LAYERS = int(material_matrix.shape[2])
    if OPTICAL_LAYERS <= 0:
        raise ValueError("material_matrix must contain at least one optical layer")
    layer_height = layer_height_mm
    OPTICAL_THICKNESS_MM = OPTICAL_LAYERS * layer_height

    _log.debug(f"Building 2.5D relief voxel matrix...")
    _log.debug(f"Optical layer thickness: {OPTICAL_THICKNESS_MM}mm ({OPTICAL_LAYERS} layers)")

    # Step 1: Build per-pixel height matrix
    if height_matrix is not None:
        _log.debug(f"Using heightmap mode (per-pixel height)")
        pixel_heights = height_matrix.copy()
        pixel_heights[mask_solid & (pixel_heights < OPTICAL_THICKNESS_MM)] = OPTICAL_THICKNESS_MM
    else:
        # Color height map mode: vectorized RGB-code lookup
        pixel_heights = np.full((target_h, target_w), default_height, dtype=np.float32)
        if color_height_map:
            rgb_codes = (
                height_lookup_rgb[..., 0].astype(np.int32) * 65536
                + height_lookup_rgb[..., 1].astype(np.int32) * 256
                + height_lookup_rgb[..., 2].astype(np.int32)
            )
            for hex_color, height in color_height_map.items():
                hex_clean = hex_color.lstrip("#")
                r, g, b = int(hex_clean[0:2], 16), int(hex_clean[2:4], 16), int(hex_clean[4:6], 16)
                code = r * 65536 + g * 256 + b
                pixel_heights[mask_solid & (rgb_codes == code)] = height

    # Step 2: Calculate max height to determine total Z layers
    if global_max_height is not None:
        max_height_mm = global_max_height
    else:
        occupied = mask_solid | footprint if backing_mask is not None else mask_solid
        max_height_mm = np.max(pixel_heights[occupied]) if np.any(occupied) else default_height
    max_z_layers = max(OPTICAL_LAYERS + 1, int(relief_layer_counts(max_height_mm, layer_height)))

    # Painted columns reserve space for the optical recipe above their backing.
    # A backing-only column has no recipe to subtract from its physical height.
    requested_layers = relief_layer_counts(np.maximum(layer_height, pixel_heights), layer_height)
    optical_start_z = np.clip(requested_layers, OPTICAL_LAYERS + minimum_backing_layers, max_z_layers) - OPTICAL_LAYERS
    backing_z_max_map = np.where(footprint, optical_start_z - 1, -1)
    if backing_mask is not None:
        bare = footprint & ~mask_solid
        if height_matrix is None:
            backing_z_max_map[bare] = backing_layers(default_height, layer_height) - 1
        else:
            backing_z_max_map[bare] = np.minimum(requested_layers[bare], max_z_layers) - 1
    backing_z_min_map = np.where(backing_z_max_map >= 0, 0, -1)
    last_backing_z = int(backing_z_max_map.max(initial=-1))
    max_z_layers = max(max_z_layers, last_backing_z + 1)
    return optical_start_z, backing_z_min_map, backing_z_max_map, max_z_layers, max_height_mm


def _build_relief_voxel_matrix(
    matched_rgb: np.ndarray,
    material_matrix: np.ndarray,
    mask_solid: np.ndarray,
    color_height_map: dict[str, float],
    default_height: float,
    structure_mode: str,
    backing_color_id: int,
    pixel_scale: float,
    height_matrix: np.ndarray | None = None,
    global_max_height: float | None = None,
    height_identity_rgb: np.ndarray | None = None,
    *,
    minimum_backing_layers: int = 0,
    backing_mask: np.ndarray | None = None,
    layer_height_mm: float = PrinterConfig.LAYER_HEIGHT,
) -> tuple[np.ndarray, dict]:
    """Build 2.5D relief voxel matrix with per-color or per-pixel variable heights.
    构建 2.5D 浮雕体素矩阵，支持按颜色或按像素的可变高度。

    Supports two modes:
    1. Color height map mode (default): heights assigned by color
    2. Heightmap mode: heights from external grayscale heightmap (per-pixel)

    Physical Model:
    - Each color region has its own target height (Target_Z)
    - Optical thickness is material_matrix.shape[2] * layer height
    - Bottom layers (base): Z=0 to Z=(Target_Z - optical thickness) - filled with backing_color_id
    - Top layers (optical): Z=(Target_Z - optical thickness) to Z=Target_Z - filled with material layers

    Args:
        matched_rgb (np.ndarray): (H, W, 3) display RGB after replacements.
        height_identity_rgb (np.ndarray | None): Stable (H, W, 3) source RGB
            used only for color-height lookup. Replacements must never mutate
            this identity plane. When omitted, ``matched_rgb`` preserves the
            legacy behaviour.
        material_matrix (np.ndarray): (H, W, N) material matrix for optical layers
        mask_solid (np.ndarray): (H, W) boolean mask of the optical artwork
        backing_mask (np.ndarray | None): Physical backing footprint. Where there
            is no artwork, only backing fills the configured thickness or heightmap.
        color_height_map (dict): dict mapping hex colors to heights in mm
        default_height (float): default height in mm for colors not in map
        structure_mode (str): "Double-sided" or "Single-sided"
        backing_color_id (int): backing material ID (0-7)
        pixel_scale (float): mm per pixel
        height_matrix (np.ndarray | None): optional (H, W) float32 per-pixel height matrix
        global_max_height (float | None): if provided, forces max Z height across all tiles
            for consistent relief height in large-format mode (大画幅全局最大高度)

    Returns:
        tuple: (full_matrix, backing_metadata)
    """
    target_h, target_w, OPTICAL_LAYERS = material_matrix.shape
    layer_height = layer_height_mm
    optical_start_z, backing_z_min_map, backing_z_max_map, max_z_layers, max_height_mm = relief_columns(
        matched_rgb, material_matrix, mask_solid, color_height_map, default_height, layer_height_mm,
        height_identity_rgb=height_identity_rgb, height_matrix=height_matrix,
        minimum_backing_layers=minimum_backing_layers, global_max_height=global_max_height, backing_mask=backing_mask,
    )
    last_backing_z = int(backing_z_max_map.max(initial=-1))
    full_matrix = np.full((max_z_layers, target_h, target_w), -1, dtype=int)

    for z in range(last_backing_z + 1):
        full_matrix[z, backing_z_max_map >= z] = backing_color_id

    # Fill optical layers (vectorized advanced indexing)
    solid_ys, solid_xs = np.where(mask_solid)
    for layer_idx in range(OPTICAL_LAYERS):
        z_pos = optical_start_z[solid_ys, solid_xs] + layer_idx
        valid = z_pos < max_z_layers
        ys_v, xs_v, zs_v = solid_ys[valid], solid_xs[valid], z_pos[valid]
        mat_ids = material_matrix[ys_v, xs_v, OPTICAL_LAYERS - 1 - layer_idx]
        full_matrix[zs_v, ys_v, xs_v] = mat_ids

    # Relief stacks start on the bed and face up.
    backing_z_range = (0, last_backing_z)

    backing_metadata = {
        "backing_color_id": backing_color_id,
        "backing_z_range": backing_z_range,
        "backing_z_min_map": backing_z_min_map,
        "backing_z_max_map": backing_z_max_map,
        "is_relief": True,
        "max_height_mm": max(max_height_mm, (last_backing_z + 1) * layer_height),
    }

    _log.debug(f"Relief voxel matrix built: {full_matrix.shape}")
    _log.debug(f"Backing range: Z={backing_z_range[0]} to Z={backing_z_range[1]}")
    _log.debug(f"Mode: Single-sided (viewing surface on top)")

    return full_matrix, backing_metadata


def _build_cloisonne_voxel_matrix(
    material_matrix: np.ndarray,
    mask_solid: np.ndarray,
    mask_wireframe: np.ndarray,
    spacer_thick: float,
    wire_height_mm: float,
    backing_color_id: int = 0,
    *,
    backing_mask: np.ndarray | None = None,
    compact_backing: bool = False,
    layer_height_mm: float = PrinterConfig.LAYER_HEIGHT,
) -> tuple[np.ndarray, dict]:
    """Build voxel matrix for cloisonne mode.
    构建掐丝珐琅模式的体素矩阵。

    Layer structure (bottom -> top, Z ascending):
        Z = 0 ... spacer_layers-1   : Base / backing  (backing_color_id)
        The selected recipe stack follows, flipped for face-up.
        The raised wire spans the remaining layers (-3 marker, separate object).

    Cloisonne is always single-sided (face-up).
    Wire uses special marker -3 and is generated as a standalone mesh object.

    Args:
        material_matrix (np.ndarray): (H, W, 5) int per-pixel material IDs for 5 optical layers.
        mask_solid (np.ndarray): (H, W) bool True for non-transparent pixels.
        mask_wireframe (np.ndarray): (H, W) bool True for wire pixels.
        spacer_thick (float): backing thickness in mm.
        wire_height_mm (float): extra wire protrusion above colour surface in mm.
        backing_color_id (int): material slot ID for the backing (default 0 = white).
        backing_mask (np.ndarray | None): Optional footprint of the backing layers.
        compact_backing (bool): Store the uniform backing and wire as single slabs.

    Returns:
        tuple: (full_matrix, backing_metadata)
            full_matrix: (Z, H, W) int voxel matrix (-1 = air, -3 = wire).
            backing_metadata: dict with 'backing_color_id', 'backing_z_range', 'is_cloisonne'.
    """
    target_h, target_w = material_matrix.shape[:2]
    footprint = _resolve_backing_mask(backing_mask, mask_solid)
    optical_layers = int(material_matrix.shape[2])

    spacer_layers = backing_layers(spacer_thick, layer_height_mm)
    wire_layers = max(1, int(round(wire_height_mm / layer_height_mm)))

    stored_spacer = 1 if compact_backing else spacer_layers
    stored_wire = 1 if compact_backing else wire_layers
    total_z = stored_spacer + optical_layers + stored_wire
    label_dtype = _compact_label_dtype(material_matrix, backing_color_id) if compact_backing else int
    full_matrix = np.full((total_z, target_h, target_w), -1, dtype=label_dtype)

    # --- Base / backing ---
    spacer_slice = np.where(footprint, backing_color_id, -1).astype(int)
    full_matrix[:stored_spacer] = spacer_slice[np.newaxis, :, :]

    # --- Colour layers (face-up: reverse material order) ---
    colour_start = stored_spacer
    for i in range(optical_layers):
        layer = material_matrix[:, :, optical_layers - 1 - i]
        z = colour_start + i
        full_matrix[z] = np.where(mask_solid, layer, -1)

    # --- Wire layers (only where mask_wireframe AND mask_solid) ---
    wire_mask_2d = mask_wireframe & mask_solid
    wire_slice = np.where(wire_mask_2d, -3, -1).astype(int)
    wire_start = colour_start + optical_layers
    full_matrix[wire_start:] = wire_slice[np.newaxis, :, :]

    backing_z_range = (0, spacer_layers - 1)
    backing_z_min_map, backing_z_max_map = _build_uniform_backing_z_maps(
        footprint,
        backing_z_range[0],
        backing_z_range[1],
    )
    backing_metadata = {
        "backing_color_id": backing_color_id,
        "backing_z_range": backing_z_range,
        "backing_z_min_map": backing_z_min_map,
        "backing_z_max_map": backing_z_max_map,
        "is_cloisonne": True,
        "wire_layers": wire_layers,
    }
    if compact_backing:
        widths = [spacer_layers] + [1] * optical_layers + [wire_layers]
        backing_metadata["voxel_z_edges"] = np.concatenate(([0], np.cumsum(widths, dtype=np.int64)))

    _log.debug(
        f"Voxel matrix: {full_matrix.shape} "
        f"(base={spacer_layers}, colour={optical_layers}, wire={wire_layers})"
    )
    return full_matrix, backing_metadata


def run(ctx: dict) -> dict:
    """Build voxel matrix based on mode (standard/5-color/cloisonne/relief).
    根据模式构建体素矩阵（标准/5色/掐丝珐琅/浮雕）。

    PipelineContext 输入键 / Input keys:
        - material_matrix (np.ndarray): (H, W, N) int 材料矩阵
        - mask_solid (np.ndarray): (H, W) bool 实体掩码
        - spacer_thick (float): 底板厚度 (mm)
        - structure_mode (str): "双面" or "单面"
        - backing_color_id (int): 底板材料 ID
        - color_mode (str): 颜色模式
        - enable_cloisonne (bool): 启用掐丝珐琅
        - wire_width_mm (float): 掐丝宽度 (mm)
        - wire_height_mm (float): 掐丝高度 (mm)
        - enable_relief (bool): 启用浮雕
        - color_height_map (dict | None): 颜色高度映射
        - height_mode (str): 高度模式 ("color" | "heightmap")
        - heightmap_path (str | None): 高度图路径
        - heightmap_max_height (float | None): 高度图最大高度
        - matched_rgb (np.ndarray): (H, W, 3) 匹配后的 RGB
        - processor (LuminaImageProcessor): 处理器实例
        - pixel_scale (float): mm/px 缩放因子

    PipelineContext 输出键 / Output keys:
        - full_matrix (np.ndarray): (Z, H, W) signed material label planes.
          Z counts stored representative planes when voxel_z_edges is present.
        - voxel_z_edges (np.ndarray | None): Z+1 original layer boundaries,
          or None for a dense volume; pass these with this volume to the mesher.
        - backing_metadata (dict): 底板元数据
        - total_layers (int): 总层数
        - heightmap_stats (dict | None): 高度图统计信息
    """
    _t0 = time.perf_counter()

    material_matrix = ctx["material_matrix"]
    mask_solid = ctx["mask_solid"]
    plan = resolve_export_plan(ctx)
    spacer_thick = plan.spacer_thickness_mm
    layer_height_mm = plan.layer_height_mm
    ctx["layer_height_mm"] = layer_height_mm
    structure_mode = plan.structure.mode
    backing_color_id = ctx.get("backing_color_id", 0)
    color_mode = ctx.get("color_mode", "4-Color")
    enable_cloisonne = ctx.get("enable_cloisonne", False)
    enable_relief = plan.relief
    color_height_map = ctx.get("color_height_map")
    height_mode = ctx.get("height_mode", "color")
    heightmap_path = ctx.get("heightmap_path")
    heightmap_max_height = ctx.get("heightmap_max_height")
    matched_rgb = ctx["matched_rgb"]
    height_identity_rgb = ctx.get("height_identity_rgb")
    pixel_scale = ctx["pixel_scale"]
    relief_global_max_height = ctx.get("relief_global_max_height")
    enable_fridge_magnet = ctx.get("enable_fridge_magnet", False)
    fridge_magnets = ctx.get("fridge_magnets") or []
    lut_metadata = ctx.get("lut_metadata")
    effective_backing_color_id = _resolve_generation_backing_color_id(backing_color_id, lut_metadata)
    heightmap_stats = None
    try:
        backing_only = False
        if enable_cloisonne:
            from core.cloisonne import printable_silhouette

            nozzle = float(ctx.get("nozzle_size") or 0.4)
            mask_solid = printable_silhouette(mask_solid, pixel_scale, nozzle)
            ctx["mask_solid"] = mask_solid
            if ctx.get("backing_mask") is not None:
                ctx["backing_mask"] = printable_silhouette(ctx["backing_mask"], pixel_scale, nozzle)
                backing_only = not mask_solid.any() and ctx["backing_mask"].any()

        # A cropped piece can contain just the explicitly selected backing.
        if backing_only:
            structure_mode = "单面"
            full_matrix, backing_metadata = _build_voxel_matrix_faceup(
                material_matrix[:, :, :0], mask_solid, spacer_thick, effective_backing_color_id,
                backing_mask=ctx["backing_mask"], compact_backing=True, layer_height_mm=layer_height_mm,
            )
        # ========== Cloisonne Mode ==========
        elif enable_cloisonne:
            _log.debug(f"Cloisonne Mode ENABLED")
            wire_width_mm = ctx.get("wire_width_mm", 0.4)
            wire_height_mm = ctx.get("wire_height_mm", 0.4)
            _log.debug(f"Wire: width={wire_width_mm}mm, height={wire_height_mm}mm")

            # Force single-sided (face-up)
            structure_mode = "单面"

            from shapely import affinity
            from core.cloisonne import build_design, source_guide
            from core.pipeline.pipeline_utils import load_piece_boundary

            boundary = load_piece_boundary(ctx.get("piece_boundary_geometry_path"))
            ctx["boundary_geometry"] = boundary
            clip = (affinity.affine_transform(boundary, [pixel_scale, 0, 0, -pixel_scale,
                                                        0, mask_solid.shape[0] * pixel_scale])
                    if boundary is not None else None)
            recipe_mask = ctx.get("cloisonne_recipe_mask")
            if ctx.get("free_color_set"):
                from core.pipeline.pipeline_utils import _hex_to_rgb_tuple

                free_mask = np.zeros_like(mask_solid)
                for color in ctx["free_color_set"]:
                    free_mask |= np.all(matched_rgb == _hex_to_rgb_tuple(color), axis=2)
                recipe_mask = free_mask if recipe_mask is None else recipe_mask | free_mask
            design = build_design(matched_rgb, mask_solid, material_matrix, pixel_scale,
                                  wire_width_mm, nozzle,
                                  ctx.get("quantize_colors", 24), clip, recipe_mask,
                                  source_rgb=source_guide(ctx, mask_solid.shape),
                                  wire_source=ctx.get("cloisonne_wire_source", "palette"),
                                  enamel_mode=ctx.get("cloisonne_enamel_mode", "auto"),
                                  svg_path=ctx.get("image_path"),
                                  sampled_backing=ctx.get("backing_mask") is not None or bool(fridge_magnets and enable_fridge_magnet),
                                  printed_fill=ctx.get("cloisonne_fill_mode", "printed") == "printed")
            ctx["cloisonne_design"] = design
            mask_wireframe = design.wire_mask(mask_solid.shape, pixel_scale)
            optical = (material_matrix[:, :, :0] if ctx.get("cloisonne_fill_mode") == "empty"
                       else material_matrix)
            full_matrix, backing_metadata = _build_cloisonne_voxel_matrix(
                optical,
                mask_solid,
                mask_wireframe,
                spacer_thick,
                wire_height_mm,
                effective_backing_color_id,
                backing_mask=ctx.get("backing_mask"),
                compact_backing=True,
                layer_height_mm=layer_height_mm,
            )

        elif plan.five_color or plan.flat_face_up or (enable_relief and height_mode == "color" and not color_height_map):
            if plan.flat_face_up and ctx.get("free_color_set"):
                # Assign the optical voxels to their own slot before adding the backing.
                material_matrix = material_matrix.astype(np.int32, copy=True)
                slots = list(ctx["slot_names"])
                colors = dict(ctx["preview_colors"])
                for rgb in sorted({parse_hex_color(value) for value in ctx["free_color_set"]}):
                    mask = mask_solid & np.all(matched_rgb == rgb, axis=-1)
                    if np.any(mask):
                        slot = len(slots)
                        slots.append("Free_%02x%02x%02x" % rgb)
                        colors[slot] = [*rgb, 255]
                        material_matrix[mask] = np.where(material_matrix[mask] >= 0, slot, -1)
                ctx.update(slot_names=slots, preview_colors=colors, free_colors_in_optical_stack=True)

            full_matrix, backing_metadata = _build_voxel_matrix_faceup(
                material_matrix, mask_solid, spacer_thick, effective_backing_color_id,
                backing_mask=ctx.get("backing_mask"),
                compact_backing=True,
                layer_height_mm=layer_height_mm,
            )

        # ========== 2.5D Relief Mode ==========
        else:
            heightmap_height_matrix = None

            if enable_relief and height_mode == "heightmap" and heightmap_path is not None:
                _log.debug(f"Heightmap Relief Mode: loading heightmap...")
                _log.debug(f"Heightmap path: {heightmap_path}")
                try:
                    from core.heightmap_loader import HeightmapLoader

                    target_w = ctx["target_w"]
                    target_h = ctx["target_h"]
                    hm_max = heightmap_max_height if heightmap_max_height is not None else 5.0
                    hm_result = HeightmapLoader.load_and_process(
                        heightmap_path=heightmap_path,
                        target_w=target_w,
                        target_h=target_h,
                        max_relief_height=hm_max,
                        base_thickness=spacer_thick,
                    )
                    if hm_result["success"]:
                        heightmap_height_matrix = hm_result["height_matrix"]
                        heightmap_stats = hm_result["stats"]
                        for w in hm_result.get("warnings", []):
                            _log.warning(f"{w}")
                        _log.debug(f"Heightmap loaded: {heightmap_height_matrix.shape}")
                    else:
                        raise RuntimeError(f"Heightmap processing failed: {hm_result['error']}")
                except (ImportError, OSError, ValueError, TypeError, KeyError) as e:
                    raise RuntimeError(f"Heightmap processing error: {e}") from e
            elif enable_relief and height_mode == "heightmap" and heightmap_path is None:
                raise RuntimeError("Heightmap mode selected but no heightmap provided")

            if heightmap_height_matrix is not None or (enable_relief and height_mode == "color" and color_height_map):
                full_matrix, backing_metadata = _build_relief_voxel_matrix(
                    matched_rgb=matched_rgb,
                    material_matrix=material_matrix,
                    mask_solid=mask_solid,
                    backing_mask=ctx.get("backing_mask"),
                    color_height_map=color_height_map or {},
                    default_height=spacer_thick,
                    structure_mode=structure_mode,
                    backing_color_id=effective_backing_color_id,
                    pixel_scale=pixel_scale,
                    height_matrix=heightmap_height_matrix,
                    global_max_height=relief_global_max_height,
                    height_identity_rgb=height_identity_rgb,
                    minimum_backing_layers=int(ctx.get("material_source") == "material_archive"),
                    layer_height_mm=layer_height_mm,
                )
            else:
                # Original flat voxel matrix
                full_matrix, backing_metadata = _build_voxel_matrix(
                    material_matrix,
                    mask_solid,
                    spacer_thick,
                    structure_mode,
                    effective_backing_color_id,
                    backing_mask=ctx.get("backing_mask"),
                    compact_backing=True,
                    layer_height_mm=layer_height_mm,
                )

        if enable_fridge_magnet:
            full_matrix = _carve_fridge_magnet_cavities(
                full_matrix,
                mask_solid,
                pixel_scale,
                backing_metadata,
                fridge_magnets,
                layer_height_mm=layer_height_mm,
            )
            if fridge_magnets:
                full_matrix = _coalesce_carved_planes(full_matrix, backing_metadata)

        z_edges = backing_metadata.get("voxel_z_edges")
        total_layers = int(z_edges[-1]) if z_edges is not None else full_matrix.shape[0]
        _log.debug(f"Voxel matrix: {full_matrix.shape} (ZxHxW)")
        _log.debug(
            f"Backing layer: z={backing_metadata['backing_z_range']}, "
            f"color_id={backing_metadata['backing_color_id']}"
        )

    except CloisonneChamberError:
        raise
    except (ValueError, TypeError, KeyError, RuntimeError, OSError) as e:
        # A flat retry would discard the requested relief, wire or cavities.
        # 平面重试会丢掉请求中的浮雕、掐丝或磁铁孔槽，不能作为成功结果。
        _log.error(
            "Voxel matrix generation failed: %s",
            e,
            extra={
                "event": "voxel_build_failed",
                "error_type": type(e).__name__,
                "error_message": str(e),
            },
        )
        ctx["error"] = f"[ERROR] Voxel matrix generation failed: {e}"
        return ctx

    ctx["full_matrix"] = full_matrix
    ctx["voxel_z_edges"] = z_edges
    ctx["backing_metadata"] = backing_metadata
    ctx["total_layers"] = total_layers
    ctx["heightmap_stats"] = heightmap_stats
    # Update structure_mode in case it was forced
    ctx["structure_mode"] = structure_mode
    ctx["spacer_thick"] = spacer_thick
    face_orientation_override = (
        "up"
        if backing_metadata.get("is_relief") or enable_cloisonne
        else None
    )
    _update_bambu_base_layer_ctx_from_voxels(
        ctx,
        color_mode=color_mode,
        structure_mode=structure_mode,
        num_layers=(0 if backing_only or (enable_cloisonne and ctx.get("cloisonne_fill_mode") == "empty")
                    else material_matrix.shape[2]),
        thickness_mm=spacer_thick,
        face_orientation_override=face_orientation_override,
    )

    _elapsed = time.perf_counter() - _t0
    _log.debug(f"voxel_build done: {_elapsed:.3f}s")
    ctx.setdefault("_hifi_timings", {})["voxel_build_s"] = _elapsed
    return ctx
