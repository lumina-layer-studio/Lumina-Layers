import { useEffect, useMemo } from "react";
import * as THREE from "three";
import { clipSteppedFrame, displayFrameBands, type OutlineFrame } from "../stores/converter/useOutlineFrame";
import { debugThreeLog } from "../utils/threeDebug";
import type { PreviewSpace } from "../utils/previewSpace";

// ========== Constants ==========

const GEOMETRY_DISPOSE_DELAY_MS = 0;
const OUTLINE_MATERIAL_ROUGHNESS = 0.65;
const OUTLINE_MATERIAL_METALNESS = 0.05;
const BACKING_SUPPORT_DEFAULT_COLOR = 0xf5f5f5;
const pendingOutlineFrameGeometryDisposals = new Map<
  THREE.BufferGeometry,
  ReturnType<typeof setTimeout>
>();
const COORD_PRECISION = 1e4;

function cancelPendingOutlineFrameGeometryDispose(
  geometry: THREE.BufferGeometry | null,
): void {
  if (!geometry) {
    return;
  }

  const timer = pendingOutlineFrameGeometryDisposals.get(geometry);
  if (timer === undefined) {
    return;
  }

  clearTimeout(timer);
  pendingOutlineFrameGeometryDisposals.delete(geometry);
}

function scheduleOutlineFrameGeometryDispose(
  geometry: THREE.BufferGeometry | null,
): void {
  if (!geometry || pendingOutlineFrameGeometryDisposals.has(geometry)) {
    return;
  }

  const timer = setTimeout(() => {
    pendingOutlineFrameGeometryDisposals.delete(geometry);
    geometry.dispose();
  }, GEOMETRY_DISPOSE_DELAY_MS);
  pendingOutlineFrameGeometryDisposals.set(geometry, timer);
}

export function resetOutlineFrameGeometryDisposeForTests(): void {
  for (const timer of pendingOutlineFrameGeometryDisposals.values()) {
    clearTimeout(timer);
  }
  pendingOutlineFrameGeometryDisposals.clear();
}

function inferDominantCellSizeFromCoords(coords: number[]): number | null {
  const uniqueCoords = Array.from(
    new Set(coords.map((coord) => Math.round(coord * COORD_PRECISION) / COORD_PRECISION)),
  ).sort((a, b) => a - b);
  if (uniqueCoords.length < 2) {
    return null;
  }

  const gapCounts = new Map<number, number>();
  for (let i = 1; i < uniqueCoords.length; i++) {
    const gap = uniqueCoords[i] - uniqueCoords[i - 1];
    if (gap > 1e-6) {
      const roundedGap = Math.round(gap * COORD_PRECISION) / COORD_PRECISION;
      gapCounts.set(roundedGap, (gapCounts.get(roundedGap) ?? 0) + 1);
    }
  }
  if (gapCounts.size === 0) {
    return null;
  }

  const rankedGaps = Array.from(gapCounts.entries()).sort(([gapA], [gapB]) => gapA - gapB);
  const frequentGaps = rankedGaps.filter(([, count]) => count >= 2);
  if (frequentGaps.length >= 2) {
    const [smallGap] = frequentGaps[0];
    const [largeGap] = frequentGaps[frequentGaps.length - 1];
    if (largeGap >= smallGap * 3) {
      return smallGap + largeGap;
    }
  }

  const [dominantGap] = rankedGaps.sort(
    ([gapA, countA], [gapB, countB]) => countB - countA || gapA - gapB,
  )[0];
  return dominantGap;
}

// ========== Exported pure utility functions (testable without React) ==========

/**
 * Rasterize the top face of a backing plate mesh onto a 2D occupancy grid.
 * Returns the grid, dimensions, origin, and cell size.
 * 将底板网格的顶面光栅化到 2D 占用网格上。
 *
 * @param geometry - BufferGeometry of the backing plate mesh. (底板网格的 BufferGeometry)
 * @returns Grid info object, or null if geometry is invalid. (网格信息对象，或 null)
 */
