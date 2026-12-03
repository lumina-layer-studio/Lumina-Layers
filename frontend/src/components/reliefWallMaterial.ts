import * as THREE from "three";
import type { ReliefWallLayers } from "../api/reliefSidewall";

type Bounds = { minX: number; maxX: number; minY: number; maxY: number };
type Uniforms = Record<string, THREE.IUniform>;

export function createReliefWallAtlas(layers: ReliefWallLayers) {
  const texture = new THREE.DataArrayTexture(layers.rgba, layers.atlas_width, layers.atlas_height, layers.layer_count);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.needsUpdate = true;
  const indices = layers.cell_indices
    ? new THREE.DataTexture(layers.cell_indices, layers.grid_width, layers.grid_height, THREE.RedFormat)
    : null;
  if (indices) indices.needsUpdate = true;
  const [r, g, b] = layers.backing_rgba;
  const backing = new THREE.Color().setRGB(r / 255, g / 255, b / 255, THREE.SRGBColorSpace);
  const recipes = new Map(layers.recipe_colors?.map((color, index) => [color, index]));
  return {
    backing, recipes, indexed: indices !== null,
    uniforms: {
      wallFilaments: { value: texture }, wallIndices: { value: indices },
      wallGrid: { value: new THREE.Vector2(layers.grid_width, layers.grid_height) },
      wallBacking: { value: backing }, wallLayerHeight: { value: layers.layer_height_mm },
      wallOpticalHeight: { value: layers.optical_thickness_mm },
    },
    dispose() { texture.dispose(); indices?.dispose(); },
  };
}

export type ReliefWallAtlas = ReturnType<typeof createReliefWallAtlas>;

// Three can reuse a compiled program without another onBeforeCompile call.
// Keep its uniform references alive across atlas replacement and fallback.
const materialUniforms = new WeakMap<THREE.Material, Uniforms>();

/** Heightmap quads already own UVs and top Z. Native caps keep their GLB material. */
export function attachReliefWallShader(
  material: THREE.Material, atlas: ReliefWallAtlas, bounds?: Bounds,
): () => void {
  const uniforms = materialUniforms.get(material) ?? {};
  const parameters: Uniforms = { ...atlas.uniforms };
  if (bounds) parameters.wallBounds = { value: new THREE.Vector4(
    bounds.minX, bounds.minY, bounds.maxX - bounds.minX, bounds.maxY - bounds.minY,
  ) };
  for (const [name, uniform] of Object.entries(parameters)) {
    if (uniforms[name]) uniforms[name].value = uniform.value;
    else uniforms[name] = { value: uniform.value };
  }
  materialUniforms.set(material, uniforms);
  const originalCompile = material.onBeforeCompile;
  const originalKey = material.customProgramCacheKey;
  const key = originalKey.call(material);
  material.customProgramCacheKey = () => `${key}|filament-wall:${Boolean(bounds)}:${atlas.indexed}`;
  material.onBeforeCompile = (shader, renderer) => {
    originalCompile.call(material, shader, renderer);
    Object.assign(shader.uniforms, uniforms);
    const varyings = `varying float vWallDepth; varying vec2 vWallUv;
      ${bounds ? "varying vec3 vWallPosition; varying vec2 vWallNormal; varying float vWallRecipe;" : ""}`;
    shader.vertexShader = shader.vertexShader.replace("#include <common>", `#include <common>
      attribute float reliefTopZ;
      ${bounds ? "attribute float reliefRecipe; uniform vec4 wallBounds;" : ""}
      ${varyings}`).replace("#include <begin_vertex>", `#include <begin_vertex>
      // Local +Z points outward on both faces, including the negative-Z mirror.
      vWallDepth = (reliefTopZ - position.z) * length(modelMatrix[2].xyz);
      ${bounds ? `vWallPosition = position; vWallNormal = normal.xy; vWallRecipe = reliefRecipe;
        vWallUv = (position.xy - wallBounds.xy) / wallBounds.zw;` : "vWallUv = uv;"}`);
    shader.fragmentShader = shader.fragmentShader.replace("#include <common>", `#include <common>
      uniform highp sampler2DArray wallFilaments;
      ${atlas.indexed ? "uniform sampler2D wallIndices;" : ""}
      uniform vec2 wallGrid; uniform vec3 wallBacking;
      uniform float wallLayerHeight; uniform float wallOpticalHeight;
      ${varyings}`).replace("#include <color_fragment>", `#include <color_fragment>
      ${bounds ? "vec3 plane = normalize(cross(dFdx(vWallPosition), dFdy(vWallPosition))); if (abs(plane.z) < 0.5)" : ""}
      {
        vec2 uvCell = vWallUv;
        ${bounds ? "uvCell -= plane.xy * sign(dot(plane.xy, vWallNormal)) * 0.01 / wallGrid;" : ""}
        ivec2 cell = ivec2(clamp(floor(vec2(uvCell.x, 1.0 - uvCell.y) * wallGrid), vec2(0.0), wallGrid - 1.0));
        if (vWallDepth >= wallOpticalHeight) {
          diffuseColor.rgb = wallBacking;
        } else {
          ${atlas.indexed ? `int recipe = ${bounds ? "int(round(vWallRecipe))" : "-1"};
            if (recipe < 0) recipe = int(round(texelFetch(wallIndices, cell, 0).r * 255.0));
            if (recipe == 255) discard;
            cell = ivec2(recipe, 0);` : ""}
          int layer = clamp(int(floor(vWallDepth / wallLayerHeight)), 0, textureSize(wallFilaments, 0).z - 1);
          vec4 filament = texelFetch(wallFilaments, ivec3(cell, layer), 0);
          if (filament.a == 0.0) discard;
          diffuseColor.rgb = filament.rgb;
        }
      }`);
  };
  material.needsUpdate = true;
  return () => {
    material.onBeforeCompile = originalCompile;
    material.customProgramCacheKey = originalKey;
    uniforms.wallFilaments.value = null;
    uniforms.wallIndices.value = null;
    material.needsUpdate = true;
  };
}

