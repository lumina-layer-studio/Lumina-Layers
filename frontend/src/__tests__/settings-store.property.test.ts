import { describe, it, beforeEach, expect, vi } from "vitest";
import * as fc from "fast-check";
import {
  useSettingsStore,
  DEFAULT_SETTINGS,
  resolveBuildPlateSelection,
} from "../stores/settingsStore";
import type { SettingsState } from "../stores/settingsStore";
import { act, renderHook } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { I18nProvider, useI18n } from "../i18n/context";
import { translations } from "../i18n/translations";

// Exercise the real provider instead of the global test mock.
vi.unmock("../i18n/context");

// ========== Helpers ==========

function resetStore() {
  useSettingsStore.setState({ ...DEFAULT_SETTINGS });
  localStorage.clear();
}

// ========== Generators ==========

const arbSettings = fc.record({
  language: fc.constantFrom("zh" as const, "en" as const),
  theme: fc.constantFrom("light" as const, "dark" as const),
  lastLutName: fc.string({ maxLength: 100 }),
  lastColorMode: fc.constantFrom("4-Color (CMYW)", "4-Color (RYBW)", "6-Color (CMYWGK 1296)", "6-Color (RYBWGK 1296)", "8-Color Max"),
  lastModelingMode: fc.constantFrom("high-fidelity", "pixel", "vector"),
  lastBedLabel: fc.string({ maxLength: 50 }),
  cropEnabled: fc.boolean(),
  lastSlicerId: fc.string({ maxLength: 50 }),
  nozzleSize: fc.constantFrom(
    "0.2" as const,
    "0.25" as const,
    "0.4" as const,
  ),
});

// ========== Property 1: Settings persist round-trip ==========

// **Validates: Requirements 1.2, 1.3**
describe("Feature: global-settings, Property 1: Settings persist round-trip", () => {
  beforeEach(() => {
    resetStore();
  });

  it("persists deviceProfileId independently from legacy printer fields", () => {
    useSettingsStore
      .getState()
      .setDeviceProfileId("BambuStudio:bbl:bambu-lab-h2d:0.4");

    const state = useSettingsStore.getState();
    expect(state.deviceProfileId).toBe("BambuStudio:bbl:bambu-lab-h2d:0.4");
    expect(state.printerModel).toBe(DEFAULT_SETTINGS.printerModel);
    expect(state.slicerSoftware).toBe(DEFAULT_SETTINGS.slicerSoftware);
    expect(state.nozzleSize).toBe(DEFAULT_SETTINGS.nozzleSize);

    const raw = localStorage.getItem("lumina-settings");
    expect(raw).toBeTruthy();
    const persisted: { state: SettingsState } = JSON.parse(raw ?? "{}");
    expect(persisted.state.deviceProfileId).toBe(
      "BambuStudio:bbl:bambu-lab-h2d:0.4",
    );
  });

  it("defaults print-resolution preview on and persists an explicit opt-out", () => {
    expect(DEFAULT_SETTINGS.enablePrintResolutionPreview).toBe(true);

    useSettingsStore.getState().setEnablePrintResolutionPreview(false);

    expect(useSettingsStore.getState().enablePrintResolutionPreview).toBe(false);
    const raw = localStorage.getItem("lumina-settings");
    expect(raw).toBeTruthy();
    const persisted: { state: SettingsState } = JSON.parse(raw ?? "{}");
    expect(persisted.state.enablePrintResolutionPreview).toBe(false);
  });

  it("defaults the smooth Vector renderer on and persists an explicit opt-out", () => {
    expect(DEFAULT_SETTINGS.enableSmoothVectorPreview).toBe(true);

    useSettingsStore.getState().setEnableSmoothVectorPreview(false);

    expect(useSettingsStore.getState().enableSmoothVectorPreview).toBe(false);
    const raw = localStorage.getItem("lumina-settings");
    expect(raw).toBeTruthy();
    const persisted: { state: SettingsState } = JSON.parse(raw ?? "{}");
    expect(persisted.state.enableSmoothVectorPreview).toBe(false);
  });

  it("remembers build plates per slicer machine and survives nozzle changes", () => {
    const machineId = "BambuStudio:bbl:bambu-lab-h2d";
    useSettingsStore
      .getState()
      .setBuildPlateForMachine(machineId, "smooth-pei-plate");
    useSettingsStore.getState().setNozzleSize("0.2");

    const state = useSettingsStore.getState();
    expect(state.buildPlateId).toBe("smooth-pei-plate");
    expect(state.buildPlateSelections[machineId]).toBe("smooth-pei-plate");
  });

  it("falls back to the native default when a remembered plate disappears", () => {
    expect(
      resolveBuildPlateSelection(
        "OrcaSlicer:bbl:bambu-lab-p1s",
        ["textured-pei-plate", "supertack-plate"],
        "textured-pei-plate",
        { "OrcaSlicer:bbl:bambu-lab-p1s": "removed-plate" },
      ),
    ).toEqual({ plateId: "textured-pei-plate", fellBack: true });
  });

  it("writing settings to store persists them to localStorage and can be read back", () => {
    fc.assert(
      fc.property(arbSettings, (settings) => {
        // Reset before each iteration
        localStorage.clear();
        useSettingsStore.setState({ ...DEFAULT_SETTINGS });

        // Write all settings to the store
        useSettingsStore.setState(settings);

        // Read persisted data from localStorage
        const raw = localStorage.getItem("lumina-settings");
        if (!raw) return false;

        const parsed = JSON.parse(raw);
        const persisted: SettingsState = parsed.state;

        // Verify all fields round-trip correctly
        return (
          persisted.language === settings.language &&
          persisted.theme === settings.theme &&
          persisted.lastLutName === settings.lastLutName &&
          persisted.lastColorMode === settings.lastColorMode &&
          persisted.lastModelingMode === settings.lastModelingMode &&
          persisted.lastBedLabel === settings.lastBedLabel &&
          persisted.cropEnabled === settings.cropEnabled &&
          persisted.lastSlicerId === settings.lastSlicerId &&
          persisted.nozzleSize === settings.nozzleSize
        );
      }),
      { numRuns: 100 }
    );
  });
});