export function rasterizeMeshToGrid(
  geometry: THREE.BufferGeometry,
  options: {
    fillInteriorHoles?: boolean;
    cellSize?: number;
    previewSpace?: PreviewSpace | null;
  } = {},
): {
  grid: Uint8Array;
  gridW: number;
  gridH: number;
  originX: number;
  originY: number;
  cellSize: number;
  maxZ: number;
} | null {
  const posAttr = geometry.getAttribute("position");
  const index = geometry.getIndex();
  if (!posAttr || !index) return null;

  // 1. Find Z range
  let maxZ = -Infinity;
  let minZ = Infinity;
  for (let i = 0; i < posAttr.count; i++) {
    const z = posAttr.getZ(i);
    if (z > maxZ) maxZ = z;
    if (z < minZ) minZ = z;
  }
  if (maxZ <= minZ) return null;

  // 2. Collect top-face vertex XY coordinates
  const tolerance = (maxZ - minZ) * 0.01 + 1e-6;
  const toDisplayPoint = (x: number, y: number): [number, number] => {
    const point = options.previewSpace?.toDisplayPoint({ x, y });
    return point ? [point.x, point.y] : [x, y];
  };
  const topPoints: [number, number][] = [];
  for (let i = 0; i < posAttr.count; i++) {
    if (Math.abs(posAttr.getZ(i) - maxZ) < tolerance) {
      topPoints.push(toDisplayPoint(posAttr.getX(i), posAttr.getY(i)));
    }
  }
  if (topPoints.length < 3) return null;

  // 3. Compute bounding box
  let bMinX = Infinity, bMaxX = -Infinity, bMinY = Infinity, bMaxY = -Infinity;
  for (const [x, y] of topPoints) {
    if (x < bMinX) bMinX = x;
    if (x > bMaxX) bMaxX = x;
    if (y < bMinY) bMinY = y;
    if (y > bMaxY) bMaxY = y;
  }
  const rangeX = bMaxX - bMinX;
  const rangeY = bMaxY - bMinY;
  if (rangeX < 1e-6 || rangeY < 1e-6) return null;

  // Cell size: derive pixel_scale from mesh vertex spacing.
  // Backend voxels are at [(x+shrink)*ps, (x+1-shrink)*ps] where ps=pixel_scale, shrink=0.05.
  // Sorted unique X coords have alternating gaps: shrink_gap (~0.1*ps) and voxel_width (~0.9*ps).
  // pixel_scale = shrink_gap + voxel_width. We detect this by clustering gaps into two groups.
  const uniqueXs = Array.from(
    new Set(topPoints.map(p => Math.round(p[0] * COORD_PRECISION) / COORD_PRECISION)),
  ).sort((a, b) => a - b);
  let cellSize: number;
  if (Number.isFinite(options.cellSize) && (options.cellSize ?? 0) > 1e-6) {
    cellSize = options.cellSize!;
  } else if (uniqueXs.length >= 4) {
    const dominantCellSize = inferDominantCellSizeFromCoords(topPoints.map((point) => point[0]));
    if (dominantCellSize !== null && dominantCellSize > 1e-6) {
      cellSize = dominantCellSize;
    } else {
      // Collect all positive gaps between consecutive unique X values
      const gaps: number[] = [];
      for (let i = 1; i < uniqueXs.length; i++) {
        const gap = uniqueXs[i] - uniqueXs[i - 1];
        if (gap > 1e-6) gaps.push(gap);
      }
      if (gaps.length >= 2) {
        gaps.sort((a, b) => a - b);
        // Split into two clusters: small gaps (shrink) and large gaps (voxel width).
        // The boundary is at the largest jump between consecutive sorted gaps.
        let maxJump = 0, splitIdx = 0;
        for (let i = 1; i < gaps.length; i++) {
          const jump = gaps[i] - gaps[i - 1];
          if (jump > maxJump) { maxJump = jump; splitIdx = i; }
        }
        // Average of small cluster + average of large cluster = pixel_scale
        if (splitIdx > 0 && splitIdx < gaps.length) {
          let sumSmall = 0;
          for (let i = 0; i < splitIdx; i++) sumSmall += gaps[i];
          const avgSmall = sumSmall / splitIdx;
          let sumLarge = 0;
          for (let i = splitIdx; i < gaps.length; i++) sumLarge += gaps[i];
          const avgLarge = sumLarge / (gaps.length - splitIdx);
          cellSize = avgSmall + avgLarge;
        } else {
          // All gaps are similar — likely no shrink gap, use median gap directly
          cellSize = gaps[Math.floor(gaps.length / 2)];
        }
      } else {
        cellSize = gaps.length > 0 ? gaps[0] : rangeX;
      }
    }
  } else {
    // Too few unique X values — fallback: cap grid to reasonable resolution
    cellSize = Math.max(rangeX, rangeY) / Math.min(Math.max(rangeX, rangeY), 512);
    if (cellSize < 1e-6) cellSize = 1.0;
  }
  // Grid origin and size
  const gridW = Math.ceil((bMaxX - bMinX) / cellSize) + 3;
  const gridH = Math.ceil((bMaxY - bMinY) / cellSize) + 3;
  const grid = new Uint8Array(gridW * gridH);

  // Mark cells that contain top-face vertices
  for (const [x, y] of topPoints) {
    const gx = Math.min(gridW - 2, Math.max(0, Math.floor((x - bMinX) / cellSize))) + 1;
    const gy = Math.min(gridH - 2, Math.max(0, Math.floor((y - bMinY) / cellSize))) + 1;
    grid[gy * gridW + gx] = 1;
  }

  // Also fill cells covered by top-face triangles (scan triangle interiors)
  const topVertexSet = new Set<number>();
  for (let i = 0; i < posAttr.count; i++) {
    if (Math.abs(posAttr.getZ(i) - maxZ) < tolerance) {
      topVertexSet.add(i);
    }
  }
  for (let i = 0; i < index.count; i += 3) {
    const a = index.getX(i), b = index.getX(i + 1), c = index.getX(i + 2);
    if (topVertexSet.has(a) && topVertexSet.has(b) && topVertexSet.has(c)) {
      const [ax, ay] = toDisplayPoint(posAttr.getX(a), posAttr.getY(a));
      const [bx, by] = toDisplayPoint(posAttr.getX(b), posAttr.getY(b));
      const [cx, cy] = toDisplayPoint(posAttr.getX(c), posAttr.getY(c));
      fillTriangleInGrid(
        ax, ay,
        bx, by,
        cx, cy,
        grid, gridW, gridH, bMinX, bMinY, cellSize,
      );
    }
  }
  if (options.fillInteriorHoles === true) {
    fillEnclosedGridHoles(grid, gridW, gridH);
  }

  return { grid, gridW, gridH, originX: bMinX, originY: bMinY, cellSize, maxZ };
}


