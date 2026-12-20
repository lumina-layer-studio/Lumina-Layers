"""Assemble watertight print parts from a single cloisonné cell partition."""
from collections import defaultdict
from typing import Any

import manifold3d as m3d
import numpy as np
import shapely
import trimesh
from scipy.spatial import cKDTree
from shapely.geometry.base import BaseGeometry

from core.cloisonne import CloisonneDesign
from core.errors import CloisonneSolidError, KeychainPlacementError
from core.export_materials import cloisonne_wire_material_name
from core.outline_geometry import expand_outline, outline_widths
from core.manifold_compat import (
    cross_section_even_odd,
    manifold_error_types,
    remove_degenerate_triangles,
)
from core.vector_layer_geometry import _printable_polygon_parts
from core.print_layers import resolve_coating_height_mm, resolve_layer_height_mm


def _section(shape: BaseGeometry) -> m3d.CrossSection:
    rings = [np.asarray(ring.coords)[:-1] for poly in _printable_polygon_parts(shape)
             for ring in (poly.exterior, *poly.interiors)]
    return cross_section_even_odd(m3d, rings)


def _cap_triangles(shape: BaseGeometry) -> np.ndarray:
    caps = shapely.constrained_delaunay_triangles(shape)
    coords = shapely.get_coordinates(caps).reshape(-1, 4, 2)[:, :3].copy()
    a = coords[:, 1] - coords[:, 0]
    b = coords[:, 2] - coords[:, 0]
    clockwise = a[:, 0] * b[:, 1] < a[:, 1] * b[:, 0]
    coords[clockwise] = coords[clockwise, ::-1]
    return coords


def _bevel_solid(shape: BaseGeometry, height: float, bevel: float) -> m3d.Manifold:
    # One indexed shell. Welding two tangent extrusions can leave coincident
    # internal walls, which show up as zero-area rings in a slicer's section.
    shape = shapely.orient_polygons(shape)
    crown = shapely.set_precision(shape.buffer(-bevel, quad_segs=5), 0.0001)
    if crown.is_empty:
        return _section(shape).extrude(height)
    cheek = shape.difference(crown)
    def at(xy: np.ndarray, z: np.ndarray | float) -> np.ndarray:
        return np.dstack((xy, np.broadcast_to(z, xy.shape[:2])))
    ring_coords = np.vstack([np.asarray(r.coords)[:-1] for p in shapely.get_parts(crown)
                             for r in (p.exterior, *p.interiors)])
    band_xy = _cap_triangles(cheek)
    near_top = cKDTree(ring_coords).query(band_xy.reshape(-1, 2))[0] < 0.00001
    band_z = np.where(near_top, height, height - bevel).reshape(band_xy.shape[:2])
    faces = [at(_cap_triangles(shape)[:, ::-1], 0.), at(_cap_triangles(crown), height),
             at(band_xy, band_z)]
    for poly in shapely.get_parts(shape):
        for ring in (poly.exterior, *poly.interiors):
            xy = np.asarray(ring.coords)
            a, b = xy[:-1], xy[1:]
            faces.extend((at(np.stack([a, b, b], axis=1), [0, 0, height-bevel]),
                          at(np.stack([a, b, a], axis=1), [0, height-bevel, height-bevel])))
    vertices, indices = np.unique(np.concatenate(faces).reshape(-1, 3), axis=0, return_inverse=True)
    return remove_degenerate_triangles(
        m3d.Manifold(m3d.Mesh64(vertices, indices.astype(np.uint64).reshape(-1, 3)))
    )