/** Preserve exact contour recipes and per-segment tops on GLBs with baked palette ranges. */
export function attachContourWallLayers(
  mesh: THREE.Mesh, atlas: ReliefWallAtlas, bounds: Bounds, displayHex: string,
): () => void {
  const geometry = mesh.geometry;
  const positions = geometry.getAttribute("position");
  // Reuse uploaded buffers when changing a recipe or toggling relief.
  const attribute = (name: string): THREE.BufferAttribute => {
    const existing = geometry.getAttribute(name) as THREE.BufferAttribute | undefined;
    if (existing) return existing;
    const created = new THREE.BufferAttribute(new Float32Array(positions.count), 1);
    geometry.setAttribute(name, created);
    return created;
  };
  const tops = attribute("reliefTopZ");
  const recipes = attribute("reliefRecipe");
  const ranges = mesh.userData.height_segments;
  const segments: { vertex_start: number; vertex_count: number; display_hex: string }[] =
    Array.isArray(ranges) && ranges.length && !geometry.userData.luminaPaletteError
      ? ranges : [{ vertex_start: 0, vertex_count: positions.count, display_hex: displayHex }];
  for (const segment of segments) {
    const start = segment.vertex_start;
    const end = Math.min(start + segment.vertex_count, positions.count);
    let top = -Infinity;
    for (let i = start; i < end; i++) top = Math.max(top, positions.getZ(i));
    tops.array.fill(top, start, end);
    recipes.array.fill(atlas.recipes.get(segment.display_hex.toLowerCase()) ?? -1, start, end);
  }
  tops.needsUpdate = true;
  recipes.needsUpdate = true;
  const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
  const restores = materials.map((material) => attachReliefWallShader(material, atlas, bounds));
  return () => restores.forEach((restore) => restore());
}

export function tintReliefBacking(mesh: THREE.Mesh, color: THREE.Color): () => void {
  const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
  const originals = materials.flatMap((material) =>
    "color" in material && material.color instanceof THREE.Color
      ? [{ color: material.color, saved: material.color.clone() }] : []);
  originals.forEach((entry) => entry.color.copy(color));
  return () => originals.forEach((entry) => entry.color.copy(entry.saved));
}