function buildRasterGeometryFromMeshes(meshes: THREE.Mesh[]): THREE.BufferGeometry | null {
  const vertices: number[] = [];
  const indices: number[] = [];
  const point = new THREE.Vector3();

  for (const mesh of meshes) {
    const posAttr = mesh.geometry.getAttribute("position");
    const index = mesh.geometry.getIndex();
    if (!posAttr) {
      continue;
    }

    mesh.updateMatrix();
    let minZ = Infinity;
    let maxZ = -Infinity;
    for (let i = 0; i < posAttr.count; i++) {
      point.set(posAttr.getX(i), posAttr.getY(i), posAttr.getZ(i));
      point.applyMatrix4(mesh.matrix);
      if (point.z < minZ) minZ = point.z;
      if (point.z > maxZ) maxZ = point.z;
    }
    if (maxZ <= minZ) {
      continue;
    }

    const tolerance = (maxZ - minZ) * 0.01 + 1e-6;
    const baseIdx = vertices.length / 3;
    for (let i = 0; i < posAttr.count; i++) {
      point.set(posAttr.getX(i), posAttr.getY(i), posAttr.getZ(i));
      point.applyMatrix4(mesh.matrix);
      vertices.push(
        point.x,
        point.y,
        Math.abs(point.z - maxZ) < tolerance ? 1 : 0,
      );
    }
    if (index) {
      for (let i = 0; i < index.count; i++) {
        indices.push(index.getX(i) + baseIdx);
      }
    } else {
      for (let i = 0; i < posAttr.count; i++) {
        indices.push(i + baseIdx);
      }
    }
  }

  if (vertices.length === 0 || indices.length === 0) {
    return null;
  }

  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(vertices, 3));
  geometry.setIndex(indices);
  return geometry;
}


export function rasterizeMeshesToGrid(
  meshes: THREE.Mesh[],
  options: {
    fillInteriorHoles?: boolean;
    cellSize?: number;
    previewSpace?: PreviewSpace | null;
  } = {},
): {
  grid: Uint8Array;
  gridW: number;
  gridH: number;
  originX: number;
  originY: number;
  cellSize: number;
  maxZ: number;
} | null {
  if (meshes.length === 0) {
    return null;
  }

  const geometry = buildRasterGeometryFromMeshes(meshes);
  if (!geometry) {
    return null;
  }

  try {
    return rasterizeMeshToGrid(geometry, options);
  } finally {
    geometry.dispose();
  }
}


/**
 * Rasterize a triangle into the occupancy grid.
 * 将三角形光栅化到占用网格中。
 */
function fillTriangleInGrid(
  x0: number, y0: number,
  x1: number, y1: number,
  x2: number, y2: number,
  grid: Uint8Array, gridW: number, gridH: number,
  originX: number, originY: number, cellSize: number,
): void {
  const gx0 = (x0 - originX) / cellSize + 1;
  const gy0 = (y0 - originY) / cellSize + 1;
  const gx1 = (x1 - originX) / cellSize + 1;
  const gy1 = (y1 - originY) / cellSize + 1;
  const gx2 = (x2 - originX) / cellSize + 1;
  const gy2 = (y2 - originY) / cellSize + 1;

  const minGY = Math.max(1, Math.floor(Math.min(gy0, gy1, gy2)));
  const maxGY = Math.min(gridH - 2, Math.ceil(Math.max(gy0, gy1, gy2)));
  const minGX = Math.max(1, Math.floor(Math.min(gx0, gx1, gx2)));
  const maxGX = Math.min(gridW - 2, Math.ceil(Math.max(gx0, gx1, gx2)));

  for (let gy = minGY; gy <= maxGY; gy++) {
    for (let gx = minGX; gx <= maxGX; gx++) {
      if (pointInTriangle(gx + 0.5, gy + 0.5, gx0, gy0, gx1, gy1, gx2, gy2)) {
        grid[gy * gridW + gx] = 1;
      }
    }
  }
}

/** Point-in-triangle test using barycentric coordinates. */
function pointInTriangle(
  px: number, py: number,
  x0: number, y0: number,
  x1: number, y1: number,
  x2: number, y2: number,
): boolean {
  const d = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2);
  if (Math.abs(d) < 1e-10) return false;
  const a = ((y1 - y2) * (px - x2) + (x2 - x1) * (py - y2)) / d;
  const b = ((y2 - y0) * (px - x2) + (x0 - x2) * (py - y2)) / d;
  const c = 1 - a - b;
  return a >= -0.01 && b >= -0.01 && c >= -0.01;
}

function exteriorGrid(grid: Uint8Array, gridW: number, gridH: number): Uint8Array {
  const exterior = new Uint8Array(gridW * gridH);
  const queue: number[] = [];
  const enqueue = (x: number, y: number) => {
    const idx = y * gridW + x;
    if (grid[idx] !== 0 || exterior[idx] !== 0) {
      return;
    }
    exterior[idx] = 1;
    queue.push(idx);
  };

  for (let x = 0; x < gridW; x++) {
    enqueue(x, 0);
    enqueue(x, gridH - 1);
  }
  for (let y = 1; y < gridH - 1; y++) {
    enqueue(0, y);
    enqueue(gridW - 1, y);
  }

  for (let head = 0; head < queue.length; head++) {
    const idx = queue[head];
    const x = idx % gridW;
    const y = Math.floor(idx / gridW);
    if (x > 0) enqueue(x - 1, y);
    if (x < gridW - 1) enqueue(x + 1, y);
    if (y > 0) enqueue(x, y - 1);
    if (y < gridH - 1) enqueue(x, y + 1);
  }

  return exterior;
}

