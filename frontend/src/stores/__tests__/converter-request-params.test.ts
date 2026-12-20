import { describe, expect, it } from "vitest";
import { ColorMode, ModelingMode } from "../../api/types";
import { useConverterStore, DEFAULT_STATE } from "../converter";
import { useSettingsStore, DEFAULT_SETTINGS } from "../settingsStore";
import {
  buildBatchParams,
  buildGenerateParams,
  buildMissingAutoReliefHeightMap,
  buildPreviewParams,
} from "../converter/requests";
import { buildConversionSourceParams, normalizeLutDrivenReliefState } from "../converter/sources";
import { buildFullRecipe, exportConverterRecipe } from "../../recipe/exportRecipe";
import { restoreConverterRecipe } from "../../recipe/importRecipe";
import registry from "../../../../machine_registry/registry.json";
import type { DeviceProfileInfo, PrinterInfo } from "../../api/types";
import { nativeFilamentProfileScope } from "../converter/nativeMaterialSelection";
import { captureProjectSettings, resolveProjectDeviceSettings } from "../converter/project";
import { effectiveBackingThicknessMm } from "../../utils/printLayers";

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
    const backing = effectiveBackingThicknessMm(0.2, step);
    expect(useConverterStore.getState().color_height_map.ffffff).toBeCloseTo(9 * step - backing);
    const afterSpacer = useConverterStore.getState();
    const afterReq = buildGenerateParams(afterSpacer, settings, buildConversionSourceParams(afterSpacer)!, undefined, undefined);
    expect(afterReq.spacer_thick).toBeCloseTo(backing);
    expect(afterReq.color_height_map?.ffffff).toBeCloseTo(9 * step);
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

const P3C_MACHINE = "BambuStudio:bbl:bambu-lab-p3c";

type RegistryMachine = Pick<PrinterInfo, "display_name" | "brand" | "bed_width" | "bed_depth" | "bed_height"> & {
  machine_profile_id: string;
  nozzles: Omit<DeviceProfileInfo, "slicer_id">[];
  default_build_plate_id?: string;
  supported_build_plate_ids?: string[];
};

function p3cCatalogEntry(): PrinterInfo {
  const slice = registry.slicers.find(({ slicer_id }) => slicer_id === "BambuStudio");
  const machine: RegistryMachine | undefined =
    slice?.machines.find(({ machine_profile_id }) => machine_profile_id === P3C_MACHINE);
  if (!machine?.supported_build_plate_ids) throw new Error("Missing Bambu Studio P3C machine profile");
  const { nozzles, supported_build_plate_ids, ...profile } = machine;
  const deviceProfiles: DeviceProfileInfo[] = nozzles.map((nozzle) => ({
    ...nozzle,
    slicer_id: "BambuStudio",
    machine_profile_id: profile.machine_profile_id,
    default_build_plate_id: profile.default_build_plate_id,
    build_plates: supported_build_plate_ids.map((id) => ({ id, display_name: id, image_url: "" })),
  }));
  return {
    id: "bambu-p3c",
    ...profile,
    supported_slicers: ["BambuStudio"],
    supported_nozzle_sizes: nozzles.map(({ nozzle_size }) => nozzle_size),
    device_profiles: deviceProfiles,
  };
}

describe("P3C converter export requests", () => {
  it("uses the project machine, nozzle, template and plate in single and batch exports", () => {
    const defaults = captureProjectSettings(DEFAULT_SETTINGS);
    const projectSettings = resolveProjectDeviceSettings(defaults, {
      printerModel: "bambu-p3c", slicerSoftware: "bambu", nozzleSize: "0.2",
      buildPlateId: "unsupported-plate", custom3mfTemplateId: "p3c-seven-hotend-template",
    }, [p3cCatalogEntry()]);
    const state = { ...DEFAULT_STATE, projectSettings };
    const source = buildConversionSourceParams(state, DEFAULT_SETTINGS)!;
    const outputDevice = {
      printer_id: "bambu-p3c", slicer: "BambuStudio", nozzle_size: "0.2",
      device_profile_id: `${P3C_MACHINE}:0.2`, build_plate_id: "textured-pei-plate",
      custom_3mf_template_id: "p3c-seven-hotend-template",
    };

    expect(buildGenerateParams(state, DEFAULT_SETTINGS, source, undefined, undefined)).toMatchObject(outputDevice);
    expect(buildBatchParams(state, DEFAULT_SETTINGS, source)).toMatchObject(outputDevice);
    expect(buildPreviewParams(state, DEFAULT_SETTINGS, source, [])).not.toHaveProperty("custom_3mf_template_id");
  });

  it("discards native filament choices belonging to another P3C nozzle", () => {
    const p3c = p3cCatalogEntry();
    const original = resolveProjectDeviceSettings(captureProjectSettings(DEFAULT_SETTINGS), {
      printerModel: p3c.id, slicerSoftware: "BambuStudio", nozzleSize: "0.2",
    }, [p3c]);
    const profiles = { White: "Bambu PLA Basic @BBL P3C 0.2 nozzle" };
    const state = {
      ...DEFAULT_STATE,
      projectSettings: original,
      native_filament_profiles: profiles,
      nativeFilamentProfileScope: nativeFilamentProfileScope({ ...DEFAULT_SETTINGS, ...original }),
    };
    const source = buildConversionSourceParams(state, DEFAULT_SETTINGS)!;
    expect(buildGenerateParams(state, DEFAULT_SETTINGS, source, undefined, undefined).native_filament_profiles)
      .toEqual(profiles);

    const changed = { ...state, projectSettings: resolveProjectDeviceSettings(original, { nozzleSize: "0.4" }, [p3c]) };
    expect(buildGenerateParams(changed, DEFAULT_SETTINGS, source, undefined, undefined)).toMatchObject({
      nozzle_size: "0.4", device_profile_id: `${P3C_MACHINE}:0.4`, native_filament_profiles: undefined,
    });
  });
});
