"""Small, self-contained library previews in glTF 2.0 coordinates."""

from __future__ import annotations

import io
import json
import struct
from typing import NamedTuple

import cv2
import numpy as np
from PIL import Image, ImageColor
import shapely
import trimesh

from core.model_surface.types import SurfaceFootprint

MAX_BYTES = 4 * 1024**2
MAX_TRIANGLES = 150_000
_STRIP_HEIGHT = 1024


class _Part(NamedTuple):
    positions: np.ndarray
    normals: np.ndarray
    faces: np.ndarray
    uv: np.ndarray | None = None
    color: str | bytes = "#FFFFFF"


def _png(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, "PNG", compress_level=3)
    return buf.getvalue()


def _encode(parts: list[_Part]) -> bytes:
    data = bytearray()
    views, accessors, images, materials, primitives = [], [], [], [], []

    def put(raw: bytes) -> int:
        views.append(dict(buffer=0, byteOffset=len(data), byteLength=len(raw)))
        data.extend(raw)
        data.extend(bytes(-len(data) % 4))
        return len(views) - 1

    def vector(values: np.ndarray, bounds: bool = False) -> int:
        values = np.asarray(values, "<f4")
        if not np.isfinite(values).all():
            raise ValueError("Invalid preview coordinates")
        acc = dict(bufferView=put(values.tobytes()), count=len(values),
                   componentType=5126, type=f"VEC{values.shape[1]}")
        if bounds:
            acc.update(min=values.min(0).tolist(), max=values.max(0).tolist())
        accessors.append(acc)
        return len(accessors) - 1

    for p, n, faces, uv, color in parts:
        # Round the shared rim identically before converting either primitive to metres.
        p = np.asarray(p, "<f4")
        attr = dict(POSITION=vector(p[:, [0, 2, 1]] * [0.001, 0.001, -0.001], True),
                    NORMAL=vector(n[:, [0, 2, 1]] * [1, 1, -1]))
        pbr = dict(metallicFactor=0, roughnessFactor=1)
        if isinstance(color, bytes):
            attr["TEXCOORD_0"] = vector(uv)
            pbr["baseColorTexture"] = dict(index=len(images))
            images.append(dict(bufferView=put(color), mimeType="image/png"))
        else:
            rgb = np.array(ImageColor.getrgb(color)) / 255
            linear = np.where(rgb <= .04045, rgb / 12.92, ((rgb + .055) / 1.055) ** 2.4)
            pbr["baseColorFactor"] = [*linear.tolist(), 1]
        short = faces.max() < 65535
        primitives.append(dict(attributes=attr, indices=len(accessors), material=len(materials), mode=4))
        accessors.append(dict(bufferView=put(faces.astype("<u2" if short else "<u4").tobytes()),
                              count=faces.size, componentType=5123 if short else 5125, type="SCALAR"))
        materials.append(dict(pbrMetallicRoughness=pbr))

    # The second image, when present, is the physical layer schedule.
    samplers = [dict(wrapS=33071, wrapT=33071, minFilter=f, magFilter=f)
                for f in (9729, 9728)[:len(images)]]
    doc = dict(asset=dict(version="2.0"), scene=0, scenes=[dict(nodes=[0])],
               nodes=[dict(mesh=0)], meshes=[dict(primitives=primitives)],
               buffers=[dict(byteLength=len(data))], bufferViews=views, accessors=accessors,
               materials=materials, samplers=samplers, images=images,
               textures=[dict(source=i, sampler=i) for i in range(len(images))])
    meta = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode()
    meta += b" " * (-len(meta) % 4)
    return (struct.pack("<4sIII4s", b"glTF", 2, 28 + len(meta) + len(data), len(meta), b"JSON")
            + meta + struct.pack("<I4s", len(data), b"BIN\0") + data)


def _pack(parts: list[_Part], artwork: bytes | Image.Image, edge: int) -> bytes:
    if sum(len(part.faces) for part in parts) > MAX_TRIANGLES:
        raise ValueError("Library preview exceeds triangle budget")
    image = Image.open(io.BytesIO(artwork), formats=["PNG"]) if isinstance(artwork, bytes) else artwork
    # At most one 1600² artwork plus a 1 × 1024 strip, below the 4 Mi-pixel budget.
    for limit in dict.fromkeys(min(max(image.size), n) for n in (edge, 1024, 768, 512)):
        if max(image.size) > limit:
            scale = limit / max(image.size)
            size = tuple(max(1, round(d * scale)) for d in image.size)
            texture = _png(image.resize(size, Image.Resampling.NEAREST))
        else:
            texture = artwork if isinstance(artwork, bytes) else _png(image)
        blob = _encode([parts[0]._replace(color=texture), *parts[1:]])
        if len(blob) <= 3_000_000:
            break
    if len(blob) > MAX_BYTES:
        raise ValueError("Library preview exceeds byte budget")
    return blob