function fillEnclosedGridHoles(grid: Uint8Array, gridW: number, gridH: number): void {
  const exterior = exteriorGrid(grid, gridW, gridH);
  for (let idx = 0; idx < grid.length; idx++) {
    if (grid[idx] === 0 && exterior[idx] === 0) {
      grid[idx] = 1;
    }
  }
}

/**
 * Dilate a binary grid using a 3x3 kernel for N iterations.
 * Equivalent to cv2.dilate(mask, np.ones((3,3)), iterations=N).
 * 使用 3x3 核对二值网格进行 N 次膨胀（等效于 cv2.dilate）。
 *
 * @param grid - Input binary grid (1 = occupied). (输入二值网格)
 * @param gridW - Grid width. (网格宽度)
 * @param gridH - Grid height. (网格高度)
 * @param iterations - Number of dilation iterations. (膨胀迭代次数)
 * @returns New dilated grid. (膨胀后的新网格)
 */
export function dilateGrid(
  grid: Uint8Array,
  gridW: number,
  gridH: number,
  iterations: number,
): Uint8Array {
  let current = grid;
  for (let iter = 0; iter < iterations; iter++) {
    const next = new Uint8Array(gridW * gridH);
    for (let y = 0; y < gridH; y++) {
      for (let x = 0; x < gridW; x++) {
        // 3x3 kernel: if any neighbor (including self) is 1, output is 1
        let found = false;
        for (let dy = -1; dy <= 1 && !found; dy++) {
          for (let dx = -1; dx <= 1 && !found; dx++) {
            const ny = y + dy;
            const nx = x + dx;
            if (ny >= 0 && ny < gridH && nx >= 0 && nx < gridW) {
              if (current[ny * gridW + nx] === 1) {
                found = true;
              }
            }
          }
        }
        if (found) next[y * gridW + x] = 1;
      }
    }
    current = next;
  }
  return current;
}

/**
 * Create ring mask by subtracting original grid from dilated grid.
 * Ring = dilated AND NOT original.
 * 通过从膨胀网格中减去原始网格来创建环形掩码。
 *
 * @param dilated - Dilated grid. (膨胀后的网格)
 * @param original - Original grid. (原始网格)
 * @param gridW - Grid width. (网格宽度)
 * @param gridH - Grid height. (网格高度)
 * @returns Ring mask grid. (环形掩码网格)
 */
export function createRingMask(
  dilated: Uint8Array,
  original: Uint8Array,
  gridW: number,
  gridH: number,
): Uint8Array {
  const ring = new Uint8Array(gridW * gridH);
  for (let i = 0; i < gridW * gridH; i++) {
    ring[i] = (dilated[i] === 1 && original[i] === 0) ? 1 : 0;
  }
  return ring;
}


/**
 * Greedy rectangle merge on a binary ring mask.
 * Scans row by row, finds horizontal runs, then extends downward.
 * Returns an array of rectangles [x0, y0, x1, y1] in grid coordinates.
 * Equivalent to the backend _greedy_rect_merge algorithm.
 * 对二值环形掩码进行贪心矩形合并。
 *
 * @param ring - Ring mask grid. (环形掩码网格)
 * @param gridW - Grid width. (网格宽度)
 * @param gridH - Grid height. (网格高度)
 * @returns Array of rectangles [x0, y0, x1, y1]. (矩形数组)
 */
export function greedyRectMerge(
  ring: Uint8Array,
  gridW: number,
  gridH: number,
): [number, number, number, number][] {
  const processed = new Uint8Array(gridW * gridH);
  const rects: [number, number, number, number][] = [];

  for (let y = 0; y < gridH; y++) {
    for (let x = 0; x < gridW; x++) {
      if (ring[y * gridW + x] !== 1 || processed[y * gridW + x] === 1) continue;

      // Find horizontal run starting at (x, y)
      let xEnd = x + 1;
      while (xEnd < gridW && ring[y * gridW + xEnd] === 1 && processed[y * gridW + xEnd] === 0) {
        xEnd++;
      }

      // Extend downward
      let yEnd = y + 1;
      while (yEnd < gridH) {
        let rowOk = true;
        for (let xi = x; xi < xEnd; xi++) {
          if (ring[yEnd * gridW + xi] !== 1 || processed[yEnd * gridW + xi] === 1) {
            rowOk = false;
            break;
          }
        }
        if (!rowOk) break;
        yEnd++;
      }

      // Mark as processed
      for (let ry = y; ry < yEnd; ry++) {
        for (let rx = x; rx < xEnd; rx++) {
          processed[ry * gridW + rx] = 1;
        }
      }

      rects.push([x, y, xEnd, yEnd]);
    }
  }

  return rects;
}

