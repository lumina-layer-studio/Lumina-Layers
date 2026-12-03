import { createElement } from "react";
import { cleanup, render } from "@testing-library/react";
import HeightmapReliefSurface3D from "../components/HeightmapReliefSurface3D";
import { afterEach, describe, expect, it, vi } from "vitest";
import * as THREE from "three";
import {
  buildHeightmapSurfaceGeometry,
  sampleArtworkCells,
} from "../components/creativePreview3DUtils";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function zValuesAt(
  geometry: THREE.BufferGeometry,
  x: number,
  y: number,
): number[] {
  const positions = geometry.getAttribute("position") as THREE.BufferAttribute;
  const values: number[] = [];
  for (let index = 0; index < positions.count; index += 1) {
    if (
      Math.abs(positions.getX(index) - x) < 1e-6
      && Math.abs(positions.getY(index) - y) < 1e-6
    ) {
      values.push(positions.getZ(index));
    }
  }
  return [...new Set(values.map((value) => Number(value.toFixed(6))))].sort(
    (left, right) => left - right,
  );
}

function referencedBottomVertices(
  geometry: THREE.BufferGeometry,
  baseHeight: number,
): Array<{ index: number; x: number; y: number; u: number; v: number }> {
  const positions = geometry.getAttribute("position") as THREE.BufferAttribute;
  const uvs = geometry.getAttribute("uv") as THREE.BufferAttribute;
  const index = geometry.getIndex();
  if (!index) return [];

  const referenced = new Set(Array.from(index.array));
  return [...referenced]
    .filter((vertexIndex) => Math.abs(positions.getZ(vertexIndex) - baseHeight) < 1e-6)
    .map((vertexIndex) => ({
      index: vertexIndex,
      x: positions.getX(vertexIndex),
      y: positions.getY(vertexIndex),
      u: uvs.getX(vertexIndex),
      v: uvs.getY(vertexIndex),
    }));
}

function wallTriangles(geometry: THREE.BufferGeometry): Array<{
  points: [THREE.Vector3, THREE.Vector3, THREE.Vector3];
  normal: THREE.Vector3;
}> {
  const positions = geometry.getAttribute("position") as THREE.BufferAttribute;
  const index = geometry.getIndex();
  const wallGroup = geometry.groups.find((group) => group.materialIndex === 1);
  if (!index || !wallGroup) return [];

  const triangles = [];
  for (
    let offset = wallGroup.start;
    offset < wallGroup.start + wallGroup.count;
    offset += 3
  ) {
    const points = [0, 1, 2].map((corner) => {
      const vertexIndex = index.getX(offset + corner);
      return new THREE.Vector3(
        positions.getX(vertexIndex),
        positions.getY(vertexIndex),
        positions.getZ(vertexIndex),
      );
    }) as [THREE.Vector3, THREE.Vector3, THREE.Vector3];
    const normal = new THREE.Vector3()
      .subVectors(points[1], points[0])
      .cross(new THREE.Vector3().subVectors(points[2], points[0]))
      .normalize();
    triangles.push({ points, normal });
  }
  return triangles;
}

function expectClosedWallEdge({
  triangles,
  axis,
  value,
  baseHeight,
  expectedNormal,
}: {
  triangles: ReturnType<typeof wallTriangles>;
  axis: "x" | "y";
  value: number;
  baseHeight: number;
  expectedNormal: THREE.Vector3;
}): void {
  const faces = triangles.filter(({ points }) => points.every(
    (point) => Math.abs(point[axis] - value) < 1e-6,
  ));
  expect(faces).toHaveLength(2);
  const bottomPositions = new Set<string>();
  for (const face of faces) {
    expect(face.points.some((point) => Math.abs(point.z - baseHeight) < 1e-6)).toBe(true);
    expect(face.points.some((point) => point.z > baseHeight + 1e-6)).toBe(true);
    expect(face.normal.dot(expectedNormal)).toBeGreaterThan(0.999);
    for (const point of face.points) {
      if (Math.abs(point.z - baseHeight) < 1e-6) {
        bottomPositions.add(`${point.x.toFixed(6)},${point.y.toFixed(6)}`);
      }
    }
  }
  expect(bottomPositions.size).toBe(2);
}