// ========== Property 4: language setter ==========

// **Validates: Requirements 3.2, 3.3** (theme toggling: theme.property.test.ts)
describe("Feature: global-settings, Property 4: language toggle", () => {
  beforeEach(() => {
    resetStore();
  });

  it.each([
    ["zh", "en"],
    ["en", "zh"],
  ] as const)("language %s -> %s and back persists the original", (initial, other) => {
    useSettingsStore.setState({ language: initial });

    useSettingsStore.getState().setLanguage(other);
    expect(useSettingsStore.getState().language).toBe(other);
    useSettingsStore.getState().setLanguage(initial);

    expect(useSettingsStore.getState().language).toBe(initial);
    const persisted: { state: SettingsState } = JSON.parse(localStorage.getItem("lumina-settings") ?? "{}");
    expect(persisted.state.language).toBe(initial);
  });
});

// ========== Property 2/3: I18nProvider translation lookup and fallback ==========

// **Validates: Requirements 2.1, 2.3, 2.4, 2.6**
describe("Feature: global-settings, Property 2/3: translation lookup and fallback", () => {
  beforeEach(() => {
    resetStore();
  });

  const wrapper = ({ children }: { children: ReactNode }) => createElement(I18nProvider, null, children);
  const knownKey = Object.keys(translations).find(
    (key) => translations[key].zh && translations[key].en && translations[key].zh !== translations[key].en,
  ) as string;

  it.each(["zh", "en"] as const)("t(key) follows the selected %s language", (language) => {
    useSettingsStore.getState().setLanguage(language);
    const { result } = renderHook(() => useI18n(), { wrapper });

    expect(result.current.lang).toBe(language);
    expect(result.current.t(knownKey)).toBe(translations[knownKey][language]);
  });

  it("re-translates when the language changes", () => {
    const { result } = renderHook(() => useI18n(), { wrapper });
    act(() => useSettingsStore.getState().setLanguage("en"));
    expect(result.current.t(knownKey)).toBe(translations[knownKey].en);
    act(() => useSettingsStore.getState().setLanguage("zh"));
    expect(result.current.t(knownKey)).toBe(translations[knownKey].zh);
  });

  it("returns the key itself for a key missing from the dictionary", () => {
    const { result } = renderHook(() => useI18n(), { wrapper });
    const unknownKey = "settings.__missing_translation_key__";

    expect(unknownKey in translations).toBe(false);
    expect(result.current.t(unknownKey)).toBe(unknownKey);
  });
});
