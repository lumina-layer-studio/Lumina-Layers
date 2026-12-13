import { describe, it, expect } from "vitest";
import { isCardModeAvailable } from "../utils/cardUtils";

// ========== Tests ==========

describe("Feature: swatch-style-toggle, Property 3: card mode availability", () => {
  /** **Validates: Requirements 4.5** */
  it.each([
    ["Merged", false],
    ["merged", false],
    ["MERGED", false],
    ["", false],
    ["BW (Black & White)", true],
    ["4-Color", true],
    ["6-Color (CMYWGK 1296)", true],
    ["8-Color Max", true],
  ])("isCardModeAvailable(%j) is %s", (colorMode, expected) => {
    expect(isCardModeAvailable(colorMode)).toBe(expected);
  });
});
