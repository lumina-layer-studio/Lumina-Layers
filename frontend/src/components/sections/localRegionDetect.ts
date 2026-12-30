import type { PreviewCanvasBuffer } from '../ui/previewHoverInspectorUtils';
import { mapPixelToBufferCoordinate } from '../ui/previewHoverInspectorUtils';

/**
 * Client-side connected-component detection for instant click selection.
 * 前端本地连通块检测，用于点击瞬间立即给出精确选区。
 *
 * The backend ``/region-detect`` runs an authoritative connected-components
 * pass on ``matched_rgb``. For instant feedback we reproduce the exact same
 * result in the browser: flood-fill (4-connectivity, strict same-colour) from
 * the clicked pixel over the *un-highlighted* preview buffer, then trace the
 * component's pixel-grid boundary into world coordinates. Because the buffer
 * is the rendered ``matched_rgb`` before any highlight blend, the colour match
 * is identical to the backend's, so the optimistic outline is *accurate* — not
 * the "every same-coloured pixel across the canvas" approximation.
 * 后端 region-detect 在 matched_rgb 上跑权威连通块。为了即时反馈，我们在浏览器
 * 里复现同样的结果：以点击像素为种子做 4 连通严格同色 flood-fill，再把该连通块
 * 的像素网格边界转换为世界坐标轮廓。由于 buffer 是未高亮的 matched_rgb 渲染图，
 * 颜色判定与后端一致，因此乐观轮廓是**精确**的，而不是"全图同色"的近似。
 */

export interface LocalRegionResult {
  /** Bounding-box aligned world-space contour polygons (mm, y-up). */
  polygons: number[][][];
  /** Buffer-space pixel count of the component. */
  pixelCount: number;
  /** Buffer-space bounding box [x, y, w, h]. */
  bbox: [number, number, number, number];
  /** Exact component membership for optimistic union operations. */
  mask: Uint8Array;
  /** Seed colour sampled from the unhighlighted preview. */
  colorHex: string;
  /** Buffer-space seed coordinate. */
  anchor: [number, number];
}

interface FloodFillOptions {
  pixelX: number;
  pixelY: number;
  naturalWidth: number;
  naturalHeight: number;
  /** Physical preview width in mm used to map pixels → world coordinates. */
  previewWidthMm: number;
}

/**
 * Detect the connected component under the clicked pixel using a local
 * flood-fill, and return its boundary as world-space polygons.
 * 用本地 flood-fill 检测点击像素所在连通块，返回其世界坐标边界轮廓。
 *
 * Returns ``null`` when the buffer is unavailable, the click is out of range,
 * or the clicked pixel is transparent (background).
 * buffer 不可用、点击越界或点击在透明背景上时返回 ``null``。
 */
