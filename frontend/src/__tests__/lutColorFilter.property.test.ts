import { describe, it, expect } from "vitest";
import * as fc from "fast-check";
import {
  matchesSearch,
  classifyHue,
  type HueCategory,
} from "../components/sections/LutColorGrid";
import type { LutColorEntry } from "../api/types";

// ========== Generators ==========

/** Generate a single RGB channel value [0, 255] */
const rgbChannel = fc.integer({ min: 0, max: 255 });

/** Generate an RGB triple */
const rgbTriple = fc.tuple(rgbChannel, rgbChannel, rgbChannel);

/**
 * Generate a consistent LutColorEntry where hex matches rgb.
 * 生成一致的 LutColorEntry，hex 与 rgb 对应。
 */
const lutColorEntry: fc.Arbitrary<LutColorEntry> = rgbTriple.map(
  ([r, g, b]) => ({
    hex:
      "#" +
      r.toString(16).padStart(2, "0") +
      g.toString(16).padStart(2, "0") +
      b.toString(16).padStart(2, "0"),
    rgb: [r, g, b] as [number, number, number],
  })
);

// ========== Valid HueCategory values (excluding "all") ==========

const VALID_HUE_CATEGORIES: HueCategory[] = [
  "red",
  "orange",
  "yellow",
  "green",
  "cyan",
  "blue",
  "purple",
  "neutral",
];

// ========== Tests ==========

describe("LUT Panel Filter Logic — Property-Based Tests", () => {
  // ================================================================
  // P7: matchesSearch correctness
  // Validates: Requirements 5.3
  // ================================================================
  describe("P7: matchesSearch correctness for hex substring and RGB exact match", () => {
    it("empty query always matches", () => {
      fc.assert(
        fc.property(lutColorEntry, (entry) => {
          expect(matchesSearch(entry, "")).toBe(true);
          expect(matchesSearch(entry, "   ")).toBe(true);
        }),
        { numRuns: 100 }
      );
    });

    it("hex substring of entry.hex always matches", () => {
      fc.assert(
        fc.property(
          lutColorEntry,
          fc.integer({ min: 0, max: 5 }),
          fc.integer({ min: 1, max: 6 }),
          (entry, start, len) => {
            const hexNoHash = entry.hex.replace("#", "").toLowerCase();
            const end = Math.min(start + len, hexNoHash.length);
            const sub = hexNoHash.slice(start, end);
            if (sub.length > 0) {
              expect(matchesSearch(entry, sub)).toBe(true);
            }
          }
        ),
        { numRuns: 200 }
      );
    });

    it("exact RGB comma format matches", () => {
      fc.assert(
        fc.property(lutColorEntry, (entry) => {
          const [r, g, b] = entry.rgb;
          const query = `${r},${g},${b}`;
          expect(matchesSearch(entry, query)).toBe(true);
        }),
        { numRuns: 200 }
      );
    });

    it("exact RGB with rgb() format matches", () => {
      fc.assert(
        fc.property(lutColorEntry, (entry) => {
          const [r, g, b] = entry.rgb;
          const query = `rgb(${r}, ${g}, ${b})`;
          expect(matchesSearch(entry, query)).toBe(true);
        }),
        { numRuns: 200 }
      );
    });

    it("non-matching RGB does not match (when hex also differs)", () => {
      fc.assert(
        fc.property(
          lutColorEntry,
          rgbTriple,
          (entry, [qr, qg, qb]) => {
            const [r, g, b] = entry.rgb;
            // Only test when RGB values actually differ
            if (r !== qr || g !== qg || b !== qb) {
              const query = `${qr},${qg},${qb}`;
              // The query might still match via hex substring, so we check:
              // if it doesn't match hex AND doesn't match RGB, result should be false
              const hexNoHash = entry.hex.replace("#", "").toLowerCase();
              const queryHexPart = query.replace("#", "").toLowerCase();
              const hexMatches = hexNoHash.includes(queryHexPart);
              if (!hexMatches) {
                expect(matchesSearch(entry, query)).toBe(false);
              }
            }
          }
        ),
        { numRuns: 200 }
      );
    });
  });

  // ================================================================
  // P8: classifyHue completeness
  // Validates: Requirements 5.4
  // ================================================================
  describe("P8: classifyHue always returns a valid HueCategory", () => {
    it("for any RGB in [0,255], classifyHue returns one of the 8 valid categories", () => {
      fc.assert(
        fc.property(rgbChannel, rgbChannel, rgbChannel, (r, g, b) => {
          const result = classifyHue(r, g, b);
          expect(VALID_HUE_CATEGORIES).toContain(result);
        }),
        { numRuns: 500 }
      );
    });

    it.each([
      [[0, 0, 0], "neutral"],
      [[255, 255, 255], "neutral"],
      [[128, 128, 128], "neutral"],
      [[30, 0, 0], "neutral"], // too dark (value < 0.15)
      [[200, 180, 180], "neutral"], // too pale (saturation < 0.2)
      [[255, 0, 0], "red"],
      [[255, 0, 64], "red"], // hue ~345 wraps back to red
      [[255, 128, 0], "orange"],
      [[255, 255, 0], "yellow"],
      [[0, 255, 0], "green"],
      [[0, 255, 255], "cyan"],
      [[0, 0, 255], "blue"],
      [[255, 0, 255], "purple"],
    ] as Array<[[number, number, number], HueCategory]>)(
      "classifies rgb %j as %s",
      ([r, g, b], expected) => {
        expect(classifyHue(r, g, b)).toBe(expected);
      },
    );
  });
});
