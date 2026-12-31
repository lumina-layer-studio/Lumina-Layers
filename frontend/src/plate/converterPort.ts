import { readMaterialTolerance } from "../recipe/dynamicMaterialMetadata";
import { useConverterStore } from "../stores/converter";
import { useSettingsStore, type NozzleSize } from "../stores/settingsStore";
import { getPrinters } from "../api/system";
import { buildFullRecipe, buildRecipeAssets, exportConverterRecipe } from "../recipe/exportRecipe";
import { restoreConverterRecipe } from "../recipe/importRecipe";
import type { ConverterRecipe } from "../recipe/types";
import type { RestoreResult } from "../recipe/importRecipe";
import { rememberDerivedImageSource, resolveSourceFile } from "../utils/sourceFileOrigins";
import type { EditorPort } from "./editorBridge";

export interface PreparedConverterObject {
  restored: RestoreResult;
  originalFile: File;
  machineProfileId: string;
}

export interface ConverterActiveScope {
  projectId: string | null;
  objectId: string | null;
}

/** Reuse the actual export barrier and recipe restore route, not a second editor history. */
export function createConverterEditorPort(
  _getActiveScope?: () => ConverterActiveScope,
): EditorPort<PreparedConverterObject> {
  return {
    async capture() {
      const { state, editorFile } = await useConverterStore.getState().prepareRecipeExport();
      if (!state.imageFile) throw new Error("The current object has no working image");
      if (state.modelSurfaceEnabled) throw new Error("Model-surface project persistence is not yet available");
      if (state.isLoading || state.isCropping || state.batchMode) throw new Error("Wait for the current image operation before switching objects");
      const settings = useSettingsStore.getState();
      const recipe = exportConverterRecipe(state, settings);
      const serialized = JSON.stringify(recipe);
      return {
        recipe,
        workingFile: state.imageFile,
        originalFile: resolveSourceFile(state.imageFile)!,
        heightmapFile: state.heightmapFile,
        editorFile,
        workshopSource: state.workshopSource,
        isCurrent() {
          const current = useConverterStore.getState();
          return current.imageFile === state.imageFile &&
            current.heightmapFile === state.heightmapFile &&
            current.sessionId === state.sessionId &&
            current.previewRequestRevision === state.previewRequestRevision &&
            current.selectionDocument?.selection_revision === state.selectionDocument?.selection_revision &&
            current.selectionDocument?.editor_content_revision === state.selectionDocument?.editor_content_revision &&
            current.contentCommitStatus !== "pending" &&
            current.contentCommitStatus !== "unknown" &&
            !current.isLoading && !current.isCropping && !current.batchMode &&
            JSON.stringify(exportConverterRecipe(current, useSettingsStore.getState())) === serialized;
        },
      };
    },
    async prepare(input) {
      const assets = await buildRecipeAssets(input.workingFile, input.heightmapFile, input.editorFile);
      const recipe = await buildFullRecipe(input.recipe,
        { width: 1, height: 1, mime_type: "image/png" }, assets, input.workshopSource);
      const restored = restoreConverterRecipe(recipe, useConverterStore.getState().lutListFull);
      const machineProfileId = await prepareConverterDevice(input.recipe);
      return { restored, originalFile: input.originalFile, machineProfileId };
    },
    load({ restored, originalFile, machineProfileId }) {
      const recipe = restored.recipe.recipe.converter!;
      applyConverterDevice(recipe, machineProfileId);
      rememberDerivedImageSource(restored.assetFile, originalFile);
      useConverterStore.getState().importRecipeState(restored.state, restored.assetFile, restored.heightmapFile);
    },
  };
}

export async function prepareConverterDevice(recipe: ConverterRecipe): Promise<string> {
  let machineProfileId = "";
  if (recipe.device.build_plate_id) {
    const printers = await getPrinters();
    const profile = printers.flatMap(printer => printer.device_profiles ?? [])
      .find(profile => profile.device_profile_id === recipe.device.device_profile_id);
    if (!profile?.machine_profile_id || !profile.build_plates?.some(plate => plate.id === recipe.device.build_plate_id)) {
      throw new Error("The project's build plate is unavailable for its device profile");
    }
    machineProfileId = profile.machine_profile_id;
  }
  return machineProfileId;
}

export function applyConverterDevice(recipe: ConverterRecipe, machineProfileId: string): void {
  const settings = useSettingsStore.getState();
  settings.setPrinterModel(recipe.device.printer_id);
  settings.setSlicerSoftware(recipe.device.slicer);
  settings.setNozzleSize(recipe.device.nozzle_size as NozzleSize);
  settings.setDeviceProfileId(recipe.device.device_profile_id ?? "");
  settings.setBuildPlateForMachine(machineProfileId, recipe.device.build_plate_id ?? "");
  if (typeof recipe.base.svg_pixels_per_mm === "number") settings.setSvgPixelsPerMm(recipe.base.svg_pixels_per_mm);
  const materialTolerance = readMaterialTolerance(recipe.source);
  if (materialTolerance !== undefined) settings.setMaterialCam16UcsTolerance(materialTolerance);
  if (typeof recipe.device.enable_base_layer_height_modifier === "boolean") settings.setEnableBaseLayerHeightModifier(recipe.device.enable_base_layer_height_modifier);
  if (typeof recipe.device.enable_wipe_tower_auto_placement === "boolean") settings.setEnableWipeTowerAutoPlacement(recipe.device.enable_wipe_tower_auto_placement);
  settings.setCustom3mfTemplateId(recipe.device.custom_3mf_template_id ?? null);
}