describe("buildHeightmapSurfaceGeometry", () => {
  it("keeps the taller owner's top Z at both ends of every vertical wall", () => {
    const geometry = buildHeightmapSurfaceGeometry({
      modelWidth: 2, modelHeight: 1, sampleWidth: 2, sampleHeight: 1,
      heights: new Float32Array([1, 14]), skirtBaseHeightMm: 0,
    });
    const tops = geometry.getAttribute("reliefTopZ");
    expect(tops).toBeDefined();
    const positions = geometry.getAttribute("position");
    for (let start = 8; start < positions.count; start += 4) {
      const z = positions.getZ(start);
      expect([0, 1, 2, 3].map((i) => tops.getX(start + i))).toEqual([z, z, z, z]);
    }
    geometry.dispose();
  });

  it("keeps a sharp three-column height change flat up to its pixel boundary", () => {
    const geometry = buildHeightmapSurfaceGeometry({
      modelWidth: 3,
      modelHeight: 3,
      sampleWidth: 3,
      sampleHeight: 3,
      heights: new Float32Array([
        0.4, 0.4, 3.2,
        0.4, 0.4, 3.2,
        0.4, 0.4, 3.2,
      ]),
      skirtBaseHeightMm: 0,
    });
    const material = new THREE.MeshBasicMaterial({ side: THREE.DoubleSide });
    const mesh = new THREE.Mesh(geometry, material);
    const raycaster = new THREE.Raycaster();
    const topHeightAt = (x: number): number | undefined => {
      raycaster.set(new THREE.Vector3(x, 0.123, 10), new THREE.Vector3(0, 0, -1));
      return raycaster.intersectObject(mesh)[0]?.point.z;
    };

    expect(topHeightAt(0.49)).toBeCloseTo(0.4, 6);
    expect(topHeightAt(0.51)).toBeCloseTo(3.2, 6);
    expect(topHeightAt(0.75)).toBeCloseTo(3.2, 6);
    const hit = raycaster.intersectObject(mesh)[0];
    expect(hit?.uv?.x).toBeCloseTo(0.75, 6);
    expect(hit?.uv?.y).toBeCloseTo((0.123 + 1.5) / 3, 6);
    expect(hit?.normal?.z).toBeCloseTo(1, 6);
    const steps = wallTriangles(geometry).filter(({ points }) => points.every(
      (point) => Math.abs(point.x - 0.5) < 1e-6,
    ));
    expect(steps).toHaveLength(6);
    for (const { points, normal } of steps) {
      expect(normal.x).toBeCloseTo(-1, 6);
      for (const point of points) {
        expect([0.4, 3.2].some((height) => Math.abs(point.z - height) < 1e-6)).toBe(true);
      }
    }

    geometry.dispose();
    material.dispose();
  });

  it("gives every exposed face a flat axis-aligned normal", () => {
    const geometry = buildHeightmapSurfaceGeometry({
      modelWidth: 3,
      modelHeight: 3,
      sampleWidth: 3,
      sampleHeight: 3,
      heights: new Float32Array([1, 2, 3, 2, 1, 2, 3, 2, 1]),
      skirtBaseHeightMm: 0,
    });
    const positions = geometry.getAttribute("position") as THREE.BufferAttribute;
    const normals = geometry.getAttribute("normal") as THREE.BufferAttribute;
    const index = geometry.getIndex()!;
    for (let offset = 0; offset < index.count; offset += 3) {
      const vertices = [0, 1, 2].map((corner) => index.getX(offset + corner));
      const points = vertices.map((vertex) => new THREE.Vector3().fromBufferAttribute(positions, vertex));
      const normal = new THREE.Vector3().subVectors(points[1], points[0])
        .cross(new THREE.Vector3().subVectors(points[2], points[0])).normalize();
      expect(Math.max(Math.abs(normal.x), Math.abs(normal.y), Math.abs(normal.z))).toBeCloseTo(1, 6);
      for (const vertex of vertices) {
        expect(new THREE.Vector3().fromBufferAttribute(normals, vertex).dot(normal)).toBeCloseTo(1, 6);
      }
    }
    geometry.dispose();
  });

  it("colours an internal step from its taller visible artwork cell", () => {
    const geometry = buildHeightmapSurfaceGeometry({
      modelWidth: 2,
      modelHeight: 1,
      sampleWidth: 2,
      sampleHeight: 1,
      heights: new Float32Array([1, 3]),
      skirtBaseHeightMm: 0,
      solidCellColorsSrgb: new Uint8Array([0, 0, 255, 255, 64, 0]),
    });
    const positions = geometry.getAttribute("position") as THREE.BufferAttribute;
    const colors = geometry.getAttribute("color") as THREE.BufferAttribute;
    const normals = geometry.getAttribute("normal") as THREE.BufferAttribute;
    const uvs = geometry.getAttribute("uv") as THREE.BufferAttribute;
    const stepVertices = Array.from({ length: positions.count }, (_, vertex) => vertex)
      .filter((vertex) => Math.abs(positions.getX(vertex)) < 1e-6 && normals.getX(vertex) < -0.99);
    expect(stepVertices.length).toBeGreaterThan(0);
    for (const vertex of stepVertices) {
      expect(colors.getX(vertex)).toBeCloseTo(1, 6);
      expect(colors.getY(vertex)).toBeCloseTo(0.051269, 5);
      expect(colors.getZ(vertex)).toBeCloseTo(0, 6);
      expect(uvs.getX(vertex)).toBeCloseTo(0.75, 6);
      expect(uvs.getY(vertex)).toBeCloseTo(0.5, 6);
      expect(positions.getZ(vertex)).toBeGreaterThanOrEqual(1);
    }
    geometry.dispose();
  });

  it("keeps the worst-case 160-square preview geometry below 16 MiB", () => {
    const edge = 160;
    const heights = Float32Array.from({ length: edge * edge }, (_, index) => (
      (Math.floor(index / edge) + index % edge) % 2 === 0 ? 1 : 3
    ));
    const geometry = buildHeightmapSurfaceGeometry({
      modelWidth: 100,
      modelHeight: 100,
      sampleWidth: edge,
      sampleHeight: edge,
      heights,
      solidCellColorsSrgb: new Uint8Array(edge * edge * 3),
      skirtBaseHeightMm: 0,
    });
    const bufferBytes = Object.values(geometry.attributes).reduce(
      (total, attribute) => total + attribute.array.byteLength,
      geometry.getIndex()?.array.byteLength ?? 0,
    );
    expect(bufferBytes).toBeLessThan(16 * 1024 * 1024);
    geometry.dispose();
  });

  it("detects thin artwork coverage and keeps colour from its most opaque sample", () => {
    const rgba = new Uint8ClampedArray(12 * 4 * 4);
    // A one-pixel stroke crosses the first two cells of a 4× supersample.
    for (let x = 2; x <= 5; x += 1) rgba.set([214, 73, 41, 180], (12 + x) * 4);
    rgba.set([10, 20, 30, 15], 0);
    vi.spyOn(HTMLCanvasElement.prototype, "getContext")
      .mockImplementation((() => ({
        drawImage: vi.fn(),
        getImageData: vi.fn(() => ({ data: rgba })),
      })) as unknown as typeof HTMLCanvasElement.prototype.getContext);

    const samples = sampleArtworkCells(
      {} as CanvasImageSource,
      3,
      1,
      11,
    );

    expect(samples?.solidMask).toEqual(new Uint8Array([1, 1, 0]));
    expect(samples?.colorsSrgb).toEqual(new Uint8Array([214, 73, 41, 214, 73, 41, 0, 0, 0]));
  });

  it.each([false, true])("chooses a restart-safe index at the 16-bit boundary (full grid: %s)", (full) => {
    const cells = 128 * 128;
    const mask = new Uint8Array(cells).fill(1);
    if (!full) mask[0] = 0;
    const geometry = buildHeightmapSurfaceGeometry({
      modelWidth: 128, modelHeight: 128, sampleWidth: 128, sampleHeight: 128,
      heights: new Float32Array(cells), skirtBaseHeightMm: 0, solidCellMask: mask,
    });
    const vertices = full ? 65_536 : 65_532;
    const indices = geometry.getIndex()!.array;
    expect(geometry.getAttribute("position").count).toBe(vertices);
    expect(indices).toBeInstanceOf(full ? Uint32Array : Uint16Array);
    expect(indices).toHaveLength(vertices / 4 * 6);
    expect(Array.from(indices.slice(-3))).toEqual([vertices - 4, vertices - 2, vertices - 1]);
    const material = new THREE.MeshBasicMaterial();
    const ray = new THREE.Raycaster(new THREE.Vector3(63.8, -63.2, 1), new THREE.Vector3(0, 0, -1));
    expect(ray.intersectObject(new THREE.Mesh(geometry, material))[0]?.faceIndex).toBe(indices.length / 3 - 1);
    material.dispose();
    geometry.dispose();
  });

  it.each([
    { width: 1, height: 3, min: [-1, 2, 0], max: [1, 6, 1] },
    { width: 3, height: 1, min: [-3, -2, 0], max: [-1, 2, 1] },
  ])("keeps only the off-center island in a $width × $height map", ({ width, height, min, max }) => {
    const geometry = buildHeightmapSurfaceGeometry({
      modelWidth: width * 2, modelHeight: height * 4, sampleWidth: width, sampleHeight: height,
      heights: new Float32Array([1, 7, 8]), solidCellMask: new Uint8Array([1, 0, 0]), skirtBaseHeightMm: 0,
    });
    expect(geometry.boundingBox?.min.toArray()).toEqual(min);
    expect(geometry.boundingBox?.max.toArray()).toEqual(max);
    for (const attribute of Object.values(geometry.attributes)) expect(attribute.count).toBe(20);
    expect(geometry.getIndex()?.count).toBe(30);
    geometry.dispose();
  });

  it("emits no faces, material groups or extent for fully transparent artwork", () => {
    const geometry = buildHeightmapSurfaceGeometry({
      modelWidth: 1, modelHeight: 1, sampleWidth: 1, sampleHeight: 1,
      heights: new Float32Array([4]), solidCellMask: new Uint8Array([0]), skirtBaseHeightMm: 0,
    });
    expect(geometry.boundingBox?.isEmpty()).toBe(true);
    expect(geometry.groups).toHaveLength(0);
    expect(geometry.getAttribute("position").count).toBe(0);
    expect(geometry.getIndex()?.count).toBe(0);
    geometry.dispose();
  });

  it("keeps image rows aligned with world-space top and bottom", () => {
    const geometry = buildHeightmapSurfaceGeometry({
      modelWidth: 4,
      modelHeight: 2,
      sampleWidth: 2,
      sampleHeight: 2,
      heights: new Float32Array([0.25, 4, 1.5, 3]),
      skirtBaseHeightMm: 0.08,
    });

    expect(zValuesAt(geometry, -2, 1)).toContain(0.25);
    expect(zValuesAt(geometry, 2, 1)).toContain(4);
    expect(zValuesAt(geometry, -2, -1)).toContain(1.5);
    expect(zValuesAt(geometry, 2, -1)).toContain(3);
    geometry.dispose();
  });

  it("closes every perimeter edge down to the lightweight relief base", () => {
    const geometry = buildHeightmapSurfaceGeometry({
      modelWidth: 4,
      modelHeight: 2,
      sampleWidth: 1,
      sampleHeight: 1,
      heights: new Float32Array([3]),
      skirtBaseHeightMm: 0.08,
    });

    expect(zValuesAt(geometry, -2, 1)).toContain(0.08);
    expect(zValuesAt(geometry, 2, 1)).toContain(0.08);
    expect(zValuesAt(geometry, -2, -1)).toContain(0.08);
    expect(zValuesAt(geometry, 2, -1)).toContain(0.08);
    expect(geometry.getIndex()?.count).toBe(30);
    const referencedBottom = referencedBottomVertices(geometry, 0.08);
    for (const [x, y] of [[-2, 1], [2, 1], [-2, -1], [2, -1]]) {
      expect(referencedBottom.some((vertex) => (
        Math.abs(vertex.x - x) < 1e-6 && Math.abs(vertex.y - y) < 1e-6
      ))).toBe(true);
    }
    const triangles = wallTriangles(geometry);
    expect(triangles).toHaveLength(8);
    expectClosedWallEdge({
      triangles, axis: "y", value: 1, baseHeight: 0.08,
      expectedNormal: new THREE.Vector3(0, 1, 0),
    });
    expectClosedWallEdge({
      triangles, axis: "x", value: 2, baseHeight: 0.08,
      expectedNormal: new THREE.Vector3(1, 0, 0),
    });
    expectClosedWallEdge({
      triangles, axis: "y", value: -1, baseHeight: 0.08,
      expectedNormal: new THREE.Vector3(0, -1, 0),
    });
    expectClosedWallEdge({
      triangles, axis: "x", value: -2, baseHeight: 0.08,
      expectedNormal: new THREE.Vector3(-1, 0, 0),
    });
    geometry.computeBoundingBox();
    expect(geometry.boundingBox?.min.z).toBeCloseTo(0.08, 5);
    geometry.dispose();
  });

  it("closes the visible artwork footprint instead of its transparent canvas", () => {
    const cellColors = new Uint8Array(9 * 3);
    cellColors.set([255, 64, 0], 4 * 3);
    const geometry = buildHeightmapSurfaceGeometry({
      modelWidth: 3,
      modelHeight: 3,
      sampleWidth: 3,
      sampleHeight: 3,
      heights: new Float32Array(9).fill(1),
      skirtBaseHeightMm: 0.08,
      // Transparent outer ring with a single visible cell in the middle.
      solidCellMask: new Uint8Array([
        0, 0, 0,
        0, 255, 0,
        0, 0, 0,
      ]),
      solidCellColorsSrgb: cellColors,
    });

    expect(geometry.getIndex()?.count).toBe(6 + 4 * 6);
    expect(geometry.groups).toEqual([
      { start: 0, count: 6, materialIndex: 0 },
      { start: 6, count: 4 * 6, materialIndex: 1 },
    ]);
    const referencedBottom = referencedBottomVertices(geometry, 0.08);
    expect(referencedBottom).toHaveLength(8);
    for (const vertex of referencedBottom) {
      expect(Math.abs(vertex.x)).toBeCloseTo(0.5, 6);
      expect(Math.abs(vertex.y)).toBeCloseTo(0.5, 6);
      // Side colours sample the adjacent visible artwork cell.
      expect(vertex.u).toBeCloseTo(0.5, 6);
      expect(vertex.v).toBeCloseTo(0.5, 6);
    }
    const colors = geometry.getAttribute("color") as THREE.BufferAttribute | undefined;
    expect(colors).toBeDefined();
    for (const vertex of referencedBottom) {
      expect(colors?.getX(vertex.index)).toBeCloseTo(1, 6);
      expect(colors?.getY(vertex.index)).toBeCloseTo(0.051269, 5);
      expect(colors?.getZ(vertex.index)).toBeCloseTo(0, 6);
    }
    geometry.dispose();
  });

  it("adds inward-facing walls around transparent holes", () => {
    const geometry = buildHeightmapSurfaceGeometry({
      modelWidth: 3,
      modelHeight: 3,
      sampleWidth: 3,
      sampleHeight: 3,
      heights: new Float32Array([1, 1, 1, 1, 4, 1, 1, 1, 1]),
      skirtBaseHeightMm: 0.08,
      solidCellMask: new Uint8Array([
        1, 1, 1,
        1, 0, 1,
        1, 1, 1,
      ]),
    });

    const ray = new THREE.Raycaster(new THREE.Vector3(0, 0, 10), new THREE.Vector3(0, 0, -1));
    const material = new THREE.MeshBasicMaterial();
    expect(ray.intersectObject(new THREE.Mesh(geometry, material))).toHaveLength(0);
    material.dispose();
    expect(geometry.boundingBox?.max.z).toBe(1);
    expect(geometry.groups).toEqual([
      { start: 0, count: 8 * 6, materialIndex: 0 },
      { start: 8 * 6, count: (12 + 4) * 6, materialIndex: 1 },
    ]);
    const referencedBottom = referencedBottomVertices(geometry, 0.08);
    for (const [x, y] of [[-0.5, 0.5], [0.5, 0.5], [-0.5, -0.5], [0.5, -0.5]]) {
      expect(referencedBottom.some((vertex) => (
        Math.abs(vertex.x - x) < 1e-6 && Math.abs(vertex.y - y) < 1e-6
      ))).toBe(true);
    }
    const triangles = wallTriangles(geometry);
    expectClosedWallEdge({
      triangles, axis: "y", value: 0.5, baseHeight: 0.08,
      expectedNormal: new THREE.Vector3(0, -1, 0),
    });
    expectClosedWallEdge({
      triangles, axis: "x", value: 0.5, baseHeight: 0.08,
      expectedNormal: new THREE.Vector3(-1, 0, 0),
    });
    expectClosedWallEdge({
      triangles, axis: "y", value: -0.5, baseHeight: 0.08,
      expectedNormal: new THREE.Vector3(0, 1, 0),
    });
    expectClosedWallEdge({
      triangles, axis: "x", value: -0.5, baseHeight: 0.08,
      expectedNormal: new THREE.Vector3(1, 0, 0),
    });
    geometry.dispose();
  });
});

