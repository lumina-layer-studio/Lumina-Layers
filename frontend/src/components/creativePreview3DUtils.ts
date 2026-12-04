import * as THREE from "three";

export interface CoatingPreviewLayer {
  zMin: number;
  zMax: number;
}

export interface ArtworkCellSamples {
  solidMask: Uint8Array;
  colorsSrgb: Uint8Array;
}

const ARTWORK_MASK_SUPERSAMPLE = 4;

function finiteNonNegative(value: number, fallback = 0): number {
  return Number.isFinite(value) ? Math.max(0, value) : fallback;
}

function roundMillimetres(value: number): number {
  return Math.round(value * 1_000_000) / 1_000_000;
}

function roundHalfToEven(value: number): number {
  const lower = Math.floor(value);
  const fraction = value - lower;
  if (Math.abs(fraction - 0.5) <= 1e-9) {
    return lower % 2 === 0 ? lower : lower + 1;
  }
  return Math.round(value);
}

/** Match Python's print-layer quantization for a positive coating request. */
export function quantizeCoatingHeightMm(
  coatingHeightMm: number,
  layerHeightMm: number,
): number {
  const requested = finiteNonNegative(coatingHeightMm);
  if (requested <= 0) return 0;
  const layerHeight = Number.isFinite(layerHeightMm) && layerHeightMm > 0
    ? layerHeightMm
    : 0.08;
  const layerCount = Math.max(1, roundHalfToEven(requested / layerHeight));
  return roundMillimetres(layerCount * layerHeight);
}

/** Map lightweight grayscale samples to the same physical height range as print. */
export function mapHeightmapGrayscaleToHeights(
  grayscale: Uint8Array,
  minimumHeightMm: number,
  maximumHeightMm: number,
): Float32Array {
  const minimum = finiteNonNegative(minimumHeightMm);
  const maximum = Math.max(minimum, finiteNonNegative(maximumHeightMm, minimum));
  const span = maximum - minimum;
  const heights = new Float32Array(grayscale.length);
  for (let index = 0; index < grayscale.length; index += 1) {
    heights[index] = minimum + ((grayscale[index] ?? 0) / 255) * span;
  }
  return heights;
}

/**
 * Downsample artwork into conservative occupancy cells and representative sRGB colours.
 * 将图稿超采样为保守占用格与代表性 sRGB 颜色，避免细线漏检或透明边缘变黑。
 */
export function sampleArtworkCells(
  image: CanvasImageSource,
  cellWidth: number,
  cellHeight: number,
  alphaThreshold: number,
): ArtworkCellSamples | null {
  const width = Math.max(1, Math.trunc(cellWidth));
  const height = Math.max(1, Math.trunc(cellHeight));
  const canvas = document.createElement("canvas");
  canvas.width = width * ARTWORK_MASK_SUPERSAMPLE;
  canvas.height = height * ARTWORK_MASK_SUPERSAMPLE;
  const context = canvas.getContext("2d", { willReadFrequently: true });
  if (!context) return null;

  try {
    // Magnification must not bleed neighboring alpha into a one-pixel hole.
    // Keep filtering when shrinking artwork so thin strokes retain coverage.
    if ("width" in image && "height" in image
      && Number(image.width) <= canvas.width && Number(image.height) <= canvas.height) {
      context.imageSmoothingEnabled = false;
    }
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    const rgba = context.getImageData(0, 0, canvas.width, canvas.height).data;
    const solidMask = new Uint8Array(width * height);
    const colorsSrgb = new Uint8Array(width * height * 3);
    const threshold = Math.min(255, Math.max(0, Math.trunc(alphaThreshold)));
    for (let row = 0; row < height; row += 1) {
      for (let column = 0; column < width; column += 1) {
        let bestAlpha = -1;
        let bestOffset = 0;
        for (let sampleRow = 0; sampleRow < ARTWORK_MASK_SUPERSAMPLE; sampleRow += 1) {
          for (
            let sampleColumn = 0;
            sampleColumn < ARTWORK_MASK_SUPERSAMPLE;
            sampleColumn += 1
          ) {
            const sourceX = column * ARTWORK_MASK_SUPERSAMPLE + sampleColumn;
            const sourceY = row * ARTWORK_MASK_SUPERSAMPLE + sampleRow;
            const sourceOffset = (sourceY * canvas.width + sourceX) * 4;
            const alpha = rgba[sourceOffset + 3] ?? 0;
            if (alpha > bestAlpha) {
              bestAlpha = alpha;
              bestOffset = sourceOffset;
            }
          }
        }
        const cellIndex = row * width + column;
        if (bestAlpha < threshold) continue;
        solidMask[cellIndex] = 1;
        const colorOffset = cellIndex * 3;
        colorsSrgb[colorOffset] = rgba[bestOffset] ?? 0;
        colorsSrgb[colorOffset + 1] = rgba[bestOffset + 1] ?? 0;
        colorsSrgb[colorOffset + 2] = rgba[bestOffset + 2] ?? 0;
      }
    }
    return { solidMask, colorsSrgb };
  } catch {
    return null;
  }
}

