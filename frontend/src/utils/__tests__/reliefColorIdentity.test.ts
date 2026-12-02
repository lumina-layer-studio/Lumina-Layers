import { describe, expect, it } from "vitest";
import type { PaletteEntry } from "../../api/types";
import { computeAutoHeightMap, normalizeReliefHeightMap, reliefHeightKeys } from "../colorUtils";

function swatch(matched_hex: string, pixel_count: number, pixelsForSharedIdentity: number): PaletteEntry {
  return {
    matched_hex, quantized_hex: matched_hex, pixel_count, percentage: 50,
    height_keys: ["123456"], height_key_counts: { "123456": pixelsForSharedIdentity },
  };
}

describe("relief height keyed by original colour identity", () => {
  it("uses the most frequent display colour for each original identity after recolouring", () => {
    const black = swatch("000000", 100, 10);
    const white = swatch("ffffff", 30, 20);
    const heights = computeAutoHeightMap([black, white], "darker-higher", 2, 0.2, {
      " #FFFFFF ": "#000000",
      "#000000": "#ffffff",
    });
    expect(heights).toEqual({ "123456": 2 });
  });

  it("keeps the same tied result if palette order changes", () => {
    const black = swatch("000000", 100, 10);
    const white = swatch("ffffff", 10, 10);
    expect(computeAutoHeightMap([white, black], "lighter-higher", 2, 0.2)).toEqual({ "123456": 0.2 });
    expect(computeAutoHeightMap([black, white], "lighter-higher", 2, 0.2)).toEqual({ "123456": 0.2 });
  });

  it("normalizes older height-map keys and collapses duplicate palette identities", () => {
    expect(normalizeReliefHeightMap({ " #ABCDEF ": 0.3, "aa0000": 1.2 }, true))
      .toEqual({ "#abcdef": 0.3, "#aa0000": 1.2 });
    expect(reliefHeightKeys({ ...swatch("ffffff", 20, 10), height_keys: ["#ABCDEF", "abcdef", " 123456 "] }))
      .toEqual(["abcdef", "123456"]);
  });
});
