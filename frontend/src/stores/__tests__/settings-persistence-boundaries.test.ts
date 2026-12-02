import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const SETTINGS_KEY = "lumina-settings";

describe("settings persistence recovery", () => {
  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
  });
  afterEach(() => localStorage.clear());
  afterAll(() => vi.resetModules());

  it("starts with usable settings after truncated JSON and repairs storage on the next edit", async () => {
    localStorage.setItem(SETTINGS_KEY, '{"state":{"conversionPreferences":');
    const { DEFAULT_SETTINGS, useSettingsStore } = await import("../settingsStore");
    const store = useSettingsStore.getState();
    expect(store.printerModel).toBe(DEFAULT_SETTINGS.printerModel);
    expect(store.conversionPreferences.presets).toEqual([]);
    store.setNozzleSize("0.2");

    const saved = JSON.parse(localStorage.getItem(SETTINGS_KEY)!);
    expect(saved).toMatchObject({ state: { nozzleSize: "0.2" }, version: 1 });
    vi.resetModules();
    const reloaded = await import("../settingsStore");
    expect(reloaded.useSettingsStore.getState().nozzleSize).toBe("0.2");
  });

  it("migrates legacy presets alongside device preferences while dropping invalid entries", async () => {
    const { captureConversionParameters } = await import("../conversionPreferences");
    const { DEFAULT_STATE } = await import("../converter");
    const current = captureConversionParameters(DEFAULT_STATE);
    const oldPreset = {
      id: "old", name: "  竖版  ",
      parameters: { ...current, size_axis: "height", size_mm: 10, sessionId: "expired" },
    };
    localStorage.setItem(SETTINGS_KEY, JSON.stringify({
      version: 0,
      state: {
        printerModel: "bambu-p3c", slicerSoftware: "BambuStudio", nozzleSize: "0.2",
        conversionPreferences: {
          last: { ...current, size_mm: 9 },
          selectedPresetId: "invalid",
          presets: [
            oldPreset,
            { ...oldPreset, id: "duplicate" },
            { id: "invalid", name: "反向层数范围", parameters: { ...current, materialMinLayerCount: 5, materialMaxLayerCount: 4 } },
          ],
        },
      },
    }));
    vi.resetModules();
    const { useSettingsStore } = await import("../settingsStore");

    const restored = useSettingsStore.getState();
    expect(restored).toMatchObject({
      printerModel: "bambu-p3c", nozzleSize: "0.2", deviceProfileId: "",
      conversionPreferences: {
        last: null, selectedPresetId: null,
        presets: [{ id: "old", name: "竖版", parameters: { size_axis: "long_edge", size_mm: 10 } }],
      },
    });
    expect(restored.conversionPreferences.presets[0].parameters).not.toHaveProperty("sessionId");
  });

  it("recovers valid material directory names in order and persists the replacement palette and backing", async () => {
    const selectionKey = "lumina_selectedMaterialDirNames";
    const backingKey = "lumina_materialBackingMaterialDirName";
    localStorage.setItem(selectionKey, JSON.stringify(["Brand/Blue", null, "Brand/White", 100, " "]));
    localStorage.setItem(backingKey, "Brand/Blue");
    const { useConverterStore } = await import("../converter");
    const original = useConverterStore.getState();
    expect(original.selectedMaterialDirNames).toEqual(["Brand/Blue", "Brand/White"]);
    expect(original.materialBackingMaterialDirName).toBe("Brand/Blue");

    original.setSelectedMaterialDirNames(["Brand/Green", "Brand/White"]);
    expect(useConverterStore.getState()).toMatchObject({
      selectedMaterialDirNames: ["Brand/Green", "Brand/White"],
      materialBackingMaterialDirName: "Brand/White",
    });
    expect(JSON.parse(localStorage.getItem(selectionKey)!)).toEqual(["Brand/Green", "Brand/White"]);
    expect(localStorage.getItem(backingKey)).toBe("Brand/White");
  });

  it.each([Number.NaN, Number.POSITIVE_INFINITY])("ignores invalid material layer counts (%s) without clearing the current export", async (count) => {
    const { useConverterStore } = await import("../converter");
    const store = useConverterStore.getState();
    store.setMaterialLayerCount(7);
    useConverterStore.setState({ downloadUrl: "/api/files/current.3mf" });

    store.setMaterialLayerCount(count);
    expect(useConverterStore.getState()).toMatchObject({
      materialLayerCount: 7, downloadUrl: "/api/files/current.3mf",
    });
  });

  it.each([0, -0.08, Number.POSITIVE_INFINITY])("ignores invalid material layer height %s", async (height) => {
    const { useConverterStore } = await import("../converter");
    const store = useConverterStore.getState();
    store.setMaterialLayerHeightMm(0.08);
    useConverterStore.setState({ downloadUrl: "/api/files/current.3mf" });

    store.setMaterialLayerHeightMm(height);
    expect(useConverterStore.getState()).toMatchObject({
      materialLayerHeightMm: 0.08, downloadUrl: "/api/files/current.3mf",
    });
  });
});