def _unit(vectors: np.ndarray) -> np.ndarray:
    return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


def _faceted(triangles: np.ndarray, color: str) -> _Part:
    """Share vertices only across matching positions and hard-edge normals."""
    a, b, c = triangles.transpose(1, 0, 2)
    cross = np.cross(b - a, c - a)
    norms = np.linalg.norm(cross, axis=1, keepdims=True)
    keep = norms[:, 0] > 1e-12
    if not np.any(keep):
        raise ValueError("Library preview contains no non-degenerate triangles")
    triangles = triangles[keep]
    normals = cross[keep] / norms[keep]
    rows = np.column_stack((triangles.reshape(-1, 3), normals.repeat(3, axis=0))).astype("<f4")
    _, ids, inverse = np.unique(rows.view("V24").ravel(), return_index=True, return_inverse=True)
    return _Part(rows[ids, :3], rows[ids, 3:], inverse.reshape(-1, 3), color=color)


def _shell(width: float, height: float, z: np.ndarray, backing: str, bands: list[dict] | None) -> list[_Part]:
    def axis(count: int) -> np.ndarray:
        # Interior samples are pixel centres. The outer ring extends to the physical boundary.
        if count == 2:
            return np.array([0., 1.])
        return np.r_[0., (np.arange(count - 2) + .5) / (count - 2), 1.]

    rows, cols = z.shape
    u, v = axis(cols), axis(rows)
    x, y = (u - .5) * width, (.5 - v) * height
    p = np.stack([*np.meshgrid(x, y), z], -1).reshape(-1, 3)
    dy, dx = np.gradient(z, y, x)
    normals = _unit(np.stack([-dx, -dy, np.ones_like(z)], -1).reshape(-1, 3))
    ids = np.arange(len(p)).reshape(rows, cols)
    a = ids[:-1, :-1].reshape(-1, 1)
    faces = np.vstack([a + [0, cols, 1], a + [1, cols, cols + 1]])
    parts = [_Part(p, normals, faces, np.stack(np.meshgrid(u, v), -1).reshape(-1, 2))]

    ring = np.r_[ids[:-1, 0], ids[-1, :-1], ids[:0:-1, -1], ids[0, :0:-1]]
    hi = p[ring]
    lo = hi.copy()
    lo[:, 2] = 0.
    hj, lj = np.roll(hi, -1, axis=0), np.roll(lo, -1, axis=0)
    walls = np.vstack([np.stack([hi, lo, lj], 1), np.stack([hi, lj, hj], 1)])
    bottom = np.stack([lj, lo, np.zeros_like(lo)], 1)
    if bands:
        h = _STRIP_HEIGHT
        top = max(b["end_z_mm"] for b in bands)
        if z.max() > top + 1e-5:
            raise ValueError("Layer schedule ends below the relief")
        strip = np.full((h, 1, 3), ImageColor.getrgb(backing), dtype=np.uint8)
        # PNG row zero is the highest Z. Sample the first and last texel centres.
        levels = np.linspace(top, 0, h)
        for band in bands:
            mask = (levels >= band["start_z_mm"]) & (levels <= band["end_z_mm"])
            strip[mask] = ImageColor.getrgb(band["color"])
        wall = _faceted(walls, backing)
        wall_v = .5 / h + (1 - 1 / h) * (1 - np.clip(wall.positions[:, 2] / top, 0, 1))
        parts.append(wall._replace(uv=np.column_stack((np.full(len(wall_v), .5), wall_v)),
                                   color=_png(Image.fromarray(strip))))
    else:
        bottom = np.vstack([walls, bottom])
    parts.append(_faceted(bottom, backing))
    return parts


def build_heightfield_preview_glb(
    width_mm: float, height_mm: float, z_mm: np.ndarray, color_png: bytes | Image.Image,
    backing_hex: str, z_bands: list[dict] | None = None,
) -> bytes:
    """Sample physical heights, never layer indices or optical colour values."""
    z = np.asarray(z_mm, dtype=np.float32)
    if not np.isfinite(z).all() or z.min() <= 0:
        raise ValueError("Relief needs a continuous solid backing")
    scale = min(1., np.sqrt(38_000 / z.size), 1024 / max(z.shape))
    size = tuple(max(1, round(n * scale)) for n in z.shape[::-1])
    z = np.pad(cv2.resize(z, size, interpolation=cv2.INTER_AREA), 1, mode="edge")
    return _pack(_shell(width_mm, height_mm, z, backing_hex, z_bands), color_png, 1024)


