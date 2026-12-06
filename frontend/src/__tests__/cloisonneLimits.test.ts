import { describe, expect, it } from "vitest";
import { cloisonneProcess } from "../utils/cloisonneLimits";

const defaults = {
  nozzleSize: "0.4", layerHeightMm: .08, slicer: "BambuStudio", wireSource: "structural",
  wireProfile: "bevel", fillMode: "printed", enamelMode: "auto", wireHeightMm: .4,
} as const;

describe("cloisonné process recommendations", () => {
  it.each([
    ["0.4", .74, .64, .46], ["0.25 mm", .46, .4, .30], ["0.2", .40, .34, .24],
    ["0.6", 1.06, .90, .68],
  ] as const)("matches the crown and single-wall widths for %s", (nozzleSize, structural, lineart, flat) => {
    expect(cloisonneProcess({ ...defaults, nozzleSize }).recommendedWireWidthMm).toBe(structural);
    expect(cloisonneProcess({ ...defaults, nozzleSize, wireSource: "svg" }).recommendedWireWidthMm).toBe(lineart);
    for (const slicer of ["BambuStudio", "OrcaSlicer"]) {
      expect(cloisonneProcess({ ...defaults, nozzleSize, slicer, wireProfile: "flat", wireSource: "lineart", fillMode: "empty" }).recommendedWireWidthMm).toBe(flat);
    }
  });
  it("uses Classic only for verified Bambu wire and fill combinations", () => {
    for (const wireSource of ["structural","svg","custom","lineart","palette"] as const) {
      for (const fillMode of ["printed","empty"] as const) {
        for (const enamelMode of ["auto","optical","flat"] as const) {
          const ctx = {...defaults, fillMode, wireSource, enamelMode};
          const classic = (fillMode === "empty" && ["lineart","custom"].includes(wireSource)) ||
            (fillMode === "printed" && wireSource === "custom" && enamelMode === "flat");
          expect(cloisonneProcess(ctx).wallGenerator).toBe(classic ? "classic" : "arachne");
          expect(cloisonneProcess({...ctx, slicer:"OrcaSlicer"}).wallGenerator).toBe("arachne");
        }
      }
    }
  });
  it.each([[.08,.4,.8,.96], [.12,.36,.84,.96], [.06,.42,.78,.96], [NaN,.4,.8,.96]])(
    "snaps relief to whole layers at %s mm", (layerHeightMm, printed, empty, max) => {
      const ctx = {...defaults, layerHeightMm};
      expect(cloisonneProcess(ctx)).toMatchObject({recommendedWireHeightMm: printed, maxWireHeightMm: max, minWireWidthMm:.22});
      expect(cloisonneProcess({...ctx, fillMode:"empty"}).recommendedWireHeightMm).toBe(empty);
    });
});