/** Each occupied sample owns a flat top and the walls exposed above its neighbors. */
export function buildHeightmapSurfaceGeometry({
  modelWidth,
  modelHeight,
  sampleWidth,
  sampleHeight,
  heights,
  skirtBaseHeightMm,
  solidCellMask,
  solidCellColorsSrgb,
}: {
  modelWidth: number;
  modelHeight: number;
  sampleWidth: number;
  sampleHeight: number;
  heights: Float32Array;
  skirtBaseHeightMm: number;
  solidCellMask?: Uint8Array;
  solidCellColorsSrgb?: Uint8Array;
}): THREE.BufferGeometry {
  const columns = Math.max(1, Math.trunc(sampleWidth));
  const rows = Math.max(1, Math.trunc(sampleHeight));
  const cellCount = columns * rows;
  if (heights.length !== cellCount) {
    throw new Error("Heightmap sample count does not match its grid dimensions");
  }
  if (solidCellMask && solidCellMask.length !== cellCount) {
    throw new Error("Artwork mask count does not match its heightmap cells");
  }
  if (
    solidCellColorsSrgb
    && solidCellColorsSrgb.length !== cellCount * 3
  ) {
    throw new Error("Artwork colour count does not match its heightmap cells");
  }

  const baseHeight = Number.isFinite(skirtBaseHeightMm)
    ? Math.fround(Math.max(0, skirtBaseHeightMm))
    : 0;
  const cellHeights = new Float32Array(cellCount);
  for (let index = 0; index < cellCount; index += 1) {
    cellHeights[index] = Number.isFinite(heights[index])
      ? Math.max(baseHeight, heights[index])
      : baseHeight;
  }
  const isSolidCell = (row: number, column: number): boolean => (
    row >= 0
    && row < rows
    && column >= 0
    && column < columns
    && (!solidCellMask || solidCellMask[row * columns + column] !== 0)
  );
  const visibleHeight = (row: number, column: number): number => (
    isSolidCell(row, column) ? cellHeights[row * columns + column] : baseHeight
  );

  let topCount = 0;
  let wallCount = 0;
  for (let row = 0; row < rows; row += 1) {
    for (let column = 0; column < columns; column += 1) {
      if (!isSolidCell(row, column)) continue;
      topCount += 1;
      const height = cellHeights[row * columns + column];
      if (height > visibleHeight(row - 1, column)) wallCount += 1;
      if (height > visibleHeight(row, column + 1)) wallCount += 1;
      if (height > visibleHeight(row + 1, column)) wallCount += 1;
      if (height > visibleHeight(row, column - 1)) wallCount += 1;
    }
  }

  // Exact-size typed buffers avoid amplifying the bounded grid into large JS
  // arrays and extra BufferAttribute copies. Each face owns its hard normals.
  const vertexCount = (topCount + wallCount) * 4;
  const positions = new Float32Array(vertexCount * 3);
  // Axis-aligned flat normals are exact in normalized signed bytes.
  const normals = new Int8Array(vertexCount * 3);
  const topHeights = new Float32Array(vertexCount);
  const uvs = new Float32Array(vertexCount * 2);
  const colors = new Float32Array(vertexCount * 3).fill(1);
  // WebGL2 reserves the largest 16-bit index for primitive restart.
  const indices = vertexCount >= 65_536
    ? new Uint32Array((topCount + wallCount) * 6)
    : new Uint16Array((topCount + wallCount) * 6);
  const addQuad = (
    faceIndex: number,
    points: number[],
    quadUvs: number[],
    normalX: number,
    normalY: number,
    normalZ: number,
    color?: THREE.Color,
  ): void => {
    const vertexStart = faceIndex * 4;
    topHeights.fill(points[2], vertexStart, vertexStart + 4);
    positions.set(points, vertexStart * 3);
    uvs.set(quadUvs, vertexStart * 2);
    for (let corner = 0; corner < 4; corner += 1) {
      const offset = (vertexStart + corner) * 3;
      normals[offset] = normalX * 127;
      normals[offset + 1] = normalY * 127;
      normals[offset + 2] = normalZ * 127;
      if (color) {
        colors[offset] = color.r;
        colors[offset + 1] = color.g;
        colors[offset + 2] = color.b;
      }
    }
    indices.set([
      vertexStart, vertexStart + 1, vertexStart + 2,
      vertexStart, vertexStart + 2, vertexStart + 3,
    ], faceIndex * 6);
  };

  let topFace = 0;
  let wallFace = topCount;
  const wallColor = new THREE.Color();
  for (let row = 0; row < rows; row += 1) {
    const topV = 1 - row / rows;
    const bottomV = 1 - (row + 1) / rows;
    const topY = (topV - 0.5) * modelHeight;
    const bottomY = (bottomV - 0.5) * modelHeight;
    for (let column = 0; column < columns; column += 1) {
      if (!isSolidCell(row, column)) continue;
      const leftU = column / columns;
      const rightU = (column + 1) / columns;
      const leftX = (leftU - 0.5) * modelWidth;
      const rightX = (rightU - 0.5) * modelWidth;
      const cellIndex = row * columns + column;
      const height = cellHeights[cellIndex];
      addQuad(topFace++, [
        leftX, topY, height,
        leftX, bottomY, height,
        rightX, bottomY, height,
        rightX, topY, height,
      ], [leftU, topV, leftU, bottomV, rightU, bottomV, rightU, topV], 0, 0, 1);
      const sampleU = (column + 0.5) / columns;
      const sampleV = 1 - (row + 0.5) / rows;
      const wallUvs = [sampleU, sampleV, sampleU, sampleV, sampleU, sampleV, sampleU, sampleV];
      if (solidCellColorsSrgb) {
        const colorOffset = cellIndex * 3;
        wallColor.setRGB(
          (solidCellColorsSrgb[colorOffset] ?? 255) / 255,
          (solidCellColorsSrgb[colorOffset + 1] ?? 255) / 255,
          (solidCellColorsSrgb[colorOffset + 2] ?? 255) / 255,
          THREE.SRGBColorSpace,
        );
      }
      const addWall = (
        startX: number,
        startY: number,
        endX: number,
        endY: number,
        lowerHeight: number,
        normalX: number,
        normalY: number,
      ): void => {
        if (height <= lowerHeight) return;
        addQuad(wallFace++, [
          startX, startY, height,
          endX, endY, height,
          endX, endY, lowerHeight,
          startX, startY, lowerHeight,
        ], wallUvs, normalX, normalY, 0, wallColor);
      };
      addWall(leftX, topY, rightX, topY, visibleHeight(row - 1, column), 0, 1);
      addWall(rightX, topY, rightX, bottomY, visibleHeight(row, column + 1), 1, 0);
      addWall(rightX, bottomY, leftX, bottomY, visibleHeight(row + 1, column), 0, -1);
      addWall(leftX, bottomY, leftX, topY, visibleHeight(row, column - 1), -1, 0);
    }
  }

  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  geometry.setAttribute("normal", new THREE.BufferAttribute(normals, 3, true));
  geometry.setAttribute("reliefTopZ", new THREE.BufferAttribute(topHeights, 1));
  geometry.setAttribute("uv", new THREE.BufferAttribute(uvs, 2));
  geometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));
  geometry.setIndex(new THREE.BufferAttribute(indices, 1));
  if (topCount > 0) geometry.addGroup(0, topCount * 6, 0);
  if (wallCount > 0) geometry.addGroup(topCount * 6, wallCount * 6, 1);
  geometry.computeBoundingBox();
  geometry.computeBoundingSphere();
  return geometry;
}

