import { describe, expect, it, vi } from 'vitest';

import {
  detectLocalRegionContours,
  traceBoundaryPolygons,
} from '../components/sections/localRegionDetect';

function makeBuffer(colors: number[][][]) {
  const height = colors.length;
  const width = colors[0].length;
  const data = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      const [r, g, b, a = 255] = colors[y][x];
      const offset = (y * width + x) * 4;
      data.set([r, g, b, a], offset);
    }
  }
  return {
    width,
    height,
    context: {
      getImageData: vi.fn(() => ({ data })),
    } as unknown as CanvasRenderingContext2D,
  };
}

describe('localRegionDetect', () => {
  it('returns the exact four-connected component for immediate display', () => {
    const buffer = makeBuffer([
      [[255, 0, 0], [255, 0, 0], [0, 0, 255]],
      [[255, 0, 0], [255, 0, 0], [0, 0, 255]],
      [[0, 0, 0], [0, 0, 0], [255, 0, 0]],
    ]);

    const result = detectLocalRegionContours(buffer, {
      pixelX: 0,
      pixelY: 0,
      naturalWidth: 3,
      naturalHeight: 3,
      previewWidthMm: 3,
    });

    expect(result).not.toBeNull();
    expect(result?.pixelCount).toBe(4);
    expect(result?.colorHex).toBe('ff0000');
    expect(Array.from(result?.mask ?? [])).toEqual([
      1, 1, 0,
      1, 1, 0,
      0, 0, 0,
    ]);
    expect(result?.polygons).toHaveLength(1);
  });

  it('matches reference Map boundary tracing exactly across holes and diagonal saddles', () => {
    const width = 12;
    const height = 10;
    const filled = new Uint8Array(width * height);
    // Outer block with an inner hole plus a diagonal checkerboard saddle vertex
    for (let y = 1; y <= 7; y += 1) {
      for (let x = 1; x <= 8; x += 1) {
        filled[y * width + x] = 1;
      }
    }
    filled[3 * width + 3] = 0;
    filled[3 * width + 4] = 0;
    filled[4 * width + 5] = 0;
    filled[5 * width + 5] = 0;

    // Reference Map-based tracer
    const refTrace = (): number[][][] => {
      const minX = 1, minY = 1, maxX = 8, maxY = 7, previewWidthMm = 120;
      const pixelScale = previewWidthMm / width;
      const isFilled = (x: number, y: number) =>
        x >= 0 && y >= 0 && x < width && y < height && filled[y * width + x] === 1;
      const edges = new Map<string, Array<[number, number]>>();
      const addEdge = (x1: number, y1: number, x2: number, y2: number) => {
        const key = `${x1},${y1}`;
        const list = edges.get(key) ?? [];
        if (!edges.has(key)) edges.set(key, list);
        list.push([x2, y2]);
      };
      for (let y = minY; y <= maxY; y += 1) {
        for (let x = minX; x <= maxX; x += 1) {
          if (!isFilled(x, y)) continue;
          const lx = x - minX, ly = y - minY;
          if (!isFilled(x, y - 1)) addEdge(lx, ly, lx + 1, ly);
          if (!isFilled(x + 1, y)) addEdge(lx + 1, ly, lx + 1, ly + 1);
          if (!isFilled(x, y + 1)) addEdge(lx + 1, ly + 1, lx, ly + 1);
          if (!isFilled(x - 1, y)) addEdge(lx, ly + 1, lx, ly);
        }
      }
      const loops: Array<Array<[number, number]>> = [];
      while (edges.size > 0) {
        const startKey = edges.keys().next().value as string;
        const [sx, sy] = startKey.split(',').map(Number);
        const start: [number, number] = [sx, sy];
        const loop: Array<[number, number]> = [start];
        let current = start;
        for (;;) {
          const nextList = edges.get(`${current[0]},${current[1]}`);
          if (!nextList?.length) break;
          const next = nextList.pop()!;
          if (!nextList.length) edges.delete(`${current[0]},${current[1]}`);
          current = next;
          if (current[0] === start[0] && current[1] === start[1]) break;
          loop.push(current);
        }
        let pts = loop;
        let changed = true;
        while (changed && pts.length >= 3) {
          changed = false;
          const next: Array<[number, number]> = [];
          for (let i = 0; i < pts.length; i += 1) {
            const a = pts[(i - 1 + pts.length) % pts.length];
            const b = pts[i];
            const c = pts[(i + 1) % pts.length];
            if ((b[0] - a[0]) * (c[1] - b[1]) === (b[1] - a[1]) * (c[0] - b[0])) {
              changed = true;
              continue;
            }
            next.push(b);
          }
          pts = next;
        }
        if (pts.length >= 3) loops.push(pts);
      }
      return loops.map((loop) =>
        loop.map(([lx, ly]) => [
          (minX + lx) * pixelScale,
          previewWidthMm * (height / width) - (minY + ly) * pixelScale,
        ]),
      );
    };

    const actual = traceBoundaryPolygons(filled, width, height, 1, 1, 8, 7, 120);
    expect(actual).toEqual(refTrace());
    expect(actual.length).toBeGreaterThanOrEqual(2);
  });
});
