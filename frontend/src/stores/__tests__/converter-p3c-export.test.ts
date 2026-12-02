import { describe, expect, it } from "vitest";
import registry from "../../../../machine_registry/registry.json";
import type { DeviceProfileInfo, PrinterInfo } from "../../api/types";
import { DEFAULT_STATE } from "../converter";
import { nativeFilamentProfileScope } from "../converter/nativeMaterialSelection";
import { captureProjectSettings, resolveProjectDeviceSettings } from "../converter/project";
import { buildBatchParams, buildGenerateParams, buildPreviewParams } from "../converter/requests";
import { buildConversionSourceParams } from "../converter/sources";
import { DEFAULT_SETTINGS } from "../settingsStore";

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
