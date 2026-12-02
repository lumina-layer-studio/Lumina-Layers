import { describe, expect, it } from "vitest";
import { fitTargetDimensions, getTargetDimensionLimits } from "../converter/dimensions";
import { captureProjectSettings } from "../converter/project";
import { DEFAULT_SETTINGS } from "../settingsStore";

const requested = { target_width_mm: 360, target_height_mm: 240 };
const current = {
  bedSizes: [
    { label: "Wide", printer_id: "wide-bed", width_mm: 300, height_mm: 120, is_default: false },
    { label: "Default", printer_id: "square-bed", width_mm: 256, height_mm: 256, is_default: true },
  ],
  bed_label: "Default",
  aspectRatio: 1.5,
  largeFormatEnabled: false,
  projectSettings: { ...captureProjectSettings(DEFAULT_SETTINGS), printerModel: "wide-bed" },
};

describe("converter target dimensions", () => {
  it("preserves saved dimensions until the machine catalog arrives", () => {
    const waiting = { ...current, bedSizes: [] };
    expect(getTargetDimensionLimits(waiting, "square-bed")).toEqual({ width: Infinity, height: Infinity });
    expect(fitTargetDimensions(requested, waiting, "square-bed")).toEqual(requested);
  });

  it("uses the project's rectangular bed to limit both dimensions proportionally", () => {
    expect(getTargetDimensionLimits(current, "square-bed")).toEqual({ width: 180, height: 120 });
    expect(fitTargetDimensions(requested, current, "square-bed")).toEqual({
      target_width_mm: 180, target_height_mm: 120,
    });
  });

  it("clamps axes independently before an image provides an aspect ratio", () => {
    const withoutImage = { ...current, aspectRatio: null };
    expect(fitTargetDimensions(requested, withoutImage, "square-bed")).toEqual({
      target_width_mm: 300, target_height_mm: 120,
    });
  });

  it("preserves requested dimensions for large-format tiled output", () => {
    expect(fitTargetDimensions(requested, { ...current, largeFormatEnabled: true }, "square-bed")).toEqual(requested);
  });
});
