import { describe, expect, it } from "vitest";
import { ColorMode, ModelingMode } from "../../api/types";
import { useConverterStore } from "../converter";
import { useSettingsStore } from "../settingsStore";
import { buildBatchParams, buildGenerateParams, buildMissingAutoReliefHeightMap, buildPreviewParams } from "../converter/requests";
import { buildConversionSourceParams, normalizeLutDrivenReliefState } from "../converter/sources";
import { buildFullRecipe, exportConverterRecipe } from "../../recipe/exportRecipe";
import { restoreConverterRecipe } from "../../recipe/importRecipe";

const settings = useSettingsStore.getState();
const withDormantLut = {
  ...useConverterStore.getInitialState(), source_version: "material" as const,
  color_mode: ColorMode.FIVE_COLOR_EXT, modeling_mode: ModelingMode.VECTOR, enable_relief: true,
};

describe("material projects and prior LUT selections", () => {
  it.each(["material", "legacy"] as const)("uses the active source in every %s request", (source_version) => {
    const state = { ...withDormantLut, source_version };
    const source = buildConversionSourceParams(state);
    if (!source) throw new Error("Missing fixture source");
    const expected = source_version === "material" ? ColorMode.FOUR_COLOR_RYBW : ColorMode.FIVE_COLOR_EXT;
    expect(buildPreviewParams(state, settings, source, []).color_mode).toBe(expected);
    expect(buildGenerateParams(state, settings, source, undefined, undefined).color_mode).toBe(expected);
    expect(buildBatchParams(state, settings, source).color_mode).toBe(expected);
    expect({ ...state, ...normalizeLutDrivenReliefState(state, {}) }.enable_relief).toBe(source_version === "material");
    expect(state.color_mode).toBe(ColorMode.FIVE_COLOR_EXT);
  });

  it("round-trips authored overrides and rebuilds automatic identities from the latest displayed colors", async () => {
    const state = {
      ...withDormantLut, spacer_thick: 1, heightmap_max_height: 2.5, autoHeightMode: "darker-higher" as const,
      color_height_map: { aa0001: 1.4, aa0002: 2 }, manualColorHeights: { "#AA0001": 1.4 },
      palette: [{ quantized_hex: "0a0a0a", matched_hex: "#101010", height_keys: ["#AA0001", "aa0002"], pixel_count: 2, percentage: 100 }],
    };
    const saved = exportConverterRecipe(state, settings);
    const file = await buildFullRecipe(saved, { width: 2, height: 1, mime_type: "image/png" }, {
      primary: { filename: "tile.png", mime_type: "image/png", byte_size: 1, encoding: "base64", payload_b64: "YQ==" },
    });
    const reopened = { ...state, ...restoreConverterRecipe(file, []).state };
    expect(reopened.manualColorHeights).toEqual({ aa0001: 1.4 });
    expect(buildConversionSourceParams(reopened)).toMatchObject({ material_source: "material_archive" });
    const minimum = buildMissingAutoReliefHeightMap({ ...reopened, heightmap_max_height: 0.08 })!;
    const expanded = buildMissingAutoReliefHeightMap({ ...reopened, color_height_map: minimum })!;
    expect(expanded.aa0001).toBe(1.4);
    expect(expanded.aa0002).toBeGreaterThan(2);
    const remapped = buildMissingAutoReliefHeightMap({ ...reopened, colorRemapMap: { "#101010": "#FFFFFF" } })!;
    expect(remapped.aa0001).toBe(1.4);
    expect(remapped.aa0002).toBeCloseTo(0.08);
    const next = [{ ...state.palette[0], matched_hex: "#FFFFFF", height_keys: ["#aA0002", "AA0003"] }];
    const rebuilt = buildMissingAutoReliefHeightMap(reopened, next)!;
    expect(Object.keys(rebuilt)).toEqual(["aa0002", "aa0003"]);
    expect(rebuilt.aa0002).toBeCloseTo(0.08);
    expect(rebuilt.aa0003).toBeCloseTo(0.08);
    delete saved.relief.manual_color_heights;
    expect(restoreConverterRecipe(file, []).state.manualColorHeights).toEqual({ aa0001: 1.4, aa0002: 2 });
  });
});


