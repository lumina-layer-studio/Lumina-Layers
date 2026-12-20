import { describe, it, expect, beforeEach } from "vitest";
import * as fc from "fast-check";
import { useSettingsStore, DEFAULT_SETTINGS } from "../stores/settingsStore";
import type { SettingsState } from "../stores/settingsStore";

// ========== Helpers ==========

function resetStore() {
  useSettingsStore.setState({ ...DEFAULT_SETTINGS });
  localStorage.clear();
}

// ========== Generators ==========

const arbPaletteMode = fc.constantFrom("swatch" as const, "card" as const);

// ========== Property 1: paletteMode persistence round-trip ==========

// **Validates: Requirements 1.1, 1.2, 1.3**
describe("Feature: swatch-style-toggle, Property 1: paletteMode persistence round-trip", () => {
  beforeEach(() => {
    resetStore();
  });

  it.each(["swatch", "card"] as const)(
    "setPaletteMode(%s) updates the store and persists to localStorage",
    (mode) => {
      useSettingsStore.getState().setPaletteMode(mode);

      expect(useSettingsStore.getState().paletteMode).toBe(mode);
      const raw = localStorage.getItem("lumina-settings");
      expect(raw).not.toBeNull();
      const persisted: SettingsState = JSON.parse(raw!).state;
      expect(persisted.paletteMode).toBe(mode);
    },
  );

  it("sequential paletteMode changes always reflect the last written value", () => {
    fc.assert(
      fc.property(
        fc.array(arbPaletteMode, { minLength: 1, maxLength: 20 }),
        (modes) => {
          // Reset before each iteration
          localStorage.clear();
          useSettingsStore.setState({ ...DEFAULT_SETTINGS });

          // Apply a sequence of mode changes
          for (const mode of modes) {
            useSettingsStore.getState().setPaletteMode(mode);
          }

          const lastMode = modes[modes.length - 1];

          // Store state should reflect the last value
          expect(useSettingsStore.getState().paletteMode).toBe(lastMode);

          // localStorage should also reflect the last value
          const raw = localStorage.getItem("lumina-settings");
          expect(raw).not.toBeNull();
          const persisted: SettingsState = JSON.parse(raw!).state;
          expect(persisted.paletteMode).toBe(lastMode);
        }
      ),
      { numRuns: 100 }
    );
  });

  it("default paletteMode is 'swatch' (Req 1.1)", () => {
    // Verify the default value from DEFAULT_SETTINGS
    expect(DEFAULT_SETTINGS.paletteMode).toBe("swatch");

    // Verify a fresh store has the default
    localStorage.clear();
    useSettingsStore.setState({ ...DEFAULT_SETTINGS });
    expect(useSettingsStore.getState().paletteMode).toBe("swatch");
  });
});