def _wire_solid(shape: BaseGeometry, height: float, bevel: float) -> m3d.Manifold:
    if not shape.is_valid:
        raise _solid_error(shapely.is_valid_reason(shape))
    manifold_errors = manifold_error_types(m3d)
    try:
        if bevel <= 0:
            return _section(shape).extrude(height)
        try:
            solid = _bevel_solid(shape, height, bevel)
        except manifold_errors as exc:
            if getattr(exc, "code", None) != m3d.Error.NotManifold or shapely.get_precision(shape) <= 0:
                reason = getattr(getattr(exc, "code", None), "name", str(exc))
                raise _solid_error(reason) from exc
            solid = _bevel_solid(shapely.set_precision(shape, 0.), height, bevel)
        else:
            if solid.status() == m3d.Error.NotManifold and shapely.get_precision(shape) > 0:
                # A fixed-grid overlay can collapse a short crown edge on the shoulder
                # alone. Overlay the same outlines in double precision so cap and
                # shoulder triangulations retain the same boundary vertices.
                solid = _bevel_solid(shapely.set_precision(shape, 0.), height, bevel)
        return solid
    except (shapely.errors.GEOSException, ValueError, *manifold_errors) as exc:
        reason = getattr(getattr(exc, "code", None), "name", str(exc))
        raise _solid_error(reason) from exc


def _solid_error(reason: str) -> CloisonneSolidError:
    return CloisonneSolidError(
        f"掐丝实体无法闭合（{reason}）。请简化细小轮廓或调整丝宽。 / "
        f"The cloisonné solid could not be closed ({reason}). Simplify fine contours or adjust the wire width."
    )


def _mesh(solid: m3d.Manifold) -> trimesh.Trimesh:
    status = solid.status()
    if status != m3d.Error.NoError or solid.is_empty():
        raise _solid_error(status.name if status != m3d.Error.NoError else "empty")
    data = solid.to_mesh64()
    return trimesh.Trimesh(vertices=data.vert_properties[:, :3], faces=data.tri_verts,
                           process=False)


def _from_mesh(mesh: trimesh.Trimesh) -> m3d.Manifold:
    return remove_degenerate_triangles(
        m3d.Manifold(m3d.Mesh64(np.array(mesh.vertices, dtype=np.float64, order="C", copy=True),
                                np.array(mesh.faces, dtype=np.uint64, order="C", copy=True)))
    )


def fit_keychain_loop(scene: trimesh.Scene) -> trimesh.Trimesh:
    """Trim the attachment foot to the actual wall, backing and optional frame."""
    loop = scene.geometry["Keychain_Loop"]
    ring = _from_mesh(loop)
    bottom, top = loop.bounds[:, 2]
    foot = ring.slice((bottom + top) / 2)
    contours = foot.to_polygons()
    if len(contours) != 2:
        raise KeychainPlacementError.blocked()
    bore = cross_section_even_odd(m3d, [contours[1]])
    common = foot
    obstacles = []
    levels = {bottom, top}
    for name, mesh in scene.geometry.items():
        if name == "Keychain_Loop":
            continue
        if np.all(loop.bounds[1] > mesh.bounds[0]) and np.all(mesh.bounds[1] > loop.bounds[0]):
            obstacles.append(_from_mesh(mesh))
            levels.update(float(z) for z in np.unique(mesh.vertices[:, 2]) if bottom < z < top)
    # A separate footprint for each Z interval seats the foot against the
    # backing, frame and wire. The lower section bounds inward-sloping crowns.
    slabs = []
    # Merge near-coincident crown vertices before extrusion. Skipping thin
    # slabs instead leaves a gap through the entire attachment.
    cuts = [bottom]
    for z in sorted(levels):
        if z - cuts[-1] > .0001 and top - z > .0001:
            cuts.append(z)
    cuts.append(top)
    for lower, upper in zip(cuts, cuts[1:]):
        cut = lower + min(.00001, (upper - lower) / 2)
        occupied = m3d.CrossSection.batch_boolean([part.slice(cut) for part in obstacles], m3d.OpType.Add)
        if (bore ^ occupied).area() > .005:
            raise KeychainPlacementError.blocked()
        section = (foot - occupied).simplify(.00005)
        common = common ^ section
        if section.is_empty():
            raise KeychainPlacementError.blocked()
        slabs.append(section.extrude(upper - lower).translate((0, 0, lower)))
    if len(common.to_polygons()) != 2:
        raise KeychainPlacementError.blocked()
    trimmed = m3d.Manifold.batch_boolean(slabs, m3d.OpType.Add).simplify(.0001)
    if trimmed.is_empty() or len(trimmed.decompose()) != 1:
        raise KeychainPlacementError.blocked()
    result = _mesh(trimmed)
    result.metadata.update(loop.metadata, lumina_print_role="fitted_keychain_loop")
    result.visual.face_colors = loop.visual.face_colors[0]
    return result


