import { describe, expect, it } from "vitest";
import { computeScaleFactor, computeThicknessScale } from "../scaleUtils";

describe("non-finite resize inputs", () => {
  it.each([
    [Number.NaN, 100, 50, 50],
    [100, 100, Number.POSITIVE_INFINITY, 50],
    [100, Number.POSITIVE_INFINITY, 50, 50],
    [Number.MAX_VALUE, Number.MAX_VALUE, 0.1, 0.1],
  ])("uses the original scale for invalid dimensions %s × %s and preview %s × %s", (width, height, previewWidth, previewHeight) => {
    expect(computeScaleFactor(width, height, previewWidth, previewHeight)).toEqual({ scaleX: 1, scaleY: 1 });
  });

  it.each([
    [Number.NaN, 1],
    [1, Number.POSITIVE_INFINITY],
    [Number.MAX_VALUE, 0.1],
  ])("uses the original thickness for an invalid ratio %s / %s", (current, preview) => {
    expect(computeThicknessScale(current, preview)).toBe(1);
  });
});
