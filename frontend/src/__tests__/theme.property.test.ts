import { beforeEach, describe, expect, it } from "vitest";
import { THEME_CONFIG } from "../components/themeConfig";
import type { ThemeColors } from "../components/themeConfig";
import { DEFAULT_SETTINGS, useSettingsStore } from "../stores/settingsStore";

// Feature: dark-light-mode, Property 1: 主题配置结构完整性

/** All expected keys in ThemeColors. (ThemeColors 接口的所有预期字段) */
const STRING_FIELDS: (keyof ThemeColors)[] = [
  "canvasClearColor",
  "keyLightColor",
  "bedBase",
  "bedInner",
  "bedFineGrid",
  "bedBoldGrid",
  "bedBorder",
  "bedBrand",
];

const NUMBER_FIELDS: (keyof ThemeColors)[] = [
  "environmentIntensity",
  "keyLightIntensity",
];

const THEME_MODES = ["light", "dark"] as const;

// **Validates: Requirements 1.1**
describe("Feature: dark-light-mode, Property 1: 主题配置结构完整性", () => {
  it("light and dark configs have the exact same set of keys", () => {
    expect(Object.keys(THEME_CONFIG.light).sort()).toEqual(Object.keys(THEME_CONFIG.dark).sort());
  });

  it.each(THEME_MODES)("%s string fields are non-empty strings", (mode) => {
    for (const field of STRING_FIELDS) {
      const value = THEME_CONFIG[mode][field];
      expect(typeof value).toBe("string");
      expect((value as string).length).toBeGreaterThan(0);
    }
  });

  it.each(THEME_MODES)("%s number fields are positive numbers", (mode) => {
    for (const field of NUMBER_FIELDS) {
      const value = THEME_CONFIG[mode][field];
      expect(typeof value).toBe("number");
      expect(value).toBeGreaterThan(0);
    }
  });
});

// Feature: dark-light-mode, Property 3: 主题持久化 Round-Trip

// **Validates: Requirements 2.3, 8.1**
describe("Feature: dark-light-mode, Property 3: 主题持久化 Round-Trip", () => {
  beforeEach(() => {
    useSettingsStore.setState({ ...DEFAULT_SETTINGS });
    localStorage.clear();
  });

  it.each([
    ["light", "dark"],
    ["dark", "light"],
  ] as const)("theme %s -> %s and back persists the original", (initial, other) => {
    useSettingsStore.setState({ theme: initial });

    useSettingsStore.getState().setTheme(other);
    expect(useSettingsStore.getState().theme).toBe(other);
    useSettingsStore.getState().setTheme(initial);

    expect(useSettingsStore.getState().theme).toBe(initial);
    const persisted = JSON.parse(localStorage.getItem("lumina-settings") ?? "{}");
    expect(persisted.state.theme).toBe(initial);
  });
});
