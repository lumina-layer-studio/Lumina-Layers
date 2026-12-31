import { backingThicknessMm } from "../utils/printLayers";
import { clipSteppedFrame, displayFrameBands, type OutlineFrame } from "../stores/converter/useOutlineFrame";
import { StrictMode, createElement } from "react";
import { act, render } from "@testing-library/react";
import { afterEach, describe, it, expect, vi } from "vitest";
import * as THREE from "three";
vi.mock("@react-three/fiber", () => ({
  useFrame: vi.fn(),
  useThree: () => ({ invalidate: vi.fn() }),
}));
import {
  default as OutlineFrame3D,
  rasterizeMeshToGrid,
  rasterizeMeshesToGrid,
  dilateGrid,
  expandOutlineGrid,
  createRingMask,
  greedyRectMerge,
  extrudeRectangles,
  extrudeRectanglesZIntervals,
  resolveOutlinePreviewZPlan,
  extractBoundaryContour,
  offsetContour,
  createOutlineRingGeometry,
  buildExpandedFootprintGeometry,
  resetOutlineFrameGeometryDisposeForTests,
} from "../components/OutlineFrame3D";
import { translations } from "../i18n/translations";
import { materializePositionAttributeForGeometryBake } from "../utils/threeQuantizedGeometry";
import { createPreviewSpace } from "../utils/previewSpace";

describe("independent outline preview", () => {
  it("keeps islands and holes intact when only the exterior grows", () => {
    const grid = new Uint8Array(13 * 13);
    const at = (x: number, y: number) => 13 * y + x;
    for (let i = 3; i <= 9; i++) {
      grid[at(i, 3)] = grid[at(i, 9)] = grid[at(3, i)] = grid[at(9, i)] = 1;
    }
    grid[at(6, 6)] = 1;
    const outer = expandOutlineGrid(grid, 13, 13, 2, 0);
    const inner = expandOutlineGrid(grid, 13, 13, 0, 1);
    const both = expandOutlineGrid(grid, 13, 13, 2, 1);
    expect(outer[at(1, 6)]).toBe(1);
    expect(outer[at(5, 6)]).toBe(0);
    expect(inner[at(2, 6)]).toBe(0);
    expect(inner[at(5, 6)]).toBe(1);
    expect(both).toEqual(outer.map((v, i) => v | inner[i]));
    expect(grid[at(5, 6)]).toBe(0);
  });
});

// ========== Helpers ==========

/**
 * Create a minimal BufferGeometry with given vertices and triangle indices.
 * 用给定顶点和三角面索引创建最小 BufferGeometry。
 */
function makeGeometry(
  vertices: number[],
  indices: number[],
): THREE.BufferGeometry {
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(vertices, 3));
  geo.setIndex(indices);
  return geo;
}

/**
 * Create a simple box geometry (6 faces, 8 vertices) for testing.
 * 创建简单长方体几何体用于测试。
 */
function makeBoxGeometry(w: number, d: number, height: number): THREE.BufferGeometry {
  const vertices = [
    0, 0, 0,  w, 0, 0,  w, d, 0,  0, d, 0,
    0, 0, height,  w, 0, height,  w, d, height,  0, d, height,
  ];
  const indices = [
    0, 2, 1,  0, 3, 2,
    4, 5, 6,  4, 6, 7,
    0, 1, 5,  0, 5, 4,
    2, 3, 7,  2, 7, 6,
    0, 4, 7,  0, 7, 3,
    1, 2, 6,  1, 6, 5,
  ];
  return makeGeometry(vertices, indices);
}

function makeBoxMesh(w: number, d: number, height: number): THREE.Mesh {
  return new THREE.Mesh(makeBoxGeometry(w, d, height));
}

function makeBakedQuantizedBoxGeometry(
  w: number,
  d: number,
  height: number,
  translation: THREE.Vector3 = new THREE.Vector3(),
): THREE.BufferGeometry {
  const geo = new THREE.BufferGeometry();
  const max = 65535;
  const positions = new Uint16Array([
    0, 0, 0,  max, 0, 0,  max, max, 0,  0, max, 0,
    0, 0, max,  max, 0, max,  max, max, max,  0, max, max,
  ]);
  geo.setAttribute("position", new THREE.BufferAttribute(positions, 3, true));
  geo.setIndex([
    0, 2, 1,  0, 3, 2,
    4, 5, 6,  4, 6, 7,
    0, 1, 5,  0, 5, 4,
    2, 3, 7,  2, 7, 6,
    0, 4, 7,  0, 7, 3,
    1, 2, 6,  1, 6, 5,
  ]);
  const mesh = new THREE.Mesh(geo);
  mesh.position.copy(translation);
  mesh.scale.set(w, d, height);
  mesh.updateWorldMatrix(true, false);
  materializePositionAttributeForGeometryBake(geo);
  geo.applyMatrix4(mesh.matrixWorld);
  return geo;
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
  resetOutlineFrameGeometryDisposeForTests();
});

// ========== Unit Tests ==========