/**
 * Extrude rectangles into 3D box geometries and merge into a single BufferGeometry.
 * Each rectangle becomes a box with 8 vertices and 12 faces.
 * 将矩形挤出为 3D 盒体几何体并合并为单个 BufferGeometry。
 *
 * @param rects - Array of rectangles [x0, y0, x1, y1] in grid coords. (网格坐标中的矩形数组)
 * @param originX - World X origin of the grid. (网格的世界 X 原点)
 * @param originY - World Y origin of the grid. (网格的世界 Y 原点)
 * @param cellSize - Size of each grid cell in world units. (每个网格单元的世界单位大小)
 * @param height - Extrusion height (Z). (挤出高度)
 * @param pad - Padding offset applied to grid coords. (应用于网格坐标的填充偏移)
 * @returns Merged BufferGeometry, or null if no rectangles. (合并的 BufferGeometry，或 null)
 */
export interface OutlineZInterval {
  zMin: number;
  zMax: number;
}

export interface OutlinePreviewZPlan {
  outlineIntervals: OutlineZInterval[];
  backingInterval: OutlineZInterval | null;
}

export function resolveOutlinePreviewZPlan({
  modelMaxZ,
  spacerThick = 0,
  separateBacking = false,
  isDoubleSided = false,
}: {
  modelMaxZ: number;
  spacerThick?: number;
  separateBacking?: boolean;
  isDoubleSided?: boolean;
}): OutlinePreviewZPlan {
  const clampedMaxZ = Number.isFinite(modelMaxZ) ? Math.max(0, modelMaxZ) : 0;
  const clampedSpacer = Number.isFinite(spacerThick)
    ? Math.min(clampedMaxZ, Math.max(0, spacerThick))
    : 0;
  const colorHeight = Math.max(0, clampedMaxZ - clampedSpacer) / (isDoubleSided ? 2 : 1);
  const top = clampedSpacer + colorHeight;

  if (!separateBacking) {
    const zMin = isDoubleSided && colorHeight > 0 ? -colorHeight : 0;
    return {
      outlineIntervals: top > zMin ? [{ zMin, zMax: top }] : [],
      backingInterval: null,
    };
  }

  const outlineIntervals: OutlineZInterval[] = [];
  if (isDoubleSided && colorHeight > 0) {
    outlineIntervals.push({ zMin: -colorHeight, zMax: 0 });
  }
  if (clampedMaxZ > clampedSpacer) {
    outlineIntervals.push({ zMin: clampedSpacer, zMax: top });
  }
  return {
    outlineIntervals,
    backingInterval: clampedSpacer > 0 ? { zMin: 0, zMax: clampedSpacer } : null,
  };
}

export function extrudeRectanglesZIntervals(
  rects: [number, number, number, number][],
  originX: number,
  originY: number,
  cellSize: number,
  intervals: OutlineZInterval[],
  pad: number,
): THREE.BufferGeometry | null {
  const validIntervals = intervals.filter(
    (iv) => Number.isFinite(iv.zMin) && Number.isFinite(iv.zMax) && iv.zMax > iv.zMin,
  );
  if (rects.length === 0 || validIntervals.length === 0) return null;

  const vertices: number[] = [];
  const indices: number[] = [];
  const cubeFaces = [
    [0, 2, 1], [0, 3, 2], // bottom
    [4, 5, 6], [4, 6, 7], // top
    [0, 1, 5], [0, 5, 4], // front
    [1, 2, 6], [1, 6, 5], // right
    [2, 3, 7], [2, 7, 6], // back
    [3, 0, 4], [3, 4, 7], // left
  ];

  for (const { zMin, zMax } of validIntervals) {
    for (const [x0, y0, x1, y1] of rects) {
      const wx0 = originX + (x0 - pad) * cellSize;
      const wx1 = originX + (x1 - pad) * cellSize;
      const wy0 = originY + (y0 - pad) * cellSize;
      const wy1 = originY + (y1 - pad) * cellSize;

      const baseIdx = vertices.length / 3;
      vertices.push(
        wx0, wy0, zMin,
        wx1, wy0, zMin,
        wx1, wy1, zMin,
        wx0, wy1, zMin,
        wx0, wy0, zMax,
        wx1, wy0, zMax,
        wx1, wy1, zMax,
        wx0, wy1, zMax,
      );

      for (const face of cubeFaces) {
        indices.push(face[0] + baseIdx, face[1] + baseIdx, face[2] + baseIdx);
      }
    }
  }

  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(vertices, 3));
  geo.setIndex(indices);
  geo.computeVertexNormals();
  return geo;
}

export function extrudeRectangles(
  rects: [number, number, number, number][],
  originX: number,
  originY: number,
  cellSize: number,
  height: number,
  pad: number,
): THREE.BufferGeometry | null {
  if (rects.length === 0 || height <= 0) return null;
  return extrudeRectanglesZIntervals(
    rects,
    originX,
    originY,
    cellSize,
    [{ zMin: 0, zMax: height }],
    pad,
  );
}

// ========== Legacy exports for test compatibility ==========

/**
 * Offset a 2D contour outward by the given distance using miter joins.
 * 使用 miter 连接将 2D 轮廓向外偏移指定距离。
 * @deprecated Use dilateGrid + createRingMask + greedyRectMerge instead.
 */