def _backing_solid(ctx: dict, mesher, transform: np.ndarray, backing_id: int,
                   top_layer: int) -> m3d.Manifold:
    # Reuse S06's actual cavity-carved slabs, including independent backing masks.
    matrix = ctx["full_matrix"]
    edges = ctx.get("voxel_z_edges")
    edges = np.arange(len(matrix) + 1) if edges is None else np.asarray(edges)
    count = int(np.searchsorted(edges, top_layer))
    edges = np.minimum(edges[:count + 1], top_layer)
    backing = mesher.generate_mesh(matrix[:count], backing_id, ctx["target_h"], z_edges=edges)
    if backing is None:
        return m3d.Manifold()
    backing.apply_transform(transform)
    return _from_mesh(backing)


def make_print_parts(ctx: dict, mesher: Any, transform: np.ndarray) -> dict[str, trimesh.Trimesh]:
    design: CloisonneDesign = ctx["cloisonne_design"]
    nozzle = design.nozzle
    mode = ctx.get("cloisonne_fill_mode", "printed")
    profile = ctx.get("cloisonne_wire_profile", "bevel")
    if mode not in {"printed", "empty"} or profile not in {"bevel", "flat"}:
        raise ValueError("Unsupported cloisonné fill mode or wire profile")
    layer = resolve_layer_height_mm(ctx)
    meta = ctx["backing_metadata"]
    base_layers = int(meta["backing_z_range"][1]) + 1
    base_z = base_layers * layer
    depth = ctx["material_matrix"].shape[2] * layer if mode == "printed" else 0.
    protrusion = meta["wire_layers"] * layer
    slots = ctx["slot_names"]
    parts = defaultdict(list)
    colors = ctx["preview_colors"]
    free_colors = {str(c).lower() for c in ctx.get("free_color_set") or ()}
    coat_height = resolve_coating_height_mm(ctx.get("coating_height_mm")) if ctx.get("enable_coating") else 0
    coat = []
    fills = design.fills if mode == "printed" else design.cells
    # Neighbouring optical recipes can swap A/B at the same Z. Their solids
    # would meet along a zero-area edge. Give each directed transition a unique
    # sub-layer height; every interface still belongs to exactly two materials.
    transitions = sorted({(a, b) for cell in fills for a, b in zip(cell.recipe[1:], cell.recipe)
                          if a != b and a >= 0 and b >= 0}) if not design.pixel_recipes and len(fills) > len(design.cells) else []
    units = 65536
    offsets = {pair: round(fraction * min(.003 / layer, .04) * units)
               for pair, fraction in zip(transitions, np.linspace(-1., 1., len(transitions)))}
    runs = defaultdict(lambda: defaultdict(list))
    for cell in fills:
        rgb_hex = "#" + "".join(f"{v:02x}" for v in cell.rgb)
        roof = base_z
        if mode == "printed":
            if rgb_hex in free_colors:
                name = "Free_" + rgb_hex[1:]
                colors[name] = [*cell.rgb, 255]
                runs[name][(0, len(cell.recipe) * units)].append(cell.footprint)
                roof += depth
            else:
                stack = tuple(reversed(cell.recipe))
                start = 0
                for z, material in enumerate(stack, 1):
                    if z < len(stack) and material == stack[z]:
                        continue
                    stop = z * units + (offsets.get((material, stack[z]), 0) if z < len(stack) else 0)
                    if material >= 0:
                        runs[slots[material]][start, stop].append(cell.footprint)
                        roof = base_z + stop * layer / units
                    start = stop
        if coat_height:
            cover = _section(cell.footprint)
            coat.append(cover.extrude(coat_height).translate((0, 0, roof)))
    sections = {id(c.footprint): _section(c.footprint) for c in fills} if design.pixel_recipes else {}
    for name, intervals in runs.items():
        slabs = []
        for (start, stop), footprints in sorted(intervals.items()):
            if design.pixel_recipes:
                section = m3d.CrossSection.batch_boolean([sections[id(f)] for f in footprints], m3d.OpType.Add)
            else:
                section = _section(shapely.union_all(footprints, grid_size=.0001))
            slabs.append(section.extrude((stop - start) / units).translate((0, 0, start / units)))
        pigment = m3d.Manifold.batch_boolean(slabs, m3d.OpType.Add)
        parts[name].append(pigment.scale((1, 1, layer)).translate((0, 0, base_z)))
    use_vector_backing = design.vector_backing is not None and not ctx.get("frame_crop")
    widths = outline_widths(ctx)
    if not use_vector_backing and any(widths):
        from core.raster_frame import prepare_raster_frame

        frame = prepare_raster_frame(ctx, mesher.boundary_mask)
        ctx["raster_frame"] = frame
        if coat_height and frame.ring.any():
            from core.layered_meshing import build_labeled_surface_mesh

            cap = build_labeled_surface_mesh(frame.ring[None], material_id=True, height_px=frame.ring.shape[0])
            cap.apply_translation((-frame.pad, -frame.pad, 0))
            cap.apply_transform(np.diag([ctx["pixel_scale"], ctx["pixel_scale"], coat_height, 1.]))
            coat.append(_from_mesh(cap).translate((0, 0, frame.bands[-1].stop * layer)))
    backing_id = meta["backing_color_id"]
    # A custom flat chamber still prints its chosen colour as an optical stack.
    optical_enamel = design.pixel_recipes or (ctx.get("cloisonne_wire_source") == "custom" and mode == "printed")
    separate_optical_floor = optical_enamel and not ctx.get("separate_backing")
    floor = None
    if use_vector_backing:
        base = _section(design.vector_backing)
        if any(widths):
            from core.raster_frame import raster_frame_bands

            bands = raster_frame_bands(ctx, ctx["mask_solid"])
            envelope = _section(expand_outline(
                design.vector_backing, *widths, join_style="mitre", mitre_limit=2,
            ))
            ring = envelope - base
            ctx["cloisonne_outline_mesh"] = None
            if bands and not ring.is_empty():
                if bands[0].owner == "backing":
                    base = envelope
                band = bands[-1]
                ctx["cloisonne_outline_mesh"] = _mesh(
                    ring.extrude((band.stop - band.start) * layer).translate((0, 0, band.start * layer))
                )
                if coat_height:
                    coat.append(ring.extrude(coat_height).translate((0, 0, band.stop * layer)))
        floor = base.extrude(base_z)
        if ctx.get("separate_backing"):
            ctx["cloisonne_vector_backing_mesh"] = _mesh(floor)
        elif not separate_optical_floor:
            parts[slots[backing_id]].append(floor)
    elif not ctx.get("separate_backing"):
        floor = _backing_solid(ctx, mesher, transform, backing_id, base_layers)
        if not separate_optical_floor and not floor.is_empty():
            parts[slots[backing_id]].append(floor)
    # A single nominal bead on the crown can be dropped at tight turns by
    # Arachne. Reserve a 1.3-nozzle land on a bevel; narrower wires stay flat.
    bevel = max(0., min(.16, (design.width - 1.3 * nozzle) / 2, protrusion / 3)) if profile == "bevel" else 0.
    if ctx.get("cloisonne_wire_source") == "structural":
        # Short branches on a photographic contour need crown clearance
        # for the returning path as well as the incoming bead.
        bevel = min(bevel, max(0., (design.width - 1.55 * nozzle) / 2))
    try:
        wire = _wire_solid(design.wire, depth + protrusion, bevel)
    except CloisonneSolidError:
        if not (bevel and ctx.get("cloisonne_wire_source") == "structural"):
            raise
        bevel /= 2
        wire = _wire_solid(design.wire, depth + protrusion, bevel)
    else:
        if bevel and wire.status() != m3d.Error.NoError and ctx.get("cloisonne_wire_source") == "structural":
            # A bevel can meet itself at a microscopic concave corner. Preserve
            # the exact footprint and retry with a shallower crown on this part.
            bevel /= 2
            wire = _wire_solid(design.wire, depth + protrusion, bevel)
    wire = wire.translate((0, 0, base_z))
    wire_name = cloisonne_wire_material_name(slots)
    parts[wire_name].append(wire)
    colors[wire_name] = [218, 165, 32, 255]
    if coat_height:
        coat.append(wire.translate((0, 0, coat_height)) - wire)
        ctx["cloisonne_coating_mesh"] = _mesh(m3d.Manifold.batch_boolean(coat, m3d.OpType.Add))
    meshes = {}
    if separate_optical_floor and floor is not None and not floor.is_empty():
        floor_name = "Backing"
        while floor_name in parts:
            floor_name += "_base"
        mesh = _mesh(floor.simplify(.00005))
        mesh.metadata.update(name=floor_name, bambu_material_name=slots[backing_id], lumina_print_role="backing")
        mesh.visual.face_colors = colors[backing_id]
        meshes[floor_name] = mesh
    for name, pieces in parts.items():
        solid = m3d.Manifold.batch_boolean(pieces, m3d.OpType.Add)
        # Remove sub-micron intersection slivers before native 3MF float
        # coordinates can fold their facets or round two vertices to one point.
        if name == wire_name and not bevel and ctx.get("cloisonne_wire_source", "palette") != "palette":
            from core.vector_layer_geometry import build_vector_layered_volume
            mesh = build_vector_layered_volume(
                [{"geometry": design.wire, "height": depth + protrusion, "z_offset": base_z}],
                scale_mm_per_svg_unit=1.,
            )
        else:
            mesh = _mesh(solid.simplify(.0002 if name == wire_name else .00005))
        mesh.metadata["name"] = name
        if optical_enamel and name in runs:
            mesh.metadata["lumina_print_role"] = "optical_enamel"
            if design.pixel_recipes and ctx.get("cloisonne_wire_source") == "custom" and ctx.get("cloisonne_tiled_export"):
                mesh.metadata["optical_slice_closing_radius_mm"] = .0001
            if ctx.get("cloisonne_wire_source") == "structural" and design.width >= 1.3 * nozzle:
                mesh.metadata["optical_slice_resolution_mm"] = .0005
                # A crown spanning a slice plane leaves distinct outlines that Bambu's
                # default gap closing can fuse into apparent unsupported islands.
                if (ctx.get("slicer", "BambuStudio") == "BambuStudio" and bevel >= layer / 2
                        and not ctx.get("cloisonne_tiled_export") and ctx.get("cloisonne_wire_map_box") is None):
                    mesh.metadata["optical_slice_closing_radius_mm"] = .0001
        elif mode == "printed" and name in runs:
            mesh.metadata["lumina_print_role"] = "flat_enamel"
        if name == wire_name:
            mesh.metadata["bambu_material_name"] = wire_name
            source = ctx.get("cloisonne_wire_source")
            wire_role = "wire"
            if mode == "empty" and source == "lineart":
                wire_role = "empty_lineart_wire"
            elif mode == "empty" and source == "custom":
                wire_role = "custom_empty_wire"
            elif mode == "printed" and source == "custom" and not design.pixel_recipes:
                wire_role = "custom_flat_wire"
            mesh.metadata["lumina_print_role"] = wire_role
        mesh.visual.face_colors = colors[name] if name in colors else colors[slots.index(name)]
        meshes[name] = mesh
    return meshes