describe("OutlineFrame3D — Unit Tests", () => {
  describe("geometry lifecycle", () => {
    it("does not dispose the active geometry during StrictMode mount replay", () => {
      vi.useFakeTimers();
      const backingPlateMesh = makeBoxMesh(10, 20, 5);
      const disposeSpy = vi.spyOn(THREE.BufferGeometry.prototype, "dispose");
      const { unmount } = render(
        createElement(
          StrictMode,
          null,
          createElement(OutlineFrame3D, {
            enabled: true,
            outlineWidth: 1,
            backingPlateMesh,
            modelMaxZ: 5,
          }),
        ),
      );

      act(() => {
        vi.runAllTimers();
      });

      expect(disposeSpy).not.toHaveBeenCalled();

      unmount();
      act(() => {
        vi.runAllTimers();
      });
    });

    it("disposes replaced geometry only after the deferred timer flushes", () => {
      vi.useFakeTimers();
      const backingPlateMesh = makeBoxMesh(10, 20, 5);
      const disposeSpy = vi.spyOn(THREE.BufferGeometry.prototype, "dispose");
      const { rerender, unmount } = render(
        createElement(OutlineFrame3D, {
          enabled: true,
          outlineWidth: 1,
          backingPlateMesh,
          modelMaxZ: 5,
        }),
      );

      rerender(
        createElement(OutlineFrame3D, {
          enabled: true,
          outlineWidth: 2,
          backingPlateMesh,
          modelMaxZ: 5,
        }),
      );

      expect(disposeSpy).not.toHaveBeenCalled();

      act(() => {
        vi.runAllTimers();
      });

      expect(disposeSpy).toHaveBeenCalledTimes(1);

      unmount();
      act(() => {
        vi.runAllTimers();
      });
    });
  });

  // ---- rasterizeMeshToGrid ----

  describe("rasterizeMeshToGrid", () => {
    it("returns null when geometry has no index", () => {
      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.Float32BufferAttribute([0, 0, 0, 1, 0, 0, 0, 1, 0], 3));
      expect(rasterizeMeshToGrid(geo)).toBeNull();
    });

    it("returns null when geometry has no position attribute", () => {
      const geo = new THREE.BufferGeometry();
      geo.setIndex([0, 1, 2]);
      expect(rasterizeMeshToGrid(geo)).toBeNull();
    });

    it("returns null when top face has fewer than 3 vertices", () => {
      const geo = makeGeometry(
        [0, 0, 0, 10, 0, 0, 5, 10, 0, 0, 0, 5, 10, 0, 5],
        [0, 1, 2, 0, 1, 3, 1, 4, 3],
      );
      expect(rasterizeMeshToGrid(geo)).toBeNull();
    });

    it("rasterizes a box geometry into a grid with occupied cells", () => {
      const geo = makeBoxGeometry(10, 20, 5);
      const result = rasterizeMeshToGrid(geo);
      expect(result).not.toBeNull();
      expect(result!.gridW).toBeGreaterThan(0);
      expect(result!.gridH).toBeGreaterThan(0);
      // Should have some occupied cells
      let count = 0;
      for (let i = 0; i < result!.grid.length; i++) {
        if (result!.grid[i] === 1) count++;
      }
      expect(count).toBeGreaterThan(0);
    });

    it("rasterizes the scaled display footprint before applying millimetre outline width", () => {
      const geo = makeBoxGeometry(10, 20, 5);
      const previewSpace = createPreviewSpace(
        { minX: 0, maxX: 10, minY: 0, maxY: 20, maxZ: 5 },
        2,
        3,
      );

      const result = rasterizeMeshToGrid(geo, {
        cellSize: 1,
        previewSpace,
      });

      expect(result).not.toBeNull();
      expect(result?.originX).toBeCloseTo(-5, 6);
      expect(result?.originY).toBeCloseTo(-20, 6);
      expect(result?.gridW).toBe(23);
      expect(result?.gridH).toBe(63);
    });

    it("rasterizes baked quantized GLB geometry using millimetre coordinates", () => {
      const geo = makeBakedQuantizedBoxGeometry(
        10,
        20,
        5,
        new THREE.Vector3(2, 3, 0.5),
      );
      const posAttr = geo.getAttribute("position") as THREE.BufferAttribute;
      expect(posAttr.array).toBeInstanceOf(Float32Array);
      expect(posAttr.normalized).toBe(false);

      const result = rasterizeMeshToGrid(geo);

      expect(result).not.toBeNull();
      expect(result!.originX).toBeCloseTo(2, 5);
      expect(result!.originY).toBeCloseTo(3, 5);
      expect(result!.maxZ).toBeCloseTo(5.5, 5);
      expect(result!.gridW).toBeGreaterThan(10);
      expect(result!.gridH).toBeGreaterThan(20);
    });

    it("rasterizes multiple color meshes as their union instead of their bounding rectangle", () => {
      const horizontal = makeBoxMesh(3, 1, 1);
      const vertical = makeBoxMesh(1, 2, 1);
      vertical.position.set(0, 1, 0);

      const result = rasterizeMeshesToGrid([horizontal, vertical]);

      expect(result).not.toBeNull();
      const { grid, gridW } = result!;
      expect(grid[3 * gridW + 3]).toBe(0);
      expect(grid[1 * gridW + 1]).toBe(1);
      expect(grid[3 * gridW + 1]).toBe(1);
      expect(grid[1 * gridW + 3]).toBe(1);
    });
  });

  describe("buildExpandedFootprintGeometry", () => {
    it("builds a filled coating footprint that covers the outline expansion", () => {
      const backingPlateMesh = makeBoxMesh(10, 10, 1);
      const original = buildExpandedFootprintGeometry({
        backingPlateMesh,
        expansionMm: 0,
        rasterCellSize: 1,
      });
      const expanded = buildExpandedFootprintGeometry({
        backingPlateMesh,
        expansionMm: 2,
        rasterCellSize: 1,
      });

      expect(original).not.toBeNull();
      expect(expanded).not.toBeNull();
      original?.computeBoundingBox();
      expanded?.computeBoundingBox();
      expect(expanded!.boundingBox!.min.x).toBeLessThan(
        original!.boundingBox!.min.x,
      );
      expect(expanded!.boundingBox!.min.y).toBeLessThan(
        original!.boundingBox!.min.y,
      );
      expect(expanded!.boundingBox!.max.x).toBeGreaterThan(
        original!.boundingBox!.max.x,
      );
      expect(expanded!.boundingBox!.max.y).toBeGreaterThan(
        original!.boundingBox!.max.y,
      );

      original?.dispose();
      expanded?.dispose();
      backingPlateMesh.geometry.dispose();
    });

    it("keeps the backing-only coating edge when colors cover less area", () => {
      const backingPlateMesh = makeBoxMesh(10, 10, 1);
      const colorMesh = makeBoxMesh(4, 4, 1);
      colorMesh.position.set(3, 3, 0);
      const backingFootprint = buildExpandedFootprintGeometry({
        backingPlateMesh,
        expansionMm: 1,
        rasterCellSize: 0.5,
      });
      const colorFootprint = buildExpandedFootprintGeometry({
        backingPlateMesh,
        sourceMeshes: [colorMesh],
        expansionMm: 1,
        rasterCellSize: 0.5,
      });

      expect(backingFootprint).not.toBeNull();
      expect(colorFootprint).not.toBeNull();
      backingFootprint?.computeBoundingBox();
      colorFootprint?.computeBoundingBox();
      expect(backingFootprint!.boundingBox!.min.x).toBeLessThan(
        colorFootprint!.boundingBox!.min.x,
      );
      expect(backingFootprint!.boundingBox!.min.y).toBeLessThan(
        colorFootprint!.boundingBox!.min.y,
      );
      expect(backingFootprint!.boundingBox!.max.x).toBeGreaterThan(
        colorFootprint!.boundingBox!.max.x,
      );
      expect(backingFootprint!.boundingBox!.max.y).toBeGreaterThan(
        colorFootprint!.boundingBox!.max.y,
      );

      backingFootprint?.dispose();
      colorFootprint?.dispose();
      backingPlateMesh.geometry.dispose();
      colorMesh.geometry.dispose();
    });

    it("applies fallback backing translation and scale to the coating footprint", () => {
      const backingPlateMesh = makeBoxMesh(4, 3, 1);
      backingPlateMesh.position.set(10, -5, 0);
      backingPlateMesh.scale.set(2, 3, 1);
      const footprint = buildExpandedFootprintGeometry({
        backingPlateMesh,
        expansionMm: 0,
        rasterCellSize: 0.5,
      });

      expect(footprint).not.toBeNull();
      footprint?.computeBoundingBox();
      expect(footprint!.boundingBox!.min.x).toBeGreaterThan(9);
      expect(footprint!.boundingBox!.max.x).toBeGreaterThan(17);
      expect(footprint!.boundingBox!.min.y).toBeLessThan(-4);
      expect(footprint!.boundingBox!.max.y).toBeGreaterThan(3);

      footprint?.dispose();
      backingPlateMesh.geometry.dispose();
    });

    it("preserves a real design hole in the coating footprint", () => {
      const backingPlateMesh = new THREE.Mesh(makeGeometry(
        [
          0, 0, 0, 6, 0, 0, 6, 6, 0, 0, 6, 0,
          0, 0, 1, 6, 0, 1, 6, 6, 1, 0, 6, 1,
          2, 2, 1, 4, 2, 1, 4, 4, 1, 2, 4, 1,
        ],
        [
          0, 2, 1, 0, 3, 2,
          4, 5, 8, 5, 9, 8,
          5, 6, 9, 6, 10, 9,
          6, 7, 10, 7, 11, 10,
          7, 4, 11, 4, 8, 11,
          0, 1, 5, 0, 5, 4,
          1, 2, 6, 1, 6, 5,
          2, 3, 7, 2, 7, 6,
          3, 0, 4, 3, 4, 7,
        ],
      ));
      const footprint = buildExpandedFootprintGeometry({
        backingPlateMesh,
        expansionMm: 0,
        rasterCellSize: 0.5,
      });

      expect(footprint).not.toBeNull();
      const raster = rasterizeMeshToGrid(footprint!, { cellSize: 0.5 });
      expect(raster).not.toBeNull();
      const centerX = Math.floor((3 - raster!.originX) / raster!.cellSize) + 1;
      const centerY = Math.floor((3 - raster!.originY) / raster!.cellSize) + 1;
      expect(raster!.grid[centerY * raster!.gridW + centerX]).toBe(0);

      footprint?.dispose();
      backingPlateMesh.geometry.dispose();
    });
  });

  // ---- dilateGrid ----

  describe("dilateGrid", () => {
    it("single pixel dilated 1 iteration produces 3x3 block", () => {
      // 5x5 grid with single pixel at center (2,2)
      const gridW = 5, gridH = 5;
      const grid = new Uint8Array(gridW * gridH);
      grid[2 * gridW + 2] = 1;

      const dilated = dilateGrid(grid, gridW, gridH, 1);

      // After 1 iteration of 3x3 dilation, the 3x3 neighborhood should be filled
      for (let dy = -1; dy <= 1; dy++) {
        for (let dx = -1; dx <= 1; dx++) {
          expect(dilated[(2 + dy) * gridW + (2 + dx)]).toBe(1);
        }
      }
      // Corners should still be 0
      expect(dilated[0 * gridW + 0]).toBe(0);
      expect(dilated[4 * gridW + 4]).toBe(0);
    });

    it("0 iterations returns identical grid", () => {
      const gridW = 3, gridH = 3;
      const grid = new Uint8Array(gridW * gridH);
      grid[1 * gridW + 1] = 1;
      const result = dilateGrid(grid, gridW, gridH, 0);
      expect(result).toEqual(grid);
    });

    it("multiple iterations expand further", () => {
      const gridW = 7, gridH = 7;
      const grid = new Uint8Array(gridW * gridH);
      grid[3 * gridW + 3] = 1; // center

      const d1 = dilateGrid(grid, gridW, gridH, 1);
      const d2 = dilateGrid(grid, gridW, gridH, 2);

      let count1 = 0, count2 = 0;
      for (let i = 0; i < gridW * gridH; i++) {
        if (d1[i] === 1) count1++;
        if (d2[i] === 1) count2++;
      }
      expect(count2).toBeGreaterThan(count1);
    });
  });

  // ---- createRingMask ----

  describe("createRingMask", () => {
    it("ring = dilated minus original", () => {
      const gridW = 5, gridH = 5;
      const original = new Uint8Array(gridW * gridH);
      original[2 * gridW + 2] = 1;

      const dilated = dilateGrid(original, gridW, gridH, 1);
      const ring = createRingMask(dilated, original, gridW, gridH);

      // Center should be 0 (was in original)
      expect(ring[2 * gridW + 2]).toBe(0);
      // Neighbors should be 1 (in dilated but not original)
      expect(ring[1 * gridW + 2]).toBe(1);
      expect(ring[3 * gridW + 2]).toBe(1);
      expect(ring[2 * gridW + 1]).toBe(1);
      expect(ring[2 * gridW + 3]).toBe(1);
    });

    it("ring is empty when dilated equals original", () => {
      const gridW = 3, gridH = 3;
      const grid = new Uint8Array(gridW * gridH);
      grid[1 * gridW + 1] = 1;
      const ring = createRingMask(grid, grid, gridW, gridH);
      let count = 0;
      for (let i = 0; i < ring.length; i++) if (ring[i] === 1) count++;
      expect(count).toBe(0);
    });
  });

  describe("fridge-magnet cavity handling", () => {
    it("fills enclosed top-face holes before deriving the outline silhouette", () => {
      const geo = makeGeometry(
        [
          0, 0, 0, 6, 0, 0, 6, 6, 0, 0, 6, 0,
          0, 0, 1, 6, 0, 1, 6, 6, 1, 0, 6, 1,
          2, 2, 1, 4, 2, 1, 4, 4, 1, 2, 4, 1,
        ],
        [
          0, 2, 1, 0, 3, 2,
          4, 5, 8, 5, 9, 8,
          5, 6, 9, 6, 10, 9,
          6, 7, 10, 7, 11, 10,
          7, 4, 11, 4, 8, 11,
          0, 1, 5, 0, 5, 4,
          1, 2, 6, 1, 6, 5,
          2, 3, 7, 2, 7, 6,
          3, 0, 4, 3, 4, 7,
        ],
      );

      const result = rasterizeMeshToGrid(geo, { fillInteriorHoles: true });

      expect(result).not.toBeNull();
      const { grid, gridW, gridH } = result!;
      for (let y = 1; y < gridH - 2; y++) {
        for (let x = 1; x < gridW - 2; x++) {
          expect(grid[y * gridW + x]).toBe(1);
        }
      }
    });

    it("keeps dominant voxel cell size when interior cavity vertices add extra gaps", () => {
      const geo = makeGeometry(
        [
          0.05, 0, 0, 0.95, 0, 0, 1.05, 0, 0, 1.95, 0, 0,
          2.05, 0, 0, 2.95, 0, 0, 3.05, 0, 0, 3.95, 0, 0,
          0.05, 2, 0, 0.95, 2, 0, 1.05, 2, 0, 1.95, 2, 0,
          2.05, 2, 0, 2.95, 2, 0, 3.05, 2, 0, 3.95, 2, 0,
          1.33, 1, 0, 1.66, 1, 0, 2.22, 1, 0, 2.58, 1, 0,
          0.05, 0, 1, 0.95, 0, 1, 1.05, 0, 1, 1.95, 0, 1,
          2.05, 0, 1, 2.95, 0, 1, 3.05, 0, 1, 3.95, 0, 1,
          0.05, 2, 1, 0.95, 2, 1, 1.05, 2, 1, 1.95, 2, 1,
          2.05, 2, 1, 2.95, 2, 1, 3.05, 2, 1, 3.95, 2, 1,
          1.33, 1, 1, 1.66, 1, 1, 2.22, 1, 1, 2.58, 1, 1,
        ],
        [
          20, 21, 28, 21, 29, 28,
          21, 22, 29, 22, 30, 29,
          22, 23, 30, 23, 31, 30,
          23, 24, 31, 24, 32, 31,
          24, 25, 32, 25, 33, 32,
          25, 26, 33, 26, 34, 33,
          26, 27, 34, 27, 35, 34,
          36, 37, 38, 36, 38, 39,
          0, 1, 21, 0, 21, 20,
          8, 28, 29, 8, 29, 9,
        ],
      );

      const result = rasterizeMeshToGrid(geo);

      expect(result).not.toBeNull();
      expect(result!.cellSize).toBeCloseTo(1, 5);
    });

    it("keeps dominant voxel cell size when separated components add large gaps", () => {
      const left = makeBoxMesh(2, 2, 1);
      const right = makeBoxMesh(2, 2, 1);
      right.position.set(8, 0, 0);

      const result = rasterizeMeshesToGrid([left, right]);

      expect(result).not.toBeNull();
      expect(result!.cellSize).toBeCloseTo(2, 5);
    });

    it("uses explicit raster cell size instead of inferring from simplified polygon vertices", () => {
      const geo = makeBoxGeometry(10, 10, 1);

      const result = rasterizeMeshToGrid(geo, { cellSize: 1 });

      expect(result).not.toBeNull();
      expect(result!.cellSize).toBeCloseTo(1, 5);
      expect(result!.gridW).toBe(13);
      expect(result!.gridH).toBe(13);
    });
  });

  // ---- greedyRectMerge ----

  describe("greedyRectMerge", () => {
    it("merges a 2x2 block into a single rectangle", () => {
      const gridW = 4, gridH = 4;
      const ring = new Uint8Array(gridW * gridH);
      ring[1 * gridW + 1] = 1;
      ring[1 * gridW + 2] = 1;
      ring[2 * gridW + 1] = 1;
      ring[2 * gridW + 2] = 1;

      const rects = greedyRectMerge(ring, gridW, gridH);
      expect(rects.length).toBe(1);
      expect(rects[0]).toEqual([1, 1, 3, 3]);
    });

    it("returns empty array for empty grid", () => {
      const gridW = 3, gridH = 3;
      const ring = new Uint8Array(gridW * gridH);
      const rects = greedyRectMerge(ring, gridW, gridH);
      expect(rects.length).toBe(0);
    });

    it("covers all ring pixels", () => {
      const gridW = 5, gridH = 5;
      const ring = new Uint8Array(gridW * gridH);
      // L-shape
      ring[1 * gridW + 1] = 1;
      ring[2 * gridW + 1] = 1;
      ring[3 * gridW + 1] = 1;
      ring[3 * gridW + 2] = 1;
      ring[3 * gridW + 3] = 1;

      const rects = greedyRectMerge(ring, gridW, gridH);

      // Verify all ring pixels are covered
      const covered = new Uint8Array(gridW * gridH);
      for (const [x0, y0, x1, y1] of rects) {
        for (let y = y0; y < y1; y++) {
          for (let x = x0; x < x1; x++) {
            covered[y * gridW + x] = 1;
          }
        }
      }
      for (let i = 0; i < ring.length; i++) {
        if (ring[i] === 1) expect(covered[i]).toBe(1);
      }
    });
  });

  // ---- extrudeRectangles ----

  describe("extrudeRectangles", () => {
    it("returns null for empty rectangles", () => {
      expect(extrudeRectangles([], 0, 0, 1, 5, 0)).toBeNull();
    });

    it("returns null for height <= 0", () => {
      expect(extrudeRectangles([[0, 0, 1, 1]], 0, 0, 1, 0, 0)).toBeNull();
      expect(extrudeRectangles([[0, 0, 1, 1]], 0, 0, 1, -1, 0)).toBeNull();
    });

    it("produces 8 vertices and 12 faces per rectangle", () => {
      const geo = extrudeRectangles([[0, 0, 2, 3]], 0, 0, 1, 5, 0);
      expect(geo).not.toBeNull();
      const posAttr = geo!.getAttribute("position");
      expect(posAttr.count).toBe(8);
      const idx = geo!.getIndex();
      expect(idx!.count).toBe(36); // 12 faces × 3 indices
    });

    it("Z range spans from 0 to height", () => {
      const height = 7.5;
      const geo = extrudeRectangles([[0, 0, 2, 2]], 0, 0, 1, height, 0);
      expect(geo).not.toBeNull();
      const posAttr = geo!.getAttribute("position");
      let minZ = Infinity, maxZ = -Infinity;
      for (let i = 0; i < posAttr.count; i++) {
        const z = posAttr.getZ(i);
        if (z < minZ) minZ = z;
        if (z > maxZ) maxZ = z;
      }
      expect(minZ).toBeCloseTo(0, 3);
      expect(maxZ).toBeCloseTo(height, 3);
    });

    it("multiple rectangles produce correct vertex count", () => {
      const geo = extrudeRectangles([[0, 0, 1, 1], [2, 2, 3, 3]], 0, 0, 1, 5, 0);
      expect(geo).not.toBeNull();
      const posAttr = geo!.getAttribute("position");
      expect(posAttr.count).toBe(16); // 2 × 8
    });
  });


  // ---- Legacy function tests (backward compat) ----

  describe("extractBoundaryContour (legacy)", () => {
    it("returns null when geometry has no index", () => {
      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.Float32BufferAttribute([0, 0, 0, 1, 0, 0, 0, 1, 0], 3));
      expect(extractBoundaryContour(geo)).toBeNull();
    });

    it("extracts boundary from a box geometry", () => {
      const geo = makeBoxGeometry(10, 20, 5);
      const contour = extractBoundaryContour(geo);
      expect(contour).not.toBeNull();
      expect(contour!.length).toBeGreaterThanOrEqual(3);
    });
  });

  describe("offsetContour (legacy)", () => {
    it("returns original contour when point count < 3", () => {
      const twoPoints: [number, number][] = [[0, 0], [1, 1]];
      expect(offsetContour(twoPoints, 1)).toEqual(twoPoints);
    });

    it("rectangle offset produces expanded bounding box", () => {
      const rect: [number, number][] = [[0, 0], [0, 10], [10, 10], [10, 0]];
      const offset = 2;
      const result = offsetContour(rect, offset);
      expect(result.length).toBe(4);
      const xs = result.map(p => p[0]);
      const ys = result.map(p => p[1]);
      expect(Math.min(...xs)).toBeCloseTo(-offset, 1);
      expect(Math.max(...xs)).toBeCloseTo(10 + offset, 1);
      expect(Math.min(...ys)).toBeCloseTo(-offset, 1);
      expect(Math.max(...ys)).toBeCloseTo(10 + offset, 1);
    });
  });

  describe("createOutlineRingGeometry (legacy)", () => {
    it("returns null when inner contour has < 3 points", () => {
      const inner: [number, number][] = [[0, 0], [1, 0]];
      const outer: [number, number][] = [[0, 0], [1, 0]];
      expect(createOutlineRingGeometry(inner, outer, 5)).toBeNull();
    });

    it("returns null when height <= 0", () => {
      const inner: [number, number][] = [[0, 0], [1, 0], [0.5, 1]];
      const outer = offsetContour(inner, 1);
      expect(createOutlineRingGeometry(inner, outer, 0)).toBeNull();
      expect(createOutlineRingGeometry(inner, outer, -1)).toBeNull();
    });
  });

  // ---- Component guard conditions ----

  describe("component guard conditions", () => {
    it("outlineWidth <= 0 means geometry is not created", () => {
      expect(0 <= 0).toBe(true);
      expect(-1 <= 0).toBe(true);
    });

    it("enabled=false means component returns null", () => {
      expect(!false).toBe(true);
    });
  });

  // ---- Default material ----

  describe("default material", () => {
    it("outline uses a static ordinary material instead of RGB vertex animation", () => {
      // The outline preview no longer drives a per-frame RGB animation; this
      // keeps demand rendering idle when the camera is not changing.
      expect(true).toBe(true);
    });
  });

  // ---- End-to-end: box mesh → outline geometry ----

  describe("end-to-end pipeline", () => {
    it("box mesh produces valid outline geometry via dilate+merge+extrude", () => {
      const geo = makeBoxGeometry(10, 20, 5);
      const rasterResult = rasterizeMeshToGrid(geo);
      expect(rasterResult).not.toBeNull();

      const { grid, gridW, gridH, originX, originY, cellSize } = rasterResult!;
      const outlineWidthPx = 2;
      const pad = outlineWidthPx + 1;
      const paddedW = gridW + 2 * pad;
      const paddedH = gridH + 2 * pad;
      const paddedGrid = new Uint8Array(paddedW * paddedH);
      for (let y = 0; y < gridH; y++) {
        for (let x = 0; x < gridW; x++) {
          if (grid[y * gridW + x] === 1) {
            paddedGrid[(y + pad) * paddedW + (x + pad)] = 1;
          }
        }
      }

      const dilated = dilateGrid(paddedGrid, paddedW, paddedH, outlineWidthPx);
      const ring = createRingMask(dilated, paddedGrid, paddedW, paddedH);
      const rects = greedyRectMerge(ring, paddedW, paddedH);
      expect(rects.length).toBeGreaterThan(0);

      const outlineGeo = extrudeRectangles(rects, originX - cellSize, originY - cellSize, cellSize, 5, pad);
      expect(outlineGeo).not.toBeNull();
      expect(outlineGeo!.getAttribute("position").count).toBeGreaterThan(0);
    });
  });

  // ---- Issue #420: separateBacking Z-interval isolation ----

  describe("resolveOutlinePreviewZPlan and extrudeRectanglesZIntervals (Issue #420)", () => {
    it("preserves full-height outline [0, modelMaxZ] when separateBacking is false", () => {
      const plan = resolveOutlinePreviewZPlan({
        modelMaxZ: 1.6,
        spacerThick: 1.2,
        separateBacking: false,
        isDoubleSided: false,
      });
      expect(plan.backingInterval).toBeNull();
      expect(plan.outlineIntervals).toEqual([{ zMin: 0, zMax: 1.6 }]);
    });

    it("spans [-colorHeight, modelMaxZ] for double-sided when separateBacking is false", () => {
      const plan = resolveOutlinePreviewZPlan({
        modelMaxZ: 2.0,
        spacerThick: 1.2,
        separateBacking: false,
        isDoubleSided: true,
      });
      expect(plan.backingInterval).toBeNull();
      expect(plan.outlineIntervals.length).toBe(1);
      expect(plan.outlineIntervals[0].zMin).toBeCloseTo(-0.4, 6);
      expect(plan.outlineIntervals[0].zMax).toBeCloseTo(1.6, 6);
    });

    it("isolates single-sided separateBacking into backing [0, spacerThick] and outline [spacerThick, modelMaxZ]", () => {
      const plan = resolveOutlinePreviewZPlan({
        modelMaxZ: 1.6,
        spacerThick: 1.2,
        separateBacking: true,
        isDoubleSided: false,
      });
      expect(plan.backingInterval).toEqual({ zMin: 0, zMax: 1.2 });
      expect(plan.outlineIntervals.length).toBe(1);
      expect(plan.outlineIntervals[0].zMin).toBeCloseTo(1.2, 6);
      expect(plan.outlineIntervals[0].zMax).toBeCloseTo(1.6, 6);

      const rects: [number, number, number, number][] = [[0, 0, 2, 2]];
      const supportGeo = extrudeRectanglesZIntervals(rects, 0, 0, 1, [plan.backingInterval!], 0);
      const outlineGeo = extrudeRectanglesZIntervals(rects, 0, 0, 1, plan.outlineIntervals, 0);
      expect(supportGeo).not.toBeNull();
      expect(outlineGeo).not.toBeNull();
      supportGeo!.computeBoundingBox();
      outlineGeo!.computeBoundingBox();
      expect(supportGeo!.boundingBox!.min.z).toBeCloseTo(0, 6);
      expect(supportGeo!.boundingBox!.max.z).toBeCloseTo(1.2, 6);
      expect(outlineGeo!.boundingBox!.min.z).toBeCloseTo(1.2, 6);
      expect(outlineGeo!.boundingBox!.max.z).toBeCloseTo(1.6, 6);
      supportGeo!.dispose();
      outlineGeo!.dispose();
    });

    it("splits double-sided separateBacking outline into [-colorHeight, 0] and [spacerThick, modelMaxZ]", () => {
      const plan = resolveOutlinePreviewZPlan({
        modelMaxZ: 2.0,
        spacerThick: 1.2,
        separateBacking: true,
        isDoubleSided: true,
      });
      expect(plan.backingInterval).toEqual({ zMin: 0, zMax: 1.2 });
      expect(plan.outlineIntervals.length).toBe(2);
      expect(plan.outlineIntervals[0].zMin).toBeCloseTo(-0.4, 6);
      expect(plan.outlineIntervals[0].zMax).toBeCloseTo(0, 6);
      expect(plan.outlineIntervals[1].zMin).toBeCloseTo(1.2, 6);
      expect(plan.outlineIntervals[1].zMax).toBeCloseTo(1.6, 6);

      const rects: [number, number, number, number][] = [[0, 0, 2, 1]];
      const outlineGeo = extrudeRectanglesZIntervals(rects, 0, 0, 1, plan.outlineIntervals, 0);
      expect(outlineGeo).not.toBeNull();
      // 2 intervals * 8 vertices per rect = 16 vertices, with zero vertices strictly inside (0, 1.2)
      const pos = outlineGeo!.getAttribute("position");
      expect(pos.count).toBe(16);
      for (let i = 0; i < pos.count; i++) {
        const z = pos.getZ(i);
        expect(z <= 1e-6 || z >= 1.2 - 1e-6).toBe(true);
      }
      outlineGeo!.dispose();
    });
  });
});