export function offsetContour(
  contour: [number, number][],
  offset: number,
): [number, number][] {
  const n = contour.length;
  if (n < 3) return contour;
  const MAX_MITER_RATIO = 2.0;
  const result: [number, number][] = [];
  for (let i = 0; i < n; i++) {
    const prev = contour[(i - 1 + n) % n];
    const curr = contour[i];
    const next = contour[(i + 1) % n];
    const dx_prev = curr[0] - prev[0];
    const dy_prev = curr[1] - prev[1];
    const dx_next = next[0] - curr[0];
    const dy_next = next[1] - curr[1];
    const len_prev = Math.sqrt(dx_prev * dx_prev + dy_prev * dy_prev) || 1e-10;
    const nx_prev = -dy_prev / len_prev;
    const ny_prev = dx_prev / len_prev;
    const len_next = Math.sqrt(dx_next * dx_next + dy_next * dy_next) || 1e-10;
    const nx_next = -dy_next / len_next;
    const ny_next = dx_next / len_next;
    let nx_avg = nx_prev + nx_next;
    let ny_avg = ny_prev + ny_next;
    const len_avg = Math.sqrt(nx_avg * nx_avg + ny_avg * ny_avg) || 1e-10;
    nx_avg /= len_avg;
    ny_avg /= len_avg;
    const dot = nx_avg * nx_prev + ny_avg * ny_prev;
    const absDot = Math.abs(dot);
    let miterScale: number;
    if (absDot < 1e-6) {
      miterScale = offset;
    } else {
      miterScale = offset / absDot;
      if (miterScale > MAX_MITER_RATIO * offset) {
        miterScale = MAX_MITER_RATIO * offset;
      }
    }
    result.push([curr[0] + nx_avg * miterScale, curr[1] + ny_avg * miterScale]);
  }
  return result;
}

/**
 * Create a ring-shaped outline geometry from inner and outer contours.
 * @deprecated Use dilateGrid + createRingMask + greedyRectMerge + extrudeRectangles instead.
 */
export function createOutlineRingGeometry(
  innerContour: [number, number][],
  outerContour: [number, number][],
  height: number,
): THREE.BufferGeometry | null {
  const n = innerContour.length;
  if (n < 3 || outerContour.length !== n || height <= 0) return null;
  const vertices: number[] = [];
  const indices: number[] = [];
  for (let i = 0; i < n; i++) {
    const [ix, iy] = innerContour[i];
    const [ox, oy] = outerContour[i];
    vertices.push(ix, iy, 0, ix, iy, height, ox, oy, 0, ox, oy, height);
  }
  for (let i = 0; i < n; i++) {
    const next = (i + 1) % n;
    const ci = i * 4, cn = next * 4;
    indices.push(ci+1, ci+3, cn+3, ci+1, cn+3, cn+1);
    indices.push(ci+0, cn+0, cn+2, ci+0, cn+2, ci+2);
    indices.push(ci+2, cn+2, cn+3, ci+2, cn+3, ci+3);
    indices.push(cn+0, ci+0, ci+1, cn+0, ci+1, cn+1);
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(vertices, 3));
  geo.setIndex(indices);
  geo.computeVertexNormals();
  return geo;
}

/**
 * Extract boundary contour from backing plate mesh (legacy wrapper).
 * @deprecated Use rasterizeMeshToGrid instead.
 */
export function extractBoundaryContour(
  geometry: THREE.BufferGeometry,
): [number, number][] | null {
  const result = rasterizeMeshToGrid(geometry);
  if (!result) return null;
  // Return the occupied cell centers as a simple contour (for legacy test compat)
  const { grid, gridW, gridH, originX, originY, cellSize } = result;
  const points: [number, number][] = [];
  for (let y = 0; y < gridH; y++) {
    for (let x = 0; x < gridW; x++) {
      if (grid[y * gridW + x] === 1) {
        // Check if boundary cell (has at least one empty 4-neighbor)
        const hasEmpty =
          x === 0 || grid[y * gridW + (x - 1)] === 0 ||
          x === gridW - 1 || grid[y * gridW + (x + 1)] === 0 ||
          y === 0 || grid[(y - 1) * gridW + x] === 0 ||
          y === gridH - 1 || grid[(y + 1) * gridW + x] === 0;
        if (hasEmpty) {
          points.push([originX + (x - 0.5) * cellSize, originY + (y - 0.5) * cellSize]);
        }
      }
    }
  }
  return points.length >= 3 ? points : null;
}

// ========== Component ==========

/** Classify the original background before expanding either contour. */
// eslint-disable-next-line react-refresh/only-export-components -- shared with the coating preview
export function expandOutlineGrid(
  grid: Uint8Array, width: number, height: number, outer: number, inner: number,
): Uint8Array {
  const expanded = outer > 0 ? dilateGrid(grid, width, height, outer) : grid.slice();
  if (inner === outer) return expanded;
  const exterior = exteriorGrid(grid, width, height);
  let interior: Uint8Array | undefined;
  for (let i = 0; i < grid.length; i++) {
    if (grid[i] || exterior[i]) continue;
    interior ??= dilateGrid(grid, width, height, inner);
    expanded[i] = interior[i];
  }
  return expanded;
}