export function detectLocalRegionContours(
  previewBuffer: PreviewCanvasBuffer | null,
  options: FloodFillOptions,
  cachedImage?: ImageData,
): LocalRegionResult | null {
  if (!previewBuffer) return null;
  const { width, height, context } = previewBuffer;
  if (width <= 0 || height <= 0) return null;

  const { pixelX, pixelY, naturalWidth, naturalHeight, previewWidthMm } = options;
  const bx = mapPixelToBufferCoordinate(pixelX, naturalWidth, width);
  const by = mapPixelToBufferCoordinate(pixelY, naturalHeight, height);
  if (bx < 0 || by < 0 || bx >= width || by >= height) return null;

  let image: ImageData;
  try {
    image = cachedImage ?? context.getImageData(0, 0, width, height);
  } catch {
    return null;
  }
  const data = image.data;
  if (!data || data.length < width * height * 4) return null;

  const seedIndex = (by * width + bx) * 4;
  const seedAlpha = data[seedIndex + 3];
  if (seedAlpha === undefined || seedAlpha <= 8) return null; // transparent background
  const seedR = data[seedIndex];
  const seedG = data[seedIndex + 1];
  const seedB = data[seedIndex + 2];
  if (seedR === undefined || seedG === undefined || seedB === undefined) return null;

  // 4-connectivity BFS over strict same-colour, opaque pixels.
  // 4 连通 BFS：严格同色且不透明的像素。
  const visited = new Uint8Array(width * height);
  const stack = new Int32Array(width * height);
  let stackSize = 0;
  const seedPixel = by * width + bx;
  visited[seedPixel] = 1;
  stack[stackSize++] = seedPixel;

  let pixelCount = 0;
  let minX = bx;
  let maxX = bx;
  let minY = by;
  let maxY = by;

  while (stackSize > 0) {
    const current = stack[--stackSize];
    const cx = current % width;
    const cy = (current / width) | 0;
    pixelCount += 1;
    if (cx < minX) minX = cx;
    if (cx > maxX) maxX = cx;
    if (cy < minY) minY = cy;
    if (cy > maxY) maxY = cy;

    // neighbours: left, right, up, down
    // 邻居：左、右、上、下
    if (cx > 0) stackSize = pushNeighbour(current - 1);
    if (cx < width - 1) stackSize = pushNeighbour(current + 1);
    if (cy > 0) stackSize = pushNeighbour(current - width);
    if (cy < height - 1) stackSize = pushNeighbour(current + width);
  }

  function pushNeighbour(pixel: number): number {
    if (visited[pixel]) return stackSize;
    const offset = pixel * 4;
    if (
      data[offset + 3] > 8 &&
      data[offset] === seedR &&
      data[offset + 1] === seedG &&
      data[offset + 2] === seedB
    ) {
      visited[pixel] = 1;
      stack[stackSize] = pixel;
      return stackSize + 1;
    }
    return stackSize;
  }

  if (pixelCount === 0) return null;

  // Trace the pixel-grid boundary of the component (edges touching
  // background / outside), simplified to collinear-reduced polygons.
  // 沿像素网格追踪连通块边界（与背景/外部相邻的边），并做共线化简。
  const polygons = traceBoundaryPolygons(
    visited,
    width,
    height,
    minX,
    minY,
    maxX,
    maxY,
    previewWidthMm,
  );
  if (polygons.length === 0) return null;

  return {
    polygons,
    pixelCount,
    bbox: [minX, minY, maxX - minX + 1, maxY - minY + 1],
    mask: visited,
    colorHex: [seedR, seedG, seedB]
      .map((value) => value.toString(16).padStart(2, '0'))
      .join(''),
    anchor: [bx, by],
  };
}

