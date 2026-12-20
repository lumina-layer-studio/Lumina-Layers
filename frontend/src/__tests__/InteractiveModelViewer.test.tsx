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
  framePost: vi.fn(() => new Promise(() => {})),
}));
vi.mock("@react-three/drei", () => ({ useGLTF: () => ({ scene: fixture.scene }) }));
vi.mock("../api/client", async (original) => {
  const mod = await original<typeof import("../api/client")>();
  return {
    ...mod,
    default: {
      ...mod.default,
      post: (...args: unknown[]) => fixture.framePost(...args),
    },
  };
});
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
  fixture.framePost.mockClear();
  fixture.layers = null;
  vi.useRealTimers();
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

  it("sends outline-frame relief heights on the same quantized backing base as generation", () => {
    vi.useFakeTimers();
    fixture.scene = new THREE.Group();
    fixture.scene.add(body("color_e84c73", 8, 5, 0.2), body("backing_plate", 13, 9, 0.12));
    const view = render(
      <svg>
        <InteractiveModelViewer
          {...props}
          enableOutline={true}
          enableRelief={true}
          printingLayerHeightMm={0.1}
          colorLayerHeightMm={0.5}
          spacerThick={0.96}
          colorHeightMap={{ e84c73: 0.32 }}
        />
      </svg>,
    );
    vi.advanceTimersByTime(150);
    expect(fixture.framePost).toHaveBeenCalledTimes(1);
    const [endpoint, payload] = fixture.framePost.mock.calls[0] as unknown as [string, Record<string, unknown>];
    expect(endpoint).toBe("/convert/outline-frame/a");
    expect(payload.backing).toBe(1);
    expect(payload.heights).toEqual({ e84c73: 1.32 });

    fixture.framePost.mockClear();
    view.rerender(
      <svg>
        <InteractiveModelViewer
          {...props}
          enableOutline={true}
          enableRelief={true}
          printingLayerHeightMm={0.1}
          colorLayerHeightMm={0.5}
          spacerThick={0.96}
          heightmapReliefUrl="/hm.png"
          heightmapArtworkUrl="/art.png"
          heightmapReliefMaxHeightMm={0.32}
        />
      </svg>,
    );
    vi.advanceTimersByTime(150);
    expect(fixture.framePost).toHaveBeenCalledTimes(1);
    const [, heightmapPayload] = fixture.framePost.mock.calls[0] as unknown as [string, Record<string, unknown>];
    expect(heightmapPayload.backing).toBe(1);
    expect(heightmapPayload.heightmap_max).toBe(1.32);

    fixture.framePost.mockClear();
    view.rerender(
      <svg>
        <InteractiveModelViewer
          {...props}
          enableOutline={true}
          enableRelief={false}
          printingLayerHeightMm={0.1}
          colorLayerHeightMm={0.5}
          spacerThick={0.24}
        />
      </svg>,
    );
    vi.advanceTimersByTime(150);
    expect(fixture.framePost).toHaveBeenCalledTimes(1);
    const [, minPitch10Payload] = fixture.framePost.mock.calls[0] as unknown as [string, Record<string, unknown>];
    expect(minPitch10Payload.backing).toBe(0.2);

    fixture.framePost.mockClear();
    view.rerender(
      <svg>
        <InteractiveModelViewer
          {...props}
          enableOutline={true}
          enableRelief={false}
          printingLayerHeightMm={0.08}
          colorLayerHeightMm={0.4}
          spacerThick={0.2}
        />
      </svg>,
    );
    vi.advanceTimersByTime(150);
    expect(fixture.framePost).toHaveBeenCalledTimes(1);
    const [, minPitch08Payload] = fixture.framePost.mock.calls[0] as unknown as [string, Record<string, unknown>];
    expect(minPitch08Payload.backing).toBe(0.24);

    // Reverse pitch switch (0.10 -> 0.08) with clamped minimum backing (0.20 vs 0.24):
    // both color relief and heightmap relief must send the identical 0.56 mm absolute top.
    const reliefPayloads: Array<Record<string, unknown>> = [];
    for (const rawBacking of [0.2, 0.24]) {
      fixture.framePost.mockClear();
      view.rerender(
        <svg>
          <InteractiveModelViewer
            {...props}
            enableOutline={true}
            enableRelief={true}
            printingLayerHeightMm={0.08}
            colorLayerHeightMm={0.4}
            spacerThick={rawBacking}
            colorHeightMap={{ e84c73: 0.32 }}
          />
        </svg>,
      );
      vi.advanceTimersByTime(150);
      expect(fixture.framePost).toHaveBeenCalledTimes(1);
      const [, colorPayload] = fixture.framePost.mock.calls[0] as unknown as [string, Record<string, unknown>];
      expect(colorPayload.backing).toBe(0.24);
      expect((colorPayload.heights as Record<string, number>).e84c73).toBeCloseTo(0.56, 8);

      fixture.framePost.mockClear();
      view.rerender(
        <svg>
          <InteractiveModelViewer
            {...props}
            enableOutline={true}
            enableRelief={true}
            printingLayerHeightMm={0.08}
            colorLayerHeightMm={0.4}
            spacerThick={rawBacking}
            heightmapReliefUrl="/hm.png"
            heightmapArtworkUrl="/art.png"
            heightmapReliefMaxHeightMm={0.32}
          />
        </svg>,
      );
      vi.advanceTimersByTime(150);
      expect(fixture.framePost).toHaveBeenCalledTimes(1);
      const [, hmPayload] = fixture.framePost.mock.calls[0] as unknown as [string, Record<string, unknown>];
      expect(hmPayload.backing).toBe(0.24);
      expect(hmPayload.heightmap_max as number).toBeCloseTo(0.56, 8);
      reliefPayloads.push({ colorPayload, hmPayload });
    }
    expect(reliefPayloads[0]).toEqual(reliefPayloads[1]);
  });
});
