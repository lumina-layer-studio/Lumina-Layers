import { afterEach, describe, expect, it, vi } from "vitest";
import { ColorMode, ModelingMode, StructureMode } from "../api/types";
import { useConverterStore as store } from "../stores/converter";
import { useSettingsStore } from "../stores/settingsStore";
import { buildConversionSourceParams, resolveEffectiveConverterSpec } from "../stores/converter/sources";
import { buildBatchParams, buildGenerateParams } from "../stores/converter/requests";
import { createFridgeMagnetFromPreset, resolveFridgeMagnetSpacerThick } from "../constants/fridgeMagnets";
import magnetCases from "../../../tests/fixtures/magnet_layer_contract.json";

afterEach(() => {
  store.setState(store.getInitialState(), true);
  vi.restoreAllMocks();
});

describe("batch source isolation", () => {
  it("keeps five LUT layers after adding a second image to a ten-layer local recipe", () => {
    store.setState({ ...store.getInitialState(), source_version: "legacy", lut_name: "five",
      imageFile: new File(["a"], "first.png", { type: "image/png" }), color_layers: 5,
      recipe_overrides: [{ region_id: "area", recipe: Array(10).fill(1), layer_order: "Top2Bottom" }],
      batchMode: false, batchFiles: [], modeling_mode: ModelingMode.HIGH_FIDELITY,
      color_mode: ColorMode.FOUR_COLOR_RYBW,
    });
    store.getState().handleFilesSelect([new File(["b"], "second.png", { type: "image/png" })]);
    const state = store.getState();
    expect(state.batchMode).toBe(true);
    const spec = resolveEffectiveConverterSpec(state, useSettingsStore.getState());
    const request = buildBatchParams(state, useSettingsStore.getState(), buildConversionSourceParams(state)!);
    expect(spec.colorLayers).toBe(5);
    expect(request.color_layers).toBe(5);
    expect(request).not.toHaveProperty("recipe_overrides");
  });

  it("does not send a disabled independent backing project for a batch", () => {
    const state = { ...store.getInitialState(), source_version: "legacy" as const, lut_name: "five",
      batchMode: true, structure_mode: StructureMode.SINGLE_SIDED, separate_backing: true,
      backingOutput: "separate_project" as const, enable_relief: false, color_mode: ColorMode.FOUR_COLOR_RYBW };
    const settings = useSettingsStore.getState();
    expect(resolveEffectiveConverterSpec(state, settings).separateProject).toBe(false);
    expect(buildBatchParams(state, settings, buildConversionSourceParams(state)!)).toMatchObject({ backing_output: "same_project" });
  });
});

it.each(magnetCases)(
  "uses the effective $layer_height_mm mm layers for a custom magnet", (testCase) => {
    const { layer_height_mm: height, backing_mm: thickness, backing_layers: layers } = testCase;
    const magnet = { ...createFridgeMagnetFromPreset("m", "round-d12x3", 0, 0), preset_key: "custom", thickness_mm: testCase.magnet_thickness_mm };
    expect(resolveFridgeMagnetSpacerThick(1.2, true, [magnet], height)).toBeCloseTo(thickness);
    for (const source_version of ["legacy", "material"] as const) {
      store.setState({ ...store.getInitialState(), source_version, lut_name: "five",
        color_layers: 3, materialLayerCount: 3, layer_height_mm: 0.08, materialLayerHeightMm: 0.08,
        structure_mode: StructureMode.DOUBLE_SIDED, base_spacer_thick: 1.2, spacer_thick: 1.2 });
      store.setState({ fridge_magnets: [magnet] });
      store.getState().setEnableFridgeMagnet(true);
      if (source_version === "material") store.getState().setMaterialLayerHeightMm(height);
      else store.getState().setLayerHeightMm(height);
      const state = store.getState();
      expect(state.spacer_thick).toBeCloseTo(thickness);
      const request = buildGenerateParams(state, useSettingsStore.getState(), buildConversionSourceParams(state)!, undefined, undefined);
      expect(request.spacer_thick).toBeCloseTo(thickness);
      expect(Math.round(request.spacer_thick / height)).toBe(layers);
      expect(request.structure_mode).toBe(StructureMode.SINGLE_SIDED);
    }
  },
);