export function traceBoundaryPolygons(
  filled: Uint8Array,
  width: number,
  height: number,
  minX: number,
  minY: number,
  maxX: number,
  maxY: number,
  previewWidthMm: number,
): number[][][] {
  const pixelScale = previewWidthMm / width;
  const boxWidth = maxX - minX + 1;
  const boxHeight = maxY - minY + 1;
  const stride = boxWidth + 1;
  const vertexCount = stride * (boxHeight + 1);

  // Directed boundary edges only leave in 4 cardinal directions.
  // Bit order matches top-to-bottom, left-to-right scan insertion order
  // (1: -x, 2: -y, 4: +y, 8: +x), so LIFO pop takes the highest set bit.
  const dirMask = new Uint8Array(vertexCount);
  let order = new Int32Array(Math.min(vertexCount, 8192));
  let orderLen = 0;

  const addEdge = (v: number, bit: number) => {
    const prev = dirMask[v];
    if (prev === 0) {
      if (orderLen === order.length) {
        const grown = new Int32Array(order.length * 2);
        grown.set(order);
        order = grown;
      }
      order[orderLen++] = v;
    }
    dirMask[v] = prev | bit;
  };

  for (let y = minY; y <= maxY; y += 1) {
    const rowOffset = y * width;
    const hasUp = y > 0;
    const hasDown = y + 1 < height;
    const lyStride = (y - minY) * stride;
    for (let x = minX; x <= maxX; x += 1) {
      const idx = rowOffset + x;
      if (filled[idx] !== 1) continue;
      const topLeft = lyStride + (x - minX);
      const topRight = topLeft + 1;
      const bottomLeft = topLeft + stride;
      const bottomRight = bottomLeft + 1;
      if (!hasUp || filled[idx - width] !== 1) addEdge(topLeft, 8);
      if (x + 1 >= width || filled[idx + 1] !== 1) addEdge(topRight, 4);
      if (!hasDown || filled[idx + width] !== 1) addEdge(bottomRight, 1);
      if (x <= 0 || filled[idx - 1] !== 1) addEdge(bottomLeft, 2);
    }
  }

  const loops: number[][][] = [];
  const guardLimit = boxWidth * boxHeight * 8 + 16;
  const worldHeightMm = previewWidthMm * (height / width);
  let loopBuf = new Int32Array(Math.min(Math.max(orderLen, 16), 4096));
  let cursor = 0;

  for (;;) {
    while (cursor < orderLen && dirMask[order[cursor]] === 0) cursor += 1;
    if (cursor >= orderLen) break;
    const start = order[cursor];
    let loopLen = 0;
    loopBuf[loopLen++] = start;
    let current = start;
    let guard = 0;
    for (;;) {
      const mask = dirMask[current];
      if (mask === 0) break;
      let bit: number;
      let next: number;
      if (mask & 8) {
        bit = 8;
        next = current + 1;
      } else if (mask & 4) {
        bit = 4;
        next = current + stride;
      } else if (mask & 2) {
        bit = 2;
        next = current - stride;
      } else {
        bit = 1;
        next = current - 1;
      }
      dirMask[current] = mask ^ bit;
      current = next;
      guard += 1;
      if (current === start) break;
      if (loopLen === loopBuf.length) {
        const grown = new Int32Array(loopBuf.length * 2);
        grown.set(loopBuf);
        loopBuf = grown;
      }
      loopBuf[loopLen++] = current;
      if (guard > guardLimit) break;
    }
    const simplified = simplifyCollinearVertices(loopBuf, loopLen, stride);
    if (simplified.length >= 3) {
      const worldLoop = new Array<number[]>(simplified.length);
      for (let i = 0; i < simplified.length; i += 1) {
        const v = simplified[i];
        const lx = v % stride;
        const ly = (v / stride) | 0;
        worldLoop[i] = [(minX + lx) * pixelScale, worldHeightMm - (minY + ly) * pixelScale];
      }
      loops.push(worldLoop);
    }
  }

  return loops;
}

function simplifyCollinearVertices(
  rawVertices: Int32Array,
  rawLength: number,
  stride: number,
): Int32Array {
  if (rawLength < 3) return rawVertices.subarray(0, rawLength);
  let points = new Int32Array(rawLength);
  let len = 0;
  for (let i = 0; i < rawLength; i += 1) {
    const v = rawVertices[i];
    if (len > 0 && points[len - 1] === v) continue;
    points[len++] = v;
  }
  let scratch = new Int32Array(len);
  let changed = true;
  while (changed && len >= 3) {
    changed = false;
    let nextLen = 0;
    for (let i = 0; i < len; i += 1) {
      const prev = points[i === 0 ? len - 1 : i - 1];
      const curr = points[i];
      const following = points[i + 1 === len ? 0 : i + 1];
      const ax = prev % stride;
      const ay = (prev / stride) | 0;
      const bx = curr % stride;
      const by = (curr / stride) | 0;
      const cx = following % stride;
      const cy = (following / stride) | 0;
      if ((bx - ax) * (cy - by) === (by - ay) * (cx - bx)) {
        changed = true;
        continue;
      }
      scratch[nextLen++] = curr;
    }
    const tmp = points;
    points = scratch;
    scratch = tmp;
    len = nextLen;
  }
  return points.subarray(0, len);
}