export interface OutlineFrame3DProps {
  frame?: OutlineFrame | null;
  backingRgba?: [number, number, number, number];
  enabled: boolean;
  outlineWidth: number;
  innerOutlineWidth?: number;
  backingPlateMesh: THREE.Mesh | null;
  sourceMeshes?: THREE.Mesh[];
  modelMaxZ: number;
  spacerThick?: number;
  separateBacking?: boolean;
  through?: boolean;
  isDoubleSided?: boolean;
  rasterCellSize?: number;
  fillInteriorHoles?: boolean;
  previewSpace?: PreviewSpace | null;
}

interface PreparedExpandedFootprint {
  originalGrid: Uint8Array;
  dilatedGrid: Uint8Array;
  originalWidth: number;
  originalHeight: number;
  paddedWidth: number;
  paddedHeight: number;
  originX: number;
  originY: number;
  cellSize: number;
  expansionPixels: number;
  pad: number;
}

export interface ExpandedFootprintGeometryOptions {
  backingPlateMesh: THREE.Mesh | null;
  sourceMeshes?: THREE.Mesh[];
  expansionMm: number;
  innerExpansionMm?: number;
  rasterCellSize?: number;
  fillInteriorHoles?: boolean;
  previewSpace?: PreviewSpace | null;
}

function prepareExpandedFootprint({
  backingPlateMesh,
  sourceMeshes,
  expansionMm,
  innerExpansionMm = expansionMm,
  rasterCellSize,
  fillInteriorHoles = false,
  previewSpace = null,
}: ExpandedFootprintGeometryOptions): PreparedExpandedFootprint | null {
  const rasterMeshes = sourceMeshes && sourceMeshes.length > 0
    ? sourceMeshes
    : backingPlateMesh
      ? [backingPlateMesh]
      : [];
  if (rasterMeshes.length === 0 || expansionMm < 0) return null;

  const rasterOptions = {
    fillInteriorHoles,
    cellSize:
      rasterCellSize && previewSpace
        ? rasterCellSize * Math.min(previewSpace.scaleX, previewSpace.scaleY)
        : rasterCellSize,
    previewSpace,
  };
  const backingHasPlanarTransform = backingPlateMesh
    ? Math.abs(backingPlateMesh.position.x) > 1e-9
      || Math.abs(backingPlateMesh.position.y) > 1e-9
      || Math.abs(backingPlateMesh.rotation.x) > 1e-9
      || Math.abs(backingPlateMesh.rotation.y) > 1e-9
      || Math.abs(backingPlateMesh.rotation.z) > 1e-9
      || Math.abs(backingPlateMesh.scale.x - 1) > 1e-9
      || Math.abs(backingPlateMesh.scale.y - 1) > 1e-9
    : false;
  const rasterResult = sourceMeshes && sourceMeshes.length > 0
    ? rasterizeMeshesToGrid(sourceMeshes, rasterOptions)
    : backingPlateMesh && backingHasPlanarTransform
      ? rasterizeMeshesToGrid([backingPlateMesh], rasterOptions)
      : backingPlateMesh
        ? rasterizeMeshToGrid(backingPlateMesh.geometry, rasterOptions)
        : null;
  if (!rasterResult) return null;

  const {
    grid: originalGrid,
    gridW: originalWidth,
    gridH: originalHeight,
    originX,
    originY,
    cellSize,
  } = rasterResult;
  const expansionPixels = expansionMm > 0
    ? Math.max(1, Math.round(expansionMm / cellSize))
    : 0;
  const pad = expansionPixels + 1;
  const paddedWidth = originalWidth + 2 * pad;
  const paddedHeight = originalHeight + 2 * pad;
  const paddedGrid = new Uint8Array(paddedWidth * paddedHeight);
  for (let y = 0; y < originalHeight; y += 1) {
    for (let x = 0; x < originalWidth; x += 1) {
      if (originalGrid[y * originalWidth + x] === 1) {
        paddedGrid[(y + pad) * paddedWidth + (x + pad)] = 1;
      }
    }
  }

  const innerPixels = innerExpansionMm > 0
    ? Math.max(1, Math.round(innerExpansionMm / cellSize))
    : 0;
  const dilatedGrid = expandOutlineGrid(paddedGrid, paddedWidth, paddedHeight, expansionPixels, innerPixels);
  return {
    originalGrid: paddedGrid,
    dilatedGrid,
    originalWidth,
    originalHeight,
    paddedWidth,
    paddedHeight,
    originX,
    originY,
    cellSize,
    expansionPixels,
    pad,
  };
}

/** Build a filled, low-resolution footprint including any outline expansion. */
// eslint-disable-next-line react-refresh/only-export-components -- canonical geometry helpers live with the outline rasterizer
export function buildExpandedFootprintGeometry(
  options: ExpandedFootprintGeometryOptions,
): THREE.BufferGeometry | null {
  const prepared = prepareExpandedFootprint(options);
  if (!prepared) return null;
  const rects = greedyRectMerge(
    prepared.dilatedGrid,
    prepared.paddedWidth,
    prepared.paddedHeight,
  );
  return extrudeRectangles(
    rects,
    prepared.originX - prepared.cellSize,
    prepared.originY - prepared.cellSize,
    prepared.cellSize,
    1,
    prepared.pad,
  );
}

/**
 * 3D outline frame component.
 * Algorithm: rasterize mesh → pad → dilate → subtract → greedy rect merge → extrude boxes.
 * 使用与后端一致的算法渲染外轮廓，使用静态普通材质避免空闲时持续刷新。
 */