def build_flat_preview_glb(
    width_mm: float, height_mm: float, thickness_mm: float, color_png: bytes | Image.Image,
    backing_hex: str, footprint: shapely.Geometry | None = None,
) -> bytes:
    """Extrude a printable footprint in lower-left canvas coordinates, including holes."""
    if footprint is None or footprint.equals(footprint.envelope):
        x0, y0, x1, y1 = footprint.bounds if footprint is not None else (0, 0, width_mm, height_mm)
        parts = _shell(x1 - x0, y1 - y0, np.full((2, 2), thickness_mm), backing_hex, None)
        # A cropped rectangle can occupy only part of its source canvas.
        uv = parts[0].uv * [x1 - x0, y1 - y0] + [x0, height_mm - y1]
        parts[0] = parts[0]._replace(uv=uv / [width_mm, height_mm])
    else:
        footprint = footprint.simplify(0)
        if shapely.get_num_coordinates(footprint) > MAX_TRIANGLES:
            raise ValueError("Library preview exceeds triangle budget")
        mesh = trimesh.util.concatenate([
            trimesh.creation.extrude_polygon(poly, thickness_mm) for poly in shapely.get_parts(footprint)
        ])
        if not mesh.is_volume or len(mesh.faces) > MAX_TRIANGLES:
            raise ValueError("Invalid or oversize extruded preview")
        top = mesh.face_normals[:, 2] > .999999
        front = _faceted(mesh.triangles[top], backing_hex)
        uv = front.positions[:, :2] / [width_mm, -height_mm] + [0, 1]
        parts = [front._replace(uv=uv), _faceted(mesh.triangles[~top], backing_hex)]
    return _pack(parts, color_png, 1600)


def _surface_texture(image: Image.Image, footprint: SurfaceFootprint, backing: str) -> Image.Image:
    if "A" not in image.getbands():
        return image
    if max(image.size) > 1600:
        image = image.copy()
        image.thumbnail((1600, 1600), Image.Resampling.NEAREST)
    rgb = np.array(image.convert("RGB"))
    empty = np.asarray(image.getchannel("A")) == 0
    rgb[empty] = ImageColor.getrgb(backing)
    if empty.any() and footprint.hole_count:
        # Bleed pigment only at geometric holes. Blank artwork over solid base stays unpainted.
        holes = np.zeros(empty.shape, np.uint8)
        for ring in (hole for part in footprint.islands for hole in part.holes):
            uv = (np.asarray(ring) - footprint.bounds_min) / [footprint.bounds_width_mm, footprint.bounds_height_mm]
            uv[:, 1] = 1 - uv[:, 1]
            cv2.fillPoly(holes, [np.rint(uv * image.size).astype(np.int32)], 1)
        border = cv2.dilate(empty.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool) & ~empty
        if border.any():
            dist, labels = cv2.distanceTransformWithLabels(
                (~border).astype(np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
            bleed = empty & (cv2.dilate(holes, np.ones((5, 5), np.uint8)) > 0) & (dist <= 10)
            rgb[bleed] = rgb[border][labels[bleed] - 1]
    return Image.fromarray(rgb)


def build_surface_preview_glb(
    mesh: trimesh.Trimesh, footprint: SurfaceFootprint, artwork: Image.Image,
    backing_hex: str, transform: np.ndarray | None = None,
) -> bytes:
    """Reassign original triangles only when they cover exactly the exposed plane."""
    if len(mesh.faces) > MAX_TRIANGLES or not mesh.is_volume:
        raise ValueError("Preview needs a closed, lightweight base mesh")
    frame = footprint.frame
    local = mesh.vertices - frame.origin
    xy = local @ np.array([frame.u_axis, frame.v_axis]).T
    region = footprint.to_shapely()
    if footprint.face_indices:
        # A fitted patch can span a gently curved rim. Use its actual triangles
        # and still require the projected area to match the exposed footprint.
        top = np.zeros(len(mesh.faces), dtype=bool)
        top[list(footprint.face_indices)] = True
    else:
        top = (np.abs(local @ frame.normal)[mesh.faces] < 1e-4).all(1) & (mesh.face_normals @ frame.normal > .99999)
    centers = xy[mesh.faces[top]].mean(1)
    top[top] = shapely.contains_xy(region, *centers.T)
    projected = shapely.union_all(shapely.polygons(xy[mesh.faces[top]]))
    if not top.any() or region.symmetric_difference(projected).area > region.area * 1e-6:
        raise ValueError("Incomplete exposed plane match")

    verts, indices = np.unique(mesh.faces[top], return_inverse=True)
    uv = (xy[verts] - footprint.bounds_min) / [footprint.bounds_width_mm, footprint.bounds_height_mm]
    uv[:, 1] = 1 - uv[:, 1]
    if transform is not None:
        mesh = mesh.copy()
        mesh.apply_transform(transform)
    normals = np.zeros((len(verts), 3))
    np.add.at(normals, indices.reshape(-1), np.repeat(mesh.face_normals[top], 3, axis=0))
    front = _Part(mesh.vertices[verts], _unit(normals), indices.reshape(-1, 3), uv)
    texture = _surface_texture(artwork, footprint, backing_hex)
    return _pack([front, _faceted(mesh.triangles[~top], backing_hex)], texture, 1024)
