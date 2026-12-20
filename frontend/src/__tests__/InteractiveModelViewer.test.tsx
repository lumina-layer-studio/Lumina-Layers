import { cleanup, render } from "@testing-library/react";
import * as THREE from "three";
import { afterEach, describe, expect, it, vi } from "vitest";
import InteractiveModelViewer from "../components/InteractiveModelViewer";
import type { ReliefWallLayers } from "../api/reliefSidewall";

const fixture = vi.hoisted(() => ({
  scene: null as THREE.Group | null,
  meshes: new Map<string, THREE.Mesh>(),
  requested: vi.fn(),
  layers: null as ReliefWallLayers | null,
}));
vi.mock("@react-three/drei", () => ({ useGLTF: () => ({ scene: fixture.scene }) }));
vi.mock("../utils/threeDisposal", async (original) => {
  const helpers = await original<typeof import("../utils/threeDisposal")>();
  return { ...helpers, cloneObjectTreeWithOwnedResources(root: THREE.Object3D) {
    const clone = helpers.cloneObjectTreeWithOwnedResources(root);
    clone.traverse((object) => { if (object instanceof THREE.Mesh) fixture.meshes.set(object.name, object); });
    return clone;
  } };
});
vi.mock("../stores/converter/useReliefWallLayers", () => ({
  useReliefWallLayers(id: string | null) {
    fixture.requested(id);
    return id ? fixture.layers : null;
  },
}));
vi.mock("../components/useGltfCacheLifecycle", () => ({ useGltfCacheLifecycle: vi.fn() }));
vi.mock("../utils/clientLog", async (original) => ({
  ...await original<typeof import("../utils/clientLog")>(), postClientLog: vi.fn(),
}));

function body(name: string, w: number, h: number, depth: number) {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, depth).translate(0, 0, depth/2),
    new THREE.MeshStandardMaterial({ color: "#e84c73" }));
  mesh.name = name;
  return mesh;
}
const props = { url: "/quick.glb", sourceRole: "quick-preview" as const, colorRemapMap: {},
  colorHeightMap: { e84c73: 14 }, baseHeight: 1.2, enableRelief: true, sidewallSessionId: "a" };
const atlas: ReliefWallLayers = {
  session_id: "a", editor_content_revision: 0, grid_width: 1, grid_height: 1,
  atlas_width: 1, atlas_height: 1, layer_count: 1, layer_height_mm: 0.2, optical_thickness_mm: 0.2,
  rgba: Uint8Array.of(16, 25, 48, 255), backing_slot: 1, backing_rgba: [24, 52, 75, 255],
};
afterEach(() => {
  cleanup();
  fixture.meshes.clear();
  fixture.requested.mockClear();
  fixture.layers = null;
});

describe("sidewall integration", () => {
  it("keeps an independent native backing footprint at full thickness and restores it on clear", () => {
    fixture.scene = new THREE.Group();
    fixture.scene.add(body("color_e84c73", 8, 5, 0.2), body("backing_plate", 13, 9, 0.12));
    fixture.layers = atlas;
    const show = (spacer: number, id: string | null) => <svg>
      <InteractiveModelViewer {...props} baseHeight={spacer} spacerThick={spacer} sidewallSessionId={id}/>
    </svg>;
    const hook = render(show(0.24, "a"));
    const backing = fixture.meshes.get("backing_plate")!;
    const shell = fixture.meshes.get("color_e84c73")!;
    for (const spacer of [0.24, 3.2]) {
      hook.rerender(show(spacer, "a"));
      const plate = new THREE.Box3().setFromObject(backing);
      const wall = new THREE.Box3().setFromObject(shell);
      expect(plate.max.z - plate.min.z).toBeCloseTo(spacer, 6);
      expect(plate.max.x - wall.max.x).toBeCloseTo(2.5);
      expect(plate.max.z).toBeCloseTo(wall.min.z, 6);
      expect((backing.material as THREE.MeshLambertMaterial).color.getHexString()).toBe("18344b");
    }
    hook.rerender(show(3.2, null));
    expect((backing.material as THREE.MeshLambertMaterial).color.getHexString()).toBe("f5f5f5");
    expect((shell.material as THREE.Material).customProgramCacheKey()).not.toContain("filament-wall");
    expect(new THREE.Box3().setFromObject(shell).min.z).toBeCloseTo(3.2, 6);
    hook.rerender(show(0, null));
    const wallWithoutBacking = new THREE.Box3().setFromObject(shell);
    expect(wallWithoutBacking.min.z).toBeCloseTo(0, 6);
    expect(wallWithoutBacking.max.z).toBeCloseTo(14, 6);
  });

  it("places an imported double-sided model on the effective material grid", () => {
    fixture.scene = new THREE.Group();
    fixture.scene.add(body("color_e84c73", 8, 5, 0.2), body("backing_plate", 13, 9, 0.12));
    render(<svg><InteractiveModelViewer {...props} enableRelief={false} sidewallSessionId={null}
      structureMode="Double-sided" printingLayerHeightMm={0.1} colorLayerHeightMm={0.5}
      spacerThick={0.96} /></svg>);
    const board = new THREE.Box3().setFromObject(fixture.meshes.get("backing_plate")!);
    const front = new THREE.Box3().setFromObject(fixture.meshes.get("color_e84c73")!);
    expect(board.max.z).toBeCloseTo(1, 6);
    expect(front.min.z).toBeCloseTo(1, 2);
    expect(front.max.z).toBeCloseTo(1.5, 2);
  });

  it("leaves physical flat slices and a finished model under GLB ownership", () => {
    fixture.scene = new THREE.Group();
    fixture.scene.add(body("color_ff3344_m001_l000", 10, 6, 0.2), body("color_aabbcc_m002_l001", 10, 6, 0.2));
    fixture.layers = atlas;
    const hook = render(<svg><InteractiveModelViewer {...props} enableRelief={false}/></svg>);
    expect(fixture.requested).toHaveBeenLastCalledWith(null);
    const physical = fixture.meshes.get("color_aabbcc_m002_l001")!;
    expect(physical.visible).toBe(true);
    hook.rerender(<svg><InteractiveModelViewer {...props}/></svg>);
    expect(fixture.requested).toHaveBeenLastCalledWith("a");
    expect(physical.visible).toBe(false);
    expect((physical.material as THREE.Material).customProgramCacheKey()).not.toContain("filament-wall");
    hook.rerender(<svg><InteractiveModelViewer {...props} sourceRole="generated" url="/finished.glb"/></svg>);
    expect(fixture.requested).toHaveBeenLastCalledWith(null);
    expect(fixture.meshes.get("color_aabbcc_m002_l001")!.visible).toBe(true);
  });
});
