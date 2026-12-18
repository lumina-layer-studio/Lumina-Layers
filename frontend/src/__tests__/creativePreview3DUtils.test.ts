import { describe, expect, it } from "vitest";
import {
  COATING_HEIGHT_STEP_MM,
  MAX_COATING_HEIGHT_MM,
  MIN_COATING_HEIGHT_MM,
  normalizeCoatingHeightMm,
} from "../constants/coating";
import {
  computeCoatingPreviewLayers,
  mapHeightmapGrayscaleToHeights,
  quantizeCoatingHeightMm,
} from "../components/creativePreview3DUtils";

describe("mapHeightmapGrayscaleToHeights", () => {
  it("maps black through white to the requested lightweight relief range", () => {
    const heights = mapHeightmapGrayscaleToHeights(
      new Uint8Array([0, 128, 255]),
      0.08,
      3.0,
    );

    expect(Array.from(heights)).toEqual([
      expect.closeTo(0.08, 5),
      expect.closeTo(0.08 + (128 / 255) * 2.92, 5),
      expect.closeTo(3.0, 5),
    ]);
  });
});

describe("computeCoatingPreviewLayers", () => {
  it("returns no geometry when coating is disabled or non-positive", () => {
    for (const disabledHeight of [0, -0.08, Number.NaN]) {
      expect(quantizeCoatingHeightMm(disabledHeight, 0.08)).toBe(0);
      expect(computeCoatingPreviewLayers({
        coatingHeightMm: disabledHeight,
        layerHeightMm: 0.08,
        structureMode: "Single-sided",
        enableRelief: false,
        spacerThickMm: 1.2,
        visibleColorHeightMm: 0.4,
      })).toEqual([]);
    }
  });

  it("places one coating below a single-sided model", () => {
    expect(computeCoatingPreviewLayers({
      coatingHeightMm: 0.08,
      layerHeightMm: 0.08,
      structureMode: "Single-sided",
      enableRelief: false,
      spacerThickMm: 1.2,
      visibleColorHeightMm: 0.4,
    })).toEqual([{ zMin: -0.08, zMax: 0 }]);
  });

  it("places a face-up coating above the backing and the optical stack", () => {
    expect(computeCoatingPreviewLayers({
      coatingHeightMm: 0.08,
      layerHeightMm: 0.08,
      structureMode: "Single-sided",
      faceUp: true,
      enableRelief: false,
      spacerThickMm: 1.2,
      visibleColorHeightMm: 0.4,
    })).toEqual([{ zMin: 1.6, zMax: 1.68 }]);
  });

  it("wraps both exposed faces of a double-sided model", () => {
    expect(computeCoatingPreviewLayers({
      coatingHeightMm: 0.08,
      layerHeightMm: 0.08,
      structureMode: "Double-sided",
      enableRelief: false,
      spacerThickMm: 1.2,
      visibleColorHeightMm: 0.4,
    })).toEqual([
      { zMin: -0.48, zMax: -0.4 },
      { zMin: 1.6, zMax: 1.68 },
    ]);
  });

  it("snaps half-step coating inputs up to the shared 0.02 mm physical grid", () => {
    expect(quantizeCoatingHeightMm(0.01, 0.08)).toBe(MIN_COATING_HEIGHT_MM);
    expect(quantizeCoatingHeightMm(0.15, 0.08)).toBe(0.16);
    expect(quantizeCoatingHeightMm(0.17, 0.08)).toBe(0.18);
    expect(quantizeCoatingHeightMm(0.19, 0.08)).toBe(0.2);
    expect(quantizeCoatingHeightMm(0.3, 0.08)).toBe(MAX_COATING_HEIGHT_MM);
  });

  it("matches exported physical thickness across all 9 grid heights, multiple main layers, and all orientations", () => {
    const gridHeights = Array.from(
      { length: Math.round((MAX_COATING_HEIGHT_MM - MIN_COATING_HEIGHT_MM) / COATING_HEIGHT_STEP_MM) + 1 },
      (_, index) => Math.round((MIN_COATING_HEIGHT_MM + index * COATING_HEIGHT_STEP_MM) * 100) / 100,
    );
    expect(gridHeights).toEqual([0.04, 0.06, 0.08, 0.1, 0.12, 0.14, 0.16, 0.18, 0.2]);

    const mainLayerHeights = [0.04, 0.06, 0.08, 0.1, 0.12];
    const orientations = [
      { name: "down", structureMode: "Single-sided", faceUp: false, expectedCount: 1 },
      { name: "up", structureMode: "Single-sided", faceUp: true, expectedCount: 1 },
      { name: "double", structureMode: "Double-sided", faceUp: false, expectedCount: 2 },
    ] as const;

    for (const thickness of gridHeights) {
      const exportedThickness = normalizeCoatingHeightMm(thickness);
      expect(exportedThickness).toBe(thickness);
      for (const layerHeightMm of mainLayerHeights) {
        expect(quantizeCoatingHeightMm(thickness, layerHeightMm)).toBe(exportedThickness);
        for (const orientation of orientations) {
          const layers = computeCoatingPreviewLayers({
            coatingHeightMm: thickness,
            layerHeightMm,
            structureMode: orientation.structureMode,
            faceUp: orientation.faceUp,
            enableRelief: false,
            spacerThickMm: 1.2,
            visibleColorHeightMm: 0.4,
          });
          expect(layers).toHaveLength(orientation.expectedCount);
          for (const layer of layers) {
            expect(layer.zMax - layer.zMin).toBeCloseTo(exportedThickness, 6);
          }
          if (orientation.name === "down") {
            expect(layers[0].zMax).toBe(0);
            expect(layers[0].zMin).toBeCloseTo(-exportedThickness, 6);
          } else if (orientation.name === "up") {
            expect(layers[0].zMin).toBeCloseTo(1.6, 6);
            expect(layers[0].zMax).toBeCloseTo(1.6 + exportedThickness, 6);
          } else {
            expect(layers[0].zMax).toBeCloseTo(-0.4, 6);
            expect(layers[0].zMin).toBeCloseTo(-0.4 - exportedThickness, 6);
            expect(layers[1].zMin).toBeCloseTo(1.6, 6);
            expect(layers[1].zMax).toBeCloseTo(1.6 + exportedThickness, 6);
          }
        }
      }
    }
  });
});