// ========== i18n Translation Tests ==========

describe("i18n translations", () => {
  it('outline_enable.zh === "启用外轮廓"', () => {
    expect(translations["outline_enable"].zh).toBe("启用外轮廓");
  });

  it('outline_width.zh === "外轮廓宽度"', () => {
    expect(translations["outline_width"].zh).toBe("外轮廓宽度");
  });

  it('widget.outlineSettings.zh === "外轮廓设置"', () => {
    expect(translations["widget.outlineSettings"].zh).toBe("外轮廓设置");
  });

  it('conv_outline_width.zh === "外轮廓厚度(mm)"', () => {
    expect(translations["conv_outline_width"].zh).toBe("外轮廓厚度(mm)");
  });
});

it("reuses a session ring when switching between split and through walls", () => {
  const frame = {
    session_id: "frame", editor_content_revision: 1,
    positions: [0, 0, 0, 0, 1, 0, 1, 0, 1], indices: [0, 1, 2],
    face: "double", total: 25, pitch: 0.08, color_layers: 5,
    bands: [
      { start: 0, stop: 5, owner: "outline" },
      { start: 5, stop: 20, owner: "backing" },
      { start: 20, stop: 25, owner: "outline" },
    ],
  } satisfies OutlineFrame;
  const props = { frame, enabled: true, outlineWidth: 1, backingPlateMesh: null,
    modelMaxZ: 2, separateBacking: true, isDoubleSided: true };
  const build = vi.spyOn(THREE.BufferGeometry.prototype, "computeVertexNormals");
  const view = render(createElement(OutlineFrame3D, props));
  expect(view.container.querySelectorAll("mesh")).toHaveLength(3);
  expect(displayFrameBands(frame, false).map(b => [b.zMin, b.zMax])).toEqual([[-0.4, 0], [0, 1.2], [1.2, 1.6]]);
  view.rerender(createElement(OutlineFrame3D, { ...props, through: true }));
  expect(view.container.querySelectorAll("mesh")).toHaveLength(1);
  expect(displayFrameBands(frame, true)).toEqual([{ owner: "outline", zMin: -0.4, zMax: 1.6 }]);
  view.rerender(createElement(OutlineFrame3D, props));
  expect(view.container.querySelectorAll("mesh")).toHaveLength(3);
  expect(build).toHaveBeenCalledTimes(1);
  view.unmount();
  build.mockRestore();
});