describe("HeightmapReliefSurface3D", () => {
  function mockCanvasSampling(): Array<{
    image: CanvasImageSource;
    width: number;
    height: number;
    smoothed: boolean;
  }> {
    const draws: ReturnType<typeof mockCanvasSampling> = [];
    vi.spyOn(HTMLCanvasElement.prototype, "getContext")
      .mockImplementation((function (this: HTMLCanvasElement) {
        const { width, height } = this;
        const context = {
          imageSmoothingEnabled: true,
          drawImage: (image: CanvasImageSource) => {
            draws.push({
              image,
              width,
              height,
              smoothed: context.imageSmoothingEnabled,
            });
          },
          getImageData: () => {
            const data = new Uint8ClampedArray(width * height * 4).fill(255);
            return { data };
          },
        };
        return context;
      }) as unknown as typeof HTMLCanvasElement.prototype.getContext);
    return draws;
  }

  function textureForSize(width: number, height: number): THREE.Texture<HTMLImageElement> {
    return new THREE.Texture({ width, height } as HTMLImageElement);
  }

  const baseProps = {
    enabled: true,
    heightmapUrl: "/heightmap.png",
    artworkUrl: "/artwork.png",
    modelBounds: { minX: -1.5, maxX: 1.5, minY: -1.5, maxY: 1.5 },
    spacerThickMm: 1.2,
    maximumHeightMm: 3.2,
  };

  it("keeps the ready artwork and heightmap textures across spacer and height drags", () => {
    const samples = mockCanvasSampling();
    const load = vi.spyOn(THREE.TextureLoader.prototype, "load").mockImplementation((_url, loaded) => {
      const texture = textureForSize(4, 3);
      loaded?.(texture);
      return texture;
    });
    const ready = vi.fn();
    const show = (spacerThickMm: number, maximumHeightMm: number) => createElement("svg", null,
      createElement(HeightmapReliefSurface3D, { ...baseProps, spacerThickMm, maximumHeightMm, onReadyChange: ready }));
    const view = render(show(1.2, 14));
    view.rerender(show(0.24, 0.08));
    view.rerender(show(3.2, 14));
    expect(load).toHaveBeenCalledTimes(2);
    expect(samples).toHaveLength(2);
    expect(ready.mock.calls).toEqual([[true]]);
    view.unmount();
    expect(ready.mock.calls).toEqual([[true], [false]]);
  });

  it.each([[4096, 2048, 160, 80], [1, 1, 1, 1]])(
    "samples a %i by %i heightmap without blending or expanding its bounded cells",
    (width, height, expectedWidth, expectedHeight) => {
      const draws = mockCanvasSampling();
      const heightmapTexture = textureForSize(width, height);
      const artworkTexture = textureForSize(width, height);
      vi.spyOn(THREE.TextureLoader.prototype, "load").mockImplementation((url, onLoad) => {
        const texture = url === baseProps.heightmapUrl ? heightmapTexture : artworkTexture;
        onLoad?.(texture);
        return texture;
      });

      render(createElement("svg", null, createElement(HeightmapReliefSurface3D, baseProps)));

      expect(draws.find((draw) => draw.image === heightmapTexture.image)).toEqual({
        image: heightmapTexture.image,
        width: expectedWidth,
        height: expectedHeight,
        smoothed: false,
      });
      const artworkDraw = draws.find((draw) => draw.image === artworkTexture.image);
      expect(artworkDraw?.width).toBe(expectedWidth * 4);
      expect(artworkDraw?.height).toBe(expectedHeight * 4);
      expect(artworkDraw?.smoothed).toBe(width > expectedWidth * 4 || height > expectedHeight * 4);
    },
  );

});
