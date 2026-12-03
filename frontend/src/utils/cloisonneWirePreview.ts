import type * as THREE from "three";

const MATERIAL_LAYER_MESH_RE = /^color_[0-9a-fA-F]{6}_m\d+_l\d+$/;
const TOP_MATERIAL_LAYER_MESH_RE = /^color_[0-9a-fA-F]{6}_m\d+_l000$/;

export function selectVisibleCloisonneColorMeshes(
  colorMeshes: THREE.Mesh[],
): THREE.Mesh[] {
  const layeredMeshes = colorMeshes.filter((mesh) => MATERIAL_LAYER_MESH_RE.test(mesh.name));
  if (layeredMeshes.length === 0) {
    return colorMeshes;
  }
  const topLayerMeshes = layeredMeshes.filter((mesh) => TOP_MATERIAL_LAYER_MESH_RE.test(mesh.name));
  return topLayerMeshes.length > 0 ? topLayerMeshes : layeredMeshes;
}

export function sampleWireMapMask(pixels: ImageData, invert: boolean, grid: Int16Array,
  width: number, height: number, uvAt: (x: number, y: number) => [number, number]) {
  const mask = new Uint8Array(grid.length);
  for (let i = 0; i < grid.length; i++) {
    if (grid[i] < 0) continue;
    const x = i % width, y = Math.floor(i / width);
    if (x === 0 || y === 0 || x === width - 1 || y === height - 1 ||
        grid[i-1] < 0 || grid[i+1] < 0 || grid[i-width] < 0 || grid[i+width] < 0) {
      mask[i] = 1;
      continue;
    }
    const [u,v] = uvAt(x, y);
    if (u < 0 || u >= 1 || v < 0 || v >= 1) continue;
    const off = 4 * (Math.floor(v * pixels.height) * pixels.width + Math.floor(u * pixels.width));
    const data = pixels.data;
    const brightness = .299 * data[off] + .587 * data[off+1] + .114 * data[off+2];
    mask[i] = (invert ? brightness : 255 - brightness) * data[off+3] / 255 >= 128 ? 1 : 0;
  }
  return mask;
}