/** Resolve the thin translucent layers shown around the lightweight model. */
export function computeCoatingPreviewLayers({
  coatingHeightMm,
  layerHeightMm,
  structureMode,
  faceUp = false,
  enableRelief,
  spacerThickMm,
  visibleColorHeightMm,
}: {
  coatingHeightMm: number;
  layerHeightMm: number;
  structureMode: string;
  faceUp?: boolean;
  enableRelief: boolean;
  spacerThickMm: number;
  visibleColorHeightMm: number;
}): CoatingPreviewLayer[] {
  const coatingHeight = quantizeCoatingHeightMm(
    coatingHeightMm,
    layerHeightMm,
  );
  if (coatingHeight <= 0) return [];

  const colorHeight = finiteNonNegative(visibleColorHeightMm);
  const spacerHeight = finiteNonNegative(spacerThickMm);
  if (faceUp) {
    const top = spacerHeight + colorHeight;
    return [{ zMin: roundMillimetres(top), zMax: roundMillimetres(top + coatingHeight) }];
  }
  const doubleSided = structureMode.includes("Double") && !enableRelief;
  const lowerSurface = doubleSided ? -colorHeight : 0;
  const layers: CoatingPreviewLayer[] = [{
    zMin: roundMillimetres(lowerSurface - coatingHeight),
    zMax: roundMillimetres(lowerSurface),
  }];
  if (doubleSided) {
    const upperSurface = spacerHeight + colorHeight;
    layers.push({
      zMin: roundMillimetres(upperSurface),
      zMax: roundMillimetres(upperSurface + coatingHeight),
    });
  }
  return layers;
}