export default function OutlineFrame3D({
  frame,
  backingRgba,
  enabled,
  outlineWidth,
  innerOutlineWidth = outlineWidth,
  backingPlateMesh,
  sourceMeshes,
  modelMaxZ,
  spacerThick = 0,
  separateBacking = false,
  through = false,
  isDoubleSided = false,
  rasterCellSize,
  fillInteriorHoles = false,
  previewSpace = null,
}: OutlineFrame3DProps) {
  const geometry = useMemo(() => {
    const buildStart = performance.now();
    if (!enabled || (outlineWidth <= 0 && innerOutlineWidth <= 0)) {
      return null;
    }
    if (frame) {
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute("position", new THREE.Float32BufferAttribute(frame.positions, 3));
      geometry.setIndex(frame.indices);
      geometry.computeVertexNormals();
      return geometry;
    }
    const prepared = prepareExpandedFootprint({
      backingPlateMesh,
      sourceMeshes,
      expansionMm: outlineWidth,
      innerExpansionMm: innerOutlineWidth,
      rasterCellSize,
      fillInteriorHoles,
      previewSpace,
    });
    if (!prepared) {
      return null;
    }

    const ring = createRingMask(
      prepared.dilatedGrid,
      prepared.originalGrid,
      prepared.paddedWidth,
      prepared.paddedHeight,
    );
    const rects = greedyRectMerge(
      ring,
      prepared.paddedWidth,
      prepared.paddedHeight,
    );
    if (rects.length === 0) {
      return null;
    }

    const geo = extrudeRectanglesZIntervals(
      rects, prepared.originX - prepared.cellSize, prepared.originY - prepared.cellSize,
      prepared.cellSize, [{ zMin: 0, zMax: 1 }], prepared.pad,
    );

    if (geo) {
      const posAttr = geo.getAttribute("position");
      const triangleCount = geo.getIndex()
        ? Math.floor(geo.getIndex()!.count / 3)
        : Math.floor(posAttr.count / 3);
      debugThreeLog("OutlineFrame3D.build", {
        build_ms: +(performance.now() - buildStart).toFixed(2),
        outline_width_mm: outlineWidth,
        outline_width_px: prepared.expansionPixels,
        grid_w: prepared.originalWidth,
        grid_h: prepared.originalHeight,
        padded_w: prepared.paddedWidth,
        padded_h: prepared.paddedHeight,
        rect_count: rects.length,
        vertex_count: posAttr.count,
        triangle_count: triangleCount,
      });
    }

    return geo;
  }, [
    enabled,
    frame,
    backingPlateMesh,
    sourceMeshes,
    outlineWidth,
    innerOutlineWidth,
    rasterCellSize,
    fillInteriorHoles,
    previewSpace,
  ]);

  useEffect(() => {
    cancelPendingOutlineFrameGeometryDispose(geometry);
    return () => scheduleOutlineFrameGeometryDispose(geometry);
  }, [geometry]);

  const clipped = useMemo(() => {
    if (!geometry || !frame?.stepped || !separateBacking || through) return null;
    return displayFrameBands(frame, false).map((band) => {
      const part = new THREE.BufferGeometry();
      part.setAttribute("position", new THREE.BufferAttribute(clipSteppedFrame(frame, band), 3));
      part.setIndex(frame.indices);
      part.computeVertexNormals();
      return part;
    });
  }, [geometry, frame, separateBacking, through]);

  useEffect(() => {
    clipped?.forEach(cancelPendingOutlineFrameGeometryDispose);
    return () => clipped?.forEach(scheduleOutlineFrameGeometryDispose);
  }, [clipped]);

  if (!geometry) return null;
  const plan = resolveOutlinePreviewZPlan({
    modelMaxZ, spacerThick, separateBacking: separateBacking && !through, isDoubleSided,
  });
  const bands = frame ? displayFrameBands(frame, !separateBacking || through) : [
    ...(plan.backingInterval ? [{ ...plan.backingInterval, owner: "backing" }] : []),
    ...plan.outlineIntervals.map((interval) => ({ ...interval, owner: "outline" })),
  ];

  const backingMatColor = backingRgba
    ? new THREE.Color().setRGB(backingRgba[0] / 255, backingRgba[1] / 255, backingRgba[2] / 255, THREE.SRGBColorSpace)
    :
    backingPlateMesh &&
    !Array.isArray(backingPlateMesh.material) &&
    "color" in backingPlateMesh.material &&
    backingPlateMesh.material.color instanceof THREE.Color
      ? backingPlateMesh.material.color
      : BACKING_SUPPORT_DEFAULT_COLOR;

  return (
    <group name={frame ? "Outline" : "Outline (approximate)"}>
      {bands.map(({ owner, zMin, zMax }, index) => (
        <mesh key={owner + zMin} name={owner} geometry={clipped?.[index] ?? geometry}
          position={[0, 0, zMin]} scale={[1, 1, zMax - zMin]} dispose={null}>
          {owner === "backing" ? (
            <meshLambertMaterial color={backingMatColor} side={THREE.DoubleSide} />
          ) : (
            <meshStandardMaterial color={backingMatColor}
              roughness={OUTLINE_MATERIAL_ROUGHNESS} metalness={OUTLINE_MATERIAL_METALNESS}
              side={THREE.DoubleSide} />
          )}
        </mesh>
      ))}
    </group>
  );
}