it.each([0.04, 0.08])("keeps the relief floor in sync with surviving recipes at %s mm", (step) => {
  const original = useConverterStore.getState();
  const palette = [{ matched_hex: "ffffff", quantized_hex: "ffffff", pixel_count: 1, percentage: 100 }];
  try {
    useConverterStore.setState({ ...withDormantLut, materialLayerCount: 8, materialDynamicLayerCountEnabled: false,
      materialLayerHeightMm: step, spacer_thick: 0.32, base_spacer_thick: 0.32, autoHeightMode: "darker-higher",
      heightmap_max_height: 0.04, color_height_map: { ffffff: 0.04 }, manualColorHeights: {}, palette });
    useConverterStore.getState().upsertRecipeOverrides(["area"], Array(10).fill(1), "Top2Bottom");
    const state = useConverterStore.getState();
    const source = buildConversionSourceParams(state)!;
    for (const request of [buildPreviewParams(state, settings, source, []),
      buildGenerateParams(state, settings, source, undefined, undefined)]) {
      expect(request).toMatchObject({ material_source: "material_archive", color_layers: 10, layer_height_mm: step });
    }
    expect(buildBatchParams(state, settings, source)).toMatchObject({ color_layers: 8, layer_height_mm: step });
    const min = 11 * step;
    expect(state.color_height_map.ffffff + state.spacer_thick).toBeCloseTo(min);
    expect(state.heightmap_max_height + state.spacer_thick).toBeGreaterThanOrEqual(min - 1e-9);
    for (const mode of ["darker-higher", "use-heightmap"] as const) {
      const req = buildGenerateParams({ ...state, autoHeightMode: mode }, settings, buildConversionSourceParams(state)!, undefined, undefined);
      expect(req.color_layers).toBe(10);
      expect(req.heightmap_max_height).toBeCloseTo(min);
    }
    state.clearRecipeOverrides();
    expect(useConverterStore.getState().color_height_map.ffffff).toBeCloseTo(Math.max(step, 9 * step - 0.32));
    state.setSpacerThick(0.2);
    expect(useConverterStore.getState().color_height_map.ffffff).toBeCloseTo(9 * step - 0.2);
  } finally { useConverterStore.setState(original, true); }
});

it.each(["5-Color Extended (1444)", "5-Color (Extended)"])("restores both active sources from a %s project", async (alias) => {
  const recipe = exportConverterRecipe(withDormantLut, settings);
  recipe.base.color_mode = alias;
  const project = await buildFullRecipe(recipe, { width: 1, height: 1, mime_type: "image/png" }, {
    primary: { filename: "tile.png", mime_type: "image/png", byte_size: 1, encoding: "base64", payload_b64: "YQ==" },
  });
  const reopened = { ...withDormantLut, ...restoreConverterRecipe(project, []).state };
  expect(reopened.color_mode).toBe(ColorMode.FIVE_COLOR_EXT);
  for (const source_version of ["material", "legacy"] as const) {
    const state = { ...reopened, source_version };
    const source = buildConversionSourceParams(state)!;
    const expected = source_version === "material" ? ColorMode.FOUR_COLOR_RYBW : ColorMode.FIVE_COLOR_EXT;
    expect(buildPreviewParams(state, settings, source, []).color_mode).toBe(expected);
    expect(buildGenerateParams(state, settings, source, undefined, undefined).color_mode).toBe(expected);
    expect(buildBatchParams(state, settings, source).color_mode).toBe(expected);
  }
});

it("recalculates unlocked heights through local replace, undo, redo and clear", async () => {
  const original = useConverterStore.getState();
  try {
    const palette = ["000000", "777777"].map(matched_hex => ({ matched_hex, quantized_hex: matched_hex, pixel_count: 1, percentage: 50 }));
    useConverterStore.setState({ ...withDormantLut, sessionId: null, palette, heightmap_max_height: 3,
      autoHeightMode: "darker-higher", color_height_map: { "000000": 3, "777777": 1.1 }, manualColorHeights: { "777777": 1.1 } });
    const actions = useConverterStore.getState();
    actions.applyColorRemap("000000", "ffffff");
    expect(useConverterStore.getState().color_height_map["000000"]).toBeCloseTo(0.08);
    await actions.undoColorRemap();
    expect(useConverterStore.getState().color_height_map["000000"]).toBe(3);
    await actions.redoColorRemap();
    expect(useConverterStore.getState().color_height_map["000000"]).toBeCloseTo(0.08);
    await actions.clearAllRemaps();
    expect(useConverterStore.getState().color_height_map).toMatchObject({ "000000": 3, "777777": 1.1 });
  } finally { useConverterStore.setState(original, true); }
});