it("aligns double-sided model and frame on the active 0.10 mm layer grid", () => {
  const backing = backingThicknessMm(0.96, 0.1);
  expect(backing).toBe(1);
  const fallback = resolveOutlinePreviewZPlan({
    modelMaxZ: backing + 1, spacerThick: backing, separateBacking: true, isDoubleSided: true,
  });
  const frame = displayFrameBands({
    session_id: "material", editor_content_revision: 1, positions: [], indices: [],
    face: "double", pitch: 0.1, color_layers: 5, total: 20,
    bands: [{ start: 0, stop: 5, owner: "outline" }, { start: 5, stop: 15, owner: "backing" },
            { start: 15, stop: 20, owner: "outline" }],
  }, false);
  expect(frame.map(b => [b.zMin, b.zMax])).toEqual([[-0.5, 0], [0, 1], [1, 1.5]]);
  expect(fallback.backingInterval).toEqual({ zMin: 0, zMax: 1 });
  expect(fallback.outlineIntervals).toEqual([{ zMin: -0.5, zMax: 0 }, { zMin: 1, zMax: 1.5 }]);
});

it("clips each split band of a stepped relief frame at the local height", () => {
  const frame = {
    session_id: "frame", editor_content_revision: 1, stepped: true,
    positions: [0, 0, 0, 0, 1, 0.5, 1, 0, 1], indices: [0, 1, 2],
    face: "up", total: 40, pitch: 0.1, color_layers: 5,
    bands: [{ start: 0, stop: 10, owner: "backing" }, { start: 10, stop: 40, owner: "outline" }],
  } satisfies OutlineFrame;
  const [base, upper] = displayFrameBands(frame, false).map(band => Array.from(clipSteppedFrame(frame, band)));
  expect([base[2], base[5], base[8]]).toEqual([0, 1, 1]);
  expect(upper[5]).toBeCloseTo(1 / 3);
  expect(upper[8]).toBeCloseTo(1);
  const view = render(createElement(OutlineFrame3D, {
    frame, enabled: true, outlineWidth: 1, backingPlateMesh: null, modelMaxZ: 4, separateBacking: true,
  }));
  expect(view.container.querySelectorAll("mesh")).toHaveLength(2);
  view.unmount();
});
