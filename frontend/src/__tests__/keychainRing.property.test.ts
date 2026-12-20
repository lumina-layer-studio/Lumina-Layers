import { describe, it, expect } from "vitest";
import * as fc from "fast-check";
import { createKeychainRingGeometry } from "../components/KeychainRing3D";

// ========== Generators ==========

/** Generate width in valid range [2, 10] mm */
const widthArb = fc.double({ min: 2, max: 10, noNaN: true, noDefaultInfinity: true });

/** Generate length in valid range [4, 15] mm */
const lengthArb = fc.double({ min: 4, max: 15, noNaN: true, noDefaultInfinity: true });

/** Generate hole in valid range [1, 5] mm */
const holeArb = fc.double({ min: 1, max: 5, noNaN: true, noDefaultInfinity: true });

// ========== Tests ==========

describe("Keychain Ring Params — Property-Based Tests", () => {
  /**
   * P12: valid width/length/hole produce non-degenerate geometry
   * **Validates: Requirements 7.4**
   *
   * For any width in [2,10], length in [4,15], hole in [1,5],
   * if hole < min(width, length), then the generated geometry
   * has vertices > 0 (non-degenerate).
   */
  it("P12: valid params with hole < min(width, length) produce non-degenerate geometry", () => {
    fc.assert(
      fc.property(widthArb, lengthArb, holeArb, (width, length, hole) => {
        // Precondition: hole must be strictly less than min(width, length)
        fc.pre(hole < Math.min(width, length));

        const geometry = createKeychainRingGeometry(width, length, hole);

        // Geometry must not be null
        expect(geometry).not.toBeNull();

        // Geometry must have vertices (non-degenerate)
        const vertexCount = geometry!.attributes.position.count;
        expect(vertexCount).toBeGreaterThan(0);
      }),
      { numRuns: 200 },
    );
  });

  /**
   * An oversized hole shrinks to 80% of the narrower of the ring radius and
   * the straight section, matching core/geometry_utils.py. Literal cases:
   * width-limited, length-limited, the 0.2 mm straight-section floor, and a
   * hole that already fits.
   */
  it.each([
    { width: 4, length: 10, hole: 5, effective: 3.2 },
    { width: 10, length: 5.5, hole: 5, effective: 0.8 },
    { width: 10, length: 4, hole: 5, effective: 0.32 },
    { width: 8, length: 15, hole: 3, effective: 3 },
  ])(
    "renders hole $hole in a $width×$length ring as a $effective mm hole",
    ({ width, length, hole, effective }) => {
      const actual = createKeychainRingGeometry(width, length, hole)!.attributes.position.array;
      const expected = createKeychainRingGeometry(width, length, effective)!.attributes.position.array;
      expect(actual.length).toBe(expected.length);
      const maxDiff = Math.max(...Array.from(actual, (value, i) => Math.abs(value - expected[i])));
      expect(maxDiff).toBeLessThan(1e-6);
    },
  );
});
