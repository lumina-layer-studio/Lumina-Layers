import { describe, expect, it, vi } from "vitest";
import * as THREE from "three";
import { attachContourWallLayers, attachReliefWallShader, createReliefWallAtlas, tintReliefBacking } from "../components/reliefWallMaterial";
import type { ReliefWallLayers } from "../api/reliefSidewall";

const layers: ReliefWallLayers = {
  session_id: "a", editor_content_revision: 2, backing_rgba: [18, 52, 86, 255], backing_slot: 2,
  grid_width: 2, grid_height: 1, atlas_width: 1, atlas_height: 1, layer_count: 2,
  layer_height_mm: 0.2, optical_thickness_mm: 0.4, rgba: new Uint8Array([255, 0, 0, 255, 0, 0, 0, 0]),
  recipe_colors: ["c02163"], cell_indices: new Uint8Array([0, 0]),
};

function compile(material: THREE.Material) {
  const shader = { uniforms: {}, vertexShader: "#include <common>\n#include <begin_vertex>",
    fragmentShader: "#include <common>\n#include <color_fragment>" } as THREE.WebGLProgramParametersWithUniforms;
  material.onBeforeCompile(shader, {} as THREE.WebGLRenderer);
  return shader;
}

describe("physical wall material", () => {
  it("keeps vertex colours through clear, refreshes cached uniforms, and releases both textures", () => {
    const material = new THREE.MeshStandardMaterial({ vertexColors: true });
    const original = material.onBeforeCompile;
    const first = createReliefWallAtlas(layers);
    const restore = attachReliefWallShader(material, first);
    const compiled = compile(material);
    const texture = compiled.uniforms.wallFilaments.value as THREE.DataArrayTexture;
    expect(texture.colorSpace).toBe(THREE.SRGBColorSpace);
    expect(texture.magFilter).toBe(THREE.NearestFilter);
    const releasePixels = vi.spyOn(texture, "dispose");
    const releaseIndices = vi.spyOn(first.uniforms.wallIndices.value!, "dispose");
    restore();
    first.dispose();
    expect(releasePixels).toHaveBeenCalledOnce();
    expect(releaseIndices).toHaveBeenCalledOnce();
    expect(material.onBeforeCompile).toBe(original);
    expect(material.vertexColors).toBe(true);
    const second = createReliefWallAtlas({ ...layers, backing_rgba: [255, 64, 0, 255] });
    const clear = attachReliefWallShader(material, second);
    expect(compiled.uniforms.wallFilaments.value).toBe(second.uniforms.wallFilaments.value);
    expect(compiled.uniforms.wallBacking.value.getHexString()).toBe("ff4000");
    clear();
    second.dispose();
    material.dispose();
  });

  it("retains each bent native segment's own top and exact recipe address", () => {
    const geom = new THREE.BufferGeometry();
    geom.setAttribute("position", new THREE.Float32BufferAttribute([0,0,0, 0,0,14, 1,0,0, 1,0,2], 3));
    const mesh = new THREE.Mesh(geom, new THREE.MeshBasicMaterial());
    mesh.userData.height_segments = [
      { vertex_start: 0, vertex_count: 2, display_hex: "c02163" },
      { vertex_start: 2, vertex_count: 2, display_hex: "ffffff" },
    ];
    const atlas = createReliefWallAtlas(layers);
    const restore = attachContourWallLayers(mesh, atlas, { minX: 0, maxX: 2, minY: 0, maxY: 1 }, "");
    expect(Array.from(geom.getAttribute("reliefTopZ").array)).toEqual([14, 14, 2, 2]);
    expect(Array.from(geom.getAttribute("reliefRecipe").array)).toEqual([0, 0, -1, -1]);
    expect(mesh.material.color.getHexString()).toBe("ffffff");
    restore();
    atlas.dispose();
    geom.dispose();
    mesh.material.dispose();
  });

  it("restores each original backing tint and leaves the native geometry and scale intact", () => {
    const first = new THREE.MeshLambertMaterial({ color: "#203040" });
    const second = new THREE.MeshLambertMaterial({ color: "#c4ac92" });
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(8, 6, 0.2), [first, second]);
    mesh.scale.z = 15;
    const before = new THREE.Box3().setFromObject(mesh);
    const clear = tintReliefBacking(mesh, new THREE.Color("#79d8a4"));
    expect(first.color.getHexString()).toBe("79d8a4");
    clear();
    expect(first.color.getHexString()).toBe("203040");
    expect(second.color.getHexString()).toBe("c4ac92");
    expect(new THREE.Box3().setFromObject(mesh)).toEqual(before);
    mesh.geometry.dispose();
    first.dispose();
    second.dispose();
  });
});
